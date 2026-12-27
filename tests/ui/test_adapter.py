import json
from pathlib import Path

import pytest

from interact.ui import adapter
from interact.ui.adapter import Graph, can_connect, connection_error, dumps, load_file, loads, save_file


def make_graph():
    graph = Graph()
    source = graph.add_node("pdf_source", (0.0, 0.0))
    extractor = graph.add_node("extract_text", (1.0, 0.0))
    viewer = graph.add_node("viewer", (2.0, 0.0))
    second_extractor = graph.add_node("extract_text", (1.0, 1.0))
    return graph, source, extractor, viewer, second_extractor


def test_matching_types_can_connect():
    graph, source, extractor, *_ = make_graph()
    assert can_connect(source.outputs[0], extractor.inputs[0], graph.links)
    assert connection_error(source.outputs[0], extractor.inputs[0], graph.links) is None


def test_different_types_are_refused():
    graph, source, _, viewer, *_ = make_graph()
    assert not can_connect(source.outputs[0], viewer.inputs[0], graph.links)
    assert "Type mismatch" in connection_error(source.outputs[0], viewer.inputs[0], graph.links)


def test_single_input_refuses_a_second_link():
    graph, source, extractor, _, second_extractor = make_graph()
    graph.connect(source.outputs[0], extractor.inputs[0])
    assert not can_connect(source.outputs[0], extractor.inputs[0], graph.links)
    assert "accepts one connection" in connection_error(source.outputs[0], extractor.inputs[0], graph.links)
    assert can_connect(source.outputs[0], second_extractor.inputs[0], graph.links)


def test_merge_input_accepts_multiple_links():
    graph = Graph()
    first = graph.add_node("extract_text", (0.0, 0.0))
    second = graph.add_node("extract_text", (0.0, 1.0))
    merge = graph.add_node("merge", (1.0, 0.0))
    graph.connect(first.outputs[0], merge.inputs[0])
    assert can_connect(second.outputs[0], merge.inputs[0], graph.links)


def test_self_connection_is_rejected_as_a_cycle():
    graph = Graph.empty()
    node = graph.add_node("merge", (0.0, 0.0))

    assert graph.connection_error(node.outputs[0], node.inputs[0]) == "Connections cannot create a cycle."
    with pytest.raises(ValueError, match="cycle"):
        graph.connect(node.outputs[0], node.inputs[0])


def test_connection_that_closes_a_multi_node_cycle_is_rejected():
    graph = Graph.empty()
    first = graph.add_node("merge", (0.0, 0.0))
    second = graph.add_node("merge", (1.0, 0.0))
    third = graph.add_node("merge", (2.0, 0.0))
    graph.connect(first.outputs[0], second.inputs[0])
    graph.connect(second.outputs[0], third.inputs[0])

    error = graph.connection_error(third.outputs[0], first.inputs[0])

    assert error == "Connections cannot create a cycle."
    assert not can_connect(
        third.outputs[0],
        first.inputs[0],
        graph.links,
        (port for node in graph.nodes for port in (*node.inputs, *node.outputs)),
    )


def test_list_port_types_are_derived_for_ui_display():
    assert adapter.NODE_TYPES["extract_images"].outputs[0].data_type == "Image (list)"
    assert adapter.NODE_TYPES["gallery"].inputs[0].data_type == "Image (list)"


def test_direction_is_checked_by_plain_rule():
    graph, source, extractor, *_ = make_graph()
    assert not can_connect(extractor.inputs[0], source.outputs[0], graph.links)


def test_interact_round_trip_preserves_params_link_order_and_positions():
    document = {
        "format_version": 1,
        "nodes": [
            {"id": "p", "type": "pdf_source", "type_version": 1, "name": "Source A", "params": {"path": "a.pdf", "sha256": None}},
            {"id": "t1", "type": "extract_text", "type_version": 1, "name": "Text A", "params": {}},
            {"id": "t2", "type": "extract_text", "type_version": 1, "name": "Text B", "params": {}},
            {"id": "m", "type": "merge", "type_version": 1, "name": "Merge", "params": {"separator": " | "}},
        ],
        "links": [
            {"from": {"node": "t2", "port": "text"}, "to": {"node": "m", "port": "texts"}},
            {"from": {"node": "t1", "port": "text"}, "to": {"node": "m", "port": "texts"}},
            {"from": {"node": "p", "port": "document"}, "to": {"node": "t1", "port": "document"}},
        ],
        "ui": {"nodes": {"p": {"pos": [21, 34]}, "t1": {"pos": [-8.5, 19]}, "t2": {"pos": [499, 0]}, "m": {"pos": [820, 90]}}},
    }
    graph = loads(json.dumps(document))
    assert graph.to_document() == document
    assert loads(dumps(graph)).to_document() == document


def test_missing_ui_uses_left_to_right_positions():
    document = {
        "format_version": 1,
        "nodes": [
            {"id": "first", "type": "viewer", "type_version": 1, "name": "One", "params": {}},
            {"id": "second", "type": "gallery", "type_version": 1, "name": "Two", "params": {}},
        ],
        "links": [],
    }
    graph = loads(json.dumps(document))
    assert [node.position for node in graph.nodes] == [(60.0, 80.0), (420.0, 80.0)]


def test_invalid_json_is_reported():
    with pytest.raises(ValueError, match="Invalid Interact JSON"):
        loads("{bad json")


def test_unknown_node_type_is_reported():
    document = {
        "format_version": 1,
        "nodes": [{"id": "x", "type": "unknown", "type_version": 1, "name": "X", "params": {}}],
        "links": [],
    }
    with pytest.raises(ValueError, match="unknown type"):
        loads(json.dumps(document))


def test_file_save_and_open_round_trip(tmp_path):
    graph = Graph()
    source = graph.add_node("pdf_source", (13.5, -9.0), params={"path": "paper.pdf", "sha256": None})
    extractor = graph.add_node("extract_text", (480.0, 70.0))
    graph.connect(source.outputs[0], extractor.inputs[0])
    path = tmp_path / "roundtrip.interact"

    save_file(graph, path)

    loaded = load_file(path)
    assert loaded.to_document() == graph.to_document()


@pytest.mark.parametrize("ui", [{}, None])
def test_present_ui_requires_nodes_object(ui):
    document = {"format_version": 1, "nodes": [], "links": [], "ui": ui}
    with pytest.raises(ValueError, match="ui"):
        loads(json.dumps(document))


def test_format_version_must_be_integer_one():
    document = {"format_version": True, "nodes": [], "links": []}
    with pytest.raises(ValueError, match="format_version"):
        loads(json.dumps(document))


@pytest.mark.parametrize(
    ("location", "record", "error"),
    [
        ("top", {"extra": True}, "unknown key"),
        ("node", {"extra": True}, "unknown key"),
        ("params", {"pdf_source": {"path": "x.pdf", "sha256": None, "extra": 1}}, "unknown param"),
        ("position", {"pos": [0, 1], "zoom": 2}, "unknown key"),
        ("ui", {"extra": True}, "unknown key"),
        ("link", {"from": {"node": "a", "port": "document"}, "to": {"node": "b", "port": "document"}, "extra": 1}, "unknown key"),
        ("endpoint", {"node": "a", "port": "document", "extra": 1}, "unknown key"),
    ],
)
def test_unknown_schema_keys_are_rejected(location, record, error):
    document = {
        "format_version": 1,
        "nodes": [
            {"id": "a", "type": "pdf_source", "type_version": 1, "name": "", "params": {"path": "x.pdf", "sha256": None}},
            {"id": "b", "type": "extract_text", "type_version": 1, "name": "", "params": {}},
        ],
        "links": [],
        "ui": {"nodes": {}},
    }
    if location == "top":
        document.update(record)
    elif location == "node":
        document["nodes"][0].update(record)
    elif location == "params":
        document["nodes"][0]["params"] = record["pdf_source"]
    elif location == "position":
        document["ui"]["nodes"]["a"] = record
    elif location == "ui":
        document["ui"].update(record)
    elif location == "endpoint":
        document["links"].append({"from": record, "to": {"node": "b", "port": "document"}})
    else:
        document["links"].append(record)
    with pytest.raises(ValueError, match=error):
        loads(json.dumps(document))


def test_extra_orphan_positions_are_ignored_and_incomplete_graph_is_allowed():
    document = {
        "format_version": 1,
        "nodes": [
            {"id": "a", "type": "extract_text", "type_version": 1, "name": "", "params": {}},
            {"id": "b", "type": "viewer", "type_version": 1, "name": "", "params": {}},
        ],
        "links": [],
        "ui": {"nodes": {"orphan": {"pos": [100, 200]}}},
    }
    graph = loads(json.dumps(document))
    assert [node.position for node in graph.nodes] == [(60.0, 80.0), (420.0, 80.0)]
    assert graph.links == []


def test_orphan_ui_entries_still_require_valid_positions():
    document = {
        "format_version": 1,
        "nodes": [],
        "links": [],
        "ui": {"nodes": {"orphan": {"pos": [float("nan"), 1]}}},
    }
    with pytest.raises(ValueError, match="finite numbers"):
        loads(json.dumps(document))


def test_names_may_be_empty_or_repeated_and_ids_must_be_unique():
    document = {
        "format_version": 1,
        "nodes": [
            {"id": "a", "type": "viewer", "type_version": 1, "name": "", "params": {}},
            {"id": "b", "type": "viewer", "type_version": 1, "name": "", "params": {}},
        ],
        "links": [],
    }
    assert [node.name for node in loads(json.dumps(document)).nodes] == ["", ""]
    document["nodes"][1]["id"] = "a"
    with pytest.raises(ValueError, match="duplicate id"):
        loads(json.dumps(document))


def test_pick_group_example_params_are_preserved():
    document = {
        "format_version": 1,
        "nodes": [
            {"id": "source", "type": "pdf_source", "type_version": 1, "name": "Image source", "params": {"path": "images.pdf", "sha256": None}},
            {"id": "scan", "type": "extract_images", "type_version": 1, "name": "Extract images", "params": {}},
            {"id": "pick", "type": "pick", "type_version": 1, "name": "Pick images", "params": {"items": [4, 2]}},
            {"id": "group", "type": "group", "type_version": 1, "name": "Group images", "params": {"order": [2, 1]}},
            {"id": "group_images", "type": "extract_images", "type_version": 1, "name": "Read image group", "params": {}},
            {"id": "gallery", "type": "gallery", "type_version": 1, "name": "Gallery", "params": {}},
        ],
        "links": [
            {"from": {"node": "source", "port": "document"}, "to": {"node": "scan", "port": "document"}},
            {"from": {"node": "scan", "port": "images"}, "to": {"node": "pick", "port": "images"}},
            {"from": {"node": "pick", "port": "images"}, "to": {"node": "group", "port": "images"}},
            {"from": {"node": "group", "port": "document"}, "to": {"node": "group_images", "port": "document"}},
            {"from": {"node": "group_images", "port": "images"}, "to": {"node": "gallery", "port": "images"}},
        ],
    }
    graph = loads(json.dumps(document))
    assert graph.to_document()["nodes"][2]["params"] == {"items": [4, 2]}
    assert graph.to_document()["nodes"][3]["params"] == {"order": [2, 1]}
    assert graph.to_document()["links"] == document["links"]


@pytest.mark.parametrize(
    "record",
    [
        {"id": "p", "type": "pdf_source", "type_version": 1, "name": "", "params": {"sha256": None}},
        {"id": "l", "type": "library_source", "type_version": 1, "name": "", "params": {"entry_id": "x"}},
        {"id": "p", "type": "pick", "type_version": 1, "name": "", "params": {}},
    ],
)
def test_required_params_are_enforced(record):
    with pytest.raises(ValueError, match="param"):
        loads(json.dumps({"format_version": 1, "nodes": [record], "links": []}))


@pytest.mark.parametrize("items", [[], [1, 1], [0, 2], [1, 2.5]])
def test_pick_items_must_be_nonempty_unique_positive_integers(items):
    document = {
        "format_version": 1,
        "nodes": [{"id": "pick", "type": "pick", "type_version": 1, "name": "", "params": {"items": items}}],
        "links": [],
    }
    with pytest.raises(ValueError, match="1-based integers"):
        loads(json.dumps(document))


def test_group_order_must_be_unique_or_omitted():
    assert adapter.validate_group_order([3, 1, 2], 3) is None
    assert adapter.validate_group_order([1, 1, 2], 3) is not None
    assert adapter.validate_group_order([], 3) is not None
    assert adapter.validate_group_order([1, 2], 3) is not None
    document = {
        "format_version": 1,
        "nodes": [{"id": "g", "type": "group", "type_version": 1, "name": "", "params": {"order": []}}],
        "links": [],
    }
    with pytest.raises(ValueError, match="order"):
        loads(json.dumps(document))


def test_group_order_mismatch_does_not_mutate_params():
    graph = Graph()
    group = graph.add_node("group", (0.0, 0.0), params={"order": [3, 1]})
    assert adapter.validate_group_order(group.params["order"], 3) is not None
    assert group.params["order"] == [3, 1]


def test_merge_separator_defaults_to_blank_line_and_optional_key():
    graph = Graph()
    merge = graph.add_node("merge", (0.0, 0.0))
    assert merge.params["separator"] == "\n\n"
    document = {"format_version": 1, "nodes": [{"id": "merge", "type": "merge", "type_version": 1, "name": "", "params": {}}], "links": []}
    loaded = loads(json.dumps(document))
    assert loaded.nodes[0].params.get("separator", "\n\n") == "\n\n"


def test_saving_unknown_params_is_rejected():
    graph = Graph()
    node = graph.add_node("viewer", (0.0, 0.0))
    node.params["unexpected"] = True
    with pytest.raises(ValueError, match="unknown param"):
        dumps(graph)


def test_unfinished_graph_saves_and_reloads(tmp_path):
    graph = Graph.empty()
    graph.add_node("extract_text", (15.0, 35.0))
    path = tmp_path / "unfinished.interact"

    save_file(graph, path)

    assert load_file(path).to_document() == graph.to_document()


def test_failed_save_does_not_replace_existing_file(tmp_path, monkeypatch):
    graph = Graph.empty()
    graph.add_node("pdf_source", (0.0, 0.0))
    path = tmp_path / "existing.interact"
    path.write_text("original contents", encoding="utf-8")

    def fail_after_partial_write(_graph, temporary_path):
        Path(temporary_path).write_text("partial contents", encoding="utf-8")
        raise OSError("simulated write failure")

    monkeypatch.setattr(adapter, "save_engine_graph", fail_after_partial_write)
    with pytest.raises(ValueError, match="Could not write"):
        save_file(graph, path)

    assert path.read_text(encoding="utf-8") == "original contents"
    assert list(tmp_path.iterdir()) == [path]


def test_pick_group_example_round_trip_preserves_link_order_and_positions():
    example = Path(__file__).parents[2] / "examples" / "pick_group.interact"
    graph = load_file(example)
    original = graph.to_document()

    restored = loads(dumps(graph))

    assert restored.to_document()["links"] == original["links"]
    assert restored.to_document()["ui"] == original["ui"]


def test_graph_snapshot_does_not_validate_but_dumps_does():
    graph = Graph.empty()
    graph.add_node("pick", (0.0, 0.0), params={"items": [1, 1]})

    adapter.graph_snapshot(graph)
    with pytest.raises(ValueError, match="1-based integers"):
        dumps(graph)


def test_duplicate_nodes_copy_params_and_new_ids_without_links():
    graph = Graph()
    source = graph.add_node("pdf_source", (0.0, 0.0), params={"path": "a.pdf", "sha256": None})
    extract = graph.add_node("extract_text", (1.0, 0.0))
    graph.connect(source.outputs[0], extract.inputs[0])

    duplicates = graph.duplicate_nodes({source.id})

    assert len(duplicates) == 1
    assert duplicates[0].file_id != source.file_id
    assert duplicates[0].params == source.params
    assert duplicates[0].params is not source.params
    assert len(graph.links) == 1


def test_move_link_reorders_only_incoming_links_for_same_input():
    graph = Graph()
    source_a = graph.add_node("extract_text", (0.0, 0.0))
    source_b = graph.add_node("extract_text", (0.0, 1.0))
    merge = graph.add_node("merge", (1.0, 0.0))
    graph.connect(source_a.outputs[0], merge.inputs[0])
    first = graph.links[-1]
    graph.connect(source_b.outputs[0], merge.inputs[0])
    second = graph.links[-1]

    assert graph.move_link(second.id, -1)
    assert [link.id for link in graph.links] == [second.id, first.id]
    assert not graph.move_link(first.id, 1)
