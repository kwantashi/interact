"""Collect image references for the engine to present or export."""

from typing import Any


def run(images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return image references without decoding or copying their pixel data."""
    return images
