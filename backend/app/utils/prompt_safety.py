"""Sanitize untrusted text before it is interpolated into an LLM prompt.

OCR'd text and vendor history from Carmen are attacker-influenceable: a crafted value
with newlines or instruction-like phrasing can break out of its data line and steer the
model. Prompts cannot be made injection-proof, so we flatten the text to one line, drop
control characters, neutralise the quote/arrow delimiters our prompt lines use, and cap
the length.
"""

import re

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_WS = re.compile(r"\s+")

# Default length cap: generous for a line-item description, finite for a prompt.
_DEFAULT_MAX = 500


def sanitize_prompt_text(text: object, max_len: int = _DEFAULT_MAX) -> str:
    """Flatten/escape untrusted text for safe interpolation into a prompt line."""
    if text is None:
        return ""
    s = str(text)
    # One line, so the value cannot inject new prompt directives.
    s = _CONTROL_CHARS.sub(" ", s)
    s = _WS.sub(" ", s).strip()
    s = s.replace('"', "'").replace("→", "->").replace("`", "'")
    if len(s) > max_len:
        s = s[:max_len] + "…"
    return s
