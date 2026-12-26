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
    assert app._with_interact_suffix(Path("archive.INTERACT")) == Path("archive.INTERACT")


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
    for text in ("", "1,,3", "0,2", "1.5", "x"):
        try:
            app.parse_one_based_indexes(text)
        except ValueError as error:
            assert "1-based" in str(error)
        else:
            raise AssertionError(f"bad Pick input accepted: {text!r}")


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

    message = "Save the recipe first, or choose a full path."
    assert state.run_refusal_message == message
    assert state.canvas.stale_node_ids == {"old-result"}
    assert app.status_text(state) == message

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
    assert f"{node.name}.document" in state.run_refusal_message
    assert state.node_outputs == previous_outputs
    assert state.source_documents == {"old-sha": {"data": b"retained"}}


@pytest.mark.parametrize(
    ("refusal", "expected_message"),
    [
        ("missing", "Connect required inputs:"),
        ("invalid", "unknown param"),
        ("empty_path", "Choose a PDF path"),
        ("unsaved_relative", "Save the recipe first, or choose a full path."),
    ],
)
def test_run_refusals_preserve_previous_results(refusal, expected_message):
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
    assert state.canvas.node_states == previous_states


def test_node_cancelled_event_and_cancelled_run_status_are_applied_on_gui_thread():
    state = app.AppState()
    state.run_events.put(
        ("event", {"type": "node_cancelled", "node_id": "node-1"})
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

    assert state.canvas.node_states["node-1"] == "cancelled"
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


def test_canvas_graph_edits_are_rejected_during_a_run(monkeypatch):
    canvas_state = app.canvas.CanvasState(graph=adapter.initial_graph())
    canvas_state.edits_disabled = True
    original_nodes = copy.deepcopy(canvas_state.graph.nodes)
    original_links = copy.deepcopy(canvas_state.graph.links)
    rejected = []
    monkeypatch.setattr(app.canvas.ed, "begin_create", lambda *_args: True)
    monkeypatch.setattr(app.canvas.ed, "query_new_link", lambda *_args: True)
    monkeypatch.setattr(app.canvas.ed, "reject_new_item", lambda *_args: rejected.append("link"))
    monkeypatch.setattr(app.canvas.ed, "end_create", lambda: None)
    monkeypatch.setattr(app.canvas.ed, "begin_delete", lambda: True)

    deleted_link_queries = iter((True, False))
    deleted_node_queries = iter((True, False))
    monkeypatch.setattr(
        app.canvas.ed,
        "query_deleted_link",
        lambda _link_id: next(deleted_link_queries),
    )
    monkeypatch.setattr(
        app.canvas.ed,
        "query_deleted_node",
        lambda _node_id: next(deleted_node_queries),
    )
    monkeypatch.setattr(
        app.canvas.ed,
        "reject_deleted_item",
        lambda: rejected.append("delete"),
    )
    monkeypatch.setattr(app.canvas.ed, "end_delete", lambda: None)
    canvas_state.add_menu_open = True
    monkeypatch.setattr(
        app.canvas.ed,
        "show_background_context_menu",
        lambda: pytest.fail("context menus must not open during a run"),
    )

    app.canvas._handle_new_links(canvas_state, copy.deepcopy(canvas_state.graph))
    app.canvas._handle_deletions(canvas_state, copy.deepcopy(canvas_state.graph))
    app.canvas._handle_context_menu(canvas_state, copy.deepcopy(canvas_state.graph))

    assert rejected == ["link", "delete", "delete"]
    assert canvas_state.graph.nodes == original_nodes
    assert canvas_state.graph.links == original_links
    assert canvas_state.add_menu_open is False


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


def test_new_run_replaces_results_clears_stale_and_preserves_collapse_choice():
    state = state_with_saved_example()
    node_id = state.canvas.graph.nodes[0].file_id
    state.canvas.collapsed_node_ids.add(node_id)
    state.canvas.stale_node_ids.add(node_id)
    state.node_outputs[node_id] = {"old": "result"}
    state.source_documents["old-sha"] = {"data": b"old"}

    app._start_run(state)

    assert state.node_outputs == {}
    assert state.source_documents == {}
    assert state.canvas.stale_node_ids == set()
    assert state.canvas.collapsed_node_ids == {node_id}
    finish_run(state)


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