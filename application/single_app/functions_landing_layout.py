# functions_landing_layout.py
"""Layout blocks for the home page text.

An administrator writes the home page text in Markdown. Markdown has no way to center one
paragraph or set two passages side by side, so the text accepts a small set of block
fences on lines of their own:

    :::center            (also :::left and :::right)
    Text aligned as named, whatever the page's default alignment is.
    :::

    :::columns           (or ":::columns cards" to draw each column as a card)
    First column
    +++
    Second column
    :::

Blocks may nest up to ``MAX_LANDING_BLOCK_DEPTH`` deep. A fence inside a fenced code block
is ordinary text, a ``+++`` line outside a columns block is ordinary text, a closing
``:::`` with nothing open is ordinary text, and a block left open is closed at the end.
Text without any fence renders exactly as plain Markdown did before.

The V2 interface parses the same grammar in ``application/v2_ui/src/lib/landingLayout.ts``.
The two must stay in step, which ``functional_tests/test_landing_page_layout_blocks.py``
checks against shared cases.

Only the wrapper elements are written here, from a fixed set of class names. Every piece of
administrator text still goes through the caller's sanitizing Markdown renderer, so a block
cannot carry markup that plain Markdown could not.
"""

import re

from markupsafe import Markup

LANDING_PAGE_ALIGNMENTS = ("left", "center", "right")
LANDING_PAGE_CONTENT_WIDTHS = ("narrow", "standard", "wide", "full")
LANDING_PAGE_CONTENT_WIDTH_DEFAULT = "standard"
LANDING_COLUMN_STYLES = ("plain", "cards")
MAX_LANDING_BLOCK_DEPTH = 3
MAX_LANDING_COLUMNS = 4

_OPEN_ALIGN = re.compile(r"^ {0,3}:::[ \t]*(left|center|right)[ \t]*$", re.IGNORECASE)
_OPEN_COLUMNS = re.compile(r"^ {0,3}:::[ \t]*columns(?:[ \t]+(cards|plain))?[ \t]*$", re.IGNORECASE)
_CLOSE = re.compile(r"^ {0,3}:::[ \t]*$")
_SEPARATOR = re.compile(r"^ {0,3}\+\+\+[ \t]*$")
_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_FENCE_CLOSE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")


def normalize_landing_content_width(value):
    """Return a stored content width, or the default for anything unrecognised."""
    candidate = str(value or "").strip().lower()
    if candidate in LANDING_PAGE_CONTENT_WIDTHS:
        return candidate
    return LANDING_PAGE_CONTENT_WIDTH_DEFAULT


def normalize_landing_alignment(value):
    """Return a stored alignment, or ``left`` for anything unrecognised."""
    candidate = str(value or "").strip().lower()
    if candidate in LANDING_PAGE_ALIGNMENTS:
        return candidate
    return "left"


def parse_landing_layout(text):
    """Split home page text into Markdown passages and layout blocks.

    Returns a list of nodes, each one of:
        {"kind": "markdown", "text": str}
        {"kind": "align", "align": "left" | "center" | "right", "children": [node, ...]}
        {"kind": "columns", "style": "plain" | "cards", "columns": [[node, ...], ...]}
    """
    root = {"kind": "root", "children": []}
    stack = [root]
    buffer = []
    fence = None

    def current_children():
        frame = stack[-1]
        if frame["kind"] == "columns":
            return frame["columns"][-1]
        return frame["children"]

    def flush():
        if buffer:
            chunk = "\n".join(buffer)
            if chunk.strip():
                current_children().append({"kind": "markdown", "text": chunk})
            buffer.clear()

    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for line in lines:
        if fence:
            buffer.append(line)
            closing = _FENCE_CLOSE.match(line)
            if closing and closing.group(1)[0] == fence[0] and len(closing.group(1)) >= len(fence):
                fence = None
            continue

        opening_fence = _FENCE_OPEN.match(line)
        if opening_fence:
            fence = opening_fence.group(1)
            buffer.append(line)
            continue

        can_open = len(stack) - 1 < MAX_LANDING_BLOCK_DEPTH

        align_match = _OPEN_ALIGN.match(line)
        if align_match and can_open:
            flush()
            node = {"kind": "align", "align": align_match.group(1).lower(), "children": []}
            current_children().append(node)
            stack.append(node)
            continue

        columns_match = _OPEN_COLUMNS.match(line)
        if columns_match and can_open:
            flush()
            node = {
                "kind": "columns",
                "style": (columns_match.group(1) or "plain").lower(),
                "columns": [[]],
            }
            current_children().append(node)
            stack.append(node)
            continue

        if _SEPARATOR.match(line) and stack[-1]["kind"] == "columns":
            flush()
            stack[-1]["columns"].append([])
            continue

        if _CLOSE.match(line) and len(stack) > 1:
            flush()
            stack.pop()
            continue

        buffer.append(line)

    flush()
    return root["children"]


def landing_column_count_class(count):
    """Grid class for a columns block. Past the maximum the extra columns wrap."""
    return f"landing-columns-{max(1, min(count, MAX_LANDING_COLUMNS))}"


def _render_nodes(nodes, render_markdown):
    parts = []
    for node in nodes:
        kind = node["kind"]
        if kind == "markdown":
            parts.append(str(render_markdown(node["text"])))
        elif kind == "align":
            inner = _render_nodes(node["children"], render_markdown)
            parts.append(f'<div class="landing-block landing-align-{node["align"]}">{inner}</div>')
        elif kind == "columns":
            classes = ["landing-columns", landing_column_count_class(len(node["columns"]))]
            if node["style"] == "cards":
                classes.append("landing-columns-cards")
            columns = "".join(
                f'<div class="landing-column">{_render_nodes(column, render_markdown)}</div>'
                for column in node["columns"]
            )
            parts.append(f'<div class="{" ".join(classes)}">{columns}</div>')
    return "".join(parts)


def render_landing_layout(text, render_markdown):
    """Render home page text to HTML.

    ``render_markdown`` turns one Markdown passage into sanitized HTML (``markdown_filter``
    in app.py). Only the wrappers written here are added around its output; the alignment,
    style and column values come from the fixed patterns above, never from the text.
    """
    html = _render_nodes(parse_landing_layout(text), render_markdown)
    return Markup(html)  # xss-check: ignore - fixed wrapper markup around sanitized passages.
