"""A submodel defines a specific aspect of the asset represented by the AAS."""

from typing import List, Optional
from pydantic import field_validator, model_validator
from faaster.aas_metamodel.validators import (
    iter_submodel_elements,
    validate_children_id_short,
    validate_list_has_one_element,
    validate_template_qualifiers,
)
from faaster.aas_metamodel.models.has_data_specification import HasDataSpecification
from faaster.aas_metamodel.models.has_kind import HasKind
from faaster.aas_metamodel.models.has_semantics import HasSemantics
from faaster.aas_metamodel.models.identifiable import Identifiable
from faaster.aas_metamodel.models.modeling_kind import ModelingKind
from faaster.aas_metamodel.models.qualifiable import Qualifiable
from faaster.aas_metamodel.models.submodel_element_union import SubmodelElementUnion


class Submodel(Identifiable, HasKind, HasSemantics, Qualifiable, HasDataSpecification):
    """A submodel defines a specific aspect of the asset represented by the AAS.

    A submodel is used to structure the digital representation and technical
    functionality of an Administration Shell into distinguishable parts. Each submodel
    refers to a well-defined domain or subject. Submodels can become
    standardized and, thus, become submodels templates.
    """

    submodel_elements: Optional[List[SubmodelElementUnion]] = []


    @field_validator("submodel_elements")
    @classmethod
    def check_children_id_short(cls, value):
        """Constraint AASd-117: every child of Submodel/submodelElements must have an idShort."""
        validate_children_id_short(value, "Submodel/submodelElements")
        return value

    @model_validator(mode="after")
    def check_template_rules(self) -> "Submodel":
        """Constraints AASd-129 and AASd-138 over the whole element tree.

        AASd-129: a TemplateQualifier only in a Submodel of kind Template, except inside an
        OperationVariable. AASd-138: a SubmodelElementList in a template Submodel or in an
        OperationVariable has exactly one element.
        """
        template = self.kind == ModelingKind.TEMPLATE
        for elem, in_operation_variable in iter_submodel_elements(self.submodel_elements):
            if template:
                validate_list_has_one_element(elem, "in a Submodel of kind Template")
            elif in_operation_variable:
                validate_list_has_one_element(elem, "in an OperationVariable")
            else:
                validate_template_qualifiers(elem)
        return self
