"""Write deterministic text and image outputs from graph execution results."""

import math
import os
from pathlib import Path
import tempfile
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from threading import Event
from typing import Any

from . import cache
from .errors import ExportCancelled, ExportProblem
from .pdf_images import container_matrix, page_images, transform_bounds


def _planned_outputs(
    result: dict[str, Any],
    text_extension: str = ".txt",
) -> list[tuple[str, str, Any]]:
    outputs: list[tuple[str, str, Any]] = []
    for index, item in enumerate(result["viewer_items"], start=1):
        outputs.append(
            (f"viewer-{index:03}{text_extension}", "text", item["text"])
        )

    image_number = 0
    for gallery in result["galleries"]:
        for reference in gallery["images"]:
            image_number += 1
            outputs.append((f"image-{image_number:04}.png", "image", reference))
    return outputs


def _transform_form_image(image_object: Any, image: Any) -> Any:
    matrix = container_matrix(image_object)
    if all(
        math.isclose(value, expected, abs_tol=1e-12)
        for value, expected in zip(matrix, (1, 0, 0, 1, 0, 0))
    ):
        return image

    left, bottom, right, top = image_object.get_bounds()
    local_width = right - left
    local_height = top - bottom
    if local_width <= 0 or local_height <= 0:
        raise ExportProblem("PDF image has invalid bounds")

    page_left, page_bottom, page_right, page_top = transform_bounds(
        (left, bottom, right, top),
        matrix,
    )
    width, height = image.size
    density = max(width / local_width, height / local_height)
    natural_width = (page_right - page_left) * density
    natural_height = (page_top - page_bottom) * density
    if natural_width <= 0 or natural_height <= 0:
        raise ExportProblem("PDF form transform produces an empty image")
    scale = max(1.0, width / natural_width, height / natural_height)
    output_width = max(1, math.ceil(natural_width * scale))
    output_height = max(1, math.ceil(natural_height * scale))
    pixel_scale = density * scale

    a, b, c, d, e, f = matrix
    forward_a = pixel_scale * a * local_width / width
    forward_b = -pixel_scale * c * local_height / height
    forward_c = pixel_scale * (a * left + c * top + e - page_left)
    forward_d = -pixel_scale * b * local_width / width
    forward_e = pixel_scale * d * local_height / height
    forward_f = pixel_scale * (page_top - b * left - d * top - f)
    determinant = forward_a * forward_e - forward_b * forward_d
    if math.isclose(determinant, 0.0, abs_tol=1e-15):
        raise ExportProblem("PDF form transform is not invertible")

    inverse = (
        forward_e / determinant,
        -forward_b / determinant,
        (forward_b * forward_f - forward_e * forward_c) / determinant,
        -forward_d / determinant,
        forward_a / determinant,
        (forward_d * forward_c - forward_a * forward_f) / determinant,
    )
    from PIL import Image

    return image.transform(
        (output_width, output_height),
        Image.Transform.AFFINE,
        inverse,
        resample=Image.Resampling.NEAREST,
    )


def _render_pdf_image(
    reference: dict[str, Any],
    source_documents: dict[str, dict[str, Any]],
    opened_sources: dict[str, dict[str, Any]],
) -> Any:
    try:
        import pypdfium2 as pdfium
        from PIL import Image
    except ImportError as error:
        raise ExportProblem("Image export requires pypdfium2 and Pillow") from error

    source_hash = reference["source_sha256"]
    document = source_documents.get(source_hash)
    if document is None:
        raise ExportProblem(f"Missing source bytes for image hash {source_hash}")

    try:
        source = opened_sources.get(source_hash)
        if source is None:
            source = {"pdf": pdfium.PdfDocument(document["data"]), "pages": {}}
            opened_sources[source_hash] = source

        page_number = reference["page_number"]
        if page_number not in source["pages"]:
            page = source["pdf"][page_number - 1]
            source["pages"][page_number] = (
                page,
                list(page_images(page, pdfium)),
            )
        _, images = source["pages"][page_number]
        image_index = reference["index_on_page"] - 1
        if not 0 <= image_index < len(images):
            raise ExportProblem("Image reference no longer matches the source PDF")

        bitmap = images[image_index].get_bitmap(render=True)
        rendered_image = bitmap.to_pil()
        if not isinstance(rendered_image, Image.Image):
            raise TypeError("PDFium did not provide a Pillow image")
        try:
            image = rendered_image.copy()
        finally:
            rendered_image.close()
        try:
            transformed = _transform_form_image(images[image_index], image)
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
    except ExportProblem:
        raise
    except (
        pdfium.PdfiumError,
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        RuntimeError,
    ) as error:
        raise ExportProblem(f"Cannot export PDF image: {error}") from error


def _encode_staged_image(
    image: Any,
    destination: Path,
    cache_home: str | Path | None,
    cache_key: dict[str, Any] | None,
) -> None:
    try:
        image.save(destination, format="PNG")
        if cache_key is not None:
            cache.write_file(cache_home, "png", cache_key, destination)
    except (OSError, ValueError, KeyError, IndexError, TypeError, RuntimeError) as error:
        raise ExportProblem(f"Cannot export PDF image: {error}") from error
    finally:
        image.close()


def _check_image_worker(future: Future[None]) -> None:
    try:
        future.result()
    except ExportProblem:
        raise
    except Exception as error:
        raise ExportProblem(f"Cannot export PDF image: {error}") from error


def _export_pdf_images(
    image_jobs: list[tuple[dict[str, Any], Path, dict[str, Any] | None]],
    source_documents: dict[str, dict[str, Any]],
    opened_sources: dict[str, dict[str, Any]],
    cache_home: str | Path | None,
    cancel: Event | None,
) -> None:
    if not image_jobs:
        return

    worker_count = min(4, os.cpu_count() or 1)
    pending_limit = worker_count * 2
    pending: dict[Future[None], Path] = {}
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        try:
            for reference, destination, cache_key in image_jobs:
                if cancel is not None and cancel.is_set():
                    raise ExportCancelled()

                cached_image = (
                    cache.read(cache_home, "png", cache_key)
                    if cache_key is not None
                    else None
                )
                if cached_image is not None:
                    destination.write_bytes(cached_image)
                    continue

                if len(pending) >= pending_limit:
                    completed, _ = wait(
                        pending,
                        return_when=FIRST_COMPLETED,
                    )
                    for future in completed:
                        pending.pop(future)
                        _check_image_worker(future)

                if cancel is not None and cancel.is_set():
                    raise ExportCancelled()
                image = _render_pdf_image(
                    reference,
                    source_documents,
                    opened_sources,
                )
                try:
                    future = executor.submit(
                        _encode_staged_image,
                        image,
                        destination,
                        cache_home,
                        cache_key,
                    )
                except BaseException:
                    image.close()
                    raise
                pending[future] = destination

            for future, _ in list(pending.items()):
                _check_image_worker(future)
                pending.pop(future)
        except ExportCancelled:
            raise
        except BaseException:
            for future in pending:
                future.cancel()
            raise


def _close_pdf_sources(opened_sources: dict[str, dict[str, Any]]) -> None:
    import pypdfium2 as pdfium

    errors = []
    for source_hash, source in opened_sources.items():
        for page, _ in source["pages"].values():
            try:
                page.close()
            except (OSError, pdfium.PdfiumError, RuntimeError) as error:
                errors.append(f"{source_hash} page: {error}")
        try:
            source["pdf"].close()
        except (OSError, pdfium.PdfiumError, RuntimeError) as error:
            errors.append(f"{source_hash}: {error}")
    if errors:
        raise ExportProblem("Cannot close export PDF handle(s): " + "; ".join(errors))


def export_result(
    result: dict[str, Any],
    out_dir: str | Path,
    cache_home: str | Path | None = None,
    cancel: Event | None = None,
    text_extension: str = ".txt",
) -> list[Path]:
    """Stage and commit outputs, or cancel before committing any files."""
    if text_extension not in {".txt", ".md"}:
        raise ValueError("Text export extension must be '.txt' or '.md'.")
    directory = Path(out_dir).expanduser()
    try:
        if directory.exists() and not directory.is_dir():
            raise ExportProblem(f"Export destination is not a directory: {directory}")
        directory.mkdir(parents=True, exist_ok=True)
    except ExportProblem:
        raise
    except OSError as error:
        raise ExportProblem(f"Cannot create export directory '{directory}': {error}") from error

    planned = _planned_outputs(result, text_extension)
    targets = [directory / name for name, _, _ in planned]
    collisions = [path for path in targets if path.exists() or path.is_symlink()]
    if collisions:
        names = ", ".join(path.name for path in collisions)
        raise ExportProblem(f"Refusing to overwrite existing export file(s): {names}")

    opened_sources: dict[str, dict[str, Any]] = {}
    committed: list[Path] = []
    try:
        with tempfile.TemporaryDirectory(
            prefix=".interact-export-",
            dir=directory,
        ) as temporary_directory:
            staging = Path(temporary_directory)
            staged_files = []
            image_jobs = []
            try:
                for (name, kind, value), target in zip(planned, targets):
                    staged_file = staging / name
                    if kind == "text":
                        text = value if value.endswith("\n") else value + "\n"
                        staged_file.write_text(text, encoding="utf-8", newline="\n")
                    else:
                        cache_key = cache.png_key(value)
                        image_jobs.append((value, staged_file, cache_key))
                    staged_files.append((staged_file, target))
                _export_pdf_images(
                    image_jobs,
                    result["source_documents"],
                    opened_sources,
                    cache_home,
                    cancel,
                )
            finally:
                if opened_sources:
                    _close_pdf_sources(opened_sources)

            if cancel is not None and cancel.is_set():
                raise ExportCancelled()

            try:
                for staged_file, target in staged_files:
                    os.link(staged_file, target)
                    committed.append(target)
                    staged_file.unlink()
            except OSError as error:
                cleanup_errors = []
                for target in committed:
                    try:
                        target.unlink()
                    except FileNotFoundError:
                        continue
                    except OSError as cleanup_error:
                        cleanup_errors.append(f"{target.name}: {cleanup_error}")
                message = f"Cannot commit export files: {error}"
                if cleanup_errors:
                    message += "; rollback failed for " + ", ".join(cleanup_errors)
                raise ExportProblem(message) from error
    except ExportProblem:
        raise
    except OSError as error:
        raise ExportProblem(f"Cannot prepare export files: {error}") from error
    return targets
