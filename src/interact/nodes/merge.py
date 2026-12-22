"""Join text values from multiple upstream nodes."""


def run(texts: list[str], separator: str = "\n\n") -> str:
    """Join texts in the order received by the many input."""
    return separator.join(texts)
