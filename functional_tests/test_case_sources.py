#!/usr/bin/env python3
# test_case_sources.py
"""
Functional test for combining a legal workspace with other sources in a conversation.
Version: 1.0.494
Implemented in: 1.0.484

This test ensures that a turn which used something other than the case opens to the case team only when
the person whose conversation it is had agreed before that turn, for that case and for every workspace
used by then; that nothing else is ever covered (a kind of source that can't be named, another person's
documents, a shared conversation); and that an answer is stored only for the caller's own conversation
and for workspaces they can use. No Azure service is used.
"""

import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

from functions_case_reading_policy import EVERYTHING  # noqa: E402
from functions_case_record_policy import parse_time  # noqa: E402
from test_case_reading import GROUP, case, get, read, shared, shown, told, turn, world  # noqa: E402,F401
from test_support.case_record_harness import LEGAL_GROUP  # noqa: E402

PERSONAL, TEAM, CASE, SECOND = ("personal", "dana"), ("group", "team"), ("group", "case"), ("group", "case2")
BEFORE = "2026-12-21T10:30:00+00:00"
DIARY = {"document_id": "diary", "file_name": "SECRET.pdf"}


def selected(*scopes):
    return {"metadata": {"workspace_search": {"search_enabled": True, "document_source_selection": {
        "version": 1, "mode": "selected", "sources": [
            {"kind": "workspace", "scope": {"kind": kind, **({} if kind == "personal" else {"id": scope_id})}}
            for kind, scope_id in scopes
        ],
    }}}}


SEARCH_ALL = {"metadata": {"workspace_search": {"search_enabled": True, "document_source_selection": {
    "version": 1, "mode": "all", "sources": [],
}}}}


def searched_all(*groups, document_scope="group", public=(), **search):
    """A search of everything as the chat route saves it: with what was left after the conversation's lock."""
    return {"metadata": {"workspace_search": {
        **SEARCH_ALL["metadata"]["workspace_search"], "document_scope": document_scope,
        "active_group_ids": list(groups), "active_public_workspace_ids": list(public), **search,
    }}}


def lock(world, *scopes, locked=True):
    world.conversations.put({
        "id": "c1", "title": "Invoices", "user_id": "dana", "scope_locked": locked,
        "locked_contexts": [{"scope": kind, "id": scope_id} for kind, scope_id in scopes],
    })


def answered(world, *scopes, at=BEFORE, user="dana", agreed=True, cases=("case",), conversation_id="c1"):
    records = importlib.import_module("functions_case_records")
    now, records._now = records._now, lambda: parse_time(at)
    try:
        records.save_sources_answer(conversation_id, user, agreed=agreed, group_ids=cases, scopes=scopes)
    finally:
        records._now = now


@pytest.fixture
def mixed(case):  # noqa: F811
    """The second of three turns also used Dana's own documents, everywhere such a use is noted."""
    turn(case, 2, question=selected(CASE, PERSONAL), answer={"hybrid_citations": [DIARY]})
    turn(case, 3)
    case.use(group_id="dana", scope_type="personal", at="2026-12-21T11:00:30+00:00")
    case.conversations.put({
        "id": "c1", "title": "Invoices", "user_id": "dana",
        "locked_contexts": [{"scope": "group", "id": "case"}, {"scope": "personal", "id": "dana"}],
    })
    return case


# --- what an answer opens ---------------------------------------------------

def test_an_answer_given_before_the_turn_opens_it_and_what_follows(mixed):
    assert shown(mixed) == ["q1", "a1", 2]
    answered(mixed, PERSONAL)
    body = read(mixed)
    assert [entry.get("id") for entry in body["messages"]] == ["q1", "a1", "q2", "a2", "q3", "a3"]
    # What was said is the case's. The member's own document isn't named.
    assert "SECRET" not in repr(body) and "diary" not in repr(body)


@pytest.mark.parametrize("given", [
    {"agreed": False}, {"user": "ben"}, {"cases": ("case2",)}, {"conversation_id": "c2"},
    {"at": "2026-12-21T11:00:30+00:00"},
])
def test_no_other_answer_opens_the_turn(case, given):  # noqa: F811
    turn(case, 2, question=selected(CASE, PERSONAL))
    answered(case, PERSONAL, **given)
    assert shown(case) == ["q1", "a1", 1]


def test_an_answer_covers_only_the_workspaces_it_names(case):  # noqa: F811
    turn(case, 2, question=selected(CASE, PERSONAL))
    turn(case, 3, question=selected(CASE, PERSONAL, TEAM))
    turn(case, 4)
    answered(case, PERSONAL)
    # The team's documents may be repeated in what follows, so that stays closed too.
    assert shown(case) == ["q1", "a1", "q2", "a2", 2]
    answered(case, PERSONAL, TEAM, at="2026-12-21T12:30:00+00:00")
    assert shown(case) == ["q1", "a1", "q2", "a2", 1, "q4", "a4"]


def test_a_document_no_answer_cites_still_needs_an_answer(case):  # noqa: F811
    """A tool can read any document of the sources that were chosen, whatever the reply cites."""
    turn(case, 2, question=selected(CASE, TEAM))
    assert shown(case) == ["q1", "a1", 1]
    answered(case, TEAM)
    assert shown(case) == ["q1", "a1", "q2", "a2"]


def test_a_later_refusal_takes_back_what_it_names(case):  # noqa: F811
    turn(case, 2, question=selected(CASE, PERSONAL))
    answered(case, PERSONAL, TEAM)
    assert shown(case) == ["q1", "a1", "q2", "a2"]
    # Refused between the second and the third turn: what was open stays open.
    turn(case, 3, question=selected(CASE, PERSONAL))
    answered(case, PERSONAL, at="2026-12-21T11:30:00+00:00", agreed=False)
    assert shown(case) == ["q1", "a1", "q2", "a2", 1]


def test_of_two_answers_with_the_same_time_the_refusal_counts(case):  # noqa: F811
    turn(case, 2, question=selected(CASE, PERSONAL))
    answered(case, PERSONAL, agreed=False)
    answered(case, PERSONAL)
    assert shown(case) == ["q1", "a1", 1]


def test_searching_everything_needs_an_answer_about_everything(case):  # noqa: F811
    turn(case, 2, question=SEARCH_ALL)
    answered(case, PERSONAL, TEAM)
    assert shown(case) == ["q1", "a1", 1]
    answered(case, PERSONAL, TEAM, EVERYTHING)
    assert shown(case) == ["q1", "a1", "q2", "a2"]
    # A workspace joined later was not part of the question.
    turn(case, 3, question=SEARCH_ALL, answer={"hybrid_citations": [{"document_id": "n", "group_id": "new"}]})
    assert shown(case) == ["q1", "a1", "q2", "a2", 1]


# --- a search of everything in a locked conversation ------------------------

def test_locked_to_the_case_a_search_of_everything_opens(case):  # noqa: F811
    lock(case, CASE)
    turn(case, 2, question=searched_all("case"))
    assert shown(case) == ["q1", "a1", "q2", "a2"]


@pytest.mark.parametrize("other, question", [
    (TEAM, searched_all("case", "team")), (SECOND, searched_all("case", "case2")),
    # The person's own documents are a kind of their own, and two kinds are saved as "all".
    (PERSONAL, searched_all("case", document_scope="all")),
])
def test_locked_to_the_case_and_another_source_it_needs_the_answer(case, other, question):  # noqa: F811
    lock(case, CASE, other)
    # Listed as used from the start, so the first turn needs the answer as well.
    turn(case, 2, question=question)
    assert shown(case) == [2]
    answered(case, other, EVERYTHING, at="2026-12-21T09:30:00+00:00")
    assert shown(case) == ["q1", "a1", "q2", "a2"]


def test_not_locked_it_needs_the_answer(case):  # noqa: F811
    turn(case, 2, question=searched_all("case", "team", document_scope="all"))
    assert shown(case) == ["q1", "a1", 1]
    answered(case, PERSONAL, TEAM, EVERYTHING)
    assert shown(case) == ["q1", "a1", "q2", "a2"]


def test_a_lock_added_later_opens_nothing_that_was_sent_before_it(case):  # noqa: F811
    turn(case, 2, question=searched_all("case", "team", document_scope="all"))
    lock(case, CASE)
    turn(case, 3, question=searched_all("case"))
    # The later turn may repeat what the earlier one found.
    assert shown(case) == ["q1", "a1", 2]


def test_a_lock_removed_later_closes_only_what_is_sent_after_it(case):  # noqa: F811
    lock(case, CASE)
    turn(case, 2, question=searched_all("case"))
    lock(case, CASE, locked=False)
    turn(case, 3, question=searched_all("case", "team", document_scope="all"))
    assert shown(case) == ["q1", "a1", "q2", "a2", 1]


@pytest.mark.parametrize("question", [
    SEARCH_ALL,  # A retry, which leaves out what the first question was held to.
    searched_all(), searched_all("case", public=["library"], document_scope="all"), searched_all("case", public=["library"]),
    searched_all("case", search_enabled=False), searched_all("case", active_group_ids="case"), searched_all("case", active_group_ids=["case", None]),
    searched_all("case", source_scope={"version": 1, "state": "stated"}),  # A planned turn, which searches again at each step.
    {"metadata": {**searched_all("case")["metadata"], "analyze": {"enabled": True, "doc_scope": "all"}}},
])
def test_without_proof_of_what_it_was_held_to_it_stays_closed(case, question):  # noqa: F811
    lock(case, CASE)
    turn(case, 2, question=question)
    assert shown(case) == ["q1", "a1", 1]


@pytest.fixture
def admission(monkeypatch):
    """The chat route's own check of a request's sources, with a conversation locked to ``left``."""
    left = [{"kind": "group", "id": "case"}]
    for name, values in {
        "functions_settings": {"get_settings": dict}, "content_screening": {"__path__": []},
        "content_screening.access": {"assert_document_available": None},
    }.items():
        module = type(sys)(name)
        vars(module).update(values)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, "functions_document_source_discovery", raising=False)
    discovery = importlib.import_module("functions_document_source_discovery")
    monkeypatch.setattr(discovery, "source_catalog", lambda *_args: left)
    yield left, discovery
    sys.modules.pop("functions_document_source_discovery", None)


def test_the_chat_route_resolves_a_search_to_what_the_rule_reads(admission, case):  # noqa: F811
    """The rule trusts two saved fields. They have to come from the route, after the lock, and never from the page."""
    left, discovery = admission
    everything = SEARCH_ALL["metadata"]["workspace_search"]["document_source_selection"]

    def saved():
        data = {"document_source_selection": dict(everything)}
        discovery.prepare_document_source_selection(data, "dana", {}, "c1")
        return searched_all(*data["active_group_ids"], document_scope=data["doc_scope"], public=data["active_public_workspace_ids"])

    lock(case, CASE)
    turn(case, 2, question=saved())
    left.append({"kind": "personal", "id": None})
    turn(case, 3, question=saved())
    assert shown(case) == ["q1", "a1", "q2", "a2", 1]
    # A request that claims to be held to the case while it isn't is refused before anything is saved.
    with pytest.raises(discovery.DocumentSourceSelectionError):
        discovery.prepare_document_source_selection({
            "document_source_selection": dict(everything), "doc_scope": "group", "active_group_ids": ["case"],
        }, "dana", {}, "c1")


def test_the_chat_routes_save_those_two_fields_and_a_retry_does_not():
    source = (ROOT / "application" / "single_app" / "route_backend_chats.py").read_text(encoding="utf-8")
    for field in (
        "'document_scope': effective_document_scope,", "'active_group_ids': effective_active_group_ids,",
        "'document_source_selection': data.get('document_source_selection'),",
        "'active_public_workspace_ids': effective_active_public_workspace_ids,",
    ):
        assert source.count(field) >= 2, field
    # A retry restores the selection without them, so what it saves proves nothing.
    source = (ROOT / "application" / "single_app" / "route_backend_conversations.py").read_text(encoding="utf-8")
    replay = source.split("def _build_replayed_document_context", 1)[1].split("\ndef ", 1)[0]
    dropped = replay.split("if context.get('document_source_selection') is not None:", 1)[1].split("context.pop", 1)[0]
    assert all(f"'{field}'" in dropped for field in ("doc_scope", "active_group_ids", "active_public_workspace_ids"))


def planned(*scopes):
    """A planned question in a locked conversation, which names the workspaces it was held to."""
    search = selected(*scopes)["metadata"]["workspace_search"]
    return {"metadata": {"workspace_search": {
        **search, "source_scope": {"version": 1, "state": "stated", "origin": "request", "request": {
            "document_source_selection": search["document_source_selection"],
        }},
    }}}


@pytest.mark.parametrize("beside", [(), (("public", "library"),)])
def test_a_planned_turn_that_names_the_locked_case_opens(case, beside):  # noqa: F811
    lock(case, CASE)
    turn(case, 2, question=planned(CASE, *beside))
    # Continuing after it was unlocked stays within what the earlier question named.
    lock(case, CASE, locked=False)
    turn(case, 3, question={"metadata": {"workspace_search": {
        "source_scope": {"version": 1, "state": "none", "origin": "continued", "continued_from": "q2"},
    }}})
    assert shown(case) == ["q1", "a1", "q2", "a2", "q3", "a3"]


@pytest.mark.parametrize("other", [TEAM, SECOND, PERSONAL])
def test_a_planned_turn_that_names_the_case_and_another_source_needs_the_answer(case, other):  # noqa: F811
    lock(case, CASE, other)
    turn(case, 2, question=planned(CASE, other))
    assert shown(case) == [2]
    # Naming the other source is enough. It isn't a search of everything any more.
    answered(case, other, at="2026-12-21T09:30:00+00:00")
    assert shown(case) == ["q1", "a1", "q2", "a2"]


def test_a_retry_of_a_named_question_opens_and_one_sent_before_the_change_stays_closed(case):  # noqa: F811
    """A retry keeps the selection and nothing else, so only a named one says what it reached."""
    lock(case, CASE)
    turn(case, 2, question=selected(CASE))
    assert shown(case) == ["q1", "a1", "q2", "a2"]
    turn(case, 3, question=searched_all("case", source_scope={"version": 1, "state": "stated"}))
    assert shown(case) == ["q1", "a1", "q2", "a2", 1]


def test_a_planned_turn_does_not_take_over_what_an_earlier_question_was_held_to(case):  # noqa: F811
    """It takes the earlier question's sources and searches them again, when the lock may be gone."""
    lock(case, CASE)
    turn(case, 2, question=searched_all("case"))
    turn(case, 3, question={"metadata": {"workspace_search": {
        "source_scope": {"version": 1, "state": "none", "origin": "continued", "continued_from": "q2"},
    }}})
    assert shown(case) == ["q1", "a1", "q2", "a2", 1]


def test_a_found_document_from_elsewhere_counts_whatever_the_question_was_held_to(case):  # noqa: F811
    lock(case, CASE)
    turn(case, 2, question=searched_all("case"), answer={"hybrid_citations": [DIARY]})
    assert shown(case) == ["q1", "a1", 1]


def test_a_document_someone_else_shared_is_not_the_members_to_agree_to(mixed):
    answered(mixed, PERSONAL)
    mixed.use(group_id="zoe", scope_type="personal", at="2026-12-21T11:00:30+00:00")
    assert shown(mixed) == ["q1", "a1", 2]


@pytest.mark.parametrize("answer", [
    {"m365_citations": [{"title": "mail"}]}, {"agent_name": "helper"}, {"citations": ["old"]},
    {"metadata": {"conversation_references": [{"id": "c7"}]}}, {"metadata": {"a_source_added_next_year": True}},
    {"metadata": {"screening_sources": [{"screening_provenance": {"scope_type": "mailbox", "scope_id": "x"}}]}},
    {"metadata": {"screening_sources": [{}]}},
])
def test_what_cannot_be_traced_to_a_workspace_is_never_covered(case, answer):  # noqa: F811
    turn(case, 2, question=selected(CASE, PERSONAL), answer=answer)
    turn(case, 3)
    answered(case, PERSONAL, TEAM, EVERYTHING)
    assert shown(case) == ["q1", "a1", 2]


def test_an_answer_never_replaces_being_told_about_the_agreement(mixed):
    answered(mixed, PERSONAL)
    told(mixed, "dana", at="2026-12-21T10:45:00+00:00")
    assert shown(mixed) == [3]


def test_what_was_used_before_the_case_can_be_agreed_to(case):  # noqa: F811
    """The conversation used Dana's documents first, and the case only later."""
    case.say("p-q", "user", "2026-12-21T08:00:00", **selected(PERSONAL))
    case.say("p-a", "assistant", "2026-12-21T08:01:00", hybrid_citations=[DIARY])
    assert shown(case) == [2]
    assert case.record()["record"]["earlier"]["other_sources"] == [["personal", "dana"]]
    answered(case, PERSONAL)
    assert shown(case) == [1, "q2", "a2"]


def test_an_earlier_source_that_cannot_be_named_keeps_everything_closed(case):  # noqa: F811
    case.say("p-q", "user", "2026-12-21T08:00:00", metadata={"conversation_references": [{"id": "c7"}]})
    answered(case, PERSONAL, TEAM, EVERYTHING)
    assert shown(case) == [2]
    assert case.record()["record"]["earlier"]["other_sources"] is None


def test_nothing_is_covered_in_a_shared_conversation(shared):  # noqa: F811
    told(shared, "ben")
    assert [entry for entry in shown(shared, "s1") if isinstance(entry, str)]
    shared.use("s1", group_id="dana", scope_type="personal", at="2026-12-21T09:00:00+00:00",
               conversation_kind="collaboration")
    for person in ("dana", "ben"):
        answered(shared, PERSONAL, at="2026-12-20T13:00:00+00:00", user=person, conversation_id="s1")
    assert not [entry for entry in shown(shared, "s1") if isinstance(entry, str)]


# --- giving an answer -------------------------------------------------------

@pytest.fixture
def asking(case, monkeypatch):  # noqa: F811
    """Dana, who can use her own documents, two legal workspaces and a team."""
    case.groups.put({**LEGAL_GROUP, "id": "case2", "name": "Case 13"})
    case.catalog = [
        {"kind": "personal", "id": None}, {"kind": "group", "id": "case"}, {"kind": "group", "id": "case2"},
        {"kind": "group", "id": "team"}, {"kind": "public", "id": "library"},
    ]
    discovery = type(sys)("functions_document_source_discovery")
    discovery.source_catalog = lambda user_id, _settings, _conversation_id: case.catalog if user_id == "dana" else []
    monkeypatch.setitem(sys.modules, "functions_document_source_discovery", discovery)
    names = ("functions_case_sources", "route_backend_case_sources")
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    app = importlib.import_module("flask").Flask(__name__)
    importlib.import_module("route_backend_case_sources").register_route_backend_case_sources(app)
    case.asking, case.user = app.test_client(), "dana"
    yield case
    for name in names:
        sys.modules.pop(name, None)


def answer(world, conversation_id="c1", **values):  # noqa: F811
    return world.asking.post(f"/api/conversations/{conversation_id}/case-sources", json={
        "agreed": True, "case_ids": ["case"], "sources": [{"kind": "personal"}], **values,
    })


def stored(world):  # noqa: F811
    return [
        item for item in world.case_conversation_records.items.values() if item.get("type") == "case_sources_answer"
    ]


def test_an_answer_is_stored_with_who_when_and_which_sources(asking):
    response = answer(asking)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert response.get_json() == {"answers": [
        {"agreed": True, "case_ids": ["case"], "search_all": False,
         "sources": [{"kind": "group", "id": "case"}, {"kind": "personal"}]},
    ], "search_all": {"used": False, "agreed_case_ids": []}}
    (item,) = stored(asking)
    assert (item["user_id"], item["record_key"], item["agreed"]) == ("dana", "conversation:c1", True)
    assert item["scopes"] == [
        {"scope_type": "group", "scope_id": "case"}, {"scope_type": "personal", "scope_id": "dana"},
    ]
    assert parse_time(item["answered_at"])


def test_the_same_answer_again_keeps_its_first_time_and_a_new_mind_is_added(asking):
    answer(asking, agreed=False)
    first = stored(asking)
    answer(asking, agreed=False)
    assert stored(asking) == first
    assert [entry["agreed"] for entry in answer(asking).get_json()["answers"]] == [False, True]


def test_an_answer_for_two_cases_covers_each_for_the_other(asking):
    assert answer(asking, case_ids=["case", "case2"], sources=[]).status_code == 200
    (item,) = stored(asking)
    assert item["group_ids"] == ["case", "case2"]
    assert [scope["scope_id"] for scope in item["scopes"]] == ["case", "case2"]


def test_searching_everything_names_what_the_member_can_use_now(asking):
    assert answer(asking, search_all=True, sources=[]).status_code == 200
    (item,) = stored(asking)
    assert {(scope["scope_type"], scope["scope_id"]) for scope in item["scopes"]} == {
        PERSONAL, TEAM, CASE, SECOND, EVERYTHING,
    }


def test_an_answer_about_everything_is_asked_again_once_there_is_more(asking):
    assert answer(asking, search_all=True, sources=[]).get_json()["answers"][0]["search_all"] is True
    # Fewer workspaces, as in a conversation that is locked to some, need no new answer.
    asking.catalog, all_of_them = asking.catalog[:2], asking.catalog
    listed = asking.asking.get("/api/conversations/c1/case-sources").get_json()["answers"]
    assert listed[0]["search_all"] is True
    asking.catalog = [*all_of_them, {"kind": "group", "id": "joined-later"}]
    listed = asking.asking.get("/api/conversations/c1/case-sources").get_json()["answers"]
    assert listed[0]["search_all"] is False


def test_a_search_of_everything_can_name_a_case_whose_agreement_is_still_open(asking):
    asking.groups.put({**LEGAL_GROUP, "id": "case2", "name": "Case 13", "roles": {"dana": "User"}})
    asking.catalog = [scope for scope in asking.catalog if scope["id"] != "case2"]
    named = {"case_ids": ["case", "case2"]}
    assert answer(asking, **named).status_code == 400 and not stored(asking)
    assert answer(asking, search_all=True, sources=[], **named).status_code == 200
    # Someone who doesn't belong to it can't name it at all.
    asking.groups.put({**LEGAL_GROUP, "id": "case3", "name": "Case 14"})
    assert answer(asking, search_all=True, sources=[], case_ids=["case", "case3"]).status_code == 400


@pytest.mark.parametrize("values", [
    {"agreed": "yes"}, {"agreed": None}, {"case_ids": []}, {"case_ids": "case"}, {"case_ids": [{}]}, {"sources": []},
    {"sources": "personal"}, {"sources": [{"kind": "public", "id": "library"}]}, {"sources": [{"kind": "group"}]},
    {"sources": [{"kind": "group", "id": "case"}]}, {"search_all": 1}, {"sources": ["personal"]},
])
def test_an_answer_that_names_nothing_usable_is_refused(asking, values):
    response = answer(asking, **values)
    assert response.status_code == 400 and response.get_json()["error"]
    assert not stored(asking)


@pytest.mark.parametrize("values", [
    {"case_ids": ["elsewhere"]}, {"sources": [{"kind": "group", "id": "elsewhere"}]}, {"case_ids": ["team"]},
])
def test_only_workspaces_the_member_can_use_and_whose_team_reads_can_be_named(asking, values):
    assert answer(asking, **values).status_code == 400 and not stored(asking)


def test_nothing_is_asked_while_the_case_team_cannot_read(asking):
    asking.settings["enable_legal_case_conversation_reading"] = False
    assert answer(asking).status_code == 400 and not stored(asking)


@pytest.mark.parametrize("conversation", [
    None, {"id": "c1", "user_id": "ben"}, {"id": "c1", "user_id": "dana", "collaboration_conversation_id": "s9"},
])
def test_only_the_members_own_conversation_can_be_answered_for(asking, conversation):
    asking.conversations.items.clear()
    if conversation:
        asking.conversations.put(conversation)
    assert answer(asking).status_code == 404 and not stored(asking)
    assert asking.asking.get("/api/conversations/c1/case-sources").status_code == 404


def test_a_member_sees_only_their_own_answers(asking):
    answered(asking, PERSONAL, user="ben")
    assert asking.asking.get("/api/conversations/c1/case-sources").get_json() == {
        "answers": [], "search_all": {"used": False, "agreed_case_ids": []},
    }


def test_the_line_in_chat_is_told_what_the_reading_rule_makes_of_a_search_of_everything(asking):
    def told_to_the_page():
        return asking.asking.get("/api/conversations/c1/case-sources").get_json()["search_all"]

    turn(asking, 2, question=searched_all("case"))
    assert told_to_the_page() == {"used": False, "agreed_case_ids": []}
    asking.user = "adam"
    assert shown(asking) == ["q1", "a1", "q2", "a2"]

    asking.user = "dana"
    turn(asking, 3, question={"metadata": {"workspace_search": {
        "source_scope": {"version": 1, "state": "none", "continued_from": "q2"},
    }}})
    assert told_to_the_page() == {"used": True, "agreed_case_ids": []}
    asking.user = "adam"
    assert shown(asking) == ["q1", "a1", "q2", "a2", 1]

    asking.user = "dana"
    answer(asking, search_all=True, sources=[])
    assert told_to_the_page() == {"used": True, "agreed_case_ids": ["case"]}
    # Joining another workspace later asks again, but takes back nothing that was agreed to.
    asking.catalog = [*asking.catalog, {"kind": "group", "id": "joined-later"}]
    assert told_to_the_page()["agreed_case_ids"] == ["case"]
    answer(asking, search_all=True, sources=[], agreed=False)
    assert told_to_the_page() == {"used": True, "agreed_case_ids": []}


def test_an_answer_that_cannot_be_stored_says_so(asking):
    asking.case_conversation_records.error = RuntimeError("SECRET detail")
    response = answer(asking)
    assert response.status_code == 503 and response.get_json() == {"error": "Your answer couldn't be saved. Try again."}


def test_an_answer_gives_nobody_access_by_itself(asking):
    asking.settings["enable_legal_case_conversation_reading"] = True
    answer(asking)
    asking.user = "dora"
    assert get(asking).status_code == 403
    assert GROUP["roles"]["dora"] == "DocumentManager"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
