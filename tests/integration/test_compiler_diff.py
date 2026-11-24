"""The compiled ModelGraph equals the address space the asyncua server builds (RQ1)."""
import json
from pathlib import Path

import pytest

from faaster.compiler import ModelGraph
from faaster.compiler.diff import diff

TESTS = Path(__file__).resolve().parent.parent

# Models of the test corpus that the loader accepts and that create submodel nodes
CORPUS = [
    TESTS / "json_aas_samples" / "aasx-download-api.json",
    TESTS / "json_aas_samples" / "SchneiderElectric_Light.json",
    TESTS / "json-models" / "original-operation-maximal.json",
    TESTS / "json-models" / "original-capability-maximal.json",
    TESTS / "json-models" / "compiler-coverage.json",
]


@pytest.mark.parametrize("model", CORPUS, ids=lambda p: p.name)
async def test_graph_matches_server(model):
    assert await diff(str(model)) == []


async def test_render_lists_nodes_and_bindings(tmp_path):
    # Operations bind by submodel idShort, which this corpus model lacks
    data = json.loads((TESTS / "json-models" / "original-operation-maximal.json").read_text())
    data["submodels"][0]["idShort"] = "Robot"
    model = tmp_path / "model.json"
    model.write_text(json.dumps(data))
    graph = await ModelGraph.compile(str(model))
    text = graph.render()
    assert text.startswith(f"NODES ({len(graph.nodes)})")
    assert "[    1] Environment  Folder" in text
    assert "PiXO1wyHierk()  Method" in text
    assert f"BINDINGS ({len(graph.bindings)})" in text
    assert len(graph.bindings) == 1
    assert "Robot.PiXO1wyHierk" in text
