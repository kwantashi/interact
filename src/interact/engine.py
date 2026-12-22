"""Graph execution orchestration. This module never writes to the console."""

from collections import defaultdict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter
from typing import Any

from .errors import (
    InvalidGraphError,
    LibraryProblem,
    NodeExecutionProblem,
    NoTextLayer,
    SourceProblem,
)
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
    _params: dict[str, Any],
    inputs: dict[str, Any],
    _recipe_dir: Path,
    _library_home: str | Path | None,
) -> _NodeExecution:
    result = extract_text.run(inputs["document"])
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
) -> dict[str, Any]:
    """Validate and execute a graph, returning viewer text, warnings, and timings."""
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

    for node_id in _execution_order(graph):
        node = nodes[node_id]
        node_type = node_types[node_id]
        dependencies = [
            source_node
            for (target_node, _), sources in incoming.items()
            if target_node == node_id
            for source_node, _ in sources
        ]
        if any(source_node not in outputs for source_node in dependencies):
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

        started = perf_counter()
        try:
            runner = _NODE_RUNNERS.get(node.type)
            if runner is None:
                raise InvalidGraphError(
                    [f"node '{node.id}': no runtime implementation for '{node.type}'"]
                )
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
    }
