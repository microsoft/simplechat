# functions_case_conversation_search.py
"""Search the conversations of legal workspaces, for the people who may read them.

``search_case_conversations`` is the only way in. It takes the id of a person and no Flask session, so a
scheduled run can search as the person it runs for.

The index suggests, and the case's record decides. For every suggestion the conversation's copy is brought
up to date and its open turns are worked out again by the function the viewer uses. Only an entry that
still reads exactly as it was indexed is returned, and its text is the one just built. So losing a role,
turning a setting off, a new mask or a withdrawn answer counts in the very next search, and an index that
is behind or wrong can only make a result go missing.

What was left out because it isn't open is never mentioned: that alone could tell someone that the words
they tried are in text they can't read. A conversation that couldn't be checked is a failure, not an
answer, so the search then says it is ``incomplete`` without naming it.
"""

import logging
from dataclasses import dataclass
from datetime import datetime

from functions_activity_logging import log_conversation_access_event
from functions_appinsights import log_event
from functions_case_reading import open_case_conversation
from functions_case_reading_policy import case_team_may_search
from functions_case_search_entries import case_search_entries, count_waiting
from functions_conversation_access import (
    CONTENT_ACCESS_ROLES, ConversationAccessError, ConversationAccessNotFoundError, assert_case_team_member,
    read_case_usage,
)
from functions_group import find_group_by_id, get_user_role_in_group
from functions_legal_workspace_policy import is_legal_workspace
from functions_settings import get_settings
from functions_workspace_agreement_policy import WorkspaceAgreementError
from public_errors import PublicError, PublicValueError

# Why a group was not searched.
NOT_AVAILABLE = "not_available"
STANDARD_WORKSPACE = "standard_workspace"
SEARCH_OFF = "search_off"
NOT_OWNER_OR_ADMIN = "not_owner_or_admin"
AGREEMENT_NEEDED = "agreement_needed"

SEARCH_SOURCES = ("chat", "agent", "workflow", "monitoring")
QUERY_LENGTH = 1000
MAX_GROUPS = 20
MAX_RESULTS = 25
DEFAULT_RESULTS = 10
# The index is asked for more than is wanted, because some of it may no longer be open.
SUGGESTIONS_PER_RESULT = 4
# Each one is read in full to check it.
MAX_CONVERSATIONS_CHECKED = 30


class CaseSearchUnavailableError(PublicError):
    """The search, a check or its record couldn't be completed, so nothing is returned."""

    status_code = 503
    code = "case_search_unavailable"
    message = "The case's conversations can't be searched right now. Try again."

    def __init__(self):
        super().__init__(self.message)


@dataclass(frozen=True)
class CaseSearchFilters:
    """Narrows a search. Times are aware, and ``before`` is not included."""

    author_ids: frozenset = frozenset()
    conversation_ids: frozenset = frozenset()
    after: datetime = None
    before: datetime = None

    def allow(self, entry):
        return (
            (not self.author_ids or entry.author_id in self.author_ids)
            and (not self.conversation_ids or entry.conversation_id in self.conversation_ids)
            and (self.after is None or entry.turn_at >= self.after)
            and (self.before is None or entry.turn_at < self.before)
        )


def _why_not(user_id, group, settings):
    """Why this person can't search this group, or ``''``. Someone outside it learns nothing about it."""
    role = get_user_role_in_group(group, user_id) if group and user_id else None
    if not role:
        return NOT_AVAILABLE
    if not is_legal_workspace(group):
        return STANDARD_WORKSPACE
    if not case_team_may_search(group, settings):
        return SEARCH_OFF
    try:
        assert_case_team_member(user_id, group, settings)
    except WorkspaceAgreementError as error:
        if error.status_code == 503:
            raise
        return AGREEMENT_NEEDED
    except ConversationAccessError:
        # The right role, but a workspace that can't be opened now, such as an inactive one.
        return NOT_AVAILABLE if role in CONTENT_ACCESS_ROLES else NOT_OWNER_OR_ADMIN
    return ""


def offers_case_search(user_id, group, settings):
    """Whether the page offers this person a search of the group's conversations.

    Only where to show it: each search checks again, and also whether they accepted the agreement.
    """
    return case_team_may_search(group, settings) and get_user_role_in_group(group, user_id) in CONTENT_ACCESS_ROLES


def refused_searches(user_id, group_ids):
    """The workspaces this person can't search now, and why. Raises when that can't be told."""
    settings = get_settings()
    try:
        reasons = {group_id: _why_not(user_id, find_group_by_id(group_id), settings) for group_id in group_ids}
    except Exception as error:
        log_event(
            "[CASE_SEARCH] Who may search a case could not be checked.",
            extra={"user_id": user_id, "error_type": type(error).__name__}, level=logging.ERROR, exceptionTraceback=True,
        )
        raise CaseSearchUnavailableError() from error
    return [{"group_id": group_id, "reason": reason} for group_id, reason in reasons.items() if reason]


def _open_entries(group, conversation_id):
    """``(title, entries by id)`` of a conversation right now, or ``None`` when that can't be told."""
    try:
        view = open_case_conversation(group, read_case_usage(group["id"], conversation_id))
        return view.title if view else "", {
            entry.id: entry for entry in case_search_entries(group["id"], conversation_id, view)
        }
    except ConversationAccessNotFoundError:
        return "", {}
    except Exception as error:  # noqa: BLE001 - what can't be checked isn't returned
        _log_unchecked(group["id"], conversation_id, error)
        return None


def _log_unchecked(group_id, conversation_id, error):
    log_event(
        "[CASE_SEARCH] A conversation could not be checked, so it was left out of a search.",
        extra={"group_id": group_id, "conversation_id": conversation_id, "error_type": type(error).__name__},
        level=logging.WARNING,
    )


def _checked(suggestions, groups, filters, limit):
    """``([(title, entry)], complete)``: what is still open and unchanged, in the order it came."""
    results, checked, seen = [], {}, set()
    for suggestion in suggestions:
        key = (suggestion.get("group_id"), suggestion.get("conversation_id"))
        # The index was asked for these groups only. It isn't trusted to have listened.
        if key[0] not in groups or not key[1] or suggestion.get("id") in seen:
            continue
        if key not in checked:
            if len(checked) == MAX_CONVERSATIONS_CHECKED:
                continue
            checked[key] = _open_entries(groups[key[0]], key[1])
        title, entries = checked[key] or ("", {})
        entry = entries.get(suggestion.get("id"))
        if entry is None or entry.content_version != suggestion.get("content_version") or not filters.allow(entry):
            continue
        seen.add(entry.id)
        results.append((title, entry))
        if len(results) == limit:
            break
    return results, None not in checked.values()


def _record(user_id, user_email, group_id, query, origin, filters, results):
    if not log_conversation_access_event(
        "case_conversations_searched", user_id=user_id, user_email=user_email, group_id=group_id,
        details={
            "query": query, "source": origin["source"], "asked_in_conversation_id": origin.get("conversation_id"),
            "run_id": origin.get("run_id"), "result_count": len(results),
            "conversation_ids": list(dict.fromkeys(entry.conversation_id for entry in results)),
            "author_ids": sorted(filters.author_ids) or None,
            "only_conversation_ids": sorted(filters.conversation_ids) or None,
            "after": filters.after.isoformat() if filters.after else None,
            "before": filters.before.isoformat() if filters.before else None,
        },
    ):
        raise CaseSearchUnavailableError()


def _public_result(title, entry, groups):
    return {
        "group_id": entry.group_id, "group_name": str(groups[entry.group_id].get("name") or ""),
        "conversation_id": entry.conversation_id, "message_id": entry.turn_message_id,
        "title": title, "text": entry.text, "asked_at": entry.turn_at.isoformat(), "author_id": entry.author_id,
        "author_name": entry.author_name,
    }


def _search(user_id, group_ids, query, index, origin, user_email, limit, filters):
    settings = get_settings()
    groups, refused = {}, []
    for group_id in group_ids:
        group = find_group_by_id(group_id)
        reason = _why_not(user_id, group, settings)
        if reason:
            refused.append({"group_id": group_id, "reason": reason})
        else:
            groups[group_id] = group
    if not groups:
        return {"results": [], "refused": refused, "coverage": [], "incomplete": False}

    coverage, generation = [], index.generation()
    for group_id, group in groups.items():
        total, waiting = count_waiting(group_id, generation)
        coverage.append({
            "group_id": group_id, "group_name": str(group.get("name") or ""), "conversations": total,
            "not_searchable_yet": waiting,
        })
    # Without a marker the index is new or gone and holds nothing. The coverage says so.
    suggestions = index.find(
        sorted(groups), query, limit=limit * SUGGESTIONS_PER_RESULT, filters=filters,
    ) if generation else []
    results, complete = _checked(suggestions, groups, filters, limit)
    for group_id in groups:
        _record(user_id, user_email, group_id, query, origin, filters, [
            entry for _title, entry in results if entry.group_id == group_id
        ])
    return {
        "results": [_public_result(title, entry, groups) for title, entry in results],
        "refused": refused, "coverage": coverage, "incomplete": not complete,
    }


def search_case_conversations(user_id, group_ids, query, *, index, origin, user_email="", limit=DEFAULT_RESULTS, filters=None):
    """Find turns in the conversations of legal workspaces that ``user_id`` runs.

    ``origin`` says where the search comes from: ``source``, and the conversation or run it is for. Every
    search is recorded for each workspace before anything is returned. ``refused`` names the workspaces
    that were not searched and why, ``coverage`` how much of each case the index doesn't have yet, and
    ``incomplete`` whether a conversation could not be checked and was left out.
    """
    query, user_id = str(query or "").strip(), str(user_id or "").strip()
    if not query or len(query) > QUERY_LENGTH:
        raise PublicValueError(f"Enter what to search for, in up to {QUERY_LENGTH:,} characters.")
    group_ids = list(dict.fromkeys(str(group_id or "").strip() for group_id in group_ids or []))
    if not group_ids or "" in group_ids or len(group_ids) > MAX_GROUPS:
        raise PublicValueError(f"Choose between 1 and {MAX_GROUPS} workspaces to search.")
    if not isinstance(origin, dict) or origin.get("source") not in SEARCH_SOURCES:
        raise ValueError("A search has to say where it comes from.")
    limit = min(max(int(limit), 1), MAX_RESULTS)
    try:
        return _search(user_id, group_ids, query, index, origin, user_email, limit, filters or CaseSearchFilters())
    except CaseSearchUnavailableError:
        raise
    except Exception as error:
        log_event(
            "[CASE_SEARCH] A search of case conversations could not be completed.",
            extra={"user_id": user_id, "group_count": len(group_ids), "error_type": type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        raise CaseSearchUnavailableError() from error
