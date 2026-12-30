import copy
import json
import os
import threading
from pathlib import Path

from imgui_bundle import imgui_node_editor as ed  # type: ignore[import-not-found]
from imgui_bundle.immapp import testing
import pytest

from interact.errors import InvalidGraphError
from interact.ui import adapter, app


ROOT = Path(__file__).resolve().parents[2]
VALID_RECIPE = ROOT / "examples" / "valid.interact"


def state_with_saved_example():
    state = app.AppState()
    state.canvas.graph = adapter.load_file(VALID_RECIPE)
    state.current_path = VALID_RECIPE
    state.saved_snapshot = adapter.graph_snapshot(state.canvas.graph)
    return state


def state_with_two_chains():
    graph = adapter.Graph.empty()
    source_a = graph.add_node(
        "pdf_source",
        (0.0, 0.0),
        name="Text PDF",
        params={"path": "sample.pdf", "sha256": None},
    )
    extract_a = graph.add_node("extract_text", (1.0, 0.0), name="Text extract")
    viewer = graph.add_node("viewer", (2.0, 0.0), name="Text viewer")
    source_b = graph.add_node(
        "pdf_source",
        (0.0, 1.0),
        name="Image PDF",
        params={"path": "images.pdf", "sha256": None},
    )
    extract_b = graph.add_node("extract_images", (1.0, 1.0), name="Image extract")
    gallery = graph.add_node("gallery", (2.0, 1.0), name="Image gallery")
    graph.connect(source_a.outputs[0], extract_a.inputs[0])
    graph.connect(extract_a.outputs[0], viewer.inputs[0])
    graph.connect(source_b.outputs[0], extract_b.inputs[0])
    graph.connect(extract_b.outputs[0], gallery.inputs[0])

    state = app.AppState()
    state.canvas.graph = graph
    state.current_path = ROOT / "examples" / "valid.interact"
    state.saved_snapshot = adapter.graph_snapshot(graph)
    return state, (source_a, extract_a, viewer, source_b, extract_b, gallery)


def image_reference(source_hash: str, index: int) -> dict[str, object]:
    return {
        "source_sha256": source_hash,
        "page_number": 1,
        "index_on_page": index,
        "pixel_size": {"width": 640, "height": 480},
    }


def image_pipeline_state():
    graph = adapter.Graph.empty()
    source = graph.add_node(
        "pdf_source",
        (0.0, 0.0),
        params={"path": str(ROOT / "examples" / "sample.pdf"), "sha256": None},
    )
    extract = graph.add_node("extract_images", (1.0, 0.0))
    gallery = graph.add_node("gallery", (2.0, 0.0))
    graph.connect(source.outputs[0], extract.inputs[0])
    graph.connect(extract.outputs[0], gallery.inputs[0])
    state = app.AppState()
    state.canvas.graph = graph
    state.current_path = VALID_RECIPE
    state.selected_node_id = extract.id
    return state, source, extract, gallery


def finish_run(state):
    future = state.run_future
    assert future is not None
    future.result(timeout=30)
    app._poll_run(state)


def test_invalid_open_leaves_current_graph_untouched(tmp_path):
    state = app.AppState()
    state.canvas.graph = adapter.initial_graph()
    current_graph = state.canvas.graph
    path = tmp_path / "invalid.interact"
    path.write_text("{invalid", encoding="utf-8")

    opened = app._open_file(state, path)

    assert not opened
    assert state.canvas.graph is current_graph
    assert "Invalid Interact JSON" in state.error_message


def test_save_as_path_uses_interact_extension():
    assert app._with_interact_suffix(Path("archive")) == Path("archive.interact")
    assert app._with_interact_suffix(Path("merge.pdf")) == Path("merge.pdf.interact")
    assert app._with_interact_suffix(Path("archive.INTERACT")) == Path("archive.INTERACT")


def test_save_as_refuses_appended_name_when_it_already_exists(tmp_path, monkeypatch):
    selected_path = tmp_path / "merge.pdf"
    final_path = tmp_path / "merge.pdf.interact"
    final_path.write_text("existing recipe", encoding="utf-8")
    state = app.AppState()

    class SaveDialog:
        def ready(self):
            return True

        def result(self):
            return str(selected_path)

    state.save_dialog = SaveDialog()
    state.pending_action = "open"
    monkeypatch.setattr(
        app,
        "_save_to_path",
        lambda *_args: pytest.fail("existing file must not be overwritten"),
    )

    app._poll_dialogs(state)

    assert state.error_message == (
        "merge.pdf.interact already exists. Choose it in the list to replace it."
    )
    assert state.pending_action == ""
    assert final_path.read_text(encoding="utf-8") == "existing recipe"


def test_save_as_keeps_user_selected_interact_name(tmp_path, monkeypatch):
    selected_path = tmp_path / "merge.interact"
    selected_path.write_text("existing recipe", encoding="utf-8")
    state = app.AppState()

    class SaveDialog:
        def ready(self):
            return True

        def result(self):
            return str(selected_path)

    saved_paths = []
    state.save_dialog = SaveDialog()
    monkeypatch.setattr(
        app,
        "_save_to_path",
        lambda _state, path: saved_paths.append(path),
    )

    app._poll_dialogs(state)

    assert saved_paths == [selected_path]
    assert state.error_message == ""


def test_failed_save_clears_pending_action(monkeypatch):
    state = app.AppState()
    state.current_path = VALID_RECIPE
    state.pending_action = "open"

    def fail_save(*_args):
        raise OSError("disk is full")

    monkeypatch.setattr(app, "_save_to_path", fail_save)

    app._save(state)

    assert state.pending_action == ""
    assert state.error_message == "disk is full"


def test_save_as_makes_relative_pdf_paths_absolute_and_updates_history(tmp_path):
    old_folder = tmp_path / "old"
    new_folder = tmp_path / "new"
    old_folder.mkdir()
    new_folder.mkdir()
    old_path = old_folder / "recipe.interact"
    target = new_folder / "copy"
    state = app.AppState()
    graph = adapter.Graph.empty()
    source = graph.add_node(
        "pdf_source",
        (0.0, 0.0),
        params={"path": "docs/source.pdf", "sha256": None},
    )
    empty_source = graph.add_node(
        "pdf_source",
        (1.0, 0.0),
        params={"path": "", "sha256": None},
    )
    state.canvas.graph = graph
    before = copy.deepcopy(graph)
    source.params["path"] = "docs/edited.pdf"
    history_entry = app.GraphHistoryEntry(before, copy.deepcopy(graph))
    state.undo_stack.append(history_entry)
    state.redo_stack.append(copy.deepcopy(history_entry))
    state.current_path = old_path

    class SaveDialog:
        def ready(self):
            return True

        def result(self):
            return str(target)

    state.save_dialog = SaveDialog()
    app._poll_dialogs(state)

    absolute_source = os.path.abspath(old_folder / "docs" / "source.pdf")
    absolute_edited = os.path.abspath(old_folder / "docs" / "edited.pdf")
    assert state.current_path == new_folder / "copy.interact"
    assert source.params["path"] == absolute_edited
    assert empty_source.params["path"] == ""
    assert state.undo_stack[0].before.nodes[0].params["path"] == absolute_source
    assert state.redo_stack[0].after.nodes[0].params["path"] == absolute_edited
    saved = json.loads((new_folder / "copy.interact").read_text(encoding="utf-8"))
    assert saved["nodes"][0]["params"]["path"] == absolute_edited

    state.undo()
    assert state.canvas.graph.nodes[0].params["path"] == absolute_source
    state.redo()
    assert state.canvas.graph.nodes[0].params["path"] == absolute_edited
    assert state.canvas.stale_node_ids == set()


def test_failed_save_as_leaves_graph_and_history_unchanged(tmp_path, monkeypatch):
    old_folder = tmp_path / "old"
    new_folder = tmp_path / "new"
    old_folder.mkdir()
    new_folder.mkdir()
    old_path = old_folder / "recipe.interact"
    state = app.AppState()
    source = state.canvas.graph.add_node("pdf_source", (0.0, 0.0))
    source.params["path"] = "source.pdf"
    state.current_path = old_path
    before_graph = copy.deepcopy(state.canvas.graph)
    entry = app.GraphHistoryEntry(before_graph, copy.deepcopy(before_graph))
    state.undo_stack.append(entry)
    before_snapshot = state.saved_snapshot

    class SaveDialog:
        def ready(self):
            return True

        def result(self):
            return str(new_folder / "copy.interact")

    state.save_dialog = SaveDialog()

    def fail_save(*_args):
        raise ValueError("simulated save failure")

    monkeypatch.setattr(adapter, "save_file", fail_save)
    app._poll_dialogs(state)

    assert state.canvas.graph.to_document() == before_graph.to_document()
    assert state.undo_stack[0].before.to_document() == before_graph.to_document()
    assert state.current_path == old_path
    assert state.saved_snapshot == before_snapshot
    assert state.error_message == "simulated save failure"


def test_save_to_current_path_keeps_relative_paths(tmp_path):
    path = tmp_path / "recipe.interact"
    state = app.AppState()
    source = state.canvas.graph.add_node("pdf_source", (0.0, 0.0))
    source.params["path"] = "source.pdf"
    state.current_path = path

    app._save(state)

    assert source.params["path"] == "source.pdf"
    assert path.is_file()


def test_opened_document_recreates_editor_and_renders(tmp_path: Path):
    state = app.AppState()
    path = tmp_path / "loaded.interact"
    path.write_text(adapter.dumps(adapter.initial_graph()), encoding="utf-8")
    frame_count = 0
    screenshot = tmp_path / "loaded.png"

    def gui() -> None:
        nonlocal frame_count
        app.draw_app(state)
        frame_count += 1
        if frame_count == 1:
            assert app._open_file(state, path)

    def capture(ctx: object) -> None:
        testing.capture(ctx, str(screenshot))  # type: ignore[arg-type]

    try:
        testing.run(
            gui_function=gui,
            test_function=capture,
            window_title="Interact loaded document smoke test",
            window_size=(1360, 860),
            run_speed=testing.TestRunSpeed.normal,
        )
    finally:
        if state.canvas.editor is not None:
            ed.destroy_editor(state.canvas.editor)

    assert frame_count >= 3
    assert len(state.canvas.submitted_node_ids) == 3
    assert len(state.canvas.submitted_link_ids) == 2
    assert state.canvas.status_visible
    assert screenshot.is_file()


def test_run_uses_single_worker_and_publishes_outputs_on_gui_poll():
    state = state_with_saved_example()

    app._start_run(state)
    first_worker = state.run_future
    assert first_worker is not None
    app._start_run(state)
    assert state.run_future is first_worker

    first_worker.result(timeout=30)
    assert state.canvas.node_states == {}
    app._poll_run(state)

    assert not state.run_active
    assert state.node_outputs
    assert state.source_documents
    assert len(state.canvas.node_states) == 3
    assert all(status == "done" for status in state.canvas.node_states.values())
    assert state.run_message == "Run complete. Outputs are ready."


def test_thumbnail_requests_are_unique_and_limited_by_preview_and_inspector_caps():
    graph = adapter.Graph.empty()
    inspector_node = graph.add_node("extract_images", (0.0, 0.0))
    preview_node = graph.add_node("extract_images", (1.0, 0.0))
    state = app.AppState()
    state.canvas.graph = graph
    state.selected_node_id = inspector_node.id
    inspector_images = [
        image_reference("a" * 64, 1),
        image_reference("a" * 64, 1),
        *[image_reference("a" * 64, index) for index in range(2, 60)],
    ]
    preview_images = [
        image_reference("b" * 64, index)
        for index in range(1, 13)
    ]
    state.node_outputs = {
        inspector_node.file_id: {"images": inspector_images},
        preview_node.file_id: {"images": preview_images},
    }
    state.canvas.node_outputs = state.node_outputs

    references, keys = app._thumbnail_references_to_render(state)

    assert len(references) == 61
    assert len(keys) == len(set(keys))
    assert keys[:49] == [("a" * 64, 1, index) for index in range(1, 50)]
    assert keys[49:] == [("b" * 64, 1, index) for index in range(1, 13)]


def test_new_run_cancels_an_active_thumbnail_batch(monkeypatch):
    state, _source, _extract, _gallery = image_pipeline_state()
    previous_event = threading.Event()
    state.thumbnail_active = True
    state.thumbnail_cancel_event = previous_event
    state.cancel_event = previous_event
    state.thumbnail_batch_id = 1
    monkeypatch.setattr(
        app.adapter,
        "run_graph",
        lambda *_args, **_kwargs: {
            "node_outputs": {},
            "source_documents": {},
            "failures": [],
            "warnings": [],
            "cancelled": False,
        },
    )
    monkeypatch.setattr(app.cache, "enforce_limit", lambda: None)

    app._start_run(state)

    assert previous_event.is_set()
    assert state.run_active
    assert state.thumbnail_active is False
    finish_run(state)


def test_stale_image_results_keep_their_thumbnails():
    state = app.AppState()
    node = state.canvas.graph.add_node("extract_images", (0.0, 0.0))
    key = ("a" * 64, 1, 1)
    state.canvas.thumbnail_pngs[key] = b"stale png"

    app.invalidate_results_from(state, {node.file_id})

    assert node.file_id in state.canvas.stale_node_ids
    assert state.canvas.thumbnail_pngs[key] == b"stale png"


def test_thumbnails_render_on_engine_worker_without_blocking_editing(monkeypatch):
    state, source, extract, gallery = image_pipeline_state()
    reference = image_reference("a" * 64, 1)
    source_document = {"sha256": "a" * 64, "data": b"pdf"}
    engine_threads = []
    render_threads = []
    render_started = threading.Event()
    release_render = threading.Event()

    def fake_engine(_graph, **_kwargs):
        engine_threads.append(threading.get_ident())
        return {
            "node_outputs": {
                source.file_id: {"document": source_document},
                extract.file_id: {"images": [reference, reference]},
                gallery.file_id: {},
            },
            "source_documents": {"a" * 64: source_document},
            "failures": [],
            "warnings": [],
            "cancelled": False,
        }

    def fake_render(references, source_documents, on_thumbnail, *, cancel):
        render_threads.append(threading.get_ident())
        assert references == [reference]
        assert source_documents == {"a" * 64: source_document}
        render_started.set()
        assert release_render.wait(timeout=10)
        on_thumbnail(0, b"png bytes")
        return True

    monkeypatch.setattr(app.adapter, "run_graph", fake_engine)
    monkeypatch.setattr(app.thumbnails, "render_thumbnails", fake_render)
    monkeypatch.setattr(app.cache, "enforce_limit", lambda: None)

    app._start_run(state)
    finish_run(state)
    try:
        assert render_started.wait(timeout=10)
        assert state.thumbnail_active
        assert not state.run_active
        assert not state.worker_alive
        assert state.node_outputs[extract.file_id]["images"] == [reference, reference]
        assert state.source_documents == {"a" * 64: source_document}
    finally:
        release_render.set()
    assert state.thumbnail_future is not None
    state.thumbnail_future.result(timeout=10)
    app._poll_run(state)

    assert engine_threads == render_threads
    assert state.canvas.thumbnail_pngs[("a" * 64, 1, 1)] == b"png bytes"
    assert state.thumbnail_active is False


def test_cancelled_thumbnail_batch_ignores_late_callbacks(monkeypatch):
    state, source, extract, gallery = image_pipeline_state()
    reference = image_reference("a" * 64, 1)
    source_document = {"sha256": "a" * 64, "data": b"pdf"}
    render_started = threading.Event()
    release_render = threading.Event()
    render_calls = []

    monkeypatch.setattr(
        app.adapter,
        "run_graph",
        lambda *_args, **_kwargs: {
            "node_outputs": {
                source.file_id: {"document": source_document},
                extract.file_id: {"images": [reference]},
                gallery.file_id: {},
            },
            "source_documents": {"a" * 64: source_document},
            "failures": [],
            "warnings": [],
            "cancelled": False,
        },
    )

    def fake_render(_references, _source_documents, on_thumbnail, *, cancel):
        render_calls.append(True)
        render_started.set()
        assert release_render.wait(timeout=10)
        on_thumbnail(0, b"late png")
        return not cancel.is_set()

    monkeypatch.setattr(app.thumbnails, "render_thumbnails", fake_render)
    monkeypatch.setattr(app.cache, "enforce_limit", lambda: None)
    app._start_run(state)
    finish_run(state)
    try:
        assert render_started.wait(timeout=10)
        app._request_thumbnails_for_selection_change(state)
        app._request_cancel(state)
        assert state.thumbnail_cancel_event is not None
        assert state.thumbnail_cancel_event.is_set()
        assert state.thumbnail_inspector_node_id == state.selected_node_id
    finally:
        release_render.set()
    assert state.thumbnail_future is not None
    state.thumbnail_future.result(timeout=10)
    app._poll_run(state)
    app._request_thumbnails_for_selection_change(state)

    assert state.canvas.thumbnail_pngs == {}
    assert state.node_outputs[extract.file_id]["images"] == [reference]
    assert state.run_message == "Thumbnail rendering cancelled."
    assert render_calls == [True]
    assert state.thumbnail_future is None


def test_thumbnail_render_error_is_shown_without_losing_run_results(monkeypatch):
    state, source, extract, gallery = image_pipeline_state()
    reference = image_reference("a" * 64, 1)
    source_document = {"sha256": "a" * 64, "data": b"pdf"}
    monkeypatch.setattr(
        app.adapter,
        "run_graph",
        lambda *_args, **_kwargs: {
            "node_outputs": {
                source.file_id: {"document": source_document},
                extract.file_id: {"images": [reference]},
                gallery.file_id: {},
            },
            "source_documents": {"a" * 64: source_document},
            "failures": [],
            "warnings": [],
            "cancelled": False,
        },
    )

    render_calls = []

    def fail_render(*_args, **_kwargs):
        render_calls.append(True)
        raise ValueError("bad image data")

    monkeypatch.setattr(app.thumbnails, "render_thumbnails", fail_render)
    monkeypatch.setattr(app.cache, "enforce_limit", lambda: None)

    app._start_run(state)
    finish_run(state)
    app._request_thumbnails_for_selection_change(state)
    assert state.thumbnail_future is not None
    state.thumbnail_future.result(timeout=10)
    app._poll_run(state)
    app._request_thumbnails_for_selection_change(state)

    assert app.status_text(state) == "Thumbnail rendering failed: bad image data"
    assert state.node_outputs[extract.file_id]["images"] == [reference]
    assert state.source_documents == {"a" * 64: source_document}
    assert render_calls == [True]


def test_selection_changed_during_thumbnail_batch_is_requested_afterward(monkeypatch):
    graph = adapter.Graph.empty()
    first = graph.add_node("extract_images", (0.0, 0.0))
    second = graph.add_node("extract_images", (1.0, 0.0))
    state = app.AppState()
    state.canvas.graph = graph
    state.selected_node_id = first.id
    first_images = [image_reference("a" * 64, index) for index in range(1, 61)]
    second_images = [image_reference("b" * 64, index) for index in range(1, 61)]
    state.node_outputs = {
        first.file_id: {"images": first_images},
        second.file_id: {"images": second_images},
    }
    state.canvas.node_outputs = state.node_outputs
    state.source_documents = {
        "a" * 64: {"sha256": "a" * 64, "data": b"a"},
        "b" * 64: {"sha256": "b" * 64, "data": b"b"},
    }
    first_started = threading.Event()
    release_first = threading.Event()
    render_keys = []

    def fake_render(references, _source_documents, on_thumbnail, *, cancel):
        keys = [app.canvas.image_reference_key(reference) for reference in references]
        render_keys.append(keys)
        if len(render_keys) == 1:
            first_started.set()
            assert release_first.wait(timeout=10)
        for position in range(len(references)):
            on_thumbnail(position, f"png-{len(render_keys)}".encode())
        return not cancel.is_set()

    monkeypatch.setattr(app.thumbnails, "render_thumbnails", fake_render)
    app._request_thumbnails_for_selection_change(state)
    try:
        assert first_started.wait(timeout=10)
        state.selected_node_id = second.id
        app._request_thumbnails_for_selection_change(state)
        assert state.thumbnail_inspector_node_id == first.id
    finally:
        release_first.set()

    assert state.thumbnail_future is not None
    state.thumbnail_future.result(timeout=10)
    app._poll_run(state)
    app._request_thumbnails_for_selection_change(state)

    assert state.thumbnail_active
    assert state.thumbnail_inspector_node_id == second.id
    assert state.thumbnail_future is not None
    state.thumbnail_future.result(timeout=10)
    app._poll_run(state)
    app._request_thumbnails_for_selection_change(state)

    assert len(render_keys) == 2
    assert render_keys[0] == [
        *(("a" * 64, 1, index) for index in range(1, 51)),
        *(("b" * 64, 1, index) for index in range(1, 13)),
    ]
    assert render_keys[1] == [
        ("b" * 64, 1, index) for index in range(13, 51)
    ]
    assert state.thumbnail_active is False


def test_incoming_image_count_uses_linked_result():
    state = app.AppState()
    graph = adapter.Graph.empty()
    source = graph.add_node("extract_images", (0.0, 0.0))
    group = graph.add_node("group", (1.0, 0.0))
    graph.connect(source.outputs[0], group.inputs[0])
    state.canvas.graph = graph
    state.canvas.node_outputs[source.file_id] = {
        "images": [{"source_sha256": "a", "page_number": 1, "index_on_page": 0, "pixel_size": {"width": 1, "height": 1}}]
    }

    assert app.incoming_image_count(state, group) == 1


def test_parse_one_based_indexes_accepts_valid_and_rejects_bad_input():
    assert app.parse_one_based_indexes("1,3,5") == [1, 3, 5]
    for text in ("", "1,,3", "0,2", "1.5", "x", "1,1"):
        try:
            app.parse_one_based_indexes(text)
        except ValueError as error:
            assert "1-based" in str(error) or "duplicates" in str(error)
        else:
            raise AssertionError(f"bad Pick input accepted: {text!r}")


def _pick_field_state():
    state = app.AppState()
    graph = adapter.Graph.empty()
    node = graph.add_node("pick", (0.0, 0.0), params={"items": [1]})
    state.canvas.graph = graph
    return state, node


def _mock_pick_field(monkeypatch, *, submitted=False, edited="1", focused=True, deactivated=False):
    monkeypatch.setattr(app.imgui, "text", lambda *_args: None)
    monkeypatch.setattr(app.imgui, "set_next_item_width", lambda *_args: None)
    monkeypatch.setattr(
        app.imgui,
        "input_text",
        lambda *_args: (submitted, edited),
    )
    monkeypatch.setattr(app.imgui, "is_item_focused", lambda: focused)
    monkeypatch.setattr(app.imgui, "is_item_deactivated_after_edit", lambda: deactivated)
    errors = []
    monkeypatch.setattr(
        app.imgui,
        "text_colored",
        lambda _color, text: errors.append(text),
    )
    return errors


def test_pick_field_keeps_unfinished_draft_out_of_graph_history_and_stale_results(monkeypatch):
    state, node = _pick_field_state()
    state.node_outputs[node.file_id] = {"images": ["old"]}
    state.canvas.node_outputs = state.node_outputs
    errors = _mock_pick_field(monkeypatch, edited="2,3")

    app._draw_pick_items(state, node)

    assert node.params["items"] == [1]
    assert state.pick_drafts == {node.file_id: "2,3"}
    assert state.undo_stack == []
    assert state.canvas.stale_node_ids == set()
    assert state.node_outputs[node.file_id] == {"images": ["old"]}
    assert errors == []


@pytest.mark.parametrize("commit", ["enter", "focus_loss"])
def test_pick_field_commits_valid_draft_once(monkeypatch, commit):
    state, node = _pick_field_state()
    state.node_outputs[node.file_id] = {"images": ["old"]}
    state.canvas.node_outputs = state.node_outputs
    _mock_pick_field(
        monkeypatch,
        submitted=commit == "enter",
        edited="2,3",
        focused=commit == "enter",
        deactivated=commit == "focus_loss",
    )
    if commit == "focus_loss":
        state.pick_drafts[node.file_id] = "2,3"
        state.active_pick_node_id = node.file_id

    app._draw_pick_items(state, node)

    assert node.params["items"] == [2, 3]
    assert state.pick_drafts == {}
    assert len(state.undo_stack) == 1
    assert state.canvas.stale_node_ids == {node.file_id}
    assert state.node_outputs[node.file_id] == {"images": ["old"]}


def test_pick_draft_is_applied_to_its_node_when_selection_changes():
    state, original = _pick_field_state()
    selected = state.canvas.graph.add_node("pick", (1.0, 0.0), params={"items": [4]})
    state.pick_drafts[original.file_id] = "2,3"
    state.active_pick_node_id = original.file_id

    app._commit_pick_draft_on_selection_change(state, selected)

    assert original.params["items"] == [2, 3]
    assert selected.params["items"] == [4]
    assert len(state.undo_stack) == 1
    assert state.active_pick_node_id is None


@pytest.mark.parametrize("deselect", [False, True])
def test_pick_focus_without_draft_can_be_left_for_another_selection(monkeypatch, deselect):
    state, node = _pick_field_state()
    other = state.canvas.graph.add_node("pick", (1.0, 0.0), params={"items": [4]})
    _mock_pick_field(monkeypatch, edited="1", focused=True)

    app._draw_pick_items(state, node)
    app._commit_pick_draft_on_selection_change(state, None if deselect else other)

    assert node.params["items"] == [1]
    assert state.pick_drafts == {}
    assert state.undo_stack == []
    assert state.active_pick_node_id is None


def test_pick_enter_then_selection_change_without_draft_is_safe(monkeypatch):
    state, node = _pick_field_state()
    other = state.canvas.graph.add_node("pick", (1.0, 0.0), params={"items": [4]})
    _mock_pick_field(monkeypatch, submitted=True, edited="2,3", focused=True)

    app._draw_pick_items(state, node)
    app._commit_pick_draft_on_selection_change(state, other)

    assert node.params["items"] == [2, 3]
    assert other.params["items"] == [4]
    assert state.pick_drafts == {}
    assert len(state.undo_stack) == 1
    assert state.active_pick_node_id is None


def test_pick_field_shows_duplicate_error_without_popup_or_graph_change(monkeypatch):
    state, node = _pick_field_state()
    errors = _mock_pick_field(monkeypatch, submitted=True, edited="1,1")

    app._draw_pick_items(state, node)

    assert node.params["items"] == [1]
    assert state.undo_stack == []
    assert state.canvas.stale_node_ids == set()
    assert state.error_message == ""
    assert errors == ["Items must not contain duplicates."]
    assert state.pick_drafts == {node.file_id: "1,1"}


def test_duplicate_selected_nodes_copies_params_without_links_or_results():
    state = app.AppState()
    state.canvas.graph = adapter.initial_graph()
    source = state.canvas.graph.nodes[0]
    source.params["path"] = "copy.pdf"
    state.selected_node_ids = {source.id}

    app._duplicate_selected(state)

    duplicates = [node for node in state.canvas.graph.nodes if node.id not in {1, 2, 3}]
    assert len(duplicates) == 1
    assert duplicates[0].params == {"path": "copy.pdf", "sha256": None}
    assert duplicates[0].file_id != source.file_id
    assert len(state.canvas.graph.links) == 2
    assert duplicates[0].file_id not in state.node_outputs


def test_shortcuts_do_not_fire_while_typing(monkeypatch):
    state = app.AppState()
    monkeypatch.setattr(app.imgui, "is_any_item_active", lambda: True)
    monkeypatch.setattr(app.imgui, "shortcut", lambda *_args: True)

    app._draw_shortcuts(state)

    assert not state.canvas.add_menu_open
    assert state.undo_stack == []


def test_shift_a_opens_add_menu_and_shift_d_duplicates(monkeypatch):
    state = app.AppState()
    state.canvas.graph = adapter.initial_graph()
    state.selected_node_ids = {state.canvas.graph.nodes[0].id}
    monkeypatch.setattr(app.imgui, "is_any_item_active", lambda: False)
    monkeypatch.setattr(app.canvas.imgui, "get_mouse_pos", lambda: app.ImVec2(120.0, 90.0))

    def shortcut(chord, _flags):
        return chord == (app.imgui.Key.mod_shift | app.imgui.Key.a)

    monkeypatch.setattr(app.imgui, "shortcut", shortcut)
    app._draw_shortcuts(state)
    assert state.canvas.add_menu_open

    def duplicate_shortcut(chord, _flags):
        return chord == (app.imgui.Key.mod_shift | app.imgui.Key.d)

    monkeypatch.setattr(app.imgui, "shortcut", duplicate_shortcut)
    app._draw_shortcuts(state)
    assert len(state.canvas.graph.nodes) == 4
    assert len(state.canvas.graph.links) == 2


def test_file_dialog_ignores_new_open_and_save_as_toolbar_requests(monkeypatch):
    state = app.AppState()
    state.open_dialog = object()
    before_graph = state.canvas.graph.to_document()
    button_labels = []
    requested = {"New", "Open", "Save As"}

    for name in (
        "push_style_color",
        "begin_child",
        "set_cursor_pos",
        "text_colored",
        "same_line",
        "text",
        "begin_disabled",
        "begin_popup",
        "end_disabled",
        "end_child",
        "pop_style_color",
    ):
        monkeypatch.setattr(app.imgui, name, lambda *_args: None)
    monkeypatch.setattr(app.imgui, "calc_text_size", lambda *_args: app.ImVec2(10.0, 10.0))
    monkeypatch.setattr(app.imgui, "get_window_width", lambda: 1200.0)
    monkeypatch.setattr(app.imgui, "begin_popup", lambda *_args: False)
    monkeypatch.setattr(
        app.imgui,
        "button",
        lambda label, *_args: button_labels.append(label) or label in requested,
    )
    monkeypatch.setattr(
        app.win_dialogs,
        "open_file",
        lambda *_args, **_kwargs: pytest.fail("opened another dialog"),
    )
    monkeypatch.setattr(
        app.win_dialogs,
        "save_file",
        lambda *_args, **_kwargs: pytest.fail("opened another dialog"),
    )

    app._toolbar(state)

    assert state.open_dialog is not None
    assert state.save_dialog is None
    assert state.pending_action == ""
    assert state.canvas.graph.to_document() == before_graph
    assert requested.issubset(button_labels)


def test_file_dialog_blocks_new_open_and_save_as_shortcuts(monkeypatch):
    state = app.AppState()
    state.save_dialog = object()
    monkeypatch.setattr(app.imgui, "is_any_item_active", lambda: False)
    requested = {
        app.imgui.Key.mod_ctrl | app.imgui.Key.n,
        app.imgui.Key.mod_ctrl | app.imgui.Key.o,
    }
    monkeypatch.setattr(
        app.imgui,
        "shortcut",
        lambda chord, _flags: chord in requested,
    )
    monkeypatch.setattr(
        app.win_dialogs,
        "open_file",
        lambda *_args, **_kwargs: pytest.fail("opened another dialog"),
    )
    monkeypatch.setattr(
        app.win_dialogs,
        "save_file",
        lambda *_args, **_kwargs: pytest.fail("opened another dialog"),
    )

    app._draw_shortcuts(state)

    assert state.save_dialog is not None
    assert state.open_dialog is None
    assert state.pending_action == ""


def test_status_text_reports_stale_before_run_complete():
    state = app.AppState()
    state.run_message = "Run complete. Outputs are ready."
    state.canvas.stale_node_ids.add("1")

    assert app.status_text(state) == "Results stale"


def test_refusal_message_precedes_stale_status_and_clears_on_graph_edit():
    state = state_with_saved_example()
    state.current_path = None
    state.canvas.stale_node_ids.add("old-result")

    app._start_run(state)

    assert state.run_refusal_message.startswith("No nodes can run (")
    assert "Source: relative PDF path requires a saved recipe" in state.run_refusal_message
    assert state.canvas.stale_node_ids == {"old-result"}
    assert app.status_text(state) == state.run_refusal_message

    before = copy.deepcopy(state.canvas.graph)
    state.canvas.graph.nodes[0].name = "Edited source"
    state.record_history(before, set())

    assert state.run_refusal_message == ""
    assert app.status_text(state) == "Results stale"


def test_saved_edited_graph_with_relative_pdf_path_runs():
    state = state_with_saved_example()
    state.canvas.graph.nodes[0].name = "Renamed source"
    assert state.dirty
    assert not os.path.isabs(state.canvas.graph.nodes[0].params["path"])

    app._start_run(state)
    finish_run(state)

    assert state.run_refusal_message == ""
    assert state.node_outputs
    assert state.run_message == "Run complete. Outputs are ready."


def test_run_action_names_missing_inputs_without_starting_worker():
    state = app.AppState()
    node = state.canvas.graph.add_node("extract_text", (0.0, 0.0))
    previous_outputs = {"old": {"out": "retained"}}
    state.node_outputs = previous_outputs.copy()
    state.canvas.node_outputs = state.node_outputs
    state.source_documents = {"old-sha": {"data": b"retained"}}

    app._start_run(state)

    assert state.run_future is None
    assert state.run_refusal_message.startswith("No nodes can run (")
    assert f"{node.name}.document" in state.run_refusal_message
    assert state.node_outputs == previous_outputs
    assert state.source_documents == {"old-sha": {"data": b"retained"}}


@pytest.mark.parametrize(
    ("refusal", "expected_message"),
    [
        ("empty_path", "PDF path is empty"),
        ("unsaved_relative", "relative PDF path requires a saved recipe"),
    ],
)
def test_no_runnable_nodes_refuse_without_changing_previous_results(
    refusal, expected_message
):
    state = state_with_saved_example()
    graph = state.canvas.graph
    if refusal == "missing":
        graph.remove_link(graph.links[-1].id)
    elif refusal == "invalid":
        graph.nodes[1].params["unexpected"] = True
    elif refusal == "empty_path":
        graph.nodes[0].params["path"] = ""
    else:
        state.current_path = None
        graph.nodes[0].params["path"] = "sample.pdf"

    previous_outputs = {"old": {"out": "retained"}}
    previous_documents = {"old-sha": {"data": b"retained"}}
    previous_states = {"old": "done"}
    state.node_outputs = previous_outputs.copy()
    state.source_documents = previous_documents.copy()
    state.canvas.node_outputs = state.node_outputs
    state.canvas.node_states = previous_states.copy()

    app._start_run(state)

    assert state.run_future is None
    assert expected_message in state.run_refusal_message
    assert state.node_outputs == previous_outputs
    assert state.canvas.node_outputs == previous_outputs
    assert state.source_documents == previous_documents
    assert state.canvas.node_states["old"] == "done"
    assert {
        node.file_id
        for node in graph.nodes
        if state.canvas.node_states[node.file_id] == "skipped"
    } == {node.file_id for node in graph.nodes}


@pytest.mark.parametrize(
    ("unfinished", "expected_run_indexes", "expected_skipped_indexes"),
    [
        ("missing", {0, 1}, {2}),
        ("invalid", {0}, {1, 2}),
    ],
)
def test_f5_runs_complete_prefix_and_skips_unfinished_node_and_dependents(
    unfinished, expected_run_indexes, expected_skipped_indexes
):
    state = state_with_saved_example()
    graph = state.canvas.graph
    if unfinished == "missing":
        graph.remove_link(graph.links[-1].id)
    else:
        graph.nodes[1].params["unexpected"] = True

    original_outputs = {
        node.file_id: {"previous": node.name}
        for node in graph.nodes
    }
    old_errors = {
        graph.nodes[index].file_id: {"kind": "previous", "message": "old error"}
        for index in expected_skipped_indexes
    }
    old_stale = {graph.nodes[index].file_id for index in expected_skipped_indexes}
    state.node_outputs = original_outputs.copy()
    state.canvas.node_outputs = state.node_outputs
    state.source_documents = {"old-sha": {"data": b"old"}}
    state.node_errors = old_errors.copy()
    state.canvas.node_errors = state.node_errors
    state.canvas.stale_node_ids = old_stale.copy()

    app._start_run(state)
    finish_run(state)

    expected_run_ids = {graph.nodes[index].file_id for index in expected_run_indexes}
    expected_skipped_ids = {graph.nodes[index].file_id for index in expected_skipped_indexes}
    assert expected_run_ids.issubset(state.node_outputs)
    assert all(state.node_outputs[node_id] != original_outputs[node_id] for node_id in expected_run_ids)
    assert all(state.node_outputs[node_id] == original_outputs[node_id] for node_id in expected_skipped_ids)
    assert {node_id: state.node_errors[node_id] for node_id in expected_skipped_ids} == old_errors
    assert state.canvas.stale_node_ids == old_stale
    assert {node_id for node_id, status in state.canvas.node_states.items() if status == "skipped"} == expected_skipped_ids
    skipped_count = len(expected_skipped_indexes)
    skipped_noun = "node" if skipped_count == 1 else "nodes"
    assert f"{skipped_count} {skipped_noun} skipped" in state.run_message
    assert state.source_documents["old-sha"] == {"data": b"old"}


def test_full_run_keeps_independent_chain_when_another_chain_is_unfinished():
    state, nodes = state_with_two_chains()
    source_a, extract_a, viewer, source_b, extract_b, gallery = nodes
    source_b.params["path"] = ""
    state.node_outputs = {source_b.file_id: {"previous": "result"}}
    state.canvas.node_outputs = state.node_outputs
    state.node_errors = {
        source_b.file_id: {"kind": "previous", "message": "keep"}
    }
    state.canvas.node_errors = state.node_errors
    state.canvas.stale_node_ids.add(gallery.file_id)
    state.source_documents = {"old-sha": {"data": b"old"}}

    app._start_run(state)
    finish_run(state)

    good_ids = {source_a.file_id, extract_a.file_id, viewer.file_id}
    skipped_ids = {source_b.file_id, extract_b.file_id, gallery.file_id}
    assert good_ids.issubset(state.node_outputs)
    assert state.node_outputs[source_b.file_id] == {"previous": "result"}
    assert state.node_errors[source_b.file_id] == {"kind": "previous", "message": "keep"}
    assert state.canvas.stale_node_ids == {gallery.file_id}
    assert all(state.canvas.node_states[node_id] == "skipped" for node_id in skipped_ids)
    assert "3 nodes skipped" in state.run_message
    assert state.source_documents["old-sha"] == {"data": b"old"}


def test_run_to_here_executes_only_target_ancestors_despite_unfinished_other_chain():
    state, nodes = state_with_two_chains()
    source_a, extract_a, viewer, source_b, extract_b, gallery = nodes
    source_b.params["path"] = ""
    state.node_outputs = {gallery.file_id: {"previous": "gallery"}}
    state.canvas.node_outputs = state.node_outputs
    state.canvas.stale_node_ids.add(gallery.file_id)

    app._start_run(state, viewer.id)
    finish_run(state)

    assert set(state.node_outputs) == {
        source_a.file_id,
        extract_a.file_id,
        viewer.file_id,
        gallery.file_id,
    }
    assert state.canvas.node_states[source_a.file_id] == "done"
    assert state.canvas.node_states[extract_a.file_id] == "done"
    assert state.canvas.node_states[viewer.file_id] == "done"
    assert gallery.file_id in state.canvas.stale_node_ids
    assert state.canvas.node_states.get(gallery.file_id) is None
    assert state.run_message == "Run complete. Outputs are ready."


def test_run_to_here_refuses_and_names_unfinished_upstream_without_clearing_results():
    state = state_with_saved_example()
    graph = state.canvas.graph
    source, _extract, viewer = graph.nodes
    source.params["path"] = ""
    state.node_outputs = {source.file_id: {"previous": "source"}}
    state.canvas.node_outputs = state.node_outputs
    state.source_documents = {"old-sha": {"data": b"old"}}
    state.canvas.stale_node_ids.add(source.file_id)

    app._start_run(state, viewer.id)

    assert state.run_future is None
    assert "Run to here refused for View" in state.run_refusal_message
    assert "Source: PDF path is empty" in state.run_refusal_message
    assert state.node_outputs[source.file_id] == {"previous": "source"}
    assert state.source_documents == {"old-sha": {"data": b"old"}}
    assert state.canvas.stale_node_ids == {source.file_id}


def test_run_to_here_passes_only_upstream_nodes_and_preserves_link_order(monkeypatch):
    graph = adapter.Graph.empty()
    source_a = graph.add_node(
        "pdf_source",
        (0.0, 0.0),
        name="A",
        params={"path": "a.pdf", "sha256": None},
    )
    extract_a = graph.add_node("extract_text", (1.0, 0.0), name="Extract A")
    source_b = graph.add_node(
        "pdf_source",
        (0.0, 1.0),
        name="B",
        params={"path": "b.pdf", "sha256": None},
    )
    extract_b = graph.add_node("extract_text", (1.0, 1.0), name="Extract B")
    merge = graph.add_node("merge", (2.0, 0.5), name="Merge")
    graph.connect(source_a.outputs[0], extract_a.inputs[0])
    graph.connect(source_b.outputs[0], extract_b.inputs[0])
    graph.connect(extract_b.outputs[0], merge.inputs[0])
    graph.connect(extract_a.outputs[0], merge.inputs[0])
    state = app.AppState()
    state.canvas.graph = graph
    state.current_path = VALID_RECIPE

    captured = {}

    def fake_run(run_graph, **_kwargs):
        captured["graph"] = run_graph
        return {
            "node_outputs": {node.file_id: {"result": node.name} for node in run_graph.nodes},
            "source_documents": {},
            "failures": [],
            "warnings": [],
            "cancelled": False,
        }

    monkeypatch.setattr(app.adapter, "run_graph", fake_run)
    monkeypatch.setattr(app.cache, "enforce_limit", lambda: None)

    app._start_run(state, merge.id)
    finish_run(state)

    assert [node.file_id for node in captured["graph"].nodes] == [
        source_a.file_id,
        extract_a.file_id,
        source_b.file_id,
        extract_b.file_id,
        merge.file_id,
    ]
    assert [link.id for link in captured["graph"].links] == [
        link.id for link in graph.links
    ]


def test_inspector_run_to_here_button_targets_selected_node(monkeypatch):
    state = app.AppState()
    node = state.canvas.graph.add_node("viewer", (0.0, 0.0))
    state.selected_node_id = node.id
    started = []
    monkeypatch.setattr(
        app.imgui,
        "button",
        lambda label, *_args: label == "Run to here",
    )
    monkeypatch.setattr(
        app,
        "_start_run",
        lambda _state, target_id: started.append(target_id),
    )

    def gui():
        app.imgui.begin("Inspector test")
        if not started:
            app._draw_inspector(state, 300.0, 500.0)
        app.imgui.end()

    testing.run(
        gui_function=gui,
        test_function=lambda _ctx: None,
        window_title="Interact run-to-here inspector test",
        window_size=(640, 480),
    )

    assert started == [node.id]


@pytest.mark.parametrize("clicked_item", ["Run to here", "Delete node"])
def test_node_context_menu_actions_keep_target_across_frames(monkeypatch, clicked_item):
    graph = adapter.Graph.empty()
    node = graph.add_node("viewer", (0.0, 0.0))
    state = app.canvas.CanvasState(graph=graph)
    started = []
    deleted = []
    menu_items = []
    frame = 0

    class NodeId:
        def __init__(self, value=0):
            self.value = value

        def id(self):
            return self.value

    def show_node_context_menu(node_id):
        if frame == 0:
            node_id.value = node.id
            return True
        return False

    def click_menu_item(label):
        menu_items.append(label)
        return frame == 1 and label == clicked_item

    monkeypatch.setattr(app.canvas.ed, "NodeId", NodeId)
    monkeypatch.setattr(app.canvas.ed, "show_background_context_menu", lambda: False)
    monkeypatch.setattr(app.canvas.ed, "show_node_context_menu", show_node_context_menu)
    monkeypatch.setattr(
        app.canvas.ed,
        "delete_node",
        lambda node_id: deleted.append(node_id.id()),
    )
    monkeypatch.setattr(app.canvas.imgui, "open_popup", lambda *_args: None)
    monkeypatch.setattr(
        app.canvas.imgui,
        "begin_popup",
        lambda name: name == "Node actions",
    )
    monkeypatch.setattr(app.canvas.imgui, "menu_item_simple", click_menu_item)
    monkeypatch.setattr(app.canvas.imgui, "begin_disabled", lambda *_args: None)
    monkeypatch.setattr(app.canvas.imgui, "end_disabled", lambda: None)
    monkeypatch.setattr(app.canvas.imgui, "end_popup", lambda: None)
    state.on_run_to_node = started.append

    app.canvas._handle_context_menu(state, copy.deepcopy(graph))
    frame = 1
    app.canvas._handle_context_menu(state, copy.deepcopy(graph))

    assert started == ([node.id] if clicked_item == "Run to here" else [])
    assert deleted == ([node.id] if clicked_item == "Delete node" else [])
    assert "Run to here" in menu_items
    assert state.context_menu_node_id == node.id


def test_node_context_menu_ignores_target_removed_before_action(monkeypatch):
    graph = adapter.Graph.empty()
    node = graph.add_node("viewer", (0.0, 0.0))
    state = app.canvas.CanvasState(graph=graph)
    actions = []
    frame = 0

    class NodeId:
        def __init__(self, value=0):
            self.value = value

        def id(self):
            return self.value

    def show_node_context_menu(node_id):
        if frame == 0:
            node_id.value = node.id
            return True
        return False

    monkeypatch.setattr(app.canvas.ed, "NodeId", NodeId)
    monkeypatch.setattr(app.canvas.ed, "show_background_context_menu", lambda: False)
    monkeypatch.setattr(app.canvas.ed, "show_node_context_menu", show_node_context_menu)
    monkeypatch.setattr(app.canvas.ed, "delete_node", lambda *_args: actions.append("delete"))
    monkeypatch.setattr(app.canvas.imgui, "open_popup", lambda *_args: None)
    monkeypatch.setattr(
        app.canvas.imgui,
        "begin_popup",
        lambda name: name == "Node actions",
    )
    monkeypatch.setattr(
        app.canvas.imgui,
        "menu_item_simple",
        lambda label: frame == 1 and label in {"Run to here", "Delete node"},
    )
    monkeypatch.setattr(app.canvas.imgui, "begin_disabled", lambda *_args: None)
    monkeypatch.setattr(app.canvas.imgui, "end_disabled", lambda: None)
    monkeypatch.setattr(app.canvas.imgui, "end_popup", lambda: None)
    state.on_run_to_node = lambda _node_id: actions.append("run")

    app.canvas._handle_context_menu(state, copy.deepcopy(graph))
    graph.remove_node(node.id)
    frame = 1
    app.canvas._handle_context_menu(state, copy.deepcopy(graph))

    assert actions == []


def test_empty_library_entry_makes_node_unfinished():
    state = app.AppState()
    source = state.canvas.graph.add_node(
        "library_source",
        (0.0, 0.0),
        name="Library",
        params={"entry_id": "   ", "sha256": ""},
    )
    state.node_outputs[source.file_id] = {"previous": "document"}

    app._start_run(state)

    assert state.run_future is None
    assert state.canvas.node_states[source.file_id] == "skipped"
    assert "Library: library entry is empty" in state.run_refusal_message
    assert state.node_outputs[source.file_id] == {"previous": "document"}


def test_node_cancelled_event_and_cancelled_run_status_are_applied_on_gui_thread():
    state = app.AppState()
    node = state.canvas.graph.add_node("viewer", (0.0, 0.0))
    state.run_events.put(
        ("event", {"type": "node_cancelled", "node_id": node.file_id})
    )
    state.run_events.put(
        (
            "complete",
            {
                "node_outputs": {},
                "source_documents": {},
                "failures": [],
                "warnings": [],
                "cancelled": True,
            },
        )
    )
    state.run_active = True

    app._poll_run(state)

    assert state.canvas.node_states[node.file_id] == "cancelled"
    assert state.run_message == "Run cancelled."
    assert state.run_active is False


def test_f5_cancel_shows_cancelling_message_immediately(monkeypatch):
    state = app.AppState()
    state.run_active = True
    state.cancel_event = threading.Event()
    monkeypatch.setattr(app.imgui, "is_any_item_active", lambda: False)
    monkeypatch.setattr(
        app.imgui,
        "shortcut",
        lambda chord, _flags: chord == app.imgui.Key.f5,
    )

    app._draw_shortcuts(state)

    assert state.cancel_event.is_set()
    assert state.run_message == "Cancelling... finishing the current node"


def test_f5_cancels_thumbnail_rendering_even_while_typing(monkeypatch):
    state = app.AppState()
    state.thumbnail_active = True
    state.thumbnail_cancel_event = threading.Event()
    state.cancel_event = state.thumbnail_cancel_event
    monkeypatch.setattr(app.imgui, "is_any_item_active", lambda: True)
    monkeypatch.setattr(
        app.imgui,
        "shortcut",
        lambda chord, _flags: chord == app.imgui.Key.f5,
    )

    app._draw_shortcuts(state)

    assert state.thumbnail_cancel_event.is_set()
    assert state.run_message == "Cancelling thumbnail rendering..."


def test_toolbar_cancel_cancels_thumbnail_rendering(monkeypatch):
    state = app.AppState()
    state.thumbnail_active = True
    state.thumbnail_cancel_event = threading.Event()
    state.cancel_event = state.thumbnail_cancel_event
    button_labels = []

    for name in (
        "push_style_color",
        "begin_child",
        "set_cursor_pos",
        "text_colored",
        "same_line",
        "text",
        "begin_popup",
        "end_disabled",
        "end_child",
        "pop_style_color",
    ):
        monkeypatch.setattr(app.imgui, name, lambda *_args: None)
    monkeypatch.setattr(app.imgui, "calc_text_size", lambda *_args: app.ImVec2(10.0, 10.0))
    monkeypatch.setattr(app.imgui, "get_window_width", lambda: 1200.0)
    monkeypatch.setattr(app.imgui, "begin_disabled", lambda *_args: None)
    monkeypatch.setattr(
        app.imgui,
        "button",
        lambda label, *_args: button_labels.append(label) or label == "Cancel",
    )

    app._toolbar(state)

    assert "Cancel" in button_labels
    assert state.thumbnail_cancel_event.is_set()
    assert state.run_message == "Cancelling thumbnail rendering..."


def test_new_cancels_thumbnail_batch_clears_pngs_and_defers_image_cache_free(
    monkeypatch,
):
    state = app.AppState()
    cancel_event = threading.Event()
    state.thumbnail_active = True
    state.thumbnail_cancel_event = cancel_event
    state.cancel_event = cancel_event
    state.thumbnail_batch_id = 1
    state.canvas.thumbnail_pngs[("a" * 64, 1, 1)] = b"old png"

    app._request_action(state, "new")

    assert cancel_event.is_set()
    assert state.canvas.thumbnail_pngs == {}
    assert state.free_image_cache_pending

    calls = []
    state.canvas.editor = object()
    monkeypatch.setattr(app.hello_imgui, "free_image_cache", lambda: calls.append("free"))
    monkeypatch.setattr(app, "_draw_ui", lambda _state: calls.append("draw"))

    app.draw_app(state)

    assert calls == ["free", "draw"]
    assert not state.free_image_cache_pending


@pytest.mark.parametrize("action", ["open", "close"])
def test_open_and_close_cancel_thumbnail_work(monkeypatch, action):
    state = app.AppState()
    cancel_event = threading.Event()
    state.thumbnail_active = True
    state.thumbnail_cancel_event = cancel_event
    state.cancel_event = cancel_event
    state.thumbnail_batch_id = 1
    monkeypatch.setattr(app.win_dialogs, "open_file", lambda *_args, **_kwargs: object())

    if action == "open":
        app._request_action(state, "open")
    else:
        assert app._confirm_exit(state)

    assert cancel_event.is_set()
    assert state.thumbnail_active is False


def test_toolbar_shows_disabled_cancelling_button_after_cancel(monkeypatch):
    state = app.AppState()
    state.run_active = True
    state.cancel_event = threading.Event()
    state.cancel_event.set()
    button_labels = []
    disabled_values = []

    for name in (
        "push_style_color",
        "begin_child",
        "set_cursor_pos",
        "text_colored",
        "same_line",
        "text",
        "begin_popup",
        "end_disabled",
        "end_child",
        "pop_style_color",
    ):
        monkeypatch.setattr(app.imgui, name, lambda *_args: None)
    monkeypatch.setattr(app.imgui, "calc_text_size", lambda *_args: app.ImVec2(10.0, 10.0))
    monkeypatch.setattr(app.imgui, "get_window_width", lambda: 1200.0)
    monkeypatch.setattr(
        app.imgui,
        "begin_disabled",
        lambda disabled: disabled_values.append(disabled),
    )
    monkeypatch.setattr(
        app.imgui,
        "button",
        lambda label: button_labels.append(label) or False,
    )

    app._toolbar(state)

    assert "Cancelling..." in button_labels
    assert disabled_values[-1] is True


def test_link_creation_respects_locked_targets_but_allows_locked_sources(monkeypatch):
    graph = adapter.Graph.empty()
    source = graph.add_node("pdf_source", (0.0, 0.0), params={"path": "a.pdf", "sha256": None})
    extract = graph.add_node("extract_text", (1.0, 0.0))
    merge = graph.add_node("merge", (2.0, 0.0))
    viewer = graph.add_node("viewer", (3.0, 0.0))
    other_extract = graph.add_node("extract_text", (1.0, 1.0))
    graph.connect(source.outputs[0], extract.inputs[0])
    graph.connect(extract.outputs[0], merge.inputs[0])
    state = app.canvas.CanvasState(graph=graph)
    state.locked_node_ids = {merge.file_id}

    class FakePinId:
        def __init__(self, port_id):
            self.port_id = port_id

        def __bool__(self):
            return True

        def id(self):
            return self.port_id

    accepted = []
    rejected = []
    pin_ids = iter(
        (
            other_extract.outputs[0].id,
            merge.inputs[0].id,
            merge.outputs[0].id,
            viewer.inputs[0].id,
        )
    )
    monkeypatch.setattr(app.canvas.ed, "PinId", lambda: FakePinId(next(pin_ids)))
    monkeypatch.setattr(app.canvas.ed, "begin_create", lambda *_args: True)
    monkeypatch.setattr(app.canvas.ed, "reject_new_item", lambda *_args: rejected.append(True))
    monkeypatch.setattr(app.canvas.ed, "accept_new_item", lambda: accepted.append(True) or True)
    monkeypatch.setattr(app.canvas.ed, "end_create", lambda: None)
    monkeypatch.setattr(app.canvas.imgui, "set_tooltip", lambda *_args: None)

    pin_pairs = iter(
        (
            (other_extract.outputs[0].id, merge.inputs[0].id),
            (merge.outputs[0].id, viewer.inputs[0].id),
        )
    )

    def configure_query(start, end):
        first, second = next(pin_pairs)
        start.port_id = first
        end.port_id = second
        return True

    monkeypatch.setattr(app.canvas.ed, "query_new_link", configure_query)
    app.canvas._handle_new_links(state, copy.deepcopy(graph))
    app.canvas._handle_new_links(state, copy.deepcopy(graph))

    assert rejected == [True]
    assert accepted == [True]
    assert any(link.output_port_id == merge.outputs[0].id for link in graph.links)


def test_deletion_blocks_locked_targets_and_locked_nodes_but_allows_unlocked_nodes(monkeypatch):
    graph = adapter.Graph.empty()
    source = graph.add_node("pdf_source", (0.0, 0.0), params={"path": "a.pdf", "sha256": None})
    extract = graph.add_node("extract_text", (1.0, 0.0))
    merge = graph.add_node("merge", (2.0, 0.0))
    viewer = graph.add_node("viewer", (3.0, 0.0))
    graph.connect(source.outputs[0], extract.inputs[0])
    graph.connect(extract.outputs[0], merge.inputs[0])
    locked_link = graph.links[-1]
    graph.connect(merge.outputs[0], viewer.inputs[0])
    unlocked_link = graph.links[-1]
    state = app.canvas.CanvasState(graph=graph, locked_node_ids={merge.file_id})
    rejected = []
    accepted = []

    class FakeId:
        def __init__(self):
            self.value = None

        def id(self):
            return self.value

    link_values = iter((locked_link.id, unlocked_link.id, None))
    node_values = iter((merge.id, viewer.id, None))

    def query(values):
        def callback(item_id):
            item_id.value = next(values)
            return item_id.value is not None

        return callback

    monkeypatch.setattr(app.canvas.ed, "LinkId", FakeId)
    monkeypatch.setattr(app.canvas.ed, "NodeId", FakeId)
    monkeypatch.setattr(app.canvas.ed, "begin_delete", lambda: True)
    monkeypatch.setattr(app.canvas.ed, "query_deleted_link", query(link_values))
    monkeypatch.setattr(app.canvas.ed, "query_deleted_node", query(node_values))
    monkeypatch.setattr(app.canvas.ed, "reject_deleted_item", lambda: rejected.append(True))
    monkeypatch.setattr(app.canvas.ed, "accept_deleted_item", lambda: accepted.append(True) or True)
    monkeypatch.setattr(app.canvas.ed, "end_delete", lambda: None)

    app.canvas._handle_deletions(state, copy.deepcopy(graph))

    assert rejected == [True, True]
    assert len(accepted) == 2
    assert any(link.id == locked_link.id for link in graph.links)
    assert graph.find_node(merge.id) is merge
    assert graph.find_node(viewer.id) is None
    assert all(link.id != unlocked_link.id for link in graph.links)


def test_unlocked_node_deletion_cannot_remove_a_link_into_a_locked_node(monkeypatch):
    graph = adapter.Graph.empty()
    source_a = graph.add_node("pdf_source", (0.0, 0.0), params={"path": "a.pdf", "sha256": None})
    extract_a = graph.add_node("extract_text", (1.0, 0.0))
    source_b = graph.add_node("pdf_source", (0.0, 1.0), params={"path": "b.pdf", "sha256": None})
    extract_b = graph.add_node("extract_text", (1.0, 1.0))
    merge = graph.add_node("merge", (2.0, 0.5))
    graph.connect(source_a.outputs[0], extract_a.inputs[0])
    graph.connect(source_b.outputs[0], extract_b.inputs[0])
    graph.connect(extract_a.outputs[0], merge.inputs[0])
    graph.connect(extract_b.outputs[0], merge.inputs[0])
    state = app.canvas.CanvasState(graph=graph, locked_node_ids={merge.file_id})
    rejected = []

    class FakeId:
        def __init__(self):
            self.value = None

        def id(self):
            return self.value

    node_values = iter((extract_b.id, None))
    monkeypatch.setattr(app.canvas.ed, "LinkId", FakeId)
    monkeypatch.setattr(app.canvas.ed, "NodeId", FakeId)
    monkeypatch.setattr(app.canvas.ed, "begin_delete", lambda: True)
    monkeypatch.setattr(app.canvas.ed, "query_deleted_link", lambda _item: False)

    def query_deleted_node(item):
        item.value = next(node_values)
        return item.value is not None

    monkeypatch.setattr(app.canvas.ed, "query_deleted_node", query_deleted_node)
    monkeypatch.setattr(app.canvas.ed, "reject_deleted_item", lambda: rejected.append(True))
    monkeypatch.setattr(app.canvas.ed, "end_delete", lambda: None)

    app.canvas._handle_deletions(state, copy.deepcopy(graph))

    assert rejected == [True]
    assert graph.find_node(extract_b.id) is extract_b


def test_context_add_menu_remains_available_during_a_run(monkeypatch):
    graph = adapter.Graph.empty()
    state = app.canvas.CanvasState(graph=graph, job_active=True)
    state.add_menu_open = True
    monkeypatch.setattr(app.canvas.ed, "screen_to_canvas", lambda _pos: app.ImVec2(0.0, 0.0))
    monkeypatch.setattr(app.canvas.ed, "show_background_context_menu", lambda: False)
    monkeypatch.setattr(app.canvas.ed, "show_node_context_menu", lambda _node_id: False)
    monkeypatch.setattr(app.canvas.ed, "NodeId", lambda: object())
    monkeypatch.setattr(app.canvas.imgui, "set_next_window_pos", lambda *_args: None)
    monkeypatch.setattr(app.canvas.imgui, "open_popup", lambda *_args: None)
    monkeypatch.setattr(app.canvas.imgui, "begin_popup", lambda name: name == "Add node")
    monkeypatch.setattr(app.canvas.imgui, "input_text", lambda *_args: (False, ""))
    monkeypatch.setattr(app.canvas.imgui, "separator_text", lambda *_args: None)
    monkeypatch.setattr(app.canvas.imgui, "menu_item_simple", lambda label: label == adapter.NODE_DISPLAY_NAMES["viewer"])
    monkeypatch.setattr(app.canvas.imgui, "close_current_popup", lambda: None)
    monkeypatch.setattr(app.canvas.imgui, "end_popup", lambda: None)

    app.canvas._handle_context_menu(state, copy.deepcopy(graph))

    assert len(graph.nodes) == 1
    assert graph.nodes[0].type_name == "viewer"


def test_run_shortcuts_allow_add_and_duplicate_but_block_file_and_history_actions(monkeypatch):
    state = app.AppState()
    node = state.canvas.graph.add_node("viewer", (0.0, 0.0))
    state.selected_node_ids = {node.id}
    state.run_active = True
    state.run_node_ids = {node.file_id}
    state.undo_stack.append(
        app.GraphHistoryEntry(copy.deepcopy(state.canvas.graph), copy.deepcopy(state.canvas.graph))
    )
    history_before = len(state.undo_stack)
    calls = []
    monkeypatch.setattr(app.imgui, "is_any_item_active", lambda: False)
    monkeypatch.setattr(app.imgui, "get_mouse_pos", lambda: app.ImVec2(10.0, 20.0))
    monkeypatch.setattr(
        app.imgui,
        "shortcut",
        lambda chord, _flags: chord
        in {
            app.imgui.Key.mod_shift | app.imgui.Key.a,
            app.imgui.Key.mod_shift | app.imgui.Key.d,
            app.imgui.Key.mod_ctrl | app.imgui.Key.z,
            app.imgui.Key.mod_ctrl | app.imgui.Key.y,
        },
    )
    monkeypatch.setattr(state, "undo", lambda: calls.append("undo"))
    monkeypatch.setattr(state, "redo", lambda: calls.append("redo"))

    app._draw_shortcuts(state)
    for action in ("new", "open", "save", "save_as"):
        app._request_action(state, action)

    assert len(state.canvas.graph.nodes) == 2
    assert state.canvas.add_menu_open
    assert len(state.undo_stack) == history_before + 1
    assert calls == []
    assert state.pending_action == ""


def test_undo_and_redo_methods_are_blocked_while_job_is_active():
    state = app.AppState()
    graph = copy.deepcopy(state.canvas.graph)
    state.undo_stack.append(app.GraphHistoryEntry(graph, graph))
    state.redo_stack.append(app.GraphHistoryEntry(graph, graph))
    state.run_active = True

    state.undo()
    state.redo()

    assert len(state.undo_stack) == 1
    assert len(state.redo_stack) == 1


@pytest.mark.parametrize("locked", [True, False])
def test_inspector_locks_only_job_node_params_and_keeps_rename_editable(monkeypatch, locked):
    state = app.AppState()
    graph = adapter.Graph.empty()
    locked_node = graph.add_node(
        "pdf_source",
        (0.0, 0.0),
        name="Locked",
        params={"path": "locked.pdf", "sha256": None},
    )
    editable_node = graph.add_node(
        "pdf_source",
        (1.0, 0.0),
        name="Editable",
        params={"path": "editable.pdf", "sha256": None},
    )
    state.canvas.graph = graph
    state.run_active = True
    state.run_node_ids = {locked_node.file_id}
    node = locked_node if locked else editable_node
    state.selected_node_id = node.id
    disabled_stack = []
    shown_text = []

    def begin_disabled(disabled):
        disabled_stack.append(disabled)

    def end_disabled():
        disabled_stack.pop()

    def input_text(label, value, *_args):
        if label == "##Name" and value != "Renamed":
            return True, "Renamed"
        if (
            label == "##PDF path"
            and not any(disabled_stack)
            and value != "edited.pdf"
        ):
            return True, "edited.pdf"
        return False, value

    monkeypatch.setattr(app.imgui, "begin_disabled", begin_disabled)
    monkeypatch.setattr(app.imgui, "end_disabled", end_disabled)
    monkeypatch.setattr(app.imgui, "input_text", input_text)
    monkeypatch.setattr(app.imgui, "text_colored", lambda _color, text: shown_text.append(text))
    monkeypatch.setattr(app.imgui, "button", lambda *_args: False)

    def gui():
        app.imgui.begin("Inspector lock test")
        app._draw_inspector(state, 300.0, 500.0)
        app.imgui.end()

    testing.run(
        gui_function=gui,
        test_function=lambda _ctx: None,
        window_title="Interact inspector lock test",
        window_size=(640, 480),
    )

    assert node.name == "Renamed"
    assert node.params["path"] == ("locked.pdf" if locked else "edited.pdf")
    assert ("Locked while running" in shown_text) is locked
    assert len(state.undo_stack) == 1
    assert state.canvas.stale_node_ids == (set() if locked else {node.file_id})
    assert state.pdf_dialog is None


def test_inspector_run_to_here_is_blocked_during_job_even_if_button_reports_click(monkeypatch):
    state = app.AppState()
    node = state.canvas.graph.add_node("viewer", (0.0, 0.0))
    state.selected_node_id = node.id
    state.run_active = True
    state.run_node_ids = {node.file_id}
    started = []
    monkeypatch.setattr(app, "_start_run", lambda *_args: started.append(True))
    monkeypatch.setattr(app.imgui, "button", lambda label, *_args: label == "Run to here")

    def gui():
        app.imgui.begin("Blocked run-to-here inspector test")
        app._draw_inspector(state, 300.0, 500.0)
        app.imgui.end()

    testing.run(
        gui_function=gui,
        test_function=lambda _ctx: None,
        window_title="Interact blocked run-to-here test",
        window_size=(640, 480),
    )

    assert started == []


def test_node_context_actions_respect_job_locks(monkeypatch):
    graph = adapter.Graph.empty()
    node = graph.add_node("viewer", (0.0, 0.0))
    state = app.canvas.CanvasState(
        graph=graph,
        job_active=True,
        locked_node_ids={node.file_id},
        context_menu_node_id=node.id,
    )
    actions = []
    monkeypatch.setattr(app.canvas.ed, "NodeId", lambda *_args: type("FakeNodeId", (), {"id": lambda self: node.id})())
    monkeypatch.setattr(app.canvas.ed, "show_background_context_menu", lambda: False)
    monkeypatch.setattr(app.canvas.ed, "show_node_context_menu", lambda _node_id: False)
    monkeypatch.setattr(app.canvas.imgui, "begin_popup", lambda name: name == "Node actions")
    monkeypatch.setattr(app.canvas.imgui, "begin_disabled", lambda *_args: None)
    monkeypatch.setattr(app.canvas.imgui, "end_disabled", lambda: None)
    monkeypatch.setattr(app.canvas.imgui, "menu_item_simple", lambda _label: True)
    monkeypatch.setattr(app.canvas.imgui, "end_popup", lambda: None)
    monkeypatch.setattr(app.canvas.ed, "delete_node", lambda *_args: actions.append("delete"))
    state.on_run_to_node = lambda _node_id: actions.append("run")

    app.canvas._handle_context_menu(state, copy.deepcopy(graph))

    assert actions == []


def test_locked_pick_draft_is_not_applied_during_job():
    state = app.AppState()
    node = state.canvas.graph.add_node("pick", (0.0, 0.0), params={"items": [1]})
    state.run_active = True
    state.run_node_ids = {node.file_id}
    state.pick_drafts[node.file_id] = "2"
    state.active_pick_node_id = node.file_id

    app._apply_pick_draft(state, node.file_id)
    app._commit_pick_draft_on_selection_change(state, None)

    assert node.params["items"] == [1]
    assert state.pick_drafts[node.file_id] == "2"
    assert state.undo_stack == []
    assert state.canvas.stale_node_ids == set()


def test_run_completion_preserves_unlocked_edits_and_filters_deleted_node_results(monkeypatch):
    state, nodes = state_with_two_chains()
    source_a, _extract_a, viewer, source_b, extract_b, gallery = nodes
    state.node_outputs = {source_b.file_id: {"previous": "keep"}}
    state.canvas.node_outputs = state.node_outputs
    worker_started = threading.Event()
    continue_worker = threading.Event()

    def fake_run(run_graph, **_kwargs):
        worker_started.set()
        assert continue_worker.wait(5)
        return {
            "node_outputs": {
                node.file_id: {"result": node.name}
                for node in run_graph.nodes
            }
            | {gallery.file_id: {"result": "deleted"}},
            "source_documents": {},
            "failures": [],
            "warnings": [],
            "cancelled": False,
        }

    monkeypatch.setattr(app.adapter, "run_graph", fake_run)
    monkeypatch.setattr(app.cache, "enforce_limit", lambda: None)
    app._start_run(state, viewer.id)
    assert worker_started.wait(5)

    before_edit = copy.deepcopy(state.canvas.graph)
    source_b.params["path"] = "edited.pdf"
    state.record_history(before_edit, {source_b.file_id})
    before_delete = copy.deepcopy(state.canvas.graph)
    state.canvas.graph.remove_node(gallery.id)
    state.record_history(before_delete, set(), {gallery.file_id})
    continue_worker.set()
    finish_run(state)

    assert source_b.params["path"] == "edited.pdf"
    assert state.node_outputs[source_b.file_id] == {"previous": "keep"}
    assert gallery.file_id not in state.node_outputs
    assert state.canvas.graph.find_node(gallery.id) is None
    assert state.canvas.stale_node_ids == {source_b.file_id, extract_b.file_id}
    assert {source_a.file_id, viewer.file_id}.issubset(state.node_outputs)


def test_running_status_takes_precedence_over_stale_results():
    state = app.AppState()
    state.run_active = True
    state.canvas.stale_node_ids.add("stale-node")

    assert app.status_text(state) == "Running..."

    state.cancel_event = threading.Event()
    state.cancel_event.set()
    assert app.status_text(state) == "Cancelling... finishing the current node"


def test_locked_merge_link_order_cannot_be_changed(monkeypatch):
    state = app.AppState()
    graph = adapter.Graph.empty()
    first = graph.add_node("extract_text", (0.0, 0.0), name="First")
    second = graph.add_node("extract_text", (0.0, 1.0), name="Second")
    merge = graph.add_node("merge", (1.0, 0.5))
    graph.connect(first.outputs[0], merge.inputs[0])
    graph.connect(second.outputs[0], merge.inputs[0])
    initial_order = [link.id for link in graph.links]
    state.canvas.graph = graph
    state.run_active = True
    state.run_node_ids = {merge.file_id}
    state.selected_node_id = merge.id
    monkeypatch.setattr(
        app.imgui,
        "input_text_multiline",
        lambda _label, value, *_args: (False, value),
    )
    monkeypatch.setattr(app.imgui, "is_item_edited", lambda: False)
    monkeypatch.setattr(app.imgui, "small_button", lambda label: label == "Up")

    def gui():
        app.imgui.begin("Locked merge inspector test")
        app._draw_inspector(state, 300.0, 500.0)
        app.imgui.end()

    testing.run(
        gui_function=gui,
        test_function=lambda _ctx: None,
        window_title="Interact locked merge inspector test",
        window_size=(640, 480),
    )

    assert [link.id for link in graph.links] == initial_order


def test_cycle_forming_link_is_rejected_before_acceptance(monkeypatch):
    graph = adapter.Graph.empty()
    first = graph.add_node("merge", (0.0, 0.0))
    second = graph.add_node("merge", (1.0, 0.0))
    graph.connect(first.outputs[0], second.inputs[0])
    state = app.canvas.CanvasState(graph=graph)
    accepted = []
    rejected = []

    class FakePinId:
        def __init__(self, port_id):
            self.port_id = port_id

        def __bool__(self):
            return True

        def id(self):
            return self.port_id

    pin_ids = iter((second.outputs[0].id, first.inputs[0].id))
    monkeypatch.setattr(app.canvas.ed, "PinId", lambda: FakePinId(next(pin_ids)))
    monkeypatch.setattr(app.canvas.ed, "begin_create", lambda *_args: True)
    monkeypatch.setattr(app.canvas.ed, "query_new_link", lambda *_args: True)
    monkeypatch.setattr(app.canvas.ed, "reject_new_item", lambda *_args: rejected.append(True))
    monkeypatch.setattr(app.canvas.ed, "accept_new_item", lambda: accepted.append(True))
    monkeypatch.setattr(app.canvas.ed, "end_create", lambda: None)
    monkeypatch.setattr(app.canvas.imgui, "set_tooltip", lambda *_args: None)

    app.canvas._handle_new_links(state, copy.deepcopy(graph))

    assert rejected == [True]
    assert accepted == []
    assert len(graph.links) == 1


def test_drag_records_one_undo_entry_after_mouse_release(monkeypatch):
    state = app.AppState()
    graph = adapter.Graph.empty()
    node = graph.add_node("viewer", (10.0, 20.0))
    state.canvas.graph = graph
    state.canvas.fit_on_frame = -1
    canvas_state = state.canvas
    positions = iter(
        (
            app.ImVec2(100.0, 120.0),
            app.ImVec2(200.0, 220.0),
            app.ImVec2(300.0, 320.0),
            app.ImVec2(300.0, 320.0),
            app.ImVec2(300.0, 320.0),
        )
    )
    mouse_states = iter((True, False))
    monkeypatch.setattr(app.canvas.ed, "get_current_editor", lambda: None)
    monkeypatch.setattr(app.canvas.ed, "set_current_editor", lambda *_args: None)
    monkeypatch.setattr(app.canvas.ed, "begin", lambda *_args: None)
    monkeypatch.setattr(
        app.canvas.ed, "get_screen_size", lambda: app.ImVec2(400.0, 300.0)
    )
    monkeypatch.setattr(
        app.canvas.ed, "get_node_position", lambda _node_id: next(positions)
    )
    monkeypatch.setattr(app.canvas.ed, "end", lambda: None)
    monkeypatch.setattr(app.canvas.imgui, "is_mouse_down", lambda _button: next(mouse_states))
    monkeypatch.setattr(app.canvas, "_draw_node", lambda *_args: None)
    monkeypatch.setattr(app.canvas, "_draw_links", lambda *_args: None)
    monkeypatch.setattr(app.canvas, "_handle_new_links", lambda *_args: None)
    monkeypatch.setattr(app.canvas, "_handle_deletions", lambda *_args: None)
    monkeypatch.setattr(app.canvas, "_handle_context_menu", lambda *_args: None)

    for _ in range(4):
        app.canvas.draw_canvas(canvas_state, app.ImVec2(400.0, 300.0))

    assert state.undo_stack == []
    assert canvas_state.position_before_snapshot is not None
    app.canvas.draw_canvas(canvas_state, app.ImVec2(400.0, 300.0))

    assert len(state.undo_stack) == 1
    assert canvas_state.position_before_snapshot is None
    state.undo()
    assert state.canvas.graph.nodes[0].id == node.id
    assert state.canvas.graph.nodes[0].position == (10.0, 20.0)


def test_cache_cleanup_runs_on_worker_and_does_not_discard_results(monkeypatch):
    state = state_with_saved_example()
    cleanup_threads = []

    def fail_cleanup():
        cleanup_threads.append(threading.get_ident())
        raise OSError("cleanup failure")

    monkeypatch.setattr(app.cache, "enforce_limit", fail_cleanup)

    app._start_run(state)
    finish_run(state)

    assert cleanup_threads
    assert cleanup_threads[0] != threading.get_ident()
    assert state.node_outputs
    assert state.source_documents
    assert state.run_warnings == ["Cache cleanup failed: cleanup failure"]


def test_worker_displays_joined_engine_validation_errors(monkeypatch):
    state = state_with_saved_example()

    def invalid_engine_run(*_args, **_kwargs):
        raise InvalidGraphError(
            ["node 'extract': input port 'document' is not connected"]
        )

    monkeypatch.setattr(adapter, "run_graph", invalid_engine_run)

    app._start_run(state)
    finish_run(state)

    assert state.run_message == (
        "node 'extract': input port 'document' is not connected"
    )


def test_failed_node_message_is_applied_by_gui_poll():
    state = state_with_saved_example()
    graph = state.canvas.graph
    source = graph.nodes[0]
    source.params["sha256"] = "0" * 64
    state.saved_snapshot = adapter.graph_snapshot(graph)

    app._start_run(state)
    future = state.run_future
    assert future is not None
    future.result(timeout=30)
    assert state.node_errors == {}

    app._poll_run(state)

    assert state.node_errors[source.file_id] == {
        "kind": "SourceProblem",
        "message": f"Source changed: '{ROOT / 'examples' / 'sample.pdf'}' does not match its pinned SHA-256",
    }
    assert state.canvas.node_errors[source.file_id] == state.node_errors[source.file_id]


def _completed_state():
    state = app.AppState()
    state.canvas.graph = adapter.initial_graph()
    state.node_outputs = {node.file_id: {"out": f"result-{node.file_id}"} for node in state.canvas.graph.nodes}
    state.canvas.node_outputs = state.node_outputs
    state.canvas.node_states = {node.file_id: "done" for node in state.canvas.graph.nodes}
    return state


def test_drag_and_rename_preserve_results_and_stale_marks():
    state = _completed_state()
    first, *_ = state.canvas.graph.nodes
    first.position = (900.0, 500.0)
    first.name = "Renamed PDF"

    assert len(state.node_outputs) == 3
    assert state.canvas.stale_node_ids == set()
    assert all(status == "done" for status in state.canvas.node_states.values())


def test_link_deletion_keeps_results_and_marks_target_downstream_stale():
    state = _completed_state()
    graph = state.canvas.graph
    first_link = graph.links[0]
    input_port = graph.find_port(first_link.input_port_id)
    target = graph.find_node(input_port.node_id)
    graph.remove_link(first_link.id)

    app.invalidate_results_from(state, {target.file_id})

    assert len(state.node_outputs) == 3
    assert state.canvas.stale_node_ids == {graph.nodes[1].file_id, graph.nodes[2].file_id}
    assert state.canvas.node_states[graph.nodes[1].file_id] == "done"


def test_param_edit_keeps_results_and_marks_node_and_descendants_stale():
    state = _completed_state()
    source = state.canvas.graph.nodes[0]
    source.params["path"] = "changed.pdf"

    app.invalidate_results_from(state, {source.file_id})

    assert len(state.node_outputs) == 3
    assert state.canvas.stale_node_ids == {node.file_id for node in state.canvas.graph.nodes}


def test_semantic_edit_does_not_change_user_collapse_choice():
    state = _completed_state()
    source = state.canvas.graph.nodes[0]
    state.canvas.collapsed_node_ids.add(source.file_id)

    app.invalidate_results_from(state, {source.file_id})

    assert source.file_id in state.canvas.collapsed_node_ids
    assert len(state.node_outputs) == 3


def test_deleted_node_result_is_removed_but_descendant_results_are_retained_stale():
    state = _completed_state()
    graph = state.canvas.graph
    removed = graph.nodes[0]
    target_id = graph.nodes[1].file_id
    graph.remove_node(removed.id)

    app.invalidate_results_from(state, {target_id}, {removed.file_id})

    assert removed.file_id not in state.node_outputs
    assert target_id in state.node_outputs
    assert state.canvas.stale_node_ids == {target_id, graph.nodes[1].file_id}


def test_collapse_toggle_changes_only_user_collapse_state():
    state = _completed_state()
    node_id = state.canvas.graph.nodes[0].file_id
    previous_outputs = dict(state.node_outputs)

    state.canvas.toggle_preview(node_id)
    assert state.node_outputs == previous_outputs
    assert state.canvas.collapsed_node_ids == {node_id}
    state.canvas.toggle_preview(node_id)
    assert state.canvas.collapsed_node_ids == set()
    assert state.node_outputs == previous_outputs


def test_collapse_all_and_expand_all_only_change_collapse_state():
    state = _completed_state()
    previous_outputs = dict(state.node_outputs)

    state.canvas.set_all_previews_collapsed(True)
    assert len(state.canvas.collapsed_node_ids) == 3
    assert state.node_outputs == previous_outputs
    state.canvas.set_all_previews_collapsed(False)
    assert state.canvas.collapsed_node_ids == set()
    assert state.node_outputs == previous_outputs


def test_run_to_here_merges_results_and_preserves_outside_state():
    state = state_with_saved_example()
    source, extract, viewer = state.canvas.graph.nodes
    state.canvas.collapsed_node_ids.add(source.file_id)
    state.canvas.stale_node_ids.update({source.file_id, extract.file_id, viewer.file_id})
    state.node_outputs = {
        source.file_id: {"old": "source"},
        extract.file_id: {"old": "extract"},
        viewer.file_id: {"old": "viewer"},
    }
    state.canvas.node_outputs = state.node_outputs
    state.source_documents["old-sha"] = {"data": b"old"}

    app._start_run(state, source.id)
    finish_run(state)

    assert state.node_outputs[source.file_id]["document"]["data"]
    assert state.node_outputs[extract.file_id] == {"old": "extract"}
    assert state.node_outputs[viewer.file_id] == {"old": "viewer"}
    assert state.source_documents["old-sha"] == {"data": b"old"}
    assert state.canvas.stale_node_ids == {extract.file_id, viewer.file_id}
    assert state.canvas.collapsed_node_ids == {source.file_id}


def test_new_and_open_start_with_empty_results_and_collapse_choices():
    state = _completed_state()
    node_id = state.canvas.graph.nodes[0].file_id
    state.canvas.collapsed_node_ids.add(node_id)
    state.canvas.stale_node_ids.add(node_id)
    state.undo_stack.append(app.GraphHistoryEntry(copy.deepcopy(state.canvas.graph), copy.deepcopy(state.canvas.graph)))

    app._replace_graph(state, adapter.Graph.empty(), None)

    assert state.undo_stack == []
    assert state.redo_stack == []
    assert state.node_outputs == {}
    assert state.canvas.stale_node_ids == set()
    assert state.canvas.collapsed_node_ids == set()

    state.node_outputs[node_id] = {"old": "result"}
    state.source_documents = {"old-sha": {"data": b"old"}}
    state.canvas.node_outputs[node_id] = {"old": "result"}
    state.canvas.collapsed_node_ids.add(node_id)
    app._replace_graph(state, adapter.initial_graph(), Path("opened.interact"))

    assert state.node_outputs == {}
    assert state.source_documents == {}
    assert state.canvas.stale_node_ids == set()
    assert state.canvas.collapsed_node_ids == set()


def test_undo_redo_param_change_keeps_results_and_marks_stale():
    state = _completed_state()
    source = state.canvas.graph.nodes[0]
    before = copy.deepcopy(state.canvas.graph)
    source.params["path"] = "changed.pdf"
    state.record_history(before, {source.file_id})
    state.canvas.collapsed_node_ids.add(source.file_id)

    state.undo()

    assert state.canvas.graph.nodes[0].params["path"] == ""
    assert state.node_outputs
    assert source.file_id in state.canvas.stale_node_ids
    assert source.file_id in state.canvas.collapsed_node_ids

    state.redo()

    assert state.canvas.graph.nodes[0].params["path"] == "changed.pdf"
    assert state.node_outputs
    assert source.file_id in state.canvas.stale_node_ids
    assert source.file_id in state.canvas.collapsed_node_ids


def test_position_transaction_records_one_no_stale_history_entry():
    state = _completed_state()
    before = copy.deepcopy(state.canvas.graph)

    state.canvas.position_before_snapshot = before

    state.canvas.on_position_change = lambda snapshot: state.record_history(snapshot, set())
    state.canvas.on_position_change(state.canvas.position_before_snapshot)
    state.canvas.position_before_snapshot = None

    assert len(state.undo_stack) == 1
    assert state.undo_stack[0].affected_node_ids == set()
    assert state.canvas.stale_node_ids == set()


def test_undo_redo_position_change_does_not_mark_stale():
    state = _completed_state()
    source = state.canvas.graph.nodes[0]
    before = copy.deepcopy(state.canvas.graph)
    source.position = (900.0, 700.0)
    state.record_history(before, set())

    state.undo()
    assert state.canvas.graph.nodes[0].position == (60.0, 80.0)
    assert state.canvas.stale_node_ids == set()

    state.redo()
    assert state.canvas.graph.nodes[0].position == (900.0, 700.0)
    assert state.canvas.stale_node_ids == set()


def test_undo_redo_link_change_keeps_results_and_marks_downstream_stale():
    state = _completed_state()
    graph = state.canvas.graph
    before = copy.deepcopy(graph)
    link = graph.links[0]
    target = graph.find_node(graph.find_port(link.input_port_id).node_id)
    graph.remove_link(link.id)
    state.record_history(before, {target.file_id})

    state.undo()
    assert len(state.canvas.graph.links) == 2
    assert target.file_id in state.canvas.stale_node_ids

    state.redo()
    assert len(state.canvas.graph.links) == 1
    assert target.file_id in state.canvas.stale_node_ids


def test_ctrl_z_and_ctrl_y_shortcuts_dispatch_undo_and_redo(monkeypatch):
    state = _completed_state()
    source = state.canvas.graph.nodes[0]
    before = copy.deepcopy(state.canvas.graph)
    source.params["path"] = "changed.pdf"
    state.record_history(before, {source.file_id})
    monkeypatch.setattr(app.imgui, "is_any_item_active", lambda: False)

    monkeypatch.setattr(
        app.imgui,
        "shortcut",
        lambda chord, _flags: chord == (app.imgui.Key.mod_ctrl | app.imgui.Key.z),
    )
    app._draw_shortcuts(state)
    assert state.canvas.graph.nodes[0].params["path"] == ""

    monkeypatch.setattr(
        app.imgui,
        "shortcut",
        lambda chord, _flags: chord == (app.imgui.Key.mod_ctrl | app.imgui.Key.y),
    )
    app._draw_shortcuts(state)
    assert state.canvas.graph.nodes[0].params["path"] == "changed.pdf"


def test_merge_link_reorder_is_undoable_and_preserves_results():
    state = app.AppState()
    graph = adapter.Graph.empty()
    source_a = graph.add_node("extract_text", (0.0, 0.0))
    source_b = graph.add_node("extract_text", (0.0, 1.0))
    merge = graph.add_node("merge", (1.0, 0.0))
    graph.connect(source_a.outputs[0], merge.inputs[0])
    graph.connect(source_b.outputs[0], merge.inputs[0])
    state.canvas.graph = graph
    state.node_outputs[merge.file_id] = {"text": "old"}
    state.canvas.node_outputs = state.node_outputs
    before = copy.deepcopy(graph)
    second = graph.links[-1]
    graph.move_link(second.id, -1)
    state.canvas.semantic_change({merge.file_id}, before=before)

    state.undo()
    assert [link.id for link in state.canvas.graph.links] == [1, 2]
    assert merge.file_id in state.node_outputs

    state.redo()
    assert [link.id for link in state.canvas.graph.links] == [2, 1]
    assert merge.file_id in state.node_outputs


def test_undo_redo_node_add_removes_and_restores_node_without_result():
    state = _completed_state()
    before = copy.deepcopy(state.canvas.graph)
    node = state.canvas.graph.add_node("viewer", (900.0, 500.0))
    state.record_history(before, set())

    state.undo()
    assert state.canvas.graph.find_node(node.id) is None
    assert node.file_id not in state.node_outputs

    state.redo()
    assert state.canvas.graph.find_node(node.id) is not None
    assert node.file_id not in state.node_outputs


def test_export_reuses_fresh_target_and_runs_only_stale_target_chain(
    tmp_path, monkeypatch
):
    state, nodes = state_with_two_chains()
    source_a, extract_a, viewer, source_b, extract_b, gallery = nodes
    skipped_viewer = state.canvas.graph.add_node("viewer", (4.0, 0.0))
    state.current_path = tmp_path / "recipe.interact"
    state.node_outputs = {
        source_a.file_id: {
            "document": {"sha256": "a" * 64, "data": b"a"}
        },
        extract_a.file_id: {"text": "cached viewer text"},
        viewer.file_id: {},
        source_b.file_id: {
            "document": {"sha256": "b" * 64, "data": b"b"}
        },
        extract_b.file_id: {"images": []},
        gallery.file_id: {},
    }
    state.canvas.node_outputs = state.node_outputs
    state.source_documents = {
        "a" * 64: state.node_outputs[source_a.file_id]["document"],
        "b" * 64: state.node_outputs[source_b.file_id]["document"],
    }
    state.canvas.node_states = {
        node.file_id: "done" for node in nodes
    }
    state.canvas.stale_node_ids.add(gallery.file_id)
    destination = tmp_path / "chosen"
    destination.mkdir()
    (destination / "recipe-export").mkdir()
    (destination / "recipe-export" / "keep.txt").write_text("keep")
    state.export_extension = ".txt"
    observed = {}

    def fake_engine_run(graph, **_kwargs):
        observed["node_ids"] = {node.file_id for node in graph.nodes}
        return {
            "node_outputs": {
                source_b.file_id: {"document": state.node_outputs[source_b.file_id]["document"]},
                extract_b.file_id: {"images": []},
                gallery.file_id: {},
            },
            "source_documents": {
                "b" * 64: state.node_outputs[source_b.file_id]["document"]
            },
            "viewer_items": [],
            "galleries": [{"node_id": gallery.file_id, "images": []}],
            "failures": [],
            "warnings": [],
            "cancelled": False,
        }

    monkeypatch.setattr(app.adapter, "run_graph", fake_engine_run)
    monkeypatch.setattr(app.cache, "enforce_limit", lambda: None)

    app._start_export(state, destination)
    finish_run(state)

    assert observed["node_ids"] == {
        source_b.file_id,
        extract_b.file_id,
        gallery.file_id,
    }
    assert skipped_viewer.file_id not in observed["node_ids"]
    output_folder = destination / "recipe-export-2"
    assert (output_folder / "viewer-001.txt").read_text(encoding="utf-8") == (
        "cached viewer text\n"
    )
    assert (destination / "recipe-export" / "keep.txt").read_text() == "keep"
    assert "Skipped 1 unfinished Viewer or Gallery target." in state.run_message
    assert "No unfinished" not in state.run_message


def test_export_failure_writes_nothing_and_is_reported(tmp_path, monkeypatch):
    state = state_with_saved_example()
    destination = tmp_path / "chosen"
    destination.mkdir()
    monkeypatch.setattr(
        app.adapter,
        "run_graph",
        lambda *_args, **_kwargs: {
            "node_outputs": {},
            "source_documents": {},
            "viewer_items": [],
            "galleries": [],
            "failures": [
                {"node_id": "source", "message": "source failed"}
            ],
            "warnings": [],
            "cancelled": False,
        },
    )
    monkeypatch.setattr(app.cache, "enforce_limit", lambda: None)

    app._start_export(state, destination)
    finish_run(state)

    assert list(destination.iterdir()) == []
    assert state.export_error_message == "node 'source': source failed"
    assert app.status_text(state) == "node 'source': source failed"


def test_cancelled_export_removes_new_export_folder(tmp_path, monkeypatch):
    state = state_with_saved_example()
    destination = tmp_path / "chosen"
    destination.mkdir()
    viewer = next(
        node for node in state.canvas.graph.nodes if node.type_name == "viewer"
    )

    def cancel_during_export(_result, _directory, *, cancel, **_kwargs):
        cancel.set()
        raise app.ExportCancelled()

    monkeypatch.setattr(
        app.adapter,
        "run_graph",
        lambda *_args, **_kwargs: {
            "node_outputs": {},
            "source_documents": {},
            "viewer_items": [{"node_id": viewer.file_id, "text": "text"}],
            "galleries": [],
            "failures": [],
            "warnings": [],
            "cancelled": False,
        },
    )
    monkeypatch.setattr(app, "export_result", cancel_during_export)
    monkeypatch.setattr(app.cache, "enforce_limit", lambda: None)

    app._start_export(state, destination)
    finish_run(state)

    assert list(destination.iterdir()) == []
    assert state.run_message == "Export cancelled."


def test_ui_export_file_names_match_engine_export_for_same_graph(
    tmp_path, monkeypatch
):
    from interact.engine import run_graph
    from reportlab.pdfgen import canvas as pdf_canvas

    def create_export_pdf(path, text):
        document = pdf_canvas.Canvas(str(path), pagesize=(300, 400))
        document.drawString(40, 350, text)
        document.showPage()
        document.save()
        return path

    source_a_path = create_export_pdf(tmp_path / "alpha.pdf", "Alpha export")
    source_b_path = create_export_pdf(tmp_path / "beta.pdf", "Beta export")
    graph = adapter.Graph.empty()
    source_b = graph.add_node(
        "pdf_source",
        (0.0, 0.0),
        params={"path": str(source_b_path), "sha256": None},
    )
    extract_b = graph.add_node("extract_text", (1.0, 0.0))
    viewer_b = graph.add_node("viewer", (2.0, 0.0))
    source_a = graph.add_node(
        "pdf_source",
        (0.0, 1.0),
        params={"path": str(source_a_path), "sha256": None},
    )
    extract_a = graph.add_node("extract_text", (1.0, 1.0))
    viewer_a = graph.add_node("viewer", (2.0, 1.0))
    graph.connect(source_b.outputs[0], extract_b.inputs[0])
    graph.connect(extract_b.outputs[0], viewer_b.inputs[0])
    graph.connect(source_a.outputs[0], extract_a.inputs[0])
    graph.connect(extract_a.outputs[0], viewer_a.inputs[0])
    recipe_path = tmp_path / "recipe.interact"
    state = app.AppState()
    state.canvas.graph = graph
    state.current_path = recipe_path
    ui_parent = tmp_path / "ui"
    ui_parent.mkdir()
    monkeypatch.setattr(app.cache, "enforce_limit", lambda: None)

    app._start_export(state, ui_parent)
    finish_run(state)

    cli_result = run_graph(
        adapter._engine_graph(graph),
        recipe_path,
    )
    cli_files = app.export_result(cli_result, tmp_path / "cli")
    ui_folder = ui_parent / "recipe-export"
    ui_files = sorted(ui_folder.iterdir())
    assert [path.name for path in ui_files] == [
        path.name for path in cli_files
    ]
    assert [path.read_bytes() for path in ui_files] == [
        path.read_bytes() for path in cli_files
    ]