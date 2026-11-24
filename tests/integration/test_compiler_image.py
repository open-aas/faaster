"""Model image format v1: the writer and the reader round-trip a ModelGraph."""
import json
import struct
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from faaster.compiler import ModelGraph
from faaster.compiler.graph import normalize
from faaster.compiler.image_format import CRC_OFFSET, HEADER, NODE, ReferenceType
from faaster.compiler.reader import ImageError, read_image
from faaster.compiler.recording import NodeClass, RecordingAddressSpace
from faaster.compiler.writer import binding_signature, reference_type, write_image
from faaster.interfaces.types import FaasterLocalizedText, FaasterVariantType, MethodArgument

from .test_compiler_diff import CORPUS, TESTS


async def _operation_model(tmp_path) -> Path:
    # Operations bind by submodel idShort, which this corpus model lacks
    data = json.loads((TESTS / "json-models" / "original-operation-maximal.json").read_text())
    data["submodels"][0]["idShort"] = "Robot"
    model = tmp_path / "model.json"
    model.write_text(json.dumps(data))
    return model


def _assert_same(a: ModelGraph, b: ModelGraph) -> None:
    # The parser names some nodes with a str Enum (e.g. KeyTypes.SUBMODEL); OPC UA
    # encodes its value ("Submodel"), which is what the image stores.
    for node in a.nodes:
        node.browse_name = normalize(node.browse_name)
    assert b.render() == a.render()
    assert b.views() == a.views()
    assert b.hda == a.hda
    assert b.bindings == a.bindings


@pytest.mark.parametrize("model", CORPUS, ids=lambda p: p.name)
async def test_round_trip(model):
    graph = await ModelGraph.compile(str(model))
    source = model.read_bytes()
    image = write_image(graph, model.stem, source)
    info, back = read_image(image)
    _assert_same(graph, back)
    assert info.model_id == model.stem
    assert info.size == len(image)
    # deterministic: same input, same bytes
    assert write_image(graph, model.stem, source) == image


async def test_round_trip_bindings(tmp_path):
    graph = await ModelGraph.compile(str(await _operation_model(tmp_path)))
    assert len(graph.bindings) == 1
    _, back = read_image(write_image(graph, "robot", b""))
    _assert_same(graph, back)


async def test_round_trip_crafted_values():
    space = RecordingAddressSpace()
    root = await space.add_folder(space.objects, "Root")
    values = {
        "Bytes": b"\x00\x01\xff",
        "Time": datetime(2026, 11, 24, 12, 30, 15, 123456, tzinfo=timezone.utc),
        "Text": FaasterLocalizedText("Hallo", "de"),
        "NoLocale": FaasterLocalizedText("x", None),
        "Ints": [1, -2, 2**40],
        "Doubles": [0.5, -1e300],
        "Strings": ["a", "", "ç"],
        "Empty": [],
        "Flag": True,
        "Nothing": None,
    }
    for name, value in values.items():
        await space.add_variable(root, name, value, writable=name == "Flag")
    await space.add_property(root, "Prop", "p")
    await space.add_method(
        root, "Call", lambda: None,
        [MethodArgument("x", FaasterVariantType.Double, "in", [3], 1)],
        [MethodArgument("ok", FaasterVariantType.Boolean)],
    )
    graph = ModelGraph(space.nodes, [], [])
    _, back = read_image(write_image(graph, "crafted", b""))
    _assert_same(graph, back)
    read = {n.browse_name: n.value for n in back.nodes}
    for name, value in values.items():
        assert read[name] == value


async def test_corruption_is_detected():
    graph = await ModelGraph.compile(str(CORPUS[-1]))
    image = write_image(graph, "coverage", b"")

    flipped = bytearray(image)
    flipped[-1] ^= 0xFF
    with pytest.raises(ImageError, match="CRC32"):
        read_image(bytes(flipped))

    with pytest.raises(ImageError, match="magic"):
        read_image(b"XXXX" + image[4:])

    bumped = bytearray(image)
    struct.pack_into("<H", bumped, 4, 2)
    with pytest.raises(ImageError, match="version"):
        read_image(bytes(bumped))

    with pytest.raises(ImageError, match="Size"):
        read_image(image[:-4])

    # a valid CRC over a wrong layout is still a CRC: only the field is excluded
    assert struct.unpack_from("<I", image, CRC_OFFSET)[0] != 0


async def test_signature_ignores_names_but_not_types():
    async def signature(args):
        space = RecordingAddressSpace()
        method = await space.add_method(space.objects, "M", lambda: None, args, [])
        return binding_signature(method)

    base = await signature([MethodArgument("speed", FaasterVariantType.Double)])
    renamed = await signature([MethodArgument("velocity", FaasterVariantType.Double, "doc")])
    retyped = await signature([MethodArgument("speed", FaasterVariantType.Float)])
    array = await signature([MethodArgument("speed", FaasterVariantType.Double, "", [2], 1)])
    assert base == renamed
    assert len({base, retyped, array}) == 3


async def test_reference_types_match_server():
    """The reference stored per node equals the one asyncua creates from the parent."""
    from asyncua import Server, ua

    from faaster.compiler.graph import FAASTER_NAMESPACE_URI
    from faaster.parser import AASParser, NodeRegistry
    from faaster.parser.element_creator import build_element_creator
    from faaster.infra.address_space import AddressSpaceAdapter

    model = CORPUS[-1]
    graph = await ModelGraph.compile(str(model))
    expected = {
        ReferenceType.ORGANIZES: ua.ObjectIds.Organizes,
        ReferenceType.HAS_COMPONENT: ua.ObjectIds.HasComponent,
        ReferenceType.HAS_PROPERTY: ua.ObjectIds.HasProperty,
    }

    server = Server()
    await server.init()
    idx = await server.register_namespace(FAASTER_NAMESPACE_URI)
    space = AddressSpaceAdapter(server)
    space.set_namespace(FAASTER_NAMESPACE_URI)
    await AASParser(space, build_element_creator(), NodeRegistry()).parse(str(model))

    paths = graph.paths()
    checked = 0

    async def walk(node, prefix, seen):
        nonlocal checked
        refs = await node.get_references(
            refs=ua.ObjectIds.HierarchicalReferences, direction=ua.BrowseDirection.Forward,
            includesubtypes=True,
        )
        for ref in refs:
            if ref.NodeId.NamespaceIndex != idx:
                continue
            base = f"{prefix}/{ref.BrowseName.Name}"
            seen[base] = seen.get(base, 0) + 1
            path = base if seen[base] == 1 else f"{base}#{seen[base]}"
            recorded = paths[path]
            assert expected[reference_type(recorded)] == ref.ReferenceTypeId.Identifier, path
            checked += 1
            await walk(server.get_node(ref.NodeId), path, seen)

    await walk(server.nodes.objects, "", {})
    assert checked == len(graph.nodes)


def test_layout_sizes():
    assert HEADER.size == 64
    assert NODE.size == 36
