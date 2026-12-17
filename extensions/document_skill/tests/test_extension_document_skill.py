"""The document skill: its manifest, its reading of a real PDF and DOCX, and the actions through a
fake ``ctx``. Nothing here reaches SyntH or the network."""

from __future__ import annotations

import asyncio
import importlib
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from core.extensions.actions import clean_specs
from core.extensions.manifest import load_manifest

SRC = Path(__file__).resolve().parent.parent
MANIFEST = load_manifest(SRC / "synth-extension.toml")
_NAMES = ("documents", "formats", "reader", "ext_main")


def _load() -> dict[str, Any]:
    sys.path.insert(0, str(SRC))
    try:
        return {name: importlib.import_module(name) for name in _NAMES}
    finally:
        sys.path.remove(str(SRC))
        for name in _NAMES:
            sys.modules.pop(name, None)


_MODS = _load()
documents = _MODS["documents"]
reader = _MODS["reader"]
ext = _MODS["ext_main"]


def make_pdf(path: Path, pages: list[str]) -> Path:
    """A real PDF with a text layer, one line per page (no PDF writer needed)."""
    objects: list[bytes] = []
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(len(pages)))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    font = 3 + 2 * len(pages)
    for i, text in enumerate(pages):
        content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Contents {4 + 2 * i} 0 R /Resources << /Font << /F1 {font} 0 R >> >> >>".encode()
        )
        objects.append(
            b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
        )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    path.write_bytes(bytes(out))
    return path


def make_docx(path: Path, paragraphs: list[str]) -> Path:
    import docx

    document = docx.Document()
    for text in paragraphs:
        document.add_paragraph(text)
    document.save(str(path))
    return path


# -- the package itself ---------------------------------------------------------------------


def test_the_manifest_asks_for_the_least() -> None:
    assert MANIFEST.id == "official/document_skill"
    assert set(MANIFEST.permissions.capabilities) == {
        "log",
        "config",  # the pause settings
        "actions.provide",
        "voice.synthesize",  # to read a document aloud on the avatar
        "voice.play",
    }
    assert not MANIFEST.permissions.network  # it reads a file it is given, nothing else
    assert (SRC / "guide.md").is_file() and (SRC / "icon.svg").is_file()


def test_it_never_imports_syntH() -> None:
    for name in ("documents.py", "reader.py", "ext_main.py"):
        text = (SRC / name).read_text(encoding="utf-8")
        assert not re.search(
            r"^\s*(from|import)\s+(core|plugins|interface|engines)\b", text, re.M
        )


def test_the_actions_are_the_manifests_and_take_a_file() -> None:
    names = tuple(MANIFEST.provides.actions)
    assert set(ext.SPECS) == set(names)
    clean = clean_specs(ext.SPECS, names)
    for name in names:
        if name in ("document_stop_reading", "document_reading_status"):
            continue  # take nothing
        assert clean[name]["fields"]["path"]["type"] == "file"
        assert (
            "filesystem" in clean[name]["external_effects"]
        )  # the agent lane, as before


# -- reading ---------------------------------------------------------------------------------


def test_a_pdf_is_read_with_its_page_markers(tmp_path: Path) -> None:
    pdf = make_pdf(tmp_path / "a.pdf", ["First page text", "Second page text"])
    text, failure = documents.extract(pdf, max_chars=10_000)
    assert failure == ""
    assert "[Page 1]\nFirst page text" in text and "[Page 2]\nSecond page text" in text


def test_a_page_range_is_honoured(tmp_path: Path) -> None:
    pdf = make_pdf(tmp_path / "a.pdf", ["one", "two", "three"])
    text, _ = documents.extract(pdf, max_chars=10_000, page_start=2, page_end=2)
    assert "two" in text and "one" not in text and "three" not in text


def test_a_docx_is_read(tmp_path: Path) -> None:
    docx_file = make_docx(tmp_path / "a.docx", ["Hello", "", "World"])
    assert documents.extract(docx_file, max_chars=1000) == ("Hello\nWorld", "")


def test_long_text_is_cut_and_says_so(tmp_path: Path) -> None:
    docx_file = make_docx(tmp_path / "a.docx", ["x" * 3000])
    text, _ = documents.extract(docx_file, max_chars=1000)
    assert text.endswith("... (truncated)") and len(text) < 1100


@pytest.mark.parametrize(
    "name, data, fragment",
    [
        ("a.xyz", b"plain text", "unsupported"),
        ("a.docx", b"not a zip", "docx text extraction failed"),
        ("a.pdf", b"%PDF-1.4 garbage", "pdf"),
    ],
)
def test_what_cannot_be_read_is_an_error_text_not_an_exception(
    tmp_path: Path, name: str, data: bytes, fragment: str
) -> None:
    path = tmp_path / name
    path.write_bytes(data)
    text, failure = documents.extract(path, max_chars=1000)
    assert text == "" and fragment in failure


# -- sections: told by shape, in any language --------------------------------------------------

BOOK = """1. Introduzione

Una frase lunga che non è un titolo, e finisce con un punto.

2. Il metodo

Altro testo del capitolo due, che continua per un po'.
"""


def test_numbered_headings_split_the_text_in_any_language() -> None:
    sections = documents.detect_sections(BOOK, max_sections=50)
    assert [s["title"] for s in sections] == ["1. Introduzione", "2. Il metodo"]
    assert "Una frase lunga" in sections[0]["text"]
    assert "Altro testo" in sections[1]["text"]


def test_a_numbered_line_is_a_heading_even_when_long_and_with_no_blank_after() -> None:
    long = "3.1 " + "a heading that is too long to read as a short standalone line " * 2
    sections = documents.detect_sections(
        f"{long}\nthe body follows.\nmore text.", max_sections=9
    )
    assert [s["title"] for s in sections] == [long.strip()]
    assert sections[0]["text"] == "the body follows.\nmore text."


def test_a_short_standalone_line_is_a_heading_and_a_sentence_is_not() -> None:
    text = (
        "Prologue\n\nIt was a dark night, and nothing happened.\n\nChapter Two\n\nMore."
    )
    titles = [s["title"] for s in documents.detect_sections(text, max_sections=50)]
    assert titles == ["Prologue", "Chapter Two"]


def test_nothing_is_lost_past_the_section_limit() -> None:
    text = "\n\n".join(f"{n}. Title {n}\n\nbody {n}" for n in range(1, 8))
    sections = documents.detect_sections(text, max_sections=3)
    assert len(sections) == 3
    assert "body 7" in sections[-1]["text"]  # the overflow is folded into the last one


def test_a_page_marker_is_an_anchor_not_a_heading() -> None:
    sections = documents.detect_sections("[Page 1]\n1. Intro\n\ntext", max_sections=50)
    assert sections[0]["title"] == "(untitled)" or "Intro" in sections[0]["title"]
    assert not any(s["title"].startswith("[Page") for s in sections)


@pytest.mark.parametrize(
    "value, expected", [("7", 7), (None, 5), ("x", 5), (-3, 1), (10**9, 100)]
)
def test_numbers_from_the_model_are_clamped(value: Any, expected: int) -> None:
    assert documents.clamp(value, 5, low=1, high=100) == expected


# -- the actions, through a fake ctx -----------------------------------------------------------


class FakeCtx:
    def __init__(self) -> None:
        self.handler: Any = None
        self.provided: dict[str, Any] = {}
        self.stopping = asyncio.Event()
        self.spoken: list[str] = []
        self.played: list[str] = []
        self.warnings: list[str] = []
        self.voice_missing = False
        self.settings: dict[str, Any] = {}  # the defaults: pause after each chapter
        self.watched = True
        self.clip_dir = Path(tempfile.mkdtemp())
        ctx = self

        class Actions:
            def on_execute(self, handler: Any) -> None:
                ctx.handler = handler

            async def provide(
                self, specs: dict[str, Any], *, display_name: str = ""
            ) -> list[str]:
                ctx.provided = specs
                return sorted(specs)

        class Log:
            def info(self, message: str) -> None:
                pass

            def warning(self, message: str) -> None:
                ctx.warnings.append(message)

        class Voice:
            async def synthesize(self, text: str, engine: str = "") -> Path | None:
                ctx.spoken.append(text)
                if ctx.voice_missing:
                    return None
                clip = ctx.clip_dir / f"clip{len(ctx.spoken)}.bin"
                clip.write_bytes(b"x")
                return clip

            async def play(self, path: Path, text: str = "", engine: str = "") -> bool:
                ctx.played.append(text)
                return ctx.watched

        class Config:
            async def all(self) -> dict[str, Any]:
                return dict(ctx.settings)

        self.actions, self.log, self.voice = Actions(), Log(), Voice()
        self.config = Config()


async def started() -> tuple[FakeCtx, asyncio.Task[None]]:
    ctx = FakeCtx()
    task = asyncio.create_task(ext.main(ctx))  # type: ignore[arg-type]
    for _ in range(100):
        if ctx.handler is not None and ctx.provided:
            break
        await asyncio.sleep(0.01)
    assert ctx.handler is not None
    return ctx, task


@pytest.mark.asyncio
async def test_both_actions_answer_with_data_the_model_reads(tmp_path: Path) -> None:
    ctx, task = await started()
    try:
        assert set(ctx.provided) == set(MANIFEST.provides.actions)
        docx_file = make_docx(
            tmp_path / "book.docx", ["1. One", "", "text one", "2. Two", "", "text two"]
        )
        read = await ctx.handler("document_extract_text", {"path": str(docx_file)}, {})
        assert read["status"] == "ok" and "text two" in read["data"]["content"]
        split = await ctx.handler(
            "document_list_sections", {"path": str(docx_file)}, {}
        )
        assert split["status"] == "ok"
        assert split["data"]["count"] >= 2
    finally:
        ctx.stopping.set()
        await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
async def test_a_missing_path_or_file_is_a_clean_error(tmp_path: Path) -> None:
    ctx, task = await started()
    try:
        none = await ctx.handler("document_extract_text", {}, {})
        assert none == {"status": "error", "message": "Missing path"}
        gone = await ctx.handler(
            "document_list_sections", {"path": str(tmp_path / "no.pdf")}, {}
        )
        assert gone == {"status": "error", "message": "file not found"}
        folder = await ctx.handler("document_extract_text", {"path": str(tmp_path)}, {})
        assert folder["status"] == "error"
        other = await ctx.handler("nope", {"path": str(tmp_path)}, {})
        assert other["status"] in ("error", "skipped")
    finally:
        ctx.stopping.set()
        await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
async def test_a_huge_section_list_fits_what_the_core_takes(tmp_path: Path) -> None:
    ctx, task = await started()
    try:
        paragraphs: list[str] = []
        for n in range(1, 41):
            paragraphs += [f"{n}. Chapter {n}", "", "word " * 2000]
        docx_file = make_docx(tmp_path / "big.docx", paragraphs)
        answer = await ctx.handler(
            "document_list_sections",
            {"path": str(docx_file), "max_chars": 1_000_000},
            {},
        )
        import json

        assert answer["status"] == "ok"
        assert len(json.dumps(answer["data"])) < 64_000
        assert answer["data"]["truncated"] is True
        assert answer["data"]["count"] == 40  # every chapter is still listed
    finally:
        ctx.stopping.set()
        await asyncio.wait_for(task, 5)


def test_it_reads_both_formats_in_its_sandbox_with_the_libraries_it_carries(
    tmp_path: Path,
) -> None:
    """``python -S -I`` with the package's own ``lib/``: pypdf and python-docx (and its lxml)
    are the bundled ones, not the host's."""
    import shutil
    import subprocess

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is needed to build the extension's lib/")
    lib = tmp_path / "lib"
    done = subprocess.run(
        [
            uv,
            "pip",
            "install",
            "--offline",
            "--target",
            str(lib),
            *MANIFEST.python_requirements,
        ],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        pytest.skip(f"cannot build lib/ offline: {done.stderr.strip()[-200:]}")
    from ext_tests import CORE

    pdf = make_pdf(tmp_path / "a.pdf", ["bundled pdf text"])
    docx_file = make_docx(tmp_path / "a.docx", ["bundled docx text"])
    code = (
        "import sys; sys.path[:0] = [sys.argv[1], sys.argv[2], sys.argv[3]]; "
        "import documents, pypdf, docx; from pathlib import Path; "
        "print(pypdf.__file__.startswith(sys.argv[1]), "
        "documents.extract(Path(sys.argv[4]), max_chars=999)[0], "
        "documents.extract(Path(sys.argv[5]), max_chars=999)[0])"
    )
    run = subprocess.run(
        [
            sys.executable,
            "-S",
            "-I",
            "-c",
            code,
            str(lib),
            str(SRC),
            str(CORE),
            str(pdf),
            str(docx_file),
        ],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr[-400:]
    assert run.stdout.split("\n")[0] == "True [Page 1]"
    assert "bundled pdf text" in run.stdout and "bundled docx text" in run.stdout


# -- the PDF's own bookmarks ------------------------------------------------------------------


def make_outlined_pdf(
    path: Path, pages: list[str], outline: list[tuple[str, int]]
) -> Path:
    """A PDF with a bookmark tree: ``outline`` is ``(title, 0-based page)``."""
    from pypdf import PdfReader, PdfWriter

    plain = make_pdf(path.with_name("plain-" + path.name), pages)
    writer = PdfWriter(clone_from=PdfReader(str(plain)))
    for title, page in outline:
        writer.add_outline_item(title, page)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


def test_the_bookmarks_of_a_pdf_are_its_chapters(tmp_path: Path) -> None:
    pdf = make_outlined_pdf(
        tmp_path / "b.pdf",
        ["cover", "alpha one", "alpha two", "beta one"],
        [("Alpha", 1), ("Beta", 3)],
    )
    sections, how, failure = documents.sections_of(
        pdf, split="auto", max_sections=50, max_chars=100_000, markers=True
    )
    assert failure == "" and how == "outline"
    assert [s["title"] for s in sections] == ["(introduction)", "Alpha", "Beta"]
    assert sections[1]["text"] == "alpha one\n\nalpha two"
    assert (sections[1]["first_page"], sections[1]["last_page"]) == (2, 3)


def test_a_pdf_without_bookmarks_is_split_by_the_shape_of_its_text(
    tmp_path: Path,
) -> None:
    pdf = make_pdf(tmp_path / "n.pdf", ["1. One", "2. Two"])
    sections, how, _ = documents.sections_of(
        pdf, split="auto", max_sections=50, max_chars=100_000, markers=True
    )
    assert how == "shape" and sections


def test_shape_can_be_asked_for_on_a_pdf_that_has_bookmarks(tmp_path: Path) -> None:
    pdf = make_outlined_pdf(tmp_path / "b.pdf", ["a", "b"], [("Alpha", 1)])
    _, how, _ = documents.sections_of(
        pdf, split="shape", max_sections=50, max_chars=100_000, markers=True
    )
    assert how == "shape"


def test_bookmarks_past_the_limit_are_folded_into_the_last_section() -> None:
    pages = ["a", "b", "c", "d"]
    outline = [{"title": str(n), "page": n} for n in range(4)]
    sections = documents.outline_sections(pages, outline, max_sections=2)
    assert [s["title"] for s in sections] == ["0", "1"]
    assert sections[1]["text"] == "b\n\nc\n\nd" and sections[1]["last_page"] == 4


def test_bookmarks_pointing_outside_the_document_are_ignored() -> None:
    assert (
        documents.outline_sections(["a"], [{"title": "x", "page": 9}], max_sections=5)
        == []
    )


# -- parts a voice can take ---------------------------------------------------------------------


def test_a_long_text_is_cut_at_a_paragraph_then_a_sentence_then_a_space() -> None:
    text = "one two. " * 10 + "\n\n" + "three four. " * 10
    pieces = documents.chunk_text(text, 100)
    assert (
        all(0 < len(p) <= 100 for p in pieces) and " ".join(pieces).count("three") == 10
    )
    assert pieces[0].endswith(".")
    assert documents.chunk_text("x" * 250, 100) == ["x" * 100, "x" * 100, "x" * 50]
    assert documents.chunk_text("   ", 100) == []


def test_a_long_chapter_becomes_numbered_parts_and_a_short_one_stays() -> None:
    sections = [
        {"title": "Short", "text": "tiny"},
        {"title": "Long", "text": "word " * 100},
    ]
    parts = documents.split_long(sections, 200)
    assert parts[0] == sections[0]
    assert [p["title"] for p in parts[1:]] == [f"Long (part {n}/3)" for n in (1, 2, 3)]
    assert all(len(p["text"]) <= 200 for p in parts)


# -- reading on the avatar ----------------------------------------------------------------------


class Stage:
    """A voice and a stage that count what they are asked, with no waiting."""

    def __init__(self, tmp: Path) -> None:
        self.tmp, self.made, self.shown = tmp, [], []
        self.watched, self.make_clips, self.fail = True, True, False
        self.slept: list[float] = []

    async def synthesize(self, text: str, engine: str) -> Path | None:
        if self.fail:
            raise RuntimeError("engine crashed")
        if not self.make_clips:
            return None
        clip = self.tmp / f"c{len(self.made)}.bin"
        clip.write_bytes(b"x")
        self.made.append((text, engine))
        return clip

    async def play(self, clip: Path, text: str, engine: str) -> bool:
        self.shown.append(text)
        return self.watched

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        await asyncio.sleep(0)


class Quiet:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, message: str) -> None:
        self.lines.append(message)

    warning = info


async def finished(r: Any) -> None:
    for _ in range(200):
        if not r.running:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the reading did not end")


@pytest.mark.asyncio
async def test_every_part_is_spoken_in_order_and_the_clip_removed(
    tmp_path: Path,
) -> None:
    stage, log = Stage(tmp_path), Quiet()
    r = reader.AvatarReader(stage.synthesize, stage.play, log, sleep=stage.sleep)
    assert (
        await r.start(
            [("A", "one"), ("B", "two"), ("C", "three")], "kitten", first_wait=5
        )
        == ""
    )
    await finished(r)
    assert stage.shown == ["one", "two", "three"] and r.played == 3
    assert [m[1] for m in stage.made] == ["kitten"] * 3
    assert list(tmp_path.glob("*.bin")) == []
    assert len(stage.slept) == 3 and all(
        s >= reader.MIN_CLIP_SECONDS for s in stage.slept
    )


@pytest.mark.asyncio
async def test_a_missing_voice_is_reported_to_the_caller(tmp_path: Path) -> None:
    stage = Stage(tmp_path)
    stage.make_clips = False
    r = reader.AvatarReader(stage.synthesize, stage.play, Quiet(), sleep=stage.sleep)
    assert "no voice engine" in await r.start([("A", "x")], "", first_wait=5)
    await finished(r)
    assert stage.shown == []


@pytest.mark.asyncio
async def test_a_crashing_voice_stops_the_reading_and_does_not_raise(
    tmp_path: Path,
) -> None:
    stage, log = Stage(tmp_path), Quiet()
    stage.fail = True
    r = reader.AvatarReader(stage.synthesize, stage.play, log, sleep=stage.sleep)
    assert await r.start([("A", "x")], "", first_wait=5) != ""
    await finished(r)
    assert any("engine crashed" in line for line in log.lines)


@pytest.mark.asyncio
async def test_nobody_on_the_stage_ends_the_reading(tmp_path: Path) -> None:
    stage = Stage(tmp_path)
    stage.watched = False
    r = reader.AvatarReader(stage.synthesize, stage.play, Quiet(), sleep=stage.sleep)
    told = await r.start([("A", "one"), ("B", "two")], "", first_wait=5)
    assert "nobody is watching" in told  # the caller learns it, not only the log
    await finished(r)
    assert stage.shown == ["one"] and r.played == 0


@pytest.mark.asyncio
async def test_stop_ends_a_reading_and_a_new_one_replaces_it(tmp_path: Path) -> None:
    stage = Stage(tmp_path)
    gate = asyncio.Event()

    async def slow(seconds: float) -> None:
        await gate.wait()

    r = reader.AvatarReader(stage.synthesize, stage.play, Quiet(), sleep=slow)
    await r.start([("A", "one"), ("B", "two")], "", first_wait=5)
    for _ in range(100):
        if stage.shown:
            break
        await asyncio.sleep(0.01)
    assert r.running and await r.stop() and not r.running
    assert stage.shown == ["one"]  # the second part never went on stage
    assert await r.stop() is False
    gate.set()
    await r.start([("C", "three")], "", first_wait=5)
    await finished(r)
    assert stage.shown[-1] == "three"


def test_the_length_of_a_clip_comes_from_its_wav_header_or_its_text(
    tmp_path: Path,
) -> None:
    import wave

    clip = tmp_path / "a.wav"
    with wave.open(str(clip), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\0\0" * 8000 * 3)
    assert reader.clip_seconds(clip, "ignored") == pytest.approx(3.0)
    other = tmp_path / "a.bin"
    other.write_bytes(b"not a wav")
    assert reader.clip_seconds(other, "x" * 140) == pytest.approx(10.0)
    assert reader.clip_seconds(other, "") == reader.MIN_CLIP_SECONDS


@pytest.fixture(autouse=True)
def clips_play_instantly(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(seconds: float) -> None:
        await asyncio.sleep(0)

    monkeypatch.setattr(ext, "wait_for_clip", instant)


async def played(ctx: FakeCtx, count: int) -> None:
    for _ in range(400):
        if len(ctx.played) >= count:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"only {len(ctx.played)} parts were played")


async def idle(ctx: FakeCtx) -> None:
    for _ in range(400):
        status = await ctx.handler("document_reading_status", {}, {})
        if not status["data"]["reading"]:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the reading did not end")


@pytest.mark.asyncio
async def test_a_reading_stops_after_the_chapter_and_says_how_to_go_on(
    tmp_path: Path,
) -> None:
    ctx, task = await started()
    try:
        pdf = make_outlined_pdf(
            tmp_path / "b.pdf",
            ["a text", "b text", "c text"],
            [("A", 0), ("B", 1), ("C", 2)],
        )
        args = {"path": str(pdf), "first_section": 2, "engine": "e"}
        first = await ctx.handler("document_read_on_avatar", args, {})
        assert first["status"] == "ok"
        data = first["data"]
        assert (
            data["parts"] == 1
            and data["split"] == "outline"
            and data["titles"] == ["B"]
        )
        assert data["finished"] is False and data["next_title"] == "C"
        assert data["continue_with"] == {"skip_parts": 1}
        assert (
            "ask the person" in first["message"] and "skip_parts=1" in first["message"]
        )
        await idle(ctx)
        assert ctx.spoken == [
            "b text"
        ]  # chapter C was not read, and no [Page N] is spoken
        again = await ctx.handler(
            "document_read_on_avatar", {**args, "skip_parts": 1}, {}
        )
        assert again["data"]["titles"] == ["C"] and again["data"]["finished"] is True
        assert "continue_with" not in again["data"]
        await idle(ctx)
        assert ctx.spoken == ["b text", "c text"]
        done = await ctx.handler(
            "document_read_on_avatar", {**args, "skip_parts": 2}, {}
        )
        assert done["status"] == "error" and "finished" in done["message"]
    finally:
        ctx.stopping.set()
        await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
async def test_with_the_continuous_setting_on_it_reads_on_to_the_end(
    tmp_path: Path,
) -> None:
    ctx, task = await started()
    try:
        ctx.settings = {"DOCUMENT_READ_CONTINUOUS": True}
        pdf = make_outlined_pdf(
            tmp_path / "b.pdf", ["a", "b", "c"], [("A", 0), ("B", 1), ("C", 2)]
        )
        answer = await ctx.handler("document_read_on_avatar", {"path": str(pdf)}, {})
        assert answer["data"]["parts"] == 3 and answer["data"]["finished"] is True
        await idle(ctx)
        assert ctx.spoken == ["a", "b", "c"]
    finally:
        ctx.stopping.set()
        await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
async def test_a_reading_also_stops_after_the_set_amount_of_text_in_a_long_chapter(
    tmp_path: Path,
) -> None:
    ctx, task = await started()
    try:
        ctx.settings = {"DOCUMENT_READ_PAUSE_CHARS": 2000}
        docx_file = make_docx(tmp_path / "a.docx", ["1. One", ""] + ["word " * 300] * 6)
        answer = await ctx.handler(
            "document_read_on_avatar", {"path": str(docx_file)}, {}
        )
        data = answer["data"]
        assert data["parts"] >= 1 and data["finished"] is False
        assert data["continue_with"]["skip_parts"] == data["parts"]
        assert data["next_title"].startswith("1. One")  # still the same chapter
        await idle(ctx)
        assert sum(len(t) for t in ctx.spoken) < 6 * 1500
    finally:
        ctx.stopping.set()
        await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
async def test_a_second_reading_waits_for_the_first_and_stop_ends_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = asyncio.Event()

    async def held(seconds: float) -> None:
        await gate.wait()  # the clip is still "playing" when the second call arrives

    monkeypatch.setattr(ext, "wait_for_clip", held)
    ctx, task = await started()
    try:
        pdf = make_outlined_pdf(tmp_path / "b.pdf", ["a", "b"], [("A", 0), ("B", 1)])
        first = await ctx.handler("document_read_on_avatar", {"path": str(pdf)}, {})
        assert first["status"] == "ok"
        busy = await ctx.handler("document_read_on_avatar", {"path": str(pdf)}, {})
        assert busy["status"] == "error" and "still going on" in busy["message"]
        status = await ctx.handler("document_reading_status", {}, {})
        assert (
            status["data"]["reading"] is True
            and status["data"]["parts_in_this_reading"] == 1
        )
        assert (await ctx.handler("document_stop_reading", {}, {}))[
            "message"
        ] == "reading stopped"
        assert (await ctx.handler("document_reading_status", {}, {}))["data"][
            "reading"
        ] is False
    finally:
        ctx.stopping.set()
        await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
async def test_the_avatar_action_refuses_what_it_cannot_read_or_say(
    tmp_path: Path,
) -> None:
    ctx, task = await started()
    try:
        docx_file = make_docx(tmp_path / "a.docx", ["1. One", "", "text"])
        ctx.voice_missing = True
        no_voice = await ctx.handler(
            "document_read_on_avatar", {"path": str(docx_file)}, {}
        )
        assert no_voice["status"] == "error" and "voice" in no_voice["message"]
        many = make_docx(
            tmp_path / "many.docx",
            [line for n in range(1, 101) for line in (f"{n}. Chapter {n}", "", "text")],
        )
        ctx.voice_missing = False
        one = await ctx.handler("document_read_on_avatar", {"path": str(many)}, {})
        assert (
            one["status"] == "ok" and one["data"]["parts"] == 1
        )  # one chapter at a time
        assert one["data"]["sections_found"] >= 100
        await idle(ctx)
        txt = tmp_path / "a.xyz"
        txt.write_text("hello")
        bad = await ctx.handler("document_read_on_avatar", {"path": str(txt)}, {})
        assert bad["status"] == "error" and "unsupported" in bad["message"]
    finally:
        ctx.stopping.set()
        await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
async def test_list_sections_can_cut_long_chapters_and_choose_how_to_split(
    tmp_path: Path,
) -> None:
    ctx, task = await started()
    try:
        pdf = make_outlined_pdf(
            tmp_path / "b.pdf", ["word " * 200, "two"], [("A", 0), ("B", 1)]
        )
        answer = await ctx.handler(
            "document_list_sections",
            {"path": str(pdf), "max_section_chars": 300, "split": "outline"},
            {},
        )
        assert answer["data"]["split"] == "outline"
        titles = [s["title"] for s in answer["data"]["sections"]]
        assert titles[0].startswith("A (part 1/") and titles[-1] == "B"
    finally:
        ctx.stopping.set()
        await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
async def test_the_avatar_action_says_so_when_nobody_has_the_webui_open(
    tmp_path: Path,
) -> None:
    ctx, task = await started()
    try:
        ctx.watched = False
        docx_file = make_docx(tmp_path / "a.docx", ["1. One", "", "text"])
        answer = await ctx.handler(
            "document_read_on_avatar", {"path": str(docx_file)}, {}
        )
        assert answer["status"] == "error" and "WebUI" in answer["message"]
    finally:
        ctx.stopping.set()
        await asyncio.wait_for(task, 5)


def test_a_stretch_ends_at_the_chapter_or_at_the_amount_of_text_whichever_is_first() -> (
    None
):
    parts = [
        ("a1", "x" * 100, 1),
        ("a2", "x" * 100, 1),
        ("a3", "x" * 100, 1),
        ("b1", "y", 2),
    ]
    plan = documents.plan_stretch
    take, left = plan(parts, continuous=False, pause_chars=0, max_parts=80)
    assert [p[0] for p in take] == ["a1", "a2", "a3"] and [p[0] for p in left] == ["b1"]
    take, left = plan(parts, continuous=False, pause_chars=150, max_parts=80)
    assert [p[0] for p in take] == ["a1", "a2"] and [p[0] for p in left] == ["a3", "b1"]
    take, left = plan(parts, continuous=True, pause_chars=150, max_parts=80)
    assert len(take) == 4 and left == []
    take, left = plan(parts, continuous=True, pause_chars=0, max_parts=2)
    assert len(take) == 2 and len(left) == 2  # the ceiling holds in every mode
    assert plan([], continuous=False, pause_chars=0, max_parts=5) == ([], [])
    # a first part longer than the limit is still read: a stretch is never empty
    assert (
        len(
            plan([("z", "x" * 999, 1)], continuous=False, pause_chars=10, max_parts=5)[
                0
            ]
        )
        == 1
    )


@pytest.mark.asyncio
async def test_listing_chapters_tells_the_model_to_ask_before_sending_more(
    tmp_path: Path,
) -> None:
    ctx, task = await started()
    try:
        docx_file = make_docx(
            tmp_path / "a.docx", ["1. One", "", "text", "2. Two", "", "more"]
        )
        answer = await ctx.handler(
            "document_list_sections", {"path": str(docx_file)}, {}
        )
        assert "ask the person whether to continue" in answer["data"]["pace"]
        ctx.settings = {"DOCUMENT_READ_CONTINUOUS": "true"}
        free = await ctx.handler("document_list_sections", {"path": str(docx_file)}, {})
        assert "pace" not in free["data"]
    finally:
        ctx.stopping.set()
        await asyncio.wait_for(task, 5)


# -- the other common formats: standard library only, real files -------------------------------------

ODF_NS = (
    'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
    'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"'
)


def make_zip(path: Path, members: dict[str, str]) -> Path:
    import zipfile

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    return path


def test_an_odt_is_read_with_its_headings_and_a_table(tmp_path: Path) -> None:
    body = (
        f"<office:document-content {ODF_NS}><office:body><office:text>"
        "<text:h>Chapter One</text:h>"
        "<text:p>Hello<text:s text:c='2'/>world<text:line-break/>next</text:p>"
        "<text:p>Note<text:note><text:note-body><text:p>FOOT</text:p></text:note-body></text:note></text:p>"
        "<table:table><table:table-row>"
        "<table:table-cell><text:p>a</text:p></table:table-cell>"
        "<table:table-cell><text:p>b</text:p></table:table-cell>"
        "</table:table-row></table:table>"
        "</office:text></office:body></office:document-content>"
    )
    path = make_zip(tmp_path / "book.odt", {"content.xml": body})
    text, failure = documents.extract(path, max_chars=10_000)
    assert failure == ""
    assert "Chapter One" in text and "Hello  world\nnext" in text
    assert "FOOT" not in text  # a footnote is not the running text
    assert "a | b" in text
    sections, _how, failure = documents.sections_of(
        path, split="shape", max_sections=10, max_chars=10_000, markers=False
    )
    assert failure == "" and sections[0]["title"] == "Chapter One"


def test_an_ods_names_its_sheets(tmp_path: Path) -> None:
    body = (
        f"<office:document-content {ODF_NS}><office:body><office:spreadsheet>"
        "<table:table table:name='Budget'><table:table-row>"
        "<table:table-cell><text:p>rent</text:p></table:table-cell>"
        "<table:table-cell><text:p>500</text:p></table:table-cell>"
        "</table:table-row></table:table></office:spreadsheet></office:body></office:document-content>"
    )
    text, failure = documents.extract(
        make_zip(tmp_path / "b.ods", {"content.xml": body}), max_chars=1000
    )
    assert failure == "" and "[Sheet: Budget]" in text and "rent | 500" in text


def test_an_epub_follows_its_spine(tmp_path: Path) -> None:
    path = make_zip(
        tmp_path / "b.epub",
        {
            "META-INF/container.xml": (
                '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>'
            ),
            "OEBPS/content.opf": (
                "<package><manifest>"
                '<item id="a" href="one.xhtml"/><item id="b" href="two.xhtml"/>'
                '</manifest><spine><itemref idref="b"/><itemref idref="a"/></spine></package>'
            ),
            "OEBPS/one.xhtml": "<html><body><h1>One</h1><p>first</p></body></html>",
            "OEBPS/two.xhtml": "<html><head><title>x</title></head><body><h1>Two</h1><p>second</p></body></html>",
        },
    )
    text, failure = documents.extract(path, max_chars=1000)
    assert failure == "" and text.index("Two") < text.index("One")
    assert "x\n" not in text  # the <title> is not text of the book


def test_an_rtf_is_read_with_accents_and_unicode(tmp_path: Path) -> None:
    rtf = (
        r"{\rtf1\ansi\deff0{\fonttbl{\f0 Arial;}}{\*\generator Foo;}"
        r"Perch\'e9 caff\'e8\par \u8364?5 {\b bold}\par}"
    )
    path = tmp_path / "a.rtf"
    path.write_text(rtf, encoding="latin-1")
    text, failure = documents.extract(path, max_chars=1000)
    assert failure == ""
    assert "Perché caffè" in text and "€5 bold" in text
    assert "Arial" not in text and "Foo" not in text


def test_an_xlsx_resolves_shared_strings_and_sheet_names(tmp_path: Path) -> None:
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    path = make_zip(
        tmp_path / "a.xlsx",
        {
            "xl/workbook.xml": (
                f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
                '<sheet name="Prices" sheetId="1" r:id="rId1"/></sheets></workbook>'
            ),
            "xl/_rels/workbook.xml.rels": (
                '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>'
            ),
            "xl/sharedStrings.xml": f'<sst xmlns="{main}"><si><t>apple</t></si></sst>',
            "xl/worksheets/sheet1.xml": (
                f'<worksheet xmlns="{main}"><sheetData><row>'
                '<c t="s"><v>0</v></c><c><v>3.5</v></c></row></sheetData></worksheet>'
            ),
        },
    )
    text, failure = documents.extract(path, max_chars=1000)
    assert failure == "" and "[Sheet: Prices]" in text and "apple | 3.5" in text


def test_a_pptx_is_read_slide_by_slide(tmp_path: Path) -> None:
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    slide = lambda t: f'<sld xmlns:a="{a}"><a:p><a:r><a:t>{t}</a:t></a:r></a:p></sld>'  # noqa: E731
    path = make_zip(
        tmp_path / "a.pptx",
        {
            "ppt/slides/slide2.xml": slide("second"),
            "ppt/slides/slide10.xml": slide("tenth"),
            "ppt/slides/slide1.xml": slide("first"),
        },
    )
    text, failure = documents.extract(path, max_chars=1000)
    assert failure == ""
    assert text.index("first") < text.index("second") < text.index("tenth")
    assert "[Slide 10]" in text


def test_html_and_plain_text_are_read(tmp_path: Path) -> None:
    page = tmp_path / "a.html"
    page.write_text(
        "<html><head><style>x{}</style></head><body><h1>T</h1><p>Hi</p><script>no()</script></body></html>"
    )
    text, failure = documents.extract(page, max_chars=1000)
    assert failure == "" and text.split() == ["T", "Hi"]
    note = tmp_path / "n.md"
    note.write_text("# title\nbody", encoding="utf-8")
    assert documents.extract(note, max_chars=1000) == ("# title\nbody", "")


def test_a_broken_archive_is_an_error_text(tmp_path: Path) -> None:
    for name in ("a.odt", "a.epub", "a.xlsx", "a.pptx"):
        path = tmp_path / name
        path.write_bytes(b"not a zip")
        text, failure = documents.extract(path, max_chars=1000)
        assert text == "" and "failed" in failure or "not a" in failure


def test_an_archive_member_that_expands_past_the_limit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fmt = documents.formats
    monkeypatch.setattr(fmt, "MAX_MEMBER_BYTES", 100)
    path = make_zip(tmp_path / "bomb.odt", {"content.xml": "<a>" + "x" * 5000 + "</a>"})
    text, failure = fmt.extract_odf(path)
    assert text == "" and "too large" in failure


# -- a long text comes in parts, with a cursor ------------------------------------------------------


def test_a_window_cuts_at_a_paragraph_when_one_is_near_the_end() -> None:
    text = ("a" * 90 + "\n\n") * 5
    part = documents.window(text, 0, 100)
    assert part["content"] == "a" * 90 + "\n\n" and part["next_offset"] == 92
    assert part["total_chars"] == len(text) and part["parts_left"] == 4
    assert documents.window("short", 0, 100)["next_offset"] is None
    # no break near the end: a hard cut
    assert documents.window("x" * 250, 0, 100)["next_offset"] == 100


def test_parts_put_back_together_are_the_whole_text(tmp_path: Path) -> None:
    import zipfile

    paragraphs = [f"Paragraph {n}: " + "word " * 40 for n in range(1, 61)]
    body = (
        f"<office:document-content {ODF_NS}><office:body><office:text>"
        + "".join(f"<text:p>{p}</text:p>" for p in paragraphs)
        + "</office:text></office:body></office:document-content>"
    )
    path = tmp_path / "novel.odt"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("content.xml", body)
    whole, failure = documents.extract(path, max_chars=10_000_000)
    assert failure == "" and len(whole) > 12_000

    pieces: list[str] = []
    offset, lefts = 0, []
    for _ in range(50):
        answer = ext.read_text(path, {"max_chars": 3000, "offset": offset})
        assert answer["status"] == "ok"
        data = answer["data"]
        pieces.append(data["content"])
        lefts.append(data["parts_left"])
        if data["next_offset"] is None:
            break
        assert f"offset={data['next_offset']}" in answer["message"]
        offset = data["next_offset"]
    assert "".join(pieces) == whole  # nothing lost, nothing read twice
    assert lefts == sorted(lefts, reverse=True) and lefts[-1] == 0
    assert (
        ext.read_text(path, {"max_chars": 3000})["data"]["total_parts"]
        == data["total_parts"]
    )


def test_an_offset_past_the_end_is_an_error_and_the_default_part_is_small(
    tmp_path: Path,
) -> None:
    note = tmp_path / "n.txt"
    note.write_text("word " * 6000)  # 30000 characters
    answer = ext.read_text(note, {})
    assert answer["data"]["chars"] <= 12_000 and answer["data"]["next_offset"]
    late = ext.read_text(note, {"offset": 99_999})
    assert late["status"] == "error" and "past the end" in late["message"]


def test_the_text_is_read_once_for_all_its_parts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    documents._cache.clear()  # noqa: SLF001 - an earlier test read the same text
    note = tmp_path / "n.txt"
    note.write_text("word " * 6000)
    calls = []
    real = documents.extract
    monkeypatch.setattr(
        documents, "extract", lambda *a, **k: calls.append(1) or real(*a, **k)
    )
    first = ext.read_text(note, {})
    copy = tmp_path / "other_name.txt"  # the Core hands every call a fresh copy
    copy.write_bytes(note.read_bytes())
    second = ext.read_text(copy, {"offset": first["data"]["next_offset"]})
    assert second["status"] == "ok" and len(calls) == 1
