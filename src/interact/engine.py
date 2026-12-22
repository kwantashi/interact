"""Graph execution orchestration. This module never writes to the console."""

from collections import deque
from collections.abc import Mapping
from pathlib import Path
from time import perf_counter
from typing import Any

from .errors import (
    InvalidGraphError,
    LibraryProblem,
    NoTextLayer,
    SourceProblem,
)
from .model import Graph, NodeType
from .nodes import (
    extract_images,
    extract_text,
    gallery,
    library_source,
    pdf_source,
    viewer,
)
from .registry import DEFAULT_REGISTRY
from .validate import validate_graph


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
    incoming: dict[tuple[str, str], tuple[str, str]] = {}
    for link in graph.links:
        incoming[(link.target.node, link.target.port)] = (
            link.source.node,
            link.source.port,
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
            for (target_node, _), (source_node, _) in incoming.items()
            if target_node == node_id
        ]
        if any(source_node not in outputs for source_node in dependencies):
            continue
        node_inputs = {
            port.name: outputs[incoming[(node_id, port.name)][0]][
                incoming[(node_id, port.name)][1]
            ]
            for port in node_type.inputs
        }

        started = perf_counter()
        try:
            if node.type == "pdf_source":
                result = pdf_source.run(node.params, recipe_dir)
                node_outputs = {"document": result}
                source_documents[result["sha256"]] = result
            elif node.type == "library_source":
                result = library_source.run(node.params, library_home)
                node_outputs = {"document": result}
                source_documents[result["sha256"]] = result
            elif node.type == "extract_text":
                result = extract_text.run(node_inputs["document"])
                if not result["has_text"]:
                    raise NoTextLayer("PDF has no text layer (no OCR in this slice)")
                if result["empty_pages"]:
                    page_numbers = ", ".join(str(number) for number in result["empty_pages"])
                    warnings.append(
                        f"node '{node.id}': PDF pages with no text: {page_numbers}"
                    )
                node_outputs = {"text": result["text"]}
            elif node.type == "extract_images":
                node_outputs = {
                    "images": extract_images.run(node_inputs["document"])
                }
            elif node.type == "viewer":
                content = viewer.run(node_inputs["content"])
                viewer_texts.append(content)
                viewer_items.append({"node_id": node.id, "text": content})
                node_outputs = {}
            elif node.type == "gallery":
                images = gallery.run(node_inputs["images"])
                gallery_items.append({"node_id": node.id, "images": images})
                node_outputs = {}
            else:
                raise InvalidGraphError(
                    [f"node '{node.id}': no runtime implementation for '{node.type}'"]
                )
        except (NoTextLayer, SourceProblem, LibraryProblem) as error:
            failures.append(
                {
                    "node_id": node.id,
                    "kind": type(error).__name__,
                    "message": str(error),
                }
            )
        else:
            outputs[node_id] = node_outputs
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
