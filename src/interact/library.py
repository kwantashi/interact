"""Managed PDF library, index, and recipe operations."""

import json
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any

from .errors import LibraryProblem, SourceProblem
from .hashing import sha256_bytes
from .manifest import load_or_build_manifest, manifest_path

INDEX_VERSION = 1
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_CHANGE_STATES = {"unchanged", "changed", "missing"}


def resolve_home(home: str | Path | None = None) -> Path:
    value: str | Path
    if home is not None:
        value = home
    elif "INTERACT_HOME" in os.environ:
        value = os.environ["INTERACT_HOME"]
    else:
        value = Path.home() / "Interact"
    if not str(value):
        raise LibraryProblem("Interact home directory cannot be empty")
    try:
        root = Path(value).expanduser().resolve()
    except (OSError, RuntimeError, ValueError) as error:
        raise LibraryProblem(f"Invalid Interact home directory: {error}") from error
    if root.exists() and not root.is_dir():
        raise LibraryProblem(f"Interact home is not a directory: {root}")
    return root


def _library_directory(home: Path, create: bool = False) -> Path:
    root = home.resolve()
    directory = root / "library"
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise LibraryProblem(f"Invalid library directory: {directory}")
    if create:
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise LibraryProblem(f"Cannot create library directory: {error}") from error
    try:
        if directory.exists() and directory.resolve().parent != root:
            raise LibraryProblem(f"Invalid library directory: {directory}")
    except (OSError, RuntimeError, ValueError) as error:
        raise LibraryProblem(f"Invalid library directory: {directory}") from error
    return directory


def _files_directory(home: Path, create: bool = False) -> Path:
    library_dir = _library_directory(home, create=create)
    directory = library_dir / "files"
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise LibraryProblem(f"Invalid library files directory: {directory}")
    if create:
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise LibraryProblem(f"Cannot create library files directory: {error}") from error
    try:
        if directory.exists() and directory.resolve().parent != library_dir.resolve():
            raise LibraryProblem(f"Invalid library files directory: {directory}")
    except (OSError, RuntimeError, ValueError) as error:
        raise LibraryProblem(f"Invalid library files directory: {directory}") from error
    return directory


def _valid_uuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _valid_filename(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value not in {".", ".."}
        and "\x00" not in value
        and "/" not in value
        and "\\" not in value
        and ":" not in value
    )


def _validate_index(value: Any) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or type(value.get("index_version")) is not int
        or value["index_version"] != INDEX_VERSION
        or not isinstance(value.get("entries"), list)
    ):
        raise LibraryProblem("Library index has an invalid structure")

    seen: set[str] = set()
    for entry in value["entries"]:
        if not isinstance(entry, dict):
            raise LibraryProblem("Library index contains an invalid entry")
        entry_id = entry.get("id")
        origin_path = entry.get("origin_path")
        baseline = entry.get("baseline_sha256")
        last_seen = entry.get("last_seen_origin_sha256")
        state = entry.get("pending_change_state")
        filename = entry.get("filename")
        if (
            not _valid_uuid(entry_id)
            or entry_id in seen
            or not isinstance(origin_path, str)
            or "\x00" in origin_path
            or not Path(origin_path).is_absolute()
            or not isinstance(baseline, str)
            or _SHA256_RE.fullmatch(baseline) is None
            or not isinstance(last_seen, str)
            or _SHA256_RE.fullmatch(last_seen) is None
            or not isinstance(state, str)
            or state not in _CHANGE_STATES
            or not _valid_filename(filename)
        ):
            raise LibraryProblem("Library index contains an invalid entry")
        seen.add(entry_id)
    return value


def _read_index(home: Path) -> dict[str, Any]:
    path = _library_directory(home) / "index.json"
    try:
        contents = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"index_version": INDEX_VERSION, "entries": []}
    except (OSError, UnicodeDecodeError) as error:
        raise LibraryProblem(f"Cannot read library index: {error}") from error
    try:
        value = json.loads(contents)
    except (json.JSONDecodeError, RecursionError, ValueError) as error:
        raise LibraryProblem(f"Library index is corrupt: {error}") from error
    return _validate_index(value)


def _write_index(home: Path, index: dict[str, Any]) -> None:
    path = _library_directory(home, create=True) / "index.json"
    temporary_name = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
        )
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as file:
            json.dump(index, file, indent=2, ensure_ascii=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary_name, path)
    except OSError as error:
        raise LibraryProblem(f"Cannot write library index: {error}") from error
    finally:
        if temporary_name is not None and os.path.exists(temporary_name):
            os.unlink(temporary_name)


def _find_entry(index: dict[str, Any], entry_id: str) -> dict[str, Any] | None:
    if not _valid_uuid(entry_id):
        return None
    return next(
        (entry for entry in index["entries"] if entry["id"] == entry_id),
        None,
    )


def _entry_directory(home: Path, entry_id: str) -> Path:
    if not _valid_uuid(entry_id):
        raise SourceProblem(f"Library entry '{entry_id}' was not found")
    try:
        files_dir = _files_directory(home).resolve()
        directory = files_dir / entry_id
        if directory.is_symlink():
            raise LibraryProblem(f"Unsafe library entry directory: {entry_id}")
        if directory.exists() and not directory.is_dir():
            raise LibraryProblem(f"Unsafe library entry directory: {entry_id}")
        resolved = directory.resolve()
    except (OSError, RuntimeError, ValueError) as error:
        raise LibraryProblem(f"Unsafe library entry directory: {entry_id}") from error
    if resolved.parent != files_dir:
        raise LibraryProblem(f"Unsafe library entry directory: {entry_id}")
    return directory


def _entry_file(home: Path, entry: dict[str, Any]) -> Path:
    directory = _entry_directory(home, entry["id"])
    filename = entry["filename"]
    if not _valid_filename(filename):
        raise LibraryProblem(f"Unsafe library filename for entry '{entry['id']}'")
    try:
        file_path = directory / filename
        if file_path.is_symlink() or file_path.resolve().parent != directory.resolve():
            raise LibraryProblem(f"Unsafe library file for entry '{entry['id']}'")
    except (OSError, RuntimeError, ValueError) as error:
        raise LibraryProblem(f"Unsafe library file for entry '{entry['id']}'") from error
    return file_path


def _read_copy(
    home: Path,
    entry: dict[str, Any],
    expected_sha256: str,
) -> dict[str, Any]:
    file_path = _entry_file(home, entry)
    try:
        data = file_path.read_bytes()
    except FileNotFoundError as error:
        raise SourceProblem(f"Library entry '{entry['id']}' is missing") from error
    except OSError as error:
        raise LibraryProblem(f"Cannot read library entry '{entry['id']}': {error}") from error
    actual_sha256 = sha256_bytes(data)
    if (
        actual_sha256 != entry["baseline_sha256"]
        or actual_sha256 != expected_sha256
    ):
        raise SourceProblem(f"Library entry '{entry['id']}' hash mismatch")
    return {
        "data": data,
        "sha256": actual_sha256,
        "entry_id": entry["id"],
        "filename": entry["filename"],
    }


def read_library_document(
    entry_id: str,
    expected_sha256: str,
    home: str | Path | None = None,
) -> dict[str, Any]:
    """Read an indexed library PDF and verify its recorded and requested hashes."""
    root = resolve_home(home)
    index = _read_index(root)
    entry = _find_entry(index, entry_id)
    if entry is None:
        raise SourceProblem(f"Library entry '{entry_id}' was not found")
    return _read_copy(root, entry, expected_sha256)


def import_pdf(source: str | Path, home: str | Path | None = None) -> str:
    """Copy a PDF into the library and return its stable UUID entry id."""
    root = resolve_home(home)
    index = _read_index(root)
    try:
        origin = Path(source).expanduser().resolve()
    except (OSError, RuntimeError, ValueError) as error:
        raise SourceProblem(f"Invalid PDF origin path: {error}") from error

    for entry in index["entries"]:
        if entry["origin_path"] == str(origin):
            return entry["id"]

    try:
        original_data = origin.read_bytes()
    except (OSError, ValueError) as error:
        reason = getattr(error, "strerror", None) or str(error)
        raise SourceProblem(f"Cannot read PDF source '{origin}': {reason}") from error

    original_sha256 = sha256_bytes(original_data)
    filename = origin.name
    if not _valid_filename(filename):
        raise SourceProblem(f"Invalid PDF filename: '{filename}'")
    files_dir = _files_directory(root, create=True)
    staging_dir = None
    final_dir = None
    final_created = False
    cache_path = None
    cache_preexisting = False
    committed = False
    try:
        staging_dir = Path(tempfile.mkdtemp(prefix=".import-", dir=files_dir))
        staged_file = staging_dir / filename
        staged_file.write_bytes(original_data)
        copied_data = staged_file.read_bytes()
        copied_sha256 = sha256_bytes(copied_data)
        if copied_sha256 != original_sha256:
            raise LibraryProblem("Copied PDF failed SHA-256 verification")

        cache_path = manifest_path(root, copied_sha256)
        cache_preexisting = cache_path.exists()
        load_or_build_manifest(root, copied_sha256, copied_data)
        entry_id = str(uuid.uuid4())
        final_dir = files_dir / entry_id
        if final_dir.exists():
            raise LibraryProblem("Unable to allocate a unique library entry id")
        os.replace(staging_dir, final_dir)
        staging_dir = None
        final_created = True

        entry = {
            "id": entry_id,
            "origin_path": str(origin),
            "baseline_sha256": copied_sha256,
            "last_seen_origin_sha256": original_sha256,
            "pending_change_state": "unchanged",
            "filename": filename,
        }
        updated_index = {
            "index_version": INDEX_VERSION,
            "entries": [*index["entries"], entry],
        }
        try:
            _write_index(root, updated_index)
        except LibraryProblem:
            shutil.rmtree(final_dir)
            final_created = False
            raise
        committed = True
        return entry_id
    except LibraryProblem:
        raise
    except OSError as error:
        raise LibraryProblem(f"Cannot import PDF into library: {error}") from error
    finally:
        if staging_dir is not None and staging_dir.exists():
            try:
                shutil.rmtree(staging_dir)
            except OSError as error:
                raise LibraryProblem(f"Cannot clean up failed import: {error}") from error
        if not committed and final_created and final_dir is not None and final_dir.exists():
            try:
                shutil.rmtree(final_dir)
            except OSError as error:
                raise LibraryProblem(f"Cannot clean up failed import: {error}") from error
        if (
            not committed
            and cache_path is not None
            and not cache_preexisting
            and cache_path.exists()
        ):
            try:
                cache_path.unlink()
            except OSError as error:
                raise LibraryProblem(f"Cannot clean up failed import manifest: {error}") from error


def list_entries(home: str | Path | None = None) -> list[dict[str, Any]]:
    """Return library entries in index order."""
    root = resolve_home(home)
    return list(_read_index(root)["entries"])


def get_info(entry_id: str, home: str | Path | None = None) -> dict[str, Any]:
    """Return one entry and its verified, cached metadata manifest."""
    root = resolve_home(home)
    index = _read_index(root)
    entry = _find_entry(index, entry_id)
    if entry is None:
        raise SourceProblem(f"Library entry '{entry_id}' was not found")
    document = _read_copy(root, entry, entry["baseline_sha256"])
    manifest, _ = load_or_build_manifest(
        root,
        document["sha256"],
        document["data"],
    )
    return {"entry": entry, "manifest": manifest}


def get_status(home: str | Path | None = None) -> list[dict[str, str]]:
    """Record and return each origin's current state without changing its baseline."""
    root = resolve_home(home)
    index = _read_index(root)
    changed_index = False
    results = []
    for entry in index["entries"]:
        origin = Path(entry["origin_path"])
        try:
            current_data = origin.read_bytes()
        except FileNotFoundError:
            current_sha256 = None
            state = "missing"
        except OSError:
            state = "unreadable"
        else:
            current_sha256 = sha256_bytes(current_data)
            state = (
                "unchanged"
                if current_sha256 == entry["baseline_sha256"]
                else "changed"
            )
            if entry["last_seen_origin_sha256"] != current_sha256:
                entry["last_seen_origin_sha256"] = current_sha256
                changed_index = True
        if state != "unreadable" and entry["pending_change_state"] != state:
            entry["pending_change_state"] = state
            changed_index = True
        results.append(
            {"id": entry["id"], "status": state, "filename": entry["filename"]}
        )

    if changed_index:
        _write_index(root, index)
    return results


def remove_entry(entry_id: str, home: str | Path | None = None) -> None:
    """Remove an indexed entry and its library copy, never its origin or manifest."""
    root = resolve_home(home)
    index = _read_index(root)
    entry = _find_entry(index, entry_id)
    if entry is None:
        raise SourceProblem(f"Library entry '{entry_id}' was not found")

    directory = _entry_directory(root, entry_id)
    tombstone = None
    if directory.exists():
        tombstone = _files_directory(root) / f".remove-{entry_id}-{uuid.uuid4()}"
        try:
            os.replace(directory, tombstone)
        except OSError as error:
            raise LibraryProblem(f"Cannot remove library entry '{entry_id}': {error}") from error

    updated_index = {
        "index_version": INDEX_VERSION,
        "entries": [item for item in index["entries"] if item["id"] != entry_id],
    }
    try:
        _write_index(root, updated_index)
    except LibraryProblem:
        if tombstone is not None and tombstone.exists():
            os.replace(tombstone, directory)
        raise

    if tombstone is not None and tombstone.exists():
        try:
            shutil.rmtree(tombstone)
        except OSError as error:
            raise LibraryProblem(
                f"Entry was removed from the index but its copy could not be deleted: {error}"
            ) from error


def create_recipe(
    entry_id: str,
    recipe_path: str | Path,
    home: str | Path | None = None,
    images: bool = False,
) -> Path:
    """Create a library_source → extract_text → viewer recipe without overwriting."""
    root = resolve_home(home)
    index = _read_index(root)
    entry = _find_entry(index, entry_id)
    if entry is None:
        raise SourceProblem(f"Library entry '{entry_id}' was not found")

    recipe = Path(recipe_path).expanduser()
    data = {
        "format_version": 1,
        "nodes": [
            {
                "id": "source",
                "type": "library_source",
                "type_version": 1,
                "name": "Library source",
                "params": {
                    "entry_id": entry["id"],
                    "sha256": entry["baseline_sha256"],
                },
            },
            {
                "id": "extract",
                "type": "extract_text",
                "type_version": 1,
                "name": "Extract text",
                "params": {},
            },
            {
                "id": "viewer",
                "type": "viewer",
                "type_version": 1,
                "name": "Viewer",
                "params": {},
            },
        ],
        "links": [
            {
                "from": {"node": "source", "port": "document"},
                "to": {"node": "extract", "port": "document"},
            },
            {
                "from": {"node": "extract", "port": "text"},
                "to": {"node": "viewer", "port": "content"},
            },
        ],
    }
    if images:
        data["nodes"].extend(
            [
                {
                    "id": "extract_images",
                    "type": "extract_images",
                    "type_version": 1,
                    "name": "Extract images",
                    "params": {},
                },
                {
                    "id": "gallery",
                    "type": "gallery",
                    "type_version": 1,
                    "name": "Gallery",
                    "params": {},
                },
            ]
        )
        data["links"].extend(
            [
                {
                    "from": {"node": "source", "port": "document"},
                    "to": {"node": "extract_images", "port": "document"},
                },
                {
                    "from": {"node": "extract_images", "port": "images"},
                    "to": {"node": "gallery", "port": "images"},
                },
            ]
        )
    created = False
    try:
        with recipe.open("x", encoding="utf-8", newline="\n") as file:
            created = True
            json.dump(data, file, indent=2, ensure_ascii=False)
            file.write("\n")
    except FileExistsError as error:
        raise LibraryProblem(f"Refusing to overwrite recipe '{recipe}'") from error
    except (OSError, ValueError) as error:
        if created and recipe.exists():
            recipe.unlink()
        raise LibraryProblem(f"Cannot create recipe '{recipe}': {error}") from error
    return recipe
