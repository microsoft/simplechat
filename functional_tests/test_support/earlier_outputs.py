# earlier_outputs.py
"""Saved runs built from a plan fixture, for the earlier-output tests (from 1.0.230).

Each turn of a fixture becomes one completed run record in the shape the run store keeps:
its plan, a retained result for every declared output of every step, and the step records,
with ``shown_outputs`` recorded by ``step_shown_outputs`` from the step's typed tool result,
as this build records them. A binding to an earlier result, '@<turn>.<step_id>.<output>', is
resolved to the alias that result is offered as. An output may carry its item count, and a turn
that names its ``final`` result also has its messages and its saved aliases (from 1.0.250).
"""

import hashlib
import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "application", "single_app",
))

from functions_orchestration_result_contracts import (  # noqa: E402
    REASON_CAPABILITIES, Completeness, Coverage, ProducerIdentity, RecordColumn, ResultRef, TaskResult,
)
from functions_orchestration_shown_outputs import result_alias, step_shown_outputs  # noqa: E402

USER_ID = "user-1"
CONVERSATION_ID = "conversation-1"


def _sha(*parts):
    return hashlib.sha256("|".join(str(part) for part in parts).encode("utf-8")).hexdigest()


def reference(run_id, step_id, capability_id, output_name, kind, count=1):
    """One complete retained result with synthetic digests."""
    producer = ProducerIdentity(USER_ID, CONVERSATION_ID, run_id, 1, step_id, capability_id, f"{capability_id}-v1")
    text = kind in ("text-v1", "markdown-v1")
    return ResultRef(
        producer=producer, output_name=output_name, kind=kind,
        manifest_sha256=_sha(run_id, step_id, "manifest"),
        content_sha256=_sha(run_id, step_id, output_name),
        size_bytes=100, item_count=count,
        completeness=Completeness("complete", count, count, Coverage(1, 1, "items"), "valid", ("producer_schema",), ()),
        columns=(RecordColumn("label", "string"),) if kind == "records-v1" else (),
        character_count=100 if text else None,
    )


def _map_citation(call):
    payload = {
        name: [{"label": f"{name}-{position}"} for position in range(1, call[name] + 1)]
        for name in ("areas", "markers", "paths")
    }
    return {
        "plugin_name": "maps", "function_name": "create_map_visualization",
        "function_result": {"success": True, "render_type": call["render_type"], "map_payload": payload},
    }


def build_runs(turns, *, prefix, resolve_extra=None):
    """Completed run records for ``turns``, oldest first, and every output's reference."""
    runs, references = [], {}

    def found(text):
        turn, step_id, output_name = text[1:].split(".")
        return references[(int(turn), step_id, output_name)]

    def alias_of(text):
        if text.startswith("@") and resolve_extra is not None and text[1:] in resolve_extra:
            text = resolve_extra[text[1:]]
        return result_alias(found(text))

    for turn in turns:
        run_id = f"{prefix}-run-{turn['turn']}"
        steps, tasks, records = [], {}, []
        for step in turn["steps"]:
            inputs = {}
            for name, source in step["inputs"].items():
                if source.startswith("@"):
                    binding = {"existing_result": alias_of(source), "step_id": None, "output_name": None}
                else:
                    producer_step, output_name = source.split(".")
                    binding = {"existing_result": None, "step_id": producer_step, "output_name": output_name}
                inputs[name] = {"binding": {**binding, "version": "orchestration-input-binding-v1"}}
            steps.append({
                "step_id": step["step_id"], "capability_id": step["capability_id"], "enabled": True,
                "arguments": dict(step["arguments"]), "inputs": inputs,
                "outputs": [{"name": name, "kind": kind} for name, kind, *_count in step["outputs"]],
            })
            outputs = tuple(
                reference(run_id, step["step_id"], step["capability_id"], name, kind, *count)
                for name, kind, *count in step["outputs"]
            )
            for item in outputs:
                references[(turn["turn"], step["step_id"], item.output_name)] = item
            if outputs:
                role = "reason" if step["capability_id"] in REASON_CAPABILITIES else "gather"
                tasks[step["step_id"]] = TaskResult(outputs[0].producer, role, "complete", outputs).to_dict()
            result = {"citations": [_map_citation(step["map_call"])]} if step.get("map_call") else {}
            record = {"step_id": step["step_id"], "capability_id": step["capability_id"], "status": "completed"}
            shown = step_shown_outputs(steps[-1], result)
            if shown:
                record["shown_outputs"] = shown
            records.append(record)
        runs.append({
            "id": run_id, "run_id": run_id, "user_id": USER_ID, "conversation_id": CONVERSATION_ID,
            "turn_id": f"{prefix}-turn-{turn['turn']}", "turn_index": turn["turn"] - 1, "attempt_index": 1,
            "status": "completed", "record_type": "run",
            "created_at": f"2026-12-14T12:0{turn['turn']}:00+00:00",
            "plan": {"planner_contract_version": 2, "steps": steps},
            "task_results": tasks, "execution_steps": records,
        })
        if "final" in turn:
            runs[-1].update(
                user_message_id=f"{prefix}-question-{turn['turn']}",
                assistant_message_id=f"{prefix}-answer-{turn['turn']}",
                result_aliases={
                    alias_of(name): found(name).to_dict() for name in turn.get("offered_then") or ()
                },
            )
            if turn["final"]:
                runs[-1]["final_response"] = references[(turn["turn"], *turn["final"].split("."))].to_dict()
    return runs, references
