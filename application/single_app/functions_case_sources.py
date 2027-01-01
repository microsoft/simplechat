# functions_case_sources.py
"""The question a member answers before a legal workspace is combined with something else.

A legal workspace keeps the conversations that use it, and its Owner and Admins may be able to read
them. When such a conversation also uses the member's own documents, another group or another legal
workspace, the member is asked first whether they may read what is taken from there. The question is
asked once for a conversation and what it combines.

An answer is only stored here. ``functions_case_reading_policy`` compares it with what each turn used,
so a page that never asked, or sources that were not named, open nothing. A refusal is stored too, so
the member isn't asked again and again. It doesn't keep the conversation out of the case's record.
"""

from azure.cosmos.exceptions import CosmosResourceNotFoundError

from datetime import datetime, timezone

from functions_appinsights import log_event
from functions_case_reading_policy import (
    EVERYTHING, OWN_CHATS, case_team_may_read, covered_scopes, searched_everything,
)
from functions_case_records import read_sources_answers, save_sources_answer
from functions_document_source_discovery import source_catalog
from functions_group import find_group_by_id, get_user_role_in_group
from functions_own_chat_search_state import own_chat_search_enabled
from functions_settings import get_settings
from public_errors import PublicValueError

MAX_NAMED = 500


class CaseSourcesError(PublicValueError):
    """What was sent can't be recorded. The message is written for the member."""


def _own_conversation(conversation_id, user_id):
    """Refuse a conversation that isn't this person's alone. Others in a shared one were not asked."""
    # Loaded here, as in functions_case_records, so that this module loads without the application's clients.
    from config import cosmos_conversations_container
    try:
        conversation = cosmos_conversations_container.read_item(item=conversation_id, partition_key=conversation_id)
    except CosmosResourceNotFoundError:
        conversation = {}
    if not user_id or conversation.get("user_id") != user_id or conversation.get("collaboration_conversation_id"):
        raise LookupError("That conversation is no longer available.")


def _named_scopes(sources):
    if not isinstance(sources, list) or len(sources) > MAX_NAMED:
        raise CaseSourcesError("Choose valid document sources.")
    scopes = set()
    for source in sources:
        kind = source.get("kind") if isinstance(source, dict) else None
        scope_id = source.get("id") if kind == "group" else None
        if kind in ("personal", OWN_CHATS):
            scopes.add((kind, None))
        elif kind == "group" and isinstance(scope_id, str) and scope_id.strip():
            scopes.add(("group", scope_id.strip()))
        else:
            raise CaseSourcesError("Choose valid document sources.")
    return scopes


def _usable_scopes(conversation_id, user_id, settings):
    return {
        (scope["kind"], scope["id"]) for scope in source_catalog(user_id, settings, conversation_id)
        if scope["kind"] in ("personal", "group")
    }


def _stored_scopes(scopes, user_id):
    return {(kind, scope_id if kind == "group" else user_id) for kind, scope_id in scopes}


def _public_answer(answer, usable):
    return {
        "agreed": answer.agreed,
        "case_ids": sorted(answer.group_ids),
        # An answer about everything counts for as long as nothing was added to what the member can use.
        "search_all": EVERYTHING in answer.scopes and usable <= answer.scopes,
        "sources": [
            {"kind": "group", "id": scope_id} if scope_type == "group" else {"kind": scope_type}
            for scope_type, scope_id in sorted(answer.scopes - {EVERYTHING})
        ],
    }


def _questions_that_may_search_everything(conversation_id):
    # Loaded here for the same reason as in _own_conversation.
    from config import cosmos_messages_container
    return [row for row in cosmos_messages_container.query_items(
        query=(
            "SELECT c.id, c.role, c.metadata FROM c WHERE c.conversation_id = @conversation_id AND c.role = 'user' "
            "AND (c.metadata.workspace_search.document_source_selection.mode = 'all' "
            "OR IS_DEFINED(c.metadata.workspace_search.source_scope.continued_from))"
        ),
        parameters=[{"name": "@conversation_id", "value": conversation_id}], partition_key=conversation_id,
    ) if row.get("role") == "user"]


def list_answers(conversation_id, user_id):
    """What this person already answered in their own conversation, oldest first.

    ``search_all`` is for the line in chat. ``used`` is true once a message searched everything and nothing
    stored shows that it was held to less, and ``agreed_case_ids`` are the cases that may read that.
    """
    _own_conversation(conversation_id, user_id)
    answers = [answer for answer in read_sources_answers(conversation_id) if answer.user_id == user_id]
    usable = (
        _stored_scopes(_usable_scopes(conversation_id, user_id, get_settings()), user_id)
        if any(EVERYTHING in answer.scopes for answer in answers) else set()
    )
    now = datetime.now(timezone.utc)
    return {
        "answers": [_public_answer(answer, usable) for answer in answers],
        "search_all": {
            "used": searched_everything(_questions_that_may_search_everything(conversation_id), user_id),
            "agreed_case_ids": [
                case_id for case_id in sorted({case_id for answer in answers for case_id in answer.group_ids})
                if EVERYTHING in covered_scopes(answers, case_id, user_id, now)
            ],
        },
    }


def record_answer(conversation_id, user_id, payload):
    """Store an answer to exactly what the member was shown, and return all of theirs.

    ``case_ids`` are the legal workspaces the question named and ``sources`` what it said is combined
    with them. ``search_all`` stands for everything the member can use now: a workspace they join later
    was not part of the question. A search of everything leaves out a case whose agreement the member still
    has to accept, but the question named it, so it only has to be a case they belong to.
    """
    payload = payload if isinstance(payload, dict) else {}
    agreed, search_all = payload.get("agreed"), payload.get("search_all", False)
    case_ids = payload.get("case_ids")
    if type(agreed) is not bool or type(search_all) is not bool or not isinstance(case_ids, list) or not case_ids \
            or len(case_ids) > MAX_NAMED or not all(isinstance(case_id, str) and case_id for case_id in case_ids):
        raise CaseSourcesError("This answer couldn't be read. Reload the page and try again.")
    named = _named_scopes(payload.get("sources") or [])
    _own_conversation(conversation_id, user_id)

    settings = get_settings()
    usable = _usable_scopes(conversation_id, user_id, settings)
    cases = {case_id: find_group_by_id(case_id) for case_id in case_ids}
    # Said by name or not at all: what other people wrote in shared chats isn't part of "everything" here.
    chats = {(OWN_CHATS, None)} if own_chat_search_enabled(settings) else set()
    if named - usable - chats or not all(
        ("group", case_id) in usable or (search_all and get_user_role_in_group(group, user_id))
        for case_id, group in cases.items()
    ):
        raise CaseSourcesError("One of these workspaces is no longer available. Review your sources.")
    if not all(case_team_may_read(group, settings) for group in cases.values()):
        raise CaseSourcesError("What this workspace keeps has changed. Reload the page and try again.")
    # The question named the cases too, and each of two cases is something else to the other.
    scopes = named | {("group", case_id) for case_id in case_ids} | (usable if search_all else set())
    if not search_all and len(scopes) < 2:
        raise CaseSourcesError("Choose valid document sources.")

    save_sources_answer(
        conversation_id, user_id, agreed=agreed, group_ids=set(case_ids), scopes={
            *_stored_scopes(scopes, user_id), *((EVERYTHING,) if search_all else ()),
        },
    )
    log_event(
        "[CASE_SOURCES] A member answered whether a case team may read what is combined with the case.",
        extra={
            "conversation_id": conversation_id, "user_id": user_id, "agreed": agreed, "group_ids": sorted(set(case_ids)),
            "source_count": len(scopes), "search_all": search_all,
        },
    )
    return list_answers(conversation_id, user_id)
