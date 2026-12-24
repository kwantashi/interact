"""Errors surfaced by Interact execution."""


class InvalidGraphError(Exception):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("The graph is invalid")


class SourceProblem(Exception):
    """A source file could not be read or processed."""


class LibraryProblem(Exception):
    """The managed library, index, or manifest cache could not be used."""


class ExportProblem(Exception):
    """Requested output files could not be written safely."""


class ExportCancelled(Exception):
    """Image export was cancelled before its staged files were committed."""


class NoTextLayer(Exception):
    """The PDF contains no extractable text on any page."""


class NodeExecutionProblem(Exception):
    """A node could not execute because its runtime inputs were invalid."""
