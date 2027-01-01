# functions_conversation_search_text.py
"""How a conversation is cut into the pieces a search index holds.

Both conversation searches use it, for a legal workspace's conversations and for the chats a person is in.
A piece is made from what the viewer shows, so a mask or a withdrawn answer is never part of one.
"""

import hashlib
import json
import re

from functions_conversation_access_view import MASKED_MARKER

SEARCHED_ROLES = ("user", "assistant")
# UTF-8 bytes, which is how the embedding code bounds tokens. Fixed, because a search has to split a turn as
# the index did.
ENTRY_LENGTH = 4000
_BREAKS = ("\n\n", "\n", ". ", " ")


def shorten_text(text, length):
    """The start of a text, in at most ``length`` UTF-8 bytes."""
    return text[:length].encode("utf-8", "ignore")[:length].decode("utf-8", "ignore")


def _pieces(text):
    """Split a long text where a paragraph, line, sentence or word ends."""
    # A lone half of a surrogate pair can't be saved, and would never let the text end.
    text = text.encode("utf-8", "ignore").decode("utf-8")
    pieces = []
    while len(window := shorten_text(text, ENTRY_LENGTH)) < len(text):
        cut = next((
            place + len(mark) for mark in _BREAKS if (place := window.rfind(mark)) >= len(window) // 2
        ), len(window))
        # Never inside the marker that stands for masked text.
        marker = window.rfind(MASKED_MARKER[0])
        if cut == len(window) and marker > 0 and MASKED_MARKER[-1] not in window[marker:]:
            cut = marker
        pieces.append(text[:cut])
        text = text[cut:]
    return [piece for piece in (*pieces, text) if piece.strip()]


def _message_text(message):
    """What a reader sees of a message in words. An attached file is only its name, as in the viewer."""
    if message.get("role") in ("file", "image"):
        return message.get("file_name") or ""
    if message.get("role") not in SEARCHED_ROLES or message.get("unavailable") or message.get("masked") == "all":
        return ""
    return (message.get("content") or "").strip()


def _without_masks(text):
    return re.sub(r"[ \t]{2,}", " ", text.replace(MASKED_MARKER, " ")).strip()


def digest(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode("utf-8")).hexdigest()


def turn_pieces(messages):
    """``[(sequence, text, content)]`` of one turn. ``content`` is the text without the markers for masks."""
    text = "\n\n".join(text for text in map(_message_text, messages) if _without_masks(text))
    return [
        (sequence, piece, content) for sequence, piece in enumerate(_pieces(text)) if (content := _without_masks(piece))
    ]


def asked_by(messages):
    """The name of whoever wrote the turn's question, as the viewer shows it."""
    return next((message["author"] for message in messages if message.get("role") == "user"), "")


def pieces_to_change(held, entries, *, finished):
    """``(ids to take out, entries to save)``, from the versions an index was noted to hold.

    After a run that stopped, or for another index, the note can name a version that isn't there.
    """
    gone = sorted(set(held) - set(entries))
    return gone, [
        entry for entry_id, entry in entries.items() if not finished or held.get(entry_id) != entry.content_version
    ]
