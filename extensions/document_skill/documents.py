"""Reading a document: its text, and its structural sections.

Pure functions, no SyntH and no network. **Structural, not keyword-based**: sections are told by
the *shape* of the text (numbered headings, short standalone lines, page boundaries), never by a
language-specific word list, so it works in any language.

Failures are returned as an error text, never raised: the model reads them.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

#: A numbered heading: leading digits, optionally dotted (1, 1.2, 1.2.3), a separator, a title.
_NUMBERED_HEADING_RE = re.compile(r"^\s*\d{1,3}(?:\.\d{1,3}){0,2}\s*[.)\-\s]\s*\S")
#: A short standalone line that does not end with sentence punctuation reads as a heading.
_SHORT_LINE_MAX = 80
_SENTENCE_END = (".", "!", "?", ":", ";", ",")


def clamp(value: Any, default: int, *, low: int, high: int) -> int:
    """``value`` as an int within ``low``..``high``; ``default`` when it is not a number."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(low, min(high, parsed))


def _cut(content: str, max_chars: int) -> str:
    if len(content) > max_chars:
        return content[:max_chars] + "\n... (truncated)"
    return content


def extract_pdf(
    path: Path, *, max_chars: int, page_start: int, page_end: int
) -> tuple[str, str]:
    """``(text, error)`` of a PDF, with ``[Page N]`` markers. ``page_end`` 0 is the last page."""
    try:
        from pypdf import PdfReader
    except Exception as exc:  # noqa: BLE001 - the library is bundled; say so if it is not
        return "", f"pypdf unavailable: {exc}"
    chunks: list[str] = []
    try:
        with path.open("rb") as handle:
            reader = PdfReader(handle)
            total = len(reader.pages)
            start = max(1, page_start)
            end = min(total, page_end) if page_end else total
            for number in range(start, end + 1):
                text = str(reader.pages[number - 1].extract_text() or "").strip()
                if text:
                    chunks.append(f"[Page {number}]\n{text}")
    except Exception as exc:  # noqa: BLE001
        return "", f"pdf text extraction failed: {exc}"
    content = "\n\n".join(chunks)
    if not content.strip():
        return "", "pdf contains no extractable text"
    return _cut(content, max_chars), ""


def extract_docx(path: Path, *, max_chars: int) -> tuple[str, str]:
    """``(text, error)`` of a DOCX."""
    try:
        import docx
    except Exception as exc:  # noqa: BLE001
        return "", f"python-docx unavailable: {exc}"
    try:
        paragraphs = [
            p.text for p in docx.Document(str(path)).paragraphs if p.text.strip()
        ]
    except Exception as exc:  # noqa: BLE001
        return "", f"docx text extraction failed: {exc}"
    content = "\n".join(paragraphs)
    if not content.strip():
        return "", "docx contains no extractable text"
    return _cut(content, max_chars), ""


def extract(
    path: Path, *, max_chars: int, page_start: int = 1, page_end: int = 0
) -> tuple[str, str]:
    """``(text, error)`` of the document at ``path``, by its signature (PDF) or suffix (DOCX)."""
    try:
        with path.open("rb") as handle:
            head = handle.read(5)
    except OSError as exc:
        return "", f"cannot read file: {exc}"
    if head.startswith(b"%PDF-"):
        return extract_pdf(
            path, max_chars=max_chars, page_start=page_start, page_end=page_end
        )
    if path.suffix.lower() in (".docx", ".docm"):
        return extract_docx(path, max_chars=max_chars)
    return "", "unsupported document format (expected .pdf or .docx)"


def detect_sections(text: str, *, max_sections: int) -> list[dict[str, str]]:
    """Split extracted text into ``{title, text}`` sections, at most ``max_sections``.

    A numbered heading line starts a section; so does a short standalone line that does not end
    in sentence punctuation and is followed by a blank line. ``[Page N]`` markers stay in the
    body as anchors. What would be past the limit is folded into the last section, so no
    content is lost.
    """
    lines = text.splitlines()
    sections: list[dict[str, str]] = []
    title = ""
    body: list[str] = []

    def flush() -> None:
        nonlocal title, body
        if title or body:
            sections.append(
                {"title": title or "(untitled)", "text": "\n".join(body).strip()}
            )
        title, body = "", []

    for index, raw in enumerate(lines):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("[Page "):
            body.append(raw)
            continue
        numbered = bool(_NUMBERED_HEADING_RE.match(line))
        short = (
            len(line) <= _SHORT_LINE_MAX
            and not line.endswith(_SENTENCE_END)
            and len(line.split()) <= 12
        )
        next_blank = index + 1 >= len(lines) or not lines[index + 1].strip()
        if (numbered or (short and next_blank)) and len(sections) < max_sections:
            flush()
            title = line
        else:
            body.append(raw)
    flush()

    if len(sections) > max_sections:
        overflow = sections[max_sections:]
        last = sections[max_sections - 1]
        last["text"] = "\n\n".join(
            [last["text"]] + [s["text"] for s in overflow]
        ).strip()
        sections = sections[:max_sections]
    return sections
