# functions_own_chat_index.py
"""The Azure AI Search index of people's own chats, and the background pass that fills it.

It is an index of its own, apart from the one for legal workspaces, so a wrong filter in one can't reach the
other. A chat is stored once, however many people are in it, and an entry says which chat it is from and
never who is in it: each search names the chats the person is in at that moment. So nothing here goes stale
when people join or leave.

Everyone's chats are indexed while the search is on. Each pass looks first at what changed since the last
one and at what was noted as deleted or failed. Then it adds older chats, newest first and a limited number
at a time, and keeps how far it got, so a restart goes on from there.
"""

import logging
import random
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from functions_appinsights import log_event
from functions_case_record_policy import parse_time
from functions_conversation_access_view import public_message, split_into_turns
from functions_conversation_search_index import (
    AzureConversationIndex, conversation_index_errors, literal, ready_index,
)
from functions_conversation_search_text import asked_by, digest, pieces_to_change, turn_pieces
from functions_own_chat_search_state import (
    chats_compared_before, chats_to_look_at, count_indexed_chats, forget_chat,
    note_chat_to_check, own_chat_search_enabled, read_changes_seen_until, read_chat_progress, read_chat_state,
    read_fill, save_changes_seen_until, save_chat_state, save_fill,
)
from functions_own_chats import groups_used, load_chat, people_in, readable_messages, stored_messages
from functions_search_indexes import OWN_CONVERSATIONS_INDEX
from functions_settings import get_settings

# For what changed without a trace, such as a message that was deleted for good. A search already leaves it out.
RECHECK_AFTER = timedelta(days=30)
RECHECKS_PER_PASS = 200
# Adding older chats is no hurry, so it leaves Cosmos DB and the embedding model room for people's questions.
OLDER_CHATS_PER_PASS = 200
OLDER_CHATS_AT_A_TIME = 50
# A record saved while a pass was reading may not have been in what it read.
CHANGES_OVERLAP_SECONDS = 120
# With this many in a row, something is wrong with the service and not with a chat.
FAILURES_IN_A_ROW = 5


def own_chat_index_errors(updates, current_settings):
    """Create the index when searching is being turned on. A field error when that fails, so it stays off."""
    return conversation_index_errors(OWN_CONVERSATIONS_INDEX, updates, current_settings)


@dataclass(frozen=True)
class OwnChatEntry:
    """A piece of one turn. ``content_version`` is a hash of everything it says."""

    id: str
    conversation_id: str
    # The turn's first message, which is where the chat opens.
    turn_message_id: str
    asked_at: str
    text: str
    content: str
    content_version: str
    author_name: str = ""


def chat_entries(conversation_id, messages):
    """Every entry of a chat, from ``readable_messages``."""
    entries = []
    for turn in split_into_turns(messages):
        turn_id, asked_at = str(turn[0].get("id") or ""), str(turn[0].get("timestamp") or "")
        # The reader was shown every document these messages name, so none is hidden.
        shown = [public_message(message, "", None) for message in turn]
        for sequence, text, content in turn_pieces(shown):
            entries.append(OwnChatEntry(
                id=digest(conversation_id, turn_id, sequence), conversation_id=conversation_id, turn_message_id=turn_id,
                asked_at=asked_at, text=text, content=content, content_version=digest(text, asked_at),
                author_name=asked_by(shown),
            ))
    return entries


class AzureOwnChatIndex(AzureConversationIndex):
    """It only suggests: what it returns is checked before anyone sees it."""

    place = OWN_CONVERSATIONS_INDEX
    select = ("id", "conversation_id", "content_version")

    def find(self, conversation_ids, query, *, limit):
        """The best matching entries of these chats, best first."""
        if not conversation_ids:
            raise ValueError("A search has to name its chats.")
        # The id is a key, and a list this long is far faster here than comparisons joined with "or".
        named = literal("|".join(sorted(conversation_ids)))
        return self._find(query, limit=limit, conditions=(f"search.in(conversation_id, {named}, '|')",))

    def document(self, entry):
        return {
            "id": entry.id, "conversation_id": entry.conversation_id, "content": entry.content,
            "content_version": entry.content_version,
        }


# ---------------------------------------------------------------------------
# One chat
# ---------------------------------------------------------------------------

def _is_finished(state, generation):
    """Whether everything a note names is in this index. A note can be about one that was deleted since."""
    return bool(state and generation and state.get("finished") is True and state.get("generation") == generation)


def is_waiting(chat, state, generation):
    """Whether a chat was used since the index last had all of it."""
    if not _is_finished(state, generation):
        return True
    used_at, indexed_at = parse_time(chat.updated_at), parse_time(state.get("indexed_at"))
    return indexed_at is None or (used_at is not None and used_at > indexed_at)


def index_chat(chat, index, generation):
    """Give the index what this chat says now, and take out the rest.

    Before the index is changed, the note names both what it holds and what it is about to be given. A run
    that stops halfway then leaves nothing in the index that no later run knows about.
    """
    # Taken first: what is said while this runs may not be in it.
    started_at = datetime.now(timezone.utc)
    stored = stored_messages(chat)
    entries = {entry.id: entry for entry in chat_entries(chat.id, readable_messages(stored))}
    state = read_chat_state(chat.id)
    held, finished = state["entries"], _is_finished(state, generation)
    versions = {entry_id: entry.content_version for entry_id, entry in entries.items()}
    gone, changed = pieces_to_change(held, entries, finished=finished)
    if gone or changed:
        state = save_chat_state({**state, "entries": {**held, **versions}, "finished": False, "indexed_at": ""})
        if gone:
            index.remove(gone)
        if changed:
            index.save(changed)
    save_chat_state({
        **state, "entries": versions, "finished": True, "group_ids": groups_used(chat, stored),
        "indexed_at": started_at.isoformat(), "generation": generation,
    })
    return len(changed), len(gone)


def remove_chat(conversation_id, index):
    """Take everything of a chat out of the index, and forget that it was there."""
    held = read_chat_state(conversation_id)["entries"]
    if held:
        index.remove(sorted(held))
    forget_chat(conversation_id)


# ---------------------------------------------------------------------------
# Background pass
# ---------------------------------------------------------------------------

def _rows(container, query, **parameters):
    return list(container.query_items(
        query=query, parameters=[{"name": f"@{name}", "value": value} for name, value in parameters.items()],
        enable_cross_partition_query=True,
    ))


def _chat_containers():
    import config
    return config.cosmos_conversations_container, config.cosmos_collaboration_conversations_container


def _newest_first(rows):
    return list(dict.fromkeys(row["id"] for row in sorted(rows, key=lambda row: row["_ts"], reverse=True)))


def _changed_chats(since):
    """The ids of chats that changed, the last used first. A mask changes only the message, so those are read too."""
    import config
    changed = []
    for container in _chat_containers():
        changed.extend(_rows(container, "SELECT c.id, c._ts FROM c WHERE c._ts >= @since", since=since))
    ids = _newest_first(changed)
    for container in (config.cosmos_messages_container, config.cosmos_collaboration_messages_container):
        ids.extend(_rows(
            container, "SELECT DISTINCT VALUE c.conversation_id FROM c WHERE c._ts >= @since", since=since,
        ))
    return list(dict.fromkeys(filter(None, ids)))


def _older_chats(before):
    """``(chat ids, time)``: the next chats that changed before this time, and down to when these go.

    This is whose chats are added: everyone's. Many can have changed in the same second, for example in an
    import, so the last second is always given in full.
    """
    found = []
    for container in _chat_containers():
        found.extend(_rows(
            container,
            f"SELECT TOP {OLDER_CHATS_AT_A_TIME} c.id, c._ts FROM c WHERE c._ts < @changed_before ORDER BY c._ts DESC",
            changed_before=before,
        ))
    if not found:
        return [], before
    times = sorted((row["_ts"] for row in found), reverse=True)
    last = times[min(len(times), OLDER_CHATS_AT_A_TIME) - 1]
    found = [row for row in found if row["_ts"] > last]
    for container in _chat_containers():
        found.extend(_rows(container, "SELECT c.id, c._ts FROM c WHERE c._ts = @changed_at", changed_at=last))
    return _newest_first(found), last


class _Pass:
    """One run of the background pass: what it did, and when it has to stop."""

    def __init__(self, index, generation, deadline):
        self.index, self.generation, self.deadline = index, generation, deadline
        self.done, self.indexed, self.removed, self.failed, self.in_a_row = set(), 0, 0, 0, 0

    @property
    def out_of_time(self):
        return time.monotonic() >= self.deadline

    @property
    def stopped(self):
        return self.out_of_time or self.in_a_row >= FAILURES_IN_A_ROW

    def look_at(self, conversation_id):
        """Bring one chat's entries up to date, or take them out. Returns whether that worked."""
        if conversation_id in self.done:
            return True
        try:
            chat = load_chat(conversation_id)
            if chat is not None and people_in(chat):
                index_chat(chat, self.index, self.generation)
                self.indexed += 1
            else:
                remove_chat(conversation_id, self.index)
                self.removed += 1
        except Exception as error:  # noqa: BLE001 - it stays noted, and the next pass tries again
            self.failed, self.in_a_row = self.failed + 1, self.in_a_row + 1
            log_event(
                "[OWN_CHAT_SEARCH] A chat could not be indexed.",
                extra={"conversation_id": conversation_id, "error_type": type(error).__name__}, level=logging.WARNING,
            )
            return False
        self.done.add(conversation_id)
        self.in_a_row = 0
        return True

    def look_at_changed(self):
        now, seen_until = int(time.time()), read_changes_seen_until()
        # The first time there is nothing to compare with: every chat is still to be added.
        for conversation_id in _changed_chats(seen_until - CHANGES_OVERLAP_SECONDS) if seen_until else []:
            if self.stopped or not self.look_at(conversation_id):
                # Noted one by one, so that one that always fails doesn't hold the others back.
                note_chat_to_check(conversation_id, create=True)
        save_changes_seen_until(now)

    def look_at_noted(self):
        noted = chats_to_look_at()
        # So that a few that always fail don't keep the others waiting.
        random.shuffle(noted)
        for conversation_id in noted:
            if self.stopped:
                return
            self.look_at(conversation_id)

    def add_older(self):
        """Add chats that aren't in this index yet, until there are none or this pass has added enough."""
        fill, looked_at = read_fill(self.generation), 0
        while not fill["done"] and looked_at < OLDER_CHATS_PER_PASS:
            before = int(time.time()) + CHANGES_OVERLAP_SECONDS if fill["before"] is None else fill["before"]
            chats, reached = _older_chats(before)
            progress = read_chat_progress(chats)
            for conversation_id in chats:
                note = progress.get(conversation_id)
                if note and (_is_finished(note, self.generation) or not note.get("indexed_at")):
                    # It is there, or it failed before and is one of the noted ones.
                    continue
                if self.stopped:
                    # These are listed again by the next pass, which skips the ones that are finished.
                    return
                if not self.look_at(conversation_id):
                    note_chat_to_check(conversation_id, create=True)
                looked_at += 1
            fill = save_fill(self.generation, before=reached, done=not chats)

    def compare_again(self):
        for conversation_id in chats_compared_before(datetime.now(timezone.utc) - RECHECK_AFTER, RECHECKS_PER_PASS):
            if self.stopped:
                return
            self.look_at(conversation_id)


def run_own_chat_search_pass_once(budget_seconds=240):
    """Bring the index up to date. Returns whether changed chats are still waiting."""
    settings = get_settings()
    if not own_chat_search_enabled(settings):
        return False
    index = AzureOwnChatIndex()
    run = _Pass(index, ready_index(index, settings), time.monotonic() + budget_seconds)
    run.look_at_changed()
    run.look_at_noted()
    # Only these make the next pass come sooner. Older chats are added at the usual pace.
    more = run.out_of_time and run.indexed + run.removed > 0
    # Noted chats that keep failing don't hold up the rest.
    run.in_a_row = 0
    for step in (run.add_older, run.compare_again):
        if not run.stopped:
            step()
    if run.indexed or run.removed or run.failed:
        log_event(
            "[OWN_CHAT_SEARCH] A background pass finished.",
            extra={"indexed": run.indexed, "removed": run.removed, "failed": run.failed}, level=logging.INFO,
        )
    return more


def own_chat_index_progress(generation):
    """How full the index is, for the admin page. ``older_than`` is the time, in seconds, still to be added."""
    fill = read_fill(generation)
    return {
        "conversations": count_indexed_chats(generation) if generation else 0,
        "waiting": len(chats_to_look_at()), "filled": fill["done"], "older_than": fill["before"],
    }
