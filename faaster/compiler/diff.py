"""Compare the compiled ModelGraph with the address space the asyncua server builds.

Zero differences means the image reproduces the Python server node for node.
"""
from typing import Any, Dict, List

from asyncua import Node, Server, ua

from faaster.infra.address_space import AddressSpaceAdapter
from faaster.interfaces.types import FaasterVariantType
from faaster.parser import AASParser, NodeRegistry
from faaster.parser.element_creator import build_element_creator

from .graph import FAASTER_NAMESPACE_URI, ModelGraph, NodeView, normalize
from .recording import ARGUMENT_DATA_TYPE, NULL_DATA_TYPE

_TYPE_DEFINITIONS = {
    ua.ObjectIds.FolderType: "FolderType",
    ua.ObjectIds.BaseObjectType: "BaseObjectType",
    ua.ObjectIds.PropertyType: "PropertyType",
    ua.ObjectIds.BaseDataVariableType: "BaseDataVariableType",
}
_DATA_TYPES = {ua.VariantType[t.value].value: t.value for t in FaasterVariantType}
_DATA_TYPES[0] = NULL_DATA_TYPE
_DATA_TYPES[ua.ObjectIds.Argument] = ARGUMENT_DATA_TYPE


def _normalize_ua(value: Any) -> Any:
    if isinstance(value, ua.LocalizedText):
        return ("LocalizedText", value.Text, value.Locale)
    if isinstance(value, ua.Argument):
        # AddressSpaceAdapter stores a bare int here instead of a NodeId
        dt = value.DataType.Identifier if isinstance(value.DataType, ua.NodeId) else value.DataType
        return ("Argument", value.Name, _DATA_TYPES[dt], value.ValueRank,
                tuple(value.ArrayDimensions or ()), value.Description.Text or "")
    if isinstance(value, (list, tuple)):
        return tuple(_normalize_ua(v) for v in value)
    return normalize(value)


async def _view(node: Node) -> NodeView:
    node_class = await node.read_node_class()
    type_def = await node.read_type_definition()
    data_type = value_rank = value = None
    writable = False
    if node_class == ua.NodeClass.Variable:
        data_type = _DATA_TYPES[(await node.read_data_type()).Identifier]
        value_rank = await node.read_value_rank()
        value = _normalize_ua((await node.read_data_value()).Value.Value)
        access = (await node.read_attribute(ua.AttributeIds.AccessLevel)).Value.Value
        writable = bool(access & ua.AccessLevel.CurrentWrite.mask)
    return NodeView(
        node_class=node_class.name,
        type_definition=_TYPE_DEFINITIONS.get(type_def.Identifier, "-") if type_def else "-",
        data_type=data_type,
        value_rank=value_rank,
        writable=writable,
        value=value,
        display_name=_normalize_ua(await node.read_display_name()),
        description=_normalize_ua(await node.read_description()),
    )


async def server_views(modeling_file: str) -> Dict[str, NodeView]:
    """Build the model on an in-memory asyncua server (not started) and snapshot it."""
    server = Server()
    await server.init()
    await server.register_namespace(FAASTER_NAMESPACE_URI)
    space = AddressSpaceAdapter(server)
    space.set_namespace(FAASTER_NAMESPACE_URI)
    await AASParser(space, build_element_creator(), NodeRegistry()).parse(modeling_file)

    objects = server.get_objects_node()
    ns = await server.get_namespace_index(FAASTER_NAMESPACE_URI)
    result: Dict[str, NodeView] = {}

    async def walk(node: Node, path: str) -> None:
        seen: Dict[str, int] = {}
        for child in await node.get_children():
            if child.nodeid.NamespaceIndex != ns:
                continue
            base = f"{path}/{(await child.read_browse_name()).Name}"
            seen[base] = seen.get(base, 0) + 1
            child_path = base if seen[base] == 1 else f"{base}#{seen[base]}"
            result[child_path] = await _view(child)
            await walk(child, child_path)

    await walk(objects, "")
    return result


async def diff(modeling_file: str) -> List[str]:
    """Differences between the compiled graph and the served address space."""
    graph = (await ModelGraph.compile(modeling_file)).views()
    served = await server_views(modeling_file)
    out: List[str] = []
    for path in sorted(served.keys() - graph.keys()):
        out.append(f"- {path}: only on the server")
    for path in sorted(graph.keys() - served.keys()):
        out.append(f"+ {path}: only in the graph")
    for path in sorted(graph.keys() & served.keys()):
        g, s = graph[path], served[path]
        for attr in NodeView.__dataclass_fields__:
            if getattr(g, attr) != getattr(s, attr):
                out.append(f"~ {path}.{attr}: graph={getattr(g, attr)!r} server={getattr(s, attr)!r}")
    return out
