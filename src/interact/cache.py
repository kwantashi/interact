"""Content-checked result cache for PDF-derived outputs."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from importlib.metadata import version
from typing import Any

from .errors import LibraryProblem
from .library import resolve_home

DEFAULT_MAX_MB = 2048
EXPORT_CACHE_VERSION = 1
_ENTRY_VERSION = 1
_KINDS = {"png", "text", "thumb"}


def max_size_mb() -> int:
    value = os.environ.get("INTERACT_CACHE_MAX_MB")
    if value is None:
        return DEFAULT_MAX_MB
    try:
        maximum = int(value)
    except ValueError as error:
        raise ValueError("INTERACT_CACHE_MAX_MB must be a non-negative integer") from error
    if maximum < 0:
        raise ValueError("INTERACT_CACHE_MAX_MB must be a non-negative integer")
    return maximum


def png_key(reference: dict[str, Any]) -> dict[str, Any]:
    return {
        "source_sha256": reference["source_sha256"],
        "page": reference["page_number"],
        "image_index": reference["index_on_page"],
        "export_version": EXPORT_CACHE_VERSION,
        "pypdfium2_version": version("pypdfium2"),
        "pillow_version": version("Pillow"),
    }


def thumbnail_key(
    reference: dict[str, Any],
    max_size: int,
) -> dict[str, Any]:
    return {
        "source_sha256": reference["source_sha256"],
        "page": reference["page_number"],
        "image_index": reference["index_on_page"],
        "max_size": max_size,
        "export_version": EXPORT_CACHE_VERSION,
        "pypdfium2_version": version("pypdfium2"),
        "pillow_version": version("Pillow"),
    }


def text_key(
    source_sha256: str,
    node_type: str,
    node_version: int,
    params: dict[str, Any],
) -> dict[str, Any]:
    return {
        "source_sha256": source_sha256,
        "node_type": node_type,
        "node_version": node_version,
        "params": params,
        "pypdfium2_version": version("pypdfium2"),
    }


def _key_digest(key: dict[str, Any]) -> str | None:
    try:
        encoded = json.dumps(
            key,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(encoded).hexdigest()


def _entry_path(
    home: str | Path | None,
    kind: str,
    key: dict[str, Any],
) -> Path | None:
    if kind not in _KINDS:
        raise ValueError(f"Unknown cache entry kind: {kind}")
    digest = _key_digest(key)
    if digest is None:
        return None
    root = resolve_home(home) / "cache" / "results" / kind
    return root / f"{digest}.entry"


def _enabled() -> bool:
    return max_size_mb() > 0


def read(
    home: str | Path | None,
    kind: str,
    key: dict[str, Any],
) -> bytes | None:
    try:
        if not _enabled():
            return None
        path = _entry_path(home, kind, key)
        if path is None:
            return None
        with path.open("rb") as file:
            header_line = file.readline(8193)
            if len(header_line) > 8192 or not header_line.endswith(b"\n"):
                return None
            header = json.loads(header_line)
            payload = file.read()
        if (
            not isinstance(header, dict)
            or header.get("entry_version") != _ENTRY_VERSION
            or header.get("kind") != kind
            or header.get("key") != path.stem
            or header.get("checksum") != hashlib.sha256(payload).hexdigest()
        ):
            return None
    except (
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        RecursionError,
        ValueError,
        LibraryProblem,
    ):
        return None

    try:
        metadata = path.stat()
        os.utime(path, ns=(time.time_ns(), metadata.st_mtime_ns))
    except OSError:
        pass
    return payload


def write(
    home: str | Path | None,
    kind: str,
    key: dict[str, Any],
    payload: bytes,
) -> None:
    temporary_name = None
    try:
        if not _enabled():
            return
        path = _entry_path(home, kind, key)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        header = json.dumps(
            {
                "entry_version": _ENTRY_VERSION,
                "kind": kind,
                "key": path.stem,
                "checksum": hashlib.sha256(payload).hexdigest(),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".result-",
            suffix=".tmp",
            dir=path.parent,
        )
        with os.fdopen(descriptor, "wb") as file:
            file.write(header)
            file.write(b"\n")
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary_name, path)
    except (OSError, ValueError, LibraryProblem):
        return
    finally:
        if temporary_name is not None and os.path.exists(temporary_name):
            try:
                os.unlink(temporary_name)
            except OSError:
                pass


def write_file(
    home: str | Path | None,
    kind: str,
    key: dict[str, Any],
    source: Path,
) -> None:
    try:
        payload = source.read_bytes()
    except OSError:
        return
    write(home, kind, key, payload)


def _files(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return [
        path
        for path in root.rglob("*")
        if not path.is_symlink() and path.is_file()
    ]


def status(home: str | Path | None = None) -> dict[str, int]:
    root = resolve_home(home) / "cache"
    files = _files(root)
    return {
        "entries": len(files),
        "size_bytes": sum(path.stat().st_size for path in files),
        "cap_mb": max_size_mb(),
    }


def clear(home: str | Path | None = None) -> tuple[int, int]:
    root = resolve_home(home) / "cache"
    if root.is_symlink():
        raise OSError(f"Refusing to clear cache symlink: {root}")
    if not root.exists():
        return 0, 0
    files = _files(root)
    entries = len(files)
    size_bytes = sum(path.stat().st_size for path in files)
    shutil.rmtree(root)
    return entries, size_bytes


def enforce_limit(home: str | Path | None = None) -> None:
    try:
        maximum = max_size_mb() * 1024 * 1024
        root = resolve_home(home) / "cache"
        files = _files(root)
        sizes = {path: path.stat().st_size for path in files}
        total_size = sum(sizes.values())
        png_root = root / "results" / "png"
        files.sort(
            key=lambda path: (
                0 if png_root in path.parents else 1,
                path.stat().st_atime_ns,
                str(path),
            )
        )
        for path in files:
            if total_size <= maximum:
                break
            try:
                path.unlink()
            except OSError:
                continue
            total_size -= sizes[path]
    except (OSError, ValueError, LibraryProblem):
        return
