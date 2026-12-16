# functions_orchestration_completed_results.py
"""The completed results a turn delivers when it ends with no answer (from 1.0.255).

A turn that ended without an answer used to say only why, although steps before the failed one
had finished and their results were saved. When nothing follows the attempt, its reply now names
the steps that finished and the ones that did not, and each finished result can be opened under
the reply. Nothing here calls a model for content, starts an attempt or changes how the run
ended: it states what the run already holds.

One closed table decides what can be shown: ``SHOWN_RESULTS`` names the output of each capability
that holds text written for a reader and the form it is read in, and ``NOT_SHOWN_RESULTS`` says
why each other capability has none. Nothing is chosen by reading content. A step's retained value
also holds text written for the model that answers (a web step's notes are instructions around
page excerpts), and no form returns that.

``list_completed_results`` is called once, at the ending. The read route then opens one listed
result at a time with ``listed_result``, under the person's own access at that moment.
"""

from functions_orchestration_registry import (
    CAPABILITY_ACTION_INVOKE, CAPABILITY_AGENT_INVOKE, CAPABILITY_COMPOSE, CAPABILITY_CONVERSATION_READ,
    CAPABILITY_CONVERSATION_SEARCH, CAPABILITY_CONVERSATION_SEND, CAPABILITY_DEEP_RESEARCH,
    CAPABILITY_DOCUMENT_ANALYZE, CAPABILITY_DOCUMENT_COMPARE, CAPABILITY_DOCUMENT_CREATE_FROM_REFERENCE,
    CAPABILITY_DOCUMENT_INSPECT, CAPABILITY_DOCUMENT_MERGE, CAPABILITY_DOCUMENT_REFRESH,
    CAPABILITY_DOCUMENT_SEARCH, CAPABILITY_GENERATE_IMAGE, CAPABILITY_RENDER_FILE, CAPABILITY_TABULAR_ANALYZE,
    CAPABILITY_TABULAR_INSPECT, CAPABILITY_TABULAR_MERGE, CAPABILITY_URL_FETCH, CAPABILITY_WEB_SEARCH,
    CAPABILITY_WORKFLOW_HANDOFF, CAPABILITY_WORKFLOW_PROPOSE, CAPABILITY_WORKFLOW_RESULTS,
    CAPABILITY_WORKFLOW_RUN,
)
from functions_orchestration_result_contracts import ResultRef
from functions_orchestration_result_runtime import read_complete_input


# How a retained value is read for a person.
FORM_REPLY = "reply"
FORM_TEXT = "text"
FORM_SUMMARY = "summary"
FORM_SOURCES = "sources"
RESULT_FORMS = (FORM_REPLY, FORM_TEXT, FORM_SUMMARY, FORM_SOURCES)
_TEXT_KINDS = ("markdown-v1", "text-v1")

# capability: (output, form, what the result is called). A ``None`` output is the first text
# output the step declares.
SHOWN_RESULTS = {
    CAPABILITY_AGENT_INVOKE: ("prepared", FORM_REPLY, "agent reply"),
    CAPABILITY_ACTION_INVOKE: ("prepared", FORM_REPLY, "action result"),
    CAPABILITY_WEB_SEARCH: ("prepared", FORM_SOURCES, "web sources found"),
    CAPABILITY_URL_FETCH: ("prepared", FORM_SOURCES, "web pages read"),
    CAPABILITY_DEEP_RESEARCH: ("prepared", FORM_SOURCES, "research sources found"),
    CAPABILITY_DOCUMENT_ANALYZE: ("report", FORM_TEXT, "document analysis report"),
    CAPABILITY_DOCUMENT_COMPARE: ("report", FORM_TEXT, "document comparison report"),
    CAPABILITY_TABULAR_ANALYZE: ("analysis", FORM_SUMMARY, "spreadsheet analysis"),
    CAPABILITY_COMPOSE: (None, FORM_TEXT, "prepared text"),
}

NOT_SHOWN_RESULTS = {
    CAPABILITY_DOCUMENT_SEARCH: "Passages of the person's own documents, not a result written from them.",
    CAPABILITY_DOCUMENT_INSPECT: "A description of a file for the step that changes it.",
    CAPABILITY_TABULAR_INSPECT: "A description of a table for the step that calculates from it.",
    CAPABILITY_TABULAR_MERGE: "Record rows; the file made from them is the result.",
    CAPABILITY_DOCUMENT_MERGE: "An assembly for a file; the file is the result.",
    CAPABILITY_DOCUMENT_CREATE_FROM_REFERENCE: "Changes for a file; the file is the result.",
    CAPABILITY_DOCUMENT_REFRESH: "Changes for a file; the file is the result.",
    CAPABILITY_RENDER_FILE: "The file has its own card under the reply.",
    CAPABILITY_GENERATE_IMAGE: "The image is shown in the reply itself.",
    CAPABILITY_WORKFLOW_PROPOSE: "The proposal has its own card under the reply.",
    CAPABILITY_WORKFLOW_RUN: "The workflow's run has its own card under the reply.",
    CAPABILITY_WORKFLOW_RESULTS: "The reply has its own note, and the result is read from the workflow.",
    CAPABILITY_WORKFLOW_HANDOFF: "The hand-off has its own card under the reply.",
    CAPABILITY_CONVERSATION_SEARCH: "Passages of other conversations, not a result written from them.",
    CAPABILITY_CONVERSATION_READ: "Messages of another conversation, not a result written from them.",
    CAPABILITY_CONVERSATION_SEND: "A receipt; the message is in the conversation it was sent to.",
}

STATE_SHOWN = "shown"
STATE_WITHHELD = "withheld"
STATE_NOT_READABLE = "not_readable"
RESULT_STATES = (STATE_SHOWN, STATE_WITHHELD, STATE_NOT_READABLE)
WITHHELD_FINDINGS = "findings"
WITHHELD_NOT_CHECKED = "not_checked"
_STATE_NOTES = {
    (STATE_WITHHELD, WITHHELD_FINDINGS): "withheld by the application's content rules",
    (STATE_WITHHELD, WITHHELD_NOT_CHECKED): "withheld because its content checks could not finish",
    (STATE_NOT_READABLE, None): "it can no longer be read",
}
# The most of one result that is checked and shown. The rest stays in the saved result.
MAX_RESULT_TEXT_CHARS = 60_000
_PUBLIC_FIELDS = ("step_id", "title", "capability_id", "form", "label", "state", "reason", "partial")


def _line(value):
    return " ".join(str(value or "").split())


def _source_lines(citations):
    """The web sources of a gather step as links, each address once, in the order found."""
    lines, seen = [], set()
    for citation in citations if isinstance(citations, list) else ():
        url = citation.get("url") if isinstance(citation, dict) else None
        if not isinstance(url, str) or not url.startswith(("https://", "http://")) or url in seen:
            continue
        seen.add(url)
        title = _line(citation.get("title")) or url
        for character in "\\[]":
            title = title.replace(character, "\\" + character)
        address = url.replace("<", "%3C").replace(">", "%3E").replace(" ", "%20")
        lines.append(f"- [{title}](<{address}>)")
    return "\n".join(lines)


def result_text(form, value):
    """What one retained value says to a reader, or ``""`` when it holds nothing to read."""
    if form == FORM_TEXT:
        text = value
    elif form == FORM_SUMMARY:
        text = value.get("summary") if isinstance(value, dict) else None
    elif form == FORM_REPLY:
        # The first note is the reply itself; the others are written for the answer step.
        notes = value.get("notes") if isinstance(value, dict) else None
        text = notes[0] if isinstance(notes, list) and notes else None
    elif form == FORM_SOURCES:
        text = _source_lines(value.get("citations")) if isinstance(value, dict) else None
    else:
        raise ValueError("Unknown result form.")
    return text.strip() if isinstance(text, str) else ""


def bounded_text(text):
    """The text as checked and shown, and whether it was cut."""
    return text[:MAX_RESULT_TEXT_CHARS], len(text) > MAX_RESULT_TEXT_CHARS


def _shown_reference(capability_id, task):
    """The saved output a completed step shows, or ``None`` when it has none."""
    row = SHOWN_RESULTS.get(capability_id)
    if row is None or getattr(task, "status", None) not in ("complete", "partial"):
        return None
    output, form, _label = row
    kinds = _TEXT_KINDS if form == FORM_TEXT else ("structured-v1",)
    return next((
        reference for reference in task.outputs
        if reference.kind in kinds and output in (None, reference.output_name)
        and reference.completeness.status in ("complete", "partial")
    ), None)


def _answer_step_id(plan):
    binding = plan.get("final_response")
    return binding.get("step_id") if isinstance(binding, dict) else None


def list_completed_results(plan, task_results, *, read, check, failed, saved=()):
    """The finished steps of an attempt that ended with no answer, each with its state.

    ``read(reference)`` returns the retained value under current access, ``check(text)`` the
    content check's decision on exactly the text shown, and ``failed(error)`` is told of a result
    that could not be read (it raises for a failure that must stop the ending). An entry of
    ``saved`` whose result is the same was already read and checked by this run's earlier close
    and is kept: the read route confirms access again each time the result is opened.
    """
    kept = {
        (entry.get("step_id"), (entry.get("reference") or {}).get("content_sha256")): entry
        for entry in saved or () if isinstance(entry, dict) and entry.get("state") in (STATE_SHOWN, STATE_WITHHELD)
    }
    entries = []
    for step in plan.get("steps") or ():
        step_id, capability_id = step.get("step_id"), step.get("capability_id")
        if not step.get("enabled", True) or step_id == _answer_step_id(plan):
            continue
        reference = _shown_reference(capability_id, task_results.get(step_id))
        if reference is None:
            continue
        earlier = kept.get((step_id, reference.content_sha256))
        if earlier is not None:
            entries.append(dict(earlier))
            continue
        _output, form, label = SHOWN_RESULTS[capability_id]
        entry = {
            "step_id": step_id, "title": _line(step.get("title")) or label, "capability_id": capability_id,
            "form": form, "label": label, "state": STATE_NOT_READABLE, "reason": None,
            "partial": reference.completeness.status == "partial",
            "reference": reference.to_dict(), "display_check": None,
        }
        try:
            text = result_text(form, read(reference))
        except Exception as error:
            failed(error)
            entries.append(entry)
            continue
        if not text:
            continue
        decision = check(bounded_text(text)[0])
        withheld = decision.state == STATE_WITHHELD
        entry.update(
            state=STATE_WITHHELD if withheld else STATE_SHOWN,
            reason=decision.reason if withheld else None, display_check=decision.stamp,
        )
        entries.append(entry)
    return entries


def unfinished_step_titles(plan, execution_steps):
    """The steps that failed, by title. A step that did not run because of one is left out."""
    failed = {
        step.get("step_id") for step in execution_steps or ()
        if isinstance(step, dict) and step.get("status") == "failed"
        and (step.get("failure") or {}).get("code") != "dependency_unavailable"
    }
    return [
        _line(step.get("title")) for step in plan.get("steps") or ()
        if step.get("step_id") in failed and _line(step.get("title"))
    ]


def completed_results_note(entries, unfinished):
    """The reply's fixed lines: what finished, and what did not. ``""`` when nothing finished."""
    if not entries:
        return ""
    one = len(entries) == 1
    opening = "This step finished" if one else "These steps finished"
    shown = sum(entry["state"] == STATE_SHOWN for entry in entries)
    if shown:
        opening += (
            ". Open it below to read its result:" if one
            else ". Open each one below to read its result:" if shown == len(entries)
            else ". The results that can be read open below:"
        )
    else:
        opening += ":"
    lines = [opening]
    for entry in entries:
        note = _STATE_NOTES.get((entry["state"], entry.get("reason")))
        facts = [entry["label"], *(["incomplete"] if entry.get("partial") else []), *([note] if note else [])]
        lines.append(f"- {entry['title']} ({', '.join(facts)})")
    if unfinished:
        lines += ["", "This step did not finish:" if len(unfinished) == 1 else "These steps did not finish:"]
        lines += [f"- {title}" for title in unfinished]
    return "\n".join(lines)


def completed_result_counts(entries):
    """How many listed results are in each state that occurs, in a fixed order."""
    counts = {state: sum(entry["state"] == state for entry in entries) for state in RESULT_STATES}
    return {state: count for state, count in counts.items() if count}


def listed_result(record, step_id):
    """A listed result that can be opened, as ``(entry, reference)``; ``None`` for any other step."""
    for entry in record.get("completed_results") or ():
        if entry.get("step_id") == step_id and entry.get("state") == STATE_SHOWN:
            return entry, ResultRef.from_dict(entry["reference"])
    return None


def open_listed_result(entry, reference, results):
    """The text of one listed result, opened under the caller's access now, and whether it was cut.

    A source the result came from may have changed since (an agent's settings, for one), so its
    version is not compared; whether the person may still use that source is confirmed.
    """
    with results.read_operation():
        reader = results.open_result(reference, allow_partial=True)
        value = read_complete_input(reader)
        reader.recheck()
    return bounded_text(result_text(entry["form"], value))


def public_completed_results(entries):
    """What the page is told of each listed result: never its reference or its check."""
    return [
        {name: entry[name] for name in _PUBLIC_FIELDS if entry.get(name) not in (None, False)}
        for entry in (entries if isinstance(entries, list) else ())
        if isinstance(entry, dict) and entry.get("state") in RESULT_STATES
    ]
