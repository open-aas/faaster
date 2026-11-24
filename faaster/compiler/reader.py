"""Decode a binary model image (format v1) back into a ModelGraph."""
import struct
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from faaster.hda import AggregationPolicy
from faaster.hda.policies import HDAFunction, HDAMode
from faaster.interfaces.types import FaasterLocalizedText, FaasterVariantType, MethodArgument

from .graph import Binding, HdaEntry, ModelGraph
from .image_format import (
    ABSENT, BINDING, CRC_OFFSET, DATA_TYPE_IDS, FLAG_PROPERTY, FLAG_WRITABLE, HDA, HEADER,
    LEVELS, MAGIC, NO_INDEX, NO_LEVEL, NO_STRING, NODE, POLICY, SECTION, SIGNATURE_SIZE,
    VALUE_ARRAY, VERSION, NodeClassCode, Section, TypeDefinitionCode, ValueTag,
)
from .recording import ARGUMENT_DATA_TYPE, NodeClass, RecordedNode, TypeDefinition

_OPCUA_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)
_DATA_TYPES = {v: k for k, v in DATA_TYPE_IDS.items()}
_NODE_CLASS = {
    NodeClassCode.OBJECT: NodeClass.OBJECT,
    NodeClassCode.VARIABLE: NodeClass.VARIABLE,
    NodeClassCode.METHOD: NodeClass.METHOD,
}
_TYPE_DEFINITION = {
    TypeDefinitionCode.NONE: TypeDefinition.NONE,
    TypeDefinitionCode.FOLDER: TypeDefinition.FOLDER,
    TypeDefinitionCode.BASE_OBJECT: TypeDefinition.BASE_OBJECT,
    TypeDefinitionCode.PROPERTY: TypeDefinition.PROPERTY,
    TypeDefinitionCode.DATA_VARIABLE: TypeDefinition.DATA_VARIABLE,
}


class ImageError(ValueError):
    """The bytes are not a valid format v1 model image."""


@dataclass(frozen=True)
class ImageInfo:
    version: int
    size: int
    crc32: int
    model_id: str
    source_sha256: bytes
    signature: Optional[bytes] = None  # 64-byte trailer (raw r || s), not verified here


def _check(image: bytes) -> Tuple[Any, ...]:
    if len(image) < HEADER.size:
        raise ImageError("Image shorter than its header")
    header = HEADER.unpack_from(image)
    magic, version, header_size, size, crc = header[:5]
    if magic != MAGIC:
        raise ImageError(f"Bad magic {magic!r}")
    if version != VERSION:
        raise ImageError(f"Unsupported format version {version}")
    if header_size != HEADER.size or len(image) not in (size, size + SIGNATURE_SIZE):
        raise ImageError(f"Size mismatch: header says {size}, got {len(image)} bytes")
    zeroed = bytearray(image[:size])
    struct.pack_into("<I", zeroed, CRC_OFFSET, 0)
    if zlib.crc32(zeroed) != crc:
        raise ImageError("CRC32 mismatch")
    return header


class _Image:
    def __init__(self, image: bytes, section_count: int) -> None:
        self.image = image
        self.sections: Dict[int, Tuple[int, int, int]] = {}
        for i in range(section_count):
            kind, _, offset, size, count = SECTION.unpack_from(image, HEADER.size + i * SECTION.size)
            if offset + size > len(image):
                raise ImageError(f"Section {kind} runs past the end of the image")
            self.sections[kind] = (offset, size, count)
        missing = set(Section) - set(self.sections)
        if missing:
            raise ImageError(f"Missing sections: {sorted(s.name for s in missing)}")

        offset, size, count = self.sections[Section.STRINGS]
        table = struct.unpack_from(f"<{count}I", image, offset)
        blob = offset + 4 * count
        self.strings = [
            image[blob + o:image.index(b"\0", blob + o)].decode("utf-8") for o in table
        ]

    def string(self, ref: int) -> Optional[str]:
        return None if ref == NO_STRING else self.strings[ref]

    def records(self, kind: Section, record: struct.Struct) -> List[Tuple[Any, ...]]:
        offset, _, count = self.sections[kind]
        return [record.unpack_from(self.image, offset + i * record.size) for i in range(count)]

    def value(self, ref: int) -> Any:
        if ref == NO_INDEX:
            return None
        pos = self.sections[Section.VALUES][0] + ref
        tag, flags = struct.unpack_from("<BBxx", self.image, pos)
        pos += 4
        if not flags & VALUE_ARRAY:
            return self._scalar(ValueTag(tag), pos)[0]
        (count,) = struct.unpack_from("<I", self.image, pos)
        pos += 4
        items = []
        for _ in range(count):
            item, pos = self._scalar(ValueTag(tag), pos)
            items.append(item)
        return items

    def _scalar(self, tag: ValueTag, pos: int) -> Tuple[Any, int]:
        img = self.image
        if tag is ValueTag.NULL:
            return None, pos
        if tag is ValueTag.BOOLEAN:
            return bool(img[pos]), pos + 1
        if tag is ValueTag.INT64:
            return struct.unpack_from("<q", img, pos)[0], pos + 8
        if tag is ValueTag.DOUBLE:
            return struct.unpack_from("<d", img, pos)[0], pos + 8
        if tag is ValueTag.STRING:
            return self.string(struct.unpack_from("<I", img, pos)[0]), pos + 4
        if tag is ValueTag.BYTES:
            (n,) = struct.unpack_from("<I", img, pos)
            return bytes(img[pos + 4:pos + 4 + n]), pos + 4 + n
        if tag is ValueTag.DATETIME:
            (ticks,) = struct.unpack_from("<q", img, pos)
            return _OPCUA_EPOCH + timedelta(microseconds=ticks // 10), pos + 8
        if tag is ValueTag.LOCALIZED_TEXT:
            text, locale = struct.unpack_from("<II", img, pos)
            return FaasterLocalizedText(self.string(text), self.string(locale)), pos + 8
        if tag is ValueTag.ARGUMENT:
            name, data_type, rank, description, ndims = struct.unpack_from("<IHxxiII", img, pos)
            pos += 20
            dims = list(struct.unpack_from(f"<{ndims}I", img, pos))
            return MethodArgument(
                name=self.string(name),
                variant_type=FaasterVariantType(_DATA_TYPES[data_type]),
                description=self.string(description),
                array_dimensions=dims,
                value_rank=rank,
            ), pos + 4 * ndims
        raise ImageError(f"Unknown value tag {tag}")

    def policy(self, record: Tuple[Any, ...]) -> AggregationPolicy:
        mode, function, window, nlevels, levels, interval, aggregate, *retention = record
        return AggregationPolicy(
            mode=list(HDAMode)[mode],
            levels=[LEVELS[code] for code in levels[:nlevels]],
            retention={
                level: self.string(ref)
                for level, ref in zip(LEVELS, retention) if ref != ABSENT
            },
            sample_interval_seconds=None if interval == NO_INDEX else interval,
            window=None if window == NO_LEVEL else LEVELS[window],
            function=list(HDAFunction)[function],
            retention_aggregate=self.string(aggregate),
        )


def read_image(image: bytes) -> Tuple[ImageInfo, ModelGraph]:
    """Validate ``image`` and rebuild the graph it encodes; raises ImageError."""
    header = _check(image)
    _, version, _, size, crc, section_count, _, model_id, source_sha256 = header
    signature = image[size:] or None
    img = _Image(image[:size], section_count)

    objects = RecordedNode(0, None, NodeClass.OBJECT, TypeDefinition.FOLDER, "Objects")
    nodes: List[RecordedNode] = []
    for index, rec in enumerate(img.records(Section.NODES, NODE), start=1):
        (parent, name, value, dtext, dlocale, ttext, tlocale,
         node_class, type_def, _reference, rank, data_type, flags) = rec
        if parent >= index:
            raise ImageError(f"Node {index} has a forward parent {parent}")
        variable = node_class == NodeClassCode.VARIABLE
        decoded = img.value(value)
        arguments = variable and _DATA_TYPES[data_type] == ARGUMENT_DATA_TYPE
        parent_node = objects if parent == 0 else nodes[parent - 1]
        node = RecordedNode(
            index=index,
            parent=parent_node,
            node_class=_NODE_CLASS[NodeClassCode(node_class)],
            type_definition=_TYPE_DEFINITION[TypeDefinitionCode(type_def)],
            browse_name=img.string(name),
            data_type=_DATA_TYPES[data_type] if variable else None,
            value_rank=rank if variable else None,
            value=None if arguments else decoded,
            writable=bool(flags & FLAG_WRITABLE),
            display_name=None if dtext == NO_STRING and dlocale == NO_STRING
            else FaasterLocalizedText(img.string(dtext), img.string(dlocale)),
            description=None if ttext == NO_STRING and tlocale == NO_STRING
            else FaasterLocalizedText(img.string(ttext), img.string(tlocale)),
            arguments=decoded if arguments else [],
            is_property=bool(flags & FLAG_PROPERTY),
        )
        nodes.append(node)
        parent_node.children.append(node)

    policies = [img.policy(rec) for rec in img.records(Section.POLICIES, POLICY)]
    hda = [
        HdaEntry(
            node=node, path=img.string(path), submodel_id=img.string(submodel),
            level=LEVELS[level], table=img.string(table),
            policy=None if policy == NO_INDEX else policies[policy],
        )
        for node, path, submodel, table, policy, level in img.records(Section.HDA, HDA)
    ]
    bindings = [
        Binding(submodel=img.string(submodel), operation=img.string(operation), node=node)
        for submodel, operation, node, _signature in img.records(Section.BINDINGS, BINDING)
    ]
    info = ImageInfo(version, size, crc, img.string(model_id), source_sha256, signature)
    return info, ModelGraph(nodes, hda, bindings)
