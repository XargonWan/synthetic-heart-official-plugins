"""Document skill extension: read a PDF, DOCX, ODT, EPUB, RTF, XLSX, PPTX, HTML or text file and split it into its sections.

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
#: One part of a long document: what a web engine reads in one go (the Core itself puts
#: 12000 characters of a PDF in a turn).
READ_PART_CHARS = 12_000

#: A stretch of reading ends after about this many characters unless the setting says otherwise.
DEFAULT_PAUSE_CHARS = 6000
#: A part of a document the voice takes in one go (the Core's limit is 2,000 characters).
READ_PART_CHARS = 1500
#: A reading longer than this is refused: ask for a range of chapters.
READ_MAX_PARTS = 80
#: With the continuous setting on, one call still reads at most this many parts; the answer says
#: where to go on.
READ_MAX_CONTINUOUS_PARTS = 300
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
            "Extract the text of a document (PDF, DOCX, ODT, EPUB, RTF, XLSX, PPTX, HTML or a text file). Returns the text with page markers. "
            "Use this to read a document's content before acting on it. A long document comes "
            "in parts: the answer says how many parts there are and how many are left, and "
            "next_offset is where to go on (pass it as offset). Tell the person it is long "
            "before you start, and how far you are as you go."
        ),
        "fields": {
            "path": {"type": "file", "description": "The document to read."},
            "max_chars": {
                "type": "integer",
                "optional": True,
                "description": (
                    "Characters in one part (default 12000, at most 55000). Take a bigger "
                    "part only if you can read it in one go."
                ),
            },
            "offset": {
                "type": "integer",
                "optional": True,
                "description": "Where the part starts, in characters (0 = the beginning): the next_offset of the previous part.",
            },
            "page_start": {"type": "integer", "optional": True},
            "page_end": {"type": "integer", "optional": True},
        },
        "security_level": "low",
        "external_effects": ["filesystem"],
    },
    "document_list_sections": {
        "description": (
            "Split a document (PDF, DOCX, ODT, EPUB, RTF, XLSX, PPTX, HTML or a text file) into its structural sections (chapters, headings) "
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
            "Read a document (PDF, DOCX, ODT, EPUB, RTF, XLSX, PPTX, HTML or a text file) aloud on the avatar, chapter after chapter, with "
            "the synth's voice (Vox). It reads one stretch (a chapter, or a set amount of text) and "
            "then stops, and the answer says how to go on: ask the person before continuing. "
            "The sound goes to the avatar on the WebUI only, nothing is "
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
            "skip_parts": {
                "type": "integer",
                "optional": True,
                "description": (
                    "Go on from here: the number a previous answer gave as continue_with, "
                    "with the same first_section and last_section."
                ),
            },
            "engine": {
                "type": "string",
                "optional": True,
                "description": "A voice engine to use instead of the default one.",
            },
        },
        "security_level": "low",
        "external_effects": ["filesystem"],
    },
    "document_reading_status": {
        "description": "Whether a reading on the avatar is going on, and how far it is.",
        "fields": {},
        "security_level": "low",
    },
    "document_stop_reading": {
        "description": "Stop the reading of a document that is going on, on the avatar.",
        "fields": {},
        "security_level": "low",
    },
}


def as_bool(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def error(reason: str) -> dict[str, Any]:
    return {"status": "error", "message": reason}


def read_text(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    max_chars = documents.clamp(
        payload.get("max_chars"), READ_PART_CHARS, low=500, high=MAX_ANSWER_CHARS
    )
    offset = documents.clamp(payload.get("offset"), 0, low=0, high=2_000_000_000)
    text, failure = documents.whole_text(
        path,
        page_start=documents.clamp(payload.get("page_start"), 1, low=1, high=1_000_000),
        page_end=documents.clamp(payload.get("page_end"), 0, low=0, high=1_000_000),
    )
    if failure:
        return error(failure)
    if offset >= len(text) > 0:
        return error(f"offset is past the end of the text ({len(text)} characters)")
    part = documents.window(text, offset, max_chars)
    content = part["content"]
    if part["next_offset"] is None:
        message = f"{len(content)} characters, the end of the text"
        if part["offset"]:
            message += " (last part)"
    else:
        message = (
            f"{len(content)} characters, from {part['offset']} of {part['total_chars']}; "
            f"{part['parts_left']} more part(s) of this size. To go on, call again with "
            f"offset={part['next_offset']}"
        )
    return {
        "status": "ok",
        "message": message,
        "data": {"chars": len(content), **part},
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
) -> tuple[list[tuple[str, str, int]], str, int, str]:
    """``(parts, how, total sections, error)`` for a reading: the chosen chapters, each cut into
    parts the voice takes in one go (``(title, text, chapter number)``). No page markers: they are
    not to be spoken."""
    sections, how, failure = documents.sections_of(
        path,
        split=split_mode(payload),
        max_sections=500,
        max_chars=1_000_000,
        markers=False,
    )
    if failure:
        return [], "", 0, failure
    if not sections:
        return [], how, 0, "nothing to read"
    first = documents.clamp(payload.get("first_section"), 1, low=1, high=len(sections))
    last = documents.clamp(
        payload.get("last_section"), len(sections), low=first, high=len(sections)
    )
    chosen = sections[first - 1 : last]
    for number, section in enumerate(chosen, start=first):
        section["chapter"] = number
    parts = documents.split_long(chosen, READ_PART_CHARS)
    return (
        [(str(p["title"]), str(p["text"]), int(p["chapter"])) for p in parts],
        how,
        len(sections),
        "",
    )


async def wait_for_clip(seconds: float) -> None:
    """Let the clip on stage play out before the next one."""
    await asyncio.sleep(seconds)


class Skill:
    """The actions; the reading on the avatar is the one thing with a life of its own."""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.reader = reader.AvatarReader(
            lambda text, engine: ctx.voice.synthesize(text, engine),
            lambda clip, text, engine: ctx.voice.play(clip, text, engine),
            ctx.log,
            sleep=lambda seconds: wait_for_clip(seconds),
        )

    async def pacing(self) -> tuple[bool, int]:
        """``(continuous, pause_chars)``: whether a reading may go on without the person asking
        for more, and after how many characters it stops if a chapter has not ended it."""
        try:
            settings = await self.ctx.config.all()
        except Exception:  # noqa: BLE001 - the safe defaults
            settings = {}
        return (
            as_bool(settings.get("DOCUMENT_READ_CONTINUOUS")),
            documents.clamp(
                settings.get("DOCUMENT_READ_PAUSE_CHARS"),
                DEFAULT_PAUSE_CHARS,
                low=0,
                high=1_000_000,
            ),
        )

    async def read_on_avatar(
        self, path: Path, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if self.reader.running:
            return error(
                "a reading is still going on: wait until it ends (document_reading_status) "
                "or stop it with document_stop_reading"
            )
        # The file is the Core's copy and goes when this call returns: it is read now.
        parts, how, total, failure = await asyncio.to_thread(
            reading_parts, path, payload
        )
        if failure:
            return error(failure)
        skip = documents.clamp(payload.get("skip_parts"), 0, low=0, high=len(parts))
        continuous, pause_chars = await self.pacing()
        stretch, left = documents.plan_stretch(
            parts[skip:],
            continuous=continuous,
            pause_chars=pause_chars,
            max_parts=READ_MAX_CONTINUOUS_PARTS if continuous else READ_MAX_PARTS,
        )
        if not stretch:
            return error("nothing left to read: the document is finished")
        problem = await self.reader.start(
            [(title, text) for title, text, _ in stretch],
            str(payload.get("engine") or ""),
            first_wait=FIRST_CLIP_WAIT,
        )
        if problem:
            return error(problem)
        data: dict[str, Any] = {
            "parts": len(stretch),
            "sections_found": total,
            "split": how,
            "titles": [title for title, _, _ in stretch][:20],
            "finished": not left,
        }
        message = f"reading {len(stretch)} parts on the avatar"
        if left:
            next_skip = skip + len(stretch)
            data["continue_with"] = {"skip_parts": next_skip}
            data["next_title"] = left[0][0]
            message += (
                f". It stops after them, by design. The document goes on with "
                f"'{left[0][0]}': ask the person whether to continue, and once the reading has "
                "ended (document_reading_status) call this action again with the same path, "
                f"first_section and last_section and skip_parts={next_skip}"
            )
        return {"status": "ok", "message": message, "data": data}

    async def reading_status(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "message": "reading" if self.reader.running else "not reading",
            "data": {
                "reading": self.reader.running,
                "parts_played": self.reader.played,
                "parts_in_this_reading": self.reader.total,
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
        if name == "document_reading_status":
            return await self.reading_status()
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
        answer = await asyncio.to_thread(work[name], path, payload)
        if name == "document_list_sections" and answer.get("status") == "ok":
            continuous, pause_chars = await self.pacing()
            if not continuous:
                limit = f" (or about {pause_chars} characters)" if pause_chars else ""
                answer["data"]["pace"] = (
                    f"If you read these sections aloud, send one chapter{limit} at a time and "
                    "ask the person whether to continue before sending more."
                )
        return answer


async def main(ctx: Context) -> None:
    skill = Skill(ctx)
    ctx.actions.on_execute(skill.execute)
    await ctx.actions.provide(SPECS, display_name="Document Skill")
    ctx.log.info("document actions are available")
    try:
        await ctx.stopping.wait()
    finally:
        await skill.reader.stop()
