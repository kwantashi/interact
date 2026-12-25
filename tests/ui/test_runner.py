import threading

from interact.ui import adapter, runner


def linked_chain(source_path="sample.pdf"):
    graph = adapter.Graph.empty()
    source = graph.add_node("pdf_source", (0.0, 0.0), params={"path": source_path, "sha256": None})
    extract = graph.add_node("extract_text", (1.0, 0.0))
    viewer = graph.add_node("viewer", (2.0, 0.0))
    graph.connect(source.outputs[0], extract.inputs[0])
    graph.connect(extract.outputs[0], viewer.inputs[0])
    return graph, source, extract, viewer


def test_runner_emits_dependency_order_and_sample_outputs():
    graph, source, extract, viewer = linked_chain()
    events = []

    result = adapter.run_graph(graph, on_event=events.append)

    assert [(event["type"], event["node_id"]) for event in events] == [
        ("node_started", source.file_id),
        ("node_finished", source.file_id),
        ("node_started", extract.file_id),
        ("node_finished", extract.file_id),
        ("node_started", viewer.file_id),
        ("node_finished", viewer.file_id),
    ]
    assert isinstance(result["node_outputs"][source.file_id]["document"]["data"], bytes)
    assert result["node_outputs"][source.file_id]["document"]["path"] == "sample.pdf"
    assert isinstance(result["node_outputs"][source.file_id]["document"]["sha256"], str)
    assert set(result["node_outputs"][source.file_id]["document"]) == {"data", "sha256", "path"}
    assert isinstance(result["node_outputs"][extract.file_id]["text"], str)
    assert result["node_outputs"][extract.file_id]["text"].startswith("STAND-IN TEXT:")
    assert result["node_outputs"][viewer.file_id] == {}
    assert result["cancelled"] is False
    assert result["failures"] == []


def test_runner_cancel_is_checked_between_nodes():
    graph, source, extract, _ = linked_chain()
    events = []
    cancel = threading.Event()

    def on_event(event):
        events.append(event)
        if event["type"] == "node_started" and event["node_id"] == source.file_id:
            cancel.set()

    result = adapter.run_graph(graph, on_event=on_event, cancel=cancel)

    assert result["cancelled"] is True
    assert [(event["type"], event["node_id"]) for event in events] == [
        ("node_started", source.file_id),
        ("node_finished", source.file_id),
        ("node_skipped", extract.file_id),
        ("node_skipped", graph.nodes[2].file_id),
    ]


def test_runner_reports_missing_input_names_without_starting_nodes():
    graph = adapter.Graph.empty()
    node = graph.add_node("extract_text", (0.0, 0.0))
    events = []

    result = adapter.run_graph(graph, on_event=events.append)

    assert events == []
    assert result["failures"][0]["kind"] == "missing_inputs"
    assert result["failures"][0]["message"] == f"Missing inputs: {node.name}.document"
    assert result["node_outputs"] == {}


def test_failed_node_skips_only_its_downstream_nodes():
    graph, source, extract, viewer = linked_chain("fail:stand-in")
    independent = graph.add_node("library_source", (0.0, 1.0), params={"entry_id": "sample", "sha256": ""})
    events = []

    result = adapter.run_graph(graph, on_event=events.append)

    event_pairs = [(event["type"], event["node_id"]) for event in events]
    assert ("node_failed", source.file_id) in event_pairs
    assert ("node_skipped", extract.file_id) in event_pairs
    assert ("node_skipped", viewer.file_id) in event_pairs
    assert ("node_finished", independent.file_id) in event_pairs
    assert len(result["failures"]) == 1
    assert result["failures"][0]["node_id"] == source.file_id
    failure_event = next(event for event in events if event["type"] == "node_failed")
    assert failure_event["kind"] == "stand_in_failure"
    assert failure_event["message"] == result["failures"][0]["message"]
    assert set(failure_event) == {"type", "node_id", "kind", "message"}
    assert source.file_id not in result["node_outputs"]


def test_library_document_shape_matches_engine_contract():
    graph = adapter.Graph.empty()
    library = graph.add_node("library_source", (0.0, 0.0), params={"entry_id": "archive/plate", "sha256": ""})

    result = adapter.run_graph(graph)
    document = result["node_outputs"][library.file_id]["document"]

    assert set(document) == {"data", "sha256", "entry_id", "filename"}
    assert isinstance(document["data"], bytes)
    assert document["entry_id"] == "archive/plate"
    assert document["filename"] == "plate.pdf"
    assert document["sha256"]


def test_image_list_shape_and_group_document_shape():
    graph = adapter.Graph.empty()
    source = graph.add_node("pdf_source", (0.0, 0.0), params={"path": "images.pdf", "sha256": None})
    extract = graph.add_node("extract_images", (1.0, 0.0))
    pick = graph.add_node("pick", (2.0, 0.0), params={"items": [2, 1]})
    group = graph.add_node("group", (3.0, 0.0), params={"order": [2, 1]})
    read_group = graph.add_node("extract_images", (4.0, 0.0))
    gallery = graph.add_node("gallery", (5.0, 0.0))
    graph.connect(source.outputs[0], extract.inputs[0])
    graph.connect(extract.outputs[0], pick.inputs[0])
    graph.connect(pick.outputs[0], group.inputs[0])
    graph.connect(group.outputs[0], read_group.inputs[0])
    graph.connect(read_group.outputs[0], gallery.inputs[0])

    result = adapter.run_graph(graph)
    images = result["node_outputs"][extract.file_id]["images"]
    group_document = result["node_outputs"][group.file_id]["document"]

    assert len(images) == 2
    assert set(images[0]) == {"source_sha256", "page_number", "index_on_page", "pixel_size"}
    assert set(images[0]["pixel_size"]) == {"width", "height"}
    assert set(group_document) == {"kind", "images"}
    assert group_document["kind"] == "image_group"
    assert group_document["images"] == list(reversed(result["node_outputs"][pick.file_id]["images"]))
    assert result["node_outputs"][gallery.file_id] == {}


def test_event_callback_exceptions_never_escape_runner():
    graph, *_ = linked_chain()

    def broken_callback(_event):
        raise RuntimeError("consumer broke")

    result = adapter.run_graph(graph, on_event=broken_callback)
    assert result["failures"] == []
    assert len(result["node_outputs"]) == 3


def test_adapter_reports_cancel_capability():
    assert adapter.supports_cancel() is True


def test_group_without_order_uses_original_image_order():
    graph = adapter.Graph.empty()
    source = graph.add_node("pdf_source", (0.0, 0.0), params={"path": "images.pdf", "sha256": None})
    extract = graph.add_node("extract_images", (1.0, 0.0))
    group = graph.add_node("group", (2.0, 0.0))
    graph.connect(source.outputs[0], extract.inputs[0])
    graph.connect(extract.outputs[0], group.inputs[0])

    result = adapter.run_graph(graph)

    assert result["node_outputs"][group.file_id]["document"]["images"] == result["node_outputs"][extract.file_id]["images"]


def test_merge_default_separator_is_two_newlines():
    graph = adapter.Graph.empty()
    texts = []
    for index in range(2):
        source = graph.add_node("pdf_source", (0.0, index), params={"path": f"source-{index}.pdf", "sha256": None})
        text = graph.add_node("extract_text", (1.0, index))
        graph.connect(source.outputs[0], text.inputs[0])
        texts.append(text)
    merge = graph.add_node("merge", (2.0, 0.0))
    for source in texts:
        graph.connect(source.outputs[0], merge.inputs[0])

    result = adapter.run_graph(graph)

    assert merge.params["separator"] == "\n\n"
    assert result["node_outputs"][merge.file_id]["text"] == "STAND-IN TEXT: extracted from a sample document\n\nSTAND-IN TEXT: extracted from a sample document"


def test_merge_output_follows_link_order(monkeypatch):
    graph = adapter.Graph.empty()
    source_a = graph.add_node("pdf_source", (0.0, 0.0), params={"path": "a.pdf", "sha256": None})
    source_b = graph.add_node("pdf_source", (0.0, 1.0), params={"path": "b.pdf", "sha256": None})
    extract_a = graph.add_node("extract_text", (1.0, 0.0))
    extract_b = graph.add_node("extract_text", (1.0, 1.0))
    merge = graph.add_node("merge", (2.0, 0.0), params={"separator": "|"})
    graph.connect(source_a.outputs[0], extract_a.inputs[0])
    graph.connect(source_b.outputs[0], extract_b.inputs[0])
    graph.connect(extract_a.outputs[0], merge.inputs[0])
    first_merge_link = graph.links[-1]
    graph.connect(extract_b.outputs[0], merge.inputs[0])
    second_merge_link = graph.links[-1]

    original = runner._sample_node_outputs

    def fake_outputs(node, inputs):
        if node.type_name == "extract_text":
            return {"text": node.file_id}
        return original(node, inputs)

    monkeypatch.setattr(runner, "_sample_node_outputs", fake_outputs)

    result = adapter.run_graph(graph)
    assert result["node_outputs"][merge.file_id]["text"] == f"{extract_a.file_id}|{extract_b.file_id}"

    graph.move_link(second_merge_link.id, -1)
    result = adapter.run_graph(graph)
    assert result["node_outputs"][merge.file_id]["text"] == f"{extract_b.file_id}|{extract_a.file_id}"


def test_adapter_omits_cancel_argument_when_capability_is_false(monkeypatch):
    from interact.ui import runner

    observed = {}

    def fake_run(graph, **kwargs):
        observed.update(kwargs)
        return {"node_outputs": {}, "cancelled": False, "failures": []}

    monkeypatch.setattr(adapter, "supports_cancel", lambda: False)
    monkeypatch.setattr(runner, "run", fake_run)

    adapter.run_graph(adapter.Graph.empty(), cancel=threading.Event())

    assert "cancel" not in observed
