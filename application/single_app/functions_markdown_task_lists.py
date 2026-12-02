# functions_markdown_task_lists.py
"""Read and change the GitHub-style task list items (``- [ ]`` / ``- [x]``) in message markdown.

A reply that contains a task list shows checkboxes in chat. Ticking one rewrites the marker in
the stored message content, so the state lives in the markdown itself: reloading the chat,
copying the message and every export (Word, PowerPoint, PDF, email) all read the same text.

The rewrite swaps one character (`` `` <-> ``x``), so the content keeps its length and any
character offsets stored beside it (masked ranges) stay valid.

The chat renders the markdown through several client-side transforms before it reaches the
browser, so the browser identifies an item by its position among the rendered checkboxes, its
visible label and how many checkboxes it saw. ``set_task_list_item_state`` uses all three to
find the matching marker and refuses, with a typed error, when they do not point at one.
"""

import re
from typing import Any, Dict, List, Optional

TASK_CHECKED_GLYPH = '☑'    # BALLOT BOX WITH CHECK
TASK_UNCHECKED_GLYPH = '☐'  # BALLOT BOX

# A list item (bullet or ordered), optionally inside block quotes, whose text opens with a
# task marker followed by whitespace and some text. A bare ``- [ ]`` renders as literal text in
# the chat (marked) and on GitHub, so it is not an item here either.
_TASK_ITEM_PATTERN = re.compile(
    r'^(?P<prefix>[ \t]*(?:>[ \t]*)*(?:[-*+]|\d{1,9}[.)])[ \t]+)'
    r'\[(?P<state>[ xX])\]'
    r'(?P<rest>[ \t]+\S.*)$'
)
_FENCE_PATTERN = re.compile(r'^[ \t]*(?:>[ \t]*)*(?P<fence>`{3,}|~{3,})')
_LABEL_NOISE_PATTERN = re.compile(r'[\W_]+', re.UNICODE)

# The fixed text for each refusal. Responses send these, never an exception's own text.
TASK_LIST_ERROR_MESSAGES = {
    'invalid_index': 'index must be a non-negative integer',
    'invalid_checked': 'checked must be true or false',
    'invalid_total': 'total must be a non-negative integer',
    'no_task_items': 'This message has no checklist items.',
    'task_item_not_found': (
        'The checklist item could not be matched to the saved message. '
        'Reload the conversation and try again.'
    ),
}


class TaskListItemError(ValueError):
    """The request does not identify one task list item in the message content."""

    def __init__(self, code: str):
        super().__init__(TASK_LIST_ERROR_MESSAGES[code])
        self.code = code


def _strip_markdown_links(text: str) -> str:
    """Replace each ``[text](target)`` with ``text``, in one left-to-right pass.

    A scan rather than a regular expression, because a link pattern backtracks over a long run
    of brackets; here each search starts where the previous one ended.
    """
    pieces: List[str] = []
    cursor = 0
    while True:
        open_bracket = text.find('[', cursor)
        if open_bracket < 0:
            break
        close_bracket = text.find(']', open_bracket + 1)
        if close_bracket < 0:
            break
        if text.startswith('(', close_bracket + 1):
            close_paren = text.find(')', close_bracket + 2)
            if close_paren < 0:
                break
            pieces.append(text[cursor:open_bracket])
            pieces.append(text[open_bracket + 1:close_bracket])
            cursor = close_paren + 1
        else:
            pieces.append(text[cursor:close_bracket + 1])
            cursor = close_bracket + 1
    pieces.append(text[cursor:])
    return ''.join(pieces)


def normalize_task_label(label: Any) -> str:
    """Reduce a label to lowercase letters and digits so markdown and rendered text compare."""
    text = _strip_markdown_links(str(label or ''))
    return _LABEL_NOISE_PATTERN.sub('', text).lower()


def find_task_list_items(content: Any) -> List[Dict[str, Any]]:
    """Return every task list item outside fenced code, in document order.

    Each item carries ``state_offset`` (the index of the character between the brackets),
    ``checked`` and the raw ``label`` text after the marker.
    """
    if not isinstance(content, str) or '[' not in content:
        return []

    items: List[Dict[str, Any]] = []
    open_fence: Optional[str] = None
    offset = 0
    for line in content.splitlines(keepends=True):
        bare_line = line.rstrip('\r\n')
        fence_match = _FENCE_PATTERN.match(bare_line)
        if fence_match:
            fence = fence_match.group('fence')
            if open_fence is None:
                open_fence = fence
            elif fence[0] == open_fence[0] and len(fence) >= len(open_fence):
                open_fence = None
        elif open_fence is None:
            item_match = _TASK_ITEM_PATTERN.match(bare_line)
            if item_match:
                items.append({
                    'state_offset': offset + item_match.start('state'),
                    'checked': item_match.group('state') in ('x', 'X'),
                    'label': item_match.group('rest').strip(),
                })
        offset += len(line)
    return items


def _resolve_task_item(
    items: List[Dict[str, Any]],
    index: int,
    label: str,
    total: Optional[int],
) -> Dict[str, Any]:
    normalized_label = normalize_task_label(label)

    if 0 <= index < len(items):
        candidate = items[index]
        if normalized_label and normalize_task_label(candidate['label']) == normalized_label:
            return candidate

    if normalized_label:
        # The rendered position can differ from the markdown position when the chat drops or
        # adds content around the list. The label then decides, and the position breaks ties
        # between items that share a label.
        label_matches = [
            (position, item) for position, item in enumerate(items)
            if normalize_task_label(item['label']) == normalized_label
        ]
        if len(label_matches) == 1:
            return label_matches[0][1]
        if label_matches:
            return min(label_matches, key=lambda match: abs(match[0] - index))[1]

    # Labels can also differ after rendering (citations become links, for example). When the
    # browser saw exactly as many checkboxes as the markdown holds, the position is reliable.
    if total is not None and total == len(items) and 0 <= index < len(items):
        return items[index]

    raise TaskListItemError('task_item_not_found')


def set_task_list_item_state(
    content: Any,
    index: Any,
    checked: Any,
    label: Any = '',
    total: Any = None,
) -> str:
    """Return ``content`` with one task list item set to ``checked``.

    Raises ``TaskListItemError`` when the arguments are malformed or name no item.
    """
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise TaskListItemError('invalid_index')
    if not isinstance(checked, bool):
        raise TaskListItemError('invalid_checked')
    if total is not None and (isinstance(total, bool) or not isinstance(total, int) or total < 0):
        raise TaskListItemError('invalid_total')
    if not isinstance(content, str):
        raise TaskListItemError('no_task_items')

    items = find_task_list_items(content)
    if not items:
        raise TaskListItemError('no_task_items')

    item = _resolve_task_item(items, index, str(label or ''), total)
    state_offset = item['state_offset']
    new_state = 'x' if checked else ' '
    return f'{content[:state_offset]}{new_state}{content[state_offset + 1:]}'


def render_task_list_markers_as_glyphs(content: Any) -> Any:
    """Replace each task marker with a ballot box glyph for exports that have no checkbox markup.

    ``- [x] Ship it`` becomes ``- ☑ Ship it``, keeping the list item so the export's list
    handling still applies. Text that is not a string, and fenced code, pass through unchanged.
    """
    items = find_task_list_items(content)
    if not items:
        return content

    pieces: List[str] = []
    cursor = 0
    for item in items:
        # The marker spans the bracket before the state character and the one after it.
        marker_start = item['state_offset'] - 1
        glyph = TASK_CHECKED_GLYPH if item['checked'] else TASK_UNCHECKED_GLYPH
        pieces.append(content[cursor:marker_start])
        pieces.append(glyph)
        cursor = item['state_offset'] + 2
    pieces.append(content[cursor:])
    return ''.join(pieces)


def split_task_glyph(text: Any) -> Optional[bool]:
    """Return True/False when ``text`` opens with a checked/unchecked glyph, else None."""
    stripped = str(text or '').lstrip()
    if stripped.startswith(TASK_CHECKED_GLYPH):
        return True
    if stripped.startswith(TASK_UNCHECKED_GLYPH):
        return False
    return None
