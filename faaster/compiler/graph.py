"""ModelGraph: the compiled, server-independent view of an AAS model."""
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional

from faaster.hda import AggregationPolicy, build_index, build_table_name
from faaster.interfaces.types import FaasterLocalizedText, MethodArgument
from faaster.parser import AASParser, NodeRegistry
from faaster.parser.element_creator import build_element_creator

from .recording import NodeClass, RecordedNode, RecordingAddressSpace

FAASTER_NAMESPACE_URI = "urn:faaster:server"

_VALUE_WIDTH = 60


@dataclass(frozen=True)
class NodeView:
    """Attributes a node must have to be equal on the server and in the image."""
    node_class: str
    type_definition: str
    data_type: Optional[str]
    value_rank: Optional[int]
    writable: bool
    value: Any
    display_name: Any
    description: Any


@dataclass(frozen=True)
class HdaEntry:
    node: int
    path: str
    submodel_id: str
    level: str
    table: str
    policy: Optional[AggregationPolicy]


@dataclass(frozen=True)
class Binding:
    submodel: str
    operation: str
    node: int


def normalize(value: Any) -> Any:
    """Plain, hashable form of a node value (shared with the asyncua snapshot)."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, FaasterLocalizedText):
        return ("LocalizedText", value.text, value.locale)
    if isinstance(value, MethodArgument):
        return ("Argument", value.name, value.variant_type.value, value.value_rank,
                tuple(value.array_dimensions), value.description)
    if isinstance(value, (list, tuple)):
        return tuple(normalize(v) for v in value)
    return value


class ModelGraph:

    def __init__(self, nodes: List[RecordedNode], hda: List[HdaEntry], bindings: List[Binding]) -> None:
        self.nodes = nodes
        self.hda = hda
        self.bindings = bindings

    @classmethod
    async def compile(cls, modeling_file: str) -> "ModelGraph":
        """Run the Faaster parser over a recording address space."""
        space = RecordingAddressSpace()
        space.set_namespace(FAASTER_NAMESPACE_URI)
        registry = NodeRegistry()
        await AASParser(space, build_element_creator(), registry).parse(modeling_file)
        return cls.from_recording(space, registry)

    @classmethod
    def from_recording(cls, space: RecordingAddressSpace, registry: NodeRegistry) -> "ModelGraph":
        hda = [
            HdaEntry(
                node=m.node.index,
                path=m.path,
                submodel_id=m.submodel_id,
                level=m.level,
                table=build_table_name(build_index(m.submodel_id, m.path)),
                policy=m.aggregation_policy,
            )
            for m in registry.all
        ]
        bindings = [
            Binding(submodel=submodel, operation=op.id_short, node=op.method_node.index)
            for submodel in registry.node_submodels
            for op in registry.get_operations(submodel)
        ]
        return cls(space.nodes, hda, bindings)

    # ------------------------------------------------------------------
    # Comparison view
    # ------------------------------------------------------------------

    @staticmethod
    def view(node: RecordedNode) -> NodeView:
        # asyncua defaults both DisplayName and Description to the BrowseName
        default = FaasterLocalizedText(node.browse_name, None)
        display = node.display_name or default
        value = node.arguments if node.arguments else node.value
        return NodeView(
            node_class=node.node_class.value,
            type_definition=node.type_definition.value,
            data_type=node.data_type,
            value_rank=node.value_rank,
            writable=node.writable,
            value=normalize(value) if node.node_class is NodeClass.VARIABLE else None,
            display_name=normalize(display),
            description=normalize(node.description or default),
        )

    def paths(self) -> Dict[str, RecordedNode]:
        """BrowseName path of every node; the n-th sibling with a repeated name gets ``#n``."""
        result: Dict[str, RecordedNode] = {}
        prefix: Dict[int, str] = {0: ""}
        seen: Dict[str, int] = {}
        for node in self.nodes:
            base = f"{prefix[node.parent.index]}/{node.browse_name}"
            seen[base] = seen.get(base, 0) + 1
            path = base if seen[base] == 1 else f"{base}#{seen[base]}"
            prefix[node.index] = path
            result[path] = node
        return result

    def views(self) -> Dict[str, NodeView]:
        return {path: self.view(node) for path, node in self.paths().items()}

    # ------------------------------------------------------------------
    # Text dump
    # ------------------------------------------------------------------

    def render(self) -> str:
        lines = [f"NODES ({len(self.nodes)})"]
        depth: Dict[int, int] = {0: 0}
        for node in self.nodes:
            depth[node.index] = depth[node.parent.index] + 1
            indent = "  " * (depth[node.index] - 1)
            lines.append(f"[{node.index:5}] {indent}{self._describe(node)}")

        lines.append("")
        lines.append(f"HDA ({len(self.hda)})")
        for e in self.hda:
            mode = e.policy.mode.value if e.policy else "-"
            lines.append(f"[{e.node:5}] {e.table}  {e.level:<6} {mode:<9} {e.submodel_id}::{e.path}")

        lines.append("")
        lines.append(f"BINDINGS ({len(self.bindings)})")
        for b in self.bindings:
            lines.append(f"[{b.node:5}] {b.submodel}.{b.operation}")
        return "\n".join(lines)

    @staticmethod
    def _describe(node: RecordedNode) -> str:
        if node.node_class is NodeClass.METHOD:
            return f"{node.browse_name}()  Method"
        if node.node_class is NodeClass.OBJECT:
            return f"{node.browse_name}  {node.type_definition.value.removesuffix('Type')}"
        rank = "[]" if node.value_rank is not None and node.value_rank >= 0 else ""
        access = " rw" if node.writable else ""
        value = repr(normalize(node.arguments or node.value))
        if len(value) > _VALUE_WIDTH:
            value = value[:_VALUE_WIDTH - 3] + "..."
        return f"{node.browse_name} : {node.data_type}{rank}{access} = {value}"
