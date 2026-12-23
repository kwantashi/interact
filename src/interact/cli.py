"""Command-line entry point for Interact."""

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import cache
from .engine import run_graph
from .errors import ExportProblem, InvalidGraphError, LibraryProblem, SourceProblem
from .format import graph_to_data, load_graph
from . import library
from .model import Graph
from .nodes import pdf_source
from .registry import DEFAULT_REGISTRY
from .validate import validate_graph


def _load_recipe(path: str) -> Graph | None:
    try:
        return load_graph(path)
    except FileNotFoundError:
        print(f"File not found: {path}", file=sys.stderr)
    except json.JSONDecodeError as error:
        print(f"Invalid JSON in {path}: {error.msg}", file=sys.stderr)
    except UnicodeDecodeError:
        print(f"Invalid JSON encoding in {path}: expected UTF-8", file=sys.stderr)
    except (OSError, RecursionError, ValueError) as error:
        print(f"Cannot read recipe {path}: {error}", file=sys.stderr)
    return None


def _print_errors(errors: list[str]) -> None:
    for error in errors:
        print(error, file=sys.stderr)


def _save_atomically(graph: Graph, path: str | Path) -> None:
    recipe_path = Path(path).resolve()
    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{recipe_path.name}.",
        suffix=".tmp",
        dir=recipe_path.parent,
    )
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8", newline="\n") as file:
            json.dump(graph_to_data(graph), file, indent=2, ensure_ascii=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary_name, recipe_path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def _load_validated_graph(path: str) -> tuple[Graph | None, int]:
    graph = _load_recipe(path)
    if graph is None:
        return None, 2
    errors = validate_graph(graph)
    if errors:
        _print_errors(errors)
        return None, 1
    return graph, 0


def _node_failure_exit_code(failures: list[dict[str, str]]) -> int:
    for failure in failures:
        if failure["kind"] == "SourceProblem":
            return 3
        if failure["kind"] == "LibraryProblem":
            return 5
        if failure["kind"] == "NoTextLayer":
            return 4
        if failure["kind"] == "NodeExecutionProblem":
            return 7
    return 0


def _display_run_diagnostics(result: dict[str, Any], timing: bool) -> int:
    for failure in result["failures"]:
        print(
            f"node '{failure['node_id']}': {failure['message']}",
            file=sys.stderr,
        )
    for warning in result["warnings"]:
        print(f"Warning: {warning}", file=sys.stderr)
    if timing:
        for node_id, elapsed_ms in result["timings_ms"]:
            print(f"{node_id}: {elapsed_ms:.3f} ms", file=sys.stderr)
    return _node_failure_exit_code(result["failures"])


def _display_run_result(result: dict[str, Any], timing: bool) -> int:
    exit_code = _display_run_diagnostics(result, timing)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    for text in result["viewer_texts"]:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")
    for gallery in result["galleries"]:
        images = gallery["images"]
        print(f"Gallery '{gallery['node_id']}': {len(images)} image(s)")
        for image in images:
            size = image["pixel_size"]
            print(
                f"  page {image['page_number']}, image {image['index_on_page']}: "
                f"{size['width']}x{size['height']} pixels"
            )
    return exit_code


def _warn_unpinned_sources(graph: Graph) -> None:
    for node in graph.nodes:
        if node.type == "pdf_source" and node.params.get("sha256") is None:
            print(
                f"Warning: node '{node.id}': source SHA-256 is not pinned; "
                "use 'python -m interact pin' to pin it",
                file=sys.stderr,
            )


def _run(path: str, timing: bool, home: str | None) -> int:
    graph, load_code = _load_validated_graph(path)
    if graph is None:
        return load_code
    _warn_unpinned_sources(graph)
    try:
        result = run_graph(graph, path, library_home=home)
    except InvalidGraphError as error:
        _print_errors(error.errors)
        return 1
    except LibraryProblem as error:
        print(str(error), file=sys.stderr)
        return 5
    except SourceProblem as error:
        print(str(error), file=sys.stderr)
        return 3
    return _display_run_result(result, timing)


def _export(path: str, out_dir: str, home: str | None) -> int:
    graph, load_code = _load_validated_graph(path)
    if graph is None:
        return load_code
    _warn_unpinned_sources(graph)
    try:
        result = run_graph(graph, path, library_home=home)
    except InvalidGraphError as error:
        _print_errors(error.errors)
        return 1
    except LibraryProblem as error:
        print(str(error), file=sys.stderr)
        return 5
    except SourceProblem as error:
        print(str(error), file=sys.stderr)
        return 3

    from .export import export_result

    try:
        outputs = export_result(result, out_dir, cache_home=home)
    except ExportProblem as error:
        print(str(error), file=sys.stderr)
        return 6
    print(f"Exported {len(outputs)} file(s) to {out_dir}")
    return _display_run_diagnostics(result, False)


def _run_library_command(args: argparse.Namespace, home: str | None) -> int:
    try:
        if args.command == "import":
            print(library.import_pdf(args.pdf, home))
        elif args.command == "list":
            entries = library.list_entries(home)
            if entries:
                print(json.dumps(entries, indent=2, ensure_ascii=False))
            else:
                print("No library entries")
        elif args.command == "info":
            info = library.get_info(args.entry_id, home)
            print(json.dumps(info, indent=2, ensure_ascii=False))
        elif args.command == "status":
            statuses = library.get_status(home)
            if statuses:
                for entry in statuses:
                    print(
                        f"{entry['id']}\t{entry['status']}\t{entry['filename']}"
                    )
            else:
                print("No library entries")
        elif args.command == "remove":
            library.remove_entry(args.entry_id, home)
            print(f"Removed {args.entry_id}")
        else:
            recipe = library.create_recipe(
                args.entry_id,
                args.recipe,
                home,
                images=args.images,
            )
            print(recipe)
    except SourceProblem as error:
        print(str(error), file=sys.stderr)
        return 3
    except LibraryProblem as error:
        print(str(error), file=sys.stderr)
        return 5
    return 0


def _pin(path: str) -> int:
    graph = _load_recipe(path)
    if graph is None:
        return 2
    errors = validate_graph(graph)
    if errors:
        _print_errors(errors)
        return 1

    sources = [node for node in graph.nodes if node.type == "pdf_source"]
    if not sources:
        print("Recipe has no pdf_source nodes to pin", file=sys.stderr)
        return 3

    try:
        digests = [
            pdf_source.read_source(node.params, Path(path).resolve().parent)["sha256"]
            for node in sources
        ]
    except SourceProblem as error:
        print(str(error), file=sys.stderr)
        return 3

    for node, digest in zip(sources, digests):
        node.params["sha256"] = digest
    try:
        _save_atomically(graph, path)
    except (OSError, ValueError, RecursionError) as error:
        print(f"Cannot update recipe {path}: {error}", file=sys.stderr)
        return 2
    print(f"Pinned {len(sources)} PDF source(s) in {path}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m interact")
    parser.add_argument("--home", dest="global_home")
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate_parser = subparsers.add_parser("validate", help="validate a recipe")
    validate_parser.add_argument("file")
    validate_parser.add_argument("--home", dest="command_home")
    run_parser = subparsers.add_parser("run", help="run a recipe")
    run_parser.add_argument("file")
    run_parser.add_argument("--timing", action="store_true")
    run_parser.add_argument("--home", dest="command_home")
    export_parser = subparsers.add_parser("export", help="export recipe outputs")
    export_parser.add_argument("file")
    export_parser.add_argument("--out", required=True)
    export_parser.add_argument("--home", dest="command_home")
    pin_parser = subparsers.add_parser("pin", help="pin source SHA-256 values")
    pin_parser.add_argument("file")
    pin_parser.add_argument("--home", dest="command_home")
    import_parser = subparsers.add_parser("import", help="import a PDF into the library")
    import_parser.add_argument("pdf")
    import_parser.add_argument("--home", dest="command_home")
    list_parser = subparsers.add_parser("list", help="list library entries")
    list_parser.add_argument("--home", dest="command_home")
    info_parser = subparsers.add_parser("info", help="show entry and manifest")
    info_parser.add_argument("entry_id")
    info_parser.add_argument("--home", dest="command_home")
    status_parser = subparsers.add_parser("status", help="check origin file status")
    status_parser.add_argument("--home", dest="command_home")
    remove_parser = subparsers.add_parser("remove", help="remove a library entry")
    remove_parser.add_argument("entry_id")
    remove_parser.add_argument("--home", dest="command_home")
    new_parser = subparsers.add_parser("new", help="create a library recipe")
    new_parser.add_argument("entry_id")
    new_parser.add_argument("recipe")
    new_parser.add_argument("--images", action="store_true")
    new_parser.add_argument("--home", dest="command_home")
    cache_parser = subparsers.add_parser("cache", help="inspect or clear the cache")
    cache_subparsers = cache_parser.add_subparsers(
        dest="cache_command",
        required=True,
    )
    cache_status_parser = cache_subparsers.add_parser("status", help="show cache usage")
    cache_status_parser.add_argument("--home", dest="command_home")
    cache_clear_parser = cache_subparsers.add_parser("clear", help="remove cache files")
    cache_clear_parser.add_argument("--home", dest="command_home")
    args = parser.parse_args(argv)
    home = args.command_home if args.command_home is not None else args.global_home

    try:
        cache.max_size_mb()
    except ValueError as error:
        parser.error(str(error))

    if args.command == "cache":
        try:
            if args.cache_command == "status":
                usage = cache.status(home)
                print(f"Cache entries: {usage['entries']}")
                print(
                    f"Cache size: {usage['size_bytes']} bytes "
                    f"({usage['size_bytes'] / (1024 * 1024):.2f} MiB)"
                )
                print(f"Cache cap: {usage['cap_mb']} MB")
            else:
                entries, size_bytes = cache.clear(home)
                print(f"Cleared cache ({entries} entries, {size_bytes} bytes)")
        except (OSError, ValueError, LibraryProblem) as error:
            print(f"Cannot access cache: {error}", file=sys.stderr)
            return 1
        return 0

    try:
        if args.command == "run":
            return _run(args.file, args.timing, home)
        if args.command == "export":
            return _export(args.file, args.out, home)
        if args.command == "pin":
            return _pin(args.file)
        if args.command in {"import", "list", "info", "status", "remove", "new"}:
            return _run_library_command(args, home)

        graph = _load_recipe(args.file)
        if graph is None:
            return 2
        errors = validate_graph(graph, DEFAULT_REGISTRY)
        if errors:
            _print_errors(errors)
            return 1
        print("OK")
        return 0
    finally:
        cache.enforce_limit(home)
