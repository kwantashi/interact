"""Create metadata references for images embedded in a PDF."""

from typing import Any

from ..errors import SourceProblem
from ..pdf_images import image_pixel_size, page_images


def run(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Return ordered image references without decoding image pixels."""
    if document.get("kind") == "image_group":
        return list(document["images"])

    try:
        import pypdfium2 as pdfium
    except ImportError as error:
        raise SourceProblem("PDF processing is unavailable; install pypdfium2") from error

    pdf = None
    try:
        pdf = pdfium.PdfDocument(document["data"])
        images: list[dict[str, Any]] = []
        for page_index in range(len(pdf)):
            page = pdf[page_index]
            try:
                for image_index, image in enumerate(page_images(page, pdfium), start=1):
                    width, height = image_pixel_size(image)
                    images.append(
                        {
                            "source_sha256": document["sha256"],
                            "page_number": page_index + 1,
                            "index_on_page": image_index,
                            "pixel_size": {"width": width, "height": height},
                        }
                    )
            finally:
                page.close()
        return images
    except SourceProblem:
        raise
    except (pdfium.PdfiumError, ValueError) as error:
        message = str(error)
        if "password" in message.casefold():
            raise SourceProblem("The PDF is encrypted or requires a password") from error
        raise SourceProblem(f"Source is not a readable PDF: {message}") from error
    finally:
        if pdf is not None:
            pdf.close()
