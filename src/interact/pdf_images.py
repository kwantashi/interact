"""Shared PDFium image enumeration and metadata helpers."""

import math
from collections.abc import Iterable
from typing import Any


def page_images(page: Any, pdfium: Any) -> Iterable[Any]:
    """Return page images in PDFium object order, including nested form images."""
    return page.get_objects(
        filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE],
        max_depth=64,
    )


def _apply_matrix(
    matrix: tuple[float, float, float, float, float, float],
    x: float,
    y: float,
) -> tuple[float, float]:
    a, b, c, d, e, f = matrix
    return a * x + c * y + e, b * x + d * y + f


def _compose_matrices(
    outer: tuple[float, float, float, float, float, float],
    inner: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    a1, b1, c1, d1, e1, f1 = outer
    a2, b2, c2, d2, e2, f2 = inner
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def container_matrix(
    image: Any,
) -> tuple[float, float, float, float, float, float]:
    """Compose the containing form transforms from the image to its page."""
    matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    container = image.container
    while container is not None:
        parent = container.get_matrix()
        matrix = _compose_matrices(
            (parent.a, parent.b, parent.c, parent.d, parent.e, parent.f),
            matrix,
        )
        container = container.container
    return matrix


def transform_bounds(
    bounds: tuple[float, float, float, float],
    matrix: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float]:
    left, bottom, right, top = bounds
    points = [
        (left, bottom),
        (left, top),
        (right, bottom),
        (right, top),
    ]
    points = [_apply_matrix(matrix, x, y) for x, y in points]
    bounds = (
        min(x for x, _ in points),
        min(y for _, y in points),
        max(x for x, _ in points),
        max(y for _, y in points),
    )
    if not all(math.isfinite(value) for value in bounds):
        raise ValueError("PDF image has non-finite bounds")
    return bounds


def image_bounds(image: Any) -> tuple[float, float, float, float]:
    return transform_bounds(image.get_bounds(), container_matrix(image))


def image_pixel_size(image: Any) -> tuple[int, int]:
    width, height = image.get_px_size()
    return int(width), int(height)
