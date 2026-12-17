"""Parse/validate the `selected_pages` form field shared by OCR + AP extract.

A JSON-encoded list of 0-based page indices (form data cannot carry a list), validated
strictly so malformed input fails fast instead of being coerced (e.g. `int(0.9) -> 0`).
"""

import json

# Cap on pages per vision call (pdf_utils.MAX_PAGES_PER_CALL); the service truncates to
# the same bound, so reject anything over it with a 400 instead of losing pages silently.
from app.utils.pdf_utils import MAX_PAGES_PER_CALL as MAX_SELECTED_PAGES

__all__ = ["MAX_SELECTED_PAGES", "billable_pages", "parse_selected_pages"]


def parse_selected_pages(raw: str | None) -> list[int] | None:
    """Return validated 0-based page indices, or None when nothing is selected.

    Raises ValueError (caller maps to HTTP 400) on any malformed payload:
    non-JSON, not a list, non-integer/negative entries, or more than the cap.
    """
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError("selected_pages must be a JSON array of integers") from exc

    if not isinstance(parsed, list):
        raise ValueError("selected_pages must be a JSON array of integers")
    if not parsed:
        return None

    pages: list[int] = []
    for p in parsed:
        # Only genuine ints (bool is an int subclass).
        if not isinstance(p, int) or isinstance(p, bool):
            raise ValueError("selected_pages entries must be integers")
        if p < 0:
            raise ValueError("selected_pages entries must be non-negative")
        pages.append(p)

    deduped = list(dict.fromkeys(pages))

    if len(deduped) > MAX_SELECTED_PAGES:
        raise ValueError(f"selected_pages cannot exceed {MAX_SELECTED_PAGES} pages")
    return deduped


def billable_pages(page_count: int | None, selected: list[int] | None) -> int:
    """How many document credits an extraction costs — one per page actually sent
    to the vision LLM. `page_count` is None for a non-PDF (a single image = 1 page).

    Mirrors the page resolution in `extract_ap_invoice_data()` (an explicit selection,
    else the whole PDF truncated to MAX_SELECTED_PAGES); the two must move together.

    Floor of 1: when every selected index is out of range the service raises and the
    router refunds what it charged, so a 0 charge would hand out a free credit.
    """
    if page_count is None:
        return 1
    if selected:
        in_range = sum(1 for p in selected if p < page_count)
        return max(1, min(in_range, MAX_SELECTED_PAGES))
    return max(1, min(page_count, MAX_SELECTED_PAGES))
