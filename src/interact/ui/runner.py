"""File-free stand-in graph runner. Call through adapter.run_graph only."""

from __future__ import annotations

import threading
import time
import hashlib
from pathlib import PurePath
from collections import defaultdict
from typing import Any, Callable

from interact.ui import adapter


EventCallback = Callable[[dict[str, Any]], None]
_NODE_DELAY_SECONDS = 0.035


def run(
    graph: adapter.Graph,
    on_event: EventCallback | None = None,
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    """Evaluate a graph in dependency order, returning sample outputs and failures."""
    emit = on_event or (lambda _event: None)
    cancel_event = cancel or threading.Event()
    missing = adapter.missing_inputs(graph)
    if missing:
        return {
            "node_outputs": {},
            "cancelled": False,
            "failures": [{
                "node_id": None,
                "kind": "missing_inputs",
                "message": "Missing inputs: " + ", ".join(missing),
            }],
        }

    links_by_target: dict[int, list[adapter.Link]] = defaultdict(list)
    dependencies: dict[int, set[int]] = {node.id: set() for node in graph.nodes}
    for link in graph.links:
        input_port = graph.find_port(link.input_port_id)
        output_port = graph.find_port(link.output_port_id)
        if input_port is None or output_port is None:
            continue
        links_by_target[input_port.id].append(link)
        dependencies[input_port.node_id].add(output_port.node_id)

    node_by_id = {node.id: node for node in graph.nodes}
    ordered: list[adapter.Node] = []
    remaining = set(node_by_id)
    while remaining:
        ready = [node for node in graph.nodes if node.id in remaining and not (dependencies[node.id] & remaining)]
        if not ready:
            failures = [{
                "node_id": None,
                "kind": "graph_error",
                "message": "Graph contains a dependency cycle.",
            }]
            return {"node_outputs": {}, "cancelled": False, "failures": failures}
        for node in ready:
            ordered.append(node)
            remaining.remove(node.id)

    node_outputs: dict[str, dict[str, Any]] = {}
    failures: list[dict[str, Any]] = []
    states: dict[int, str] = {}
    cancelled = False

    for index, node in enumerate(ordered):
        node_id = node.file_id
        failed_dependencies = [
            dependency
            for dependency in dependencies[node.id]
            if states.get(dependency) in {"failed", "skipped"}
        ]
        if failed_dependencies:
            states[node.id] = "skipped"
            _emit_event(emit, {"type": "node_skipped", "node_id": node_id})
            continue
        if cancel_event.is_set():
            cancelled = True
            for pending in ordered[index:]:
                states[pending.id] = "skipped"
                _emit_event(emit, {"type": "node_skipped", "node_id": pending.file_id})
            break

        _emit_event(emit, {"type": "node_started", "node_id": node_id})
        time.sleep(_NODE_DELAY_SECONDS)
        try:
            inputs: dict[str, list[Any]] = {}
            for port in node.inputs:
                values = []
                for link in links_by_target[port.id]:
                    source_node, source_port = _source_port(graph, link)
                    values.append(node_outputs[source_node.file_id][source_port.name])
                inputs[port.name] = values
            outputs = _sample_node_outputs(node, inputs)
        except Exception as error:
            states[node.id] = "failed"
            failure = {
                "node_id": node_id,
                "kind": "stand_in_failure",
                "message": str(error),
            }
            failures.append(failure)
            _emit_event(emit, {"type": "node_failed", **failure})
            continue

        states[node.id] = "done"
        node_outputs[node_id] = outputs
        _emit_event(emit, {"type": "node_finished", "node_id": node_id})

    return {"node_outputs": node_outputs, "cancelled": cancelled, "failures": failures}


def _emit_event(callback: EventCallback, event: dict[str, Any]) -> None:
    try:
        callback(event)
    except BaseException:
        pass


def _source_port(graph: adapter.Graph, link: adapter.Link) -> tuple[adapter.Node, adapter.Port]:
    port = graph.find_port(link.output_port_id)
    if port is None:
        raise RuntimeError("Link source port disappeared during run.")
    node = graph.find_node(port.node_id)
    if node is None:
        raise RuntimeError("Link source node disappeared during run.")
    return node, port


def _sample_node_outputs(node: adapter.Node, inputs: dict[str, list[Any]]) -> dict[str, Any]:
    if node.type_name == "pdf_source" and str(node.params.get("path", "")).startswith("fail:"):
        raise RuntimeError("Stand-in failure requested by PDF source path.")
    if node.type_name == "library_source" and str(node.params.get("entry_id", "")).startswith("fail:"):
        raise RuntimeError("Stand-in failure requested by library source entry.")

    if node.type_name == "pdf_source":
        path = str(node.params.get("path") or "sample.pdf")
        data = f"STAND-IN PDF CONTENT: {path}".encode("utf-8")
        value = {
            "data": data,
            "sha256": hashlib.sha256(data).hexdigest(),
            "path": path,
        }
    elif node.type_name == "library_source":
        entry_id = str(node.params.get("entry_id") or "sample-entry")
        filename = PurePath(entry_id).name or "sample-entry.pdf"
        if not PurePath(filename).suffix:
            filename += ".pdf"
        data = f"STAND-IN LIBRARY CONTENT: {entry_id}".encode("utf-8")
        value = {
            "data": data,
            "sha256": hashlib.sha256(data).hexdigest(),
            "entry_id": entry_id,
            "filename": filename,
        }
    elif node.type_name == "extract_text":
        value = "STAND-IN TEXT: extracted from a sample document"
    elif node.type_name == "extract_images":
        document = inputs["document"][0]
        if document.get("kind") == "image_group":
            return {"images": list(document["images"])}
        source_sha256 = document["sha256"]
        value = [
            {
                "source_sha256": source_sha256,
                "page_number": page,
                "index_on_page": 0,
                "pixel_size": {"width": 1200, "height": 1600},
            }
            for page in (1, 2)
        ]
    elif node.type_name in {"viewer", "gallery"}:
        return {}
    elif node.type_name == "pick":
        images = inputs.get("images", [[]])[0]
        indices = node.params.get("items", [1])
        value = [images[index - 1] for index in indices if 0 < index <= len(images)]
    elif node.type_name == "group":
        images = inputs.get("images", [[]])[0]
        order = node.params.get("order", list(range(1, len(images) + 1)))
        selected = [images[index - 1] for index in order if 0 < index <= len(images)]
        value = {"kind": "image_group", "images": selected}
    elif node.type_name == "merge":
        texts = inputs.get("texts", [])
        value = str(node.params.get("separator", "\n\n")).join(str(text) for text in texts)
    else:
        raise RuntimeError(f"No stand-in for node type {node.type_name!r}.")

    return {port.name: value for port in node.outputs}
