# functions_case_search_entries.py
"""What of a case conversation can be found by searching, and which of it the index holds.

An entry is a piece of one open turn. Its text is what the viewer shows, taken from the same function, so
a masked passage, a withdrawn answer or a closed turn is never part of one. ``content_version`` is a hash
of everything an entry says: a search compares it with the entry built again at that moment, and drops
what differs. The conversation's title is not in it: a title is shown only while every turn is open, so an
index that is behind could otherwise still be matched on one that no longer is.

An answer made from a search of case conversations repeats them, and so may everything after it. None of
that becomes an entry: a passage masked since could be found again through it. The search finds what was
said first instead.

The index itself is reached through ``CaseSearchIndex``. ``index_case_conversation`` keeps a note of what
it was given beside the case's record, so what is no longer open can be taken out again.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol

from functions_case_reading import open_case_conversation
from functions_case_reading_policy import case_team_may_search
from functions_case_record_policy import parse_time
from functions_case_records import list_index_progress, read_index_state, save_index_state
from functions_conversation_access_view import MASKED_MARKER

SEARCHED_ROLES = ("user", "assistant")
# UTF-8 bytes, which is how the embedding code bounds tokens. Fixed, because a search has to split a turn as
# the index did.
ENTRY_LENGTH = 4000
_BREAKS = ("\n\n", "\n", ". ", " ")
# Masking a message or withdrawing an answer doesn't count as using the conversation. A search already leaves
# such text out. This is how long it can stay in the index.
RECHECK_AFTER = timedelta(hours=24)


@dataclass(frozen=True)
class CaseSearchEntry:
    id: str
    group_id: str
    conversation_id: str
    # The turn's first message, which is where the viewer opens it.
    turn_message_id: str
    sequence: int
    turn_at: datetime
    author_id: str
    # What a reader sees, with a marker where text is masked.
    text: str
    # The same without the markers. This is what is searched.
    content: str
    content_version: str
    author_name: str = ""


class CaseSearchIndex(Protocol):
    """Where entries are searched. It only suggests: what it returns is checked before anyone sees it."""

    def generation(self):
        """An id made when this index was first filled, or ``None`` while it is new or was emptied."""

    def find(self, group_ids, query, *, limit, filters):
        """The best matching entries of these groups, best first, as mappings with ``id``, ``group_id``,
        ``conversation_id`` and ``content_version``."""

    def save(self, entries):
        """Add or replace these entries. Raises when one of them wasn't saved."""

    def remove(self, entry_ids):
        """Take these entries out. One that isn't there is no error."""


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


def _turn_text(turn):
    return "\n\n".join(text for text in map(_message_text, turn.messages) if _without_masks(text))


def _without_masks(text):
    return re.sub(r"[ \t]{2,}", " ", text.replace(MASKED_MARKER, " ")).strip()


def _digest(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode("utf-8")).hexdigest()


def case_search_entries(group_id, conversation_id, view):
    """Every entry of a conversation as it is open now. ``view`` is what the reader's function returned."""
    entries = []
    for turn in (view.turns if view is not None else []):
        if not turn.messages or turn.repeats_cases:
            continue
        turn_id = str(turn.messages[0].get("id") or "")
        author_name = next((message["author"] for message in turn.messages if message.get("role") == "user"), "")
        for sequence, text in enumerate(_pieces(_turn_text(turn))):
            content = _without_masks(text)
            if not content:
                continue
            entries.append(CaseSearchEntry(
                id=_digest(group_id, conversation_id, turn_id, sequence), group_id=group_id,
                conversation_id=conversation_id, turn_message_id=turn_id, sequence=sequence, turn_at=turn.started_at,
                author_id=turn.author_id, text=text, content=content,
                content_version=_digest(text, turn.author_id, turn.started_at.isoformat()), author_name=author_name,
            ))
    return entries


# ---------------------------------------------------------------------------
# Keeping the index in step
# ---------------------------------------------------------------------------

def index_case_conversation(group, usage, header, index, generation):
    """Give the index what of this conversation is open now, and take out the rest.

    Before the index is changed, the note names both what it holds and what it is about to be given. A run
    that stops halfway then leaves nothing in the index that no later run knows about.
    """
    group_id, conversation_id = group["id"], usage["conversation_id"]
    # Taken first: what is said while this runs may not be in it.
    started_at = datetime.now(timezone.utc)
    entries = {entry.id: entry for entry in case_search_entries(
        group_id, conversation_id, open_case_conversation(group, usage),
    )}
    state = read_index_state(group_id, conversation_id)
    held, finished = state["entries"], _is_finished(state, generation)
    versions = {entry_id: entry.content_version for entry_id, entry in entries.items()}
    gone = sorted(set(held) - set(versions))
    # After a run that stopped, or for another index, the note can name a version that isn't there.
    changed = [entry for entry_id, entry in entries.items() if not finished or held.get(entry_id) != versions[entry_id]]
    if gone or changed:
        state = save_index_state({**state, "entries": {**held, **versions}, "finished": False})
        if gone:
            index.remove(gone)
        if changed:
            index.save(changed)
    save_index_state({
        **state, "entries": versions, "finished": True, "indexed_stores": (header or {}).get("stores") or {},
        "indexed_at": started_at.isoformat(), "generation": generation,
    })
    return len(changed), len(gone)


def _is_finished(state, generation):
    """Whether everything a note names is in this index. A note can be about one that was deleted since."""
    return bool(state and generation and state.get("finished") is True and state.get("generation") == generation)


def is_waiting_for_index(usage, state, generation):
    """Whether a conversation was used since the index last had all of it.

    This never looks at what a search found, or at whether a mask was added. A search that said more would
    tell someone that the words they tried are in text they can't read.
    """
    if not _is_finished(state, generation):
        return True
    used_at, indexed_at = parse_time(usage.get("last_used_at")), parse_time(state.get("indexed_at"))
    return used_at is None or indexed_at is None or used_at > indexed_at


def conversations_to_index(group, settings, generation):
    """The conversations of a case that changed since the index had them, or weren't checked for a day."""
    if not case_team_may_search(group, settings):
        return []
    recheck_before = datetime.now(timezone.utc) - RECHECK_AFTER
    return [
        (usage["conversation_id"], header) for usage, header, state in list_index_progress(group["id"])
        if header is not None and (
            is_waiting_for_index(usage, state, generation) or state.get("indexed_stores") != header.get("stores")
            or parse_time(state["indexed_at"]) < recheck_before
        )
    ]


def count_waiting(group_id, generation):
    """``(conversations in the case, how many of them the index doesn't have in full)``."""
    progress = list_index_progress(group_id)
    return len(progress), sum(is_waiting_for_index(usage, state, generation) for usage, _header, state in progress)
