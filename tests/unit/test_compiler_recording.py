"""RecordingAddressSpace reproduces the asyncua rules the compiled graph depends on."""
import pytest

from faaster.compiler.recording import (
    ARGUMENT_DATA_TYPE,
    NULL_DATA_TYPE,
    NodeClass,
    RecordingAddressSpace,
    TypeDefinition,
    infer_data_type,
)
from faaster.interfaces.types import FaasterLocalizedText, FaasterVariantType, MethodArgument


@pytest.mark.parametrize("value, expected", [
    (None, NULL_DATA_TYPE),
    (True, "Boolean"),
    (1, "Int64"),
    (1.5, "Double"),
    ("x", "String"),
    (b"x", "ByteString"),
    ([], NULL_DATA_TYPE),
    ([2, 3], "Int64"),
    (FaasterLocalizedText("a", "en"), "LocalizedText"),
])
def test_infer_data_type(value, expected):
    assert infer_data_type(value) == expected


def test_infer_data_type_rejects_unknown():
    with pytest.raises(TypeError):
        infer_data_type(object())


async def test_nodes_are_indexed_in_creation_order():
    space = RecordingAddressSpace()
    objects = await space.get_objects_node()
    env = await space.add_folder(objects, "Environment")
    aas = await space.add_object(env, "Robot")
    assert [n.index for n in space.nodes] == [1, 2]
    assert aas.parent is env and env.parent is objects
    assert env.type_definition is TypeDefinition.FOLDER
    assert aas.type_definition is TypeDefinition.BASE_OBJECT
    assert await space.get_node("i=2") is aas


async def test_variable_rank_type_and_access():
    space = RecordingAddressSpace()
    root = await space.get_objects_node()
    scalar = await space.add_variable(root, "S", 1.0, writable=True)
    array = await space.add_variable(root, "A", [1, 2], is_array=True)
    plain_list = await space.add_variable(root, "L", [1, 2])
    typed_none = await space.add_variable(root, "N", None, FaasterVariantType.String)
    assert (scalar.data_type, scalar.value_rank, scalar.writable) == ("Double", -1, True)
    assert (array.value_rank, plain_list.value_rank) == (1, 0)
    assert typed_none.data_type == "String"
    assert scalar.node_class is NodeClass.VARIABLE


async def test_duplicate_name_is_renamed_only_against_properties():
    space = RecordingAddressSpace()
    root = await space.get_objects_node()
    await space.add_object(root, "X")
    second = await space.add_object(root, "X")
    assert second.browse_name == "X"  # duplicate objects are allowed by asyncua

    await space.add_property(root, "P", 1)
    await space.add_property(root, "P_2", 2)
    renamed = await space.add_property(root, "P", 3)
    assert renamed.browse_name == "P_3"


async def test_method_argument_properties():
    space = RecordingAddressSpace()
    root = await space.get_objects_node()
    arg = MethodArgument(name="a", variant_type=FaasterVariantType.Int32)
    with_args = await space.add_method(root, "Run", lambda: None, [arg], [])
    no_args = await space.add_method(root, "Stop", lambda: None)
    assert [c.browse_name for c in with_args.children] == ["InputArguments"]
    inputs = with_args.children[0]
    assert (inputs.data_type, inputs.value_rank, inputs.arguments) == (ARGUMENT_DATA_TYPE, 0, [arg])
    assert no_args.children == []
