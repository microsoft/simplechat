# functions_case_reading_policy.py
"""Which turns of a case record the Owner and Admins of a legal workspace may read.

A turn opens only when stored facts prove all of this. Anything missing or unreadable keeps it closed.

- The conversation began after everyone who wrote in it had accepted a workspace agreement that says
  the case team can read (``conversation_opens``). A later answer can repeat what was said earlier, and
  nothing stored shows it, so a conversation that was already going stays closed as a whole.
- The turn has a question with a known author, asked after the group became legal, after its record
  began and after that author accepted.
- Nothing private had been used in the conversation by the end of the turn. Private is everything but
  this case's documents, public workspaces and the web. What a message uses is read from a list of what
  is known to be harmless, so a new kind of source counts as private until someone adds it here.

A person can still ask for a closed conversation through the two-person request, which this doesn't touch.

This module is pure: it reads only the values it is given.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone

from functions_case_record_policy import case_records_enabled, keeps_case_record, parse_time

CASE_READING_ENABLED_SETTING = "enable_legal_case_conversation_reading"

SHARED_STORE = "collaboration"
_ALWAYS = datetime.min.replace(tzinfo=timezone.utc)
_NEVER = datetime.max.replace(tzinfo=timezone.utc)

# --- what a message may carry without having used anything private ----------
_PLAIN_FIELDS = frozenset((
    "id", "conversation_id", "role", "content", "timestamp", "created_at", "updated_at", "metadata", "message_kind",
    "reply_to_message_id", "augmented", "hybridsearch_query", "model_deployment_name", "model_icon",
    "reasoning_effort", "requested_reasoning_effort", "reasoning_mode", "reasoning_adjustments",
    "citation_tracking_version", "web_search_citations", "cited_web_search_citations", "generated_artifacts",
    "filename", "file_content", "is_table", "extracted_text", "vision_analysis",
    # Added by the copy, not by the conversation.
    "case_record",
))
_PLAIN_METADATA = frozenset((
    "user_info", "sender", "thread_info", "response_attempt", "retried", "edited", "time_zone",
    "button_states", "capability_usage", "model_selection", "chat_context", "prompt_selection",
    "token_usage", "usage_by_model", "context_fill", "history_context", "context_budget",
    "reasoning_effort", "requested_reasoning_effort", "reasoning_mode", "reasoning_adjustments",
    "evidence_status", "follow_through", "requested_length", "generated_file_outcome",
    "generated_analysis_artifacts", "generated_tabular_outputs", "source_review", "deep_research",
    "incomplete", "complete", "canceled", "cancel_reason", "stream_status", "stop_reason", "error", "error_message",
    "stopped_user_message_id", "content_moderation", "chat_content_checks",
    "masked", "masked_ranges", "masked_by_user_id", "masked_by_display_name", "masked_timestamp",
    "explicit_ai_invocation", "last_message_preview", "mentioned_participants", "mentioned_user_ids",
    "source_message_id", "source_conversation_id", "source_thought_user_id", "source_role", "legacy_filename",
    "is_user_upload", "orchestration_turn_id", "orchestration_clarification_answers", "_orchestration_planning",
))
# Read by the functions below, which decide what each one means.
_CHECKED_FIELDS = frozenset(("hybrid_citations", "cited_hybrid_citations", "agent_citations"))
_CHECKED_METADATA = frozenset((
    "workspace_search", "analyze", "compare", "document_action", "orchestration", "screening_sources",
))
_SAFE_STEPS = frozenset(("compose", "web_search", "url_fetch", "deep_research", "generate_image", "render_file"))
_DOCUMENT_STEPS = frozenset((
    "document_search", "document_analyze", "document_compare", "document_inspect", "document_merge",
    "tabular_analyze", "tabular_inspect", "tabular_merge",
))
_DOCUMENT_TOOLS = frozenset(("document_search", "tabular_processing"))
_WEB_TOOL = "azure_ai_foundry_web_search"
# Tool results stored beside an answer. The answer itself says which tools it used.
_SIDE_ROLES = frozenset(("assistant_artifact", "assistant_artifact_chunk", "image_chunk"))
_READ_ROLES = frozenset(("user", "assistant", "file", "image", "safety"))


def _text(value):
    return str(value or "").strip()


def _mapping(value):
    return value if isinstance(value, dict) else {}


def case_reading_enabled(settings):
    return case_records_enabled(settings) and (settings or {}).get(CASE_READING_ENABLED_SETTING) is True


def case_team_may_read(group, settings):
    """Whether this group's Owner and Admins may read its case record at all. Never for a standard group."""
    return case_reading_enabled(settings) and keeps_case_record(group, settings)


def case_reading_setting_errors(updates, current_settings):
    """A field error for turning reading on without case records."""
    if updates.get(CASE_READING_ENABLED_SETTING) is not True:
        return {}
    if case_records_enabled({**(current_settings or {}), **updates}):
        return {}
    return {CASE_READING_ENABLED_SETTING: "Turn on \"Keep case conversations with the legal workspace\" first."}


# ---------------------------------------------------------------------------
# When a conversation opens
# ---------------------------------------------------------------------------

def conversation_opens(started_at, told_times):
    """Whether a conversation that began at ``started_at`` may open at all.

    ``told_times`` holds, for each person who wrote in it, when they first accepted an agreement that
    says the case team can read, or ``None``. This is the only place that decides about conversations
    that began earlier. Each turn is still compared with its own author's time in ``readable_turns``,
    so returning ``True`` here would open the turns after each acceptance and nothing before it.
    """
    return started_at is not None and bool(told_times) and all(
        told_at is not None and told_at <= started_at for told_at in told_times
    )


# ---------------------------------------------------------------------------
# What a message used
# ---------------------------------------------------------------------------

def _in_case(citation, group_id):
    if not isinstance(citation, dict):
        return False
    if _text(citation.get("public_workspace_id")):
        return True
    return _text(citation.get("group_id")) == group_id


def _scope_in_case(source, group_id):
    source = _mapping(source)
    return source.get("scope_type") == "public" or (source.get("scope_type"), source.get("scope_id")) == ("group", group_id)


def _selection_in_case(selection, group_id):
    sources = _mapping(selection).get("sources")
    if _mapping(selection).get("mode") != "selected" or not isinstance(sources, list) or not sources:
        return False
    scopes = [_mapping(_mapping(source).get("scope")) for source in sources]
    return all(
        scope.get("kind") == "public" or (scope.get("kind") == "group" and scope.get("id") == group_id)
        for scope in scopes
    )


def _as_list(value):
    return value if isinstance(value, list) else [value] if value else []


def question_scope(question, group_id, questions=None):
    """What a question let documents come from: ``case``, ``none`` (no documents) or ``other``.

    ``questions`` finds the earlier question a planned turn took its sources from.
    """
    metadata = _mapping(question.get("metadata"))
    search = _mapping(metadata.get("workspace_search"))
    if search.get("assigned_knowledge") or search.get("auto_linked_chat_upload_document_ids"):
        return "other"
    actions = [_mapping(metadata.get(name)) for name in ("analyze", "compare")]
    acting = [action for action in actions if action.get("enabled")]
    record = _mapping(search.get("source_scope"))
    if record.get("state") == "none" and not acting:
        earlier = (questions or {}).get(_text(record.get("continued_from")))
        if record.get("continued_from"):
            # Once only: the earlier question holds the sources itself.
            return question_scope(earlier, group_id) if earlier else "other"
        return "none"
    if search.get("document_source_selection") is not None:
        return "case" if _selection_in_case(search["document_source_selection"], group_id) else "other"
    if record.get("state") == "cleared" and not acting:
        return "none"
    if record or not (search.get("search_enabled") or acting):
        return "other" if record else "none"
    scopes = {_text(entry.get("doc_scope")) for entry in acting} or {_text(search.get("document_scope"))}
    groups = {
        _text(value) for entry in (*acting, search) for value in _as_list(entry.get("active_group_ids"))
    } - {""}
    if scopes == {"public"}:
        return "case"
    return "case" if scopes == {"group"} and groups == {group_id} else "other"


def used_only_the_case(message, group_id, scope):
    """Whether a message proves that nothing private went into it.

    ``scope`` is ``question_scope`` of the question it belongs to. Tools that read documents are held to
    the question's sources, so what they read is known only when the question named the case alone.
    """
    if message.get("role") in _SIDE_ROLES:
        return True
    if message.get("role") not in _READ_ROLES or not isinstance(message.get("metadata") or {}, dict):
        return False
    metadata = _mapping(message.get("metadata"))
    used = {name for name, value in message.items() if value and not name.startswith("_")}
    noted = {name for name, value in metadata.items() if value}
    if used - _PLAIN_FIELDS - _CHECKED_FIELDS or noted - _PLAIN_METADATA - _CHECKED_METADATA:
        return False
    if scope == "other":
        return False
    cited = [
        citation for name in ("hybrid_citations", "cited_hybrid_citations") for citation in _as_list(message.get(name))
    ]
    documents_known = scope == "case"
    if cited and not (documents_known and all(_in_case(citation, group_id) for citation in cited)):
        return False
    checked = [_mapping(source).get("screening_provenance") for source in _as_list(metadata.get("screening_sources"))]
    if not all(_scope_in_case(source, group_id) for source in checked):
        return False
    for citation in _as_list(message.get("agent_citations")):
        citation = _mapping(citation)
        plugin, function = _text(citation.get("plugin_name")), _text(citation.get("function_name"))
        if function == _WEB_TOOL or (plugin, function) == ("fact_memory", "apply_instructions"):
            continue
        if plugin not in _DOCUMENT_TOOLS or not documents_known:
            return False
    planned = _mapping(metadata.get("orchestration"))
    if planned and message.get("role") != "user":
        steps = _mapping(planned.get("plan_summary")).get("capabilities_used")
        if not isinstance(steps, list) or set(steps) - _SAFE_STEPS - _DOCUMENT_STEPS:
            return False
        if set(steps) & _DOCUMENT_STEPS and not documents_known:
            return False
    return True


# ---------------------------------------------------------------------------
# Turns
# ---------------------------------------------------------------------------

@dataclass
class Turn:
    """A question, or something a person added, and what answered it."""

    author: str
    started_at: datetime
    # Whether a person began it. An answer nobody can be shown to have asked for has a turn of its own.
    asked: bool = True
    messages: list = field(default_factory=list)
    last_at: datetime = None

    def add(self, message, sent_at):
        self.messages.append(message)
        self.last_at = max(self.last_at or sent_at, sent_at)


def _thread(message):
    return _text(_mapping(_mapping(message.get("metadata")).get("thread_info")).get("thread_id"))


def _is_a_persons(message):
    metadata = _mapping(message.get("metadata"))
    role = _text(metadata.get("source_role")) or message.get("role")
    if role == "file":
        return metadata.get("is_generated_chat_artifact") is not True
    if role == "image":
        return metadata.get("is_user_upload") is True
    return message.get("role") == "user"


def _author(message, shared, owner_user_id):
    metadata = _mapping(message.get("metadata"))
    if shared:
        return _text(_mapping(metadata.get("sender")).get("user_id"))
    written_by = _text(_mapping(metadata.get("user_info")).get("user_id"))
    return owner_user_id if written_by in ("", owner_user_id) else ""


def split_turns(messages, *, shared, owner_user_id):
    """The turns of one stored conversation in order, or ``None`` when a message has no readable time.

    In a shared conversation people write while an answer is being made, so an answer goes to the
    question it names, never to the last one asked. One that names none gets a turn without an author.
    """
    timed = [(parse_time(message.get("timestamp")), message) for message in messages]
    if any(sent_at is None for sent_at, _message in timed):
        return None
    turns, by_question, by_thread = [], {}, {}
    for sent_at, message in sorted(timed, key=lambda entry: entry[0]):
        if message.get("role") in _SIDE_ROLES:
            continue
        if _is_a_persons(message):
            turn = Turn(_author(message, shared, owner_user_id), sent_at)
            turns.append(turn)
            by_question[_text(message.get("id"))] = turn
            if not shared and _thread(message):
                by_thread[_thread(message)] = turn
        else:
            metadata = _mapping(message.get("metadata"))
            if metadata.get("source") or metadata.get("workflow"):
                turn = None  # A workflow's message. It names nobody who asked for it.
            elif shared:
                turn = by_question.get(_text(message.get("reply_to_message_id")))
            else:
                turn = by_thread.get(_thread(message)) or (turns[-1] if turns and turns[-1].asked else None)
            if turn is None:
                turn = Turn("", sent_at, asked=False)
                turns.append(turn)
        turn.add(message, sent_at)
    return turns


def _unproven_turns(turns, group_id):
    """When each turn that can't prove its sources began."""
    questions = {_text(message.get("id")): message for turn in turns for message in turn.messages}
    for turn in turns:
        question = next((message for message in turn.messages if message.get("role") == "user"), None)
        scope = question_scope(question, group_id, questions) if question else "none"
        if not all(used_only_the_case(message, group_id, scope) for message in turn.messages):
            yield turn.started_at


def _unproven_shared_turns(turns, group_id, checked_ids):
    """The same for what people see of a shared conversation.

    An answer there is a copy of one in the hidden conversation, which is checked with the question that
    was put to the AI. An answer whose original is missing proves nothing.
    """
    for turn in turns:
        for message in turn.messages:
            metadata = _mapping(message.get("metadata"))
            if _text(metadata.get("source_message_id")) in checked_ids:
                continue
            # Who was asked, not what the answer used.
            asked = {**message, "metadata": {
                name: value for name, value in metadata.items() if name != "ai_invocation_target"
            }}
            if not _is_a_persons(message) or not used_only_the_case(asked, group_id, "none"):
                yield turn.started_at


def private_message_times(stores, shown_store, group_id):
    """When the turns began whose messages used something private, or can't show that they didn't.

    ``stores`` maps a store key to its messages: what people see and, for a shared conversation, the
    hidden one behind it.
    """
    shared = shown_store.startswith(f"{SHARED_STORE}:")
    checked_ids = {
        _text(message.get("id")) for name, messages in stores.items() if name != shown_store for message in messages
    }
    times = []
    for store_key, messages in stores.items():
        shown = shared and store_key == shown_store
        turns = split_turns(messages, shared=shown, owner_user_id="")
        if turns is None:
            return [_ALWAYS]
        times.extend(
            _unproven_shared_turns(turns, group_id, checked_ids) if shown else _unproven_turns(turns, group_id)
        )
    return times


@dataclass
class CaseConversation:
    """What the case's own copy says about one conversation. ``stores`` maps a store key to its messages."""

    group_id: str
    legal_since: datetime
    since: datetime
    earlier: dict
    shown_store: str
    owner_user_id: str
    stores: dict
    conversations: list
    usage_rows: list
    complete: bool

    @property
    def shared(self):
        return self.shown_store.startswith(f"{SHARED_STORE}:")


def _private_scopes(record, turns):
    """When each workspace that isn't this case was first used."""
    listed = {}
    for row in record.usage_rows:
        scope = (_text(row.get("scope_type")), _text(row.get("scope_id")))
        used_at = None if row.get("backfilled") is True else parse_time(row.get("first_used_at"))
        listed[scope] = min(listed.get(scope, _NEVER), used_at or _ALWAYS)
    for conversation in record.conversations:
        for entry in conversation.get("locked_contexts") or []:
            scope = (_text(_mapping(entry).get("scope")), _text(_mapping(entry).get("id")))
            # Listed without a time: it may have been used from the start.
            listed.setdefault(scope, _ALWAYS)
        # A fork takes over text without its sources, and the others name private items without a time.
        if any(conversation.get(name) for name in ("forked_from", "used_m365_items", "m365_working_memory", "workflow_id")):
            yield _ALWAYS
    # A copied message names what had been used when it was copied, which can be long after it was said.
    # It counts only for what nothing else lists any more.
    for message in (message for messages in record.stores.values() for message in messages):
        for entry in _mapping(message.get("case_record")).get("other_scopes") or []:
            if (_text(_mapping(entry).get("scope_type")), _text(_mapping(entry).get("scope_id"))) not in listed:
                yield parse_time(message.get("timestamp")) or _ALWAYS
    ends = [
        max(turn.last_at, turns[index + 1].started_at) if index + 1 < len(turns) else _NEVER
        for index, turn in enumerate(turns)
    ]
    for (scope_type, scope_id), used_at in listed.items():
        if scope_type == "public" or (scope_type, scope_id) == ("group", record.group_id):
            continue
        # The turn that was running then used it. An answer is stored after what it used.
        yield next((turn.started_at for turn, end in zip(turns, ends) if used_at <= end), used_at)


def readable_turns(record, told_at):
    """``[(turn, whether the case team may read it)]`` for what people see of the conversation.

    ``told_at`` maps a person's id to when they accepted, as a time or ``None``. ``None`` instead of a
    list means that nothing about the conversation could be worked out.
    """
    turns = split_turns(
        record.stores.get(record.shown_store) or [], shared=record.shared, owner_user_id=record.owner_user_id,
    )
    if turns is None:
        return None
    earlier = record.earlier if isinstance(record.earlier, dict) else {}
    began = [
        parse_time(earlier.get("started_at")),
        *(parse_time(message.get("timestamp")) for messages in record.stores.values() for message in messages),
    ]
    started_at = None if None in began else min(began)
    writers = {*(turn.author for turn in turns if any(map(_is_a_persons, turn.messages))), *(earlier.get("writers") or [])}
    opens = (
        record.complete and earlier.get("used_other_sources") is False and earlier.get("start_known") is True
        and record.legal_since is not None and record.since is not None and "" not in writers
        and conversation_opens(started_at, [told_at.get(writer) for writer in writers])
    )
    # From here on the conversation may hold something private.
    private_since = min([
        *private_message_times(record.stores, record.shown_store, record.group_id), *_private_scopes(record, turns),
    ], default=_NEVER)
    return [
        (turn, bool(
            opens and turn.author and told_at.get(turn.author)
            and turn.started_at >= max(record.legal_since, record.since, told_at[turn.author])
            and turn.last_at < private_since
        ))
        for turn in turns
    ]


def writers_of(messages, *, shared, owner_user_id):
    """The ids of everyone who wrote these messages. An empty id stands for someone unknown."""
    return sorted({_author(message, shared, owner_user_id) for message in messages if _is_a_persons(message)})


def start_is_known(messages):
    """Whether the earliest message is the first there was, and not what is left after a delete."""
    timed = [(parse_time(message.get("timestamp")), message) for message in messages]
    if not timed or any(sent_at is None for sent_at, _message in timed):
        return False
    first = min(timed, key=lambda entry: entry[0])[1]
    thread = _mapping(_mapping(first.get("metadata")).get("thread_info"))
    return not thread.get("previous_thread_id")
