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

## Reading a document aloud

This replaces the old PDF Voice plugin. Send the synth the file and ask, for example: *"Read this
PDF to me, one voice message per chapter."* The synth calls `document_list_sections`, then sends
each chapter with `send_message` and `send_as_voice` on: SyntH makes the speech with the voice
engine you chose and delivers it as a voice message in the chat (Telegram, Matrix and Discord show
the player). It works in any chat, and the voice and language are the synth's own.

Tips: a very long chapter is better read in parts (`document_extract_text` takes `page_start` and
`page_end`), and `max_sections` limits how many chapters come back. Not carried over from PDF
Voice: splitting on the PDF's own bookmarks and playing the clips on the avatar.

## Settings

None. Turn it off or uninstall it from Plugins.
