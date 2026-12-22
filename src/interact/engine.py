"""Graph execution orchestration. This module never writes to the console."""

from collections import deque
from collections.abc import Mapping
from pathlib import Path
from time import perf_counter
from typing import Any

from .errors import InvalidGraphError, NoTextLayer
from .model import Graph, NodeType
from .nodes import extract_text, library_source, pdf_source, viewer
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
    warnings: list[str] = []
    timings: list[tuple[str, float]] = []
    recipe_dir = Path(recipe_path).resolve().parent

    for node_id in _execution_order(graph):
        node = nodes[node_id]
        node_type = node_types[node_id]
        node_inputs = {
            port.name: outputs[incoming[(node_id, port.name)][0]][
                incoming[(node_id, port.name)][1]
            ]
            for port in node_type.inputs
        }

        started = perf_counter()
        if node.type == "pdf_source":
            result = pdf_source.run(node.params, recipe_dir)
            node_outputs = {"document": result}
        elif node.type == "library_source":
            result = library_source.run(node.params, library_home)
            node_outputs = {"document": result}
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
        elif node.type == "viewer":
            content = viewer.run(node_inputs["content"])
            viewer_texts.append(content)
            node_outputs = {}
        else:
            raise InvalidGraphError(
                [f"node '{node.id}': no runtime implementation for '{node.type}'"]
            )
        timings.append((node.id, (perf_counter() - started) * 1000))
        outputs[node_id] = node_outputs

    return {
        "viewer_texts": viewer_texts,
        "warnings": warnings,
        "timings_ms": timings,
    }
