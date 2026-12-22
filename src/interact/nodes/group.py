"""Create a document-like ordered group of image references."""

from typing import Any

from ..errors import NodeExecutionProblem


def run(
    images: list[dict[str, Any]],
    order: list[int] | None = None,
) -> dict[str, Any]:
    """Return an image-group document without creating a file."""
    if order is None:
        ordered_images = list(images)
    else:
        if len(order) != len(images):
            raise NodeExecutionProblem(
                f"image order has {len(order)} item(s), expected {len(images)}"
            )
        if sorted(order) != list(range(1, len(images) + 1)):
            raise NodeExecutionProblem(
                "image order must be a permutation of the 1-based image indexes"
            )
        ordered_images = [images[index - 1] for index in order]
    return {"kind": "image_group", "images": ordered_images}
