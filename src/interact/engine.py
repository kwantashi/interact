"""Graph execution orchestration. This module never writes to the console."""

from collections import defaultdict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import json
from pathlib import Path
from threading import Event
from time import perf_counter
from typing import Any

from .errors import (
    InvalidGraphError,
    LibraryProblem,
    NodeExecutionProblem,
    NoTextLayer,
    SourceProblem,
)
from . import cache
from .model import Graph, NodeType
from .nodes import (
    extract_images,
    extract_text,
    gallery,
    group,
    library_source,
    merge,
    pick,
    pdf_source,
    viewer,
)
from .registry import DEFAULT_REGISTRY
from .validate import validate_graph


@dataclass
class _NodeExecution:
    outputs: dict[str, Any] = field(default_factory=dict)
    source_document: dict[str, Any] | None = None
    viewer_text: str | None = None
    gallery_images: list[dict[str, Any]] | None = None
    warnings: list[str] = field(default_factory=list)


_NodeRunner = Callable[
    [dict[str, Any], dict[str, Any], Path, str | Path | None],
    _NodeExecution,
]


def _run_pdf_source(
    params: dict[str, Any],
    _inputs: dict[str, Any],
    recipe_dir: Path,
    _library_home: str | Path | None,
) -> _NodeExecution:
    document = pdf_source.run(params, recipe_dir)
    return _NodeExecution(
        outputs={"document": document},
        source_document=document,
    )


def _run_library_source(
    params: dict[str, Any],
    _inputs: dict[str, Any],
    _recipe_dir: Path,
    library_home: str | Path | None,
) -> _NodeExecution:
    document = library_source.run(params, library_home)
    return _NodeExecution(
        outputs={"document": document},
        source_document=document,
    )


def _run_extract_text(
    params: dict[str, Any],
    inputs: dict[str, Any],
    _recipe_dir: Path,
    library_home: str | Path | None,
    node_version: int = 1,
) -> _NodeExecution:
    document = inputs["document"]
    key = None
    result = None
    source_sha256 = document.get("sha256")
    if isinstance(source_sha256, str):
        key = cache.text_key(
            source_sha256,
            "extract_text",
            node_version,
            params,
        )
        cached = cache.read(library_home, "text", key)
        if cached is not None:
            try:
                cached_result = json.loads(cached)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                cached_result = None
            if (
                isinstance(cached_result, dict)
                and set(cached_result) == {"text", "empty_pages", "has_text"}
                and isinstance(cached_result["text"], str)
                and isinstance(cached_result["empty_pages"], list)
                and all(
                    type(page_number) is int and page_number > 0
                    for page_number in cached_result["empty_pages"]
                )
                and type(cached_result["has_text"]) is bool
                and cached_result["has_text"]
                == bool(cached_result["text"].strip())
            ):
                result = cached_result
    if result is None:
        result = extract_text.run(document)
        if key is not None:
            try:
                cached_result = json.dumps(
                    result,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            except (TypeError, ValueError):
                pass
            else:
                cache.write(library_home, "text", key, cached_result)
    if not result["has_text"]:
        raise NoTextLayer("PDF has no text layer (no OCR in this slice)")
    warnings = []
    if result["empty_pages"]:
        page_numbers = ", ".join(str(number) for number in result["empty_pages"])
        warnings.append(f"PDF pages with no text: {page_numbers}")
    return _NodeExecution(outputs={"text": result["text"]}, warnings=warnings)


def _run_extract_images(
    _params: dict[str, Any],
    inputs: dict[str, Any],
    _recipe_dir: Path,
    _library_home: str | Path | None,
) -> _NodeExecution:
    return _NodeExecution(
        outputs={"images": extract_images.run(inputs["document"])}
    )


def _run_viewer(
    _params: dict[str, Any],
    inputs: dict[str, Any],
    _recipe_dir: Path,
    _library_home: str | Path | None,
) -> _NodeExecution:
    return _NodeExecution(viewer_text=viewer.run(inputs["content"]))


def _run_gallery(
    _params: dict[str, Any],
    inputs: dict[str, Any],
    _recipe_dir: Path,
    _library_home: str | Path | None,
) -> _NodeExecution:
    return _NodeExecution(gallery_images=gallery.run(inputs["images"]))


def _run_pick(
    params: dict[str, Any],
    inputs: dict[str, Any],
    _recipe_dir: Path,
    _library_home: str | Path | None,
) -> _NodeExecution:
    return _NodeExecution(
        outputs={"images": pick.run(inputs["images"], params["items"])}
    )


def _run_group(
    params: dict[str, Any],
    inputs: dict[str, Any],
    _recipe_dir: Path,
    _library_home: str | Path | None,
) -> _NodeExecution:
    return _NodeExecution(
        outputs={
            "document": group.run(
                inputs["images"],
                order=params.get("order"),
            )
        }
    )


def _run_merge(
    params: dict[str, Any],
    inputs: dict[str, Any],
    _recipe_dir: Path,
    _library_home: str | Path | None,
) -> _NodeExecution:
    return _NodeExecution(
        outputs={
            "text": merge.run(
                inputs["texts"],
                separator=params.get("separator", "\n\n"),
            )
        }
    )


_NODE_RUNNERS: dict[str, _NodeRunner] = {
    "pdf_source": _run_pdf_source,
    "library_source": _run_library_source,
    "extract_text": _run_extract_text,
    "extract_images": _run_extract_images,
    "viewer": _run_viewer,
    "gallery": _run_gallery,
    "pick": _run_pick,
    "group": _run_group,
    "merge": _run_merge,
}


def _execution_order(graph: Graph) -> list[str]:
    node_order = [node.id for node in graph.nodes]
    outgoing: dict[str, list[str]] = {node_id: [] for node_id in node_order}
    indegree = {node_id: 0 for node_id in node_order}
    for link in graph.links:
        outgoing[link.source.node].append(link.target.node)
        indegree[link.target.node] += 1

    ready = deque(node_id for node_id in node_order if indegree[node_id] == 0)
    order: list[str] = []
    while ready:
        node_id = ready.popleft()
        order.append(node_id)
        for target in outgoing[node_id]:
            indegree[target] -= 1
            if indegree[target] == 0:
                ready.append(target)
    return order


def run_graph(
    graph: Graph,
    recipe_path: str | Path,
    registry: Mapping[str, NodeType] = DEFAULT_REGISTRY,
    library_home: str | Path | None = None,
    on_event: Callable[[dict[str, str]], None] | None = None,
    cancel: Event | None = None,
) -> dict[str, Any]:
    """Validate and run a graph, returning outputs and optional progress events."""
    errors = validate_graph(graph, registry)
    if errors:
        raise InvalidGraphError(errors)

    nodes = {node.id: node for node in graph.nodes}
    node_types = {node_id: registry[nodes[node_id].type] for node_id in nodes}
    outputs: dict[str, dict[str, Any]] = {}
    incoming: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for link in graph.links:
        incoming[(link.target.node, link.target.port)].append(
            (link.source.node, link.source.port)
        )

    viewer_texts: list[str] = []
    viewer_items: list[dict[str, str]] = []
    gallery_items: list[dict[str, Any]] = []
    warnings: list[str] = []
    timings: list[tuple[str, float]] = []
    failures: list[dict[str, str]] = []
    source_documents: dict[str, dict[str, Any]] = {}
    recipe_dir = Path(recipe_path).resolve().parent
    execution_order = _execution_order(graph)
    cancelled = False

    for index, node_id in enumerate(execution_order):
        if cancel is not None and cancel.is_set():
            cancelled = True
            if on_event is not None:
                for cancelled_node_id in execution_order[index:]:
                    on_event(
                        {
                            "type": "node_cancelled",
                            "node_id": cancelled_node_id,
                        }
                    )
            break

        node = nodes[node_id]
        node_type = node_types[node_id]
        dependencies = [
            source_node
            for (target_node, _), sources in incoming.items()
            if target_node == node_id
            for source_node, _ in sources
        ]
        if any(source_node not in outputs for source_node in dependencies):
            if on_event is not None:
                on_event({"type": "node_skipped", "node_id": node_id})
            continue
        node_inputs = {
            port.name: (
                [
                    outputs[source_node][source_port]
                    for source_node, source_port in incoming[(node_id, port.name)]
                ]
                if port.accepts == "many"
                else outputs[incoming[(node_id, port.name)][0][0]][
                    incoming[(node_id, port.name)][0][1]
                ]
            )
            for port in node_type.inputs
        }

        if on_event is not None:
            on_event({"type": "node_started", "node_id": node_id})
        started = perf_counter()
        try:
            runner = _NODE_RUNNERS.get(node.type)
            if runner is None:
                raise InvalidGraphError(
                    [f"node '{node.id}': no runtime implementation for '{node.type}'"]
                )
            if node.type == "extract_text":
                execution = _run_extract_text(
                    node.params,
                    node_inputs,
                    recipe_dir,
                    library_home,
                    node.type_version,
                )
            else:
                execution = runner(
                    node.params,
                    node_inputs,
                    recipe_dir,
                    library_home,
                )
        except (
            NoTextLayer,
            SourceProblem,
            LibraryProblem,
            NodeExecutionProblem,
        ) as error:
            failures.append(
                {
                    "node_id": node.id,
                    "kind": type(error).__name__,
                    "message": str(error),
                }
            )
            if on_event is not None:
                on_event(
                    {
                        "type": "node_failed",
                        "node_id": node_id,
                        "kind": type(error).__name__,
                        "message": str(error),
                    }
                )
        else:
            outputs[node_id] = execution.outputs
            if execution.source_document is not None:
                source_documents[execution.source_document["sha256"]] = (
                    execution.source_document
                )
            if execution.viewer_text is not None:
                viewer_texts.append(execution.viewer_text)
                viewer_items.append(
                    {"node_id": node.id, "text": execution.viewer_text}
                )
            if execution.gallery_images is not None:
                gallery_items.append(
                    {"node_id": node.id, "images": execution.gallery_images}
                )
            warnings.extend(
                f"node '{node.id}': {warning}"
                for warning in execution.warnings
            )
            if on_event is not None:
                on_event({"type": "node_finished", "node_id": node_id})
        finally:
            timings.append((node.id, (perf_counter() - started) * 1000))

    return {
        "viewer_texts": viewer_texts,
        "viewer_items": viewer_items,
        "galleries": gallery_items,
        "source_documents": source_documents,
        "failures": failures,
        "warnings": warnings,
        "timings_ms": timings,
        "node_outputs": outputs,
        "cancelled": cancelled,
    }
