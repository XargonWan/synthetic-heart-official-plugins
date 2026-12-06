"""The document skill: its manifest, its reading of a real PDF and DOCX, and the actions through a
fake ``ctx``. Nothing here reaches SyntH or the network."""

from __future__ import annotations

import asyncio
import importlib
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from core.extensions.actions import clean_specs
from core.extensions.manifest import load_manifest

SRC = Path(__file__).resolve().parent.parent
MANIFEST = load_manifest(SRC / "synth-extension.toml")
_NAMES = ("documents", "ext_main")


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
    assert set(MANIFEST.permissions.capabilities) == {"log", "actions.provide"}
    assert not MANIFEST.permissions.network  # it reads a file it is given, nothing else
    assert (SRC / "guide.md").is_file() and (SRC / "icon.svg").is_file()


def test_it_never_imports_syntH() -> None:
    for name in ("documents.py", "ext_main.py"):
        text = (SRC / name).read_text(encoding="utf-8")
        assert not re.search(
            r"^\s*(from|import)\s+(core|plugins|interface|engines)\b", text, re.M
        )


def test_the_actions_are_the_manifests_and_take_a_file() -> None:
    names = tuple(MANIFEST.provides.actions)
    assert set(ext.SPECS) == set(names)
    clean = clean_specs(ext.SPECS, names)
    for name in names:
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
        ("a.txt", b"plain text", "unsupported"),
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

        self.actions, self.log = Actions(), Log()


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
