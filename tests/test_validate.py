import json
import subprocess
import sys

import pytest

from interact.format import graph_from_data, load_graph, save_graph
from interact.model import Endpoint, Graph, Link, Node, NodeType, PortSpec
from interact.registry import DEFAULT_REGISTRY
from interact.validate import validate_graph


def valid_data():
    return {
        "format_version": 1,
        "nodes": [
            {
                "id": "source",
                "type": "pdf_source",
                "type_version": 1,
                "name": "Source",
                "params": {"path": "sample.pdf", "sha256": None},
            },
            {
                "id": "extract",
                "type": "extract_text",
                "type_version": 1,
                "name": "Extract",
                "params": {},
            },
            {
                "id": "viewer",
                "type": "viewer",
                "type_version": 1,
                "name": "View",
                "params": {},
            },
        ],
        "links": [
            {
                "from": {"node": "source", "port": "document"},
                "to": {"node": "extract", "port": "document"},
            },
            {
                "from": {"node": "extract", "port": "text"},
                "to": {"node": "viewer", "port": "content"},
            },
        ],
    }


def valid_graph():
    return graph_from_data(valid_data())


def test_valid_graph_has_no_errors():
    assert validate_graph(valid_graph()) == []


def test_ui_positions_validate_even_for_unknown_node_ids():
    data = valid_data()
    data["ui"] = {
        "nodes": {
            "source": {"pos": [1.5, -2]},
            "not-in-graph": {"pos": [0, 0]},
        }
    }

    assert validate_graph(graph_from_data(data)) == []


@pytest.mark.parametrize(
    "ui",
    [
        None,
        [],
        {},
        {"other": {}},
        {"nodes": []},
        {"nodes": {"source": None}},
        {"nodes": {"source": {}}},
        {"nodes": {"source": {"pos": [1]}}},
        {"nodes": {"source": {"pos": [1, 2, 3]}}},
        {"nodes": {"source": {"pos": [True, 2]}}},
        {"nodes": {"source": {"pos": [1, float("nan")]}}},
        {"nodes": {"source": {"pos": [1, float("inf")]}}},
        {"nodes": {"source": {"pos": [1, 2], "other": 3}}},
        {"nodes": {"source": {"pos": "1,2"}}},
    ],
)
def test_invalid_ui_shapes_are_rejected(ui):
    data = valid_data()
    data["ui"] = ui

    assert validate_graph(graph_from_data(data))


def test_duplicate_node_ids_are_reported():
    data = valid_data()
    data["nodes"][1]["id"] = "source"
    errors = validate_graph(graph_from_data(data))
    assert any("duplicate id" in error for error in errors)


@pytest.mark.parametrize(
    ("node_type", "version", "expected"),
    [
        ("not_registered", 1, "unknown type"),
        ("viewer", 2, "does not match viewer version"),
    ],
)
def test_unknown_type_and_version_are_reported(node_type, version, expected):
    data = valid_data()
    data["nodes"][2]["type"] = node_type
    data["nodes"][2]["type_version"] = version
    assert any(expected in error for error in validate_graph(graph_from_data(data)))


def test_missing_wrong_type_and_unknown_params_are_reported():
    data = valid_data()
    data["nodes"][0]["params"] = {"unrecognized": True}
    errors = validate_graph(graph_from_data(data))
    assert any("missing required param 'path'" in error for error in errors)
    assert any("unknown param 'unrecognized'" in error for error in errors)

    data["nodes"][0]["params"] = {"path": 42}
    errors = validate_graph(graph_from_data(data))
    assert any("param 'path' must be str" in error for error in errors)


def test_unknown_json_keys_are_reported_at_each_level():
    data = valid_data()
    data["extra_root"] = True
    data["nodes"][0]["extra_node"] = True
    data["links"][0]["extra_link"] = True
    data["links"][0]["from"]["extra_endpoint"] = True
    errors = validate_graph(graph_from_data(data))
    assert any("graph: unknown key 'extra_root'" in error for error in errors)
    assert any("unknown key 'extra_node'" in error for error in errors)
    assert any("unknown key 'extra_link'" in error for error in errors)
    assert any("unknown key 'extra_endpoint'" in error for error in errors)


def test_link_must_refer_to_existing_nodes_and_ports_and_correct_directions():
    data = valid_data()
    data["links"] = [
        {
            "from": {"node": "missing", "port": "document"},
            "to": {"node": "viewer", "port": "missing"},
        },
        {
            "from": {"node": "viewer", "port": "content"},
            "to": {"node": "extract", "port": "text"},
        },
    ]
    errors = validate_graph(graph_from_data(data))
    assert any("from node 'missing' does not exist" in error for error in errors)
    assert any("viewer.content' is not an output port" in error for error in errors)
    assert any("extract.text' is not an input port" in error for error in errors)


def test_socket_types_must_match():
    data = valid_data()
    data["links"][0]["to"]["node"] = "viewer"
    data["links"][0]["to"]["port"] = "content"
    errors = validate_graph(graph_from_data(data))
    assert any("socket type mismatch" in error for error in errors)


def test_list_port_cardinality_must_match_even_when_data_type_matches():
    registry = dict(DEFAULT_REGISTRY)
    registry["list_source"] = NodeType(
        type_id="list_source",
        version=1,
        outputs=(PortSpec("items", "Image", "list"),),
    )
    registry["single_sink"] = NodeType(
        type_id="single_sink",
        version=1,
        inputs=(PortSpec("item", "Image"),),
    )
    graph = Graph(
        format_version=1,
        nodes=[
            Node(id="source", type="list_source", type_version=1, name="Source"),
            Node(id="sink", type="single_sink", type_version=1, name="Sink"),
        ],
        links=[
            Link(Endpoint("source", "items"), Endpoint("sink", "item")),
        ],
    )

    errors = validate_graph(graph, registry)

    assert any("list output" in error and "single input" in error for error in errors)


def test_single_port_cannot_connect_to_list_input():
    registry = dict(DEFAULT_REGISTRY)
    registry["single_source"] = NodeType(
        type_id="single_source",
        version=1,
        outputs=(PortSpec("item", "Image"),),
    )
    registry["list_sink"] = NodeType(
        type_id="list_sink",
        version=1,
        inputs=(PortSpec("items", "Image", "list"),),
    )
    graph = Graph(
        format_version=1,
        nodes=[
            Node(id="source", type="single_source", type_version=1, name="Source"),
            Node(id="sink", type="list_sink", type_version=1, name="Sink"),
        ],
        links=[
            Link(Endpoint("source", "item"), Endpoint("sink", "items")),
        ],
    )

    errors = validate_graph(graph, registry)

    assert any("single output" in error and "list input" in error for error in errors)


def test_input_accepts_only_one_link_and_output_can_fan_out():
    data = valid_data()
    data["nodes"].append(
        {
            "id": "viewer2",
            "type": "viewer",
            "type_version": 1,
            "name": "View again",
            "params": {},
        }
    )
    data["links"].append(
        {
            "from": {"node": "extract", "port": "text"},
            "to": {"node": "viewer2", "port": "content"},
        }
    )
    assert validate_graph(graph_from_data(data)) == []

    data["links"].append(
        {
            "from": {"node": "extract", "port": "text"},
            "to": {"node": "viewer", "port": "content"},
        }
    )
    errors = validate_graph(graph_from_data(data))
    assert any("input port 'content' has multiple links" in error for error in errors)


def test_every_input_must_be_connected():
    data = valid_data()
    data["links"].pop()
    errors = validate_graph(graph_from_data(data))
    assert any("node 'viewer': input port 'content' is not connected" == error for error in errors)


def test_cycle_detection_uses_passed_registry():
    registry = dict(DEFAULT_REGISTRY)
    registry["test_node"] = NodeType(
        type_id="test_node",
        version=1,
        inputs=(PortSpec("in", "Signal"),),
        outputs=(PortSpec("out", "Signal"),),
    )
    graph = Graph(
        format_version=1,
        nodes=[
            Node(id="a", type="test_node", type_version=1, name="A", params={}),
            Node(id="b", type="test_node", type_version=1, name="B", params={}),
        ],
        links=[
            Link(
                source=Endpoint("a", "out"),
                target=Endpoint("b", "in"),
            ),
            Link(
                source=Endpoint("b", "out"),
                target=Endpoint("a", "in"),
            ),
        ],
    )
    errors = validate_graph(graph, registry)
    assert any("cycle detected involving nodes: a, b" == error for error in errors)


def test_duplicate_id_keeps_first_nodes_type_for_link_validation():
    data = valid_data()
    data["nodes"][1]["id"] = "source"
    data["nodes"][1]["type"] = "viewer"
    data["nodes"][1]["params"] = {}
    errors = validate_graph(graph_from_data(data))
    assert any("duplicate id" in error for error in errors)
    assert not any("'source.document' is not an output port" in error for error in errors)


def test_cycle_error_excludes_downstream_nodes():
    registry = {
        "test_node": NodeType(
            type_id="test_node",
            version=1,
            inputs=(PortSpec("in", "Signal"),),
            outputs=(PortSpec("out", "Signal"),),
        )
    }
    graph = Graph(
        format_version=1,
        nodes=[
            Node(id="a", type="test_node", type_version=1, name="A", params={}),
            Node(id="b", type="test_node", type_version=1, name="B", params={}),
            Node(id="downstream", type="test_node", type_version=1, name="C", params={}),
        ],
        links=[
            Link(Endpoint("a", "out"), Endpoint("b", "in")),
            Link(Endpoint("b", "out"), Endpoint("a", "in")),
            Link(Endpoint("b", "out"), Endpoint("downstream", "in")),
        ],
    )
    errors = validate_graph(graph, registry)
    assert "cycle detected involving nodes: a, b" in errors


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (field, value)
        for field in (
            "node_id",
            "node_type",
            "node_name",
            "from_node",
            "to_node",
            "from_port",
            "to_port",
        )
        for value in (["bad"], {"bad": "value"}, 42, None)
    ],
)
def test_unhashable_and_invalid_identity_values_never_raise(field, value):
    data = valid_data()
    if field == "node_id":
        data["nodes"][0]["id"] = value
    elif field == "node_type":
        data["nodes"][0]["type"] = value
    elif field == "node_name":
        data["nodes"][0]["name"] = value
    elif field == "from_node":
        data["links"][0]["from"]["node"] = value
    elif field == "to_node":
        data["links"][0]["to"]["node"] = value
    elif field == "from_port":
        data["links"][0]["from"]["port"] = value
    else:
        data["links"][0]["to"]["port"] = value

    errors = validate_graph(graph_from_data(data))
    assert errors


def test_cli_unhashable_values_are_invalid_graph_not_traceback(tmp_path):
    data = valid_data()
    data["links"][0]["from"]["port"] = ["document"]
    path = tmp_path / "unhashable.interact"
    path.write_text(json.dumps(data), encoding="utf-8")

    result = invoke_cli(path)
    assert result.returncode == 1
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({}, "missing required key 'format_version'"),
        ({"format_version": 1, "nodes": {}, "links": []}, "graph.nodes must be a JSON array"),
        ({"format_version": 1, "nodes": [], "links": [] , "extra": 1}, "unknown key 'extra'"),
    ],
)
def test_graph_structure_and_version_are_validated(data, message):
    assert any(message in error for error in validate_graph(graph_from_data(data)))


def test_load_save_load_preserves_equal_graph(tmp_path):
    input_path = tmp_path / "source.interact"
    output_path = tmp_path / "saved.interact"
    input_path.write_text(json.dumps(valid_data()), encoding="utf-8")
    graph = load_graph(input_path)
    save_graph(graph, output_path)
    assert load_graph(output_path) == graph


def test_load_save_round_trip_preserves_ui_positions(tmp_path):
    data = valid_data()
    data["ui"] = {"nodes": {"source": {"pos": [12.5, -4]}}}
    input_path = tmp_path / "source.interact"
    output_path = tmp_path / "saved.interact"
    input_path.write_text(json.dumps(data), encoding="utf-8")

    graph = load_graph(input_path)
    assert validate_graph(graph) == []
    save_graph(graph, output_path)

    assert json.loads(output_path.read_text(encoding="utf-8")) == data
    assert load_graph(output_path) == graph


def invoke_cli(path):
    return subprocess.run(
        [sys.executable, "-m", "interact", "validate", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_valid_exit_code_and_output():
    result = invoke_cli("examples/valid.interact")
    assert result.returncode == 0
    assert result.stdout.strip() == "OK"
    assert result.stderr == ""


def test_cli_invalid_graph_exit_code_and_errors():
    result = invoke_cli("examples/wrong_type.interact")
    assert result.returncode == 1
    assert "socket type mismatch" in result.stderr
    assert "n1.document" in result.stderr
    assert "n3.content" in result.stderr


def test_cli_missing_file_exit_code_without_traceback(tmp_path):
    result = invoke_cli(tmp_path / "absent.interact")
    assert result.returncode == 2
    assert "File not found" in result.stderr
    assert "Traceback" not in result.stderr


def test_cli_invalid_json_exit_code_without_traceback(tmp_path):
    path = tmp_path / "invalid.interact"
    path.write_text("{", encoding="utf-8")
    result = invoke_cli(path)
    assert result.returncode == 2
    assert "Invalid JSON" in result.stderr
    assert "Traceback" not in result.stderr


def test_cli_invalid_json_encoding_exit_code_without_traceback(tmp_path):
    path = tmp_path / "invalid-encoding.interact"
    path.write_bytes(b"\xff")
    result = invoke_cli(path)
    assert result.returncode == 2
    assert "Invalid JSON encoding" in result.stderr
    assert "Traceback" not in result.stderr
