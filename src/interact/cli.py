"""Command-line entry point for Interact."""

import argparse
import json
import sys
from collections.abc import Sequence

from .format import load_graph
from .validate import validate_graph


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m interact")
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate_parser = subparsers.add_parser("validate", help="validate a recipe")
    validate_parser.add_argument("file")
    args = parser.parse_args(argv)

    try:
        graph = load_graph(args.file)
    except FileNotFoundError:
        print(f"File not found: {args.file}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as error:
        print(f"Invalid JSON in {args.file}: {error.msg}", file=sys.stderr)
        return 2
    except UnicodeDecodeError:
        print(f"Invalid JSON encoding in {args.file}: expected UTF-8", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"Cannot read {args.file}: {error}", file=sys.stderr)
        return 2

    errors = validate_graph(graph)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print("OK")
    return 0
