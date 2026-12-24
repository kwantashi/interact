"""Data models for Interact graph recipes."""

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class PortSpec:
    name: str
    data_type: str
    cardinality: str = "single"
    accepts: str = "one"


@dataclass(frozen=True)
class ParamSpec:
    accepted_types: tuple[type, ...]
    required: bool = False


@dataclass(frozen=True)
class NodeType:
    type_id: str
    version: int
    inputs: tuple[PortSpec, ...] = ()
    outputs: tuple[PortSpec, ...] = ()
    params: dict[str, ParamSpec] = field(default_factory=dict)


@dataclass
class Node:
    id: Any = None
    type: Any = None
    type_version: Any = None
    name: Any = None
    params: Any = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)
    missing: tuple[str, ...] = ()


@dataclass
class Endpoint:
    node: Any = None
    port: Any = None
    extra: dict[str, Any] = field(default_factory=dict)
    missing: tuple[str, ...] = ()


@dataclass
class Link:
    source: Endpoint = field(default_factory=Endpoint)
    target: Endpoint = field(default_factory=Endpoint)
    extra: dict[str, Any] = field(default_factory=dict)
    missing: tuple[str, ...] = ()


@dataclass
class Graph:
    format_version: Any = None
    nodes: list[Node] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)
    missing: tuple[str, ...] = ()
    format_errors: list[str] = field(default_factory=list)
    ui: Any = None
    ui_present: bool = False
