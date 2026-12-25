"""Pure graph validation; this module performs no file or console I/O."""

import math
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from .model import Graph, Node, NodeType, PortSpec
from .registry import DEFAULT_REGISTRY


def _known_ports(node_type: NodeType, direction: str) -> dict[str, PortSpec]:
    ports = node_type.inputs if direction == "input" else node_type.outputs
    return {port.name: port for port in ports}


def _is_instance(value: Any, accepted_types: tuple[type, ...]) -> bool:
    if isinstance(value, bool) and int in accepted_types:
        return False
    return isinstance(value, accepted_types)


def _validate_special_param(node_type: str, name: str, value: Any) -> str | None:
    if node_type == "pick" and name == "items":
        if not value:
            return "must be a non-empty list of unique 1-based integers"
        if any(type(item) is not int or item < 1 for item in value):
            return "must contain only positive 1-based integers"
        if len(set(value)) != len(value):
            return "must contain unique 1-based integers"
    elif node_type == "group" and name == "order":
        if any(type(item) is not int or item < 1 for item in value):
            return "must contain only positive integers"
        if len(set(value)) != len(value):
            return "must contain unique integers"
    return None


def _validate_ui(ui: Any) -> list[str]:
    errors = []
    if not isinstance(ui, dict):
        return ["graph.ui must be a JSON object"]

    if "nodes" not in ui:
        errors.append("graph.ui: missing required key 'nodes'")
    for key in ui:
        if key != "nodes":
            errors.append(f"graph.ui: unknown key '{key}'")

    nodes = ui.get("nodes")
    if not isinstance(nodes, dict):
        errors.append("graph.ui.nodes must be a JSON object")
        return errors

    for node_id, entry in nodes.items():
        prefix = f"graph.ui.nodes[{node_id!r}]"
        if not isinstance(node_id, str):
            errors.append("graph.ui.nodes keys must be node ids (strings)")
        if not isinstance(entry, dict):
            errors.append(f"{prefix} must be a JSON object")
            continue
        if "pos" not in entry:
            errors.append(f"{prefix}: missing required key 'pos'")
        for key in entry:
            if key != "pos":
                errors.append(f"{prefix}: unknown key '{key}'")

        position = entry.get("pos")
        if not isinstance(position, list) or len(position) != 2:
            errors.append(f"{prefix}.pos must be a list of exactly two finite numbers")
            continue
        if any(
            not (
                type(coordinate) is int
                or (
                    type(coordinate) is float
                    and math.isfinite(coordinate)
                )
            )
            for coordinate in position
        ):
            errors.append(f"{prefix}.pos must be a list of exactly two finite numbers")

    return errors


def _check_cycle(adjacency: dict[str, set[str]]) -> list[str] | None:
    reverse: dict[str, set[str]] = {node_id: set() for node_id in adjacency}
    for source, targets in adjacency.items():
        for target in targets:
            if target in reverse:
                reverse[target].add(source)

    visited: set[str] = set()
    finished: list[str] = []
    for start in adjacency:
        if start in visited:
            continue
        visited.add(start)
        stack = [(start, iter(adjacency[start]))]
        while stack:
            node_id, neighbors = stack[-1]
            try:
                neighbor = next(neighbors)
            except StopIteration:
                finished.append(node_id)
                stack.pop()
                continue
            if neighbor in adjacency and neighbor not in visited:
                visited.add(neighbor)
                stack.append((neighbor, iter(adjacency[neighbor])))

    visited.clear()
    cyclic_nodes: set[str] = set()
    for start in reversed(finished):
        if start in visited:
            continue
        component: set[str] = set()
        stack = [start]
        visited.add(start)
        while stack:
            node_id = stack.pop()
            component.add(node_id)
            for neighbor in reverse[node_id]:
                if neighbor not in visited:
                    visited.add(neighbor)
                    stack.append(neighbor)
        if len(component) > 1 or start in adjacency[start]:
            cyclic_nodes.update(component)

    return sorted(cyclic_nodes) if cyclic_nodes else None


def validate_graph(
    graph: Graph,
    registry: Mapping[str, NodeType] = DEFAULT_REGISTRY,
    allow_unconnected: bool = False,
) -> list[str]:
    """Return all validation errors for a graph using the supplied registry."""
    errors = list(graph.format_errors)

    for field in graph.missing:
        errors.append(f"graph: missing required key '{field}'")
    for field in graph.extra:
        errors.append(f"graph: unknown key '{field}'")
    if type(graph.format_version) is not int or graph.format_version != 1:
        errors.append("graph: format_version must be integer 1")
    if graph.ui_present or graph.ui is not None:
        errors.extend(_validate_ui(graph.ui))

    nodes_by_id: dict[str, Node] = {}
    seen_ids: set[str] = set()
    node_types: dict[str, NodeType] = {}
    for index, node in enumerate(graph.nodes):
        for field in node.missing:
            errors.append(f"node at index {index}: missing required key '{field}'")
        for field in node.extra:
            errors.append(f"node at index {index}: unknown key '{field}'")

        is_first_id = False
        if not isinstance(node.id, str) or not node.id:
            errors.append(f"node at index {index}: id must be a non-empty string")
        elif node.id in seen_ids:
            errors.append(f"node '{node.id}': duplicate id")
        else:
            seen_ids.add(node.id)
            nodes_by_id[node.id] = node
            is_first_id = True

        if not isinstance(node.name, str):
            errors.append(f"node '{node.id}': name must be a string")
        if not isinstance(node.type, str):
            errors.append(f"node '{node.id}': type must be a string")
            continue

        node_type = registry.get(node.type)
        if node_type is None:
            errors.append(f"node '{node.id}': unknown type '{node.type}'")
            continue
        if is_first_id:
            node_types[node.id] = node_type

        if type(node.type_version) is not int or node.type_version != node_type.version:
            errors.append(
                f"node '{node.id}': type_version {node.type_version!r} "
                f"does not match {node.type} version {node_type.version}"
            )

        if not isinstance(node.params, dict):
            errors.append(f"node '{node.id}': params must be a JSON object")
            continue
        for param_name, param_spec in node_type.params.items():
            if param_name not in node.params:
                if param_spec.required:
                    errors.append(
                        f"node '{node.id}': missing required param '{param_name}'"
                    )
            elif not _is_instance(node.params[param_name], param_spec.accepted_types):
                expected = " or ".join(
                    "null" if item is type(None) else item.__name__
                    for item in param_spec.accepted_types
                )
                errors.append(
                    f"node '{node.id}': param '{param_name}' must be {expected}"
                )
            else:
                special_error = _validate_special_param(
                    node.type,
                    param_name,
                    node.params[param_name],
                )
                if special_error is not None:
                    errors.append(
                        f"node '{node.id}': param '{param_name}' {special_error}"
                    )
        for param_name in node.params:
            if param_name not in node_type.params:
                errors.append(f"node '{node.id}': unknown param '{param_name}'")

    incoming: dict[tuple[str, str], int] = defaultdict(int)
    adjacency = {node_id: set() for node_id in nodes_by_id}
    for index, link in enumerate(graph.links):
        prefix = f"link at index {index}"
        for field in link.missing:
            errors.append(f"{prefix}: missing required key '{field}'")
        for field in link.extra:
            errors.append(f"{prefix}: unknown key '{field}'")
        for side, endpoint in (("from", link.source), ("to", link.target)):
            for field in endpoint.missing:
                errors.append(f"{prefix} {side}: missing required key '{field}'")
            for field in endpoint.extra:
                errors.append(f"{prefix} {side}: unknown key '{field}'")
            if not isinstance(endpoint.node, str):
                errors.append(f"{prefix} {side}: node id must be a string")
            if not isinstance(endpoint.port, str):
                errors.append(f"{prefix} {side}: port name must be a string")

        source_node = nodes_by_id.get(link.source.node) if isinstance(link.source.node, str) else None
        target_node = nodes_by_id.get(link.target.node) if isinstance(link.target.node, str) else None
        source_type = node_types.get(link.source.node) if isinstance(link.source.node, str) else None
        target_type = node_types.get(link.target.node) if isinstance(link.target.node, str) else None

        if source_node is None and isinstance(link.source.node, str):
            errors.append(
                f"{prefix}: from node '{link.source.node}' does not exist"
            )
        if target_node is None and isinstance(link.target.node, str):
            errors.append(f"{prefix}: to node '{link.target.node}' does not exist")

        source_port = None
        target_port = None
        if source_type is not None:
            output_ports = _known_ports(source_type, "output")
            if isinstance(link.source.port, str):
                if link.source.port not in output_ports:
                    errors.append(
                        f"{prefix}: '{link.source.node}.{link.source.port}' "
                        "is not an output port"
                    )
                else:
                    source_port = output_ports[link.source.port]
        if target_type is not None:
            input_ports = _known_ports(target_type, "input")
            if isinstance(link.target.port, str):
                if link.target.port not in input_ports:
                    errors.append(
                        f"{prefix}: '{link.target.node}.{link.target.port}' "
                        "is not an input port"
                    )
                else:
                    target_port = input_ports[link.target.port]
                    incoming[(link.target.node, link.target.port)] += 1
        if source_port is not None and target_port is not None:
            if source_port.data_type != target_port.data_type:
                errors.append(
                    f"{prefix}: socket type mismatch from "
                    f"'{link.source.node}.{link.source.port}' ({source_port.data_type}) "
                    f"to '{link.target.node}.{link.target.port}' ({target_port.data_type})"
                )
            if source_port.cardinality != target_port.cardinality:
                errors.append(
                    f"{prefix}: cardinality mismatch: {source_port.cardinality} output "
                    f"'{link.source.node}.{link.source.port}' cannot connect to "
                    f"{target_port.cardinality} input "
                    f"'{link.target.node}.{link.target.port}'"
                )
        if (
            source_port is not None
            and target_port is not None
            and source_port.data_type == target_port.data_type
            and source_port.cardinality == target_port.cardinality
        ):
            adjacency[link.source.node].add(link.target.node)

    for node_id, node in nodes_by_id.items():
        node_type = node_types.get(node_id)
        if node_type is None:
            continue
        for port in node_type.inputs:
            count = incoming[(node_id, port.name)]
            if count == 0:
                if allow_unconnected:
                    continue
                if port.accepts == "many":
                    errors.append(
                        f"node '{node_id}': input port '{port.name}' requires at least one link"
                    )
                else:
                    errors.append(
                        f"node '{node_id}': input port '{port.name}' is not connected"
                    )
            elif count > 1 and port.accepts == "one":
                errors.append(
                    f"node '{node_id}': input port '{port.name}' has multiple links"
                )

    cycle_nodes = _check_cycle(adjacency)
    if cycle_nodes is not None:
        errors.append(f"cycle detected involving nodes: {', '.join(cycle_nodes)}")

    return errors
