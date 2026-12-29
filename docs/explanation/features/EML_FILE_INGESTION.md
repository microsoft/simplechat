# EML File Ingestion

Implemented in version: **1.0.488**

Tracking issue: microsoft/simplechat#2464, part of #2238

## Overview

SimpleChat accepts emails saved as `.eml`, the internet message format that Outlook on the web, Outlook for Mac, Apple Mail, Thunderbird, Gmail and most mail archives export. They work wherever Outlook `.msg` files do: personal, group and public workspaces, chat in the V2 interface, search, and the [knowledge graph](KNOWLEDGE_GRAPH.md).

Dependencies: Python's standard `email` package and BeautifulSoup, which is already installed. The knowledge graph reads an email's structure only when the original file is stored, which needs enhanced citations at upload.

## Technical specifications

| Part | Where |
|---|---|
| Accepted extensions | `EMAIL_EXTENSIONS` in `config.py`; `CHAT_UPLOAD_ACCEPT` in `application/v2_ui/src/lib/chatUploads.ts` |
| Opening a file, decoding headers, finding the body and attachments | `functions_email_eml.py` |
| Indexed text | `extract_eml_text` in `functions_content.py` |
| Workspace processing | `process_msg` in `functions_documents.py`, for both formats |
| Knowledge graph record | `read_eml_message` in `functions_knowledge_graph_email.py` |

**The file decides, not its name.** `extract_email_text` and `read_email_message` check what the file holds. An Outlook file named `.eml` is read as an Outlook file, and an internet message named `.msg` as an internet message.

**Indexed text.** The lines `Subject`, `From`, `To`, `Cc` and `Message-Id`, then the body, as for `.msg`. People are written as `Name <address>`. Encoded headers and bodies are decoded; a missing or wrong character set falls back to UTF-8, then to Windows-1252.

**Body.** All plain-text parts of the message in order. When there are none, the HTML parts without scripts, styles and markup.

**Attachments.** Named for the knowledge graph with type and size, and never opened. An attached email is one attachment. Attachment names are not part of the indexed text.

**Limits.** 2,000 parts, 20 levels of nesting and 1,000,000 characters for one header. The knowledge graph takes at most 5,000 recipients and 1,000 attachments. The upload size limit applies to the file.

**Settings.** The chunk size for `msg` applies to `.eml` too. There is no new setting.

## Usage

1. Save an email as `.eml` from your mail program.
2. Upload it to a workspace, or attach it to a message in the V2 chat.
3. Search it, ask about it or cite it like any other document.

A file that is not an email fails with "The file is not a readable email message."

## Testing and validation

- `functional_tests/test_eml_file_upload_support.py`: text, decoding, damaged files and upload wiring.
- `functional_tests/test_knowledge_graph_eml_structure.py`: the graph record, attachments, threads and mailboxes across the two formats, and that stored `.msg` files are not read again.

## Known limitations

- Attached files are not indexed. Upload them separately.
- Blind-copied recipients, when a file names them, are in the knowledge graph and not in the indexed text, as for `.msg`.
- The body of an encrypted email cannot be read. Its header lines are indexed.
- See **Known limits between the formats** in [Knowledge Graph](KNOWLEDGE_GRAPH.md) for emails that cannot join a thread or mailbox across `.msg` and `.eml`.
