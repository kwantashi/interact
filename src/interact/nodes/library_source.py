"""Read a verified document from the managed library."""

from pathlib import Path
from typing import Any

from ..library import read_library_document


def run(
    params: dict[str, Any],
    home: str | Path | None = None,
) -> dict[str, Any]:
    """Return library PDF bytes after verifying the indexed and recipe hashes."""
    return read_library_document(
        params["entry_id"],
        params["sha256"],
        home,
    )
