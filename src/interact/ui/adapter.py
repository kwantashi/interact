"""UI graph schema, fake data, and GUI-independent connection rules."""

from __future__ import annotations

import copy
import json
import math
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable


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


NODE_TYPES: dict[str, NodeSpec] = {
    "pdf_source": NodeSpec("pdf_source", "Source", (), (PortSpec("document", "Document"),)),
    "library_source": NodeSpec("library_source", "Source", (), (PortSpec("document", "Document"),)),
    "extract_text": NodeSpec("extract_text", "Extract", (PortSpec("document", "Document"),), (PortSpec("text", "Text"),)),
    "extract_images": NodeSpec("extract_images", "Extract", (PortSpec("document", "Document"),), (PortSpec("images", "Image (list)"),)),
    "viewer": NodeSpec("viewer", "Inspect", (PortSpec("content", "Text"),), ()),
    "gallery": NodeSpec("gallery", "Inspect", (PortSpec("images", "Image (list)"),), ()),
    "pick": NodeSpec("pick", "Organize", (PortSpec("images", "Image (list)"),), (PortSpec("images", "Image (list)"),)),
    "group": NodeSpec("group", "Organize", (PortSpec("images", "Image (list)"),), (PortSpec("document", "Document"),)),
    "merge": NodeSpec("merge", "Combine", (PortSpec("texts", "Text", accepts_many=True),), (PortSpec("text", "Text"),)),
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


def connection_error(output: Port, input_port: Port, links: Iterable[Link]) -> str | None:
    """Return a rejection reason, or None when the proposed connection is valid."""
    if output.direction != "output" or input_port.direction != "input":
        return "Connect an output to an input."
    if output.data_type != input_port.data_type:
        return f"Type mismatch: {output.data_type} cannot connect to {input_port.data_type}."
    if not input_port.accepts_many and any(link.input_port_id == input_port.id for link in links):
        return f"{input_port.name} accepts one connection."
    return None


def can_connect(output: Port, input_port: Port, links: Iterable[Link]) -> bool:
    """Boolean form of the connection rules, suitable for other clients and tests."""
    return connection_error(output, input_port, links) is None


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
    on_event: Any = None,
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    from interact.ui.runner import run

    if supports_cancel():
        return run(graph, on_event=on_event, cancel=cancel)
    return run(graph, on_event=on_event)


def supports_cancel() -> bool:
    """Whether the active runner implementation supports cancellation."""
    return True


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
        error = connection_error(output, input_port, self.links)
        if error:
            raise ValueError(error)
        self.links.append(Link(self._next_link_id, output.id, input_port.id))
        self._next_link_id += 1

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


def _validate_params(type_name: str, params: Any, node_id: str) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise ValueError(f"Node {node_id!r}: params must be an object.")

    allowed_params = {
        "pdf_source": {"path", "sha256"},
        "library_source": {"entry_id", "sha256"},
        "pick": {"items"},
        "group": {"order"},
        "merge": {"separator"},
    }.get(type_name, set())
    unknown_params = params.keys() - allowed_params
    if unknown_params:
        raise ValueError(f"Node {node_id!r}: unknown {type_name} params: {', '.join(sorted(unknown_params))}.")

    if type_name == "pdf_source":
        if not isinstance(params.get("path"), str):
            raise ValueError(f"Node {node_id!r}: pdf_source params.path must be a string.")
        if "sha256" not in params:
            raise ValueError(f"Node {node_id!r}: pdf_source params.sha256 is required.")
        if params.get("sha256") is not None and not isinstance(params.get("sha256"), str):
            raise ValueError(f"Node {node_id!r}: pdf_source params.sha256 must be a string or null.")
    elif type_name == "library_source":
        if not isinstance(params.get("entry_id"), str) or not isinstance(params.get("sha256"), str):
            raise ValueError(f"Node {node_id!r}: library_source requires string entry_id and sha256 params.")
    elif type_name == "pick":
        items = params.get("items")
        if (
            not isinstance(items, list)
            or not items
            or any(type(index) is not int or index < 1 for index in items)
            or len(set(items)) != len(items)
        ):
            raise ValueError(f"Node {node_id!r}: pick params.items must be a non-empty list of unique 1-based indexes.")
    elif type_name == "group":
        if "order" in params:
            order = params["order"]
            if (
                not isinstance(order, list)
                or not order
                or any(type(index) is not int or index < 1 for index in order)
                or len(set(order)) != len(order)
            ):
                raise ValueError(f"Node {node_id!r}: group params.order must be a non-empty list of unique 1-based indexes.")
    elif type_name == "merge":
        separator = params.get("separator", "\n\n")
        if not isinstance(separator, str):
            raise ValueError(f"Node {node_id!r}: merge params.separator must be a string.")
    return params


def graph_from_document(document: Any) -> Graph:
    if not isinstance(document, dict):
        raise ValueError("Interact document must be a JSON object.")
    _validate_keys(document, {"format_version", "nodes", "links"}, {"ui"}, "Interact document")
    if type(document.get("format_version")) is not int or document.get("format_version") != 1:
        raise ValueError(f"Unsupported Interact format_version: {document.get('format_version')!r}.")
    node_records = document.get("nodes")
    link_records = document.get("links")
    if not isinstance(node_records, list) or not isinstance(link_records, list):
        raise ValueError("Interact document requires nodes and links arrays.")

    ui_nodes: dict[str, Any] = {}
    if "ui" in document:
        ui = document["ui"]
        if not isinstance(ui, dict):
            raise ValueError("ui must be an object when provided.")
        _validate_keys(ui, {"nodes"}, set(), "ui")
        if not isinstance(ui["nodes"], dict):
            raise ValueError("ui.nodes must be an object when ui is provided.")
        ui_nodes = ui["nodes"]
        for position_id, position_record in ui_nodes.items():
            if not isinstance(position_record, dict):
                raise ValueError(f"ui.nodes[{position_id!r}] must be an object.")
            _validate_keys(position_record, {"pos"}, set(), f"ui.nodes[{position_id!r}]")
            raw_position = position_record["pos"]
            if (
                not isinstance(raw_position, list)
                or len(raw_position) != 2
                or any(type(value) not in (int, float) or not math.isfinite(value) for value in raw_position)
            ):
                raise ValueError(f"ui.nodes[{position_id!r}].pos must be two finite numbers.")

    graph = Graph()
    nodes_by_file_id: dict[str, Node] = {}
    for index, record in enumerate(node_records):
        if not isinstance(record, dict):
            raise ValueError(f"Node at index {index} must be an object.")
        _validate_keys(
            record,
            {"id", "type", "type_version", "name", "params"},
            set(),
            f"Node at index {index}",
        )
        file_id = record.get("id")
        type_name = record.get("type")
        version = record.get("type_version")
        name = record.get("name")
        if not isinstance(file_id, str) or not file_id:
            raise ValueError(f"Node at index {index} requires a non-empty string id.")
        if file_id in nodes_by_file_id:
            raise ValueError(f"Duplicate node id {file_id!r}.")
        if not isinstance(type_name, str) or type_name not in NODE_TYPES:
            raise ValueError(f"Unknown node type {type_name!r}.")
        if version != 1 or type(version) is not int:
            raise ValueError(f"Node {file_id!r} has unsupported type_version {version!r}.")
        if not isinstance(name, str):
            raise ValueError(f"Node {file_id!r}: name must be a string.")
        params = _validate_params(type_name, record.get("params"), file_id)

        position = (60.0 + index * 360.0, 80.0)
        if file_id in ui_nodes:
            raw_position = ui_nodes[file_id]["pos"]
            position = (float(raw_position[0]), float(raw_position[1]))
        node = graph.add_node(type_name, position, file_id=file_id, name=name, params=params)
        nodes_by_file_id[file_id] = node

    for index, record in enumerate(link_records):
        if not isinstance(record, dict):
            raise ValueError(f"Link at index {index} must be an object.")
        _validate_keys(record, {"from", "to"}, set(), f"Link at index {index}")
        try:
            source_record = record["from"]
            target_record = record["to"]
            if not isinstance(source_record, dict) or not isinstance(target_record, dict):
                raise TypeError("link endpoints must be objects")
            _validate_keys(source_record, {"node", "port"}, set(), f"Link at index {index} from")
            _validate_keys(target_record, {"node", "port"}, set(), f"Link at index {index} to")
            if any(not isinstance(source_record[key], str) for key in ("node", "port")):
                raise TypeError("link source node and port must be strings")
            if any(not isinstance(target_record[key], str) for key in ("node", "port")):
                raise TypeError("link target node and port must be strings")
            source_node = nodes_by_file_id[source_record["node"]]
            target_node = nodes_by_file_id[target_record["node"]]
            source_port = next(port for port in source_node.outputs if port.name == source_record["port"])
            target_port = next(port for port in target_node.inputs if port.name == target_record["port"])
        except (KeyError, TypeError, StopIteration) as error:
            raise ValueError(f"Link at index {index} references an unknown node or port.") from error
        try:
            graph.connect(source_port, target_port)
        except ValueError as error:
            raise ValueError(f"Link at index {index}: {error}") from error
    return graph


def _validate_keys(
    record: dict[str, Any], required: set[str], optional: set[str], label: str
) -> None:
    missing = required - record.keys()
    if missing:
        raise ValueError(f"{label} is missing required keys: {', '.join(sorted(missing))}.")
    unknown = record.keys() - required - optional
    if unknown:
        raise ValueError(f"{label} has unknown keys: {', '.join(sorted(unknown))}.")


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
    graph_from_document(document)
    return document


def graph_snapshot(graph: Graph) -> str:
    return dumps(graph)


def loads(text: str) -> Graph:
    try:
        document = json.loads(text)
    except (json.JSONDecodeError, TypeError) as error:
        raise ValueError(f"Invalid Interact JSON: {error}") from error
    return graph_from_document(document)


def dumps(graph: Graph) -> str:
    return json.dumps(graph_to_document(graph), indent=2, ensure_ascii=False)


def load_file(path: str | Path) -> Graph:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"Could not read {path}: {error}") from error
    return loads(text)


def save_file(graph: Graph, path: str | Path) -> None:
    try:
        Path(path).write_text(dumps(graph), encoding="utf-8")
    except OSError as error:
        raise ValueError(f"Could not write {path}: {error}") from error


def initial_graph() -> Graph:
    graph = Graph()
    source = graph.add_node("pdf_source", (60.0, 80.0))
    extract = graph.add_node("extract_text", (440.0, 80.0))
    viewer = graph.add_node("viewer", (820.0, 80.0))
    graph.connect(source.outputs[0], extract.inputs[0])
    graph.connect(extract.outputs[0], viewer.inputs[0])
    return graph
