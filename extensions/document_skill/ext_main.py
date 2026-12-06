"""Document skill extension: read a PDF or DOCX and split it into its sections.

The two actions take a ``file`` field: the Core checks the path the model names, copies the file
into this extension's data directory, passes the copy and removes it when the call returns, so
nothing here knows any sandbox. All the work is in ``documents.py``; this module is the only part
that talks to SyntH, through ``ctx``. It never imports SyntH.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import documents
from synth_sdk.runtime import Context

#: What the Core takes in an answer's ``data`` is 64,000 bytes; stay well under it.
MAX_ANSWER_CHARS = 55_000

SPECS: dict[str, Any] = {
    "document_extract_text": {
        "description": (
            "Extract the text of a document (PDF or DOCX). Returns the text with page markers. "
            "Use this to read a document's content before acting on it."
        ),
        "fields": {
            "path": {"type": "file", "description": "The document to read."},
            "max_chars": {"type": "integer", "optional": True},
            "page_start": {"type": "integer", "optional": True},
            "page_end": {"type": "integer", "optional": True},
        },
        "security_level": "low",
        "external_effects": ["filesystem"],
    },
    "document_list_sections": {
        "description": (
            "Split a document (PDF or DOCX) into its structural sections (chapters, headings) "
            "and return each with its title and text. Use this to enumerate the parts of a "
            "document so you can act on each one separately."
        ),
        "fields": {
            "path": {"type": "file", "description": "The document to split."},
            "max_sections": {"type": "integer", "optional": True},
            "max_chars": {"type": "integer", "optional": True},
        },
        "security_level": "low",
        "external_effects": ["filesystem"],
    },
}


def error(reason: str) -> dict[str, Any]:
    return {"status": "error", "message": reason}


def read_text(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    max_chars = documents.clamp(
        payload.get("max_chars"), 60_000, low=500, high=MAX_ANSWER_CHARS
    )
    content, failure = documents.extract(
        path,
        max_chars=max_chars,
        page_start=documents.clamp(payload.get("page_start"), 1, low=1, high=1_000_000),
        page_end=documents.clamp(payload.get("page_end"), 0, low=0, high=1_000_000),
    )
    if failure:
        return error(failure)
    return {
        "status": "ok",
        "message": f"{len(content)} characters",
        "data": {"chars": len(content), "content": content},
    }


def read_sections(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    # The whole text is read (a section is found by its shape), the answer is cut to fit.
    content, failure = documents.extract(
        path,
        max_chars=documents.clamp(
            payload.get("max_chars"), 200_000, low=500, high=1_000_000
        ),
    )
    if failure:
        return error(failure)
    sections = documents.detect_sections(
        content,
        max_sections=documents.clamp(payload.get("max_sections"), 50, low=1, high=500),
    )
    data: dict[str, Any] = {"count": len(sections), "sections": sections}
    size = sum(len(s["title"]) + len(s["text"]) for s in sections)
    if size > MAX_ANSWER_CHARS:
        # Each section keeps its share, so every title is still there to be read in full by
        # asking for its pages with document_extract_text.
        share = max(200, MAX_ANSWER_CHARS // max(1, len(sections)) - 100)
        for section in sections:
            if len(section["text"]) > share:
                section["text"] = section["text"][:share] + "\n... (truncated)"
        data["truncated"] = True
    return {"status": "ok", "message": f"{len(sections)} sections", "data": data}


async def execute(
    name: str, payload: dict[str, Any], turn: dict[str, Any]
) -> dict[str, Any]:
    raw = str(payload.get("path") or "").strip()
    if not raw:
        return error("Missing path")
    path = Path(raw)
    if not path.is_file():
        return error("file not found")
    work = {"document_extract_text": read_text, "document_list_sections": read_sections}
    if name not in work:
        return {"status": "skipped", "message": f"unhandled action {name}"}
    # Reading a large PDF takes a while: not on the event loop.
    return await asyncio.to_thread(work[name], path, payload)


async def main(ctx: Context) -> None:
    ctx.actions.on_execute(execute)
    await ctx.actions.provide(SPECS, display_name="Document Skill")
    ctx.log.info("document actions are available")
    await ctx.stopping.wait()
