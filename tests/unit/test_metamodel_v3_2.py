"""Metamodel changes from AAS V3.0 to V3.2 (IDTA-01001 change notes)."""
import pytest
from pydantic import ValidationError

from faaster.aas_metamodel.models.administrative_information import (
    AdministrativeInformation,
)
from faaster.aas_metamodel.models.annotated_relationship_element import (
    AnnotatedRelationshipElement,
)
from faaster.aas_metamodel.models.asset_kind import AssetKind
from faaster.aas_metamodel.models.basic_event_element import BasicEventElement
from faaster.aas_metamodel.models.embedded_data_specification import (
    EmbeddedDataSpecification,
)
from faaster.aas_metamodel.models.entity import Entity
from faaster.aas_metamodel.models.file import File
from faaster.aas_metamodel.models.key import Key
from faaster.aas_metamodel.models.property import Property
from faaster.aas_metamodel.models.reference import Reference
from faaster.aas_metamodel.models.relationship_element import RelationshipElement
from faaster.aas_metamodel.models.submodel import Submodel


def _ref(*keys, type_="ExternalReference"):
    return {"type": type_, "keys": [{"type": t, "value": v} for t, v in keys]}


GLOBAL = _ref(("GlobalReference", "https://example.com/x"))


def _prop(id_short="Prop", qualifiers=None):
    prop = {"modelType": "Property", "idShort": id_short, "valueType": "xs:string", "value": "x"}
    if qualifiers is not None:
        prop["qualifiers"] = qualifiers
    return prop


def _qualifier(type_="q", kind="ConceptQualifier"):
    return {"type": type_, "kind": kind, "valueType": "xs:string", "value": "v"}


def _list(id_short="Items", n=1):
    return {
        "modelType": "SubmodelElementList",
        "idShort": id_short,
        "typeValueListElement": "Property",
        "valueTypeListElement": "xs:string",
        "value": [{"modelType": "Property", "valueType": "xs:string"} for _ in range(n)],
    }


def _operation(*inputs):
    return {
        "modelType": "Operation",
        "idShort": "Op",
        "inputVariables": [{"value": v} for v in inputs],
    }


def _submodel(*elements, kind=None):
    sm = {"modelType": "Submodel", "id": "https://example.com/sm/1", "idShort": "Sm",
          "submodelElements": list(elements)}
    if kind:
        sm["kind"] = kind
    return sm


# Fields and enums -------------------------------------------------------------------------

def test_asset_kind_role_and_batch():
    assert AssetKind("Role") is AssetKind.ROLE
    assert AssetKind("Batch") is AssetKind.BATCH


def test_administrative_information_created_and_updated_at():
    info = AdministrativeInformation(
        version="1", createdAt="2026-01-02T03:04:05Z", updatedAt="2026-02-03T04:05:06+01:00"
    )
    assert info.created_at.year == 2026
    assert info.updated_at.utcoffset().total_seconds() == 3600
    with pytest.raises(ValidationError):
        AdministrativeInformation(createdAt="2026-01-02T03:04:05")  # no time zone


def test_entity_type_is_optional_and_aasd_014_only_for_self_managed():
    assert Entity(idShort="Ent").entity_type is None
    # V3.0 rejected asset ids on a co-managed entity; V3.2 does not
    Entity(idShort="Ent", entityType="CoManagedEntity", globalAssetId="https://example.com/a")
    with pytest.raises(Exception, match="AASd-014"):
        Entity(idShort="Ent", entityType="SelfManagedEntity")


@pytest.mark.parametrize("cls", [RelationshipElement, AnnotatedRelationshipElement])
def test_relationship_first_and_second_are_optional(cls):
    rel = cls(idShort="Rel")
    assert rel.first is None and rel.second is None


def test_basic_event_last_update_is_utc_datetime():
    base = {"idShort": "Ev", "observed": _ref(("Submodel", "https://example.com/sm/1"),
                                               type_="ModelReference"),
            "direction": "output", "state": "on"}
    ev = BasicEventElement(**base, lastUpdate="2026-01-02T03:04:05Z")
    assert ev.last_update.year == 2026
    with pytest.raises(ValidationError):
        BasicEventElement(**base, lastUpdate="yesterday")
    with pytest.raises(Exception, match="UTC"):
        BasicEventElement(**base, lastUpdate="2026-01-02T03:04:05+01:00")


def test_embedded_data_specification_requires_data_specification():
    with pytest.raises(ValidationError):
        EmbeddedDataSpecification()
    assert EmbeddedDataSpecification(dataSpecification=GLOBAL).data_specification is not None


def test_identifier_length():
    Key(type="GlobalReference", value="x" * 2048)
    for value in ("", "x" * 2049, "https://example.com/" + "x" * 2048):
        with pytest.raises(Exception, match="2048"):
            Key(type="GlobalReference", value=value)


def test_content_type_length():
    File(idShort="Fi", contentType="a" * 128)
    with pytest.raises(ValidationError):
        File(idShort="Fi", contentType="a" * 129)


# Constraints ------------------------------------------------------------------------------

def test_aasd_021_unique_qualifier_type():
    Property(**_prop(qualifiers=[_qualifier("a"), _qualifier("b")]))
    with pytest.raises(Exception, match="AASd-021"):
        Property(**_prop(qualifiers=[_qualifier("a"), _qualifier("a")]))


def test_aasd_137_no_aas_referables_in_external_reference():
    Reference(**_ref(("GlobalReference", "https://a"), ("FragmentReference", "f")))
    with pytest.raises(Exception, match="AASd-137"):
        Reference(**_ref(("GlobalReference", "https://a"), ("Property", "p"),
                         ("GlobalReference", "https://b")))


def test_aasd_138_template_list_has_exactly_one_element():
    Submodel(**_submodel(_list(n=1), kind="Template"))
    Submodel(**_submodel(_list(n=3)))  # instance: any size
    for n in (0, 2):
        with pytest.raises(Exception, match="AASd-138"):
            Submodel(**_submodel(_list(n=n), kind="Template"))


def test_aasd_138_list_in_operation_variable_has_exactly_one_element():
    Submodel(**_submodel(_operation(_list(n=1))))
    with pytest.raises(Exception, match="AASd-138"):
        Submodel(**_submodel(_operation(_list(n=2))))


def test_aasd_129_template_qualifier_only_in_template_submodel():
    tq = [_qualifier("Multiplicity", "TemplateQualifier")]
    Submodel(**_submodel(_prop(qualifiers=tq), kind="Template"))
    with pytest.raises(Exception, match="AASd-129"):
        Submodel(**_submodel(_prop(qualifiers=tq)))
    nested = {"modelType": "SubmodelElementCollection", "idShort": "Coll",
              "value": [_prop(qualifiers=tq)]}
    with pytest.raises(Exception, match="AASd-129"):
        Submodel(**_submodel(nested))


def test_aasd_129_exception_for_operation_variables():
    tq = [_qualifier("Multiplicity", "TemplateQualifier")]
    Submodel(**_submodel(_operation(_prop(qualifiers=tq))))
