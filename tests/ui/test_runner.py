import threading
from pathlib import Path

from reportlab.pdfgen import canvas

from interact import library
from interact.errors import InvalidGraphError
from interact.ui import adapter


ROOT = Path(__file__).resolve().parents[2]
VALID_RECIPE = ROOT / "examples" / "valid.interact"
IMAGE_RECIPE = ROOT / "examples" / "pick_group.interact"


def create_pdf(path: Path, text: str) -> Path:
    document = canvas.Canvas(str(path), pagesize=(300, 400))
    document.drawString(40, 350, text)
    document.showPage()
    document.save()
    return path


def load_valid_graph():
    return adapter.load_file(VALID_RECIPE)


def test_engine_emits_dependency_order_and_real_outputs():
    graph = load_valid_graph()
    source, extract, viewer = graph.nodes
    events = []

    result = adapter.run_graph(graph, VALID_RECIPE, on_event=events.append)

    assert [(event["type"], event["node_id"]) for event in events] == [
        ("node_started", source.file_id),
        ("node_finished", source.file_id),
        ("node_started", extract.file_id),
        ("node_finished", extract.file_id),
        ("node_started", viewer.file_id),
        ("node_finished", viewer.file_id),
    ]
    document = result["node_outputs"][source.file_id]["document"]
    assert isinstance(document["data"], bytes)
    assert document["path"].endswith("sample.pdf")
    assert result["node_outputs"][extract.file_id]["text"]
    assert result["node_outputs"][viewer.file_id] == {}
    assert result["cancelled"] is False
    assert result["failures"] == []
    assert set(result["source_documents"]) == {document["sha256"]}


def test_engine_emits_node_cancelled_for_work_not_started():
    graph = load_valid_graph()
    source, extract, viewer = graph.nodes
    events = []
    cancel = threading.Event()

    def cancel_after_start(event):
        events.append(event)
        if event["type"] == "node_started" and event["node_id"] == source.file_id:
            cancel.set()

    result = adapter.run_graph(graph, VALID_RECIPE, on_event=cancel_after_start, cancel=cancel)

    assert result["cancelled"] is True
    assert [(event["type"], event["node_id"]) for event in events] == [
        ("node_started", source.file_id),
        ("node_finished", source.file_id),
        ("node_cancelled", extract.file_id),
        ("node_cancelled", viewer.file_id),
    ]


def test_engine_rejects_graph_with_missing_inputs():
    graph = adapter.Graph.empty()
    graph.add_node("extract_text", (0.0, 0.0))
    events = []

    try:
        adapter.run_graph(graph, VALID_RECIPE, on_event=events.append)
    except InvalidGraphError as error:
        assert any(
            "input port 'document' is not connected" in message
            for message in error.errors
        )
    else:
        raise AssertionError("engine accepted a graph with a missing required input")
    assert events == []


def test_failed_real_source_skips_only_its_downstream_nodes():
    graph = load_valid_graph()
    source, extract, viewer = graph.nodes
    source.params["sha256"] = "0" * 64
    independent = graph.add_node(
        "pdf_source",
        (0.0, 1.0),
        params={"path": str(ROOT / "examples" / "sample.pdf"), "sha256": None},
    )
    events = []

    result = adapter.run_graph(graph, VALID_RECIPE, on_event=events.append)

    pairs = [(event["type"], event["node_id"]) for event in events]
    assert ("node_failed", source.file_id) in pairs
    assert ("node_skipped", extract.file_id) in pairs
    assert ("node_skipped", viewer.file_id) in pairs
    assert ("node_finished", independent.file_id) in pairs
    assert len(result["failures"]) == 1
    assert result["failures"][0]["node_id"] == source.file_id
    assert result["failures"][0]["kind"] == "SourceProblem"
    assert source.file_id not in result["node_outputs"]


def test_library_source_returns_real_verified_document(tmp_path, monkeypatch):
    source_path = create_pdf(tmp_path / "archive-plate.pdf", "Library source")
    home = tmp_path / "home"
    monkeypatch.setenv("INTERACT_HOME", str(home))
    entry_id = library.import_pdf(source_path, home)
    expected_sha256 = library.list_entries(home)[0]["baseline_sha256"]
    graph = adapter.Graph.empty()
    source = graph.add_node(
        "library_source",
        (0.0, 0.0),
        params={"entry_id": entry_id, "sha256": expected_sha256},
    )

    result = adapter.run_graph(graph, tmp_path / "recipe.interact")
    document = result["node_outputs"][source.file_id]["document"]

    assert set(document) == {"data", "sha256", "entry_id", "filename"}
    assert isinstance(document["data"], bytes)
    assert document["entry_id"] == entry_id
    assert document["filename"] == "archive-plate.pdf"
    assert document["sha256"] == expected_sha256
    assert result["source_documents"][expected_sha256] == document


def test_real_image_list_and_group_document_shapes():
    source_graph = adapter.load_file(IMAGE_RECIPE)
    source = source_graph.nodes[0]
    source.params["path"] = str(ROOT / "examples" / "images.pdf")

    result = adapter.run_graph(source_graph, IMAGE_RECIPE)

    images = result["node_outputs"][source_graph.nodes[1].file_id]["images"]
    assert images
    assert set(images[0]) == {
        "source_sha256",
        "page_number",
        "index_on_page",
        "pixel_size",
    }
    assert set(images[0]["pixel_size"]) == {"width", "height"}
    assert result["node_outputs"][source_graph.nodes[3].file_id]["document"]["kind"] == "image_group"
    assert result["node_outputs"][source_graph.nodes[3].file_id]["document"]["images"]


def test_engine_group_without_order_preserves_image_order():
    graph = adapter.Graph.empty()
    source = graph.add_node(
        "pdf_source",
        (0.0, 0.0),
        params={"path": str(ROOT / "examples" / "images.pdf"), "sha256": None},
    )
    extract = graph.add_node("extract_images", (1.0, 0.0))
    group = graph.add_node("group", (2.0, 0.0))
    graph.connect(source.outputs[0], extract.inputs[0])
    graph.connect(extract.outputs[0], group.inputs[0])

    result = adapter.run_graph(graph, ROOT / "examples" / "valid.interact")
    images = result["node_outputs"][extract.file_id]["images"]

    assert result["node_outputs"][group.file_id]["document"]["images"] == images


def test_real_engine_merge_uses_default_separator_and_link_order(tmp_path):
    source_a_path = create_pdf(tmp_path / "alpha.pdf", "Alpha extraction")
    source_b_path = create_pdf(tmp_path / "beta.pdf", "Beta extraction")
    graph = adapter.Graph.empty()
    source_a = graph.add_node(
        "pdf_source", (0.0, 0.0), params={"path": str(source_a_path), "sha256": None}
    )
    source_b = graph.add_node(
        "pdf_source", (0.0, 1.0), params={"path": str(source_b_path), "sha256": None}
    )
    extract_a = graph.add_node("extract_text", (1.0, 0.0))
    extract_b = graph.add_node("extract_text", (1.0, 1.0))
    merge = graph.add_node("merge", (2.0, 0.0))
    graph.connect(source_a.outputs[0], extract_a.inputs[0])
    graph.connect(source_b.outputs[0], extract_b.inputs[0])
    graph.connect(extract_a.outputs[0], merge.inputs[0])
    graph.connect(extract_b.outputs[0], merge.inputs[0])
    second_link = graph.links[-1]
    recipe_path = tmp_path / "recipe.interact"

    result = adapter.run_graph(graph, recipe_path)
    first_text = result["node_outputs"][extract_a.file_id]["text"]
    second_text = result["node_outputs"][extract_b.file_id]["text"]
    merged_text = result["node_outputs"][merge.file_id]["text"]
    assert merge.params["separator"] == "\n\n"
    assert merged_text == f"{first_text}\n\n{second_text}"

    assert graph.move_link(second_link.id, -1)
    result = adapter.run_graph(graph, recipe_path)
    first_text = result["node_outputs"][extract_a.file_id]["text"]
    second_text = result["node_outputs"][extract_b.file_id]["text"]
    assert result["node_outputs"][merge.file_id]["text"] == f"{second_text}\n\n{first_text}"


def test_callback_exceptions_do_not_escape_engine_adapter():
    graph = load_valid_graph()

    def broken_callback(_event):
        raise RuntimeError("consumer broke")

    result = adapter.run_graph(graph, VALID_RECIPE, on_event=broken_callback)

    assert result["failures"] == []
    assert len(result["node_outputs"]) == 3


def test_adapter_forwards_recipe_path_event_callback_and_cancel(monkeypatch, tmp_path):
    graph = load_valid_graph()
    cancel = threading.Event()
    events = []
    observed = {}

    def fake_engine_run(engine_graph, **kwargs):
        observed["graph"] = engine_graph
        observed.update(kwargs)
        kwargs["on_event"]({"type": "node_started", "node_id": "n1"})
        return {"node_outputs": {}, "cancelled": False, "failures": []}

    monkeypatch.setattr(adapter, "engine_run_graph", fake_engine_run)
    recipe_path = tmp_path / "recipe.interact"

    adapter.run_graph(graph, recipe_path, on_event=events.append, cancel=cancel)

    assert observed["recipe_path"] == recipe_path
    assert observed["cancel"] is cancel
    assert observed["on_event"] is not None
    assert events == [{"type": "node_started", "node_id": "n1"}]
    assert len(observed["graph"].nodes) == len(graph.nodes)
