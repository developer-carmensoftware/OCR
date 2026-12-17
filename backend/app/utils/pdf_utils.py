"""
PDF utilities: page counting, page selection, and thumbnail generation.
Uses PyMuPDF (fitz).

Hardened against malicious PDFs: pixmap dimensions are clamped and pages per call are
capped, so a huge mediabox or thousands of pages cannot exhaust the worker. Callers
should also wrap the blocking render in an asyncio timeout.
"""

import asyncio
import functools

import fitz  # PyMuPDF

from app.exceptions import ExtractionError, PdfPasswordRequired

MAX_PAGES_PER_CALL = 5
# Upper bound for rasterisation: an enormous declared page size would make get_pixmap()
# allocate width*height*3 bytes.
MAX_PIXMAP_DIM = 5000  # px per side
# Thumbnails render every page; cap so a huge PDF cannot stall a worker.
MAX_THUMBNAIL_PAGES = 30
# Suggested ceiling for callers wrapping the blocking render in asyncio.wait_for.
PDF_RENDER_TIMEOUT_SECONDS = 30.0


def open_pdf(pdf_bytes: bytes, password: str | None = None) -> "fitz.Document":
    """Open a PDF, raising typed exceptions instead of leaking PyMuPDF errors.

    - Corrupted / unreadable bytes: ExtractionError (422).
    - Encrypted PDF without the correct password: PdfPasswordRequired (400). PyMuPDF
      authenticates an empty password on open, so owner-password-only PDFs read
      transparently; only a real user password prompts.

    The caller owns the returned document and must close() it.
    """
    # PyMuPDF does not validate the header when `filetype` is forced:
    # `fitz.open(stream=b"GIF89a...", filetype="pdf")` returns a one-page document and only
    # the later render says "is no PDF". `ensure_pdf_openable` stands between a disguised
    # attachment and `consume_document()`, so the header check has to be ours. `%PDF` may
    # legally sit behind a few bytes of preamble, hence the window.
    if b"%PDF" not in pdf_bytes[:1024]:
        raise ExtractionError("Unable to read PDF — the file may be corrupted.")
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise ExtractionError("Unable to read PDF — the file may be corrupted.") from exc
    if doc.needs_pass:
        if not doc.authenticate(password or ""):
            doc.close()
            raise PdfPasswordRequired()
    return doc


def get_pdf_page_count(pdf_bytes: bytes, password: str | None = None) -> int:
    """Return the number of pages in the PDF."""
    doc = open_pdf(pdf_bytes, password)
    try:
        return doc.page_count
    finally:
        doc.close()


def extract_pages_as_pdf(
    pdf_bytes: bytes,
    page_indices: list[int],
    password: str | None = None,
) -> bytes:
    """
    Build a new PDF containing only the given 0-based pages, preserving the
    source's native vector/text fidelity (NO rasterisation).

    The vision LLM gets a real PDF, as faithful as the original, instead of a rasterised
    PNG that degrades dense tables. Pages keep the requested order, de-duplicated,
    bounds-checked, capped at MAX_PAGES_PER_CALL. Encrypted PDFs are saved decrypted.

    Indices count from the end when negative, as Python's do: -1 is the last page.
    The KBANK settlement report puts its totals there and the caller (email ingest)
    has no page count to subtract from.
    """
    src = open_pdf(pdf_bytes, password)
    try:
        seen: set[int] = set()
        keep: list[int] = []
        for raw_idx in page_indices:
            idx = raw_idx + src.page_count if raw_idx < 0 else raw_idx
            if 0 <= idx < src.page_count and idx not in seen:
                seen.add(idx)
                keep.append(idx)
            if len(keep) >= MAX_PAGES_PER_CALL:
                break
        if not keep:
            keep = list(range(min(src.page_count, MAX_PAGES_PER_CALL)))
        src.select(keep)
        return src.tobytes(garbage=3, deflate=True)
    finally:
        src.close()


def normalize_pdf_for_llm(pdf_bytes: bytes, password: str | None = None) -> bytes:
    """Return PDF bytes safe to send to the vision LLM, decrypting only if needed.

    Gemini's PDF parser rejects encrypted documents with "The document has no pages."
    PyMuPDF clears ``is_encrypted`` *after* a successful ``authenticate()``, so we
    must sample the flag before authenticating. Unencrypted PDFs return the original
    object untouched to preserve the proven native-fidelity passthrough.
    """
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        if not doc.is_encrypted:  # ponytail: fast-path, no re-save needed
            return pdf_bytes
        if not doc.authenticate(password or ""):
            raise PdfPasswordRequired()
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()


def render_pdf_thumbnails(
    pdf_bytes: bytes,
    max_width: int = 300,
    password: str | None = None,
) -> list[bytes]:
    """
    Render pages of a PDF at low resolution for UI thumbnail display.
    Returns list of PNG bytes (one per page), capped at MAX_THUMBNAIL_PAGES.
    """
    max_width = max(1, min(max_width, MAX_PIXMAP_DIM))
    doc = open_pdf(pdf_bytes, password)
    try:
        thumbnails: list[bytes] = []
        for page in doc:
            if len(thumbnails) >= MAX_THUMBNAIL_PAGES:
                break
            # Fit max_width; guards zero-width pages.
            scale = max_width / max(1.0, page.rect.width)
            pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            thumbnails.append(pixmap.tobytes("png"))
        return thumbnails
    finally:
        doc.close()


async def ensure_pdf_openable(
    file_bytes: bytes, filename: str, password: str | None = None
) -> int | None:
    """For a PDF file, open it once off-thread so an encrypted/corrupt PDF raises
    PdfPasswordRequired / ExtractionError *before* the caller commits side effects
    (e.g. consuming a document credit). No-op for non-PDF files.

    Returns the page count (None for a non-PDF), so callers pricing per page (AP invoice)
    need not open the document twice."""
    if not filename.lower().endswith(".pdf"):
        return None
    return await asyncio.get_running_loop().run_in_executor(
        None, functools.partial(get_pdf_page_count, file_bytes, password)
    )
