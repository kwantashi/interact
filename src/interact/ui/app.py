"""Desktop window and main loop for Interact project files."""

from __future__ import annotations

import copy
import os
import queue
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from imgui_bundle import (
    hello_imgui,  # type: ignore[import-not-found]
    imgui,
    imgui_node_editor as ed,  # type: ignore[import-not-found]
    immapp,
    ImVec2,
)

from interact import cache, thumbnails
from interact.engine import _execution_order
from interact.errors import ExportCancelled, ExportProblem, InvalidGraphError
from interact.export import export_result
from interact.format import graph_from_data
from interact.validate import validate_graph
from interact.ui import adapter, canvas, theme, win_dialogs

_ENGINE_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="interact-engine")


@dataclass
class GraphHistoryEntry:
    before: adapter.Graph
    after: adapter.Graph
    affected_node_ids: set[str] = field(default_factory=set)


@dataclass
class AppState:
    canvas: canvas.CanvasState = field(default_factory=lambda: canvas.CanvasState(graph=adapter.Graph.empty()))
    current_path: Path | None = None
    saved_snapshot: str = ""
    selected_node_id: int | None = None
    selected_node_ids: set[int] = field(default_factory=set)
    open_dialog: Any = None
    save_dialog: Any = None
    pdf_dialog: Any = None
    export_dialog: Any = None
    export_extension: str = ".txt"
    pending_action: str = ""
    show_unsaved_prompt: bool = False
    error_message: str = ""
    run_future: Future[None] | None = None
    thumbnail_future: Future[None] | None = None
    cancel_event: threading.Event | None = None
    run_events: queue.Queue[tuple[str, Any]] = field(default_factory=queue.Queue)
    run_active: bool = False
    node_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    source_documents: dict[str, dict[str, Any]] = field(default_factory=dict)
    run_failures: list[dict[str, Any]] = field(default_factory=list)
    run_warnings: list[str] = field(default_factory=list)
    run_message: str = ""
    run_node_ids: set[str] = field(default_factory=set)
    job_run_node_ids: set[str] = field(default_factory=set)
    job_kind: str = ""
    run_skipped_count: int = 0
    export_skipped_count: int = 0
    export_error_message: str = ""
    export_status_message: str = ""
    thumbnail_active: bool = False
    thumbnail_cancel_event: threading.Event | None = None
    thumbnail_batch_id: int | None = None
    thumbnail_batch_sequence: int = 0
    thumbnail_inspector_node_id: int | None = None
    thumbnail_error: str = ""
    free_image_cache_pending: bool = False
    node_errors: dict[str, dict[str, str]] = field(default_factory=dict)
    undo_stack: list[GraphHistoryEntry] = field(default_factory=list)
    redo_stack: list[GraphHistoryEntry] = field(default_factory=list)
    run_refusal_message: str = ""
    pick_drafts: dict[str, str] = field(default_factory=dict)
    pick_draft_errors: dict[str, str] = field(default_factory=dict)
    active_pick_node_id: str | None = None

    def __post_init__(self) -> None:
        self.saved_snapshot = adapter.graph_snapshot(self.canvas.graph)
        self.canvas.on_semantic_change = lambda affected, removed, before: self.record_history(before, affected, removed)
        self.canvas.on_position_change = lambda before: self.record_history(before, set())
        self.canvas.on_run_to_node = lambda node_id: _start_run(self, node_id)

    def record_history(
        self,
        before: adapter.Graph,
        affected_node_ids: set[str],
        removed_node_ids: set[str] | None = None,
    ) -> None:
        self.run_refusal_message = ""
        self.export_error_message = ""
        self.export_status_message = ""
        after = copy.deepcopy(self.canvas.graph)
        entry = GraphHistoryEntry(copy.deepcopy(before), after, affected_node_ids)
        self.undo_stack.append(entry)
        self.redo_stack.clear()
        if len(self.undo_stack) > 100:
            self.undo_stack.pop(0)
        invalidate_results_from(self, affected_node_ids, removed_node_ids or set())

    def restore_history(self, graph: adapter.Graph, affected_node_ids: set[str]) -> None:
        self.run_refusal_message = ""
        self.export_error_message = ""
        self.export_status_message = ""
        current_ids = {node.file_id for node in self.canvas.graph.nodes}
        target_ids = {node.file_id for node in graph.nodes}
        removed_ids = current_ids - target_ids
        if self.canvas.editor is not None:
            if ed.get_current_editor() == self.canvas.editor:
                ed.set_current_editor(None)
            ed.destroy_editor(self.canvas.editor)
        self.canvas.editor = None
        self.canvas.graph = copy.deepcopy(graph)
        self.canvas.placed_nodes.clear()
        self.canvas.frame = 0
        self.canvas.fit_on_frame = 2
        self.selected_node_id = None
        self.selected_node_ids.clear()
        invalidate_results_from(self, affected_node_ids, removed_ids)

    def undo(self) -> None:
        if self.run_active or self.worker_alive:
            return
        if not self.undo_stack:
            return
        entry = self.undo_stack.pop()
        current = copy.deepcopy(self.canvas.graph)
        self.redo_stack.append(GraphHistoryEntry(current, entry.after, entry.affected_node_ids))
        self.restore_history(entry.before, entry.affected_node_ids)

    def redo(self) -> None:
        if self.run_active or self.worker_alive:
            return
        if not self.redo_stack:
            return
        entry = self.redo_stack.pop()
        current = copy.deepcopy(self.canvas.graph)
        self.undo_stack.append(GraphHistoryEntry(current, entry.after, entry.affected_node_ids))
        self.restore_history(entry.after, entry.affected_node_ids)

    def reset_run_results(self) -> None:
        _cancel_thumbnail_batch(self)
        self.node_outputs.clear()
        self.source_documents.clear()
        self.canvas.thumbnail_pngs.clear()
        self.run_failures.clear()
        self.run_warnings.clear()
        self.node_errors.clear()
        self.canvas.node_states.clear()
        self.canvas.node_outputs.clear()
        self.canvas.node_errors.clear()
        self.canvas.stale_node_ids.clear()
        self.run_message = ""
        self.run_refusal_message = ""
        self.export_error_message = ""
        self.export_status_message = ""
        self.run_node_ids.clear()
        self.job_run_node_ids.clear()
        self.run_skipped_count = 0
        self.export_skipped_count = 0
        self.thumbnail_error = ""
        self.thumbnail_inspector_node_id = None
        self.free_image_cache_pending = True

    @property
    def worker_alive(self) -> bool:
        return self.run_future is not None and not self.run_future.done()

    @property
    def dirty(self) -> bool:
        return adapter.graph_snapshot(self.canvas.graph) != self.saved_snapshot


def _toolbar(state: AppState) -> None:
    imgui.push_style_color(imgui.Col_.child_bg, theme.COLORS["toolbar"])
    imgui.begin_child("toolbar", ImVec2(0.0, theme.SIZES["toolbar_height"]), imgui.ChildFlags_.borders)
    imgui.set_cursor_pos(ImVec2(18.0, 12.0))
    imgui.text_colored(theme.COLORS["accent"], "INTERACT")
    imgui.same_line(112.0)
    imgui.text(state.current_path.name if state.current_path else "Untitled")
    if state.dirty:
        imgui.same_line()
        imgui.text_colored(theme.COLORS["warning"], "*")

    labels = (
        ("New", "new"),
        ("Open", "open"),
        ("Save", "save"),
        ("Save As", "save_as"),
        ("Export...", "export"),
    )
    button_width = sum(imgui.calc_text_size(label).x + 24.0 for label, _ in labels) + 330.0
    imgui.same_line(max(250.0, imgui.get_window_width() - button_width))
    imgui.begin_disabled(state.run_active or state.worker_alive)
    for index, (label, action) in enumerate(labels):
        if index:
            imgui.same_line()
        if action == "export":
            imgui.begin_disabled(state.thumbnail_active)
        clicked = imgui.button(label)
        if action == "export":
            imgui.end_disabled()
        if clicked:
            if action == "export":
                imgui.open_popup("Export format")
            else:
                _request_action(state, action)
    imgui.end_disabled()
    if imgui.begin_popup("Export format"):
        if imgui.button("Text (.txt)"):
            _choose_export_format(state, ".txt")
            imgui.close_current_popup()
        imgui.same_line()
        if imgui.button("Markdown (.md)"):
            _choose_export_format(state, ".md")
            imgui.close_current_popup()
        imgui.end_popup()
    imgui.same_line()
    if imgui.button("Fit graph"):
        state.canvas.fit_on_frame = state.canvas.frame
    imgui.begin_disabled(not state.node_outputs)
    imgui.same_line()
    if imgui.button("Collapse all"):
        state.canvas.set_all_previews_collapsed(True)
    imgui.same_line()
    if imgui.button("Expand all"):
        state.canvas.set_all_previews_collapsed(False)
    imgui.end_disabled()
    imgui.same_line()
    if state.run_active or state.worker_alive or state.thumbnail_active:
        can_cancel = state.cancel_event is not None and not state.cancel_event.is_set()
        imgui.begin_disabled(not can_cancel)
        if imgui.button("Cancel" if can_cancel else "Cancelling..."):
            _request_cancel(state)
        imgui.end_disabled()
    else:
        if imgui.button("Run (F5)"):
            _start_run(state)
    imgui.end_child()
    imgui.pop_style_color()


def _replace_graph(state: AppState, graph: adapter.Graph, path: Path | None) -> None:
    if state.canvas.editor is not None:
        if ed.get_current_editor() == state.canvas.editor:
            ed.set_current_editor(None)
        ed.destroy_editor(state.canvas.editor)
    state.canvas.editor = None
    state.canvas.graph = graph
    state.canvas.placed_nodes.clear()
    state.canvas.frame = 0
    state.canvas.fit_on_frame = 2
    state.selected_node_id = None
    state.selected_node_ids.clear()
    state.pick_drafts.clear()
    state.pick_draft_errors.clear()
    state.active_pick_node_id = None
    state.undo_stack.clear()
    state.redo_stack.clear()
    state.current_path = path
    state.run_refusal_message = ""
    state.saved_snapshot = adapter.graph_snapshot(graph)
    state.error_message = ""
    state.reset_run_results()
    state.canvas.collapsed_node_ids.clear()


def _with_interact_suffix(path: Path) -> Path:
    return path if path.suffix.lower() == ".interact" else path.with_name(f"{path.name}.interact")


def _recipe_folders_differ(first: Path, second: Path) -> bool:
    first_folder = os.path.normcase(os.path.dirname(os.path.abspath(first)))
    second_folder = os.path.normcase(os.path.dirname(os.path.abspath(second)))
    return first_folder != second_folder


def _make_pdf_source_paths_absolute(graph: adapter.Graph, old_path: Path) -> None:
    old_folder = os.path.dirname(os.path.abspath(old_path))
    for node in graph.nodes:
        if node.type_name != "pdf_source" or not isinstance(node.params, dict):
            continue
        path = node.params.get("path")
        if isinstance(path, str) and path and not os.path.isabs(path):
            node.params["path"] = os.path.abspath(os.path.join(old_folder, path))


def _save_to_path(state: AppState, path: Path) -> None:
    old_path = state.current_path
    rebase_paths = old_path is not None and _recipe_folders_differ(old_path, path)
    graph_to_save = copy.deepcopy(state.canvas.graph)
    if old_path is not None and rebase_paths:
        _make_pdf_source_paths_absolute(graph_to_save, old_path)

    adapter.save_file(graph_to_save, path)

    if old_path is not None and rebase_paths:
        _make_pdf_source_paths_absolute(state.canvas.graph, old_path)
        for entry in (*state.undo_stack, *state.redo_stack):
            _make_pdf_source_paths_absolute(entry.before, old_path)
            _make_pdf_source_paths_absolute(entry.after, old_path)
    state.current_path = path
    state.saved_snapshot = adapter.graph_snapshot(state.canvas.graph)


def _ensure_editor(state: AppState) -> None:
    if state.canvas.editor is not None:
        return
    state.canvas.create_editor()
    previous_editor = ed.get_current_editor()
    ed.set_current_editor(state.canvas.editor)
    theme.apply_node_editor_style()
    ed.set_current_editor(previous_editor)


def _save(state: AppState, save_as: bool = False) -> None:
    if save_as or state.current_path is None:
        default_path = str(state.current_path) if state.current_path else "Untitled.interact"
        state.save_dialog = win_dialogs.save_file(
            "Save Interact file", default_path, ["Interact files", "*.interact"]
        )
        return
    try:
        _save_to_path(state, state.current_path)
    except (OSError, ValueError) as error:
        state.error_message = str(error)
        state.pending_action = ""
        return


def _continue_pending_action(state: AppState) -> None:
    action = state.pending_action
    state.pending_action = ""
    if action == "new":
        _cancel_thumbnail_batch(state)
        _replace_graph(state, adapter.Graph.empty(), None)
    elif action == "open":
        _cancel_thumbnail_batch(state)
        state.open_dialog = win_dialogs.open_file(
            "Open Interact file", filters=["Interact files", "*.interact"]
        )
    elif action == "save":
        _save(state, save_as=state.current_path is None)
    elif action == "save_as":
        _save(state, save_as=True)
    elif action == "close":
        _cancel_thumbnail_batch(state)
        if state.cancel_event is not None:
            state.cancel_event.set()
        hello_imgui.get_runner_params().app_shall_exit = True


def _graph_subset(graph: adapter.Graph, file_ids: set[str]) -> adapter.Graph:
    subset = copy.deepcopy(graph)
    subset.nodes = [node for node in subset.nodes if node.file_id in file_ids]
    node_by_port = {
        port.id: node.file_id
        for node in graph.nodes
        for port in (*node.inputs, *node.outputs)
    }
    subset.links = [
        link
        for link in subset.links
        if node_by_port.get(link.output_port_id) in file_ids
        and node_by_port.get(link.input_port_id) in file_ids
    ]
    return subset


def _node_label(node: adapter.Node) -> str:
    return node.name or node.type_name


def _node_incomplete_reasons(
    state: AppState,
    graph: adapter.Graph,
    node: adapter.Node,
) -> list[str]:
    label = _node_label(node)
    linked_input_ids = {link.input_port_id for link in graph.links}
    reasons = [
        f"{label}.{port.name}: required input is not connected"
        for port in node.inputs
        if port.id not in linked_input_ids
    ]

    params = node.params if isinstance(node.params, dict) else {}
    if node.type_name == "pdf_source":
        path = params.get("path")
        if isinstance(path, str) and not path.strip():
            reasons.append(f"{label}: PDF path is empty")
        elif isinstance(path, str) and state.current_path is None and not os.path.isabs(path):
            reasons.append(f"{label}: relative PDF path requires a saved recipe")
    elif node.type_name == "library_source":
        entry_id = params.get("entry_id")
        if isinstance(entry_id, str) and not entry_id.strip():
            reasons.append(f"{label}: library entry is empty")

    node_graph = _graph_subset(graph, {node.file_id})
    try:
        validation_errors = validate_graph(
            graph_from_data(adapter.graph_to_document(node_graph)),
            allow_unconnected=True,
        )
    except (KeyError, TypeError, ValueError) as error:
        validation_errors = [str(error)]
    if validation_errors:
        reasons.append(f"{label}: invalid params ({'; '.join(validation_errors)})")
    return reasons


def _linked_sources_by_node(graph: adapter.Graph) -> dict[str, set[str]]:
    node_by_port = {
        port.id: node.file_id
        for node in graph.nodes
        for port in (*node.inputs, *node.outputs)
    }
    sources: dict[str, set[str]] = {node.file_id: set() for node in graph.nodes}
    for link in graph.links:
        source_id = node_by_port.get(link.output_port_id)
        target_id = node_by_port.get(link.input_port_id)
        if source_id is not None and target_id in sources:
            sources[target_id].add(source_id)
    return sources


def _upstream_node_ids(graph: adapter.Graph, target_node_id: int) -> set[str]:
    target = graph.find_node(target_node_id)
    if target is None:
        return set()
    sources = _linked_sources_by_node(graph)
    included = {target.file_id}
    pending = [target.file_id]
    while pending:
        current = pending.pop()
        for source_id in sources[current] - included:
            included.add(source_id)
            pending.append(source_id)
    return included


def _format_skipped_reasons(
    graph: adapter.Graph,
    skipped_ids: set[str],
    local_reasons: dict[str, list[str]],
    sources_by_node: dict[str, set[str]],
) -> str:
    nodes = {node.file_id: node for node in graph.nodes}
    details = []
    for node in graph.nodes:
        if node.file_id not in skipped_ids:
            continue
        reasons = local_reasons.get(node.file_id, [])
        if reasons:
            details.extend(reasons)
            continue
        blockers = [
            _node_label(nodes[source_id])
            for source_id in sources_by_node[node.file_id]
            if source_id in skipped_ids and source_id in nodes
        ]
        if blockers:
            details.append(
                f"{_node_label(node)}: depends on unfinished node(s) "
                + ", ".join(blockers)
            )
    return "; ".join(details) or "the graph is empty"


def _start_run(state: AppState, target_node_id: int | None = None) -> None:
    if state.run_active or state.worker_alive:
        return

    _cancel_thumbnail_batch(state)
    state.thumbnail_error = ""
    state.run_refusal_message = ""
    state.export_error_message = ""
    state.run_skipped_count = 0
    state.export_status_message = ""
    graph = state.canvas.graph
    local_reasons = {
        node.file_id: _node_incomplete_reasons(state, graph, node)
        for node in graph.nodes
    }
    sources_by_node = _linked_sources_by_node(graph)

    if target_node_id is not None:
        run_node_ids = _upstream_node_ids(graph, target_node_id)
        if not run_node_ids:
            state.run_refusal_message = "Run to here refused: the selected node no longer exists."
            return
        incomplete_ids = {
            file_id for file_id in run_node_ids if local_reasons.get(file_id)
        }
        if incomplete_ids:
            details = _format_skipped_reasons(
                graph, incomplete_ids, local_reasons, sources_by_node
            )
            target = graph.find_node(target_node_id)
            state.run_refusal_message = (
                f"Run to here refused for {_node_label(target)}: {details}"
                if target is not None
                else f"Run to here refused: {details}"
            )
            return
        skipped_ids: set[str] = set()
    else:
        run_node_ids = {
            node.file_id
            for node in graph.nodes
            if not local_reasons.get(node.file_id)
        }
        changed = True
        while changed:
            changed = False
            for node in graph.nodes:
                file_id = node.file_id
                if file_id in run_node_ids and not sources_by_node[file_id].issubset(run_node_ids):
                    run_node_ids.remove(file_id)
                    changed = True
        skipped_ids = {node.file_id for node in graph.nodes} - run_node_ids
        if not run_node_ids:
            for file_id in skipped_ids:
                state.canvas.node_states[file_id] = "skipped"
            details = _format_skipped_reasons(
                graph, skipped_ids, local_reasons, sources_by_node
            )
            state.run_refusal_message = (
                f"No nodes can run ({len(skipped_ids)} skipped): {details}"
            )
            return

    graph_snapshot = _graph_subset(graph, run_node_ids)
    try:
        errors = validate_graph(
            graph_from_data(adapter.graph_to_document(graph_snapshot))
        )
    except (KeyError, TypeError, ValueError) as error:
        errors = [str(error)]
    if errors:
        prefix = "Run to here refused" if target_node_id is not None else "Run refused"
        state.run_refusal_message = f"{prefix}: " + "\n".join(errors)
        if target_node_id is None:
            for file_id in skipped_ids:
                state.canvas.node_states[file_id] = "skipped"
        return

    for file_id in skipped_ids:
        state.canvas.node_states[file_id] = "skipped"
    for file_id in run_node_ids:
        state.canvas.node_states.pop(file_id, None)
        state.node_errors.pop(file_id, None)
        state.canvas.stale_node_ids.discard(file_id)
    state.canvas.node_errors = state.node_errors
    state.run_failures = [
        failure
        for failure in state.run_failures
        if failure.get("node_id") not in run_node_ids
    ]
    state.run_node_ids = set(run_node_ids)
    state.job_run_node_ids = set(run_node_ids)
    state.job_kind = "run"
    state.run_skipped_count = len(skipped_ids)
    state.export_error_message = ""
    state.run_message = ""

    cancel_event = threading.Event()
    state.cancel_event = cancel_event
    state.run_active = True
    state.run_message = "Running..."
    recipe_path = state.current_path or (Path.cwd() / "Untitled.interact")

    def worker() -> None:
        def enqueue_event(event: dict[str, str]) -> None:
            state.run_events.put(("event", event))

        result: dict[str, Any]
        try:
            result = adapter.run_graph(
                graph_snapshot,
                recipe_path=recipe_path,
                on_event=enqueue_event,
                cancel=cancel_event,
            )
        except Exception as error:
            message = (
                "\n".join(error.errors)
                if isinstance(error, InvalidGraphError)
                else str(error)
            )
            result = {
                "node_outputs": {},
                "source_documents": {},
                "cancelled": cancel_event.is_set() if cancel_event is not None else False,
                "failures": [{"node_id": None, "kind": "runner_error", "message": message}],
                "warnings": [],
            }
        try:
            cache.enforce_limit()
        except Exception as error:
            result.setdefault("warnings", []).append(
                f"Cache cleanup failed: {error}"
            )
        state.run_events.put(("complete", result))

    state.run_future = _ENGINE_WORKER.submit(worker)


def _choose_export_format(state: AppState, extension: str) -> None:
    if extension not in {".txt", ".md"} or state.run_active or state.worker_alive:
        return
    if _file_dialog_open(state):
        return
    state.export_extension = extension
    state.export_error_message = ""
    state.export_status_message = ""
    state.export_dialog = win_dialogs.select_folder("Choose export folder")


def _ordered_node_ids(graph: adapter.Graph) -> list[str]:
    engine_graph = graph_from_data(adapter.graph_to_document(graph))
    return _execution_order(engine_graph)


def _cached_target_result(
    graph: adapter.Graph,
    node: adapter.Node,
    node_outputs: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    input_port = node.inputs[0]
    port_by_id = {
        port.id: port
        for item in graph.nodes
        for port in (*item.inputs, *item.outputs)
    }
    node_by_id = {item.id: item for item in graph.nodes}
    incoming = [
        link for link in graph.links if link.input_port_id == input_port.id
    ]
    values = []
    for link in incoming:
        source_port = port_by_id[link.output_port_id]
        source_node = node_by_id[source_port.node_id]
        values.append(
            node_outputs[source_node.file_id][source_port.name]
        )
    if node.type_name == "viewer":
        if len(values) != 1 or not isinstance(values[0], str):
            raise ValueError(f"Stored Viewer result for '{node.name}' is unavailable.")
        return {"node_id": node.file_id, "text": values[0]}
    if len(values) != 1 or not isinstance(values[0], list):
        raise ValueError(f"Stored Gallery result for '{node.name}' is unavailable.")
    return {"node_id": node.file_id, "images": values[0]}


def _new_export_directory(parent: Path, recipe_name: str) -> Path:
    base_name = f"{recipe_name}-export"
    suffix = 1
    while True:
        name = base_name if suffix == 1 else f"{base_name}-{suffix}"
        candidate = parent / name
        try:
            candidate.mkdir()
        except FileExistsError:
            suffix += 1
            continue
        return candidate


def _start_export(state: AppState, parent: Path) -> None:
    if state.run_active or state.worker_alive or state.thumbnail_active:
        return
    if state.export_extension not in {".txt", ".md"}:
        state.export_error_message = "Choose .txt or .md for text export."
        return

    _cancel_thumbnail_batch(state)
    state.thumbnail_error = ""
    state.run_refusal_message = ""
    state.export_error_message = ""
    state.export_status_message = ""
    graph = copy.deepcopy(state.canvas.graph)
    local_reasons = {
        node.file_id: _node_incomplete_reasons(state, graph, node)
        for node in graph.nodes
    }
    sources_by_node = _linked_sources_by_node(graph)
    targets = [
        node
        for node in graph.nodes
        if node.type_name in {"viewer", "gallery"}
    ]
    eligible: dict[str, set[str]] = {}
    skipped_count = 0
    for target in targets:
        chain = _upstream_node_ids(graph, target.id)
        if any(local_reasons.get(file_id) for file_id in chain):
            skipped_count += 1
        else:
            eligible[target.file_id] = chain

    if not eligible:
        if skipped_count:
            state.run_message = (
                f"No complete Viewer or Gallery targets; "
                f"skipped {skipped_count} unfinished Viewer or Gallery target(s)."
            )
        else:
            state.run_message = (
                "No Viewer or Gallery targets to export. "
                "No unfinished Viewer or Gallery targets were skipped."
            )
        state.export_status_message = state.run_message
        return

    node_outputs = {
        node_id: outputs.copy()
        for node_id, outputs in state.node_outputs.items()
    }
    source_documents = state.source_documents.copy()
    reusable: set[str] = set()
    for target_id, chain in eligible.items():
        if all(
            node_id in node_outputs
            and state.canvas.node_states.get(node_id) == "done"
            and node_id not in state.canvas.stale_node_ids
            for node_id in chain
        ):
            reusable.add(target_id)

    execute_node_ids = set().union(
        *(
            chain
            for target_id, chain in eligible.items()
            if target_id not in reusable
        )
    ) if len(reusable) < len(eligible) else set()
    locked_node_ids = set().union(*eligible.values())
    graph_snapshot = _graph_subset(graph, execute_node_ids)
    if execute_node_ids:
        try:
            errors = validate_graph(
                graph_from_data(adapter.graph_to_document(graph_snapshot))
            )
        except (KeyError, TypeError, ValueError) as error:
            errors = [str(error)]
        if errors:
            state.export_error_message = "Export refused: " + "\n".join(errors)
            return

    try:
        cached_results = {
            target.file_id: _cached_target_result(graph, target, node_outputs)
            for target in targets
            if target.file_id in reusable
        }
    except (KeyError, IndexError, TypeError, ValueError) as error:
        state.export_error_message = f"Cannot reuse stored results: {error}"
        return
    for file_id in execute_node_ids:
        state.canvas.node_states.pop(file_id, None)
        state.node_errors.pop(file_id, None)
        state.canvas.stale_node_ids.discard(file_id)
    state.canvas.node_errors = state.node_errors
    state.run_failures = [
        failure
        for failure in state.run_failures
        if failure.get("node_id") not in execute_node_ids
    ]
    state.run_node_ids = locked_node_ids
    state.job_run_node_ids = execute_node_ids
    state.job_kind = "export"
    state.export_skipped_count = skipped_count
    state.run_skipped_count = 0
    state.run_message = "Exporting..."

    cancel_event = threading.Event()
    state.cancel_event = cancel_event
    state.run_active = True
    recipe_path = state.current_path or (Path.cwd() / "Untitled.interact")
    recipe_name = state.current_path.stem if state.current_path else "Untitled"
    extension = state.export_extension

    def worker() -> None:
        result: dict[str, Any] = {
            "node_outputs": {},
            "source_documents": {},
            "failures": [],
            "warnings": [],
            "cancelled": False,
        }
        outcome: dict[str, Any] = {
            "job_kind": "export",
            "export_error": "",
            "export_path": "",
            "export_count": 0,
            "export_empty": False,
        }
        output_directory: Path | None = None
        try:
            if execute_node_ids:
                result = adapter.run_graph(
                    graph_snapshot,
                    recipe_path=recipe_path,
                    on_event=lambda event: state.run_events.put(("event", event)),
                    cancel=cancel_event,
                )
            if result.get("cancelled"):
                outcome["cancelled"] = True
            elif result.get("failures"):
                outcome["export_error"] = "; ".join(
                    (
                        f"node '{failure['node_id']}': "
                        if failure.get("node_id") is not None
                        else ""
                    )
                    + str(failure.get("message", "Node failed."))
                    for failure in result["failures"]
                )
            else:
                viewers = {
                    item["node_id"]: item
                    for item in result.get("viewer_items", [])
                }
                galleries = {
                    item["node_id"]: item
                    for item in result.get("galleries", [])
                }
                for target_id, item in cached_results.items():
                    target = next(node for node in targets if node.file_id == target_id)
                    if target.type_name == "viewer":
                        viewers[target_id] = item
                    else:
                        galleries[target_id] = item
                order = {
                    node_id: index
                    for index, node_id in enumerate(_ordered_node_ids(graph))
                }
                export_payload = {
                    "viewer_items": sorted(
                        viewers.values(),
                        key=lambda item: order[item["node_id"]],
                    ),
                    "galleries": sorted(
                        galleries.values(),
                        key=lambda item: order[item["node_id"]],
                    ),
                    "source_documents": {
                        **source_documents,
                        **result.get("source_documents", {}),
                    },
                }
                if not export_payload["viewer_items"] and not any(
                    gallery["images"] for gallery in export_payload["galleries"]
                ):
                    outcome["export_empty"] = True
                else:
                    output_directory = _new_export_directory(parent, recipe_name)
                    outputs = export_result(
                        export_payload,
                        output_directory,
                        cache_home=None,
                        cancel=cancel_event,
                        text_extension=extension,
                    )
                    outcome["export_count"] = len(outputs)
                    outcome["export_path"] = str(output_directory)
                    if not outputs:
                        output_directory.rmdir()
                        outcome["export_path"] = str(parent)
                        outcome["export_empty"] = True
        except ExportCancelled:
            outcome["cancelled"] = True
        except Exception as error:
            outcome["export_error"] = str(error)
        finally:
            if output_directory is not None and output_directory.exists():
                try:
                    if not any(output_directory.iterdir()):
                        output_directory.rmdir()
                except OSError as error:
                    detail = f"Cannot remove empty export folder: {error}"
                    outcome["export_error"] = (
                        f"{outcome['export_error']}; {detail}"
                        if outcome["export_error"]
                        else detail
                    )
            try:
                cache.enforce_limit()
            except Exception as error:
                result.setdefault("warnings", []).append(
                    f"Cache cleanup failed: {error}"
                )
            export_cancelled = bool(outcome.get("cancelled"))
            result.update(outcome)
            result["cancelled"] = export_cancelled or bool(
                result.get("cancelled")
            )
            state.run_events.put(("complete", result))

    state.run_future = _ENGINE_WORKER.submit(worker)


def invalidate_results_from(
    state: AppState,
    affected_node_ids: set[str],
    removed_node_ids: set[str] | None = None,
) -> None:
    """Mark affected descendants stale while retaining their previous outputs."""
    removed = removed_node_ids or set()
    downstream: dict[str, set[str]] = {node.file_id: set() for node in state.canvas.graph.nodes}
    for link in state.canvas.graph.links:
        output = state.canvas.graph.find_port(link.output_port_id)
        input_port = state.canvas.graph.find_port(link.input_port_id)
        source = state.canvas.graph.find_node(output.node_id) if output is not None else None
        target = state.canvas.graph.find_node(input_port.node_id) if input_port is not None else None
        if source is not None and target is not None:
            downstream[source.file_id].add(target.file_id)

    stale = set(affected_node_ids)
    pending = list(affected_node_ids)
    while pending:
        for child in downstream.get(pending.pop(), set()):
            if child not in stale:
                stale.add(child)
                pending.append(child)

    for file_id in removed:
        state.node_outputs.pop(file_id, None)
        state.node_errors.pop(file_id, None)
        state.canvas.node_outputs.pop(file_id, None)
        state.canvas.node_errors.pop(file_id, None)
        state.canvas.node_states.pop(file_id, None)
        state.canvas.stale_node_ids.discard(file_id)
        state.canvas.collapsed_node_ids.discard(file_id)
    state.canvas.stale_node_ids.update(stale - removed)


def _append_skipped_count(message: str, skipped_count: int) -> str:
    if skipped_count == 0:
        return message
    noun = "node" if skipped_count == 1 else "nodes"
    return f"{message} {skipped_count} {noun} skipped."


def _cancel_thumbnail_batch(state: AppState) -> None:
    cancel_event = state.thumbnail_cancel_event
    if cancel_event is not None:
        cancel_event.set()
        if state.cancel_event is cancel_event:
            state.cancel_event = None
    state.thumbnail_active = False
    state.thumbnail_cancel_event = None
    state.thumbnail_batch_id = None
    state.thumbnail_inspector_node_id = state.selected_node_id


def _thumbnail_references_to_render(
    state: AppState,
) -> tuple[list[dict[str, Any]], list[canvas.ImageReferenceKey]]:
    references: list[dict[str, Any]] = []
    keys: list[canvas.ImageReferenceKey] = []
    seen = set(state.canvas.thumbnail_pngs)
    for node in state.canvas.graph.nodes:
        preview = canvas.preview_for_node(state.canvas, node)
        collection = canvas.image_collection_items(preview)
        if collection is None:
            continue
        images, _ = collection
        limit = 50 if node.id == state.selected_node_id else 12
        for image in images[:limit]:
            key = canvas.image_reference_key(image)
            if key is None or key in seen:
                continue
            seen.add(key)
            references.append(image)
            keys.append(key)
    return references, keys


def _request_thumbnail_rendering(state: AppState) -> None:
    if (
        state.run_active
        or state.worker_alive
        or state.thumbnail_active
        or state.pending_action in {"new", "open", "close"}
        or state.open_dialog is not None
        or state.export_dialog is not None
    ):
        return
    state.thumbnail_inspector_node_id = state.selected_node_id
    references, keys = _thumbnail_references_to_render(state)
    if not references:
        return

    source_documents = state.source_documents.copy()
    cancel_event = threading.Event()
    state.thumbnail_batch_sequence += 1
    batch_id = state.thumbnail_batch_sequence
    state.thumbnail_batch_id = batch_id
    state.thumbnail_cancel_event = cancel_event
    state.cancel_event = cancel_event
    state.thumbnail_active = True
    state.thumbnail_error = ""

    def thumbnail_worker() -> None:
        def enqueue_thumbnail(position: int, png_bytes: bytes) -> None:
            if 0 <= position < len(keys):
                state.run_events.put(
                    ("thumbnail", (batch_id, keys[position], png_bytes))
                )

        cancelled = False
        try:
            rendered = thumbnails.render_thumbnails(
                references,
                source_documents,
                enqueue_thumbnail,
                cancel=cancel_event,
            )
            cancelled = not rendered
        except Exception as error:
            if not cancel_event.is_set():
                state.run_events.put(
                    ("thumbnail_error", (batch_id, str(error)))
                )
            else:
                cancelled = True
        finally:
            cancelled = cancelled or cancel_event.is_set()
            state.run_events.put(
                ("thumbnail_complete", (batch_id, cancelled))
            )

    try:
        state.thumbnail_future = _ENGINE_WORKER.submit(thumbnail_worker)
    except RuntimeError as error:
        state.thumbnail_active = False
        state.thumbnail_batch_id = None
        state.thumbnail_cancel_event = None
        state.cancel_event = None
        state.thumbnail_error = f"Thumbnail rendering failed: {error}"


def _request_thumbnails_for_selection_change(state: AppState) -> None:
    if state.selected_node_id != state.thumbnail_inspector_node_id:
        _request_thumbnail_rendering(state)


def _poll_run(state: AppState) -> None:
    while True:
        try:
            kind, payload = state.run_events.get_nowait()
        except queue.Empty:
            break
        if kind == "event":
            node_id = payload["node_id"]
            current_ids = {node.file_id for node in state.canvas.graph.nodes}
            if node_id not in current_ids:
                continue
            status_by_event = {
                "node_started": "running",
                "node_finished": "done",
                "node_failed": "failed",
                "node_skipped": "skipped",
                "node_cancelled": "cancelled",
            }
            node_status = status_by_event.get(payload["type"])
            if node_status is not None:
                state.canvas.node_states[node_id] = node_status
            if payload["type"] == "node_failed":
                state.node_errors[node_id] = {
                    "kind": str(payload.get("kind", "failure")),
                    "message": str(payload.get("message", "Node failed.")),
                }
        elif kind == "complete":
            completed_job = state.job_kind or payload.get("job_kind", "run")
            current_ids = {node.file_id for node in state.canvas.graph.nodes}
            node_outputs = {
                node_id: output
                for node_id, output in payload["node_outputs"].items()
                if node_id in current_ids
            }
            failures = [
                failure
                for failure in payload["failures"]
                if failure.get("node_id") is None
                or failure.get("node_id") in current_ids
            ]
            state.node_outputs.update(node_outputs)
            state.canvas.node_outputs = state.node_outputs
            state.source_documents.update(payload.get("source_documents", {}))
            state.run_failures.extend(failures)
            state.run_warnings.extend(payload.get("warnings", []))
            for failure in failures:
                failed_node_id = failure.get("node_id")
                if failed_node_id is not None:
                    state.node_errors[failed_node_id] = {
                        "kind": str(failure.get("kind", "failure")),
                        "message": str(failure.get("message", "Node failed.")),
                    }
            state.canvas.node_errors = state.node_errors
            state.run_active = False
            state.cancel_event = None
            if completed_job == "export":
                state.export_error_message = str(payload.get("export_error", ""))
                if payload.get("cancelled"):
                    state.run_message = "Export cancelled."
                elif state.export_error_message:
                    state.run_message = state.export_error_message
                elif payload.get("export_empty"):
                    state.run_message = "No files to export."
                else:
                    state.run_message = (
                        f"Exported {payload.get('export_count', 0)} files to "
                        f"{payload.get('export_path', '')}"
                    )
                if state.export_skipped_count:
                    noun = (
                        "target"
                        if state.export_skipped_count == 1
                        else "targets"
                    )
                    state.run_message += (
                        f". Skipped {state.export_skipped_count} unfinished "
                        f"Viewer or Gallery {noun}."
                    )
                elif not payload.get("cancelled") and not state.export_error_message:
                    state.run_message += (
                        ". No unfinished Viewer or Gallery targets were skipped."
                    )
                state.export_status_message = state.run_message
            elif payload["cancelled"]:
                state.run_message = _append_skipped_count(
                    "Run cancelled.", state.run_skipped_count
                )
            elif failures:
                state.run_message = _append_skipped_count(
                    failures[0].get(
                        "message", failures[0].get("error", "Run failed.")
                    ),
                    state.run_skipped_count,
                )
            else:
                state.run_message = _append_skipped_count(
                    "Run complete. Outputs are ready.",
                    state.run_skipped_count,
                )
            state.run_node_ids.clear()
            state.job_run_node_ids.clear()
            state.run_skipped_count = 0
            state.job_kind = ""
            state.run_future = None
            _request_thumbnail_rendering(state)
        elif kind == "thumbnail":
            batch_id, key, png_bytes = payload
            cancel_event = state.thumbnail_cancel_event
            if (
                batch_id == state.thumbnail_batch_id
                and state.thumbnail_active
                and cancel_event is not None
                and not cancel_event.is_set()
            ):
                state.canvas.thumbnail_pngs[key] = png_bytes
        elif kind == "thumbnail_error":
            batch_id, message = payload
            if batch_id == state.thumbnail_batch_id:
                state.thumbnail_error = f"Thumbnail rendering failed: {message}"
        elif kind == "thumbnail_complete":
            batch_id, cancelled = payload
            if batch_id == state.thumbnail_batch_id:
                state.thumbnail_active = False
                state.thumbnail_batch_id = None
                state.thumbnail_cancel_event = None
                state.cancel_event = None
                if cancelled:
                    state.run_message = "Thumbnail rendering cancelled."
    if state.run_future is not None and state.run_future.done():
        state.run_future = None
        if not state.run_active and not state.job_kind:
            state.run_node_ids.clear()
            state.job_run_node_ids.clear()
    if state.thumbnail_future is not None and state.thumbnail_future.done():
        state.thumbnail_future = None


def _request_cancel(state: AppState) -> None:
    if state.run_active and state.cancel_event is not None and not state.cancel_event.is_set():
        state.cancel_event.set()
        state.run_message = "Cancelling... finishing the current node"
    elif (
        state.thumbnail_active
        and state.thumbnail_cancel_event is not None
        and not state.thumbnail_cancel_event.is_set()
    ):
        state.thumbnail_cancel_event.set()
        state.thumbnail_inspector_node_id = state.selected_node_id
        state.run_message = "Cancelling thumbnail rendering..."


def _duplicate_selected(state: AppState) -> None:
    if not state.selected_node_ids:
        return
    before = copy.deepcopy(state.canvas.graph)
    duplicates = state.canvas.graph.duplicate_nodes(state.selected_node_ids)
    state.record_history(before, set())
    state.selected_node_ids = {node.id for node in duplicates}
    if duplicates:
        state.selected_node_id = duplicates[-1].id


def _request_action(state: AppState, action: str) -> None:
    if state.run_active or state.worker_alive:
        return
    if action in {"new", "open"}:
        _cancel_thumbnail_batch(state)
    if _file_dialog_open(state) and (
        action in {"new", "open", "save_as"}
        or (action == "save" and state.current_path is None)
    ):
        return
    if action in {"save", "save_as"}:
        _save(state, save_as=action == "save_as")
        return
    state.pending_action = action
    if state.dirty:
        state.show_unsaved_prompt = True
    else:
        _continue_pending_action(state)


def _file_dialog_open(state: AppState) -> bool:
    return any(
        dialog is not None
        for dialog in (
            state.open_dialog,
            state.save_dialog,
            state.pdf_dialog,
            state.export_dialog,
        )
    )


def _poll_file_dialog(
    state: AppState,
    attribute: str,
    consume_result: Any,
) -> None:
    dialog = getattr(state, attribute)
    if dialog is None:
        return
    try:
        if not dialog.ready():
            return
        setattr(state, attribute, None)
        result = dialog.result()
        consume_result(result)
    except Exception as error:
        setattr(state, attribute, None)
        state.pending_action = ""
        state.error_message = f"File dialog failed: {error}"


def _poll_dialogs(state: AppState) -> None:
    def consume_open(paths: Any) -> None:
        if paths:
            _open_file(state, Path(paths[0]))

    def consume_save(path: Any) -> None:
        if path:
            selected_path = Path(path)
            final_path = _with_interact_suffix(selected_path)
            if final_path != selected_path and final_path.exists():
                state.error_message = (
                    f"{final_path.name} already exists. Choose it in the list to replace it."
                )
                state.pending_action = ""
                return
            path = str(final_path)
            try:
                _save_to_path(state, Path(path))
            except (OSError, ValueError) as error:
                state.error_message = str(error)
                state.pending_action = ""
            else:
                if state.pending_action:
                    _continue_pending_action(state)
        else:
            state.pending_action = ""

    def consume_pdf(paths: Any) -> None:
        if paths:
            node = state.canvas.graph.find_node(state.selected_node_id or -1)
            if node is not None and node.type_name == "pdf_source":
                before = copy.deepcopy(state.canvas.graph)
                node.params["path"] = paths[0]
                state.canvas.semantic_change({node.file_id}, before=before)

    def consume_export(folder: Any) -> None:
        if folder:
            _start_export(state, Path(folder))

    _poll_file_dialog(state, "open_dialog", consume_open)
    _poll_file_dialog(state, "save_dialog", consume_save)
    _poll_file_dialog(state, "pdf_dialog", consume_pdf)
    _poll_file_dialog(state, "export_dialog", consume_export)


def _draw_unsaved_prompt(state: AppState) -> None:
    if state.show_unsaved_prompt:
        imgui.open_popup("Unsaved changes")
        state.show_unsaved_prompt = False
    if not imgui.begin_popup_modal("Unsaved changes", None, imgui.WindowFlags_.always_auto_resize)[0]:
        return
    imgui.text_wrapped("Save changes before continuing?")
    imgui.separator()
    if imgui.button("Save", ImVec2(96.0, 0.0)):
        _save(state, save_as=state.current_path is None)
        if state.error_message:
            pass
        elif state.save_dialog is not None:
            imgui.close_current_popup()
        elif state.current_path is not None and not state.dirty:
            _continue_pending_action(state)
            imgui.close_current_popup()
    imgui.same_line()
    if imgui.button("Discard", ImVec2(96.0, 0.0)):
        _continue_pending_action(state)
        imgui.close_current_popup()
    imgui.same_line()
    if imgui.button("Cancel", ImVec2(96.0, 0.0)):
        state.pending_action = ""
        imgui.close_current_popup()
    imgui.end_popup()


def _draw_file_error(state: AppState) -> None:
    if state.error_message:
        imgui.open_popup("File operation failed")
    viewport = imgui.get_main_viewport()
    imgui.set_next_window_pos(
        viewport.pos + viewport.size * 0.5,
        imgui.Cond_.always,
        ImVec2(0.5, 0.5),
    )
    imgui.set_next_window_size(ImVec2(600.0, 150.0), imgui.Cond_.always)
    if imgui.begin_popup_modal(
        "File operation failed",
        None,
        imgui.WindowFlags_.no_resize | imgui.WindowFlags_.no_saved_settings,
    )[0]:
        imgui.text_wrapped(state.error_message)
        if imgui.button("OK", ImVec2(100.0, 0.0)):
            state.error_message = ""
            if state.pending_action and state.dirty:
                state.show_unsaved_prompt = True
            imgui.close_current_popup()
        imgui.end_popup()


def _open_file(state: AppState, path: Path) -> bool:
    try:
        candidate = adapter.load_file(path)
    except ValueError as error:
        state.error_message = str(error)
        return False
    _replace_graph(state, candidate, path)
    return True


def parse_one_based_indexes(text: str) -> list[int]:
    values = [value.strip() for value in text.split(",")]
    if not values or any(not value for value in values):
        raise ValueError("Enter one or more 1-based numbers, for example 1,3,5.")
    try:
        indexes = [int(value) for value in values]
    except ValueError as error:
        raise ValueError("Items must be 1-based numbers, for example 1,3,5.") from error
    if any(index < 1 for index in indexes):
        raise ValueError("Items must be 1-based numbers, for example 1,3,5.")
    if len(set(indexes)) != len(indexes):
        raise ValueError("Items must not contain duplicates.")
    return indexes


def _apply_pick_draft(state: AppState, node_file_id: str) -> bool:
    node = next((item for item in state.canvas.graph.nodes if item.file_id == node_file_id), None)
    if node is None:
        state.pick_drafts.pop(node_file_id, None)
        state.pick_draft_errors.pop(node_file_id, None)
        return True
    if (state.run_active or state.worker_alive) and node_file_id in state.run_node_ids:
        return True
    if node_file_id not in state.pick_drafts:
        return True
    try:
        indexes = parse_one_based_indexes(state.pick_drafts[node_file_id])
    except ValueError as error:
        state.pick_draft_errors[node_file_id] = str(error)
        return False

    if indexes != node.params.get("items", []):
        before = copy.deepcopy(state.canvas.graph)
        node.params["items"] = indexes
        state.canvas.semantic_change({node.file_id}, before=before)
    state.pick_drafts.pop(node_file_id, None)
    state.pick_draft_errors.pop(node_file_id, None)
    return True


def _commit_pick_draft_on_selection_change(state: AppState, node: adapter.Node | None) -> None:
    active_node_id = state.active_pick_node_id
    if active_node_id is None or (node is not None and node.file_id == active_node_id):
        return
    if (state.run_active or state.worker_alive) and active_node_id in state.run_node_ids:
        state.active_pick_node_id = None
        return
    _apply_pick_draft(state, active_node_id)
    state.active_pick_node_id = None


def _draw_pick_items(state: AppState, node: adapter.Node) -> None:
    node_id = node.file_id
    original = ",".join(str(value) for value in node.params.get("items", []))
    raw = state.pick_drafts.get(node_id, original)
    imgui.text("Items (1-based)")
    imgui.set_next_item_width(-1.0)
    submitted, edited = imgui.input_text(
        "##Items (1-based)",
        raw,
        imgui.InputTextFlags_.enter_returns_true,
    )
    focused = imgui.is_item_focused()
    deactivated_after_edit = imgui.is_item_deactivated_after_edit()

    if edited != raw:
        if edited == original:
            state.pick_drafts.pop(node_id, None)
            state.pick_draft_errors.pop(node_id, None)
        else:
            state.pick_drafts[node_id] = edited
            state.pick_draft_errors.pop(node_id, None)

    if focused:
        state.active_pick_node_id = node_id
    if submitted or deactivated_after_edit:
        if node_id in state.pick_drafts:
            _apply_pick_draft(state, node_id)
        if not focused and state.active_pick_node_id == node_id:
            state.active_pick_node_id = None

    error = state.pick_draft_errors.get(node_id)
    if error:
        imgui.text_colored(theme.COLORS["warning"], error)


def incoming_image_count(state: AppState, node: adapter.Node) -> int:
    if not node.inputs:
        return 0
    link = next((item for item in state.canvas.graph.links if item.input_port_id == node.inputs[0].id), None)
    if link is None:
        return 0
    source_port = state.canvas.graph.find_port(link.output_port_id)
    source_node = state.canvas.graph.find_node(source_port.node_id) if source_port is not None else None
    value = canvas.preview_for_node(state.canvas, source_node) if source_node is not None else None
    if isinstance(value, list):
        return len(value)
    if isinstance(value, dict) and value.get("kind") == "image_group":
        return len(value.get("images", []))
    return 0


def _draw_inspector(state: AppState, width: float, height: float) -> None:
    imgui.push_style_var(imgui.StyleVar_.window_padding, ImVec2(18.0, 16.0))
    imgui.push_style_var(imgui.StyleVar_.item_spacing, ImVec2(8.0, 11.0))
    imgui.push_style_color(imgui.Col_.child_bg, theme.COLORS["toolbar"])
    imgui.begin_child("inspector", ImVec2(width, height), imgui.ChildFlags_.borders)
    imgui.set_cursor_pos(ImVec2(14.0, 14.0))
    imgui.text("Properties")
    imgui.separator()
    node = state.canvas.graph.find_node(state.selected_node_id) if state.selected_node_id is not None else None
    _commit_pick_draft_on_selection_change(state, node)
    if node is not None:
        graph_before = copy.deepcopy(state.canvas.graph)
        imgui.text(node.type_name.replace("_", " ").title())
        params_edited = False
        name_edited = False

        def text_field(label: str, value: str) -> tuple[bool, str]:
            imgui.text(label)
            imgui.set_next_item_width(-1.0)
            return imgui.input_text(f"##{label}", value)

        name_changed, node.name = text_field("Name", node.name)
        name_edited |= name_changed
        node_locked = (
            (state.run_active or state.worker_alive)
            and node.file_id in state.run_node_ids
        )
        if node_locked:
            label = "Locked while exporting" if state.job_kind == "export" else "Locked while running"
            imgui.text_colored(theme.COLORS["warning"], label)
        imgui.begin_disabled(node_locked)
        params = node.params
        if node.type_name == "pdf_source":
            changed, params["path"] = text_field("PDF path", params.get("path", ""))
            params_edited |= changed
            if imgui.button("Choose PDF...") and not node_locked:
                state.pdf_dialog = win_dialogs.open_file("Choose PDF", filters=["PDF files", "*.pdf"])
            changed, sha256 = text_field("SHA-256", params.get("sha256") or "")
            if changed:
                params["sha256"] = sha256 or None
            params_edited |= changed
        elif node.type_name == "library_source":
            changed, params["entry_id"] = text_field("Entry ID", params.get("entry_id", ""))
            params_edited |= changed
            changed, params["sha256"] = text_field("SHA-256", params.get("sha256", ""))
            params_edited |= changed
        elif node.type_name == "pick":
            _draw_pick_items(state, node)
        elif node.type_name == "group":
            order = params.get("order")
            if order is None:
                imgui.text("Order: original")
                incoming_count = incoming_image_count(state, node)
                if (
                    incoming_count > 0
                    and imgui.button("Customize order")
                    and not node_locked
                ):
                    params["order"] = list(range(1, incoming_count + 1))
                    params_edited = True
                elif incoming_count == 0:
                    imgui.text_colored(theme.COLORS["muted"], "Run once to determine incoming image count.")
            else:
                incoming_count = incoming_image_count(state, node)
                mismatch = adapter.validate_group_order(order, incoming_count if incoming_count > 0 else None)
                if mismatch:
                    imgui.text_colored(theme.COLORS["warning"], mismatch)
                    if imgui.button("Reset order") and not node_locked:
                        params.pop("order", None)
                        params_edited = True
                imgui.text("Order")
                for index, item in enumerate(order):
                    imgui.push_id(f"order-{index}")
                    if index > 0 and imgui.small_button("Up") and not node_locked:
                        order[index - 1], order[index] = order[index], order[index - 1]
                        params_edited = True
                    imgui.same_line()
                    if (
                        index + 1 < len(order)
                        and imgui.small_button("Down")
                        and not node_locked
                    ):
                        order[index], order[index + 1] = order[index + 1], order[index]
                        params_edited = True
                    imgui.same_line()
                    imgui.text(str(item))
                    imgui.pop_id()
                if imgui.button("Use original order") and not node_locked:
                    params.pop("order", None)
                    params_edited = True
        elif node.type_name == "merge":
            imgui.text("Separator")
            params["separator"] = imgui.input_text_multiline(
                "##Separator", params.get("separator", "\n\n"), ImVec2(-1.0, 96.0)
            )[1]
            params_edited |= imgui.is_item_edited()
            imgui.text("Incoming texts")
            incoming_links = [
                link for link in state.canvas.graph.links
                if link.input_port_id == node.inputs[0].id
            ]
            for index, link in enumerate(incoming_links):
                source_port = state.canvas.graph.find_port(link.output_port_id)
                source_node = state.canvas.graph.find_node(source_port.node_id) if source_port else None
                label = source_node.name or source_node.type_name if source_node else "Unknown"
                imgui.push_id(f"merge-link-{link.id}")
                if index > 0 and imgui.small_button("Up") and not node_locked:
                    before = copy.deepcopy(state.canvas.graph)
                    state.canvas.graph.move_link(link.id, -1)
                    state.canvas.semantic_change({node.file_id}, before=before)
                imgui.same_line()
                if (
                    index + 1 < len(incoming_links)
                    and imgui.small_button("Down")
                    and not node_locked
                ):
                    before = copy.deepcopy(state.canvas.graph)
                    state.canvas.graph.move_link(link.id, 1)
                    state.canvas.semantic_change({node.file_id}, before=before)
                imgui.same_line()
                imgui.text(label)
                imgui.pop_id()
        imgui.end_disabled()
        if params_edited:
            state.canvas.semantic_change({node.file_id}, before=graph_before)
        elif name_edited:
            state.record_history(graph_before, set())

        imgui.separator()
        imgui.text("Run preview")
        failure = state.node_errors.get(node.file_id)
        if failure:
            imgui.text_colored(theme.COLORS["warning"], failure["kind"])
            imgui.text_wrapped(failure["message"])
        preview = canvas.preview_for_node(state.canvas, node)
        if preview is not None:
            if imgui.small_button("Expand preview" if node.file_id in state.canvas.collapsed_node_ids else "Collapse preview"):
                state.canvas.toggle_preview(node.file_id)
            if node.file_id not in state.canvas.collapsed_node_ids:
                imgui.begin_child(
                    f"preview-{node.file_id}",
                    ImVec2(-1.0, 120.0),
                    imgui.ChildFlags_.borders,
                    imgui.WindowFlags_.no_scrollbar | imgui.WindowFlags_.no_scroll_with_mouse,
                )
                if not canvas.draw_image_collection(
                    preview,
                    state.canvas.thumbnail_pngs,
                    50,
                ):
                    for line in canvas.bounded_preview_lines(preview, 5, 72):
                        imgui.text_wrapped(line)
                imgui.end_child()
        elif failure:
            pass
        elif not node.outputs:
            imgui.text_colored(theme.COLORS["muted"], "This node has no outputs.")
        else:
            imgui.text_colored(theme.COLORS["muted"], "Run the graph to generate output.")
        imgui.begin_disabled(state.run_active or state.worker_alive)
        if (
            imgui.button("Run to here")
            and not state.run_active
            and not state.worker_alive
        ):
            _start_run(state, node.id)
        imgui.end_disabled()
    else:
        imgui.text_colored(theme.COLORS["muted"], "Select a node to edit its properties.")
    imgui.end_child()
    imgui.pop_style_color()
    imgui.pop_style_var(2)


def status_text(state: AppState) -> str:
    if state.error_message:
        return state.error_message
    if state.run_active or state.worker_alive:
        if state.cancel_event is not None and state.cancel_event.is_set():
            return "Cancelling... finishing the current node"
        if state.job_kind == "export":
            return "Exporting..."
        return "Running..."
    if state.export_error_message:
        return state.export_error_message
    if state.export_status_message:
        return state.export_status_message
    if state.thumbnail_error:
        return state.thumbnail_error
    if state.run_refusal_message:
        return state.run_refusal_message
    if state.canvas.stale_node_ids:
        return "Results stale"
    if state.run_message:
        return state.run_message
    if state.dirty:
        return "Unsaved changes"
    return "Ready"


def _draw_status(state: AppState) -> None:
    imgui.push_style_color(imgui.Col_.child_bg, theme.COLORS["toolbar"])
    state.canvas.status_visible = imgui.begin_child(
        "status", ImVec2(0.0, theme.SIZES["status_height"]), imgui.ChildFlags_.borders
    )
    imgui.set_cursor_pos(ImVec2(14.0, 6.0))
    counts = f"{len(state.canvas.graph.nodes)} nodes    {len(state.canvas.graph.links)} links"
    status = status_text(state)
    status = f"{counts}    |    {status}"
    imgui.text_colored(theme.COLORS["warning"] if state.dirty or state.error_message else theme.COLORS["muted"], status)
    imgui.end_child()
    imgui.pop_style_color()


def _draw_shortcuts(state: AppState) -> None:
    if state.run_active or state.worker_alive:
        if imgui.shortcut(imgui.Key.f5, imgui.InputFlags_.route_global):
            _request_cancel(state)
            return
        if imgui.is_any_item_active():
            return
        if imgui.shortcut(
            imgui.Key.mod_shift | imgui.Key.a,
            imgui.InputFlags_.route_global,
        ):
            state.canvas.open_add_menu()
            state.canvas.add_menu_position = imgui.get_mouse_pos()
        if imgui.shortcut(
            imgui.Key.mod_shift | imgui.Key.d,
            imgui.InputFlags_.route_global,
        ):
            _duplicate_selected(state)
        return
    if state.thumbnail_active and imgui.shortcut(
        imgui.Key.f5,
        imgui.InputFlags_.route_global,
    ):
        _request_cancel(state)
        return
    if imgui.is_any_item_active():
        return
    for key, action in ((imgui.Key.n, "new"), (imgui.Key.o, "open"), (imgui.Key.s, "save")):
        if imgui.shortcut(imgui.Key.mod_ctrl | key, imgui.InputFlags_.route_global):
            _request_action(state, action)
            if _file_dialog_open(state):
                return
    if imgui.shortcut(imgui.Key.mod_shift | imgui.Key.a, imgui.InputFlags_.route_global):
        state.canvas.open_add_menu()
        state.canvas.add_menu_position = imgui.get_mouse_pos()
    if imgui.shortcut(imgui.Key.mod_shift | imgui.Key.d, imgui.InputFlags_.route_global):
        _duplicate_selected(state)
    if imgui.shortcut(imgui.Key.mod_ctrl | imgui.Key.z, imgui.InputFlags_.route_global):
        state.undo()
    if imgui.shortcut(imgui.Key.mod_ctrl | imgui.Key.y, imgui.InputFlags_.route_global):
        state.redo()
    if imgui.shortcut(imgui.Key.f5, imgui.InputFlags_.route_global):
        _start_run(state)


def _draw_ui(state: AppState) -> None:
    _poll_run(state)
    _poll_dialogs(state)
    _draw_shortcuts(state)
    _ensure_editor(state)
    _toolbar(state)
    _ensure_editor(state)
    available = imgui.get_content_region_avail()
    status_reservation = theme.SIZES["status_height"] + 10.0
    body_height = max(0.0, available.y - status_reservation)
    body_width = available.x
    inspector_width = min(320.0, max(260.0, body_width * 0.25))

    previous_editor = ed.get_current_editor()
    ed.set_current_editor(state.canvas.editor)
    selected_nodes = ed.get_selected_nodes()
    state.selected_node_ids = {node.id() for node in selected_nodes}
    if selected_nodes:
        state.selected_node_id = selected_nodes[-1].id()
    else:
        state.selected_node_id = None
    ed.set_current_editor(previous_editor)
    _request_thumbnails_for_selection_change(state)

    _draw_inspector(state, inspector_width, body_height)
    imgui.same_line(0.0, 0.0)
    canvas_width = max(100.0, body_width - inspector_width)
    state.canvas.job_active = state.run_active or state.worker_alive
    state.canvas.locked_node_ids = (
        set(state.run_node_ids) if state.canvas.job_active else set()
    )
    canvas.draw_canvas(state.canvas, ImVec2(canvas_width, body_height))
    state.canvas.job_active = False
    state.canvas.locked_node_ids.clear()
    _draw_status(state)
    _draw_unsaved_prompt(state)
    _draw_file_error(state)


def _confirm_exit(state: AppState) -> bool:
    if not state.dirty:
        _cancel_thumbnail_batch(state)
        if state.cancel_event is not None:
            state.cancel_event.set()
        return True
    state.pending_action = "close"
    state.show_unsaved_prompt = True
    return False


def draw_app(state: AppState) -> None:
    if state.free_image_cache_pending:
        hello_imgui.free_image_cache()
        state.free_image_cache_pending = False
    if state.canvas.editor is None:
        theme.apply_imgui_style()
        _ensure_editor(state)
    _draw_ui(state)


def main() -> None:
    state = AppState()
    params = hello_imgui.RunnerParams()
    params.app_window_params.window_title = "Interact"
    params.app_window_params.window_geometry.size = [1360, 860]
    params.callbacks.confirm_exit = lambda: _confirm_exit(state)
    params.callbacks.show_gui = lambda: draw_app(state)
    try:
        immapp.run(runner_params=params)
    finally:
        _cancel_thumbnail_batch(state)
        if state.cancel_event is not None:
            state.cancel_event.set()
        _ENGINE_WORKER.shutdown(wait=True)
        if state.canvas.editor is not None:
            ed.destroy_editor(state.canvas.editor)


if __name__ == "__main__":
    main()