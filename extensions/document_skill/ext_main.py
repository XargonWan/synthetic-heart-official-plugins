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
import reader
from synth_sdk.runtime import Context

#: What the Core takes in an answer's ``data`` is 64,000 bytes; stay well under it.
MAX_ANSWER_CHARS = 55_000

#: A part of a document the voice takes in one go (the Core's limit is 2,000 characters).
READ_PART_CHARS = 1500
#: A reading longer than this is refused: ask for a range of chapters.
READ_MAX_PARTS = 80
#: How long the action waits to learn that the first clip could be made.
FIRST_CLIP_WAIT = 45.0

SPLIT_FIELD: dict[str, Any] = {
    "type": "string",
    "optional": True,
    "description": (
        "auto (default): the PDF's own bookmarks when it has them, else the text's headings; "
        "outline: bookmarks; shape: headings."
    ),
}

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
            "split": SPLIT_FIELD,
            "max_section_chars": {
                "type": "integer",
                "optional": True,
                "description": (
                    "Cut a longer chapter into parts of at most this many characters "
                    "(Title (part 2/3)): useful to speak them one by one."
                ),
            },
        },
        "security_level": "low",
        "external_effects": ["filesystem"],
    },
    "document_read_on_avatar": {
        "description": (
            "Read a document (PDF or DOCX) aloud on the avatar, chapter after chapter, with "
            "the synth's voice (Vox). The sound goes to the avatar on the WebUI only, nothing is "
            "sent to a chat, and it fails when nobody has the WebUI open. It starts at once and "
            "goes on by itself; use document_stop_reading to stop. To give someone the reading "
            "in a chat (Telegram, Matrix, Discord), use document_list_sections and send_message "
            "with send_as_voice instead: that reaches the chat and is heard on the WebUI too."
        ),
        "fields": {
            "path": {"type": "file", "description": "The document to read."},
            "split": SPLIT_FIELD,
            "first_section": {"type": "integer", "optional": True},
            "last_section": {"type": "integer", "optional": True},
            "engine": {
                "type": "string",
                "optional": True,
                "description": "A voice engine to use instead of the default one.",
            },
        },
        "security_level": "low",
        "external_effects": ["filesystem"],
    },
    "document_stop_reading": {
        "description": "Stop the reading of a document that is going on, on the avatar.",
        "fields": {},
        "security_level": "low",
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


def split_mode(payload: dict[str, Any]) -> str:
    value = str(payload.get("split") or "auto").strip().lower()
    return value if value in ("auto", "outline", "shape") else "auto"


def read_sections(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    # The whole text is read (a section is found by its shape or the PDF's bookmarks), the
    # answer is cut to fit.
    sections, how, failure = documents.sections_of(
        path,
        split=split_mode(payload),
        max_sections=documents.clamp(payload.get("max_sections"), 50, low=1, high=500),
        max_chars=documents.clamp(
            payload.get("max_chars"), 200_000, low=500, high=1_000_000
        ),
        markers=True,
    )
    if failure:
        return error(failure)
    if payload.get("max_section_chars"):
        sections = documents.split_long(
            sections,
            documents.clamp(
                payload.get("max_section_chars"), 4000, low=200, high=100_000
            ),
        )
    data: dict[str, Any] = {"count": len(sections), "split": how, "sections": sections}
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


def reading_parts(
    path: Path, payload: dict[str, Any]
) -> tuple[list[tuple[str, str]], str, int, str]:
    """``(parts, how, total sections, error)`` for a reading: the chosen chapters, each cut into
    parts the voice takes in one go. No page markers: they are not to be spoken."""
    sections, how, failure = documents.sections_of(
        path,
        split=split_mode(payload),
        max_sections=500,
        max_chars=1_000_000,
        markers=False,
    )
    if failure:
        return [], "", 0, failure
    first = documents.clamp(payload.get("first_section"), 1, low=1, high=len(sections))
    last = documents.clamp(
        payload.get("last_section"), len(sections), low=first, high=len(sections)
    )
    chosen = documents.split_long(sections[first - 1 : last], READ_PART_CHARS)
    return [(str(s["title"]), str(s["text"])) for s in chosen], how, len(sections), ""


class Skill:
    """The actions; the reading on the avatar is the one thing with a life of its own."""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.reader = reader.AvatarReader(
            lambda text, engine: ctx.voice.synthesize(text, engine),
            lambda clip, text, engine: ctx.voice.play(clip, text, engine),
            ctx.log,
        )

    async def read_on_avatar(
        self, path: Path, payload: dict[str, Any]
    ) -> dict[str, Any]:
        # The file is the Core's copy and goes when this call returns: it is read now.
        parts, how, total, failure = await asyncio.to_thread(
            reading_parts, path, payload
        )
        if failure:
            return error(failure)
        if not parts:
            return error("nothing to read")
        if len(parts) > READ_MAX_PARTS:
            return error(
                f"that is {len(parts)} parts: choose a range of chapters "
                f"(first_section, last_section) of the {total} found"
            )
        problem = await self.reader.start(
            parts, str(payload.get("engine") or ""), first_wait=FIRST_CLIP_WAIT
        )
        if problem:
            return error(problem)
        return {
            "status": "ok",
            "message": f"reading {len(parts)} parts on the avatar",
            "data": {
                "parts": len(parts),
                "sections_found": total,
                "split": how,
                "titles": [title for title, _ in parts][:20],
            },
        }

    async def stop_reading(self) -> dict[str, Any]:
        stopped = await self.reader.stop()
        return {
            "status": "ok",
            "message": "reading stopped" if stopped else "nothing was being read",
        }

    async def execute(
        self, name: str, payload: dict[str, Any], turn: dict[str, Any]
    ) -> dict[str, Any]:
        if name == "document_stop_reading":
            return await self.stop_reading()
        raw = str(payload.get("path") or "").strip()
        if not raw:
            return error("Missing path")
        path = Path(raw)
        if not path.is_file():
            return error("file not found")
        if name == "document_read_on_avatar":
            return await self.read_on_avatar(path, payload)
        work = {
            "document_extract_text": read_text,
            "document_list_sections": read_sections,
        }
        if name not in work:
            return {"status": "skipped", "message": f"unhandled action {name}"}
        # Reading a large PDF takes a while: not on the event loop.
        return await asyncio.to_thread(work[name], path, payload)


async def main(ctx: Context) -> None:
    skill = Skill(ctx)
    ctx.actions.on_execute(skill.execute)
    await ctx.actions.provide(SPECS, display_name="Document Skill")
    ctx.log.info("document actions are available")
    try:
        await ctx.stopping.wait()
    finally:
        await skill.reader.stop()
