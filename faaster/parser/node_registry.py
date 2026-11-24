from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple, TYPE_CHECKING
from faaster.interfaces import INode
from faaster.interfaces.types import FaasterVariantType
from faaster.log import get_logger
from faaster.hda.buffer import AggregateBuffer
from faaster.hda.policies import AggregationPolicy

if TYPE_CHECKING:
    from faaster.extensions.method_binder import MethodBinder


logger = get_logger(__name__)


@dataclass
class NodeMetadata:
    node: INode
    path: str
    variant_type: FaasterVariantType
    id_short: str
    submodel: str
    submodel_id: str
    category: str = "VARIABLE"
    semantic_id: Optional[str] = None

    level: str = "raw"
    aggregation_policy: Optional[AggregationPolicy] = None
    buffer: AggregateBuffer = field(default_factory=AggregateBuffer)

    @property
    def has_policy(self) -> bool:
        return self.aggregation_policy is not None

    @property
    def is_virtual(self) -> bool:
        """Nós virtuais têm level diferente de raw."""
        return self.level != "raw"

    @property
    def table_suffix(self) -> str:
        """
        Sufixo para o nome da tabela TimescaleDB.
        raw   → sem sufixo
        1min  → _1min
        1hour → _1hour
        """
        if self.level == "raw":
            return ""
        return f"_{self.level}"

@dataclass
class ValueNodeEntry:
    """
    OPC UA node holding the live value of a SubmodelElement,
    addressed by (submodel id, idShortPath).
    """
    node: INode
    value_type: Optional[str] = None


@dataclass
class OperationEntry:
    """Operação AAS registrada durante o parser, pronta para binding."""
    id_short: str
    method_node: INode
    binder: "MethodBinder"


class NodeRegistry:
    """
    Registra os nós OPC UA criados pelo parser indexados
    por node_id como chave principal.

    Índices secundários por path e semantic_id permitem
    resolução rápida pelo DriverLoader e EventBus.
    """

    def __init__(self) -> None:
        # índice principal — node_id → NodeMetadata
        self._nodes: Dict[str, NodeMetadata] = {}

        # índices secundários para resolução
        self._by_path: Dict[str, str] = {}           # path → node_id
        self._by_semantic_id: Dict[str, str] = {}    # semantic_id → node_id
        self._by_submodel: Dict[str, Dict[str, NodeMetadata]] = {}    # nodes variables dos submodels
        self._submodel_nodes: Dict[str, INode] = {}

        # operações AAS por submodelo — submodel_id_short → [OperationEntry]
        self._operations: Dict[str, List[OperationEntry]] = {}

        # value nodes of all Properties: (submodel_id, idShortPath) -> entry
        self._value_nodes: Dict[Tuple[str, str], ValueNodeEntry] = {}

        self._aas_id_short: Optional[str] = None

    def register(self, metadata: NodeMetadata) -> None:
        node_id = str(metadata.node.node_id)

        self._nodes[node_id] = metadata
        self._by_path[metadata.path] = node_id

        # Value@nível compartilha o semanticId da Property: o índice aponta para o nó raw
        if metadata.semantic_id and not metadata.is_virtual:
            self._by_semantic_id[metadata.semantic_id] = node_id

        if metadata.submodel not in self._by_submodel:
            self._by_submodel[metadata.submodel] = {}
            self._by_submodel[metadata.submodel][node_id] = metadata

        else:
            self._by_submodel[metadata.submodel][node_id] = metadata

        logger.info(
            "node_registry.registered",
            node_id=node_id,
            path=metadata.path,
            id_short=metadata.id_short,
            submodel_id=metadata.submodel_id,
            semantic_id=metadata.semantic_id,
            variant_type=str(metadata.variant_type),
        )

    def set_aas_id_short(self, aas_id_short: str) -> None:
        self._aas_id_short = aas_id_short

    @property
    def aas_id_short(self) -> Optional[str]:
        """idShort da AAS raiz carregada — ex: 'AAS_STATION_MAGFRONT'."""
        return self._aas_id_short

    def register_operation(
        self,
        submodel_id_short: str,
        id_short: str,
        method_node: INode,
        binder: "MethodBinder",
    ) -> None:
        entry = OperationEntry(id_short=id_short, method_node=method_node, binder=binder)
        if submodel_id_short not in self._operations:
            self._operations[submodel_id_short] = []
        self._operations[submodel_id_short].append(entry)
        logger.info(
            "node_registry.operation_registered",
            submodel=submodel_id_short,
            id_short=id_short,
        )

    def get_operations(self, submodel_id_short: str) -> List[OperationEntry]:
        return self._operations.get(submodel_id_short, [])

    def register_value_node(
        self,
        submodel_id: str,
        id_short_path: str,
        node: INode,
        value_type: Optional[str] = None,
    ) -> None:
        """
        Indexes the Value node of a SubmodelElement by idShortPath
        (dot-separated, relative to the submodel), regardless of
        category; used to read live values.
        """
        self._value_nodes[(submodel_id, id_short_path)] = ValueNodeEntry(
            node=node,
            value_type=value_type,
        )

    def get_value_node(
        self,
        submodel_id: str,
        id_short_path: str,
    ) -> Optional[ValueNodeEntry]:
        return self._value_nodes.get((submodel_id, id_short_path))

    def register_submodel_node(self, id_short, node: INode):
        self._submodel_nodes[id_short] = node

    def get_by_node_id(self, node_id: str) -> Optional[NodeMetadata]:
        """
        Resolução principal — usada pelo HDAManager via
        new_historized_node do asyncua.
        """
        metadata = self._nodes.get(node_id)
        if metadata is None:
            logger.warning(
                "node_registry.not_found.node_id",
                node_id=node_id,
            )

        return metadata

    def get_by_path(self, path: str) -> Optional[NodeMetadata]:
        node_id = self._by_path.get(path)
        if node_id is None:
            logger.warning(
                "node_registry.not_found.path",
                path=path,
            )
            return None

        return self._nodes.get(node_id)

    def get_by_semantic_id(self, semantic_id: str) -> Optional[NodeMetadata]:
        node_id = self._by_semantic_id.get(semantic_id)
        if node_id is None:
            logger.warning(
                "node_registry.not_found.semantic_id",
                semantic_id=semantic_id,
            )
            return None

        return self._nodes.get(node_id)

    def resolve(
        self,
        path: Optional[str] = None,
        semantic_id: Optional[str] = None,
        node_id: Optional[str] = None,
    ) -> Optional[NodeMetadata]:
        """
        Resolução com prioridade:
            1. node_id
            2. semantic_id
            3. path
        """
        if node_id:
            return self.get_by_node_id(node_id)

        if semantic_id:
            metadata = self.get_by_semantic_id(semantic_id)
            if metadata:
                return metadata

        if path:
            return self.get_by_path(path)

        return None

    def get_by_submodel(self, submodel_name: str) -> Dict[str, NodeMetadata]:
        if submodel_name not in self._by_submodel:
            logger.warning("node_registry.not_found.submodel", submodel_name=submodel_name)
            return {}

        return self._by_submodel[submodel_name]

    @property
    def all(self) -> List[NodeMetadata]:
        """Retorna todos os metadados registrados."""
        return list(self._nodes.values())

    @property
    def node_submodels(self) -> Dict[str, INode]:
        """Retorna todos os submodels registrados."""
        return self._submodel_nodes
