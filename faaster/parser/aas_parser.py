from pathlib import Path
from typing import List, Optional

from .creators.base import resolve_variant_type
from .creators.property_creator import PropertyCreator
from faaster.loader.factory import LoaderFactory
from faaster.aas_metamodel.models.environment import Environment
from faaster.aas_metamodel.models.submodel import Submodel
from faaster.aas_metamodel.models.concept_description import ConceptDescription
from faaster.aas_metamodel.models.asset_administration_shell import AssetAdministrationShell as AASModel
from faaster.aas_metamodel.models.submodel_element import SubmodelElement
from faaster.aas_metamodel.models.submodel_element_collection import SubmodelElementCollection
from faaster.aas_metamodel.models.operation import Operation
from faaster.aas_metamodel.submodel_element_processor import SubmodelElementProcessor
from faaster.interfaces import IAddressSpace, IElementCreator, INode
from faaster.interfaces.types import FaasterVariantType
from faaster.hda import HDAMode, extract_policy, AggregationPolicy
from faaster.log import get_logger
from .dynamic import is_dynamic
from .node_registry import NodeMetadata, NodeRegistry

logger = get_logger(__name__)


_DATA_ELEMENT_TYPES = {
    "Property",
    "MultiLanguageProperty",
    "Range",
    "File",
    "Blob",
    "ReferenceElement",
    "BasicEventElement",
    "RelationshipElement",
    "Capability",
}



class AASParser:
    """
    Realiza o parser do metamodelo AAS V3 e monta o espaço
    de endereços OPC UA delegando a criação de cada elemento
    ao IElementCreator.

    Retorna a lista de INode marcados como VARIABLE para
    posterior inicialização do HDA.
    """

    def __init__(
        self,
        address_space: IAddressSpace,
        creator: IElementCreator,
        node_registry: NodeRegistry,
    ) -> None:
        self._address_space = address_space
        self._creator = creator
        self._node_registry = node_registry
        self._historized_nodes: List[INode] = []
        self._environment: Optional[Environment] = None

    @property
    def document(self) -> Optional[dict]:
        """AAS V3 JSON-serialized form (camelCase keys) of the validated environment.

        Source for the asset binding (AID/AIMC), which reads the model as plain JSON.
        """
        if self._environment is None:
            return None
        return self._environment.model_dump(by_alias=True, mode="json", exclude_none=True)

    async def parse(self, modeling_file: str) -> List[INode]:
        """
        Ponto de entrada do parser.

        1. Carrega o arquivo via LoaderFactory
        2. Cria o nó raiz Environment
        3. Percorre AAS → Submodels → SubmodelElements recursivamente
        4. Percorre ConceptDescriptions
        5. Retorna os nós VARIABLE para o HDA
        """
        self._historized_nodes = []

        logger.info("aas_parser.parse.start", modeling_file=modeling_file)

        loader = LoaderFactory.create(modeling_file)
        environment = await loader.load(Path(modeling_file))
        self._environment = environment
        root = await self._create_environment_node(environment)

        await self._parse_aas_list(root, environment)
        await self._parse_submodel_list(root, environment)
        await self._parse_concept_description_list(root, environment)

        logger.info(
            "aas_parser.parse.done",
            modeling_file=modeling_file,
            historized_nodes=len(self._historized_nodes),
        )

        return self._historized_nodes

    async def _create_environment_node(self, environment: Environment) -> INode:
        """Cria o nó raiz Environment no espaço de endereços."""
        objects_node = await self._address_space.get_objects_node()
        root = await self._address_space.add_folder(objects_node, "Environment")

        logger.info("aas_parser.environment_node.created")
        return root

    # -------------------------------------------------------------------------
    # AAS
    # -------------------------------------------------------------------------

    async def _parse_aas_list(
        self,
        parent: INode,
        environment: Environment,
    ) -> None:
        if not environment.asset_administration_shells:
            return

        for aas in environment.asset_administration_shells:
            await self._parse_aas(parent, aas)

    async def _parse_aas(
        self,
        parent: INode,
        aas: AASModel,
    ) -> None:
        logger.info("aas_parser.aas.start", id_short=aas.id_short, id=aas.id)

        self._node_registry.set_aas_id_short(aas.id_short)

        await self._creator.create_aas(
            parent=parent,
            element=aas,
            address_space=self._address_space,
        )

        logger.info("aas_parser.aas.done", id_short=aas.id_short)

    # -------------------------------------------------------------------------
    # Submodels
    # -------------------------------------------------------------------------

    async def _parse_submodel_list(
        self,
        parent: INode,
        environment: Environment,
    ) -> None:
        if not environment.submodels:
            return

        for submodel in environment.submodels:
            await self._parse_submodel(parent, submodel)

    async def _parse_submodel(
        self,
        parent: INode,
        submodel: Submodel,
    ) -> None:
        logger.info(
            "aas_parser.submodel.start",
            id_short=submodel.id_short,
            id=submodel.id,
        )

        submodel_node = await self._creator.create_submodel(
            parent=parent,
            element=submodel,
            address_space=self._address_space,
        )

        self._node_registry.register_submodel_node(submodel.id_short, submodel_node)

        if submodel.submodel_elements:
            await self._parse_submodel_elements(
                parent=submodel_node,
                elements=submodel.submodel_elements,
                submodel_id=submodel.id,
                current_path=submodel.id_short or "Submodel",  # ← raiz do path
            )

        logger.info("aas_parser.submodel.done", id_short=submodel.id_short)

    # -------------------------------------------------------------------------
    # SubmodelElements — travessia recursiva
    # -------------------------------------------------------------------------

    async def _parse_submodel_elements(
        self,
        parent: INode,
        elements: List[SubmodelElement],
        submodel_id,
        current_path: str,
    ) -> None:
        for element in elements:
            await self._parse_submodel_element(parent, element, submodel_id, current_path)

    async def _parse_submodel_element(
        self,
        parent: INode,
        element: SubmodelElement,
        submodel_id: str,
        current_path: str,
        name: Optional[str] = None,
    ) -> None:

        if isinstance(element, dict):
            submodel_element_module, model_type = SubmodelElementProcessor.process_elements(element)
            cls = getattr(submodel_element_module, model_type)
            element = cls(**element)

        else:
            model_type = element.type_model

        if name is not None:
            # items of a SubmodelElementList are named by position; their idShort is optional (AASd-117)
            element = element.model_copy(update={"id_short": name})

        logger.info(
            "aas_parser.element.start",
            id_short=element.id_short,
            model_type=model_type,
        )

        if model_type == "SubmodelElementCollection":
            await self._parse_collection(parent, element, submodel_id, current_path)

        elif model_type == "SubmodelElementList":
            await self._parse_list(parent, element, submodel_id, current_path)

        elif model_type == "Entity":
            node = await self._creator.create_entity(parent, element, self._address_space)
            await self._parse_submodel_elements(
                node, element.statements or [], submodel_id, f"{current_path}/{element.id_short}"
            )

        elif model_type == "AnnotatedRelationshipElement":
            node = await self._creator.create_relationship_element(
                parent, element, self._address_space
            )
            if element.annotations:
                folder = await self._address_space.add_folder(node, "Annotations")
                await self._parse_submodel_elements(
                    folder, element.annotations, submodel_id,
                    f"{current_path}/{element.id_short}/Annotations",
                )

        elif model_type == "Operation":
            submodel_id_short = current_path.split("/")[0]
            await self._parse_operation(parent, element, submodel_id_short)

        elif model_type in _DATA_ELEMENT_TYPES:
            await self._parse_data_element(parent, element, submodel_id, current_path)

        else:
            logger.warning(
                "aas_parser.element.unknown_type",
                id_short=element.id_short,
                model_type=model_type,
            )

    async def _parse_collection(
        self,
        parent: INode,
        element: SubmodelElement,
        submodel_id: str,
        current_path: str,
    ) -> None:
        # reused when already built: rebuilding re-validates the "[i]" name of a list item
        collection = (element if isinstance(element, SubmodelElementCollection)
                      else SubmodelElementCollection(**element.model_dump()))

        collection_node = await self._creator.create_submodel_element_collection(
            parent=parent,
            element=collection,
            address_space=self._address_space,
        )

        if collection.value:
            await self._parse_submodel_elements(
                parent=collection_node,
                elements=collection.value,
                submodel_id=submodel_id,
                current_path=f"{current_path}/{element.id_short}",  # ← acumula
            )

    async def _parse_list(
        self,
        parent: INode,
        element: SubmodelElement,
        submodel_id: str,
        current_path: str,
    ) -> None:
        node = await self._creator.create_submodel_element_list(
            parent, element, self._address_space
        )
        path = f"{current_path}/{element.id_short}"
        for index, item in enumerate(element.value or []):
            # "[i]" cannot clash with an idShort, which must start with a letter (AASd-002)
            await self._parse_submodel_element(node, item, submodel_id, path, name=f"[{index}]")

    async def _parse_operation(
        self,
        parent: INode,
        element: SubmodelElement,
        submodel_id_short: str,
    ) -> None:
        # an already-built Operation is reused: rebuilding re-validates the "[i]" name of a
        # list item (compared by name, the class is patched in the routing tests)
        operation = (element if type(element).__name__ == "Operation"
                     else Operation(**element.model_dump()))

        method_node, binder = await self._creator.create_operation(
            parent=parent,
            element=operation,
            address_space=self._address_space,
        )

        if method_node is not None and operation.id_short:
            self._node_registry.register_operation(
                submodel_id_short=submodel_id_short,
                id_short=operation.id_short,
                method_node=method_node,
                binder=binder,
            )

    async def _parse_data_element(
        self,
        parent: INode,
        element: SubmodelElement,
        submodel_id: str,
        current_path: str,
    ) -> None:
        model_type = element.type_model

        creator_map = {
            "Property": self._creator.create_property,
            "MultiLanguageProperty": self._creator.create_multi_language_property,
            "Range": self._creator.create_range,
            "File": self._creator.create_file,
            "ReferenceElement": self._creator.create_reference_element,
            "BasicEventElement": self._creator.create_basic_event_element,
            "Blob": self._creator.create_blob,
            "RelationshipElement": self._creator.create_relationship_element,
            "Capability": self._creator.create_capability,
        }

        creator_fn = creator_map.get(model_type)

        if creator_fn is None:
            logger.warning(
                "aas_parser.data_element.unknown_type",
                id_short=element.id_short,
                model_type=model_type,
            )
            return

        node = await creator_fn(
            parent=parent,
            element=element,
            address_space=self._address_space,
        )

        if model_type == "Property" and node is not None and element.id_short:
            # current_path = "<SubmodelIdShort>/<Coll>/..." → idShortPath "Coll.Prop"
            parents = current_path.split("/")[1:]
            self._node_registry.register_value_node(
                submodel_id=submodel_id,
                id_short_path=".".join([*parents, element.id_short]),
                node=node,
                value_type=element.value_type,
            )

        dynamic, deprecated = is_dynamic(element)
        if dynamic and deprecated:
            logger.warning(
                "aas_parser.dynamic.category_deprecated",
                id_short=element.id_short,
                hint="use the Qualifier faaster:dynamic (category is deprecated since v3.1)",
            )
        if dynamic and node is not None and hasattr(element, "value_type"):
            # monta o path relativo ao submodel
            path = f"{current_path}/{element.id_short}/Value"

            # extrai o semantic_id se existir
            semantic_id = None

            if element.semantic_id:
                keys = element.semantic_id.keys
                if keys:
                    semantic_id = keys[0].value

            # resolve o variant_type
            variant_type = resolve_variant_type(element.value_type)

            #extrai o nome do submodel via path
            submodel_name = path.split("/")[0]
            policy = extract_policy(element.extensions)
            metadata = NodeMetadata(
                node=node,
                path=path,
                id_short=element.id_short or "",
                submodel=submodel_name,
                submodel_id=submodel_id,
                category="VARIABLE",
                variant_type=variant_type,
                semantic_id=semantic_id,
                aggregation_policy=policy
            )

            self._node_registry.register(metadata)
            self._historized_nodes.append(node)

            virtual_nodes, _ = await PropertyCreator.create_virtual_nodes(
                parent=(await node.get_parent()),
                element=element,
                address_space=self._address_space,
            )

            for vnode, level in virtual_nodes:
                metadata = NodeMetadata(
                    node=vnode,
                    path=f'{path}@{level}',
                    id_short=f"Value@{level}",
                    submodel=submodel_name,
                    submodel_id=submodel_id,
                    category="VARIABLE",
                    variant_type=FaasterVariantType.Double,
                    semantic_id=semantic_id,
                    level=level,
                )

                self._node_registry.register(metadata)

    # -------------------------------------------------------------------------
    # ConceptDescriptions
    # -------------------------------------------------------------------------

    async def _parse_concept_description_list(
        self,
        parent: INode,
        environment: Environment,
    ) -> None:
        if not environment.concept_descriptions:
            return

        for concept_description in environment.concept_descriptions:
            await self._parse_concept_description(parent, concept_description)

    async def _parse_concept_description(
        self,
        parent: INode,
        concept_description: ConceptDescription,
    ) -> None:
        logger.info(
            "aas_parser.concept_description.start",
            id_short=concept_description.id_short,
            id=concept_description.id,
        )

        await self._creator.create_concept_description(
            parent=parent,
            element=concept_description,
            address_space=self._address_space,
        )

        logger.info(
            "aas_parser.concept_description.done",
            id_short=concept_description.id_short,
        )
