"""Read and verify a PDF source node."""

from pathlib import Path
from typing import Any

from ..errors import SourceProblem
from ..hashing import sha256_bytes


def read_source(params: dict[str, Any], recipe_dir: str | Path) -> dict[str, Any]:
    """Read the source bytes once and return the bytes and their digest."""
    source_path = Path(params["path"])
    if not source_path.is_absolute():
        source_path = Path(recipe_dir) / source_path
    try:
        data = source_path.read_bytes()
    except (OSError, ValueError) as error:
        reason = getattr(error, "strerror", None) or str(error)
        raise SourceProblem(
            f"Cannot read PDF source '{source_path}': {reason}"
        ) from error
    return {"data": data, "sha256": sha256_bytes(data), "path": str(source_path)}


def run(params: dict[str, Any], recipe_dir: str | Path) -> dict[str, Any]:
    """Read a source and enforce its optional pinned SHA-256."""
    document = read_source(params, recipe_dir)
    expected = params.get("sha256")
    if expected is not None and expected.casefold() != document["sha256"]:
        raise SourceProblem(
            f"Source changed: '{document['path']}' does not match its pinned SHA-256"
        )
    return document
