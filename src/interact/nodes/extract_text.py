"""Extract text from each page of a PDF byte sequence."""

from typing import Any

from ..errors import SourceProblem


def _normalize_line_endings(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def run(document: dict[str, Any]) -> dict[str, Any]:
    """Return normalized page text and the one-based empty page numbers."""
    if document.get("kind") == "image_group":
        return {"text": "", "empty_pages": [], "has_text": False}

    try:
        import pypdfium2 as pdfium
    except ImportError as error:
        raise SourceProblem("PDF processing is unavailable; install pypdfium2") from error

    pdf = None
    try:
        pdf = pdfium.PdfDocument(document["data"])

        pages: list[str] = []
        empty_pages: list[int] = []
        for page_number in range(len(pdf)):
            page = pdf[page_number]
            text_page = None
            try:
                text_page = page.get_textpage()
                text = _normalize_line_endings(text_page.get_text_range()).strip("\n")
            finally:
                try:
                    if text_page is not None:
                        text_page.close()
                finally:
                    page.close()

            if text.strip():
                pages.append(text)
            else:
                pages.append("")
                empty_pages.append(page_number + 1)

        text = "\n".join(page for page in pages if page)
        return {
            "text": text,
            "empty_pages": empty_pages,
            "has_text": bool(text.strip()),
        }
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
