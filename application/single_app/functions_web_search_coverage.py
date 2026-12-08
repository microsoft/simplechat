# functions_web_search_coverage.py
"""Whether a classic chat web search found a source that answers the question, as a typed verdict.

Classic chat sends its web search results straight to the model that writes the reply; nothing
checks them first, while orchestration checks an answer's claims against its sources. In run 19
(1.0.93) the only schedule source for "When is the next crewed launch planned?" listed an
uncrewed mission as crewed. The reply rejected that source as a correction of an "earlier result"
the user never saw, and gave no date. One search had been made, and nothing asked whether its
sources answered the question.

From 1.0.101 one model call reads the question and the results and returns a typed verdict.

From 1.0.111 the verdict lists each missing item with its own typed follow-up, and the check sees
the web sources the conversation's earlier replies cited:

- ``earlier_cited_web_sources`` turns the earlier replies' web citations into typed items
  (``id``, ``url``, ``title``, ``turn``). In run 20 (WEB-07 t2) the user asked to "stick to the
  faa.gov source you used"; the check saw only the new search, accepted a different page, and the
  reply named the wrong regulation.
- A missing item's follow-up is ``search`` (with its own query), ``read_cited_source`` (an
  earlier source by its id, read through the app's URL Access path and its policy), or ``none``.
  The schema is built per call: a read is offered only when there are earlier sources and URL
  Access is open to this user, and its ``source_id`` is an enum of the ids given.
- At most ``WEB_SEARCH_COVERAGE_MAX_FOLLOW_UPS`` follow-ups run, one per missing item. In run 20
  (WEB-06) one combined follow-up search found neither of two figures.
- The not-found fact names only the items the final check still lists as missing.

Nothing here reads the reply's wording.
"""

import json
import logging

from functions_appinsights import log_event

WEB_SEARCH_COVERAGE_RESULTS_LIMIT = 16000
WEB_SEARCH_COVERAGE_QUESTION_LIMIT = 2000
WEB_SEARCH_COVERAGE_MISSING_LIMIT = 300
WEB_SEARCH_COVERAGE_QUERY_LIMIT = 200
WEB_SEARCH_COVERAGE_RESPONSE_TOKENS = 600
WEB_SEARCH_COVERAGE_MAX_FOLLOW_UPS = 2
WEB_SEARCH_COVERAGE_MAX_MISSING_ITEMS = 6
EARLIER_CITED_SOURCES_LIMIT = 20
EARLIER_CITED_TITLE_LIMIT = 200
EARLIER_CITED_URL_LIMIT = 1000

FOLLOW_UP_SEARCH = "search"
FOLLOW_UP_READ_CITED_SOURCE = "read_cited_source"
FOLLOW_UP_NONE = "none"

WEB_SEARCH_COVERAGE_INSTRUCTIONS = (
    "You check whether web search results answer a user's question. Use only the results given; "
    "a source that the results themselves show to be wrong or about something else does not answer "
    "it. earlier_cited_sources are the web sources the conversation's earlier replies cited, each "
    "with an id and the turn that cited it. When the question asks about or relies on a source used "
    "earlier, results from a different page do not answer it. Set answered to true when the results "
    "state what the question asks for, and leave missing_items empty. When they do not, list in "
    "missing_items each separate thing the question asks that no result states, most important "
    "first, each in a few words, and give each its own follow_up: read_cited_source with the id of "
    "the earlier source that should state it, search with one short web search query for that item "
    "alone, or none when neither could help. Only the first "
    f"{WEB_SEARCH_COVERAGE_MAX_FOLLOW_UPS} follow-ups are made. Make queries from the question, the "
    "earlier sources and public facts only, never from personal or internal details."
)


def _clip(value, limit):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def web_search_results_text(messages):
    """The text of the search result messages one or more searches added, in order."""
    parts = [
        message.get("content") for message in messages or ()
        if isinstance(message, dict) and isinstance(message.get("content"), str)
    ]
    return "\n\n".join(parts)[:WEB_SEARCH_COVERAGE_RESULTS_LIMIT]


def earlier_cited_web_sources(assistant_messages):
    """The web sources earlier replies cited, as typed items with ids, most recent kept.

    ``assistant_messages`` are the conversation's earlier assistant messages, oldest first, each
    with its ``web_search_citations`` and ``active_thread``. A reply a retry replaced
    (``active_thread`` False) is left out; each other reply's place in that order is its ``turn``.
    A URL cited more than once keeps its latest turn.
    """
    replies = [
        message for message in assistant_messages or ()
        if isinstance(message, dict) and message.get("active_thread") is not False
    ]
    latest = {}
    for turn, message in enumerate(replies, start=1):
        for citation in message.get("web_search_citations") or ():
            if not isinstance(citation, dict):
                continue
            url = str(citation.get("url") or "").strip()
            if not url.lower().startswith(("http://", "https://")) or len(url) > EARLIER_CITED_URL_LIMIT:
                continue
            latest.pop(url, None)
            latest[url] = {
                "url": url,
                "title": _clip(citation.get("title"), EARLIER_CITED_TITLE_LIMIT) or url,
                "turn": turn,
            }
    kept = list(latest.values())[-EARLIER_CITED_SOURCES_LIMIT:]
    return [{"id": f"S{index}", **source} for index, source in enumerate(kept, start=1)]


def _coverage_schema(source_ids):
    """The verdict schema for one call: a read is offered only for the given source ids."""
    follow_ups = [
        {
            "type": "object", "additionalProperties": False,
            "required": ["item", "follow_up", "query"],
            "properties": {
                "item": {"type": "string"},
                "follow_up": {"type": "string", "enum": [FOLLOW_UP_SEARCH]},
                "query": {"type": "string"},
            },
        },
        {
            "type": "object", "additionalProperties": False,
            "required": ["item", "follow_up"],
            "properties": {
                "item": {"type": "string"},
                "follow_up": {"type": "string", "enum": [FOLLOW_UP_NONE]},
            },
        },
    ]
    if source_ids:
        follow_ups.insert(1, {
            "type": "object", "additionalProperties": False,
            "required": ["item", "follow_up", "source_id"],
            "properties": {
                "item": {"type": "string"},
                "follow_up": {"type": "string", "enum": [FOLLOW_UP_READ_CITED_SOURCE]},
                "source_id": {"type": "string", "enum": list(source_ids)},
            },
        })
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["answered", "missing_items"],
        "properties": {
            "answered": {"type": "boolean"},
            "missing_items": {"type": "array", "items": {"anyOf": follow_ups}},
        },
    }


def _missing_item(raw, source_ids):
    """One missing item from the reply, typed; None when it names nothing."""
    if not isinstance(raw, dict):
        return None
    item = _clip(raw.get("item"), WEB_SEARCH_COVERAGE_MISSING_LIMIT)
    if not item:
        return None
    follow_up = raw.get("follow_up")
    query = _clip(raw.get("query"), WEB_SEARCH_COVERAGE_QUERY_LIMIT)
    source_id = raw.get("source_id")
    if follow_up == FOLLOW_UP_SEARCH and query:
        return {"item": item, "follow_up": FOLLOW_UP_SEARCH, "query": query, "source_id": ""}
    if follow_up == FOLLOW_UP_READ_CITED_SOURCE and source_id in source_ids:
        return {"item": item, "follow_up": FOLLOW_UP_READ_CITED_SOURCE, "query": "", "source_id": source_id}
    return {"item": item, "follow_up": FOLLOW_UP_NONE, "query": "", "source_id": ""}


def check_web_search_coverage(
    client, model, *, question, results_text, temporal_line,
    earlier_sources=(), can_read_cited_sources=False,
):
    """Ask once whether ``results_text`` answers ``question``; a verdict dict, or None.

    ``earlier_sources`` are typed items from ``earlier_cited_web_sources``. A follow-up that reads
    one is offered only when ``can_read_cited_sources`` (URL Access is open to this user).

    The verdict is ``{"answered": bool, "missing_items": [{"item", "follow_up", "query",
    "source_id"}]}``. None means no verdict could be had (no results, no model, or the call
    failed): the reply is then written from the results as before, and the failure is logged.
    """
    if client is None or not model or not results_text.strip() or not _clip(question, 1):
        return None
    earlier_sources = [source for source in earlier_sources or () if isinstance(source, dict)]
    readable_ids = [source["id"] for source in earlier_sources] if can_read_cited_sources else []
    payload = {
        "question": _clip(question, WEB_SEARCH_COVERAGE_QUESTION_LIMIT),
        "current_time": temporal_line,
        "earlier_cited_sources": earlier_sources,
        "can_read_cited_sources": bool(readable_ids),
        "results": results_text,
    }
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": WEB_SEARCH_COVERAGE_INSTRUCTIONS},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            response_format={"type": "json_schema", "json_schema": {
                "name": "web_search_coverage", "strict": True, "schema": _coverage_schema(readable_ids),
            }},
            max_completion_tokens=WEB_SEARCH_COVERAGE_RESPONSE_TOKENS,
        )
        reply = json.loads(response.choices[0].message.content or "")
    except Exception as error:
        log_event(
            "[WEB_SEARCH] The coverage check of the search results could not be made.",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        return None
    if not isinstance(reply, dict) or not isinstance(reply.get("answered"), bool):
        log_event("[WEB_SEARCH] The coverage check returned no verdict.", level=logging.WARNING)
        return None
    answered = reply["answered"]
    missing_items = [] if answered else [
        item for item in (
            _missing_item(raw, readable_ids) for raw in reply.get("missing_items") or ()
        ) if item is not None
    ][:WEB_SEARCH_COVERAGE_MAX_MISSING_ITEMS]
    return {"answered": answered, "missing_items": missing_items}


def planned_follow_ups(verdict):
    """The follow-ups to make for a verdict: one per missing item, at most the budget."""
    if not verdict or verdict.get("answered"):
        return []
    return [
        item for item in verdict.get("missing_items") or ()
        if item.get("follow_up") in (FOLLOW_UP_SEARCH, FOLLOW_UP_READ_CITED_SOURCE)
    ][:WEB_SEARCH_COVERAGE_MAX_FOLLOW_UPS]


def web_search_not_found_message(verdict, queries, read_sources=()):
    """The fact given to the reply model when the searches found no source for parts of the question.

    ``not_found`` lists only what ``verdict`` (the final check) still names as missing.
    """
    fact = {
        "type": "web_search_coverage",
        "question_answered_by_results": False,
        "not_found": [item["item"] for item in verdict.get("missing_items") or () if item.get("item")],
        "searches_made": [query for query in queries if query],
        "earlier_sources_read": [url for url in read_sources if url],
    }
    return {
        "role": "system",
        "content": (
            "[WEB_SEARCH_COVERAGE]\n"
            f"{json.dumps(fact, ensure_ascii=False)}\n"
            "None of the web search results above states what not_found lists. Tell the user the "
            "searches found no source for those items, and answer only what the results do support."
        ),
    }
