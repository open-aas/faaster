"""Serialize a ModelGraph into a binary model image (format v1)."""
import hashlib
import struct
import zlib
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from faaster.hda import AggregationPolicy
from faaster.interfaces.types import FaasterLocalizedText, MethodArgument

from .graph import ModelGraph
from .image_format import (
    ABSENT, BINDING, CRC_OFFSET, DATA_TYPE_IDS, FLAG_PROPERTY, FLAG_WRITABLE, HDA, HEADER,
    LEVELS, MAGIC, NO_INDEX, NO_LEVEL, NO_STRING, NODE, POLICY, SECTION, VALUE_ARRAY, VERSION,
    NodeClassCode, ReferenceType, Section, TypeDefinitionCode, ValueTag,
)
from .recording import NodeClass, RecordedNode, TypeDefinition

_OPCUA_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)


def reference_type(node: RecordedNode) -> ReferenceType:
    """Reference from the parent, as asyncua chooses it when the node is created."""
    if node.is_property:
        return ReferenceType.HAS_PROPERTY
    if node.node_class is NodeClass.OBJECT and node.parent.type_definition is TypeDefinition.FOLDER:
        return ReferenceType.ORGANIZES
    return ReferenceType.HAS_COMPONENT


def datetime_ticks(value: datetime) -> int:
    """OPC UA DateTime; a naive datetime is taken as UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    delta = value - _OPCUA_EPOCH
    return (delta.days * 86400 + delta.seconds) * 10_000_000 + delta.microseconds * 10


def binding_signature(method: RecordedNode) -> bytes:
    """First 8 bytes of SHA-256 over the argument types of a method.

    Only DataType, ValueRank and ArrayDimensions count: renaming or documenting an
    argument keeps the binding valid. Canonical text, e.g. ``in:11,-1,;12,1,2|out:1,-1,``.
    """
    parts = {"InputArguments": "", "OutputArguments": ""}
    for child in method.children:
        if child.browse_name in parts:
            parts[child.browse_name] = ";".join(
                f"{DATA_TYPE_IDS[a.variant_type.value]},{a.value_rank},"
                + ".".join(str(d) for d in a.array_dimensions)
                for a in child.arguments
            )
    text = f"in:{parts['InputArguments']}|out:{parts['OutputArguments']}"
    return hashlib.sha256(text.encode()).digest()[:8]


class _Strings:
    def __init__(self) -> None:
        self._ids: Dict[str, int] = {}

    def id(self, text: Optional[str]) -> int:
        if text is None:
            return NO_STRING
        if isinstance(text, Enum):  # the parser names some nodes with a str Enum
            text = text.value
        if text not in self._ids:
            self._ids[text] = len(self._ids)
        return self._ids[text]

    def encode(self) -> Tuple[bytes, int]:
        offsets, blob = [], bytearray()
        for text in self._ids:  # insertion order == id order
            offsets.append(len(blob))
            blob += text.encode("utf-8") + b"\0"
        table = struct.pack(f"<{len(offsets)}I", *offsets)
        return table + bytes(blob), len(offsets)


class _Values:
    def __init__(self, strings: _Strings) -> None:
        self._strings = strings
        self._blob = bytearray()

    def add(self, value: Any) -> int:
        """Offset of the encoded value; ``NO_INDEX`` for None."""
        if value is None:
            return NO_INDEX
        while len(self._blob) % 4:
            self._blob += b"\0"
        offset = len(self._blob)
        if isinstance(value, (list, tuple)):
            items = [self._scalar(v) for v in value]
            tags = {tag for tag, _ in items}
            if len(tags) > 1:
                raise ValueError(f"Mixed value types in an array: {value!r}")
            tag = tags.pop() if tags else ValueTag.NULL
            self._blob += struct.pack("<BBxxI", tag, VALUE_ARRAY, len(items))
            for _, payload in items:
                self._blob += payload
        else:
            tag, payload = self._scalar(value)
            self._blob += struct.pack("<BBxx", tag, 0) + payload
        return offset

    def _scalar(self, value: Any) -> Tuple[ValueTag, bytes]:
        s = self._strings.id
        if isinstance(value, Enum):
            value = value.value
        if value is None:
            return ValueTag.NULL, b""
        if isinstance(value, bool):
            return ValueTag.BOOLEAN, struct.pack("<B", value)
        if isinstance(value, int):
            return ValueTag.INT64, struct.pack("<q", value)
        if isinstance(value, float):
            return ValueTag.DOUBLE, struct.pack("<d", value)
        if isinstance(value, str):
            return ValueTag.STRING, struct.pack("<I", s(value))
        if isinstance(value, bytes):
            return ValueTag.BYTES, struct.pack("<I", len(value)) + value
        if isinstance(value, datetime):
            return ValueTag.DATETIME, struct.pack("<q", datetime_ticks(value))
        if isinstance(value, FaasterLocalizedText):
            return ValueTag.LOCALIZED_TEXT, struct.pack("<II", s(value.text), s(value.locale))
        if isinstance(value, MethodArgument):
            dims = list(value.array_dimensions)
            return ValueTag.ARGUMENT, struct.pack(
                f"<IHxxiII{len(dims)}I",
                s(value.name), DATA_TYPE_IDS[value.variant_type.value], value.value_rank,
                s(value.description), len(dims), *dims,
            )
        raise TypeError(f"Cannot encode a {type(value).__name__} value")

    def encode(self) -> bytes:
        return bytes(self._blob)


def _text(strings: _Strings, value: Optional[FaasterLocalizedText]) -> Tuple[int, int]:
    if value is None:
        return NO_STRING, NO_STRING
    return strings.id(value.text), strings.id(value.locale)


def _policy(strings: _Strings, policy: AggregationPolicy) -> bytes:
    unknown = set(policy.retention) - set(LEVELS)
    if unknown or len(policy.levels) > 6:
        raise ValueError(f"Policy does not fit format v1: {policy!r}")
    retention = [
        ABSENT if level not in policy.retention else strings.id(policy.retention[level])
        for level in LEVELS
    ]
    return POLICY.pack(
        list(type(policy.mode)).index(policy.mode),
        list(type(policy.function)).index(policy.function),
        LEVELS.index(policy.window) if policy.window else NO_LEVEL,
        len(policy.levels),
        bytes(LEVELS.index(level) for level in policy.levels),
        NO_INDEX if policy.sample_interval_seconds is None else policy.sample_interval_seconds,
        strings.id(policy.retention_aggregate),
        *retention,
    )


_NODE_CLASS = {
    NodeClass.OBJECT: NodeClassCode.OBJECT,
    NodeClass.VARIABLE: NodeClassCode.VARIABLE,
    NodeClass.METHOD: NodeClassCode.METHOD,
}
_TYPE_DEFINITION = {
    TypeDefinition.NONE: TypeDefinitionCode.NONE,
    TypeDefinition.FOLDER: TypeDefinitionCode.FOLDER,
    TypeDefinition.BASE_OBJECT: TypeDefinitionCode.BASE_OBJECT,
    TypeDefinition.PROPERTY: TypeDefinitionCode.PROPERTY,
    TypeDefinition.DATA_VARIABLE: TypeDefinitionCode.DATA_VARIABLE,
}


def write_image(graph: ModelGraph, model_id: str, source: bytes) -> bytes:
    """Encode ``graph``; ``source`` is the AAS file the graph was compiled from."""
    strings = _Strings()
    model_id_ref = strings.id(model_id)
    values = _Values(strings)

    nodes = bytearray()
    for node in graph.nodes:
        variable = node.node_class is NodeClass.VARIABLE
        flags = (FLAG_WRITABLE if node.writable else 0) | (FLAG_PROPERTY if node.is_property else 0)
        nodes += NODE.pack(
            node.parent.index,
            strings.id(node.browse_name),
            values.add(node.arguments or node.value) if variable else NO_INDEX,
            *_text(strings, node.display_name),
            *_text(strings, node.description),
            _NODE_CLASS[node.node_class],
            _TYPE_DEFINITION[node.type_definition],
            reference_type(node),
            node.value_rank if variable else 0,
            DATA_TYPE_IDS[node.data_type] if variable else 0,
            flags,
        )

    policies: List[bytes] = []
    hda = bytearray()
    for entry in graph.hda:
        policy = NO_INDEX
        if entry.policy is not None:
            record = _policy(strings, entry.policy)
            if record not in policies:
                policies.append(record)
            policy = policies.index(record)
        hda += HDA.pack(
            entry.node, strings.id(entry.path), strings.id(entry.submodel_id),
            strings.id(entry.table), policy, LEVELS.index(entry.level),
        )

    bindings = bytearray()
    for b in graph.bindings:
        method = graph.nodes[b.node - 1]
        bindings += BINDING.pack(
            strings.id(b.submodel), strings.id(b.operation), b.node, binding_signature(method)
        )

    string_blob, string_count = strings.encode()
    sections = [
        (Section.STRINGS, string_blob, string_count),
        (Section.NODES, bytes(nodes), len(graph.nodes)),
        (Section.VALUES, values.encode(), 0),
        (Section.HDA, bytes(hda), len(graph.hda)),
        (Section.POLICIES, b"".join(policies), len(policies)),
        (Section.BINDINGS, bytes(bindings), len(graph.bindings)),
    ]

    directory = bytearray()
    body = bytearray()
    offset = HEADER.size + SECTION.size * len(sections)
    for kind, data, count in sections:
        directory += SECTION.pack(kind, 0, offset + len(body), len(data), count)
        body += data
        while len(body) % 4:
            body += b"\0"

    size = HEADER.size + len(directory) + len(body)
    header = HEADER.pack(
        MAGIC, VERSION, HEADER.size, size, 0, len(sections), 0,
        model_id_ref, hashlib.sha256(source).digest(),
    )
    image = bytearray(header + directory + body)
    struct.pack_into("<I", image, CRC_OFFSET, zlib.crc32(image))
    return bytes(image)
