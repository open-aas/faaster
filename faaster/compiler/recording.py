"""IAddressSpace that records the nodes the parser creates instead of serving them.

It reproduces what ``AddressSpaceAdapter`` + asyncua build (node class, type
definition, DataType, ValueRank, access level, duplicate-name renaming and the
method argument properties), so the recorded graph equals the served one.
"""
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, List, Optional

from faaster.interfaces import IAddressSpace, INode
from faaster.interfaces.types import FaasterLocalizedText, FaasterVariantType, MethodArgument
from faaster.log import get_logger

logger = get_logger(__name__)


class NodeClass(str, Enum):
    OBJECT = "Object"
    VARIABLE = "Variable"
    METHOD = "Method"


class TypeDefinition(str, Enum):
    FOLDER = "FolderType"
    BASE_OBJECT = "BaseObjectType"
    PROPERTY = "PropertyType"
    DATA_VARIABLE = "BaseDataVariableType"
    NONE = "-"


# DataType of a variable whose value is None and whose type is not declared
NULL_DATA_TYPE = "Null"
# DataType of the InputArguments / OutputArguments properties of a method
ARGUMENT_DATA_TYPE = "Argument"


def infer_data_type(value: Any) -> str:
    """DataType asyncua guesses from a Python value when no type is declared."""
    if isinstance(value, list):
        return infer_data_type(value[0]) if value else NULL_DATA_TYPE
    if value is None:
        return NULL_DATA_TYPE
    if isinstance(value, bool):
        return FaasterVariantType.Boolean.value
    if isinstance(value, int):
        return FaasterVariantType.Int64.value
    if isinstance(value, float):
        return FaasterVariantType.Double.value
    if isinstance(value, str):
        return FaasterVariantType.String.value
    if isinstance(value, bytes):
        return FaasterVariantType.ByteString.value
    if isinstance(value, datetime):
        return FaasterVariantType.DateTime.value
    if isinstance(value, FaasterLocalizedText):
        return FaasterVariantType.LocalizedText.value
    raise TypeError(f"Cannot infer an OPC UA DataType for {type(value).__name__}")


@dataclass(eq=False)
class RecordedNode(INode):
    index: int
    parent: Optional["RecordedNode"]
    node_class: NodeClass
    type_definition: TypeDefinition
    browse_name: str
    data_type: Optional[str] = None
    value_rank: Optional[int] = None
    value: Any = None
    writable: bool = False
    display_name: Optional[FaasterLocalizedText] = None
    description: Optional[FaasterLocalizedText] = None
    arguments: List[MethodArgument] = field(default_factory=list)
    is_property: bool = False
    children: List["RecordedNode"] = field(default_factory=list)

    @property
    def node_id(self) -> str:
        return f"i={self.index}"

    @property
    def name(self) -> str:
        return str(self.index)

    async def get_value(self) -> Any:
        return self.value

    async def set_value(self, value: Any, variant_type: Optional[FaasterVariantType] = None) -> None:
        self.value = value

    async def get_parent(self) -> "RecordedNode":
        return self.parent

    async def get_children(self) -> List["RecordedNode"]:
        return list(self.children)

    async def get_child(self, name: str) -> "RecordedNode":
        for child in self.children:
            if child.browse_name == name:
                return child
        raise KeyError(name)

    async def read_data_value(self) -> Any:
        return self.value

    async def write_data_value(self, data_value: Any) -> None:
        self.value = data_value


class RecordingAddressSpace(IAddressSpace):
    """Records nodes in creation order; index 0 is the Objects folder (ns=0;i=85)."""

    def __init__(self) -> None:
        self._objects = RecordedNode(0, None, NodeClass.OBJECT, TypeDefinition.FOLDER, "Objects")
        self._nodes: List[RecordedNode] = []
        self._namespace: Optional[str] = None

    @property
    def objects(self) -> RecordedNode:
        return self._objects

    @property
    def nodes(self) -> List[RecordedNode]:
        """Recorded nodes in creation order (the Objects folder is not included)."""
        return list(self._nodes)

    def set_namespace(self, uri: str) -> None:
        self._namespace = uri

    async def get_namespace_index(self, uri: str) -> int:
        return 2

    async def get_objects_node(self) -> RecordedNode:
        return self._objects

    async def get_node(self, node_id: str) -> RecordedNode:
        if node_id == self._objects.node_id:
            return self._objects
        return self._nodes[int(node_id.removeprefix("i=")) - 1]

    @staticmethod
    def _unique(parent: RecordedNode, name: str) -> str:
        """Same rule as ``AddressSpaceAdapter._unique`` over asyncua: only a name
        already taken by a *property* of the parent is rejected; the free name is
        then chosen among all children."""
        if not any(c.is_property and c.browse_name == name for c in parent.children):
            return name
        taken = {c.browse_name for c in parent.children}
        attempt = 2
        while f"{name}_{attempt}" in taken:
            attempt += 1
        renamed = f"{name}_{attempt}"
        logger.warning("address_space.browse_name_duplicated", name=name, renamed=renamed)
        return renamed

    def _add(self, parent: INode, name: str, **attrs: Any) -> RecordedNode:
        assert isinstance(parent, RecordedNode), "Mixing INode implementations is not supported."
        node = RecordedNode(
            index=len(self._nodes) + 1,
            parent=parent,
            browse_name=self._unique(parent, name),
            **attrs,
        )
        self._nodes.append(node)
        parent.children.append(node)
        return node

    async def add_folder(self, parent: INode, name: str) -> RecordedNode:
        return self._add(parent, name, node_class=NodeClass.OBJECT, type_definition=TypeDefinition.FOLDER)

    async def add_object(self, parent: INode, name: str, object_type_id: Optional[str] = None) -> RecordedNode:
        if object_type_id:
            raise NotImplementedError("Custom ObjectTypes are not supported by the compiler")
        return self._add(parent, name, node_class=NodeClass.OBJECT, type_definition=TypeDefinition.BASE_OBJECT)

    async def add_variable(
        self,
        parent: INode,
        name: str,
        value: Any,
        variant_type: Optional[FaasterVariantType] = None,
        writable: bool = False,
        is_array: bool = False,
    ) -> RecordedNode:
        return self._add(
            parent, name,
            node_class=NodeClass.VARIABLE,
            type_definition=TypeDefinition.DATA_VARIABLE,
            data_type=variant_type.value if variant_type else infer_data_type(value),
            value_rank=1 if is_array else (0 if isinstance(value, list) else -1),
            value=value,
            writable=writable,
        )

    async def add_property(
        self,
        parent: INode,
        name: str,
        value: Any,
        variant_type: Optional[FaasterVariantType] = None,
    ) -> RecordedNode:
        return self._add(
            parent, name,
            node_class=NodeClass.VARIABLE,
            type_definition=TypeDefinition.PROPERTY,
            data_type=variant_type.value if variant_type else infer_data_type(value),
            value_rank=0 if isinstance(value, list) else -1,
            value=value,
            is_property=True,
        )

    async def add_method(
        self,
        parent: INode,
        name: str,
        callback: Callable,
        input_args: Optional[List[MethodArgument]] = None,
        output_args: Optional[List[MethodArgument]] = None,
    ) -> RecordedNode:
        method = self._add(parent, name, node_class=NodeClass.METHOD, type_definition=TypeDefinition.NONE)
        for prop_name, args in (("InputArguments", input_args), ("OutputArguments", output_args)):
            if args:
                self._add(
                    method, prop_name,
                    node_class=NodeClass.VARIABLE,
                    type_definition=TypeDefinition.PROPERTY,
                    data_type=ARGUMENT_DATA_TYPE,
                    value_rank=0,  # asyncua: OneOrMoreDimensions
                    arguments=list(args),
                    is_property=True,
                )
        return method

    async def set_value(
        self,
        node: INode,
        value: Any,
        variant_type: Optional[FaasterVariantType] = None,
        source_timestamp: Optional[Any] = None,
    ) -> None:
        await node.set_value(value, variant_type)

    async def get_value(self, node: INode) -> Any:
        return await node.get_value()

    async def set_display_name(self, node: INode, value: FaasterLocalizedText) -> None:
        node.display_name = value

    async def set_description(self, node: INode, value: FaasterLocalizedText) -> None:
        node.description = value
