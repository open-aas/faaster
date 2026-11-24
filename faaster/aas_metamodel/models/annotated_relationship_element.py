"""Relationship element that can be annotated with additional data elements."""

from typing import List, Literal, Optional
from pydantic import Field, field_validator
from faaster.aas_metamodel.validators import validate_children_id_short
from faaster.aas_metamodel.submodel_element_processor import SubmodelElementProcessor
from faaster.aas_metamodel.models.model_type import ModelType
from faaster.aas_metamodel.models.reference import Reference
from faaster.aas_metamodel.models.submodel_element import SubmodelElement


class AnnotatedRelationshipElement(SubmodelElement):
    """Relationship element that can be annotated with additional data elements.

    :param annotations: A data element that represents an annotations that holds for
    the relationship between the two elements.
    """

    type_model: Literal[ModelType.ANNOTATED_RELATIONSHIP_ELEMENT] = Field(
        alias="modelType", default=ModelType.ANNOTATED_RELATIONSHIP_ELEMENT
    )
    annotations: Optional[List[dict]] = []
    first: Optional[Reference] = None
    second: Optional[Reference] = None

    def __init__(self, **attrs):
        """Initialize an AnnotatedRelationshipElement by processing its annotations.

        :param self: Instance of AnnotatedRelationshipElement.
        :param attrs: Attributes including an optional 'annotations' list.
        :return: None
        """
        submodel_element_union, type_model = SubmodelElementProcessor.process_elements(attrs)
        if type_model == "AnnotatedRelationshipElement":
            processed_annotations = []
            for elem in attrs.get("annotations", []):
                model_type = elem.get("modelType", None) or elem.get("type_model", None)
                instance = getattr(submodel_element_union, model_type)(**elem)
                processed_annotations.append(instance.model_dump(by_alias=True))
            attrs["annotations"] = processed_annotations
        super().__init__(**attrs)


    @field_validator("annotations")
    @classmethod
    def check_children_id_short(cls, value):
        """Constraint AASd-117: every child of AnnotatedRelationshipElement/annotations must have an idShort."""
        validate_children_id_short(value, "AnnotatedRelationshipElement/annotations")
        return value
