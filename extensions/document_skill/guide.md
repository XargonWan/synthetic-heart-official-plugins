# Document Skill

Lets the synth read the content of a **PDF or DOCX** and split it into its chapters, so it can act
on each part separately: summarise a chapter, quote it, or send one spoken message per chapter
(with the document's text in `send_message` and `send_as_voice` on).

## Actions

| Action | Purpose |
|--------|---------|
| `document_extract_text` | The text of a document, with page markers. |
| `document_list_sections` | The document split into its chapters, each with a title and its text. |

The synth names the file by its path; SyntH checks that the path is one it may read and gives the
extension a copy, which is removed when the action ends. The extension never sees any other file.

Chapters are found by the **shape** of the text (numbered headings, short standalone lines), not by
words, so documents in any language work. A scanned PDF with no text layer has nothing to read.

## Settings

None. Turn it off or uninstall it from Plugins.
