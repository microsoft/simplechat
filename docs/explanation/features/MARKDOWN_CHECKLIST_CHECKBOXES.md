# Markdown Checklist Checkboxes

## Overview

Replies often contain markdown checklists:

```markdown
- [ ] Draft the outline
- [x] Book the room
```

The chat already drew these as checkboxes, but they were read-only. They can now be ticked and cleared, each click is saved to the message, and the checklist carries through to Word, PowerPoint, PDF and email exports.

**Version implemented:** 0.261.545

**Dependencies:** marked (GFM task lists, classic chat), react-markdown with remark-gfm (V2 chat), markdown2 and python-docx (Word export), python-pptx (PowerPoint export), PyMuPDF Story (PDF export).

## Technical Specifications

### Where the state lives

The state is stored in the message's markdown itself. Ticking a box changes `- [ ]` to `- [x]` in the stored `content` of the assistant message. Because of that:

- reloading the conversation shows the saved state;
- the copy button copies the updated markdown;
- every export reads the same text, with no separate field to merge in.

Only one character changes (a space and an `x` swap places), so the content keeps its length and the character offsets that masking stores beside it stay valid.

### Shared helper — `functions_markdown_task_lists.py`

| Function | Purpose |
|----------|---------|
| `find_task_list_items(content)` | Lists every checklist item outside fenced code, with the offset of its state character, its state and its label. Bullet, numbered and block-quoted items count; a bare `- [ ]` with no text does not (it renders as text in chat too). |
| `set_task_list_item_state(content, index, checked, label, total)` | Returns the content with one item set. Raises `TaskListItemError` (with a `code`) when the request names no item. |
| `render_task_list_markers_as_glyphs(content)` | Replaces each marker with ☐ or ☑ for exports. |
| `split_task_glyph(text)` | Reads the state back from a glyph, for the Word export. |

The chat shows a reply after several client-side transforms (citations, charts, diagrams, maths), so a rendered checkbox's position can differ from its position in the markdown. The browser therefore sends three things, and the server uses them in this order:

1. The **position** among the reply's checkboxes, accepted when the label at that position matches.
2. The **label** (compared as letters and digits only, so markdown emphasis and links do not matter), which picks the item when the positions disagree. Items that share a label are told apart by the nearest position.
3. The **count** of checkboxes the browser saw. When it equals the number of items in the markdown, the position is trusted even if the label was transformed (for example a citation turned into a link).

If none of these points at an item, the request is refused with `409` and the click is undone in the browser.

### API

`POST /api/message/<message_id>/task-item`

```json
{
  "conversation_id": "…",
  "index": 0,
  "checked": true,
  "label": "Draft the outline",
  "total": 2
}
```

| Status | Meaning |
|--------|---------|
| 200 | Saved. Returns `{"success": true, "message_id": "…", "checked": true}`. |
| 400 | Missing `conversation_id`, malformed values, or a message that is not an assistant reply. |
| 403 / 404 | The caller cannot act in the conversation, or the message does not exist there. |
| 409 | The item could not be matched (`task_item_not_found`, `no_task_items`), the message changed while saving (`message_changed`), or it was retracted (`message_locked`). |

The route carries `@swagger_route(security=get_auth_security())`, `@login_required` and `@user_required`, authorizes the conversation the same way the diagram visual-style route does, and saves through `persist_chat_reply`, which keeps its ETag check and never overwrites a retracted reply.

### Classic chat — `static/js/chat/chat-task-lists.js`

- `enableTaskListCheckboxes(messageDiv)` runs after an assistant reply is rendered, and again after masking restores its content. It enables the checkboxes, labels them for screen readers and listens for changes on the message.
- Clicks on one message are saved one at a time, since each save replaces the whole message.
- After a save, the copy button's hidden markdown and the masking snapshot are updated so neither brings back the old state.
- Checkboxes stay read-only in a reply that has no saved id yet (while it streams) and in shared conversations, whose messages are stored elsewhere.
- `chats.css` drops the bullet for checklist items so the checkbox takes its place.

### V2 chat — `application/v2_ui/src/lib/taskLists.ts`

- `rehypeTaskListItems` runs in `AssistantMarkdown`'s rehype pipeline and stamps each checklist box with its position, its label (the list item's own text, without nested lists) and the reply's box count. Like `rehypeRichBlockIndex` for diagrams, it numbers the tree the renderer is about to show rather than scanning text.
- `AssistantMarkdown` renders a stamped box as a controlled checkbox. It is clickable only when the caller passes `onToggleTaskItem`; `MessageList` does that for assistant replies in the open personal conversation, and never while a reply streams.
- `chatStore.setTaskListItem` changes the box at once by rewriting the message's `content` with `setTaskListItemInMarkdown` (the same matching as the server), saves through `setMessageTaskItem` (`lib/endpoints.ts`), runs one save at a time per message, and on a refused save puts the box back and shows the server's reason in a toast.
- Checklist items drop their bullet (`[&_li.task-list-item]:list-none`) so the box takes its place.

### Exports

| Export | Result |
|--------|--------|
| Word (per message) | Each list item becomes a Word checkbox content control (`w14:checkbox`), ticked or not, that the reader can still click in Word. A checklist inside a block quote is flattened to text like the rest of the quote, so it keeps a ☐/☑ glyph. |
| PowerPoint (per message) | Bullets read `☐ Item` / `☑ Item`. |
| PDF (conversation export) | Items read `☐ Item` / `☑ Item`; PyMuPDF draws the glyphs with its built-in Noto Sans Symbols 2 fallback. |
| Email draft | Items read `☐ Item` / `☑ Item`. |
| Markdown / JSON | Unchanged: they export the markdown, which already holds `[ ]` / `[x]`. |

### Files

- `application/single_app/functions_markdown_task_lists.py` (new)
- `application/single_app/route_backend_chats.py` — task-item route
- `application/single_app/route_backend_conversation_export.py` — glyph rendering, Word checkbox controls
- `application/single_app/static/js/chat/chat-task-lists.js` (new)
- `application/single_app/static/js/chat/chat-messages.js` — enables checkboxes after rendering
- `application/single_app/static/css/chats.css` — checklist styling
- `application/v2_ui/src/lib/taskLists.ts` (new)
- `application/v2_ui/src/components/chat/AssistantMarkdown.tsx` — clickable boxes
- `application/v2_ui/src/components/chat/MessageList.tsx` — passes the toggle for saved personal replies
- `application/v2_ui/src/stores/chatStore.ts`, `application/v2_ui/src/lib/endpoints.ts` — save action and endpoint
- `functional_tests/test_markdown_task_list_checkboxes.py` (new)
- `functional_tests/test_v2_markdown_task_list_logic.mjs` (new)

## Usage

Nothing to configure; it works in both the classic and the V2 chat. Ask for a checklist in chat (for example "give me a launch checklist with checkboxes"), tick items in the reply, and export the message to Word or PowerPoint, or the conversation to PDF.

## Testing and Validation

`functional_tests/test_markdown_task_list_checkboxes.py` covers:

- finding items outside fenced code, including nested, numbered and block-quoted items;
- setting an item by position, by label and by count, and refusing a request that names no item;
- the length-preserving rewrite;
- the route, posted through Flask against the shared in-memory container: saving, clearing, refusing an unknown item, refusing a user message and a missing conversation id;
- the Word checkbox controls and their states, the PowerPoint bullets and the PDF text;
- the classic and V2 clients' wiring.

`functional_tests/test_v2_markdown_task_list_logic.mjs` runs the V2 plugin in the real react-markdown pipeline (numbering, labels, nested and loose lists, fenced code) and checks that the V2 markdown matching agrees with the server's.

### Limitations

- Checklists in shared conversations are read-only in both clients: their messages live in the collaboration containers, which the save route does not write.
- PDF and PowerPoint show the checkbox as a glyph rather than a fillable form field.
