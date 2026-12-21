"""Errors surfaced by Interact execution."""


class InvalidGraphError(Exception):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("The graph is invalid")


class SourceProblem(Exception):
    """A source file could not be read or processed."""


class NoTextLayer(Exception):
    """The PDF contains no extractable text on any page."""
