# functions_web_search_coverage.py
"""Whether a classic chat web search found a source that answers the question, as a typed verdict.

Classic chat sends its web search results straight to the model that writes the reply; nothing
checks them first, while orchestration checks an answer's claims against its sources. In run 19
(1.0.93) the only schedule source for "When is the next crewed launch planned?" listed an
uncrewed mission as crewed. The reply rejected that source as a correction of an "earlier result"
the user never saw, and gave no date. One search had been made, and nothing asked whether its
sources answered the question.

From 1.0.101 one model call reads the question and the results and returns a typed verdict:
``answered``, what is ``missing``, and a ``follow_up_query``. When the results do not answer the
question, classic chat makes that one more search and asks again. If the question is still not
answered, the reply model is given the fact that the searches found no source for what is
missing, with the queries made, so the reply can say so instead of answering from a source that
does not support it. Nothing here reads the reply's wording.
"""

import json
import logging

from functions_appinsights import log_event

WEB_SEARCH_COVERAGE_RESULTS_LIMIT = 16000
WEB_SEARCH_COVERAGE_QUESTION_LIMIT = 2000
WEB_SEARCH_COVERAGE_MISSING_LIMIT = 300
WEB_SEARCH_COVERAGE_QUERY_LIMIT = 200
WEB_SEARCH_COVERAGE_RESPONSE_TOKENS = 400

WEB_SEARCH_COVERAGE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answered", "missing", "follow_up_query"],
    "properties": {
        "answered": {"type": "boolean"},
        "missing": {"type": "string"},
        "follow_up_query": {"type": "string"},
    },
}

WEB_SEARCH_COVERAGE_INSTRUCTIONS = (
    "You check whether web search results answer a user's question. Use only the results given; "
    "a source that the results themselves show to be wrong or about something else does not answer "
    "it. Set answered to true when the results state what the question asks for. When they do not, "
    "set missing to what the question asks that no result states, in a few words, and set "
    "follow_up_query to one short web search query that could find it. Make the query from the "
    "question and public facts only, never from personal or internal details. Leave "
    "follow_up_query empty when another search could not help. When answered is true, leave "
    "missing and follow_up_query empty."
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


def check_web_search_coverage(client, model, *, question, results_text, temporal_line):
    """Ask once whether ``results_text`` answers ``question``; a verdict dict, or None.

    None means no verdict could be had (no results, no model, or the call failed): the reply is
    then written from the results as before, and the failure is logged.
    """
    if client is None or not model or not results_text.strip() or not _clip(question, 1):
        return None
    payload = {
        "question": _clip(question, WEB_SEARCH_COVERAGE_QUESTION_LIMIT),
        "current_time": temporal_line,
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
                "name": "web_search_coverage", "strict": True, "schema": WEB_SEARCH_COVERAGE_SCHEMA,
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
    return {
        "answered": answered,
        "missing": "" if answered else _clip(reply.get("missing"), WEB_SEARCH_COVERAGE_MISSING_LIMIT),
        "follow_up_query": "" if answered else _clip(reply.get("follow_up_query"), WEB_SEARCH_COVERAGE_QUERY_LIMIT),
    }


def web_search_not_found_message(verdict, queries):
    """The fact given to the reply model when the searches found no source for the question."""
    fact = {
        "type": "web_search_coverage",
        "question_answered_by_results": False,
        "not_found": verdict.get("missing") or "",
        "searches_made": [query for query in queries if query],
    }
    return {
        "role": "system",
        "content": (
            "[WEB_SEARCH_COVERAGE]\n"
            f"{json.dumps(fact, ensure_ascii=False)}\n"
            "None of the web search results above states what not_found names. Tell the user the "
            "searches found no source for it, and answer only what the results do support."
        ),
    }
