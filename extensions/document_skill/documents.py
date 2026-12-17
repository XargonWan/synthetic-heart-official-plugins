"""Reading a document: its text, and its structural sections.

Pure functions, no SyntH and no network. **Structural, not keyword-based**: sections are told by
the *shape* of the text (numbered headings, short standalone lines, page boundaries), never by a
language-specific word list, so it works in any language.

Failures are returned as an error text, never raised: the model reads them.
"""

from __future__ import annotations

import hashlib
import re
import threading
from pathlib import Path
from typing import Any

import formats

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


#: Enough to hold any text the readers gather; the window below does the cutting.
WHOLE_TEXT = 50_000_000
_CACHE_LIMIT_CHARS = 8_000_000
_cache_lock = threading.Lock()
_cache: dict[tuple[str, int, int], str] = {}


def _digest(path: Path) -> str:
    """What the file *is*: the Core hands each call a fresh copy, so its name says nothing."""
    hasher = hashlib.blake2b(digest_size=16)
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(block)
    return hasher.hexdigest()


def whole_text(
    path: Path, *, page_start: int = 1, page_end: int = 0, markers: bool = True
) -> tuple[str, str]:
    """``(text, error)``: all of the document's text, kept for the next call.

    Reading a book part after part would otherwise read the whole file again for every part.
    One entry is kept (the last document read), and only when it is of a reasonable size.
    """
    try:
        key = (_digest(path), page_start, page_end)
    except OSError as exc:
        return "", f"cannot read file: {exc}"
    with _cache_lock:
        if key in _cache:
            return _cache[key], ""
    text, failure = extract(
        path,
        max_chars=WHOLE_TEXT,
        page_start=page_start,
        page_end=page_end,
        markers=markers,
    )
    if not failure and len(text) <= _CACHE_LIMIT_CHARS:
        with _cache_lock:
            _cache.clear()
            _cache[key] = text
    return text, failure


def window(text: str, offset: int, max_chars: int) -> dict[str, Any]:
    """One part of ``text``: from ``offset``, at most ``max_chars``, cut where a paragraph, a
    line or a sentence ends when one is near the end of the part (the last fifth).

    ``next_offset`` is where the following part starts, ``None`` when this is the last one;
    ``parts_left`` counts the parts still to read at this size, so whoever reads knows how
    long the rest will take.
    """
    total = len(text)
    start = min(max(0, offset), total)
    end = min(total, start + max_chars)
    if end < total:
        floor = start + (max_chars * 4) // 5
        for separator in ("\n\n", "\n", ". "):
            found = text.rfind(separator, floor, end)
            if found != -1:
                end = found + len(separator)
                break
    left = total - end
    return {
        "content": text[start:end],
        "offset": start,
        "next_offset": end if end < total else None,
        "total_chars": total,
        "total_parts": -(-total // max_chars) if total else 0,
        "parts_left": -(-left // max_chars) if left > 0 else 0,
    }


def extract_pdf(
    path: Path,
    *,
    max_chars: int,
    page_start: int,
    page_end: int,
    markers: bool = True,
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
                    chunks.append(f"[Page {number}]\n{text}" if markers else text)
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
    path: Path,
    *,
    max_chars: int,
    page_start: int = 1,
    page_end: int = 0,
    markers: bool = True,
) -> tuple[str, str]:
    """``(text, error)`` of the document at ``path``, by its signature (PDF) or suffix."""
    try:
        with path.open("rb") as handle:
            head = handle.read(5)
    except OSError as exc:
        return "", f"cannot read file: {exc}"
    if head.startswith(b"%PDF-"):
        return extract_pdf(
            path,
            max_chars=max_chars,
            page_start=page_start,
            page_end=page_end,
            markers=markers,
        )
    suffix = path.suffix.lower()
    if suffix in (".docx", ".docm"):
        return extract_docx(path, max_chars=max_chars)
    reader = formats.READERS.get(suffix)
    if reader is not None:
        text, failure = reader(path)
        return (_cut(text, max_chars), "") if not failure else ("", failure)
    return "", f"unsupported document format (expected {formats.SUPPORTED})"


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


# -- the PDF's own outline, and parts of a size a voice can take -----------------------------


def pdf_pages(path: Path) -> tuple[list[str], list[dict[str, Any]], str]:
    """``(page texts, outline, error)`` of a PDF. The outline is ``[{"title", "page"}]`` from the
    bookmark tree, pages 0-based, as the file says it (never read from the text)."""
    try:
        from pypdf import PdfReader
    except Exception as exc:  # noqa: BLE001
        return [], [], f"pypdf unavailable: {exc}"
    try:
        with path.open("rb") as handle:
            reader = PdfReader(handle)
            pages: list[str] = []
            for page in reader.pages:
                try:
                    pages.append(str(page.extract_text() or "").strip())
                except Exception:  # noqa: BLE001 - one bad page is an empty page
                    pages.append("")
            outline = _read_outline(reader)
    except Exception as exc:  # noqa: BLE001
        return [], [], f"pdf text extraction failed: {exc}"
    if not any(pages):
        return [], [], "pdf contains no extractable text"
    return pages, outline, ""


def _read_outline(reader: Any) -> list[dict[str, Any]]:
    try:
        raw = list(reader.outline or [])
    except Exception:  # noqa: BLE001
        return []
    outline: list[dict[str, Any]] = []
    for entry in raw:
        if isinstance(entry, list):  # a nested level: the top level is the chapters
            continue
        title = str(getattr(entry, "title", "") or "").strip()
        try:
            number = int(reader.get_destination_page_number(entry))
        except Exception:  # noqa: BLE001
            continue
        if number >= 0:
            outline.append({"title": title, "page": number})
    return outline


def outline_sections(
    pages: list[str], outline: list[dict[str, Any]], *, max_sections: int
) -> list[dict[str, Any]]:
    """Sections from the outline: each entry owns the pages up to the next one, and the pages
    before the first entry are an introduction. Empty when no entry points into the document.
    What would be past ``max_sections`` is folded into the last one."""
    starts: list[tuple[int, str]] = []
    for entry in sorted(
        (e for e in outline if 0 <= int(e["page"]) < len(pages)),
        key=lambda e: int(e["page"]),
    ):
        if starts and starts[-1][0] == int(entry["page"]):
            continue
        starts.append(
            (int(entry["page"]), str(entry["title"]) or f"({len(starts) + 1})")
        )
    if not starts:
        return []
    if starts[0][0] > 0:
        starts.insert(0, (0, "(introduction)"))
    sections: list[dict[str, Any]] = []
    for index, (first, title) in enumerate(starts):
        end = starts[index + 1][0] if index + 1 < len(starts) else len(pages)
        text = "\n\n".join(p for p in pages[first:end] if p)
        if text:
            sections.append(
                {
                    "title": title,
                    "text": text,
                    "first_page": first + 1,
                    "last_page": end,
                }
            )
    if len(sections) > max_sections:
        last = sections[max_sections - 1]
        rest = sections[max_sections:]
        last["text"] = "\n\n".join([last["text"]] + [s["text"] for s in rest])
        last["last_page"] = rest[-1]["last_page"]
        sections = sections[:max_sections]
    return sections


def chunk_text(text: str, limit: int) -> list[str]:
    """Cut ``text`` into pieces of at most ``limit`` characters, at a paragraph, a sentence or a
    space where it can, at the limit where it cannot. Never an empty piece."""
    text = text.strip()
    if not text:
        return []
    pieces: list[str] = []
    while len(text) > limit:
        window = text[:limit]
        cut = limit
        for separator in ("\n\n", "\n", ". ", "! ", "? ", " "):
            found = window.rfind(separator)
            if found > 0:
                cut = found + len(separator)
                break
        piece = text[:cut].strip()
        if piece:
            pieces.append(piece)
        text = text[cut:].strip()
    if text:
        pieces.append(text)
    return pieces


def split_long(sections: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Every section longer than ``limit`` becomes parts ``Title (part 2/3)``, each within it."""
    result: list[dict[str, Any]] = []
    for section in sections:
        pieces = chunk_text(str(section["text"]), limit)
        if len(pieces) <= 1:
            result.append(section)
            continue
        for number, piece in enumerate(pieces, start=1):
            part = dict(section)
            part["title"] = f"{section['title']} (part {number}/{len(pieces)})"
            part["text"] = piece
            result.append(part)
    return result


def sections_of(
    path: Path, *, split: str, max_sections: int, max_chars: int, markers: bool
) -> tuple[list[dict[str, Any]], str, str]:
    """``(sections, how, error)``: ``how`` is ``outline`` (the PDF's bookmarks) or ``shape`` (the
    text's own headings). ``split`` is ``auto`` (the bookmarks when there are any), ``outline``
    or ``shape``; a PDF without usable bookmarks falls back to ``shape``."""
    try:
        with path.open("rb") as handle:
            is_pdf = handle.read(5).startswith(b"%PDF-")
    except OSError as exc:
        return [], "", f"cannot read file: {exc}"
    if is_pdf and split in ("auto", "outline"):
        pages, outline, failure = pdf_pages(path)
        if failure:
            return [], "", failure
        sections = outline_sections(pages, outline, max_sections=max_sections)
        if sections:
            return _within(sections, max_chars), "outline", ""
    content, failure = extract(path, max_chars=max_chars, markers=markers)
    if failure:
        return [], "", failure
    return detect_sections(content, max_sections=max_sections), "shape", ""


def _within(sections: list[dict[str, Any]], max_chars: int) -> list[dict[str, Any]]:
    """The sections, cut after ``max_chars`` of text in all (the last one says it was cut)."""
    left = max_chars
    kept: list[dict[str, Any]] = []
    for section in sections:
        if left <= 0:
            break
        if len(section["text"]) > left:
            section = dict(section)
            section["text"] = section["text"][:left] + "\n... (truncated)"
        left -= len(section["text"])
        kept.append(section)
    return kept


def plan_stretch(
    parts: list[tuple[str, str, int]],
    *,
    continuous: bool,
    pause_chars: int,
    max_parts: int,
) -> tuple[list[tuple[str, str, int]], list[tuple[str, str, int]]]:
    """``(to read now, what is left)`` of ``parts`` (``(title, text, chapter number)``).

    Unless ``continuous``, the stretch ends at the end of the chapter it starts in, or once it
    holds ``pause_chars`` characters (0: no such limit), whichever comes first, so a reading never
    goes on without the person asking for more. ``max_parts`` is a ceiling in every case."""
    if not parts:
        return [], []
    take: list[tuple[str, str, int]] = []
    chars = 0
    chapter = parts[0][2]
    for part in parts:
        if len(take) >= max_parts:
            break
        if take and not continuous:
            if part[2] != chapter or (pause_chars and chars >= pause_chars):
                break
        take.append(part)
        chars += len(part[1])
    return take, parts[len(take) :]
