"""Reading the common document formats that need nothing but the standard library.

OpenDocument (ODT, ODS, ODP), EPUB, RTF, XLSX, PPTX, HTML and plain text. PDF and DOCX stay
in :mod:`documents` (they need a bundled library). Every reader returns ``(text, error)`` and
never raises: the model reads the error.

**Structural, not keyword-based**: headings are told by the format's own markup (``text:h``,
``<h1>``...), never by words.

Archives come from people the synth does not know, so a member is read only up to
:data:`MAX_MEMBER_BYTES` and never trusted for its declared size alone.
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from posixpath import dirname, join, normpath
from xml.etree import ElementTree as ET

#: The most one archive member may expand to. A document is text: more than this is a bomb.
MAX_MEMBER_BYTES = 120 * 1024 * 1024
#: Reading stops once this much text was gathered; the caller cuts to its own limit anyway.
GATHER_CHARS = 4_000_000

NS_TEXT = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
NS_TABLE = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
NS_OFFICE = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _member(archive: zipfile.ZipFile, name: str) -> bytes:
    """One member's bytes, bounded while reading (a lying header cannot widen it)."""
    info = archive.getinfo(name)
    if info.file_size > MAX_MEMBER_BYTES:
        raise ValueError(f"{name} is too large to read ({info.file_size} bytes)")
    with archive.open(info) as handle:
        data = handle.read(MAX_MEMBER_BYTES + 1)
    if len(data) > MAX_MEMBER_BYTES:
        raise ValueError(f"{name} is too large to read")
    return data


def _xml(archive: zipfile.ZipFile, name: str) -> ET.Element:
    return ET.fromstring(_member(archive, name))


# -- OpenDocument -----------------------------------------------------------------------------


def _odf_inline(element: ET.Element) -> str:
    """The text of a paragraph or heading: spaces, tabs and breaks as the format says them."""
    parts = [element.text or ""]
    for child in element:
        tag = _local(child.tag)
        if tag == "s":
            parts.append(" " * int(child.get(f"{{{NS_TEXT}}}c", "1") or 1))
        elif tag == "tab":
            parts.append("\t")
        elif tag == "line-break":
            parts.append("\n")
        elif tag in ("note", "annotation"):
            pass  # footnotes and comments are not the running text
        else:
            parts.append(_odf_inline(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _odf_blocks(element: ET.Element, out: list[str], *, sheets: bool) -> None:
    for child in element:
        if sum(len(line) for line in out) > GATHER_CHARS:
            return
        tag = _local(child.tag)
        if tag in ("p", "h"):
            text = _odf_inline(child).strip()
            if not text:
                continue
            if tag == "h":
                out.extend(["", text, ""])
            else:
                out.append(text)
        elif tag == "table-row":
            cells = []
            for cell in child:
                if _local(cell.tag) not in ("table-cell", "covered-table-cell"):
                    continue
                cells.append(
                    " ".join(
                        _odf_inline(p).strip()
                        for p in cell.iter()
                        if _local(p.tag) in ("p", "h")
                    ).strip()
                )
            if any(cells):
                out.append(" | ".join(cells).rstrip(" |"))
        elif tag == "table" and sheets:
            name = child.get(f"{{{NS_TABLE}}}name", "")
            out.extend(["", f"[Sheet: {name}]" if name else "[Sheet]"])
            _odf_blocks(child, out, sheets=sheets)
        else:
            _odf_blocks(child, out, sheets=sheets)


def extract_odf(path: Path) -> tuple[str, str]:
    """``(text, error)`` of an OpenDocument text, spreadsheet or presentation."""
    try:
        with zipfile.ZipFile(path) as archive:
            root = _xml(archive, "content.xml")
    except KeyError:
        return "", "not an OpenDocument file (no content.xml)"
    except (zipfile.BadZipFile, ET.ParseError, ValueError, OSError) as exc:
        return "", f"opendocument text extraction failed: {exc}"
    body = root.find(f"{{{NS_OFFICE}}}body")
    out: list[str] = []
    _odf_blocks(
        body if body is not None else root,
        out,
        sheets=path.suffix.lower() in (".ods", ".ots"),
    )
    return _tidy(out, "opendocument")


def _tidy(lines: list[str], kind: str) -> tuple[str, str]:
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if not text:
        return "", f"{kind} contains no extractable text"
    return text, ""


# -- HTML, and EPUB which is HTML in a box ------------------------------------------------------

_BLOCKS = {
    "p", "div", "br", "li", "tr", "section", "article", "blockquote", "pre", "ul", "ol",
    "table", "header", "footer", "figure", "figcaption", "dt", "dd",
}  # fmt: skip
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_HIDDEN = {"script", "style", "head", "title", "svg", "noscript"}


class _Text(HTMLParser):
    """HTML as lines: blocks on their own line, a heading with a blank line around it."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _HIDDEN:
            self.hidden += 1
        elif tag in _HEADINGS:
            self.parts.append("\n\n")
        elif tag in _BLOCKS:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _HIDDEN:
            self.hidden = max(0, self.hidden - 1)
        elif tag in _HEADINGS:
            self.parts.append("\n\n")
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


def html_text(markup: str) -> str:
    parser = _Text()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed markup: keep what was read
        pass
    lines = [
        re.sub(r"[ \t]+", " ", line).strip()
        for line in "".join(parser.parts).split("\n")
    ]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16"):
        try:
            return data.decode(encoding)
        except UnicodeError:
            continue
    return data.decode("latin-1", errors="replace")


def extract_html(path: Path) -> tuple[str, str]:
    try:
        data = path.read_bytes()[:MAX_MEMBER_BYTES]
    except OSError as exc:
        return "", f"cannot read file: {exc}"
    text = html_text(_decode(data))
    return (text, "") if text else ("", "html contains no extractable text")


def extract_epub(path: Path) -> tuple[str, str]:
    """``(text, error)`` of an EPUB, chapters in reading order (the package's spine)."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            ordered: list[str] = []
            try:
                container = _xml(archive, "META-INF/container.xml")
                rootfile = next(
                    e for e in container.iter() if _local(e.tag) == "rootfile"
                )
                opf_path = rootfile.get("full-path", "")
                opf = _xml(archive, opf_path)
                base = dirname(opf_path)
                manifest = {
                    e.get("id", ""): e.get("href", "")
                    for e in opf.iter()
                    if _local(e.tag) == "item"
                }
                for ref in (e for e in opf.iter() if _local(e.tag) == "itemref"):
                    href = manifest.get(ref.get("idref", ""), "")
                    if href:
                        ordered.append(normpath(join(base, href.split("#")[0])))
            except (KeyError, StopIteration, ET.ParseError):
                ordered = []
            if not ordered:  # no usable package: every page, in name order
                ordered = sorted(
                    n for n in names if n.lower().endswith((".xhtml", ".html", ".htm"))
                )
            chunks: list[str] = []
            gathered = 0
            for name in ordered:
                if name not in names:
                    continue
                text = html_text(_decode(_member(archive, name)))
                if text:
                    chunks.append(text)
                    gathered += len(text)
                if gathered > GATHER_CHARS:
                    break
    except (zipfile.BadZipFile, ValueError, OSError) as exc:
        return "", f"epub text extraction failed: {exc}"
    return _tidy(["\n\n".join(chunks)], "epub")


# -- RTF ----------------------------------------------------------------------------------------

_RTF_SKIP = {
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "header", "footer", "footerl",
    "footerr", "headerl", "headerr", "footnote", "object", "themedata", "datastore",
    "listtable", "listoverridetable", "rsidtbl", "latentstyles", "fldinst", "xmlnstbl",
    "revtbl", "generator", "colorschememapping",
}  # fmt: skip
_RTF_CHARS = {
    "emdash": "\u2014", "endash": "\u2013", "bullet": "\u2022", "lquote": "\u2018",
    "rquote": "\u2019", "ldblquote": "\u201c", "rdblquote": "\u201d", "emspace": " ",
    "enspace": " ", "tab": "\t",
}  # fmt: skip
_RTF_WORD = re.compile(r"([a-zA-Z]+)(-?\d+)? ?")


def rtf_text(data: str) -> str:
    out: list[str] = []
    stack: list[bool] = []
    skip = False
    unicode_skip = 1
    pending_skip = 0
    i, n = 0, len(data)
    while i < n:
        char = data[i]
        if char == "{":
            stack.append(skip)
            i += 1
        elif char == "}":
            skip = stack.pop() if stack else False
            i += 1
        elif char == "\\":
            i += 1
            if i >= n:
                break
            nxt = data[i]
            if nxt in "\\{}":
                if not skip and not pending_skip:
                    out.append(nxt)
                pending_skip = max(0, pending_skip - 1)
                i += 1
            elif nxt == "'":
                code = data[i + 1 : i + 3]
                i += 3
                if pending_skip:
                    pending_skip -= 1
                elif not skip:
                    try:
                        out.append(
                            bytes([int(code, 16)]).decode("cp1252", errors="replace")
                        )
                    except ValueError:
                        pass
            elif nxt == "*":
                skip = True
                i += 1
            elif nxt in "~-_":
                if not skip:
                    out.append({"~": " ", "-": "", "_": "-"}[nxt])
                i += 1
            else:
                match = _RTF_WORD.match(data, i)
                if not match:
                    i += 1
                    continue
                word, param = match.group(1), match.group(2)
                i = match.end()
                if word in _RTF_SKIP:
                    skip = True
                elif skip:
                    continue
                elif word in ("par", "line", "sect", "page"):
                    out.append("\n")
                elif word == "row":
                    out.append("\n")
                elif word == "cell":
                    out.append(" | ")
                elif word in _RTF_CHARS:
                    out.append(_RTF_CHARS[word])
                elif word == "uc" and param is not None:
                    unicode_skip = max(0, int(param))
                elif word == "u" and param is not None:
                    code = int(param)
                    out.append(chr(code + 65536 if code < 0 else code))
                    pending_skip = unicode_skip
        elif char in "\r\n":
            i += 1
        else:
            if pending_skip:
                pending_skip -= 1
            elif not skip:
                out.append(char)
            i += 1
    text = "".join(out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def extract_rtf(path: Path) -> tuple[str, str]:
    try:
        data = path.read_bytes()[:MAX_MEMBER_BYTES].decode("latin-1")
    except OSError as exc:
        return "", f"cannot read file: {exc}"
    if not data.lstrip().startswith("{\\rtf"):
        return "", "not an RTF file"
    text = rtf_text(data)
    return (text, "") if text else ("", "rtf contains no extractable text")


# -- Office Open XML spreadsheets and presentations ------------------------------------------------


def extract_xlsx(path: Path) -> tuple[str, str]:
    """``(text, error)`` of an XLSX: each sheet as ``[Sheet: name]`` and one line per row."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            shared: list[str] = []
            if "xl/sharedStrings.xml" in names:
                for item in _xml(archive, "xl/sharedStrings.xml"):
                    shared.append(
                        "".join(
                            t.text or "" for t in item.iter() if _local(t.tag) == "t"
                        )
                    )
            workbook = _xml(archive, "xl/workbook.xml")
            rels = {
                e.get("Id", ""): e.get("Target", "")
                for e in _xml(archive, "xl/_rels/workbook.xml.rels")
            }
            lines: list[str] = []
            for sheet in (e for e in workbook.iter() if _local(e.tag) == "sheet"):
                target = rels.get(sheet.get(f"{{{NS_REL}}}id", ""), "")
                if not target:
                    continue
                name = (
                    normpath(target.lstrip("/"))
                    if target.startswith("/")
                    else normpath(join("xl", target))
                )
                if name not in names:
                    continue
                lines.extend(["", f"[Sheet: {sheet.get('name', '')}]"])
                for row in _xml(archive, name).iter(f"{{{NS_MAIN}}}row"):
                    cells = [_xlsx_cell(c, shared) for c in row.iter(f"{{{NS_MAIN}}}c")]
                    if any(cells):
                        lines.append(" | ".join(cells).rstrip(" |"))
                    if sum(len(x) for x in lines) > GATHER_CHARS:
                        break
    except KeyError:
        return "", "not an XLSX file"
    except (zipfile.BadZipFile, ET.ParseError, ValueError, OSError) as exc:
        return "", f"xlsx text extraction failed: {exc}"
    return _tidy(lines, "xlsx")


def _xlsx_cell(cell: ET.Element, shared: list[str]) -> str:
    kind = cell.get("t", "")
    if kind == "inlineStr":
        return "".join(
            t.text or "" for t in cell.iter() if _local(t.tag) == "t"
        ).strip()
    value = cell.find(f"{{{NS_MAIN}}}v")
    if value is None or value.text is None:
        return ""
    if kind == "s":
        try:
            return shared[int(value.text)].strip()
        except (ValueError, IndexError):
            return ""
    if kind == "b":
        return "TRUE" if value.text.strip() == "1" else "FALSE"
    return value.text.strip()


def extract_pptx(path: Path) -> tuple[str, str]:
    """``(text, error)`` of a PPTX: ``[Slide N]`` then one line per paragraph."""
    try:
        with zipfile.ZipFile(path) as archive:
            slides = sorted(
                (int(m.group(1)), n)
                for n in archive.namelist()
                if (m := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", n))
            )
            if not slides:
                return "", "not a PPTX file (no slides)"
            lines: list[str] = []
            for number, name in slides:
                lines.extend(["", f"[Slide {number}]"])
                for para in _xml(archive, name).iter(f"{{{NS_A}}}p"):
                    text = "".join(
                        t.text or "" for t in para.iter(f"{{{NS_A}}}t")
                    ).strip()
                    if text:
                        lines.append(text)
                if sum(len(x) for x in lines) > GATHER_CHARS:
                    break
    except (zipfile.BadZipFile, ET.ParseError, ValueError, OSError) as exc:
        return "", f"pptx text extraction failed: {exc}"
    return _tidy(lines, "pptx")


# -- plain text -----------------------------------------------------------------------------------


def extract_plain(path: Path) -> tuple[str, str]:
    try:
        data = path.read_bytes()[:MAX_MEMBER_BYTES]
    except OSError as exc:
        return "", f"cannot read file: {exc}"
    text = _decode(data).strip()
    return (text, "") if text else ("", "file is empty")


PLAIN_SUFFIXES = (
    ".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".xml", ".log",
    ".yaml", ".yml", ".ini", ".toml",
)  # fmt: skip

#: Suffix to reader. PDF and DOCX are in ``documents`` (they need a library).
READERS: dict[str, Callable[[Path], tuple[str, str]]] = {
    **dict.fromkeys((".odt", ".ott", ".ods", ".ots", ".odp", ".otp"), extract_odf),
    **dict.fromkeys((".html", ".htm", ".xhtml"), extract_html),
    ".epub": extract_epub,
    ".rtf": extract_rtf,
    **dict.fromkeys((".xlsx", ".xlsm"), extract_xlsx),
    **dict.fromkeys((".pptx", ".pptm"), extract_pptx),
    **dict.fromkeys(PLAIN_SUFFIXES, extract_plain),
}

#: What :func:`documents.extract` says it can read, for the error the model reads.
SUPPORTED = ".pdf, .docx, .odt, .ods, .odp, .epub, .rtf, .xlsx, .pptx, .html, .txt, .md, .csv, .json"
