from basyx.aas import model
from basyx.aas.model.datatypes import XSD_TYPE_CLASSES
from faaster.aas_metamodel.exceptions import InvalidFieldException

# basyx-python-sdk 2.0.0 maps "xs:unsignedByte" to UnsignedInt and has no "xs:unsignedInt"
_XSD_TYPES = {
    **XSD_TYPE_CLASSES,
    "xs:unsignedByte": model.datatypes.UnsignedByte,
    "xs:unsignedInt": model.datatypes.UnsignedInt,
}


def validate_value_type(value: str, value_type_str: str) -> None:
    """Validate a value against an AAS XSD value type.

    Uses BaSyx datatypes to enforce constraints.

    :param value: The value to validate.
    :param value_type_str: The XSD type string (e.g. "xs:int", "xs:boolean").
    :raises InvalidFieldException: If the type is unsupported or conversion fails.
    """
    value_type_class = _XSD_TYPES.get(value_type_str)

    if value_type_class is None:
        valid_types = ", ".join(_XSD_TYPES.keys())
        raise InvalidFieldException(
            detail=(
                f"Invalid valueType '{value_type_str}' for value '{value}'. "
                f"Supported types are: {valid_types}"
            )
        )

    try:
        model.datatypes.from_xsd(value, type_=value_type_class)
    except ValueError as e:
        raise InvalidFieldException(
            detail=(
                f"Error converting '{value}' to type '{value_type_str}' "
                f"(Constraint AASd-020): {e}."
            )
        ) from e


def validate_children_id_short(elements, container: str) -> None:
    """Constraint AASd-117.

    idShort of non-identifiable Referables not being a direct child of a
    SubmodelElementList shall be specified. Containers other than
    SubmodelElementList call this for their direct children.

    :param elements: Child elements (model instances or serialized dicts).
    :param container: Name of the container, used in the error message.
    :raises InvalidFieldException: If a child has no idShort.
    """
    for index, elem in enumerate(elements or []):
        if isinstance(elem, dict):
            id_short = elem.get("idShort") or elem.get("id_short")
        else:
            id_short = getattr(elem, "id_short", None)
        if not id_short:
            raise InvalidFieldException(
                detail=(
                    f"Element at position {index} of {container} has no idShort. "
                    "idShort is mandatory for all Referables except direct children "
                    "of a SubmodelElementList (Constraint AASd-117)."
                )
            )


_OPERATION_VARIABLE_KEYS = ("inputVariables", "outputVariables", "inoutputVariables")


def _as_dict(elem) -> dict:
    return elem if isinstance(elem, dict) else elem.model_dump(by_alias=True)


def iter_submodel_elements(elements, in_operation_variable: bool = False):
    """Walk a tree of SubmodelElements, depth first.

    :param elements: Elements (model instances or serialized dicts).
    :param in_operation_variable: True when ``elements`` already sit inside an OperationVariable.
    :return: Generator of ``(element dict, inside an OperationVariable)``.
    """
    for elem in elements or []:
        elem = _as_dict(elem)
        if not isinstance(elem, dict) or "modelType" not in elem:
            continue  # e.g. the LangStringSet items of a MultiLanguageProperty value
        yield elem, in_operation_variable
        for key in ("value", "statements", "annotations"):
            children = elem.get(key)
            if isinstance(children, list):
                yield from iter_submodel_elements(children, in_operation_variable)
        for key in _OPERATION_VARIABLE_KEYS:
            values = [var.get("value") for var in map(_as_dict, elem.get(key) or [])]
            yield from iter_submodel_elements(values, True)


def validate_list_has_one_element(elem: dict, where: str) -> None:
    """Constraint AASd-138.

    A SubmodelElementList within a Submodel of kind=Template or as part of an
    OperationVariable shall have exactly one element.

    :param elem: Serialized SubmodelElement; anything but a SubmodelElementList passes.
    :param where: Context for the error message.
    :raises InvalidFieldException: If the list does not have exactly one element.
    """
    if elem.get("modelType") != "SubmodelElementList":
        return
    count = len(elem.get("value") or [])
    if count != 1:
        raise InvalidFieldException(
            detail=(
                f"SubmodelElementList '{elem.get('idShort')}' {where} has {count} elements; "
                "it shall have exactly one (Constraint AASd-138)."
            )
        )


def validate_template_qualifiers(elem: dict) -> None:
    """Constraint AASd-129.

    A SubmodelElement with a Qualifier of kind TemplateQualifier shall be part of a Submodel
    of kind Template. Exception: the SubmodelElement is part of an OperationVariable.
    Callers only pass elements of non-template Submodels outside OperationVariables.

    :param elem: Serialized SubmodelElement.
    :raises InvalidFieldException: If the element carries a TemplateQualifier.
    """
    for qualifier in elem.get("qualifiers") or []:
        if qualifier.get("kind") == "TemplateQualifier":
            raise InvalidFieldException(
                detail=(
                    f"SubmodelElement '{elem.get('idShort')}' has the TemplateQualifier "
                    f"'{qualifier.get('type')}' but its Submodel is not of kind Template "
                    "(Constraint AASd-129)."
                )
            )
