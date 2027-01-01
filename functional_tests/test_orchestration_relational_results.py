# test_orchestration_relational_results.py
"""
Functional tests for authorized, retained multi-file calculation results.
Version: 1.0.221
Implemented in: 0.261.437; 0.261.446
An engine error with no case is an engine fault, in: 1.0.221
A finding given before goes back with a closer look; a rule its program states keeps a reviewed
result; a rule stands only for an author with no program; a published figure keeps its value, in: 1.0.161
A statement that stands names an operation the schema lacks (pivot is one from 1.0.55) in: 1.0.55
A missing rule stated again after it was refuted is refused with its program's gap in: 1.0.88
Schema finding returned to the authoring model with its location added in: 0.261.495
Evaluation findings returned to the authoring model added in: 0.261.470
Previous attempt's program carried forward, incomplete replies asked again added in: 0.261.478
Source-header failure classification added in: 0.261.439
Stable runtime failure codes and locations added in: 0.261.443
Complete preparation and owner-bound prepared lowering added in: 0.261.446

Real source authorization, bounded computation and retained records run offline.
Only documents, blobs and model I/O are doubled by the existing native harness.
"""

from copy import deepcopy
from dataclasses import replace
import csv
import hashlib
import importlib
import io
import json
import sys
import types

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import ServiceRequestError

from test_orchestration_native_results import USER, bridge_runtime, commits, execute
from test_orchestration_dependency_runtime import execute as execute_compiled, runtime  # noqa: F401
from test_tabular_relational_calculations import join_spec
from test_support.orchestration_research import document_action_policy_module
from test_support.orchestration_results import ResultContainer


def prepare(runtime, sources=None, spec=None):
    """Select ``sources`` ({document id: (file name, bytes)}) and the program that calculates over them."""
    native = runtime.native
    # Share the real pure policy definitions without the unrelated search bootstrap.
    native.patcher.setitem(sys.modules, "functions_document_actions", document_action_policy_module())
    sources = sources or {
        "source-1": ("orders.csv", b"code,quantity\n007,3\n008,2\n"),
        "source-2": ("prices.csv", b"sku,price\n008,0.20\n007,0.10\n"),
    }
    documents = {
        identifier: {
            **native.document, "id": identifier, "file_name": name, "blob_path": f"{USER}/{name}",
        }
        for identifier, (name, _content) in sources.items()
    }
    data = {identifier: content for identifier, (_name, content) in sources.items()}
    for identifier, document in documents.items():
        native.blobs.values[("user-documents", document["blob_path"])] = {
            "bytes": data[identifier], "etag": "relational-source-1", "metadata": {},
        }

    def read_document(document_id, user_id, **kwargs):
        if not native.state["allowed"] or user_id != USER or document_id not in documents:
            raise PermissionError("The selected source is unavailable.")
        return deepcopy(documents[document_id])

    mixed = importlib.import_module("functions_mixed_source_orchestration")
    native.patcher.setattr(native.screening, "_read_authorized_document", read_document)
    runtime.service.access.source_metadata_reader = read_document

    def read_blob_document(container, blob, user_id):
        matching = [document for document in documents.values()
                    if document["blob_container"] == container and document["blob_path"] == blob]
        if len(matching) != 1:
            raise PermissionError("The selected source location is unavailable.")
        return read_document(matching[0]["id"], user_id)

    native.patcher.setattr(native.screening, "_resolve_blob_document", read_blob_document)
    native.patcher.setattr(mixed, "_default_document_context_batch_resolver", lambda **kwargs: [
        {"document": read_document(identifier, kwargs["user_id"]), "scope": "personal",
         "group_id": None, "public_workspace_id": None}
        for identifier in kwargs["document_ids"]
    ])
    manifest = mixed.resolve_authorized_source_manifest(list(sources), USER, doc_scope="personal")
    runtime.context.source_manifest = deepcopy(manifest)
    runtime.context.execution_manifest = deepcopy(manifest)
    if spec is None:
        spec = join_spec()
        spec["datasets"][0]["document_id"] = "source-1"
        spec["datasets"][1]["document_id"] = "source-2"
    runtime.bound = runtime.module.build_native_orchestration_bridge(native_operation="relate")
    runtime.step["arguments"] = {
        "question": "Calculate exact order amounts from the selected orders and prices.",
        "native_operation": "relate", "document_ids": list(sources), "relational_spec": spec,
    }
    runtime.step["outputs"] = [
        {"name": output.name, "kind": output.kind} for output in runtime.bound.output_specs
    ]
    parent = native.parents.read_item("parent-run", runtime.context.conversation_id)
    parent["plan"]["steps"] = [deepcopy(runtime.step)]
    native.parents.replace_item(parent["id"], parent)
    return documents, data


def test_legacy_native_fingerprint_keeps_the_recorded_capability_projection(monkeypatch):
    checkpoints = importlib.import_module("functions_orchestration_checkpoints")
    with bridge_runtime(monkeypatch) as runtime:
        prepare(runtime)
        # A run saved before 1.0.423 is compared as it was saved.
        runtime.context.binding_contract = 1
        actual = checkpoints.step_input_fingerprint(
            runtime.step, runtime.context, "coordinator-recorded-legacy-recovery",
            settings=runtime.native.settings,
        )
    assert actual == "57da84c521a234d43a83db6e230d20fccdfc9b9d3aa3af3604ab9c87166e736c"


def test_legacy_schema_projection_excludes_new_preparation_only_members():
    checkpoints = importlib.import_module("functions_orchestration_checkpoints")
    registry = importlib.import_module("functions_orchestration_registry")
    native = registry.get_capability("tabular_analyze", contract_version=2)
    compose = registry.get_capability("compose", contract_version=2)
    native_inputs = checkpoints._legacy_tabular_capability_inputs(native["inputs"])
    compose_inputs = checkpoints._legacy_compose_capability_inputs(compose["inputs"])
    assert "prepare" not in native_inputs["properties"]["native_operation"]["enum"]
    assert "preparation_request" not in native_inputs["properties"]
    assert "calculation_mode" not in native_inputs["properties"]
    assert not any(
        "calculation_mode" in variant.get("required", [])
        for variant in native_inputs["oneOf"]
    )
    requirement = compose_inputs["properties"]["tabular_requirement"]["properties"]
    assert "calculation_answer" not in requirement["mode"]["enum"]
    assert "version" not in requirement


def test_cross_file_result_retains_exact_records_coverage_and_original_row_lineage(monkeypatch):
    with bridge_runtime(monkeypatch) as runtime:
        prepare(runtime)
        result = execute(runtime)
        assert result["status"] == "completed", result
        task = result["task_result"]
        rows = list(runtime.service.open_result(task.output("records")).iter_records())
        lineage = list(runtime.service.open_result(task.output("lineage")).iter_records())
        coverage = runtime.service.open_result(task.output("coverage")).read_value()
        assert rows == [{"code": "007", "amount": "0.30"}, {"code": "008", "amount": "0.40"}]
        assert [entry["document_id"] for entry in coverage["sources"]] == ["source-1", "source-2"]
        assert coverage["input_rows"] == 4 and coverage["complete"] is True
        assert coverage["source_snapshots"] == [
            {"document_id": source["document_id"], "scope": source["scope"], "scope_id": source["scope_id"],
             "source_version": source["source_version"], "source_revision": source["source_revision"]}
            for source in runtime.context.source_manifest
        ]
        assert coverage["operation_spec"] == runtime.step["arguments"]["relational_spec"]
        assert lineage[0]["sources"][0]["document_id"] == "source-2"
        assert lineage[0]["sources"][0]["row_ranges"] == [[3, 3]]
        assert len(commits(runtime)) == 1
        assert runtime.native.jobs.created == 0
        assert runtime.provider.calls == [] and runtime.native.publications == []


@pytest.mark.parametrize("fault", ["revoked", "stale", "ambiguous", "cancelled", "attempt", "retention"])
def test_cross_file_failure_controls_publish_no_complete_result(monkeypatch, fault):
    with bridge_runtime(monkeypatch) as runtime:
        documents, data = prepare(runtime)
        if fault == "revoked":
            runtime.native.state["allowed"] = False
        elif fault == "stale":
            documents["source-2"]["_etag"] = "a-later-source-revision"
        elif fault == "ambiguous":
            key = ("user-documents", documents["source-2"]["blob_path"])
            runtime.native.blobs.values[key]["bytes"] += b"007,0.20\n"
        elif fault == "attempt":
            parent = runtime.native.parents.read_item("parent-run", runtime.context.conversation_id)
            parent["attempt_index"] = 2
            runtime.native.parents.replace_item(parent["id"], parent)
        elif fault == "retention":
            runtime.blobs.upload_error = ServiceRequestError("PRIVATE_STORAGE_ERROR")
            output = importlib.import_module("functions_orchestration_output_store")
            with pytest.raises(output.OutputStorageError):
                execute(runtime)
            assert commits(runtime) == []
            assert runtime.native.jobs.created == 0 and runtime.provider.calls == []
            return
        result = execute(runtime, cancel_requested=lambda: fault == "cancelled")
        assert result["status"] in {"failed", "cancelled"}, result
        expected_code = {
            "revoked": "native_access_unavailable", "stale": "native_access_unavailable",
            "attempt": "native_access_unavailable", "ambiguous": "native_relational_ambiguous",
            "cancelled": "native_cancelled",
        }[fault]
        assert result["failure"]["native_code"] == expected_code, result
        assert "task_result" not in result or result["task_result"] is None
        assert commits(runtime) == []
        assert runtime.native.jobs.created == 0 and runtime.provider.calls == []


def test_authority_is_rechecked_after_source_bytes_are_read(monkeypatch):
    with bridge_runtime(monkeypatch) as runtime:
        documents, data = prepare(runtime)

        def read(source, user_id, group_id, public_workspace_id, *, purpose):
            content = data[source["document_id"]]
            if source["document_id"] == "source-2":
                documents["source-2"]["_etag"] = "changed-during-read"
            return documents[source["document_id"]], content

        runtime.context.merge_source_reader = read
        result = execute(runtime)
        assert result["status"] == "failed"
        assert result["failure"]["native_code"] == "native_access_unavailable"
        assert commits(runtime) == []
        assert runtime.provider.calls == []


def test_relational_arguments_and_legacy_single_source_contracts_are_distinct():
    module = importlib.import_module("functions_orchestration_native_results")
    spec = join_spec()
    arguments = {
        "question": "Calculate from both sources.", "native_operation": "relate",
        "document_ids": ["sales", "catalog"], "relational_spec": spec,
    }
    normalized = module.validate_native_orchestration_arguments(arguments)
    again = module.validate_native_orchestration_arguments(normalized)
    assert again == normalized
    with pytest.raises(module.NativeOrchestrationBridgeError):
        module.validate_native_orchestration_arguments({
            "question": "Read both.", "native_operation": "query", "document_ids": ["sales", "catalog"],
            "query_expression": "index == index", "columns": ["code"],
        })


@pytest.mark.parametrize(
    "mutation",
    [
        None, "body", "request", "selector", "saved_unsupported",
        "saved_wrong_sources", "resume_correction",
        "two_corrections", "correction_exhausted", "authored_version",
        "evaluation_correction", "evaluation_exhausted", "schema_correction",
        "prior_attempt", "prior_attempt_other_turn", "prior_attempt_completed",
        "reply_cut_off_after_finding", "reply_empty_exhausted", "reply_refused",
        # 0.261.500: the author is asked again while its finding is new, up to the ceiling.
        "four_corrections", "correction_ceiling", "prior_attempt_repeated",
        "reply_cut_budget_grows", "reply_cut_budget_fixed",
        # 0.261.502: the author reads and writes a label in place of each document ID.
        "source_labels",
        # 0.261.514: the call in which the author reads its result fails; the result stands.
        "review_reply_refused", "review_reply_unreadable",
        # 1.0.2: the author's statement that no program can be written names one thing, and
        # the server checks the name against the schema and the preparation.
        "statement_refuted", "statement_stands", "statement_unnamed", "statement_at_review",
        # 1.0.46: an operation named in the author's own words is given every operation's
        # contract once; a statement after that stands, in whatever words.
        "statement_paraphrased",
        # 1.0.88 (run 18, TRIB-04): a rule refuted as declarable and stated again is refused
        # again with what the author's last program lacks to state it; another rule stands;
        # the same refusal given twice ends the step.
        "rule_stated_again", "rule_stands", "rule_repeated_unchanged",
        # 1.0.95 (run 19, TRE-14 and TRE-10): a rule stated again that the last program already
        # states fully is answered with the finding that program was returned for; a next
        # attempt starts from that program and finding, not from the refused statement.
        "rule_after_program_finding", "prior_attempt_refused_after_program",
        # 1.0.161 (run 21, TRE-14 and TRE-09): a finding given before goes back once more with
        # a closer look at the place it names; a field written with a null expression holds no
        # value; a rule the program that ran already states keeps its result; a rule stated at
        # a result that does not state it is refused, and the result is still its author's to
        # keep; a rule under another name does not stand while a program is held; a figure an
        # earlier question published keeps its value.
        "repeat_then_corrected", "null_expression", "rule_restated_at_review",
        "rule_at_review_then_accepted", "rule_other_name_with_program", "established_figure_changed",
        # 1.0.161: a finding that names a rule and holds nothing to act on is given with its
        # closer look the first time, and so are the first few others of its pass.
        "finding_without_detail",
    ],
)
def test_prepared_relational_owner_uses_complete_input_and_checkpoints_program(monkeypatch, mutation):
    with bridge_runtime(monkeypatch) as runtime:
        documents, data = prepare(runtime)
        if mutation == "source_labels":
            runtime.native.settings["enable_chat_orchestration_sources_by_name"] = True
        if mutation == "correction_ceiling":
            # 0.261.514: the ceiling is the turn's budget of model calls.
            runtime.native.settings["chat_orchestration_turn_call_budget"] = 6
        module = importlib.import_module("functions_orchestration_native_results")
        checkpoints = importlib.import_module("functions_orchestration_checkpoints")
        contracts = importlib.import_module("functions_orchestration_result_contracts")
        analysis_access = importlib.import_module("functions_analysis_access")
        snapshots = analysis_access.analysis_source_snapshot(runtime.context.source_manifest)
        preparation_question = "Prepare the complete order and price context."
        preparation_request = {
            "version": "tabular-context-request-v1",
            "datasets": [
                {
                    "alias": "sales", "document_id": "source-1",
                    "context_columns": [], "key_profiles": [],
                },
                {
                    "alias": "catalog", "document_id": "source-2",
                    "context_columns": [], "key_profiles": [],
                },
            ],
        }
        prep_step = {
            "step_id": "prepare", "capability_id": "tabular_analyze", "role": "reason",
            "enabled": True, "inputs": {}, "depends_on": [],
            "arguments": {
                "question": preparation_question, "native_operation": "prepare",
                "document_ids": ["source-1", "source-2"],
                "preparation_request": preparation_request,
            },
            "outputs": [
                {"name": "context", "kind": "structured-v1"},
                {"name": "coverage", "kind": "structured-v1"},
            ],
        }
        parent = runtime.native.parents.read_item("parent-run", runtime.context.conversation_id)
        parent["plan"]["steps"] = [deepcopy(prep_step), deepcopy(runtime.step)]
        runtime.native.parents.replace_item(parent["id"], parent)
        producer = runtime.context.result_producer(prep_step)
        source_snapshots = [
            {
                **snapshot,
                "content_sha256": hashlib.sha256(data[snapshot["document_id"]]).hexdigest(),
            }
            for snapshot in snapshots
        ]
        request_digest = hashlib.sha256(contracts.canonical_bytes({
            "question": preparation_question, "request": preparation_request,
        })).hexdigest()
        datasets = [{
            "alias": "sales", "document_id": "source-1", "sheet": "",
            "content_sha256": source_snapshots[0]["content_sha256"],
            "selection": {}, "headers": ["code", "quantity"],
            "physical_row_count": 2, "context_columns": [], "key_profiles": [],
        }, {
            "alias": "catalog", "document_id": "source-2", "sheet": "",
            "content_sha256": source_snapshots[1]["content_sha256"],
            "selection": {}, "headers": ["sku", "price"],
            "physical_row_count": 2, "context_columns": [], "key_profiles": [],
        }]
        context_value = {
            "version": "tabular-calculation-context-v1", "complete": True,
            "source_snapshots": source_snapshots,
            "analytical_request_sha256": request_digest,
            "datasets": datasets,
            "limitations": [],
        }
        context_value["profile_sha256"] = hashlib.sha256(contracts.canonical_bytes({
            "datasets": datasets,
            "source_snapshots": source_snapshots,
            "analytical_request_sha256": request_digest,
        })).hexdigest()
        complete = contracts.Completeness(
            "complete", 1, 1, contracts.Coverage(2, 2, "sources"), "valid",
            ("complete_preparation",), (),
        )
        preparation = runtime.service.persist_task_result(
            producer=producer, role="reason", status="complete",
            outputs=[runtime.module.NamedOutput(
                "context", "structured-v1", context_value, complete,
            ), runtime.module.NamedOutput(
                "coverage", "structured-v1", {
                    "complete": True, "source_snapshots": source_snapshots,
                    "profile_sha256": context_value["profile_sha256"],
                    "analytical_request_sha256": context_value["analytical_request_sha256"],
                    "datasets": [
                        {"document_id": item["document_id"]} for item in context_value["datasets"]
                    ],
                }, complete,
            )],
            sources=snapshots, origin="grounded",
            source_policy="current", guard_token="preparation-token",
        )
        runtime.context.task_results = {"prepare": preparation}
        runtime.step["capability_id"] = "tabular_analyze"
        runtime.step["arguments"] = {
            "question": "Calculate exact order amounts from complete context.",
            "native_operation": "relate", "document_ids": ["source-1", "source-2"],
            "calculation_mode": "prepared-v1",
        }
        runtime.step["inputs"] = {
            "preparation": {
                "binding": {
                    "version": "orchestration-input-binding-v1", "step_id": "prepare",
                    "output_name": "context", "existing_result": None,
                },
                "allow_partial": False,
            },
        }
        runtime.step["outputs"] = [
            {"name": name, "kind": kind}
            for name, kind in (
                ("records", "records-v1"), ("lineage", "records-v1"),
                ("coverage", "structured-v1"),
            )
        ]
        runtime.context.resolved_message = preparation_question
        runtime.context.plan_steps = [deepcopy(prep_step), deepcopy(runtime.step)]
        parent["plan"]["steps"][1] = deepcopy(runtime.step)
        runtime.native.parents.replace_item(parent["id"], parent)
        spec = join_spec()
        spec["datasets"][0]["document_id"] = "source-1"
        spec["datasets"][1]["document_id"] = "source-2"
        calls = []
        prompts = []
        reviews = []
        faulty_replies = {
            "two_corrections": 2, "correction_exhausted": 3,
            "evaluation_correction": 1, "evaluation_exhausted": 3, "schema_correction": 1,
            "reply_cut_off_after_finding": 1,
            "four_corrections": 4, "correction_ceiling": 9, "prior_attempt_repeated": 3,
            "repeat_then_corrected": 2,
        }.get(mutation, 0)

        def totals(filtered=False):
            """A program whose result is two figures: the total amount and the line count."""
            program = deepcopy(spec)
            if filtered:
                program["steps"].append({
                    "id": "kept", "op": "filter", "input": "priced",
                    "predicate": {"op": "eq", "left": {"source": "sales.code"}, "right": {"value": "007"}},
                })
            program["steps"].append({
                "id": "totals", "op": "aggregate", "input": "kept" if filtered else "priced", "by": [],
                "measures": [
                    {"name": "total_amount", "operation": "sum", "column": "priced.amount"},
                    {"name": "line_count", "operation": "count"},
                ],
            })
            program["result"] = "totals"
            program["output"] = {"version": "tabular-transform-v2", "fields": [
                {"name": "total_amount", "type": "number", "expression": {"source": "totals.total_amount"}},
                {"name": "line_count", "type": "integer", "expression": {"source": "totals.line_count"}},
            ]}
            return program

        def stating(rule, *, column="catalog.sku"):
            """The program with a rule stated, and the field it leaves without a value."""
            program = deepcopy(spec)
            program["rules_not_defined"] = [{
                "name": rule, "reason": "No source states one.", "fields": ["material"],
            }]
            program["output"]["fields"].append({
                "name": "material", "type": "boolean", "nullable": True, "expression": {"value": None},
            })
            program["steps"][0]["on"][0]["right"] = column
            return program

        unvalued = deepcopy(spec)
        # TRE-14 t1: a field left without a value, written with a null expression.
        unvalued["steps"][1]["transform"]["fields"].append(
            {"name": "exposure", "type": "number", "nullable": True, "expression": None},
        )
        unvalued["output"]["fields"].extend([
            {"name": "exposure", "type": "number", "nullable": True, "expression": {"source": "priced.exposure"}},
            {"name": "absolute_exposure", "type": "number", "nullable": True, "expression": None},
        ])
        threshold = {"missing": "rule", "name": "materiality threshold", "reason": "No source states one."}
        # These authors name a different missing column on every call, so each finding is new.
        new_finding_each_call = mutation in ("two_corrections", "four_corrections", "correction_ceiling")
        # The harness's own error names its rule as ``validation_rule``. Its module needs the
        # application's logging, which this offline runtime doubles, so the class is stood in
        # for where the owner looks it up: by name in the loaded module.
        class harness_error(Exception):
            def __init__(self, code, *, rule=None, stage=None):
                self.code, self.validation_rule, self.stage = code, rule, stage
                super().__init__(code)

        if mutation in (
            "reply_cut_off_after_finding", "reply_empty_exhausted", "reply_refused",
            "reply_cut_budget_grows", "reply_cut_budget_fixed", "review_reply_refused",
        ):
            runtime.native.patcher.setitem(
                sys.modules, "functions_orchestration_execution",
                types.SimpleNamespace(HarnessExecutionError=harness_error),
            )
        no_program = {
            "reply_cut_off_after_finding": ("generation_incomplete", (2,)),
            "reply_empty_exhausted": ("reply_empty", (1, 2, 3)),
            "reply_refused": ("reply_refused", (1,)),
            "reply_cut_budget_grows": ("generation_incomplete", (1, 2)),
            "reply_cut_budget_fixed": ("generation_incomplete", (1, 2, 3)),
        }.get(mutation, (None, ()))

        def invoke(prompt, *, stage, metadata):
            if "result_review" in json.loads(prompt):
                # 0.261.514: the author reads what its program produced and keeps it. Kept
                # apart from ``calls`` so each scenario still counts its authoring calls.
                reviews.append(json.loads(prompt))
                if mutation == "review_reply_refused":
                    raise harness_error("model_failed", rule="reply_refused", stage=stage)
                if mutation == "review_reply_unreadable":
                    return "kept"
                if mutation == "statement_at_review" and len(reviews) == 1:
                    return json.dumps({"cannot_be_written": {
                        "missing": "operation", "name": "join", "reason": "The tables cannot be joined.",
                    }})
                if mutation in ("rule_restated_at_review", "rule_at_review_then_accepted") and len(reviews) == 1:
                    # TRE-14 t1: the author answers its result with a rule no source defines.
                    return json.dumps({"cannot_be_written": threshold})
                return json.dumps({"result_accepted": True})
            calls.append((stage, metadata))
            prompts.append(json.loads(prompt))
            if len(calls) in no_program[1]:
                raise harness_error("model_failed", rule=no_program[0], stage=stage)
            if mutation == "statement_refuted" and len(calls) == 1:
                return json.dumps({"cannot_be_written": {
                    "missing": "operation", "name": "join", "reason": "The schema cannot join two tables.",
                }})
            if mutation == "statement_stands":
                return json.dumps({"cannot_be_written": {
                    "missing": "operation", "name": "fuzzy match", "reason": "A fuzzy match is needed.",
                }})
            if mutation == "statement_unnamed":
                return json.dumps({"cannot_be_written": {"reason": "It cannot be done."}})
            if mutation == "null_expression":
                return json.dumps(unvalued)
            if mutation == "finding_without_detail" and len(calls) == 1:
                # Two steps read an input no step or dataset is: a finding that says which
                # check and which step, and nothing about what was written there.
                unread = deepcopy(spec)
                unread["steps"][1]["input"] = "matched_rows"
                unread["steps"].append({"id": "extra", "op": "filter", "input": "priced_rows", "predicate": True})
                return json.dumps(unread)
            if mutation == "rule_restated_at_review":
                return json.dumps(stating(threshold["name"]))
            if mutation == "rule_at_review_then_accepted":
                # The program, and then the reply to the refused statement: the word that
                # keeps the result.
                return json.dumps({"result_accepted": True} if len(calls) == 2 else spec)
            if mutation == "rule_other_name_with_program":
                # TRE-14 t1 a3: the rule is stated (call 1) and declared in a program that has
                # a column to correct (call 2). The author then states a rule under another
                # name (call 3), which stood until 1.0.161, and corrects its program (call 4).
                if len(calls) in (1, 3):
                    return json.dumps({"cannot_be_written": {
                        **threshold, **({"name": "exception taxonomy"} if len(calls) == 3 else {}),
                    }})
                return json.dumps(stating(
                    threshold["name"], column="catalog.missing" if len(calls) == 2 else "catalog.sku",
                ))
            if mutation == "established_figure_changed":
                # TRE-09: the first program selects another population for a figure an earlier
                # question published; the second keeps the established one.
                return json.dumps(totals(filtered=len(calls) == 1))
            if mutation == "rule_after_program_finding":
                # TRE-14 t1: the rule is stated (call 1), then declared fully in a program that
                # has another finding, a column the input does not hold (call 2). The author
                # states the declared rule again twice (calls 3, 4), then corrects the column.
                rule = {"missing": "rule", "name": "materiality threshold", "reason": "No source states one."}
                if len(calls) in (1, 3, 4):
                    return json.dumps({"cannot_be_written": {
                        **rule, **({"reason": "Still no source states one."} if len(calls) == 4 else {}),
                    }})
                declared = deepcopy(spec)
                declared["rules_not_defined"] = [{
                    "name": rule["name"], "reason": rule["reason"], "fields": ["material"],
                }]
                declared["output"]["fields"].append({
                    "name": "material", "type": "boolean", "nullable": True, "expression": {"value": None},
                })
                if len(calls) == 2:
                    declared["steps"][0]["on"][0]["right"] = "catalog.missing"
                return json.dumps(declared)
            if (mutation or "").startswith("rule_"):
                # TRIB-04 a1: the rule is stated, then declared in a program whose output does
                # not write the field it names, then stated again, then declared correctly.
                rule = {"missing": "rule", "name": "currency conversion basis", "reason": "No source states one."}
                if mutation == "rule_stands" and len(calls) == 2:
                    rule = {**rule, "name": "invoice rounding policy"}
                if mutation != "rule_stated_again" or len(calls) in (1, 3):
                    return json.dumps({"cannot_be_written": rule})
                declared = deepcopy(spec)
                declared["rules_not_defined"] = [{
                    "name": rule["name"], "reason": rule["reason"], "fields": ["amount_usd"],
                }]
                if len(calls) == 4:
                    declared["output"]["fields"].append({
                        "name": "amount_usd", "type": "number", "nullable": True, "expression": {"value": None},
                    })
                return json.dumps(declared)
            if mutation == "statement_paraphrased":
                return json.dumps({"cannot_be_written": {
                    "missing": "operation", "name": "union (row stacking)",
                    "reason": "The relational grammar has no union or row stacking.",
                } if len(calls) == 1 else {
                    "missing": "operation", "name": "full outer join",
                    "reason": "There is no full outer join.",
                }})
            if len(calls) <= faulty_replies:
                faulty = deepcopy(spec)
                if mutation.startswith("evaluation"):
                    # Well formed, and every column exists: it fails only on the data, where
                    # the quantity cells are text and the comparison is not typed.
                    amount = faulty["steps"][1]["transform"]["fields"][0]
                    amount["expression"] = {
                        "op": "case", "else": deepcopy(amount["expression"]),
                        "branches": [{
                            "when": {"op": "gt", "left": {"source": "sales.quantity"}, "right": {"value": 1}},
                            "then": deepcopy(amount["expression"]),
                        }],
                    }
                elif mutation == "schema_correction":
                    # Every column exists and every expression is valid: the step only carries
                    # a property its operation does not define.
                    faulty["steps"][1]["private_marker"] = True
                else:
                    faulty["steps"][0]["on"][0]["right"] = (
                        f"catalog.missing{len(calls)}" if new_finding_each_call and len(calls) > 1
                        else "catalog.missing"
                    )
                return json.dumps(faulty)
            if mutation == "authored_version":
                # The author names the other format; the operations decide, with no correction.
                return json.dumps({**spec, "version": "tabular-relate-v2"})
            if mutation == "source_labels":
                # The author names each dataset's document by the label it was shown.
                labelled = deepcopy(spec)
                labelled["datasets"][0]["document_id"] = "doc:1"
                labelled["datasets"][1]["document_id"] = "doc:2"
                return json.dumps(labelled)
            return json.dumps(spec)

        invoke.enforces_complete_generation = True
        if mutation in ("reply_cut_budget_grows", "reply_cut_budget_fixed"):
            # What the bound model call offers: its own output budget, and the larger one a
            # cut reply may be answered with. A budget that cannot grow is returned unchanged.
            limit = 8000 if mutation == "reply_cut_budget_grows" else 1000
            invoke.output_tokens = 1000
            invoke.larger_output_tokens = lambda used: min(used * 2, limit)
        runtime.context.invoke_prompt = invoke
        binding = "lowering-binding"
        checkpoint_container = ResultContainer()
        checkpoint_store = checkpoints.CheckpointStore(
            checkpoint_container, run_id="parent-run", user_id=USER,
            conversation_id="conversation-1", turn_id="turn-1",
            authorize=lambda: True, token="execution-token", claim_id="claim-1",
            prior_run_id="prior-run" if (mutation or "").startswith("prior_attempt") else None,
        )
        checkpoint_store.initialize()
        if (mutation or "").startswith("prior_attempt"):
            # What the previous attempt of this turn left: its last program and the finding.
            prior_store = checkpoints.CheckpointStore(
                checkpoint_container, run_id="prior-run", user_id=USER,
                conversation_id="conversation-1",
                turn_id="turn-0" if mutation == "prior_attempt_other_turn" else "turn-1",
                authorize=lambda: True, token="prior-token", claim_id="claim-0",
            )
            prior_store.initialize()
            rejected = deepcopy(spec)
            rejected["steps"][0]["on"][0]["right"] = "catalog.missing"
            completed = mutation == "prior_attempt_completed"
            last_failure = {
                "category": "relational_column_missing", "check": "column_missing",
                "step_index": 0, "program": rejected,
                "feedback": {"missing_columns": ["catalog.missing"]},
            }
            if mutation == "prior_attempt_refused_after_program":
                # TRE-14 a1 ended on the declared rule stated again, after its program was
                # returned for a column the input does not hold. The refusal holds that finding.
                last_failure = {
                    "category": "relational_statement_refuted", "check": "statement_rule_declarable",
                    "step_index": 0, "program": rejected,
                    "feedback": {"rule": "materiality threshold", "statement_made_again": True},
                    "program_finding": {
                        "category": "relational_column_missing", "check": "column_missing",
                        "step_index": 0, "feedback": {"missing_columns": ["catalog.missing"]},
                    },
                }
            if mutation == "prior_attempt_repeated":
                # The finding exactly as the previous attempt saved it, so that meeting it
                # again is recognised: the one the validator raises for this program.
                relational = importlib.import_module("functions_tabular_relational")
                with pytest.raises(relational.TabularRelationalError) as refused:
                    relational.check_relational_columns(
                        relational.normalize_relational_spec(rejected, ["source-1", "source-2"]),
                        {"sales": ["code", "quantity"], "catalog": ["sku", "price"]},
                    )
                last_failure = {**module._safe_program_correction(refused.value), "program": rejected}
            prior_store.save_lowering_state(
                runtime.step["step_id"], {
                    "version": "tabular-program-lowering-v1",
                    "phase": "retained" if completed else "failure_saved", "calls_used": 3,
                    "completion_contract_version": "harness-stop-v1",
                    "completion_confirmed": True, "program": rejected,
                    "program_sha256": hashlib.sha256(contracts.canonical_bytes(rejected)).hexdigest(),
                    **({} if completed else {"last_failure": last_failure}),
                }, binding="prior-binding", input_fingerprint="0" * 64,
            )
        runtime.context.completeness_store = checkpoint_store
        runtime.context.completeness_binding = binding

        def fingerprint(step, context):
            value = checkpoints.step_input_fingerprint(
                step, context, binding, settings=runtime.native.settings,
            )
            return value

        fingerprint(runtime.step, runtime.context)
        runtime.bound = replace(
            module.build_native_orchestration_bridge(native_operation="relate"),
            input_fingerprint_for_step=fingerprint,
        )
        if mutation in {"saved_unsupported", "saved_wrong_sources"}:
            rejected = deepcopy(spec)
            if mutation == "saved_unsupported":
                rejected["version"] = "unsupported-program-contract"
            else:
                rejected["datasets"][0]["document_id"] = "outside-approved-selection"
            checkpoint_store.save_lowering_state(
                runtime.step["step_id"], {
                    "version": "tabular-program-lowering-v1",
                    "phase": "program_saved", "calls_used": 1,
                    "completion_contract_version": "harness-stop-v1",
                    "completion_confirmed": True, "program": rejected,
                    "program_sha256": hashlib.sha256(
                        contracts.canonical_bytes(rejected)
                    ).hexdigest(),
                }, binding=binding,
                input_fingerprint=fingerprint(runtime.step, runtime.context),
            )
        elif mutation == "resume_correction":
            rejected = deepcopy(spec)
            rejected["steps"][0]["on"][0]["right"] = "catalog.missing"
            checkpoint_store.save_lowering_state(
                runtime.step["step_id"], {
                    "version": "tabular-program-lowering-v1",
                    "phase": "failure_saved", "calls_used": 1,
                    "completion_contract_version": "harness-stop-v1",
                    "completion_confirmed": True, "program": rejected,
                    "program_sha256": hashlib.sha256(
                        contracts.canonical_bytes(rejected)
                    ).hexdigest(),
                    "last_failure": {
                        "category": "relational_column_missing",
                        "check": "column_missing", "step_index": 0,
                        "program": rejected,
                    },
                }, binding=binding,
                input_fingerprint=fingerprint(runtime.step, runtime.context),
            )
        failures = []
        runtime.native.patcher.setattr(
            module, "log_event", lambda _message, extra=None, **_kwargs: failures.append(extra),
        )
        if mutation == "established_figure_changed":
            # What an earlier question of the conversation had accepted over these sources.
            runtime.native.patcher.setattr(module, "_established_programs", lambda *_args, **_kwargs: [
                {"question": "Total the order amounts.", "program": totals()},
            ])
        initial_commits = len(commits(runtime))
        if mutation == "body":
            key = ("user-documents", documents["source-2"]["blob_path"])
            runtime.native.blobs.values[key]["bytes"] = b"sku,price\n008,0.21\n007,0.10\n"
        elif mutation == "request":
            runtime.context.resolved_message = "Calculate a different approved request."
        elif mutation == "selector":
            runtime.context.plan_steps[0]["arguments"]["preparation_request"]["datasets"][0][
                "header_row"
            ] = 2
        result = execute(runtime)
        if (mutation or "").startswith("statement_"):
            checked = [item for item in failures if (item or {}).get("statement_check")]
            stated = [item for item in failures if (item or {}).get("statement_kind") and not item.get("statement_check")]
            if mutation == "statement_refuted":
                # The schema has the operation the author said was missing: that is a finding
                # for the author, which then writes the program.
                assert result["status"] == "completed", result
                assert len(calls) == 2 and not stated
                assert [(item["statement_kind"], item["statement_check"], item["after_result_review"])
                        for item in checked] == [("operation", "statement_operation_exists", False)]
                second = prompts[1]
                assert "rejected_program" not in second
                assert second["rejection"]["feedback"]["operation"] == "join"
                assert "join" in second["rejection"]["feedback"]["operations"]
                # 1.0.46: with the contract of the operation it named.
                contract = second["rejection"]["feedback"]["contract"]
                assert contract["operation"] == "join"
                assert "full" in contract["parameters"]["how"]["enum"]
                assert "relational_statement_refuted" in second["instructions"]
            elif mutation == "statement_stands":
                # The schema has no such operation. From 1.0.46 the first statement is given
                # every operation's contract, once; the same statement after that stands, the
                # author is not asked again, and the same plan is not run again.
                assert result["status"] == "failed", result
                assert len(calls) == 2
                assert [(item["statement_check"], item["after_operation_contracts"]) for item in checked] == [
                    ("statement_operation_unknown", False),
                ]
                feedback = prompts[1]["rejection"]["feedback"]
                assert feedback["operation"] == "fuzzy match" and feedback["statement_stands_when_made_again"] is True
                assert {item["operation"] for item in feedback["operation_contracts"]} >= {"join", "stack"}
                assert [(item["statement_kind"], item["after_operation_contracts"]) for item in stated] == [
                    ("operation", True),
                ]
                assert result["failure"]["calculation_cause"] == "calculation_program_invalid"
                assert result["failure"].get("calculation_revisable") is not True
                assert len(commits(runtime)) == initial_commits
                state = checkpoint_store.load_lowering_state(
                    "compute", binding=binding, input_fingerprint=fingerprint(runtime.step, runtime.context),
                )
                assert state["last_failure"]["feedback"] == {
                    "author_reason": "A fuzzy match is needed.", "missing": "operation", "name": "fuzzy match",
                }
            elif mutation == "statement_paraphrased":
                # "union" and "full outer join" are no operation's name. The first statement is
                # given every operation's contract, among them stack and join with how full;
                # the second, in other words, stands.
                assert result["status"] == "failed", result
                assert len(calls) == 2
                assert [(item["statement_check"], item["after_operation_contracts"]) for item in checked] == [
                    ("statement_operation_unknown", False),
                ]
                feedback = prompts[1]["rejection"]["feedback"]
                assert feedback["operation"] == "union (row stacking)"
                assert feedback["author_reason"] == "The relational grammar has no union or row stacking."
                contracts = {item["operation"]: item for item in feedback["operation_contracts"]}
                assert contracts["stack"]["required"] == ["inputs", "name"]
                assert "full" in contracts["join"]["parameters"]["how"]["enum"]
                assert [(item["statement_kind"], item["after_operation_contracts"]) for item in stated] == [
                    ("operation", True),
                ]
                assert result["failure"]["calculation_cause"] == "calculation_program_invalid"
                state = checkpoint_store.load_lowering_state(
                    "compute", binding=binding, input_fingerprint=fingerprint(runtime.step, runtime.context),
                )
                assert state["last_failure"]["feedback"] == {
                    "author_reason": "There is no full outer join.", "missing": "operation",
                    "name": "full outer join",
                }
                # The author's words are not logged, nor the contracts it was given.
                logged = json.dumps(failures, default=str)
                assert "row stacking" not in logged and "outer join" not in logged and "anti" not in logged
            elif mutation == "statement_unnamed":
                # A statement that names nothing the server can check is returned once, with
                # what a name of each kind is checked against; the same statement again stands
                # (from 1.0.189). Its step ends not revisable, so the next attempt is the
                # planner's, given the author's reason, and not the same plan again (run 23,
                # TRE-14 t1 and t5).
                assert result["status"] == "failed", result
                assert len(calls) == 2
                assert [item["statement_check"] for item in checked] == ["statement_names_nothing"]
                assert [item["statement_kind"] for item in stated] == ["not_named"]
                feedback = prompts[1]["rejection"]["feedback"]
                assert feedback["statement_stands_when_made_again"] is True
                assert set(feedback["what_each_kind_names"]) == {"operation", "dataset", "column", "limit", "rule"}
                assert result["failure"]["calculation_cause"] == "calculation_program_invalid"
                assert result["failure"].get("calculation_revisable") is not True
                assert len(commits(runtime)) == initial_commits
            else:
                # The program ran and its author then said no program can be written. The
                # statement is refuted and the program that ran is the one it is shown with.
                assert result["status"] == "completed", result
                assert [(item["statement_check"], item["after_result_review"]) for item in checked] == [
                    ("statement_operation_exists", True),
                ]
                assert len(reviews) == 1 and len(calls) == 2
                assert prompts[1]["rejected_program"]["steps"][0]["op"] == "join"
            assert "The schema cannot join" not in json.dumps(failures, default=str)
            return
        if (mutation or "").startswith("rule_"):
            checked = [
                (item["statement_check"], item["statement_made_again"])
                for item in failures if (item or {}).get("statement_check")
            ]
            stated = [item for item in failures if (item or {}).get("statement_kind") and not item.get("statement_check")]
            if mutation == "rule_stated_again":
                # Before 1.0.88 the third call's statement stood and the step ended
                # calculation_rule_undefined. Now it is refused again, with the gap of the
                # program the author wrote, and the author's next program states the rule.
                assert result["status"] == "completed", result
                assert len(calls) == 4 and not stated
                assert checked == [("statement_rule_declarable", False), ("statement_rule_declarable", True)]
                assert prompts[1]["rejection"]["feedback"]["last_program"] == {"written": False}
                assert "check rule_fields" in prompts[2]["instructions"]
                assert prompts[2]["rejection"]["feedback"]["rule"] == "currency conversion basis"
                assert prompts[2]["rejection"]["feedback"]["fields_the_output_does_not_write"] == ["amount_usd"]
                again = prompts[3]["rejection"]["feedback"]
                assert again["statement_made_again"] is True and again["statement_stands_when_made_again"] is False
                assert again["last_program"] == {
                    "written": True, "rules_not_defined": ["currency conversion basis"],
                    "fields_the_output_writes": ["code", "amount"],
                    "rule_fields_gap": [{
                        "rule": "currency conversion basis", "fields_the_output_does_not_write": ["amount_usd"],
                    }],
                    "expression_for_no_value": {"value": None},
                    "rule_broken": prompts[2]["rejection"]["feedback"]["rule_broken"],
                }
                # The author holds the program the gap is about.
                assert prompts[3]["rejected_program"]["rules_not_defined"][0]["fields"] == ["amount_usd"]
                saved = checkpoint_store.load_lowering_state(
                    runtime.step["step_id"], binding=binding,
                    input_fingerprint=fingerprint(runtime.step, runtime.context),
                )
                assert saved["program"]["rules_not_defined"][0]["name"] == "currency conversion basis"
            elif mutation == "rule_after_program_finding":
                # Before 1.0.95 each restatement was told only that the rule was declarable,
                # which the program already did, and TRE-14 spent its calls on it. Now each
                # refusal carries the finding the last program was returned for, and the
                # author's next program corrects it.
                assert result["status"] == "completed", result
                assert len(calls) == 5 and not stated
                assert checked == [("statement_rule_declarable", False)] + [("statement_rule_declarable", True)] * 2
                assert "check column_missing" in prompts[2]["instructions"]
                for later in prompts[3:5]:
                    feedback = later["rejection"]["feedback"]
                    assert feedback["statement_made_again"] is True
                    assert feedback["last_program_states_this_rule"] is True
                    assert feedback["last_program"]["rule_fields_gap"] == []
                    finding = feedback["last_program_finding"]
                    assert (finding["category"], finding["check"]) == ("relational_column_missing", "column_missing")
                    assert finding["feedback"]["missing_columns"] == ["catalog.missing"]
                    assert "last_program_finding" in feedback["what_blocks_the_last_program"]
                    assert later["rejected_program"]["steps"][0]["on"][0]["right"] == "catalog.missing"
                given = [item for item in failures if "last_program_finding_given" in (item or {})]
                assert [item["last_program_finding_given"] for item in given] == [False, True, True]
                saved = checkpoint_store.load_lowering_state(
                    runtime.step["step_id"], binding=binding,
                    input_fingerprint=fingerprint(runtime.step, runtime.context),
                )
                assert saved["program"]["steps"][0]["on"][0]["right"] == spec["steps"][0]["on"][0]["right"]
                assert saved["program"]["rules_not_defined"][0]["name"] == "materiality threshold"
            elif mutation == "rule_stands":
                # Another rule, after the author was given the program part, is a statement
                # the server cannot refute: it stands as its own outcome, not retried.
                assert result["status"] == "failed", result
                assert len(calls) == 2 and checked == [("statement_rule_declarable", False)]
                assert [item["statement_kind"] for item in stated] == ["rule"]
                assert result["failure"]["calculation_cause"] == "calculation_rule_undefined"
                assert result["failure"].get("calculation_revisable") is not True
            elif mutation == "rule_restated_at_review":
                # TRE-14 t1: the program stated the rule and ran, and its author answered the
                # result with that rule. Until 1.0.161 that was refused as a rule a program can
                # state, which this one did, and the step ended with no result. The reply now
                # keeps the result: it is not judged as a statement and costs no further call.
                assert result["status"] == "completed", json.dumps(
                    {"result": result, "diagnostics": failures}, default=str, indent=2,
                )
                assert len(calls) == 1 and len(reviews) == 1 and not checked and not stated
                reviewed = [item for item in failures if (item or {}).get("review_outcome")]
                assert [(item["review_outcome"], item["after_refused_statement"]) for item in reviewed] == [
                    ("rule_already_stated", False),
                ]
                saved = checkpoint_store.load_lowering_state(
                    runtime.step["step_id"], binding=binding,
                    input_fingerprint=fingerprint(runtime.step, runtime.context),
                )
                assert saved["phase"] == "retained" and saved["calls_used"] == 2
                assert saved["program"]["rules_not_defined"][0]["name"] == "materiality threshold"
                assert reviews[0]["result_review"]["rules_not_defined"][0]["fields"] == ["material"]
                # From 1.0.229 the statement that kept the result is kept with it, and the
                # step states the column the rule leaves empty in every record (run 24, TRE-14 t1).
                assert saved["statement_at_review"]["kind"] == "rule"
                assert saved["statement_at_review"]["name"] == "materiality threshold"
                assert reviews[0]["result_review"]["output_fields_without_a_value_in_any_record"] == ["material"]
                observation = result["observation"]
                assert observation["columns_without_a_value"]["columns"] == ["material"]
                assert observation["statement_at_review"]["name_checked"] == "materiality threshold"
                assert observation["statement_at_review"]["server_check"] == "rule_already_stated_by_the_kept_program"
                assert "holds no value in any record" in result["summary"]
            elif mutation == "rule_at_review_then_accepted":
                # The program ran and does not state the rule its author answers the result
                # with. The statement is refused with how a program states it, and the result
                # is still the author's to keep: the word that keeps it does, in the next reply.
                assert result["status"] == "completed", result
                assert len(calls) == 2 and len(reviews) == 1 and not stated
                assert checked == [("statement_rule_declarable", False)]
                feedback = prompts[1]["rejection"]["feedback"]
                assert feedback["last_program_ran"] is True and "last_program_finding" not in feedback
                assert feedback["statement_stands_when_made_again"] is False
                assert '{"result_accepted": true}' in feedback["what_keeps_or_changes_its_result"]
                assert prompts[1]["rejected_program"]["result"] == spec["result"]
                reviewed = [item for item in failures if (item or {}).get("review_outcome")]
                assert [(item["review_outcome"], item["after_refused_statement"]) for item in reviewed] == [
                    ("revised", False), ("accepted", True),
                ]
                saved = checkpoint_store.load_lowering_state(
                    runtime.step["step_id"], binding=binding,
                    input_fingerprint=fingerprint(runtime.step, runtime.context),
                )
                assert saved["phase"] == "retained" and saved["calls_used"] == 3
                assert saved["program_sha256"] == hashlib.sha256(contracts.canonical_bytes(spec)).hexdigest()
            elif mutation == "rule_other_name_with_program":
                # TRE-14 t1 a3 and t3 a2: a rule under another name, stated by an author that
                # held a program with a finding to correct, stood and the step ended
                # calculation_rule_undefined. It is now refused with that finding, whatever the
                # name, and the author's next program corrects it.
                assert result["status"] == "completed", json.dumps(
                    {"result": result, "diagnostics": failures}, default=str, indent=2,
                )
                assert len(calls) == 4 and len(reviews) == 1 and not stated
                assert checked == [("statement_rule_declarable", False)] * 2
                feedback = prompts[3]["rejection"]["feedback"]
                assert feedback["rule"] == "exception taxonomy" and "statement_made_again" not in feedback
                assert feedback["statement_stands_when_made_again"] is False
                assert feedback["last_program_states_this_rule"] is False
                assert feedback["last_program"]["rules_not_defined"] == ["materiality threshold"]
                finding = feedback["last_program_finding"]
                assert (finding["category"], finding["check"]) == ("relational_column_missing", "column_missing")
                assert "State this rule in that program's rules_not_defined" in feedback["what_blocks_the_last_program"]
                assert prompts[3]["rejected_program"]["steps"][0]["on"][0]["right"] == "catalog.missing"
            else:
                # 1.0.161: an author that holds no program, told once what a program can do, is
                # taken at its word when it states the rule again, under the same name as under
                # another. Until then the same name was refused for as long as the reason was
                # worded differently (ten times in TRE-14 t3) and ended as a program fault.
                assert result["status"] == "failed", result
                assert len(calls) == 2 and checked == [("statement_rule_declarable", False)]
                assert [item["statement_kind"] for item in stated] == ["rule"]
                assert prompts[1]["rejection"]["feedback"]["statement_stands_when_made_again"] is True
                assert result["failure"]["calculation_cause"] == "calculation_rule_undefined"
                assert result["failure"].get("calculation_revisable") is not True
            if result["status"] == "failed":
                assert len(commits(runtime)) == initial_commits
            # The author's words are not logged.
            logged = json.dumps(failures, default=str)
            assert "conversion basis" not in logged and "rounding policy" not in logged
            assert "materiality" not in logged and "taxonomy" not in logged
            return
        if mutation == "source_labels":
            # The preparation the author read names documents by label and never by ID, and
            # the program it wrote with labels is the one that ran.
            assert result["status"] == "completed", result
            sent = json.dumps(prompts[0])
            assert '"doc:1"' in sent and '"doc:2"' in sent
            assert "source-1" not in sent and "source-2" not in sent and len(calls) == 1
            saved = checkpoint_store.load_lowering_state(
                runtime.step["step_id"], binding=binding,
                input_fingerprint=fingerprint(runtime.step, runtime.context),
            )
            assert [item["document_id"] for item in saved["program"]["datasets"]] == ["source-1", "source-2"]
            return
        if mutation == "reply_cut_budget_grows":
            # A reply cut at its budget is the server's to correct: each next call is given
            # twice the budget, and the third reply fits. From 0.261.514 the first call
            # already has one step more than the binding's own budget.
            assert result["status"] == "completed", result
            assert [metadata.get("output_tokens") for _stage, metadata in calls] == [2000, 4000, 8000]
            cut = [item for item in failures if (item or {}).get("correction_check") == "complete_generation"]
            assert [(item["reply_budget"], item["finding_new"]) for item in cut] == [(4000, True), (8000, True)]
            return
        if mutation == "reply_cut_budget_fixed":
            # The budget cannot grow, so the second cut reply is the first finding again and
            # the step stops there instead of spending every call on the same budget.
            assert result["status"] == "failed", result
            assert [metadata.get("output_tokens") for _stage, metadata in calls] == [1000, 1000]
            cut = [item for item in failures if (item or {}).get("correction_check") == "complete_generation"]
            assert [(item["reply_budget"], item["finding_new"]) for item in cut] == [(1000, True), (1000, False)]
            assert result["failure"].get("calculation_cause") == "generation_incomplete"
            assert len(commits(runtime)) == initial_commits
            return
        if mutation in ("reply_empty_exhausted", "reply_refused"):
            # No whole program came back. An empty reply is asked again once: a second empty
            # reply is the same finding, which ends the step. A refused reply is not asked
            # again at all. Either way the cause is logged by its rule.
            assert result["status"] == "failed", result
            assert len(calls) == (2 if mutation == "reply_empty_exhausted" else 1)
            bridge = [item for item in failures if (item or {}).get("execution_code") == "model_failed"]
            assert [item["execution_rule"] for item in bridge] == [no_program[0]]
            assert (result["failure"].get("calculation_cause") == "generation_incomplete") == (
                mutation == "reply_empty_exhausted"
            )
            asked_again = [item for item in failures if (item or {}).get("correction_check") == "reply_empty"]
            assert len(asked_again) == (2 if mutation == "reply_empty_exhausted" else 0)
            assert len(commits(runtime)) == initial_commits
            return
        if mutation in ("correction_exhausted", "evaluation_exhausted"):
            # 0.261.500: the same finding a second time ended the step. From 1.0.161 it goes back
            # once more, with a closer look at the place it names. The same closer look again
            # says the part came back as it was: nothing new, and the step ends there.
            assert result["status"] == "failed", result
            assert len(calls) == 3
            returned = [item for item in failures if "finding_new" in (item or {})]
            assert [item["finding_new"] for item in returned] == [True, True, False]
            assert [item["correction_repeated"] for item in returned] == [False, True, True]
            assert [item["closer_look_given"] for item in returned] == [False, True, True]
            assert [item["finding_given_before"] for item in returned] == [False, True, True]
            assert "closer_look" not in prompts[1]["rejection"].get("feedback", {})
            look = prompts[2]["rejection"]["feedback"]["closer_look"]
            assert look["part"] == "step" and look["given_before"] is True
            assert look["part_changed_since_last_given"] is False
            assert "closer_look" in prompts[2]["instructions"] and "closer_look" not in prompts[1]["instructions"]
            if mutation == "evaluation_exhausted":
                # The row the data refused: the step, and how each column its field reads is read.
                assert (look["step"], look["step_index"]) == ("priced", 1)
                assert look["field_as_written"]["name"] == "amount"
                assert look["rows_in_the_input"] == 2
                assert look["how_each_column_the_field_reads_is_read"] == [
                    {"column": "catalog.price", "reads_as": "number", "cells": {"numeric_text": 2}},
                    {"column": "sales.quantity", "reads_as": "number", "cells": {"numeric_text": 2}},
                ]
            else:
                assert (look["step"], look["step_index"]) == ("matched", 0)
                assert look["as_written"]["on"] == [{"left": "sales.code", "right": "catalog.missing"}]
                assert look["contract"]["operation"] == "join" and "on" in look["contract"]["required"]
            assert len(commits(runtime)) == initial_commits
            # Nothing of a closer look is logged: it holds the author's program.
            assert "catalog.missing" not in json.dumps(failures, default=str)
            assert "as_written" not in json.dumps(failures, default=str)
            # The stop is saved: the step entered again does not call its author again.
            state = checkpoint_store.load_lowering_state(
                "compute", binding=binding, input_fingerprint=fingerprint(runtime.step, runtime.context),
            )
            assert (state["phase"], state["finding_repeated"], len(state["findings"])) == ("failure_saved", True, 3)
            # The saved findings keep which part a closer look showed, not the part itself.
            kept = state["told"][-1]["feedback"]["closer_look"]
            assert kept == {
                "part": "step", "step": look["step"], "step_index": look["step_index"],
                "given_before": True, "part_changed_since_last_given": False,
            }
            assert execute(runtime)["status"] == "failed" and len(calls) == 3
            return
        if mutation == "repeat_then_corrected":
            # TRE-14 t1 and FDA-06 t1: the finding came back, and with the closer look the
            # author corrected the part. Until 1.0.161 the second finding ended the step.
            assert result["status"] == "completed", result
            assert len(calls) == 3 and len(reviews) == 1
            returned = [item for item in failures if "finding_new" in (item or {})]
            assert [item["finding_new"] for item in returned] == [True, True]
            assert [item["closer_look_given"] for item in returned] == [False, True]
            look = prompts[2]["rejection"]["feedback"]["closer_look"]
            assert look["given_before"] is True and look["part_changed_since_last_given"] is False
            assert look["as_written"] == prompts[2]["rejected_program"]["steps"][0]
            state = checkpoint_store.load_lowering_state(
                "compute", binding=binding, input_fingerprint=fingerprint(runtime.step, runtime.context),
            )
            assert (state["phase"], state["calls_used"]) == ("retained", 4)
            assert state["program_sha256"] == hashlib.sha256(contracts.canonical_bytes(spec)).hexdigest()
            return
        if mutation == "finding_without_detail":
            # The first finding of its kind: nothing was given before, and it holds no detail
            # of its own, so it goes back with the step as written and what its operation takes.
            assert result["status"] == "completed", result
            assert len(calls) == 2 and len(reviews) == 1
            rejection = prompts[1]["rejection"]
            assert "check unknown_input" in prompts[1]["instructions"]
            assert set(rejection["feedback"]) == {"closer_look"}
            look = rejection["feedback"]["closer_look"]
            assert (look["part"], look["step"], look["step_index"]) == ("step", "priced", 1)
            assert look["as_written"]["input"] == "matched_rows" and look["contract"]["operation"] == "derive"
            assert "given_before" not in look and "part_changed_since_last_given" not in look
            # The other bare finding of the pass shows its step too, without the contract; a
            # finding that holds its own detail is as it was.
            others = {item["check"]: item for item in prompts[1]["other_rejections"]}
            other = others["unknown_input"]["feedback"]["closer_look"]
            assert (other["step"], other["as_written"]["input"]) == ("extra", "priced_rows")
            assert "contract" not in other
            assert "closer_look" not in others["result_sources"]["feedback"]
            returned = [item for item in failures if "finding_new" in (item or {})]
            assert [(item["closer_look_given"], item["finding_given_before"]) for item in returned] == [(True, False)]
            assert "matched_rows" not in json.dumps(failures, default=str)
            return
        if mutation == "null_expression":
            # TRE-14 t1: a field written with a null expression holds no value. It was read as
            # a field a model writes and returned as relational_expression_invalid with a step
            # number and nothing else, four times, and the step ended on the repeat.
            assert result["status"] == "completed", result
            assert len(calls) == 1 and len(reviews) == 1
            assert [item for item in failures if "finding_new" in (item or {})] == []
            fields = {item["name"]: item for item in reviews[0]["result_review"]["output_fields"]}
            records = reviews[0]["result_review"]["records_returned"]
            assert records >= 1
            assert fields["exposure"]["records_without_a_value"] == records
            assert fields["absolute_exposure"]["records_without_a_value"] == records
            assert fields["amount"]["records_without_a_value"] == 0
            state = checkpoint_store.load_lowering_state(
                "compute", binding=binding, input_fingerprint=fingerprint(runtime.step, runtime.context),
            )
            # The program is kept as its author wrote it.
            assert state["phase"] == "retained"
            assert state["program"]["output"]["fields"][-1]["expression"] is None
            return
        if mutation == "established_figure_changed":
            # TRE-09: the result changed two figures an earlier question had published. That is
            # a finding for its author, with both values and the step that differs; the program
            # that keeps the established steps is accepted.
            assert result["status"] == "completed", result
            assert len(calls) == 2 and len(reviews) == 1
            assert "relational_established_figure_changed" in prompts[1]["instructions"]
            feedback = prompts[1]["rejection"]["feedback"]
            assert feedback["figures_that_changed"] == [
                {"field": "total_amount", "this_result": "0.3",
                 "established": [{"established_program": 0, "value": "0.7"}]},
                {"field": "line_count", "this_result": "1",
                 "established": [{"established_program": 0, "value": "2"}]},
            ]
            assert feedback["questions_the_established_programs_answered"] == [
                {"established_program": 0, "question": "Total the order amounts."},
            ]
            (differs,) = feedback["steps_the_figures_derive_from_that_both_programs_name_and_define_differently"]
            assert differs["step"] == "totals"
            assert (differs["established"]["input"], differs["this_program"]["input"]) == ("priced", "kept")
            # The author was given the established program with the figures it published, by
            # name and value, before it wrote anything.
            for prompt in prompts:
                (given,) = prompt["established_programs"]
                assert given["program"]["result"] == "totals" and given["question"] == "Total the order amounts."
                assert given["figures"] == {"total_amount": "0.7", "line_count": "2"}
            assert "in figures" in prompts[0]["instructions"]
            returned = [item for item in failures if "finding_new" in (item or {})]
            assert [(item["correction_category"], item["correction_check"]) for item in returned] == [
                ("relational_established_figure_changed", "established_figure"),
            ]
            # The established program is run for its figures once for the step.
            figures = [item for item in failures if "figure_count" in (item or {})]
            assert [(item["figure_count"], item["evaluation_outcome"]) for item in figures] == [(2, "evaluated")]
            # No figure is logged, nor the question.
            logged = json.dumps(failures, default=str)
            assert '"0.7"' not in logged and "total_amount" not in logged and "Total the order" not in logged
            state = checkpoint_store.load_lowering_state(
                "compute", binding=binding, input_fingerprint=fingerprint(runtime.step, runtime.context),
            )
            assert state["phase"] == "retained" and state["program"]["steps"][-1]["input"] == "priced"
            return
        if mutation == "correction_ceiling":
            # Every finding is new, so the author is asked until the turn's budget of calls
            # is spent and no further. One saved state may count 24 calls at most.
            assert result["status"] == "failed", result
            assert len(calls) == 6 and reviews == []
            assert module.LOWERING_MAX_CALLS == checkpoints.LOWERING_STATE_MAX_CALLS == 24
            returned = [item for item in failures if "finding_new" in (item or {})]
            assert [item["finding_new"] for item in returned] == [True] * 6
            assert [item["calls_used"] for item in returned] == [1, 2, 3, 4, 5, 6]
            assert len(commits(runtime)) == initial_commits
            return
        if mutation == "prior_attempt_repeated":
            # The previous attempt ended on this finding and the author was given it. Meeting
            # it again on the first call is a repeat. The record here was saved without a
            # closer look, as one from before 1.0.161 is, so the finding goes back with one
            # once; the same closer look again ends the attempt, on two calls, not all.
            assert result["status"] == "failed", result
            assert len(calls) == 2
            returned = [item for item in failures if "finding_new" in (item or {})]
            assert [item["finding_new"] for item in returned] == [True, False]
            assert [item["finding_given_before"] for item in returned] == [True, True]
            look = prompts[1]["rejection"]["feedback"]["closer_look"]
            # The carried program is the one the author held, and the part is as it was there.
            assert look["given_before"] is True and look["part_changed_since_last_given"] is False
            return
        if (mutation or "").startswith("prior_attempt"):
            assert result["status"] == "completed", result
            carried = [item for item in failures if (item or {}).get("stage") == "tabular_program_lowering"
                       and "calls_used" not in (item or {}) and "correction_category" in (item or {})]
            if mutation == "prior_attempt_refused_after_program":
                # Before 1.0.95 the refusal was carried and the next author stated the rule
                # again. Now it starts from the program and the finding it was returned for.
                assert len(calls) == 1
                assert prompts[0]["rejected_program"]["steps"][0]["on"][0]["right"] == "catalog.missing"
                assert "check column_missing" in prompts[0]["instructions"]
                assert prompts[0]["rejection"]["feedback"] == {"missing_columns": ["catalog.missing"]}
                assert "program_finding" not in json.dumps(prompts[0]["rejection"])
                assert len(carried) == 1 and carried[0]["correction_category"] == "relational_column_missing"
            elif mutation == "prior_attempt":
                # The first call of the new attempt is given the previous attempt's last
                # program and what it was told, and uses none of this attempt's calls for it.
                assert len(calls) == 1
                assert prompts[0]["rejected_program"]["steps"][0]["on"][0]["right"] == "catalog.missing"
                assert prompts[0]["rejection"]["feedback"]["missing_columns"] == ["catalog.missing"]
                assert "previous attempt" in prompts[0]["instructions"]
                assert len(carried) == 1 and carried[0]["correction_category"] == "relational_column_missing"
                assert "catalog.missing" not in json.dumps(failures, default=str)
            else:
                # Another turn's record, or an attempt that ended with a retained program,
                # carries nothing.
                assert "rejected_program" not in prompts[0] and "rejection" not in prompts[0]
                assert carried == []
            state = checkpoint_store.load_lowering_state(
                "compute", binding=binding, input_fingerprint=fingerprint(runtime.step, runtime.context),
            )
            assert state["phase"] == "retained" and state["calls_used"] == 2 and len(reviews) == 1
            return
        if mutation == "reply_cut_off_after_finding":
            # Call 1 was told a column is missing; call 2's reply was cut off. Call 3 still holds
            # the finding and its program, and is told the reply between held no program.
            assert result["status"] == "completed", result
            assert len(calls) == 3
            assert prompts[2]["rejected_program"] == prompts[1]["rejected_program"]
            assert prompts[2]["rejection"] == prompts[1]["rejection"]
            assert "ended before it held a whole program" in prompts[2]["instructions"]
            assert "ended before it held a whole program" not in prompts[1]["instructions"]
            return
        if mutation not in (
            None, "resume_correction", "two_corrections", "authored_version", "evaluation_correction",
            "schema_correction", "four_corrections", "review_reply_refused", "review_reply_unreadable",
        ):
            assert result["status"] == "failed", result
            assert result["failure"]["native_code"] in {
                "native_inputs_unsupported", "native_access_unavailable",
                "native_source_changed", "native_engine_fault",
            }
            assert calls == [] and len(commits(runtime)) == initial_commits
            return
        assert result["status"] == "completed", json.dumps(
            {"result": result, "diagnostics": failures}, default=str, indent=2,
        )
        assert len(calls) == {
            "two_corrections": 3, "evaluation_correction": 2, "schema_correction": 2,
            # Four different findings used to end the step at its third call.
            "four_corrections": 5,
        }.get(mutation, 1)
        if mutation == "schema_correction":
            # 0.261.495: a program that fails its schema was returned as "schema, step 0" and
            # nothing else. The author is now told where, by the schema's own names.
            assert "rejection" not in prompts[0]
            (problem,) = prompts[1]["rejection"]["feedback"]["schema_problems"]
            assert (problem["argument_path"], problem["argument_branch"]) == ("steps_1", "derive")
            assert problem["argument_keyword"] == "additionalproperties"
            assert problem["extra_property_count"] == 1 and problem["step_index"] == 1
            assert problem["allowed_properties"] == ["id", "input", "op", "transform"]
            assert prompts[1]["rejection"]["location"] == {
                "schema_keyword": "additionalproperties", "schema_problem_count": 1, "step_op": "derive",
                "schema_path": "steps_1",
            }
            assert prompts[1]["rejected_program"]["steps"][1]["private_marker"] is True
            returned = [item for item in failures if (item or {}).get("correction_check") == "schema"]
            assert len(returned) == 1 and returned[0]["correction_repeated"] is False
            assert returned[0]["native_schema_keyword"] == "additionalproperties"
            assert (returned[0]["native_step_index"], returned[0]["native_step_op"]) == (1, "derive")
            assert returned[0]["native_schema_problem_count"] == 1
            # 0.261.500: the log says which part of the program it was, by the schema's names.
            assert returned[0]["native_schema_path"] == "steps_1"
            # The property the author invented is its own text: it is counted, never logged.
            assert "private_marker" not in json.dumps(failures, default=str)
        if mutation == "evaluation_correction":
            # The evaluator's finding went back to the author with its own program: which step
            # and operand, what it expected and what it found. No cell value.
            assert "rejection" not in prompts[0]
            rejection = prompts[1]["rejection"]["location"]
            assert rejection["category"] == "comparison" and rejection["step_op"] == "derive"
            assert rejection["left_category"] == "string" and rejection["right_category"] == "number"
            assert prompts[1]["rejected_program"]["steps"][1]["transform"]["fields"][0]["expression"]["op"] == "case"
            assert "comparison_operands_have_incompatible_types" in prompts[1]["instructions"]
            returned = [item for item in failures if (item or {}).get("correction_origin") == "evaluation"]
            assert len(returned) == 1 and returned[0]["calls_used"] == 1 and returned[0]["calls_limit"] == 24
            assert returned[0]["pass_finding_count"] == 1
            assert returned[0]["finding_new"] is True
        assert calls[0][1]["require_complete_generation"] is True
        if mutation == "two_corrections":
            assert "rejection" not in prompts[0]
            for corrected, missing in zip(prompts[1:], ("catalog.missing", "catalog.missing2")):
                feedback = corrected["rejection"]["feedback"]
                assert feedback["missing_columns"] == [missing]
                assert "catalog.sku" in feedback["available_columns"]
                assert corrected["rejected_program"]["steps"][0]["on"][0]["right"] == missing
            assert "catalog.missing" not in json.dumps(failures, default=str)
        state = checkpoint_store.load_lowering_state(
            "compute", binding=binding, input_fingerprint=fingerprint(
                runtime.step, runtime.context,
            ),
        )
        assert state["phase"] == "retained"
        # One more than the authoring calls: the call in which the author read its result.
        assert state["calls_used"] == {
            "resume_correction": 3, "two_corrections": 4, "evaluation_correction": 3,
            "schema_correction": 3, "four_corrections": 6,
        }.get(mutation, 2)
        if (mutation or "").startswith("review_reply"):
            unavailable = [item for item in failures if (item or {}).get("review_outcome") == "unavailable"]
            assert len(unavailable) == 1 and unavailable[0]["calls_used"] == 2
        (review,) = reviews
        assert review["reviewed_program"]["result"] == spec["result"] and "rejection" not in review
        assert review["result_review"]["records_returned"] >= 1
        assert [item["dataset"] for item in review["result_review"]["rows_read"]] == ["sales", "catalog"]
        assert all(
            field["records_without_a_value"] == 0 for field in review["result_review"]["output_fields"]
        )
        assert state["completion_confirmed"] is True
        assert state["program_sha256"] == hashlib.sha256(
            contracts.canonical_bytes(spec)
        ).hexdigest()
        # 0.261.514: the program that ran and what its author was told can be read back by
        # the turn's owner. It is the saved record, read without the run's binding.
        authored = checkpoint_store.read_authoring_record("compute")
        assert authored["phase"] == "retained" and authored["program"] == state["program"]
        assert authored["calls_used"] == state["calls_used"]
        assert authored["findings_given"] == (state.get("told") or [])
        # A retained step ended on no finding: the last one was answered by the kept program.
        assert authored["last_finding"] is None
        assert checkpoint_store.read_authoring_record("another-step") is None
        assert checkpoint_store.read_authoring_record("") is None


def test_a_refused_table_selection_logs_its_rule_and_operation(monkeypatch):
    """0.261.478: a refused selection in the chat tabular plugin says which rule and function."""
    with bridge_runtime(monkeypatch):
        plugin = importlib.import_module("semantic_kernel_plugins.tabular_processing_plugin")
        logged = []
        monkeypatch.setattr(
            plugin, "log_event", lambda message, extra=None, **_kwargs: logged.append((message, extra)),
        )

        def describe_tabular_file():
            return plugin.TabularProcessingPlugin._tabular_error_payload(plugin.TabularSelectionError(
                "PRIVATE sheet name is required.", code="sheet_selection_required",
                choices=[{"name": "PRIVATE"}, {"name": "PRIVATE 2"}],
            ))

        payload = describe_tabular_file()
        assert payload["error_code"] == "sheet_selection_required"
        [(message, extra)] = logged
        assert message.endswith("Tabular operation could not complete.")
        assert extra == {
            "exception_type": "TabularSelectionError", "operation": "describe_tabular_file",
            "error_code": "sheet_selection_required", "choice_count": 2,
        }
        # 0.261.480: file work runs in a worker closure; the log names the plugin function.
        logged.clear()

        class TabularProcessingPlugin:
            def lookup_value(self):
                def _sync_work():
                    return plugin.TabularProcessingPlugin._tabular_error_payload(ValueError("PRIVATE"))
                return _sync_work()

        TabularProcessingPlugin().lookup_value()
        assert logged[0][1]["operation"] == "lookup_value"
        logged.clear()
        plugin.TabularProcessingPlugin._tabular_error_payload(ValueError("PRIVATE"))
        assert set(logged[0][1]) == {"exception_type", "operation"}


def test_source_schema_assertion_failure_is_not_reported_as_missing_named_outputs(monkeypatch):
    with bridge_runtime(monkeypatch) as runtime:
        prepare(runtime)
        runtime.step["arguments"]["relational_spec"]["datasets"][0]["columns"] = ["code"]
        result = execute(runtime)
        assert result["status"] == "failed"
        assert result["failure"]["code"] == "source_schema_mismatch"
        assert result["failure"]["native_code"] == "native_source_schema_mismatch"
        assert "complete source header" in result["error"]
        assert commits(runtime) == []
        assert runtime.provider.calls == []


def test_saved_lowering_program_requires_supported_completion_and_exact_digest(monkeypatch):
    module = importlib.import_module("functions_orchestration_checkpoints")
    contracts = importlib.import_module("functions_orchestration_result_contracts")
    container = ResultContainer()
    store = module.CheckpointStore(
        container, run_id="parent-run", user_id=USER,
        conversation_id="conversation-1", turn_id="turn-1",
        authorize=lambda: True, token="execution-token", claim_id="claim-1",
    )
    store.initialize()
    program = join_spec()
    digest = hashlib.sha256(contracts.canonical_bytes(program)).hexdigest()
    state = {
        "version": "tabular-program-lowering-v1",
        "phase": "program_saved", "calls_used": 1,
        "completion_contract_version": "harness-stop-v1",
        "completion_confirmed": True, "program": program,
        "program_sha256": digest,
    }
    store.save_lowering_state(
        "compute", state, binding="lowering-binding",
        input_fingerprint="a" * 64,
    )
    loaded = store.load_lowering_state(
        "compute", binding="lowering-binding", input_fingerprint="a" * 64,
    )
    assert loaded == state
    for change in ("digest", "contract"):
        invalid = deepcopy(state)
        if change == "digest":
            invalid["program_sha256"] = "0" * 64
        else:
            invalid["completion_contract_version"] = "unsupported-contract"
        with pytest.raises(module.CheckpointError):
            store.save_lowering_state(
                "compute", invalid, binding="lowering-binding",
                input_fingerprint="a" * 64,
            )
    correction = {
        "category": "relational_column_missing",
        "check": "column_missing", "step_index": 0, "program": program,
    }
    store.save_lowering_state(
        "resume", {
            **state, "phase": "failure_saved", "last_failure": correction,
        }, binding="lowering-binding", input_fingerprint="a" * 64,
    )
    resumed = store.load_lowering_state(
        "resume", binding="lowering-binding", input_fingerprint="a" * 64,
    )
    assert resumed["last_failure"]["program"] == program
    item_id = f"lowering:{module.fingerprint('compute')}"
    saved = container.read_item(item_id, "parent-run")
    saved["state"]["program_sha256"] = "0" * 64
    container.replace_item(
        saved["id"], saved, etag=saved["_etag"],
        match_condition=MatchConditions.IfNotModified,
    )
    with pytest.raises(module.CheckpointError):
        store.load_lowering_state(
            "compute", binding="lowering-binding",
            input_fingerprint="a" * 64,
        )


def test_program_correction_never_repairs_genuine_interval_or_numeric_faults(monkeypatch):
    native = importlib.import_module("functions_orchestration_native_results")
    relational = importlib.import_module("functions_tabular_relational")
    # From 0.261.477 a join whose matches contradict its declared cardinality is returned, for
    # each of the three cardinality checks. An overlapping effective interval is not (below).
    for check, role in (
        ("left_reuse", "join_left_cardinality"), ("right_cardinality", "join_right_cardinality"),
        ("right_match_cardinality", "join_right_cardinality"),
    ):
        returned = native._safe_program_correction(relational.TabularRelationalError(
            "relational_match_ambiguous", detail={"check": check, "role": role, "step_index": 5},
        ))
        assert returned == {
            "category": "relational_match_ambiguous", "check": check, "step_index": 5,
            "location": {"role": role},
        }
        assert native._saved_correction_admissible(returned)
    assert native._safe_program_correction(relational.TabularRelationalError(
        "relational_match_ambiguous", detail={"step_index": 5},
    )) is None
    # From 0.261.478 a key column the author named whose cell is empty or untyped is returned,
    # with the role and row position and no cell value. The same code for other checks is not.
    for check in ("event_key", "detail_key", "cumulative_partition"):
        returned = native._safe_program_correction(relational.TabularRelationalError(
            "relational_key_invalid", detail={"check": check, "value_index": 7, "step_index": 2},
        ))
        assert returned == {
            "category": "relational_key_invalid", "check": check, "step_index": 2,
            "location": {"value_index": 7},
        }
        assert native._saved_correction_admissible(returned)
        failure = native._failure({"step_id": "calculate"}, relational.TabularRelationalError(
            "relational_key_invalid", detail={"check": check},
        ), "execution")["failure"]
        assert failure["calculation_cause"] == "calculation_program_invalid"
        assert failure["calculation_revisable"] is True
    assert native._safe_program_correction(relational.TabularRelationalError("relational_key_invalid")) is None
    # From 0.261.481 a cell that is not a date in the column a cumulative sum is ordered by is
    # returned, like the effective-date column. An invalid cumulative value is not (below).
    returned = native._safe_program_correction(relational.TabularRelationalError(
        "relational_date_invalid", detail={"check": "cumulative_order", "value_index": 2, "step_index": 21},
    ))
    assert returned == {
        "category": "relational_date_invalid", "check": "cumulative_order", "step_index": 21,
        "location": {"value_index": 2},
    }
    assert native._saved_correction_admissible(returned)
    assert native._failure({"step_id": "calculate"}, relational.TabularRelationalError(
        "relational_date_invalid", detail={"check": "cumulative_order"},
    ), "execution")["failure"]["calculation_revisable"] is True
    # The record of a returned finding says where it is and whether it is the same one again.
    logged = []
    monkeypatch.setattr(native, "log_event", lambda message, extra=None, **_kwargs: logged.append(extra))
    run = types.SimpleNamespace(run_id="PRIVATE_RUN", conversation_id="PRIVATE_CONVERSATION")
    native._log_program_returned(run, {"step_id": "calculate"}, returned, {"calls_used": 1})
    native._log_program_returned(
        run, {"step_id": "calculate"}, returned, {"calls_used": 2},
        given={**returned, "program": {"steps": []}},
    )
    native._log_program_returned(
        run, {"step_id": "calculate"}, returned, {"calls_used": 3},
        given={**returned, "location": {"value_index": 9}},
    )
    assert [entry["correction_repeated"] for entry in logged] == [False, True, False]
    assert all(
        (entry["native_step_index"], entry["native_value_index"]) == (21, 2) and "native_check" not in entry
        for entry in logged
    )
    transformations = importlib.import_module("functions_tabular_transformations")
    stopped = transformations.TabularTransformationEvaluationError("Numeric value is invalid")
    stopped.detail = {
        "check": "step_evaluation", "step_index": 4, "step_op": "aggregate", "role": "aggregate_measure",
        "measure_index": 2, "left_category": "string", "expected_type": "number", "value": "private cell",
    }
    returned = native._safe_program_correction(stopped)
    assert returned == {
        "category": "numeric_value_is_invalid", "check": "step_evaluation", "step_index": 4,
        "origin": "evaluation", "location": {
            "step_op": "aggregate", "role": "aggregate_measure", "measure_index": 2,
            "left_category": "string", "expected_type": "number",
        },
        # From 0.261.553 a finding with no names of its own still states its rule in words.
        "feedback": {"rule_broken": "Numeric value is invalid"},
    }
    assert native._saved_correction_admissible(returned)
    assert not native._saved_correction_admissible({"category": "relational_match_ambiguous", "step_index": 1})
    # From 0.261.514 every located finding goes back to the author, these two included:
    # what the reference data holds is the answer to the tables and keys the author chose.
    for category, check in (
        ("relational_match_ambiguous", "effective_interval_overlap"),
        ("relational_numeric_invalid", "cumulative_value"),
        ("relational_identity_ambiguous", "allocate_event_key"),
    ):
        assert native._safe_program_correction(relational.TabularRelationalError(
            category, detail={"check": check, "step_index": 1},
        )) == {"category": category, "check": check, "step_index": 1}
    # Still not returned: a limit, a stop, a source that changed, and a fault with no place
    # in the program.
    for error in (
        relational.TabularRelationalError("relational_row_limit", detail={"check": "step_evaluation"}),
        relational.TabularRelationalError("relational_cancelled"),
        relational.TabularRelationalError("relational_schema_changed"),
        relational.TabularRelationalError("relational_columns_ambiguous"),
        relational.TabularRelationalError("relational_spec_invalid", detail={"check": "json_parse"}),
    ):
        assert native._safe_program_correction(error) is None
    # From 0.261.476: three faults in how the program is written or which column it reads are
    # returned, each for one named check. The same codes for any other check stay refused.
    for category, check in (
        ("relational_columns_ambiguous", "join_columns_ambiguous"),
        ("relational_columns_ambiguous", "allocate_columns_ambiguous"),
        ("relational_selection_invalid", "document_ids_mismatch"),
        ("relational_date_invalid", "effective_value"),
    ):
        returned = native._safe_program_correction(relational.TabularRelationalError(
            category, detail={"check": check, "step_index": 3, "step_op": "join"},
        ))
        assert returned == {
            "category": category, "check": check, "step_index": 3, "location": {"step_op": "join"},
        }
        assert native._saved_correction_admissible(returned)
    for category, check in (
        ("relational_columns_ambiguous", None), ("relational_selection_invalid", "duplicate_dataset"),
        ("relational_selection_invalid", None), ("relational_date_invalid", None),
        ("relational_column_limit", "join_columns_ambiguous"),
    ):
        detail = {"step_index": 3, **({"check": check} if check else {})}
        assert native._safe_program_correction(relational.TabularRelationalError(category, detail=detail)) is None
        assert not native._saved_correction_admissible({"category": category, **detail})
    correction = native._safe_program_correction(relational.TabularRelationalError(
        "relational_column_missing",
        detail={"check": "column_missing", "step_index": 0},
    ))
    assert correction == {
        "category": "relational_column_missing",
        "check": "column_missing",
        "step_index": 0,
    }
    named = relational._missing_columns_error(
        ("catalog.sku", "catalog.price"), ["catalog.missing"], "join_right_key",
        frozenset({"catalog"}), {"step_index": 0, "step_op": "join"},
    )
    assert "catalog.missing" not in json.dumps(named.detail)
    assert "catalog.missing" not in json.dumps(relational.native_error_diagnostics(named))
    named_correction = native._safe_program_correction(named)
    assert named_correction["feedback"] == {
        "missing_columns": ["catalog.missing"],
        "available_columns": ["catalog.sku", "catalog.price"],
    }
    assert named_correction["location"]["role"] == "join_right_key"
    prompt = json.loads(native._prepared_program_prompt(
        "Approved request.", {"version": "tabular-calculation-context-v1"},
        {"type": "object"}, correction={
            **correction, "program": join_spec(),
        },
    ))
    assert prompt["rejected_program"] == join_spec()


def test_native_prepare_retains_complete_context_and_exact_profiles(monkeypatch):
    with bridge_runtime(monkeypatch) as runtime:
        prepare(runtime)
        runtime.bound = runtime.module.build_native_orchestration_bridge(native_operation="prepare")
        runtime.step["arguments"] = {
            "question": "Prepare the complete order and price context.",
            "native_operation": "prepare", "document_ids": ["source-1", "source-2"],
            "preparation_request": {
                "version": "tabular-context-request-v1",
                "datasets": [{
                    "alias": "orders", "document_id": "source-1",
                    "context_columns": ["code"], "key_profiles": [
                        {"name": "order_keys", "columns": ["code", "quantity"]},
                    ],
                }, {
                    "alias": "prices", "document_id": "source-2",
                    "context_columns": ["sku"], "key_profiles": [
                        {"name": "price_keys", "columns": ["sku"]},
                    ],
                }],
            },
        }
        runtime.step["outputs"] = [
            {"name": output.name, "kind": output.kind} for output in runtime.bound.output_specs
        ]
        result = execute(runtime)
        assert result["status"] == "completed", result
        task = result["task_result"]
        context = runtime.service.open_result(task.output("context")).read_value()
        coverage = runtime.service.open_result(task.output("coverage")).read_value()
        assert context["version"] == "tabular-calculation-context-v1"
        assert context["datasets"][0]["headers"] == ["code", "quantity"]
        assert context["datasets"][0]["context_columns"][0]["distinct_values"] == [
            {"value": "007", "rows": [2]}, {"value": "008", "rows": [3]},
        ]
        assert context["datasets"][0]["key_profiles"][0]["distinct_count"] == 2
        assert all(
            len(dataset["content_sha256"]) == 64 for dataset in context["datasets"]
        )
        snapshots = importlib.import_module(
            "functions_analysis_access",
        ).analysis_source_snapshot(runtime.context.source_manifest)
        assert context["source_snapshots"] == [
            {**source, "content_sha256": dataset["content_sha256"]}
            for source, dataset in zip(snapshots, context["datasets"])
        ]
        assert coverage["input_rows"] == 4 and coverage["complete"] is True
        assert runtime.provider.calls == [] and runtime.native.jobs.created == 0


def test_preparation_argument_rejects_duplicate_profile_names(monkeypatch):
    with bridge_runtime(monkeypatch) as runtime:
        module = runtime.module
        arguments = {
            "question": "Prepare keys.",
            "native_operation": "prepare", "document_ids": ["source-1"],
            "preparation_request": {
                "version": "tabular-context-request-v1",
                "datasets": [{
                    "alias": "source", "document_id": "source-1", "context_columns": [],
                    "key_profiles": [
                        {"name": "same", "columns": ["left"]},
                        {"name": "same", "columns": ["right"]},
                    ],
                }],
            },
        }
        with pytest.raises(module.NativeOrchestrationBridgeError) as error:
            module.validate_native_orchestration_arguments(arguments)
        assert error.value.code == "native_arguments_invalid"


@pytest.mark.parametrize("fault,native_code,logged", [
    ("column", "native_relational_invalid", {
        "execution_code": "relational_column_missing", "native_check": "column_missing",
        "native_role": "join_right_key", "native_category": "name_not_in_prefix",
        "native_step_op": "join", "native_step_index": 0, "native_missing_count": 1,
    }),
    # From 1.0.221 an engine error the bridge has no case for is an engine fault.
    ("evaluation", "native_engine_fault", {
        "execution_code": "division_by_zero_is_not_allowed", "native_check": "step_evaluation",
        "native_step_op": "derive", "native_step_index": 1,
    }),
])
def test_runtime_failures_log_a_stable_code_and_location_without_source_values(monkeypatch, fault, native_code, logged):
    with bridge_runtime(monkeypatch) as runtime:
        prepare(runtime)
        records = []
        runtime.native.patcher.setattr(
            runtime.module, "log_event", lambda message, extra=None, **kwargs: records.append(dict(extra or {})),
        )
        spec = runtime.step["arguments"]["relational_spec"]
        if fault == "column":
            spec["steps"][0]["on"][0]["right"] = "catalog.private_marker_typo"
        else:
            spec["steps"][1]["transform"]["fields"][0]["expression"] = {
                "op": "divide", "values": [{"source": "sales.quantity"}, 0],
            }
        result = execute(runtime)
        assert result["status"] == "failed" and result["failure"]["native_code"] == native_code
        # The bridge's record; an engine fault also logs its observation, by codes (from 1.0.221).
        bridge = [record for record in records if "native_code" in record]
        assert len(bridge) == 1 and logged.items() <= bridge[0].items()
        assert len(records) == (2 if native_code == "native_engine_fault" else 1)
        assert "private_marker" not in repr(records) and "007" not in repr(records)
        assert commits(runtime) == [] and runtime.provider.calls == []


def test_real_compiler_executor_and_export_consume_trusted_legacy_manual_rows(runtime, monkeypatch):
    module = importlib.import_module("functions_orchestration_native_results")
    spec = join_spec()
    step = {
        "step_id": "calculate", "capability_id": "tabular_analyze",
        "arguments": {
            "question": "Calculate exact order amounts across the selected files.",
            "native_operation": "relate", "document_ids": ["sales", "catalog"], "relational_spec": spec,
        },
    }
    monkeypatch.setattr(
        runtime.schema, "validate_generated_plan_tabular_admission", lambda _plan: None,
    )
    case = runtime.make([step], available=["tabular_analyze"])
    data = {"sales": b"code,quantity\n007,3\n008,2\n", "catalog": b"sku,price\n008,0.20\n007,0.10\n"}
    for identifier in data:
        case.fixture.sources[identifier] = {
            "document_id": identifier, "scope": "personal", "scope_id": "owner",
            "source_version": 1, "source_revision": f"{identifier}-revision",
            "source_kind": "tabular", "file_name": f"{identifier}.csv",
            "storage_locator": {"container": "private", "blob_path": f"owner/{identifier}.csv"},
        }
    case.context.native_bridge_for_step = lambda step, context: module.build_native_orchestration_bridge(
        native_operation=step["arguments"]["native_operation"],
    )
    case.context.merge_source_reader = lambda source, user_id, group_id, public_workspace_id, purpose: (
        {"id": source["document_id"]}, data[source["document_id"]],
    )
    result = execute_compiled(runtime, case)
    assert result["status"] == "completed", result
    task = runtime.contracts.TaskResult.from_dict(result["task_results"]["calculate"])
    assert {output.output_name for output in task.outputs} == {"records", "lineage", "coverage"}
    assert case.model.calls == []
    exports = importlib.import_module("functions_generated_file_exports")
    sources = importlib.import_module("functions_orchestration_export_sources")
    source = sources.open_orchestration_export_source(case.fixture.restart(), task.output("records"))
    with exports.build_generated_file_export(
        source=source,
        export_request=exports.GeneratedFileExportRequest("csv", "exact_tabular_records_v1"),
        max_output_bytes=1024 * 1024,
    ) as output:
        rows = list(csv.reader(io.StringIO(output.file_content.read().decode("utf-8-sig"))))
        source.require_complete_consumption()
        assert output.record_count == 2
    assert rows == [["code", "amount"], ["007", "0.30"], ["008", "0.40"]]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_an_attempt_that_ran_out_of_authoring_calls_may_have_a_next_attempt():
    """0.261.477: the calls ran out while a finding was still being returned to the author."""
    native = importlib.import_module("functions_orchestration_native_results")
    relational = importlib.import_module("functions_tabular_relational")
    schema = importlib.import_module("functions_orchestration_schema")
    step = {"step_id": "calculate"}
    cases = (
        # (error, cause, the author is given this finding)
        (relational.TabularRelationalError("relational_spec_invalid", detail={"check": "schema"}),
         "calculation_program_invalid", True),
        (relational.TabularRelationalError("relational_source_unused", detail={"check": "result_sources"}),
         "calculation_program_invalid", True),
        (relational.TabularRelationalError("relational_match_ambiguous", detail={"check": "left_reuse"}),
         "relationship_grain_invalid", True),
        (relational.TabularRelationalError(
            "relational_match_ambiguous", detail={"check": "effective_interval_overlap"}),
         "relationship_grain_invalid", True),
        (relational.TabularRelationalError("relational_spec_invalid", detail={"check": "json_parse"}),
         "calculation_program_invalid", False),
        (relational.TabularRelationalError("relational_row_limit"), "calculation_program_invalid", False),
    )
    for error, cause, revisable in cases:
        failure = native._failure(step, error, "execution")["failure"]
        assert failure["calculation_cause"] == cause
        assert (failure.get("calculation_revisable") is True) == revisable
        # The saved step keeps the flag, and the public text is unchanged by it.
        saved = schema.safe_failure(failure)
        assert saved["code"] == cause and saved["message"] == schema.FAILURE_MESSAGES[cause]
        assert (saved.get("calculation_revisable") is True) == revisable
        assert schema.failure_repeats_on_retry(saved) is (not revisable)
    # The flag means nothing without a calculation cause, and only True is read.
    assert "calculation_revisable" not in schema.build_failure("result_invalid", calculation_revisable=True)
    assert schema.failure_repeats_on_retry({
        "calculation_cause": "calculation_program_invalid", "calculation_revisable": "yes",
    })
    assert schema.failure_repeats_on_retry({"calculation_cause": "generation_incomplete"})
    assert schema.failure_repeats_on_retry({"code": "image_content_refused", "calculation_revisable": True})
