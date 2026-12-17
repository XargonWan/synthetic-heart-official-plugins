# Document Skill

Lets the synth read the content of a document (**PDF, DOCX, ODT, EPUB, RTF, XLSX, PPTX, HTML or a text file**), split it into its chapters so it can act on
each part separately (summarise, quote, send one spoken message per chapter), and read it aloud on
the avatar.

## Actions

| Action | Purpose |
|--------|---------|
| `document_extract_text` | The text of a document, with page markers. |
| `document_list_sections` | The document split into its chapters, each with a title and its text. |
| `document_read_on_avatar` | Read the document aloud on the avatar, chapter after chapter. |
| `document_reading_status` | Where the reading is: how far, whether it is paused, why it stopped. |
| `document_stop_reading` | Stop that reading. |

The synth names the file by its path; SyntH checks that the path is one it may read and gives the
extension a copy, which is removed when the action ends. The extension never sees any other file.

## How chapters are found

Never by words, so documents in any language work.

* **The PDF's own bookmarks**, when it has them (`split` = `auto`, the default, or `outline`): each
  bookmark owns the pages up to the next one, and the pages before the first are an introduction.
* **The shape of the text** otherwise (or with `split` = `shape`, and for DOCX): numbered headings
  and short standalone lines.

`document_list_sections` also takes `max_sections` and `max_section_chars`: a chapter longer than
that is cut, at a paragraph or sentence, into parts titled `Title (part 2/3)`.

A scanned PDF with no text layer has nothing to read.

## Long documents

A long text comes in parts of 12000 characters (`max_chars` up to 55000). Each answer says
`offset`, `next_offset`, `total_parts` and `parts_left`: pass `next_offset` as `offset` to go on.
The synth therefore knows how long the rest will take and says so before it starts. Reading is
by characters, so the same cursor works for every format; a PDF can still be limited to pages
with `page_start` and `page_end`. What is not built yet is a reading that keeps notes of the
whole work: see `docs/plugin_platform/document_study_design.rst` in the Core.

## Formats

| Format | Read as |
|--------|---------|
| PDF | the text layer, with `[Page N]` markers (`pypdf`) |
| DOCX | the paragraphs (`python-docx`) |
| ODT, ODS, ODP | `content.xml`: headings, paragraphs, table rows; a spreadsheet's sheets as `[Sheet: name]`; footnotes and comments are left out |
| EPUB | the chapters in the order of the book's spine |
| RTF | the text, with accents and Unicode; fonts, styles and pictures are skipped |
| XLSX | each sheet as `[Sheet: name]`, one line per row |
| PPTX | `[Slide N]`, then one line per paragraph |
| HTML, TXT, MD, CSV, TSV, JSON, XML, LOG, YAML, INI, TOML | the text |

Everything but PDF and DOCX needs only the Python standard library. The old binary formats
(DOC, XLS, PPT) are not read: save them as DOCX, XLSX or PPTX first. An archive member is read up
to a size limit, so a booby-trapped file cannot fill the memory.

## Reading a document aloud

**In a chat, as voice messages** (this replaces the old PDF Voice plugin). Send the synth the file
and ask, for example: *"Read this PDF to me, one voice message per chapter."* The synth calls
`document_list_sections` (with `max_section_chars` for long chapters), then sends each chapter with
`send_message` and `send_as_voice` on: SyntH makes the speech with the voice engine you chose and
delivers it as a voice message (Telegram, Matrix and Discord show the player), to any chat.
Everything goes through Vox, so a voice message sent to a chat is also heard on the WebUI where
the avatar is shown, as any spoken reply is.

**On the avatar.** Ask: *"Read this document on the avatar."* The synth calls
`document_read_on_avatar` and the avatar speaks it part after part, with lip-sync, for everyone
watching the stage. This path plays the Vox clip on the avatar **only**, with no chat involved,
so with nobody having the WebUI open the action says so, and from a chat the voice messages above
are the better request (they reach the chat and the avatar). It starts at once; say *"stop reading"* to stop it. A
new reading replaces the one going on, and it ends by itself when nobody is watching the stage.

**It pauses and asks.** A reading never runs on unattended: it stops at the end of a chapter, or
after about 6,000 characters if the chapter is longer, and the synth asks you whether to go on.
Say yes and it continues from where it stopped (`skip_parts` in `document_read_on_avatar`, or
`first_section` for the next chapter); `document_reading_status` tells where it is. A reading is
at most 80 parts of about 1,500 characters; for a longer document ask for a range of chapters
(`first_section`, `last_section`). It uses the synth's voice; `engine` picks another one.

## Settings

| Setting | Default | Safety | Purpose |
|---------|---------|--------|---------|
| `DOCUMENT_READ_CONTINUOUS` | off | unsafe | Read without pausing, as far as 300 parts in one go. Leave it off unless you are watching: it makes the synth keep speaking with nobody asking. |
| `DOCUMENT_READ_PAUSE_CHARS` | 6000 | unsafe | Also pause after about this many characters inside a chapter (0: only at the end of a chapter). |

Turn the extension off or uninstall it from Plugins.
