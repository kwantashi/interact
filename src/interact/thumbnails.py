"""Render small PNG previews for embedded PDF images."""

from collections.abc import Callable, Sequence
from io import BytesIO
from pathlib import Path
from threading import Event
from typing import Any

from . import cache, export
from .errors import ExportProblem


def render_thumbnails(
    references: Sequence[dict[str, Any]],
    source_documents: dict[str, dict[str, Any]],
    on_thumbnail: Callable[[int, bytes], None],
    max_size: int = 256,
    cache_home: str | Path | None = None,
    cancel: Event | None = None,
) -> bool:
    """Render images to bounded PNG bytes and deliver each in list order."""
    if type(max_size) is not int or max_size < 1:
        raise ValueError("max_size must be a positive integer")
    if cancel is not None and cancel.is_set():
        return False

    opened_sources: dict[str, dict[str, Any]] = {}
    try:
        for position, reference in enumerate(references):
            if cancel is not None and cancel.is_set():
                return False

            key = cache.thumbnail_key(reference, max_size)
            cached = cache.read(cache_home, "thumb", key)
            if cached is not None:
                on_thumbnail(position, cached)
                if cancel is not None and cancel.is_set():
                    return False
                continue

            image = export._render_pdf_image(
                reference,
                source_documents,
                opened_sources,
            )
            try:
                image.thumbnail((max_size, max_size))
                output = BytesIO()
                image.save(output, format="PNG")
                png_bytes = output.getvalue()
            except (OSError, ValueError, RuntimeError) as error:
                raise ExportProblem(f"Cannot render image thumbnail: {error}") from error
            finally:
                image.close()

            cache.write(cache_home, "thumb", key, png_bytes)
            on_thumbnail(position, png_bytes)
            if cancel is not None and cancel.is_set():
                return False
        return True
    finally:
        if opened_sources:
            export._close_pdf_sources(opened_sources)
