"""UI graph schema, fake data, and GUI-independent connection rules."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from interact.engine import run_graph as engine_run_graph
from interact.format import graph_from_data, graph_to_data, save_graph as save_engine_graph
from interact.model import Graph as EngineGraph, PortSpec as EnginePortSpec
from interact.registry import DEFAULT_REGISTRY
from interact.validate import validate_graph


@dataclass(frozen=True)
class PortSpec:
    name: str
    data_type: str
    accepts_many: bool = False


@dataclass(frozen=True)
class NodeSpec:
    name: str
    category: str
    inputs: tuple[PortSpec, ...]
    outputs: tuple[PortSpec, ...]


@dataclass(frozen=True)
class DocumentData:
    name: str
    page_count: int


@dataclass(frozen=True)
class ImageData:
    name: str


NODE_CATEGORIES = {
    "pdf_source": "Source",
    "library_source": "Source",
    "extract_text": "Extract",
    "extract_images": "Extract",
    "viewer": "Inspect",
    "gallery": "Inspect",
    "pick": "Organize",
    "group": "Organize",
    "merge": "Combine",
}


def _ui_port(port: EnginePortSpec) -> PortSpec:
    data_type = f"{port.data_type} (list)" if port.cardinality == "list" else port.data_type
    return PortSpec(port.name, data_type, accepts_many=port.accepts == "many")


NODE_TYPES: dict[str, NodeSpec] = {
    type_id: NodeSpec(
        type_id,
        NODE_CATEGORIES[type_id],
        tuple(_ui_port(port) for port in node_type.inputs),
        tuple(_ui_port(port) for port in node_type.outputs),
    )
    for type_id, node_type in DEFAULT_REGISTRY.items()
}

FAKE_TEXT = (
    "Field Notes / Q3 2025\n\n"
    "The archive contains eight pages of project notes. Three teams contributed "
    "updates, with a focus on access, preservation, and the next review cycle.\n\n"
    "Next review: 18 September 2025"
)


@dataclass
class Port:
    id: int
    node_id: int
    name: str
    data_type: str
    direction: str
    accepts_many: bool = False
    value: Any = None


@dataclass
class Node:
    id: int
    type_name: str
    position: tuple[float, float]
    file_id: str = ""
    name: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    inputs: list[Port] = field(default_factory=list)
    outputs: list[Port] = field(default_factory=list)

    @property
    def spec(self) -> NodeSpec:
        return NODE_TYPES[self.type_name]


@dataclass(frozen=True)
class Link:
    id: int
    output_port_id: int
    input_port_id: int


def connection_error(
    output: Port,
    input_port: Port,
    links: Iterable[Link],
    ports: Iterable[Port] | None = None,
) -> str | None:
    """Return a rejection reason, or None when the proposed connection is valid."""
    links = tuple(links)
    if output.direction != "output" or input_port.direction != "input":
        return "Connect an output to an input."
    if output.data_type != input_port.data_type:
        return f"Type mismatch: {output.data_type} cannot connect to {input_port.data_type}."
    if not input_port.accepts_many and any(link.input_port_id == input_port.id for link in links):
        return f"{input_port.name} accepts one connection."
    if output.node_id == input_port.node_id:
        return "Connections cannot create a cycle."
    if ports is not None:
        node_ids_by_port = {port.id: port.node_id for port in ports}
        downstream: dict[int, set[int]] = {}
        for link in links:
            source_id = node_ids_by_port.get(link.output_port_id)
            target_id = node_ids_by_port.get(link.input_port_id)
            if source_id is not None and target_id is not None:
                downstream.setdefault(source_id, set()).add(target_id)

        pending = [input_port.node_id]
        visited: set[int] = set()
        while pending:
            node_id = pending.pop()
            if node_id == output.node_id:
                return "Connections cannot create a cycle."
            if node_id in visited:
                continue
            visited.add(node_id)
            pending.extend(downstream.get(node_id, ()))
    return None


def can_connect(
    output: Port,
    input_port: Port,
    links: Iterable[Link],
    ports: Iterable[Port] | None = None,
) -> bool:
    """Boolean form of the connection rules, suitable for other clients and tests."""
    return connection_error(output, input_port, links, ports) is None


def missing_inputs(graph: Graph) -> list[str]:
    linked_input_ids = {link.input_port_id for link in graph.links}
    missing: list[str] = []
    for node in graph.nodes:
        for port in node.inputs:
            if port.id not in linked_input_ids:
                missing.append(f"{node.name or node.type_name}.{port.name}")
    return missing


def run_graph(
    graph: Graph,
    recipe_path: str | Path,
    on_event: Callable[[dict[str, str]], None] | None = None,
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    engine_graph = graph_from_data(graph_to_document(graph))

    def emit(event: dict[str, str]) -> None:
        if on_event is not None:
            try:
                on_event(event)
            except Exception:
                return

    return engine_run_graph(
        engine_graph,
        recipe_path=recipe_path,
        on_event=emit if on_event is not None else None,
        cancel=cancel,
    )


class Graph:
    """Stable, GUI-independent graph data for the desktop prototype."""

    def __init__(self) -> None:
        self.nodes: list[Node] = []
        self.links: list[Link] = []
        self._next_node_id = 1
        self._next_port_id = 1
        self._next_link_id = 1
        self._next_file_id = 1

    def add_node(
        self,
        type_name: str,
        position: tuple[float, float],
        *,
        file_id: str | None = None,
        name: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> Node:
        spec = NODE_TYPES[type_name]
        node_id = self._next_node_id
        self._next_node_id += 1
        if file_id is None:
            existing_ids = {node.file_id for node in self.nodes}
            while str(self._next_file_id) in existing_ids:
                self._next_file_id += 1
            resolved_file_id = str(self._next_file_id)
            self._next_file_id += 1
        else:
            resolved_file_id = file_id
        default_name = NODE_DISPLAY_NAMES[type_name]
        default_params = default_params_for(type_name)
        node = Node(
            node_id,
            type_name,
            position,
            resolved_file_id,
            default_name if name is None else name,
            default_params if params is None else params,
        )
        for port_spec in spec.inputs:
            node.inputs.append(self._make_port(node_id, port_spec, "input"))
        for port_spec in spec.outputs:
            node.outputs.append(self._make_port(node_id, port_spec, "output", self._fake_value(type_name)))
        self.nodes.append(node)
        return node

    def _make_port(self, node_id: int, spec: PortSpec, direction: str, value: Any = None) -> Port:
        port = Port(self._next_port_id, node_id, spec.name, spec.data_type, direction, spec.accepts_many, value)
        self._next_port_id += 1
        return port

    @staticmethod
    def _fake_value(type_name: str) -> Any:
        if type_name == "pdf_source":
            return DocumentData("field-notes-q3.pdf", 8)
        if type_name == "library_source":
            return DocumentData("Interact sample library", 12)
        if type_name == "extract_text":
            return FAKE_TEXT
        if type_name in {"extract_images", "pick"}:
            return [ImageData("archive-cover.jpg"), ImageData("field-work-02.jpg"), ImageData("map-detail.png")]
        if type_name == "group":
            return DocumentData("Selected image collection", 3)
        if type_name == "merge":
            return "Merged text preview from connected inputs."
        return None

    def find_node(self, node_id: int) -> Node | None:
        return next((node for node in self.nodes if node.id == node_id), None)

    def find_port(self, port_id: int) -> Port | None:
        for node in self.nodes:
            for port in (*node.inputs, *node.outputs):
                if port.id == port_id:
                    return port
        return None

    def input_value(self, input_port_id: int) -> Any:
        link = next((link for link in self.links if link.input_port_id == input_port_id), None)
        if link is None:
            return None
        output = self.find_port(link.output_port_id)
        return output.value if output is not None else None

    def connect(self, output: Port, input_port: Port) -> None:
        error = self.connection_error(output, input_port)
        if error:
            raise ValueError(error)
        self.links.append(Link(self._next_link_id, output.id, input_port.id))
        self._next_link_id += 1

    def connection_error(self, output: Port, input_port: Port) -> str | None:
        ports = (port for node in self.nodes for port in (*node.inputs, *node.outputs))
        return connection_error(output, input_port, self.links, ports)

    def remove_link(self, link_id: int) -> None:
        self.links = [link for link in self.links if link.id != link_id]

    def move_link(self, link_id: int, direction: int) -> bool:
        link = next((item for item in self.links if item.id == link_id), None)
        if link is None:
            return False
        incoming = [
            (index, item)
            for index, item in enumerate(self.links)
            if item.input_port_id == link.input_port_id
        ]
        position = next((i for i, (_, item) in enumerate(incoming) if item.id == link_id), None)
        target = position + direction if position is not None else None
        if target is None or target < 0 or target >= len(incoming):
            return False
        source_index = incoming[position][0]
        target_index = incoming[target][0]
        self.links[source_index], self.links[target_index] = self.links[target_index], self.links[source_index]
        return True

    def remove_node(self, node_id: int) -> None:
        self.nodes = [node for node in self.nodes if node.id != node_id]
        port_ids = {port.id for node in self.nodes for port in (*node.inputs, *node.outputs)}
        self.links = [link for link in self.links if link.output_port_id in port_ids and link.input_port_id in port_ids]

    def duplicate_nodes(self, node_ids: set[int], offset: tuple[float, float] = (40.0, 40.0)) -> list[Node]:
        duplicates = []
        selected = [node for node in self.nodes if node.id in node_ids]
        for node in selected:
            duplicate = self.add_node(
                node.type_name,
                (node.position[0] + offset[0], node.position[1] + offset[1]),
                name=node.name,
                params=copy.deepcopy(node.params),
            )
            duplicates.append(duplicate)
        return duplicates

    @classmethod
    def from_document(cls, document: Any) -> Graph:
        return graph_from_document(document)

    @classmethod
    def empty(cls) -> Graph:
        return cls()

    def to_document(self) -> dict[str, Any]:
        return graph_to_document(self)


NODE_DISPLAY_NAMES = {
    "pdf_source": "PDF Source",
    "library_source": "Library Source",
    "extract_text": "Extract Text",
    "extract_images": "Extract Images",
    "viewer": "Viewer",
    "gallery": "Gallery",
    "pick": "Pick",
    "group": "Group",
    "merge": "Merge",
}


def default_params_for(type_name: str) -> dict[str, Any]:
    defaults: dict[str, dict[str, Any]] = {
        "pdf_source": {"path": "", "sha256": None},
        "library_source": {"entry_id": "", "sha256": ""},
        "pick": {"items": [1]},
        "merge": {"separator": "\n\n"},
    }
    return defaults.get(type_name, {}).copy()


def validate_group_order(order: Any, incoming_count: int | None) -> str | None:
    """Validate Group order uniquely; reject [] and require exact coverage when count is known."""
    if not isinstance(order, list) or not order:
        return "Order must be omitted or a non-empty list of unique 1-based indexes."
    if any(type(index) is not int or index < 1 for index in order):
        return "Order must contain only 1-based integers."
    if len(set(order)) != len(order):
        return "Order must not contain duplicates."
    if incoming_count is not None:
        expected = set(range(1, incoming_count + 1))
        if set(order) != expected:
            return f"Saved order does not fit {incoming_count} incoming images. Reset it to use original order."
    return None


def graph_from_document(document: Any) -> Graph:
    engine_graph = graph_from_data(document)
    errors = validate_graph(engine_graph, allow_unconnected=True)
    if errors:
        raise ValueError("\n".join(errors))

    for node in engine_graph.nodes:
        if node.type == "group" and node.params.get("order") == []:
            raise ValueError(
                f"node '{node.id}': group params.order must be a non-empty list of unique 1-based indexes"
            )

    graph = Graph()
    nodes_by_file_id: dict[str, Node] = {}
    ui_nodes = engine_graph.ui.get("nodes", {}) if isinstance(engine_graph.ui, dict) else {}
    for index, engine_node in enumerate(engine_graph.nodes):
        position = (60.0 + index * 360.0, 80.0)
        if engine_node.id in ui_nodes:
            raw_position = ui_nodes[engine_node.id]["pos"]
            position = (float(raw_position[0]), float(raw_position[1]))
        node = graph.add_node(
            engine_node.type,
            position,
            file_id=engine_node.id,
            name=engine_node.name,
            params=engine_node.params,
        )
        nodes_by_file_id[engine_node.id] = node

    for engine_link in engine_graph.links:
        source_node = nodes_by_file_id[engine_link.source.node]
        target_node = nodes_by_file_id[engine_link.target.node]
        source_port = next(port for port in source_node.outputs if port.name == engine_link.source.port)
        target_port = next(port for port in target_node.inputs if port.name == engine_link.target.port)
        graph.connect(source_port, target_port)

    return graph


def graph_to_document(graph: Graph) -> dict[str, Any]:
    nodes_by_port: dict[int, tuple[Node, Port]] = {}
    for node in graph.nodes:
        for port in (*node.inputs, *node.outputs):
            nodes_by_port[port.id] = (node, port)

    node_records = [
        {
            "id": node.file_id,
            "type": node.type_name,
            "type_version": 1,
            "name": node.name,
            "params": node.params,
        }
        for node in graph.nodes
    ]
    link_records = []
    for link in graph.links:
        source_node, source_port = nodes_by_port[link.output_port_id]
        target_node, target_port = nodes_by_port[link.input_port_id]
        link_records.append(
            {
                "from": {"node": source_node.file_id, "port": source_port.name},
                "to": {"node": target_node.file_id, "port": target_port.name},
            }
        )
    document = {
        "format_version": 1,
        "nodes": node_records,
        "links": link_records,
        "ui": {
            "nodes": {
                node.file_id: {"pos": [node.position[0], node.position[1]]}
                for node in graph.nodes
            }
        },
    }
    return document


def graph_snapshot(graph: Graph) -> str:
    return json.dumps(graph_to_document(graph), indent=2, ensure_ascii=False)


def _engine_graph(graph: Graph) -> EngineGraph:
    engine_graph = graph_from_data(graph_to_document(graph))
    errors = validate_graph(engine_graph, allow_unconnected=True)
    if errors:
        raise ValueError("\n".join(errors))
    return engine_graph


def loads(text: str) -> Graph:
    try:
        document = json.loads(text)
    except (json.JSONDecodeError, TypeError) as error:
        raise ValueError(f"Invalid Interact JSON: {error}") from error
    return graph_from_document(document)


def dumps(graph: Graph) -> str:
    return json.dumps(graph_to_data(_engine_graph(graph)), indent=2, ensure_ascii=False)


def load_file(path: str | Path) -> Graph:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"Could not read {path}: {error}") from error
    return loads(text)


def save_file(graph: Graph, path: str | Path) -> None:
    temporary_path: str | None = None
    try:
        engine_graph = _engine_graph(graph)
        target = Path(path)
        descriptor, temporary_path = tempfile.mkstemp(
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=target.parent,
        )
        os.close(descriptor)
        save_engine_graph(engine_graph, temporary_path)
        os.replace(temporary_path, target)
    except OSError as error:
        raise ValueError(f"Could not write {path}: {error}") from error
    finally:
        if temporary_path is not None and os.path.exists(temporary_path):
            os.unlink(temporary_path)


def initial_graph() -> Graph:
    graph = Graph()
    source = graph.add_node("pdf_source", (60.0, 80.0))
    extract = graph.add_node("extract_text", (440.0, 80.0))
    viewer = graph.add_node("viewer", (820.0, 80.0))
    graph.connect(source.outputs[0], extract.inputs[0])
    graph.connect(extract.outputs[0], viewer.inputs[0])
    return graph
