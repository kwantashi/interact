"""Command-line entry point for Interact."""

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from .engine import run_graph
from .errors import InvalidGraphError, NoTextLayer, SourceProblem
from .format import graph_to_data, load_graph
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


def _run(path: str, timing: bool) -> int:
    graph = _load_recipe(path)
    if graph is None:
        return 2
    errors = validate_graph(graph)
    if errors:
        _print_errors(errors)
        return 1
    for node in graph.nodes:
        if node.type == "pdf_source" and node.params.get("sha256") is None:
            print(
                f"Warning: node '{node.id}': source SHA-256 is not pinned; "
                "use 'python -m interact pin' to pin it",
                file=sys.stderr,
            )
    try:
        result = run_graph(graph, path)
    except InvalidGraphError as error:
        _print_errors(error.errors)
        return 1
    except SourceProblem as error:
        print(str(error), file=sys.stderr)
        return 3
    except NoTextLayer as error:
        print(str(error), file=sys.stderr)
        return 4

    for warning in result["warnings"]:
        print(f"Warning: {warning}", file=sys.stderr)
    if timing:
        for node_id, elapsed_ms in result["timings_ms"]:
            print(f"{node_id}: {elapsed_ms:.3f} ms", file=sys.stderr)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    for text in result["viewer_texts"]:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")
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
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate_parser = subparsers.add_parser("validate", help="validate a recipe")
    validate_parser.add_argument("file")
    run_parser = subparsers.add_parser("run", help="run a recipe")
    run_parser.add_argument("file")
    run_parser.add_argument("--timing", action="store_true")
    pin_parser = subparsers.add_parser("pin", help="pin source SHA-256 values")
    pin_parser.add_argument("file")
    args = parser.parse_args(argv)

    if args.command == "run":
        return _run(args.file, args.timing)
    if args.command == "pin":
        return _pin(args.file)

    graph = _load_recipe(args.file)
    if graph is None:
        return 2
    errors = validate_graph(graph, DEFAULT_REGISTRY)
    if errors:
        _print_errors(errors)
        return 1
    print("OK")
    return 0
