from interact.model import Endpoint, Graph, Link, Node, NodeType, PortSpec
from interact.registry import DEFAULT_REGISTRY
from interact.validate import validate_graph


def test_allow_unconnected_skips_only_missing_input_errors():
    graph = Graph(
        format_version=1,
        nodes=[
            Node(id="viewer", type="viewer", type_version=1, name="Viewer", params={}),
            Node(id="merge", type="merge", type_version=1, name="Merge", params={}),
        ],
    )

    assert validate_graph(graph) == [
        "node 'viewer': input port 'content' is not connected",
        "node 'merge': input port 'texts' requires at least one link",
    ]
    assert validate_graph(graph, allow_unconnected=True) == []


def test_allow_unconnected_keeps_multiple_link_and_type_errors():
    registry = {
        **DEFAULT_REGISTRY,
        "text_source": NodeType(
            type_id="text_source",
            version=1,
            outputs=(PortSpec("text", "Text"),),
        ),
        "document_source": NodeType(
            type_id="document_source",
            version=1,
            outputs=(PortSpec("document", "Document"),),
        ),
        "sink": NodeType(
            type_id="sink",
            version=1,
            inputs=(PortSpec("content", "Text"),),
        ),
    }
    graph = Graph(
        format_version=1,
        nodes=[
            Node(id="text1", type="text_source", type_version=1, name="Text 1", params={}),
            Node(id="text2", type="text_source", type_version=1, name="Text 2", params={}),
            Node(id="document", type="document_source", type_version=1, name="Document", params={}),
            Node(id="sink", type="sink", type_version=1, name="Sink", params={}),
        ],
        links=[
            Link(Endpoint("text1", "text"), Endpoint("sink", "content")),
            Link(Endpoint("text2", "text"), Endpoint("sink", "content")),
            Link(Endpoint("document", "document"), Endpoint("sink", "content")),
        ],
    )

    errors = validate_graph(graph, registry, allow_unconnected=True)

    assert any("input port 'content' has multiple links" in error for error in errors)
    assert any("socket type mismatch" in error for error in errors)


def test_allow_unconnected_keeps_cycle_errors():
    registry = {
        "node": NodeType(
            type_id="node",
            version=1,
            inputs=(PortSpec("in", "Signal"),),
            outputs=(PortSpec("out", "Signal"),),
        )
    }
    graph = Graph(
        format_version=1,
        nodes=[
            Node(id="a", type="node", type_version=1, name="A", params={}),
            Node(id="b", type="node", type_version=1, name="B", params={}),
        ],
        links=[
            Link(Endpoint("a", "out"), Endpoint("b", "in")),
            Link(Endpoint("b", "out"), Endpoint("a", "in")),
        ],
    )

    assert validate_graph(graph, registry, allow_unconnected=True) == [
        "cycle detected involving nodes: a, b"
    ]
