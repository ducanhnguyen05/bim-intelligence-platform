"""Child process of a document extraction: reads one PDF with pypdf and writes its pages as JSON lines to stdout.

Run by documents/extraction.py as `python -I -B pdf_child.py <pdf> <max pages> <max chars per page> <max chars>`, with a
minimal environment (no Django settings, no database credentials, no secrets) and resource limits set before it starts
(address space, CPU time, no file writes, few open files). It imports nothing of the application. It never executes
anything from the PDF: pypdf only parses it, and only text, page labels and whether a page uses images are read.

The parent does not trust this output either: it re-checks every limit and the order of the pages.

Output, one JSON object per line:
  {"t": "head", "pages": n}
  {"t": "page", "n": 1, "label": "i", "text": "...", "images": false}   (n = 1..pages, in order)
  {"t": "end"}
or, at any point, a last line {"t": "error", "code": "...", "page": n?} and exit status 0.
Codes: encrypted, limit_pages, limit_page_text, limit_total_text (unsupported); invalid_pdf, no_pages (failed).
"""

import json
import sys

MAX_XOBJECTS = 500


def emit(obj) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=True) + "\n")


def has_images(page) -> bool:
    """Whether the page draws image XObjects (cheap: the resources are inspected, no image is decoded)."""
    try:
        resources = page.get("/Resources")
        resources = resources.get_object() if resources is not None else None
        xobjects = resources.get("/XObject") if resources is not None else None
        if xobjects is None:
            return False
        xobjects = xobjects.get_object()
        for i, key in enumerate(xobjects):
            if i >= MAX_XOBJECTS:
                return True
            if xobjects[key].get_object().get("/Subtype") == "/Image":
                return True
    except Exception:  # noqa: BLE001 - a broken resource dictionary only means "unknown"
        return False
    return False


def main(argv) -> int:
    path, max_pages, max_page_chars, max_total_chars = argv[1], int(argv[2]), int(argv[3]), int(argv[4])
    from pypdf import PdfReader

    try:
        reader = PdfReader(path, strict=False)
        if reader.is_encrypted:
            emit({"t": "error", "code": "encrypted"})  # refused even with an owner password only (CP3-D2)
            return 0
        n = len(reader.pages)
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - whatever pypdf raises for a malformed file
        emit({"t": "error", "code": "invalid_pdf"})
        return 0
    if n == 0:
        emit({"t": "error", "code": "no_pages"})
        return 0
    if n > max_pages:
        emit({"t": "error", "code": "limit_pages"})
        return 0
    try:
        labels = list(reader.page_labels)
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - labels are optional
        labels = []
    if len(labels) != n:
        labels = [""] * n
    emit({"t": "head", "pages": n})
    total = 0
    for i in range(n):
        try:
            page = reader.pages[i]
            text = page.extract_text() or ""
            images = has_images(page)
        except MemoryError:
            raise
        except Exception:  # noqa: BLE001 - one unreadable page is recorded as a page without text
            text, images = "", True
        if len(text) > max_page_chars:
            emit({"t": "error", "code": "limit_page_text", "page": i + 1})
            return 0
        total += len(text)
        if total > max_total_chars:
            emit({"t": "error", "code": "limit_total_text", "page": i + 1})
            return 0
        emit({"t": "page", "n": i + 1, "label": str(labels[i])[:64], "text": text, "images": images})
    emit({"t": "end"})
    return 0


if __name__ == "__main__":
    try:
        status = main(sys.argv)
        sys.stdout.flush()
    except MemoryError:
        import os

        os._exit(75)  # the address-space limit: the parent records memory_limit
    sys.exit(status)
