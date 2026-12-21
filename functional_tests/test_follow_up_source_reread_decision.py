#!/usr/bin/env python3
# test_follow_up_source_reread_decision.py
"""
Functional test for the follow-up source re-read decision.
Version: 1.0.323
Implemented in: 1.0.323

This test ensures that a follow-up re-reads earlier sources only for typed facts about the
read (not completed, partial, failed, unavailable or changed), never because the evidence
hand-off packet was size-bounded; that the envelope records typed bound counts; and that the
history check is given typed facts about the earlier reads and what history kept.
"""

import ast
import json
import os
import sys
from pathlib import Path

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = REPO_ROOT / "application" / "single_app"
FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "follow_up_source_reread_saved_refs.json"
sys.path.insert(0, str(APP_ROOT))

import functions_mixed_source_orchestration as orchestration  # pyright: ignore[reportMissingImports]
from test_support.chat_sources import CHAT_SOURCES  # pyright: ignore[reportMissingImports]


ROUTE_NAMES = (
    "_continuity_count",
    "_build_continuity_read_facts",
    "_build_mixed_source_continuity_refs",
    "_build_reauthorized_continuity_decision",
    "_can_reuse_prior_grounded_history",
    "PRIOR_SOURCE_READ_SCOPES",
    "PRIOR_SOURCE_READ_FACTS_MAX_SOURCES",
    "build_prior_source_read_facts",
    "build_history_only_assessment_messages",
    "_build_prior_source_read_facts_message",
    "HISTORY_CITATION_CONTEXT_MAX_CHARS",
    "HISTORY_DOCUMENT_CITATION_LABELS_PER_TURN",
    "HISTORY_TOOL_RESULTS_PER_TURN",
)


def _load_route_names(names=ROUTE_NAMES):
    """Load chosen functions and constants from the chat sources without importing Flask."""
    tree = ast.parse(CHAT_SOURCES.read_text(encoding="utf-8"))
    wanted = set(names)
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            nodes.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in wanted for target in node.targets
        ):
            nodes.append(node)
    namespace = {
        "json": json,
        "EVIDENCE_ENVELOPE_BOUNDS_FIELD": orchestration.EVIDENCE_ENVELOPE_BOUNDS_FIELD,
        "EVIDENCE_ENVELOPE_BOUND_COUNT_KEYS": orchestration.EVIDENCE_ENVELOPE_BOUND_COUNT_KEYS,
        "_safe_metadata_int": lambda value: (
            int(value) if isinstance(value, int) and not isinstance(value, bool) else 0
        ),
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "chat_sources", "exec"), namespace)
    missing = wanted - set(namespace)
    assert not missing, missing
    return namespace


def _ref_from_code(code, document_id):
    kind, engine, status, partial, truncated, failed = code.split("|")
    return {
        "document_id": document_id,
        "source_version": "v1",
        "source_kind": kind,
        "engine": engine,
        "status": status,
        "coverage": {
            "partial_coverage": partial == "1",
            "evidence_envelope_truncated": truncated == "1",
            "failed": failed == "1",
        },
    }


def _decide(helpers, refs):
    manifest = [
        {"document_id": ref["document_id"], "source_version": "v1", "authorization_status": "authorized"}
        for ref in refs
    ]
    return helpers["_build_reauthorized_continuity_decision"](refs, manifest, explicit_selection=False)


def test_envelope_records_typed_bound_counts():
    """The envelope counts what its bounds shortened or omitted; the boolean is unchanged."""
    print("Testing envelope bound counts...")
    long_items = [{"chunk_text": "x" * 3000, "page_number": index} for index in range(12)]
    envelope = orchestration.build_evidence_envelope(
        "doc-1", "narrative", "hybrid_search", "completed",
        summary="Retrieved.", evidence=long_items, coverage={"result_count": 12},
    )
    coverage = envelope["coverage"]
    assert coverage["evidence_envelope_truncated"] is True
    assert coverage["envelope_bounds"] == {"values_shortened": 10, "items_omitted": 2}

    rebuilt = json.loads(orchestration.serialize_evidence_envelope(envelope))
    assert rebuilt["coverage"]["envelope_bounds"] == {"values_shortened": 10, "items_omitted": 2}

    oversized_item = orchestration.build_evidence_envelope(
        "doc-1", "tabular", "tabular_tools", "completed", summary="Computed.",
        citations=[{"citation_id": "c-1", "function_result": {"rows": [{"v": index} for index in range(30)]}}],
    )
    assert oversized_item["coverage"]["envelope_bounds"]["items_omitted"] == 10

    short = orchestration.build_evidence_envelope(
        "doc-1", "narrative", "hybrid_search", "completed",
        summary="Retrieved.", evidence=[{"chunk_text": "short"}], coverage={"result_count": 1},
    )
    assert "evidence_envelope_truncated" not in short["coverage"]
    assert "envelope_bounds" not in short["coverage"]
    print("PASS: envelope bound counts")


def test_gate_reasons_each_alone():
    """Only typed read facts force a re-read; a bounded packet alone does not."""
    print("Testing the re-read gate...")
    helpers = _load_route_names()
    bounded_only = _decide(helpers, [_ref_from_code("narrative|hybrid_search|completed|0|1|0", "a")])
    assert bounded_only["requires_native_execution"] is False
    assert bounded_only["incomplete_prior_source_count"] == 0
    assert bounded_only["envelope_bounded_source_count"] == 1

    for code in (
        "narrative|hybrid_search|partial|0|0|0",
        "narrative|hybrid_search|skipped|0|0|0",
        "tabular|tabular_tools|failed|0|0|1",
        "tabular|tabular_tools|completed|1|1|0",
    ):
        decision = _decide(helpers, [_ref_from_code(code, "a")])
        assert decision["requires_native_execution"] is True, code
        assert decision["incomplete_prior_source_count"] == 1, code

    refs = [_ref_from_code("narrative|hybrid_search|completed|0|1|0", "a")]
    changed = helpers["_build_reauthorized_continuity_decision"](
        refs, [{"document_id": "a", "source_version": "v2", "authorization_status": "authorized"}],
        explicit_selection=False,
    )
    assert changed["requires_native_execution"] is True
    revoked = helpers["_build_reauthorized_continuity_decision"](
        refs, [{"document_id": "a", "source_version": "v1", "authorization_status": "unresolved"}],
        explicit_selection=False,
    )
    assert revoked["requires_native_execution"] is True

    reuse = helpers["_can_reuse_prior_grounded_history"]
    assert reuse({"can_answer_from_history": True}, bounded_only) is True
    assert reuse({"can_answer_from_history": False}, bounded_only) is False
    print("PASS: re-read gate")


def test_saved_refs_before_and_after():
    """Saved conversations: 117 of 118 forced to re-read before, 18 (the failed ones) after."""
    print("Testing saved refs...")
    helpers = _load_route_names()
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

    def old_gate(ref):
        coverage = ref["coverage"]
        return (
            ref["status"] != "completed" or coverage["partial_coverage"]
            or coverage["failed"] or coverage["evidence_envelope_truncated"]
        )

    total = before = after = 0
    for shape in fixture["shapes"]:
        refs = [_ref_from_code(code, f"d{index}") for index, code in enumerate(shape["refs"])]
        total += shape["conversations"]
        if any(old_gate(ref) for ref in refs):
            before += shape["conversations"]
        if _decide(helpers, refs)["requires_native_execution"]:
            after += shape["conversations"]
            assert any(ref["coverage"]["failed"] for ref in refs), shape
    assert total == fixture["conversation_count"] == 118
    assert before == 117
    assert after == 18

    case = fixture["case_three_source_follow_up"]
    case_refs = [_ref_from_code(code, f"d{index}") for index, code in enumerate(case["refs"])]
    assert sum(old_gate(ref) for ref in case_refs) == case["saved_decision"]["incomplete_prior_source_count"]
    decision = _decide(helpers, case_refs)
    assert decision["requires_native_execution"] is False
    assert decision["envelope_bounded_source_count"] == 3
    print(f"PASS: saved refs, forced re-read {before} -> {after} of {total}")


def test_continuity_ref_carries_read_facts():
    """The saved ref keeps typed counts and bound counts, nothing else from coverage."""
    print("Testing continuity ref read facts...")
    helpers = _load_route_names()
    refs = helpers["_build_mixed_source_continuity_refs"](
        [{
            "document_id": "doc-1", "scope": "personal", "scope_id": "user-1",
            "source_kind": "narrative", "source_version": "v1", "authorization_status": "authorized",
        }],
        [{
            "document_id": "doc-1", "engine": "hybrid_search", "status": "completed",
            "coverage": {
                "result_count": 4, "tool_call_count": True, "raw_content": "never-persisted",
                "evidence_envelope_truncated": True,
                "envelope_bounds": {"values_shortened": 4, "items_omitted": 0, "other": 9},
            },
            "citations": [{"id": "c-1"}],
        }],
        "selected",
    )
    coverage = refs[0]["coverage"]
    assert coverage == {
        "partial_coverage": False,
        "evidence_envelope_truncated": True,
        "failed": False,
        "result_count": 4,
        "envelope_bounds": {"values_shortened": 4, "items_omitted": 0},
    }
    assert "never-persisted" not in repr(refs)
    print("PASS: continuity ref read facts")


def test_history_check_gets_typed_read_facts():
    """The history check receives one typed block: prior reads and what history kept."""
    print("Testing history check read facts...")
    helpers = _load_route_names()
    prior_refs = [
        {
            "source_kind": "narrative", "engine": "hybrid_search", "status": "completed",
            "citation_count": 1,
            "coverage": {
                "partial_coverage": False, "evidence_envelope_truncated": True, "failed": False,
                "result_count": 3, "envelope_bounds": {"values_shortened": 3, "items_omitted": 0},
            },
        },
        {
            "source_kind": "tabular", "engine": "tabular_tools", "status": "completed",
            "citation_count": 2, "coverage": {"evidence_envelope_truncated": True},
        },
    ]
    facts = helpers["build_prior_source_read_facts"](prior_refs)
    assert facts[0]["read"] == "search_excerpts"
    assert facts[0]["result_count"] == 3
    assert facts[0]["envelope_bounds"] == {"values_shortened": 3, "items_omitted": 0}
    assert facts[1]["read"] == "computed_tool_results"
    assert "result_count" not in facts[1]
    assert "document_id" not in repr(facts)

    segments = {
        "history_messages": [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}],
        "citation_retention": {
            "recent_assistant_turns": [{
                "tool_results": 9, "tool_results_kept": 4,
                "document_citations": 6, "document_citations_kept": 5,
                "citation_context_clipped": True,
            }],
            "older_assistant_turns": 2,
            "older_summary_used": False,
        },
    }
    messages = helpers["build_history_only_assessment_messages"](segments, "", prior_source_facts=facts)
    block = [m for m in messages if "<Prior source read facts>" in str(m.get("content"))]
    assert len(block) == 1 and block[0]["role"] == "system"
    payload = json.loads(block[0]["content"].split("\n")[1])
    assert payload["prior_sources"] == facts
    retains = payload["history_retains"]
    assert retains["document_text"] is False
    assert retains["tool_results_per_turn"] == 4
    assert retains["recent_assistant_turns"][0]["citation_context_clipped"] is True
    assert retains["older_assistant_turns"] == 2
    assert messages[-2:] == segments["history_messages"]

    without = helpers["build_history_only_assessment_messages"](segments, "")
    assert not any("<Prior source read facts>" in str(m.get("content")) for m in without)
    print("PASS: history check read facts")


def test_citation_context_reports_retention():
    """An earlier reply's citation context reports what it kept and whether it was clipped."""
    print("Testing citation retention counts...")
    helpers = _load_route_names((
        "HISTORY_CITATION_CONTEXT_MAX_CHARS",
        "HISTORY_DOCUMENT_CITATION_LABELS_PER_TURN",
        "HISTORY_TOOL_RESULTS_PER_TURN",
        "_truncate_history_citation_text",
        "_serialize_history_citation_value",
        "_build_agent_citation_history_lines",
        "_build_document_citation_history_lines",
        "_build_web_citation_history_lines",
        "assistant_history_citation_retention",
        "build_assistant_history_content_with_citations",
    ))
    helpers.setdefault("CONVERSATION_CONTEXT_METADATA_TYPE", "conversation_context")
    helpers.setdefault("CONVERSATION_CONTEXT_FUNCTION_NAME", "conversation_context")
    build_assistant_history_content_with_citations = helpers["build_assistant_history_content_with_citations"]
    message = {
        "agent_citations": [
            {"tool_name": f"Plugin.fn{index}", "function_result": "r" * 900} for index in range(7)
        ],
        "hybrid_citations": [{"file_name": f"f{index}.pdf", "page_number": 1} for index in range(8)],
    }
    content = build_assistant_history_content_with_citations(message, "answer")
    retention = helpers["assistant_history_citation_retention"](message)
    assert retention == {
        "tool_results": 7,
        "tool_results_kept": 4,
        "document_citations": 8,
        "document_citations_kept": 5,
        "citation_context_clipped": False,
    }
    assert content.startswith("answer")
    defaults = helpers["assistant_history_citation_retention"].__defaults__
    assert defaults == (
        helpers["HISTORY_TOOL_RESULTS_PER_TURN"],
        helpers["HISTORY_DOCUMENT_CITATION_LABELS_PER_TURN"],
        helpers["HISTORY_CITATION_CONTEXT_MAX_CHARS"],
    )
    clipped = helpers["assistant_history_citation_retention"]({
        "hybrid_citations": [{"file_name": "n" * 2000, "page_number": index} for index in range(5)],
    })
    assert clipped["citation_context_clipped"] is True
    assert helpers["assistant_history_citation_retention"]({}) == {
        "tool_results": 0, "tool_results_kept": 0,
        "document_citations": 0, "document_citations_kept": 0,
        "citation_context_clipped": False,
    }
    print("PASS: citation retention counts")


if __name__ == "__main__":
    tests = (
        test_envelope_records_typed_bound_counts,
        test_gate_reasons_each_alone,
        test_saved_refs_before_and_after,
        test_continuity_ref_carries_read_facts,
        test_history_check_gets_typed_read_facts,
        test_citation_context_reports_retention,
    )
    failures = 0
    for test in tests:
        try:
            test()
        except Exception as error:
            failures += 1
            print(f"Test failed: {test.__name__}: {error}")
            import traceback
            traceback.print_exc()
    sys.exit(1 if failures else 0)
