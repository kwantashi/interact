"""Content-addressed PDF metadata manifests."""

import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .errors import LibraryProblem, SourceProblem
from .hashing import sha256_bytes

MANIFEST_VERSION = 1
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")


def manifest_path(home: str | Path, content_sha256: str) -> Path:
    if _SHA256_RE.fullmatch(content_sha256) is None:
        raise LibraryProblem("Invalid content hash for manifest")
    return (
        Path(home)
        / "cache"
        / "manifests"
        / f"v{MANIFEST_VERSION}-{content_sha256}.json"
    )


def _page_bounds(image: Any) -> tuple[float, float, float, float]:
    left, bottom, right, top = image.get_bounds()
    points = [
        (left, bottom),
        (left, top),
        (right, bottom),
        (right, top),
    ]
    container = image.container
    while container is not None:
        matrix = container.get_matrix()
        points = [
            (
                matrix.a * x + matrix.c * y + matrix.e,
                matrix.b * x + matrix.d * y + matrix.f,
            )
            for x, y in points
        ]
        container = container.container
    bounds = (
        min(x for x, _ in points),
        min(y for _, y in points),
        max(x for x, _ in points),
        max(y for _, y in points),
    )
    if not all(math.isfinite(value) for value in bounds):
        raise ValueError("PDF image has non-finite bounds")
    return bounds


def _manifest_payload(data: bytes, content_sha256: str) -> dict[str, Any]:
    try:
        import pypdfium2 as pdfium
    except ImportError as error:
        raise SourceProblem("PDF processing is unavailable; install pypdfium2") from error

    pdf = None
    try:
        pdf = pdfium.PdfDocument(data)
        pages: list[dict[str, Any]] = []
        images: list[dict[str, Any]] = []
        for page_number in range(len(pdf)):
            page = pdf[page_number]
            text_page = None
            try:
                text_page = page.get_textpage()
                has_text = bool(text_page.get_text_range().strip())
                page_images = page.get_objects(
                    filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE],
                    max_depth=64,
                )
                for image in page_images:
                    left, bottom, right, top = _page_bounds(image)
                    pixel_width, pixel_height = image.get_px_size()
                    images.append(
                        {
                            "page_number": page_number + 1,
                            "position": {
                                "left": round(float(left), 4),
                                "bottom": round(float(bottom), 4),
                                "right": round(float(right), 4),
                                "top": round(float(top), 4),
                            },
                            "pixel_size": {
                                "width": int(pixel_width),
                                "height": int(pixel_height),
                            },
                        }
                    )
            finally:
                try:
                    if text_page is not None:
                        text_page.close()
                finally:
                    page.close()
            pages.append(
                {"page_number": page_number + 1, "has_text": has_text}
            )

        return {
            "manifest_version": MANIFEST_VERSION,
            "content_sha256": content_sha256,
            "page_count": len(pdf),
            "pages": pages,
            "images": images,
        }
    except SourceProblem:
        raise
    except (pdfium.PdfiumError, ValueError) as error:
        message = str(error)
        if "password" in message.casefold():
            raise SourceProblem("The PDF is encrypted or requires a password") from error
        raise SourceProblem(f"Source is not a readable PDF: {message}") from error
    finally:
        if pdf is not None:
            pdf.close()


def _checksum(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return sha256_bytes(encoded)


def _is_valid_manifest(value: Any, content_sha256: str) -> bool:
    if not isinstance(value, dict):
        return False
    expected_keys = {
        "manifest_version",
        "content_sha256",
        "page_count",
        "pages",
        "images",
        "manifest_checksum",
    }
    if set(value) != expected_keys:
        return False
    if (
        type(value["manifest_version"]) is not int
        or value["manifest_version"] != MANIFEST_VERSION
    ):
        return False
    if value["content_sha256"] != content_sha256:
        return False
    page_count = value["page_count"]
    pages = value["pages"]
    images = value["images"]
    if type(page_count) is not int or page_count < 0:
        return False
    if not isinstance(pages, list) or len(pages) != page_count:
        return False
    if not isinstance(images, list):
        return False
    for page_number, page in enumerate(pages, start=1):
        if (
            not isinstance(page, dict)
            or set(page) != {"page_number", "has_text"}
            or type(page["page_number"]) is not int
            or page["page_number"] != page_number
            or type(page["has_text"]) is not bool
        ):
            return False
    for image in images:
        if (
            not isinstance(image, dict)
            or set(image) != {"page_number", "position", "pixel_size"}
            or type(image["page_number"]) is not int
            or not 1 <= image["page_number"] <= page_count
        ):
            return False
        position = image["position"]
        if not isinstance(position, dict) or set(position) != {
            "left",
            "bottom",
            "right",
            "top",
        }:
            return False
        for coordinate in position.values():
            if (
                isinstance(coordinate, bool)
                or not isinstance(coordinate, (int, float))
            ):
                return False
            try:
                if not math.isfinite(coordinate):
                    return False
            except OverflowError:
                return False
        pixel_size = image["pixel_size"]
        if not isinstance(pixel_size, dict) or set(pixel_size) != {
            "width",
            "height",
        }:
            return False
        if any(
            type(pixel_size[key]) is not int
            or not 0 <= pixel_size[key] <= 0xFFFFFFFF
            for key in ("width", "height")
        ):
            return False
    checksum = value["manifest_checksum"]
    if not isinstance(checksum, str):
        return False
    payload = {key: item for key, item in value.items() if key != "manifest_checksum"}
    try:
        return checksum == _checksum(payload)
    except (TypeError, ValueError):
        return False


def _write_manifest(path: Path, payload: dict[str, Any]) -> None:
    value = dict(payload)
    value["manifest_checksum"] = _checksum(payload)
    temporary_name = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
        )
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as file:
            json.dump(value, file, indent=2, ensure_ascii=False, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary_name, path)
    except OSError as error:
        raise LibraryProblem(f"Cannot write manifest cache: {error}") from error
    finally:
        if temporary_name is not None and os.path.exists(temporary_name):
            os.unlink(temporary_name)


def load_or_build_manifest(
    home: str | Path,
    content_sha256: str,
    data: bytes,
) -> tuple[dict[str, Any], bool]:
    """Load a valid cached manifest or rebuild it silently."""
    path = manifest_path(home, content_sha256)
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        cached = None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        cached = None
    if _is_valid_manifest(cached, content_sha256):
        return cached, False

    payload = _manifest_payload(data, content_sha256)
    _write_manifest(path, payload)
    return {**payload, "manifest_checksum": _checksum(payload)}, True
