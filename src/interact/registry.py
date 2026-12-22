"""Built-in version 1 node type definitions."""

from .model import NodeType, ParamSpec, PortSpec

DEFAULT_REGISTRY: dict[str, NodeType] = {
    "pdf_source": NodeType(
        type_id="pdf_source",
        version=1,
        outputs=(PortSpec("document", "Document"),),
        params={
            "path": ParamSpec((str,), required=True),
            "sha256": ParamSpec((str, type(None))),
        },
    ),
    "library_source": NodeType(
        type_id="library_source",
        version=1,
        outputs=(PortSpec("document", "Document"),),
        params={
            "entry_id": ParamSpec((str,), required=True),
            "sha256": ParamSpec((str,), required=True),
        },
    ),
    "extract_text": NodeType(
        type_id="extract_text",
        version=1,
        inputs=(PortSpec("document", "Document"),),
        outputs=(PortSpec("text", "Text"),),
    ),
    "extract_images": NodeType(
        type_id="extract_images",
        version=1,
        inputs=(PortSpec("document", "Document"),),
        outputs=(PortSpec("images", "Image", "list"),),
    ),
    "viewer": NodeType(
        type_id="viewer",
        version=1,
        inputs=(PortSpec("content", "Text"),),
    ),
    "gallery": NodeType(
        type_id="gallery",
        version=1,
        inputs=(PortSpec("images", "Image", "list"),),
    ),
}
