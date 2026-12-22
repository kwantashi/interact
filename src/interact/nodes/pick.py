"""Select image references by their one-based positions."""

from typing import Any

from ..errors import NodeExecutionProblem


def run(images: list[dict[str, Any]], items: list[int]) -> list[dict[str, Any]]:
    """Return selected references in the order requested by the recipe."""
    selected = []
    for index in items:
        if index > len(images):
            raise NodeExecutionProblem(
                f"image index {index} is out of range for {len(images)} image(s)"
            )
        selected.append(images[index - 1])
    return selected
