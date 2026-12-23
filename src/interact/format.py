"""Read and write the JSON representation of Interact graphs."""

import json
from pathlib import Path
from typing import Any

from .model import Endpoint, Graph, Link, Node


def _object(
    value: Any,
    required: set[str],
    allowed: set[str],
    description: str,
    errors: list[str],
) -> tuple[dict[str, Any], dict[str, Any], tuple[str, ...]]:
    if not isinstance(value, dict):
        errors.append(f"{description} must be a JSON object")
        return {}, {}, tuple(sorted(required))
    missing = tuple(sorted(required - value.keys()))
    extra = {key: item for key, item in value.items() if key not in allowed}
    return value, extra, missing


def _endpoint(value: Any, description: str, errors: list[str]) -> Endpoint:
    data, extra, missing = _object(
        value,
        {"node", "port"},
        {"node", "port"},
        description,
        errors,
    )
    return Endpoint(
        node=data.get("node"),
        port=data.get("port"),
        extra=extra,
        missing=missing,
    )


def graph_from_data(value: Any) -> Graph:
    """Convert decoded JSON data to a graph, retaining structural issues."""
    errors: list[str] = []
    data, extra, missing = _object(
        value,
        {"format_version", "nodes", "links"},
        {"format_version", "nodes", "links", "ui"},
        "graph",
        errors,
    )

    raw_nodes = data.get("nodes", [])
    nodes: list[Node] = []
    if not isinstance(raw_nodes, list):
        errors.append("graph.nodes must be a JSON array")
    else:
        for index, value_node in enumerate(raw_nodes):
            node_data, node_extra, node_missing = _object(
                value_node,
                {"id", "type", "type_version", "name", "params"},
                {"id", "type", "type_version", "name", "params"},
                f"node at index {index}",
                errors,
            )
            nodes.append(
                Node(
                    id=node_data.get("id"),
                    type=node_data.get("type"),
                    type_version=node_data.get("type_version"),
                    name=node_data.get("name"),
                    params=node_data.get("params", {}),
                    extra=node_extra,
                    missing=node_missing,
                )
            )

    raw_links = data.get("links", [])
    links: list[Link] = []
    if not isinstance(raw_links, list):
        errors.append("graph.links must be a JSON array")
    else:
        for index, value_link in enumerate(raw_links):
            link_data, link_extra, link_missing = _object(
                value_link,
                {"from", "to"},
                {"from", "to"},
                f"link at index {index}",
                errors,
            )
            links.append(
                Link(
                    source=_endpoint(
                        link_data.get("from"),
                        f"link at index {index} from endpoint",
                        errors,
                    ),
                    target=_endpoint(
                        link_data.get("to"),
                        f"link at index {index} to endpoint",
                        errors,
                    ),
                    extra=link_extra,
                    missing=link_missing,
                )
            )

    return Graph(
        format_version=data.get("format_version"),
        nodes=nodes,
        links=links,
        ui=data.get("ui"),
        ui_present="ui" in data,
        extra=extra,
        missing=missing,
        format_errors=errors,
    )


def load_graph(path: str | Path) -> Graph:
    """Load a graph from a UTF-8 JSON file."""
    with Path(path).open("r", encoding="utf-8") as file:
        return graph_from_data(json.load(file))


def graph_to_data(graph: Graph) -> dict[str, Any]:
    """Convert a graph to its JSON-compatible representation."""
    nodes = []
    for node in graph.nodes:
        data = {
            "id": node.id,
            "type": node.type,
            "type_version": node.type_version,
            "name": node.name,
            "params": node.params,
        }
        data.update(node.extra)
        nodes.append(data)

    links = []
    for link in graph.links:
        link_data = {
            "from": {"node": link.source.node, "port": link.source.port},
            "to": {"node": link.target.node, "port": link.target.port},
        }
        link_data["from"].update(link.source.extra)
        link_data["to"].update(link.target.extra)
        link_data.update(link.extra)
        links.append(link_data)

    data = {
        "format_version": graph.format_version,
        "nodes": nodes,
        "links": links,
    }
    if graph.ui_present or graph.ui is not None:
        data["ui"] = graph.ui
    data.update(graph.extra)
    return data


def save_graph(graph: Graph, path: str | Path) -> None:
    """Save a graph as indented UTF-8 JSON."""
    with Path(path).open("w", encoding="utf-8", newline="\n") as file:
        json.dump(graph_to_data(graph), file, indent=2, ensure_ascii=False)
        file.write("\n")
