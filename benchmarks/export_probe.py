"""Measure PNG compression levels for images exported from an Interact PDF."""

from __future__ import annotations

import argparse
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

from PIL import Image
import pypdfium2 as pdfium

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import interact.export as export
from interact.pdf_images import page_images

from bench import _generate_pdf


COMPRESSION_LEVELS = (1, 3, 6)
MIB = 1024 * 1024


def _render_export_image(image_object: Any) -> Image.Image:
    bitmap = image_object.get_bitmap(render=True)
    rendered_image = bitmap.to_pil()
    if not isinstance(rendered_image, Image.Image):
        raise TypeError("PDFium did not provide a Pillow image")
    try:
        image = rendered_image.copy()
    finally:
        rendered_image.close()

    try:
        transformed = export._transform_form_image(image_object, image)
        if transformed is not image:
            image.close()
            image = transformed
        if image.mode not in {"L", "LA", "P", "RGB", "RGBA"}:
            if "A" in image.getbands() or "transparency" in image.info:
                converted = image.convert("RGBA")
            else:
                converted = image.convert("RGB")
            image.close()
            image = converted
        return image
    except BaseException:
        image.close()
        raise


def _measure(pdf_path: Path) -> tuple[int, float, dict[int, tuple[float, int]]]:
    totals = {level: [0.0, 0] for level in COMPRESSION_LEVELS}
    image_count = 0
    render_seconds = 0.0
    document = pdfium.PdfDocument(pdf_path.read_bytes())
    try:
        for page_index in range(len(document)):
            page = document[page_index]
            try:
                for image_object in page_images(page, pdfium):
                    image_count += 1
                    render_started = time.perf_counter()
                    image = _render_export_image(image_object)
                    render_seconds += time.perf_counter() - render_started
                    try:
                        expected_size = image.size
                        expected_mode = image.mode
                        expected_pixels = image.tobytes()
                        for level in COMPRESSION_LEVELS:
                            buffer = BytesIO()
                            encode_started = time.perf_counter()
                            image.save(
                                buffer,
                                format="PNG",
                                compress_level=level,
                            )
                            totals[level][0] += time.perf_counter() - encode_started
                            encoded = buffer.getvalue()
                            totals[level][1] += len(encoded)
                            with Image.open(BytesIO(encoded)) as decoded:
                                decoded.load()
                                if (
                                    decoded.size != expected_size
                                    or decoded.mode != expected_mode
                                    or decoded.tobytes() != expected_pixels
                                ):
                                    raise RuntimeError(
                                        "PNG pixels differ at compression level "
                                        f"{level} for image {image_count}"
                                    )
                    finally:
                        image.close()
            finally:
                page.close()
    finally:
        document.close()
    return image_count, render_seconds, {
        level: (values[0], values[1])
        for level, values in totals.items()
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Measure PNG encoding levels for embedded PDF images."
    )
    parser.add_argument(
        "pdf",
        nargs="?",
        type=Path,
        help="PDF to probe; generate the standard benchmark PDF if omitted",
    )
    arguments = parser.parse_args()

    if arguments.pdf is not None:
        pdf_path = arguments.pdf.expanduser().resolve()
        if not pdf_path.is_file():
            parser.error(f"PDF does not exist or is not a file: {pdf_path}")
        image_count, render_seconds, totals = _measure(pdf_path)
        _print_results(image_count, render_seconds, totals)
    else:
        with tempfile.TemporaryDirectory(prefix="interact-export-probe-") as temp:
            work_dir = Path(temp)
            pdf_path = work_dir / "benchmark.pdf"
            _generate_pdf(pdf_path, work_dir)
            image_count, render_seconds, totals = _measure(pdf_path)
            _print_results(image_count, render_seconds, totals)
    return 0


def _print_results(
    image_count: int,
    render_seconds: float,
    totals: dict[int, tuple[float, int]],
) -> None:
    print(f"Image count: {image_count}")
    print(f"Total render/transform time: {render_seconds:.3f} s")
    for level in COMPRESSION_LEVELS:
        encode_seconds, output_bytes = totals[level]
        print(
            f"compress_level {level}: total encode time {encode_seconds:.3f} s; "
            f"total size {output_bytes / MIB:.3f} MiB"
        )
    print(
        "Current export.py setting: Pillow's default PNG compression "
        "(compress_level=6; no level is passed explicitly)."
    )


if __name__ == "__main__":
    raise SystemExit(main())
