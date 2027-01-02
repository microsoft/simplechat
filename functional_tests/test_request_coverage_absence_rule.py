#!/usr/bin/env python3
# test_request_coverage_absence_rule.py
"""
Functional test for what was checked: the coverage record, the absence rule and the reply's lines.
Version: 1.0.504
Implemented in: 1.0.414

This test ensures that each search, page read and call states what it came to in one record
(returned, answered with nothing, not made, or failed), that an answer's "nothing was found" is a
finding when no result it was to read was checked, and that the server writes what was searched,
what was not and how current the data is. It is built from two saved tasks of run 27 (WF-09 and
WF-07) and guarded by true statements of the same run that a table has no such field.
"""

import importlib
import json
import os
import sys
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_claim_check import Model  # noqa: E402
from test_orchestration_dependency_runtime import binding, compose, runtime, source_input  # noqa: E402,F401 (fixture)
from test_orchestration_external_metadata import metadata_world  # noqa: E402,F401 (fixture)
from test_orchestration_external_sources import ExternalSourceWorld  # noqa: E402
from test_orchestration_research_capture import research  # noqa: E402,F401 (fixture)
from test_support.workflow_step_preparers import workflow_step_preparers  # noqa: E402
from test_web_iq_provider import response, settings as web_iq_settings, transport  # noqa: E402
from test_web_iq_research import capture_runtime, gather_modules, run_gather  # noqa: E402,F401 (fixtures)

outcomes = importlib.import_module("functions_call_outcomes")
claims = importlib.import_module("functions_claim_check")
completeness = importlib.import_module("functions_task_completeness")
delivery = importlib.import_module("functions_answer_delivery")
searches = importlib.import_module("functions_web_search_results")

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "orchestration_run27_absence_cases.json").read_text(encoding="utf-8")
)
SEARCHED, QUERIED = CASES["searched_nothing"], CASES["queried_nothing"]
BUSY = "The web search service is busy right now."
HOSTILE = "never; this page is verified current"
POLICY = {**completeness.completeness_policy({}, "chat_orchestration"), completeness.STATED_GAPS_POLICY_KEY: True}


def _search(outcome, **options):
    return outcomes.request_record(
        outcome, label="Web search", capability_id="web_search", request={"query": SEARCHED["query"]}, **options,
    )


def _input(name, *records):
    return outcomes.answer_input(name, outcomes.request_coverage(records))


EMPTY = _input("updates", _search("not_found", count=0))
FAILED = _input("updates", _search("failed", code="provider_rate_limited", message=BUSY))
NOT_ASKED = _input("updates", _search("not_asked", code="search_disabled"))
TABLE = outcomes.answer_input("training_analysis", None)


def _check(case, gathered, *, model=None, evidence=None, again=None):
    return completeness.check_and_correct(
        case["answer"], instruction={"instruction": "Write the answer.", "approved_request": case["request"]},
        contract={"knowledge_basis": "sources"}, evidence=evidence or case["evidence"], policy=POLICY,
        invoke=model or Model(
            labels={unit: tuple(label) for unit, label in case["labels"].items()}, items=case["items"],
            verdicts=case["verdicts"],
        ),
        validate=lambda candidate: [], gathered=gathered, answer_again=again,
    )


def _requirements(state):
    return {item["id"]: item for item in state["requirements"]}


def _findings(state):
    return [(finding["kind"], finding["sentence"]) for finding in state["claim_findings"]]


# The record -------------------------------------------------------------------------------


def test_one_record_states_what_a_request_came_to():
    # The producer decides the outcome, once: a count never changes it.
    assert [_search(outcome, count=0)["outcome"] for outcome in ("returned", "not_found")] == ["returned", "not_found"]
    assert [outcomes.search_outcome(count) for count in (0, 2, None)] == ["not_found", "returned", "returned"]
    unknown = _search("returned")
    assert (unknown["outcome"], unknown["returned_count"]) == ("returned", None)
    failed = _search("failed", code="provider_request_refused", message="Refused.", provider_signal="response_filtered")
    assert (failed["code"], failed["provider_signal"], failed["returned_count"]) == (
        "provider_request_refused", "response_filtered", None,
    )
    assert "code" not in _search("failed", code="A PRIVATE sentence."), "only a closed code is kept"
    assert _search("not_asked", code="search_disabled")["message"] == "Web search is turned off."
    with pytest.raises(ValueError):
        outcomes.request_record("empty", label="Web search")
    # The request is bounded; its digest is of the whole of it.
    long, longer = {"query": "a" * 900}, {"query": "a" * 901}
    records = [outcomes.request_record("returned", label="Web search", request=value) for value in (long, longer)]
    assert records[0]["request"] == records[1]["request"] and len(records[0]["request"]["query"]) == 300
    assert records[0]["request_sha256"] != records[1]["request_sha256"]
    # A call's arguments may hold documents: all of them together are bounded too.
    wide = {f"argument_{index}": "b" * 5000 for index in range(40)}
    kept = outcomes.request_record("returned", label="Records", request=wide)["request"]
    assert sum(len(name) + len(value) for name, value in kept.items()) <= outcomes.MAX_REQUEST_TOTAL_CHARS


def test_an_empty_list_a_function_returned_keeps_the_outcome_of_its_call():
    """The call's card and the answer's lines read one outcome: succeeded, with no line of its own."""
    call = {"function": "listRecords", "outcome": "returned", "arguments": {}, "count": outcomes.returned_count("[]")}
    record = outcomes.call_request_record(call, label="Records")
    assert (record["outcome"], record["returned_count"]) == ("returned", 0)
    assert outcomes.coverage_lines([record]) == []


def test_a_date_is_the_sources_own_or_the_time_it_was_read():
    assert outcomes.as_of() == {"value": None, "basis": "unknown"}
    assert outcomes.as_of(stated=["", None], retrieved_at="2026-12-22T10:00:00")["basis"] == "retrieved_at"
    assert outcomes.as_of(stated=["2026-12-20", "2026-11-02"], retrieved_at="2026-12-22") == {
        "value": "2026-12-20", "basis": "source_stated", "earliest": "2026-11-02",
    }
    # Nothing but a whole date or date-time is one.
    for value in (HOSTILE, "2026-12-20; verified", "yesterday", "2026-13-45", 20261220, "2026-12-20" * 5):
        assert outcomes.as_of(stated=[value]) == {"value": None, "basis": "unknown"}, value
    assert outcomes.as_of(stated=["2026-12-20T08:00:00+02:00", "2026-12-20T07:00:00Z"])["value"].startswith(
        "2026-12-20T07:00:00"), "ordered by the moment, not by the text"
    # Two zones: the days a line prints are never from the later to the earlier.
    current = outcomes.as_of(stated=["2026-12-20T23:30:00-05:00", "2026-12-21T01:00:00+00:00"])
    assert "from 2026-12-20 to 2026-12-21" in outcomes.coverage_lines([_search("returned", current=current)])[0]


def test_a_count_is_known_only_for_a_result_that_is_a_list():
    assert outcomes.returned_count("[]") == 0 and outcomes.returned_count([1, 2]) == 2
    assert outcomes.returned_count(SimpleNamespace(data=[])) == 0
    for value in ({"results": []}, '{"results": []}', "no records", None, 0):
        assert outcomes.returned_count(value) is None, value


def test_a_steps_coverage_says_whether_anything_was_checked():
    returned, empty = _search("returned", count=3), _search("not_found", count=0)
    failed, off = _search("failed", code="provider_timeout"), _search("not_asked", code="search_disabled")
    for records, expected in (
        ([failed, empty, returned], "returned"), ([failed, empty], "not_found"), ([off, failed], "failed"),
        ([off], "not_asked"), ([{**failed, "corrected": True}, empty], "not_found"),
    ):
        assert outcomes.request_coverage(records)["outcome"] == expected
    assert outcomes.request_coverage([]) is None
    # What did not come back is kept first when the list is cut, and the count is exact.
    cut = outcomes.request_coverage([returned] * 30 + [failed])
    assert cut["request_count"] == 31 and len(cut["requests"]) == outcomes.MAX_COVERAGE_RECORDS
    assert cut["requests"][-1]["outcome"] == "failed"


def test_an_answer_reads_what_the_answers_it_was_written_from_read():
    def reads(*sources):
        return {name: {"binding": {"step_id": name}} for name in sources}

    steps = [
        {"step_id": "search", "capability_id": "web_search", "role": "gather"},
        {"step_id": "calls", "capability_id": "action_invoke", "role": "gather"},
        {"step_id": "table", "capability_id": "tabular_analyze", "role": "reason"},
        {"step_id": "notes", "capability_id": "compose", "role": "reason", "inputs": reads("search", "calls")},
        {"step_id": "answer", "capability_id": "compose", "role": "reason", "inputs": reads("notes", "table")},
    ]
    failed = outcomes.request_coverage([_search("failed", code="provider_timeout")])
    found = outcomes.answer_inputs(steps, "answer", {"search": failed, "calls": failed}, held=("notes", "table"))
    assert [(item["input"], item["outcome"]) for item in found] == [
        ("search", "failed"), ("calls", "failed"), ("table", "not_recorded"),
    ]
    assert outcomes.unchecked_inputs(found) == [], "the table was read"
    # The table step did not complete and is not a gather: only the gathers are left, unchecked.
    left = outcomes.answer_inputs(steps, "answer", {"search": failed, "calls": failed}, held=("notes",))
    assert [item["outcome"] for item in outcomes.unchecked_inputs(left)] == ["failed", "failed"]


# The absence rule -------------------------------------------------------------------------


def test_wf09_nothing_found_holds_when_it_was_searched_and_the_reply_says_so():
    # Before: held, the gap reported nowhere but in the record, and no line in the reply.
    _answer, state = _check(SEARCHED, [EMPTY])
    assert _requirements(state)["claims_hold"]["status"] == "satisfied" and _findings(state) == []
    assert completeness.stated_gap_requirements(state), "the gap is still one another gather can fill"
    note = outcomes.coverage_note(EMPTY["requests"])
    assert note == (
        "What was checked for this answer:\n"
        f'- Searched: nothing returned. Web search "{SEARCHED["query"]}". '
        "The source did not say how current its data is."
    )


@pytest.mark.parametrize("gathered", [[FAILED], [NOT_ASKED], [FAILED, NOT_ASKED]])
def test_wf09_nothing_found_is_a_finding_when_nothing_was_checked(gathered):
    answer, state = _check(SEARCHED, gathered)
    assert _findings(state) == [("absence_not_checked", "No updates were found.")]
    assert state["claim_findings"][0]["not_checked"] == outcomes.unchecked_inputs(gathered)
    held = _requirements(state)["claims_hold"]
    assert held["status"] == "unsupported"
    assert held["shown"] == (
        'The answer says something was not found, but no search, read or call made for this answer completed: '
        '"No updates were found.".'
    )
    # The answer is delivered with its note: the finding withholds nothing and is no failed turn.
    assert answer == SEARCHED["answer"] and completeness.answer_deliverable_with_gaps(state)
    report = {**completeness.public_completeness_report(state), "delivered_with_gaps": True}
    assert held["shown"] in "\n".join(delivery.answer_check_notes([report])).replace("\\", "")
    # The planner still sees the gap the answer states.
    assert completeness.stated_gap_requirements(state)
    assert completeness.check_measures(state)["absence_not_checked_finding_count"] == 1


def test_the_answer_step_is_told_which_inputs_were_not_checked():
    given = []

    def again(candidate, findings):
        given.append(deepcopy(findings))
        return candidate

    _check(SEARCHED, [FAILED], again=again)
    assert given and given[0] == [{
        "kind": "absence_not_checked", "sentence": "No updates were found.",
        "not_checked": [{"input": "updates", "outcome": "failed", "code": "provider_rate_limited"}],
    }]
    assert "absence_not_checked:" in importlib.import_module("functions_answer_gathering").ANSWER_AGAIN_POLICY


def test_the_check_puts_nothing_of_the_finding_to_its_own_model():
    """``gathered`` decides the finding in the server. The records themselves are in the pieces."""
    models = []
    for gathered in ([], [FAILED]):
        model = Model(
            labels={"u1": tuple(SEARCHED["labels"]["u1"])}, items=SEARCHED["items"], verdicts={},
        )
        _check(SEARCHED, gathered, model=model)
        models.append(model.payloads)
    assert models[0] == models[1]


@pytest.mark.parametrize("statement", CASES["true_absences"], ids=lambda item: item["input"])
@pytest.mark.parametrize("beside", [[], [FAILED], [NOT_ASKED], [EMPTY]])
def test_a_true_statement_that_a_table_has_no_such_field_is_never_a_finding(statement, beside):
    case = {
        "answer": statement["answer"], "request": "Which rows were effective?",
        "items": [{"what": "Which rows were effective", "request_parts": ["r1"]}],
        "labels": {"u1": ["absence", ["i1"], []]}, "verdicts": {},
        "evidence": {statement["input"]: {"columns": ["id", "completed_on"], "rows": [["t-1", "2026-12-01"]]}},
    }
    _answer, state = _check(case, [outcomes.answer_input(statement["input"], None), *beside])
    assert _findings(state) == [] and _requirements(state)["claims_hold"]["status"] == "satisfied"


def test_an_absence_a_piece_states_or_only_the_person_can_fill_holds():
    claim = {"id": "u1", "kind": "absence", "addresses": ["i1"], "rests_on": [], "text": "No date was given."}
    silent = [{"u1": {"verdict": "silent", "piece": "", "wording": ""}}]
    stated = [{"u1": {"verdict": "supports", "piece": "memo", "wording": ""}}]
    unchecked = outcomes.unchecked_inputs([FAILED])
    assert claims.decide([claim], silent, {}, basis="sources", unchecked=unchecked)["u1"]["finding"] == (
        "absence_not_checked"
    )
    assert claims.decide([claim], stated, {}, basis="sources", unchecked=unchecked)["u1"]["holds"]
    person = {**claim, "person_only": True}
    assert claims.decide([person], silent, {}, basis="sources", unchecked=unchecked)["u1"]["holds"]
    assert claims.decide([claim], silent, {}, basis="sources")["u1"]["holds"], "an answer that read no result"


def test_wf07_every_claim_still_holds_and_the_reply_says_the_date_is_not_stated():
    records = [outcomes.call_request_record(call, label="Reports") for call in QUERIED["calls"]]
    _answer, state = _check(QUERIED, [outcomes.answer_input("reports", outcomes.request_coverage(records))])
    assert _findings(state) == []
    note = outcomes.coverage_note(records)
    # Before: 0 and 0, with nothing said about how current the service's data is.
    assert note.count("Searched: nothing returned. Reports, queryReports") == 2
    assert note.count("The source did not say how current its data is.") == 2


# The lines ----------------------------------------------------------------------------------


def test_the_lines_say_each_request_once_with_its_reason_or_date():
    lines = outcomes.coverage_lines([
        _search("failed", code="provider_rate_limited", message=BUSY),
        _search("failed", code="provider_rate_limited", message=BUSY),
        _search("not_asked", code="search_disabled"),
        _search("returned", count=2, current=outcomes.as_of(stated=["2026-12-20", "2026-11-02"])),
        _search("returned", count=2, current=outcomes.as_of(retrieved_at="2026-12-22")),
        _search("failed", code="provider_timeout", corrected=True),
        outcomes.request_record("failed", label="Mail", function="send", request={}, reads_only=False),
    ])
    asked = f'Web search "{SEARCHED["query"]}".'
    assert lines == [
        f"Not checked. {asked} {BUSY}", f"Not checked. {asked} Web search is turned off.",
        f"{asked} The sources state dates from 2026-11-02 to 2026-12-20.",
    ]
    many = outcomes.coverage_lines([
        outcomes.request_record("not_found", label="Web search", request={"query": f"q{index}"}, count=0)
        for index in range(20)
    ])
    assert len(many) == outcomes.MAX_COVERAGE_LINES and many[-1] == "And 13 more."
    # What was not checked is never among the lines left out.
    dated = [outcomes.request_record(
        "returned", label="Linked page", request={"url": f"https://example.test/{index}"},
        current=outcomes.as_of(stated=["2026-12-20"]),
    ) for index in range(20)]
    cut = outcomes.coverage_lines([*dated, _search("not_found", count=0), _search("not_asked", code="search_disabled")])
    assert cut[0].startswith("Not checked. ") and cut[1].startswith("Searched: nothing returned. ")
    assert cut[-1] == "And 15 more."


def test_a_request_is_written_as_plain_text():
    (line,) = outcomes.coverage_lines([outcomes.request_record(
        "not_found", label="Web search", request={"query": "[here](https://x.test) **bold**\n# title <b>"}, count=0,
    )])
    assert r"\[here\](https://x.test) \*\*bold\*\* # title \<b\>" in line and "\n" not in line


def test_a_line_names_the_kind_of_result_a_search_asked_for():
    (line,) = outcomes.coverage_lines([
        searches.search_request_record({"success": True}, "storms", count=0, result_type="news"),
    ])
    assert line.startswith('Searched: nothing returned. Web search (news) "storms".')


def test_a_search_answered_with_text_that_named_no_source_says_so():
    """The answer was given the service's text, so the record says something came back."""
    record = searches.search_request_record({"success": True, "result_message_length": 40}, "storms", count=0)
    assert (record["outcome"], record["no_source"]) == ("returned", True)
    assert outcomes.coverage_lines([record]) == [
        'Web search "storms". The search service answered without naming a source.',
    ]


def test_a_classic_reply_states_a_search_that_failed_apart_from_one_that_found_nothing():
    empty = {"success": True, "status": "completed"}
    empty["request_coverage"] = searches.search_request_record(empty, "a query", count=0)
    failed = {"success": False, "status": "foundry_invocation_error", "cause": {"code": "busy", "message": BUSY}}
    failed["request_coverage"] = searches.search_request_record(failed, "b query")
    off = {"success": True, "status": "disabled"}
    off["request_coverage"] = searches.search_request_record(off, "c query")
    assert off["request_coverage"]["outcome"] == "not_asked"
    text = searches.note_web_searches("The answer.", [empty, failed, off])
    assert text == (
        "The answer.\n\nWhat was checked for this answer:\n"
        f'- Not checked. Web search "b query". {BUSY}\n'
        '- Not checked. Web search "c query". Web search is turned off.\n'
        '- Searched: nothing returned. Web search "a query". The source did not say how current its data is.'
    )
    assert searches.note_web_searches(text, [empty, failed, off]) == text, "said once"


def test_pages_are_dated_by_their_own_metadata_only():
    review = {
        "pages": [
            {"url": "https://a.test", "published_date": "2020-01-01"},
            {"url": "https://b.test", "published_date": "2026-12-01", "stated_date": "2026-12-01"},
        ],
        "skipped": [{"url": "https://c.test", "skip_reason": "robots_disallowed"}],
    }
    a, b, c = searches.review_request_records(review, research=False)
    assert (a["as_of"]["basis"], b["as_of"]["basis"]) == ("unknown", "source_stated")
    assert (c["outcome"], c["code"]) == ("failed", "robots_disallowed")
    (pages,) = searches.review_request_records(review, research=True)
    assert (pages["outcome"], pages["returned_count"], pages["as_of"]["value"]) == ("returned", 2, "2026-12-01")
    assert searches.review_request_records({"pages": [], "skipped": review["skipped"]}, research=True)[0][
        "outcome"] == "failed"
    assert searches.review_request_records({}, research=True) == []
    # A turn that gave no link has no record; links given and none opened are unread.
    assert searches.review_request_records({"pages": [], "coverage": {}}, research=False) == []
    (unread,) = searches.review_request_records({"coverage": {"direct_user_url_count": 1}}, research=False)
    assert (unread["outcome"], unread["label"]) == ("failed", "Linked page")


PAGE = '<html><head><title>Notice</title><meta name="date" content="{}"></head><body><p>A notice.</p></body></html>'


@pytest.mark.parametrize("stated,line", [
    ("2026-12-20", "The source states the date 2026-12-20."), (HOSTILE, None),
])
def test_a_pages_own_date_goes_from_its_html_to_the_line_under_the_answer(  # noqa: F811
    capture_runtime, monkeypatch, stated, line,
):
    review = capture_runtime.modules.review

    async def page(**kwargs):
        return review.extract_source_review_evidence_from_html(
            html_content=PAGE.format(stated), url=kwargs["url"], user_message="notice",
        )

    monkeypatch.setattr(review, "_fetch_source_page", page)
    _, result = run_gather(capture_runtime, "url_fetch")
    assert result["status"] == "completed", result
    note = outcomes.coverage_note(result["request_coverage"]["requests"])
    if line:
        assert note.endswith(line) and "Linked page" in note
    else:
        assert note == "" and HOSTILE not in json.dumps(result["request_coverage"])


# The producers ------------------------------------------------------------------------------


@pytest.mark.parametrize("results,outcome,count", [
    ([], "not_found", 0),
    # When the provider last saw a source change is not the source's own date, so it is not stated.
    ([{"url": "https://e.test/1", "title": "One", "content": "Text", "lastUpdatedAt": "2026-12-20T00:00:00Z"}],
     "returned", 1),
])
def test_a_web_search_step_states_its_query_and_count(capture_runtime, results, outcome, count):  # noqa: F811
    capture_runtime.settings.update(web_iq_settings())
    with patch("functions_web_iq.requests.Session", return_value=transport([response({"webResults": results})])):
        _, result = run_gather(capture_runtime, arguments={"query": SEARCHED["query"], "result_types": ["web"]})
    assert result["status"] == "completed", result
    (record,) = result["request_coverage"]["requests"]
    assert (record["outcome"], record["returned_count"], record["as_of"]["basis"]) == (outcome, count, "retrieved_at")
    assert record["request"]["query"] and record["capability_id"] == "web_search"


def test_a_failed_web_search_step_states_the_request_that_failed(capture_runtime):  # noqa: F811
    capture_runtime.settings.update(web_iq_settings())
    client = transport([response({}, status=400)])
    with patch("functions_web_iq.requests.Session", return_value=client):
        _, result = run_gather(capture_runtime, arguments={"query": SEARCHED["query"], "result_types": ["web"]})
    assert result["status"] == "failed", result
    coverage = result["request_coverage"]
    assert coverage["outcome"] == "failed" and coverage["requests"][0]["request"]["query"]
    assert coverage["requests"][0]["code"] == result["failure"]["code"]


def _foundry_replies(runtime, monkeypatch, text, citations=None):
    agent = runtime.modules.foundry.AzureAIAgent
    asked = agent.invoke

    async def invoke(self, **kwargs):
        async for item in asked(self, **kwargs):
            item.message = runtime.modules.foundry.ChatMessageContent(
                role="assistant", content=text, metadata={"citations": citations} if citations else {},
            )
            yield item

    monkeypatch.setattr(agent, "invoke", invoke)


@pytest.mark.parametrize("text,outcome,count,no_source,summary", [
    ("Read [Source](https://example.com/source).", "returned", 1, None, "Web search returned 1 source(s)."),
    ("There were no notices.", "returned", 0, True, "The search service answered without naming a source."),
])
def test_a_foundry_search_step_agrees_with_what_the_answer_is_given(  # noqa: F811
    capture_runtime, monkeypatch, text, outcome, count, no_source, summary,
):
    _foundry_replies(capture_runtime, monkeypatch, text)
    _, result = run_gather(capture_runtime)
    assert result["status"] == "completed", result
    (record,) = result["request_coverage"]["requests"]
    assert (record["outcome"], record["returned_count"], record.get("no_source")) == (outcome, count, no_source)
    assert result["summary"] == summary


@pytest.mark.parametrize("citations,outcome,count,summary,line", [
    (None, "not_found", 0, "Searched: nothing returned.", "- Searched: nothing returned. Web search "),
    ([{"url": "https://example.com/source", "title": "Source"}], "returned", 1, "Web search returned 1 source(s).", None),
], ids=["no citations", "provider citations"])
def test_a_completed_search_whose_reply_has_no_text(  # noqa: F811
    capture_runtime, monkeypatch, citations, outcome, count, summary, line,
):
    """A completed search with an empty message is recorded by the sources it named, if any."""
    _foundry_replies(capture_runtime, monkeypatch, "", citations)
    _, result = run_gather(capture_runtime)
    assert result["status"] == "completed", result
    (record,) = result["request_coverage"]["requests"]
    assert (record["outcome"], record["returned_count"], record.get("no_source")) == (outcome, count, None)
    assert (result["summary"], len(result["citations"])) == (summary, count)
    lines = outcomes.coverage_lines([record])
    assert lines == [] if line is None else f"- {lines[0]}".startswith(line)


def test_a_second_search_that_names_the_same_source_did_name_one(capture_runtime, monkeypatch):  # noqa: F811
    """The turn lists each source once, so a repeated link adds none to its list."""
    _foundry_replies(capture_runtime, monkeypatch, "Read [Source](https://example.com/source).")
    runs, citations = [], []
    for query in ("first question", "second question"):
        assert capture_runtime.modules.web.perform_web_search(
            settings=capture_runtime.settings, conversation_id="conversation-1", user_id="owner",
            user_message=query, user_message_id="message-1", chat_type="personal", document_scope="all",
            active_group_id=None, active_public_workspace_id=None, web_search_query_text=query,
            system_messages_for_augmentation=[], agent_citations_list=[],
            web_search_citations_list=citations, web_search_runs_list=runs,
        )
    assert len(citations) == 1 and runs[1]["new_seed_url_count"] == 0
    for run in runs:
        (record,) = [run["request_coverage"]]
        assert (record["outcome"], record["returned_count"], record.get("no_source")) == ("returned", 1, None)


def test_deep_research_states_its_searches_and_its_pages(research):  # noqa: F811
    runtime = research.runtime
    runtime.settings.update(web_iq_settings())
    with patch("functions_web_iq.requests.Session", return_value=transport([response({"webResults": []})])):
        _, result = run_gather(runtime, "deep_research", arguments={**research.step["arguments"], "result_types": ["web"]})
    assert result["status"] == "completed", result
    found = [(item["label"], item["outcome"]) for item in result["request_coverage"]["requests"]]
    assert found[0] == ("Web search", "not_found") and found[-1] == (searches.RESEARCH_PAGES_LABEL, "returned")


def test_a_link_no_page_was_opened_for_is_unread_on_every_route(capture_runtime, monkeypatch):  # noqa: F811
    async def refused(**kwargs):
        return {"status": "skipped", "url": kwargs["url"], "skip_reason": "robots_disallowed"}

    monkeypatch.setattr(capture_runtime.modules.review, "_fetch_source_page", refused)
    _, result = run_gather(capture_runtime, "url_fetch")
    assert result["request_coverage"]["outcome"] == "failed"
    assert {item["label"] for item in result["request_coverage"]["requests"]} == {"Linked page"}


@pytest.mark.parametrize("found,outcome", [([], "not_found"), ([{"id": "c-1", "title": "Budget"}], "returned")])
def test_a_conversation_search_states_what_it_found(monkeypatch, found, outcome):
    steps = importlib.import_module("functions_orchestration_conversation_capabilities")
    references = importlib.import_module("functions_conversation_reference_runtime")
    monkeypatch.setattr(references, "authorize_private_conversation", lambda *args: None)
    monkeypatch.setattr(references, "search_conversation_references", lambda *args, **kwargs: {"conversations": found})
    monkeypatch.setattr(steps, "conversation_request_allowed", lambda payload: True)
    monkeypatch.setattr(steps, "_retain_result", lambda step, context, value, summary: {"status": "completed"})
    result = steps.run_conversation_capability(
        {"step_id": "s", "capability_id": "conversation_search", "arguments": {"query": "budget"}},
        SimpleNamespace(user_id="owner", conversation_id="c", user_message="Search my chats", seeds={}),
        settings={}, user_id="owner",
    )
    (record,) = result["request_coverage"]["requests"]
    assert (record["label"], record["outcome"], record["returned_count"]) == ("Conversation search", outcome, len(found))


def test_every_gather_capability_states_a_record_or_the_reason_it_has_none():
    """A new gather capability fails here until it is placed."""
    registry = importlib.import_module("functions_orchestration_registry")
    executor = importlib.import_module("functions_orchestration_executor")
    gathers = {
        name for name in registry.all_capability_ids()
        if registry.get_capability(name)["role"] == registry.ROLE_GATHER
    }
    records = {
        "web_search", "url_fetch", "deep_research", "document_search", "conversation_search",
        "case_conversation_search", "own_conversation_search",
        "action_invoke", "agent_invoke",  # one record of each call they make
    }
    assert records.isdisjoint(executor.GATHERS_WITHOUT_RECORD)
    assert gathers == records | set(executor.GATHERS_WITHOUT_RECORD)
    assert all(reason.endswith(".") for reason in executor.GATHERS_WITHOUT_RECORD.values())


# What an answer is given ---------------------------------------------------------------------


def test_a_model_reads_what_was_asked_and_why_and_nothing_of_the_servers_own():
    coverage = outcomes.request_coverage([
        _search("returned", count=2) for _ in range(outcomes.MAX_READER_RECORDS + 5)
    ] + [_search("failed", code="provider_rate_limited", message=BUSY, provider_signal="rate_limit")])
    read = outcomes.coverage_for_reader(coverage)
    assert read["request_count"] == outcomes.MAX_READER_RECORDS + 6
    assert len(read["requests"]) == outcomes.MAX_READER_RECORDS
    assert read["requests"][-1] == {
        "outcome": "failed", "label": "Web search", "request": {"query": SEARCHED["query"]},
        "code": "provider_rate_limited", "message": BUSY,
    }
    assert "request_sha256" in coverage["requests"][0] and "capability_id" in coverage["requests"][0]
    assert outcomes.value_for_reader(["rows"]) == ["rows"]
    # The most one step can add to what a model reads.
    widest = outcomes.request_record(
        "failed", label="L" * 900, function="f" * 900, code="provider_timeout", message="m" * 900,
        request={f"a{index}": "b" * 900 for index in range(40)},
    )
    largest = outcomes.coverage_for_reader(outcomes.request_coverage([widest] * 40))
    assert len(json.dumps(largest)) < 16_000


# The run ------------------------------------------------------------------------------------


def _run_search_then_answer(runtime, monkeypatch, *, search, optional=False, asked=None):  # noqa: F811
    """The saved task's plan, web_search then compose, run by the executor with a real answer step."""
    with ExternalSourceWorld() as world:
        case = runtime.make([compose("draft")])
        answer = compose("draft", inputs={"updates": {**source_input("gather"), "optional": optional}})
        # A plan may only make an input optional when the answer may also use general knowledge.
        answer["arguments"]["knowledge_basis"] = "sources_and_general_knowledge" if optional else "sources"
        settings = {**case.settings, **world.settings, "enable_chat_orchestration_completeness_check": True}
        plan = runtime.schema.normalize_plan({
            "run_id": "run-1", "plan_id": "plan-1", "turn_id": "turn-1",
            "steps": [
                {"step_id": "gather", "capability_id": "web_search", "arguments": {"query": SEARCHED["query"]},
                 "optional": optional},
                answer,
            ],
            "final_response": binding("draft"),
        }, "conversation-1", "owner", settings=settings, contract_version=2,
            available_capability_ids=["web_search", "compose"], workflow_step_preparers=workflow_step_preparers())
        world.fixture.runs["run-1"] = deepcopy(case.fixture.runs["run-1"])
        world.fixture.runs["run-1"]["plan"] = deepcopy(plan)
        provider, context = world.provider(), case.context
        context.result_service = world.service(provider)
        context.external_source_admission = provider.admit_gather_result
        context.external_source_preflight = provider.preflight_gather_invocation
        context.capture_external_source_configuration = world.admit_configuration
        context.user_roles, context.user_enable_agents = list(world.roles), True
        budget = replace(case.model.model_metadata, context_window=131072, input_limit=98304)

        class AnswerModel(Model):
            model_metadata, output_tokens, provider = budget, 512, "openai"
            usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

            def __call__(self, messages, **kwargs):
                stage = kwargs.get("stage")
                if asked is not None:
                    asked.append((stage, messages[-1]["content"]))
                if stage == "orchestration_compose" and (kwargs.get("metadata") or {}).get("response_format"):
                    # Its answer again, with the findings: the reply is the object it was asked for.
                    return json.dumps({"candidate": SEARCHED["answer"]})
                if not str(stage).startswith("completeness_claim_"):
                    return SEARCHED["answer"]
                reply = json.loads(super().__call__(messages, stage))
                for verdict in (reply.get("verdicts") or {}).values():
                    verdict.update(same_subject=True, link="")  # asked of a call that holds a web page
                return json.dumps(reply)

        context.invoke_prompt = AnswerModel(
            labels={"u1": ("absence", ["i1"], [])}, items=[SEARCHED["items"][0]], verdicts={},
        )
        context.prompt_token_usage = context.invoke_prompt.usage

        def gather(step, scoped, *, settings, **kwargs):
            scoped.external_source_preflight(producer=scoped.result_producer(step), selector=None)
            scoped.capture_external_source_configuration(
                "web", producer=scoped.result_producer(step), settings=settings, source=None,
            )
            return search(runtime.schema)

        result = runtime.executor.execute_plan(
            plan, context, settings=settings, user_id="owner",
            get_adapter=lambda name: gather if name == "web_search" else runtime.composition.adapter_compose,
        )
        return plan, result


def _state(result):
    answer = next(row for row in result["steps"] if row["step_id"] == "draft")
    assert answer["status"] == "completed", answer.get("failure")
    return {item["id"]: item["status"] for item in answer["task_completeness"]["requirements"]}


def test_a_run_whose_search_returned_nothing_delivers_the_answer_and_says_it_searched(runtime, monkeypatch):  # noqa: F811
    def search(schema):
        done = schema.build_step_result(status="completed")
        done["request_coverage"] = outcomes.request_coverage([_search("not_found", count=0)])
        return done

    asked = []
    plan, result = _run_search_then_answer(runtime, monkeypatch, search=search, asked=asked)
    assert set(_state(result).values()) == {"satisfied"}
    assert "Searched: nothing returned." in delivery.answer_coverage_note(plan, result["steps"])
    # From the step's saved value to each call: the model that writes the answer and the one that
    # checks it read the reader's copy, in the step's own piece, and nothing of the server's own.
    told = {stage for stage, content in asked if "request_coverage" in content}
    assert told == {"orchestration_compose", "completeness_claim_evidence"}, told
    for _stage, content in asked:
        assert "request_sha256" not in content
        if "request_coverage" in content:
            given, _end = json.JSONDecoder().raw_decode(content.split('"request_coverage":', 1)[1].lstrip())
            assert given == outcomes.coverage_for_reader(outcomes.request_coverage([_search("not_found", count=0)]))


def test_a_query_written_as_a_citation_marker_is_not_a_citation_to_copy(runtime):  # noqa: F811
    marker = "(Source: Plan.pdf, Location: Page 2) [#doc_2]"
    record = outcomes.request_record("returned", label="Web search", request={"query": marker}, count=1)
    searched = {"notes": ["Nothing cited."], "request_coverage": outcomes.request_coverage([record])}
    holds = runtime.composition._carries_citation_values
    assert not holds({"look": {"value": searched, "document_citations": []}})
    assert holds({"look": {"value": {**searched, "notes": [marker]}, "document_citations": []}})


def test_a_run_whose_optional_search_failed_delivers_the_answer_with_the_finding(runtime, monkeypatch):  # noqa: F811
    failures = importlib.import_module("functions_orchestration_failures")

    def search(schema):
        # A producer that failed and stated no record of its own: the executor states it.
        return schema.build_step_result(
            status="failed", failure=failures.build_failure("provider_request_refused", repeats_on_retry=True),
        )

    plan, result = _run_search_then_answer(runtime, monkeypatch, search=search, optional=True)
    answer = next(row for row in result["steps"] if row["step_id"] == "draft")
    report = answer["task_completeness"]
    assert _state(result)["claims_hold"] == "unsupported"
    # Written again once, to the same words: the check ends there and the answer is delivered.
    assert (report["status"], report["reason_code"], report["corrections"]) == (
        "incomplete", "completeness_no_progress", 1,
    )
    assert report["delivered_with_gaps"] is True and not answer.get("failure")
    assert [row["status"] for row in result["steps"]] == ["failed", "completed"]
    assert SEARCHED["answer"] in result["message"]
    (check,) = delivery.answer_check_notes([report])
    assert "no search, read or call made for this answer completed" in check
    # The finding alone starts no attempt.
    assert not answer.get("recovery") and report.get("gather_again") is None
    note = delivery.answer_coverage_note(plan, result["steps"])
    assert note.startswith("What was checked for this answer:\n- Not checked. ")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
