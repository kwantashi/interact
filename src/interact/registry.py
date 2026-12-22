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
    "pick": NodeType(
        type_id="pick",
        version=1,
        inputs=(PortSpec("images", "Image", "list"),),
        outputs=(PortSpec("images", "Image", "list"),),
        params={"items": ParamSpec((list,), required=True)},
    ),
    "group": NodeType(
        type_id="group",
        version=1,
        inputs=(PortSpec("images", "Image", "list"),),
        outputs=(PortSpec("document", "Document"),),
        params={"order": ParamSpec((list,))},
    ),
    "merge": NodeType(
        type_id="merge",
        version=1,
        inputs=(PortSpec("texts", "Text", accepts="many"),),
        outputs=(PortSpec("text", "Text"),),
        params={"separator": ParamSpec((str,))},
    ),
}
