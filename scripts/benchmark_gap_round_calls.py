#!/usr/bin/env python3
# benchmark_gap_round_calls.py
"""
Benchmark: the model calls and input bytes of one round of the gap loop's answer check, old and new.

Version: 1.0.XXX

Runs the claim check (functions_claim_check.assess_claims) of the answer a round revises, before
and after the gap round speed change, on one stand-in model that answers every call the same way.
The old module is read from git (``--base``, default origin/Development); the new one from this
working tree. The module imports only the standard library, so both load alone.

Each configuration is a held answer checked with the evidence its attempt read, then the round's
check of the same answer with one more input:

- ``document``: the round adds a document or a table (not a page of the public web);
- ``web``: the round adds a page of the public web;
- ``correction``: no round; a correction of the same answer with the same evidence (control).

Old: the round's answer step is a new step, so its check lists the items again and keeps a verdict
only while the whole evidence is the same. New: it is given the held check's record, keeps the
items of the same request scope, and keeps each verdict while its call's pieces are unchanged.

What this does not measure: the model's own behavior. The answer's wording, the findings a real
check makes and the corrections they cause are the model's, and only a run through the deployed
application shows them. Seconds are not measured here: ``--seconds-per-call`` converts calls with
the mean of run 25 (OWEB-09: 1,537 seconds of answer steps over 59 calls), an assumption.

Usage:
    python scripts/benchmark_gap_round_calls.py [--base origin/Development] [--seconds-per-call 26]
"""

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULE = "application/single_app/functions_claim_check.py"
REQUEST = "Which records support the inspection findings, and where is each requirement stated?"
INSTRUCTION = {"instruction": "Write the answer.", "approved_request": REQUEST}
CONTRACT = {"knowledge_basis": "sources"}


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _old_module(base):
    source = subprocess.run(
        ["git", "show", f"{base}:{MODULE}"], cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout
    folder = tempfile.mkdtemp(prefix="gap-round-benchmark-")
    path = os.path.join(folder, "functions_claim_check_old.py")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(source)
    return _load(path, "functions_claim_check_old")


class StandIn:
    """Answers every call: one item, every part a source claim for it, every claim supported by
    the first input. Records each call's stage and the bytes it was sent."""

    def __init__(self):
        self.calls = []

    def __call__(self, messages, stage, *, response_format=None):
        content = messages[-1]["content"]
        payload = json.loads(content)
        self.calls.append((stage, len(content.encode("utf-8"))))
        if stage == "completeness_claim_items":
            return json.dumps({"items": [{"what": "The records", "request_parts": ["r1"], "deliverables": []}]})
        if stage == "completeness_claim_labels":
            return json.dumps({"labels": {
                unit: {"role": "source", "addresses": ["i1"], "rests_on": []} for unit in payload["label"]
            }, "person_only": []})
        if stage == "completeness_claim_evidence":
            first = sorted(payload["evidence"])[0]
            return json.dumps({"verdicts": {
                claim["id"]: {"verdict": "supports", "piece": first, "wording": "", "same_subject": True, "link": ""}
                for claim in payload["claims"]
            }})
        if stage == "completeness_claim_conclusions":
            return json.dumps({"conclusions": {item["id"]: {"follows": True, "reason": ""} for item in payload["conclusions"]}})
        raise AssertionError(stage)


def _answer(claims):
    return " ".join(f"Record R-{index:03d} supports finding {index}." for index in range(1, claims + 1))


def _evidence(inputs, size):
    return {f"input_{index}": "x " * (size // 2) for index in range(1, inputs + 1)}


def _round(module, *, claims, inputs, size, added):
    """The calls of the held answer's check, then of the round's check."""
    evidence = _evidence(inputs, size)
    answer = _answer(claims)
    first = StandIn()
    _requirements, record = module.assess_claims(
        answer, instruction=INSTRUCTION, contract=CONTRACT, evidence=evidence, invoke=first,
    )
    after = dict(evidence)
    public = ()
    if added == "document":
        after["round_input"] = "y " * (size // 2)
    elif added == "web":
        after["round_input"] = "y " * (size // 2)
        public = ("round_input",)
    model = StandIn()
    module.assess_claims(
        answer, instruction=INSTRUCTION, contract=CONTRACT, evidence=after, invoke=model,
        saved=record, public=public,
        # A correction of the same step is given the items its check listed, before and after. A
        # round's step is a new step: before this change it was given none.
        items=record["items"] if added == "correction" else None,
    )
    return model.calls


def _summary(calls):
    stages = {}
    for stage, size in calls:
        entry = stages.setdefault(stage.replace("completeness_claim_", ""), {"calls": 0, "bytes": 0})
        entry["calls"] += 1
        entry["bytes"] += size
    return {"calls": len(calls), "bytes": sum(size for _stage, size in calls), "stages": stages}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--base", default="origin/Development")
    parser.add_argument("--seconds-per-call", type=float, default=26.0)
    args = parser.parse_args()
    old = _old_module(args.base)
    new = _load(os.path.join(ROOT, MODULE), "functions_claim_check_new")
    rows = []
    for added in ("document", "web", "correction"):
        for claims, inputs, size in ((25, 4, 20000), (100, 4, 20000), (100, 6, 60000)):
            before = _summary(_round(old, claims=claims, inputs=inputs, size=size, added=added))
            after = _summary(_round(new, claims=claims, inputs=inputs, size=size, added=added))
            rows.append({
                "round_adds": added, "claims": claims, "inputs": inputs, "input_bytes": size,
                "before": before, "after": after,
                "calls_saved": before["calls"] - after["calls"],
                "bytes_saved": before["bytes"] - after["bytes"],
                "seconds_saved_estimate": round((before["calls"] - after["calls"]) * args.seconds_per_call, 1),
            })
    print(json.dumps({"old_version": old.CLAIM_CHECK_VERSION, "new_version": new.CLAIM_CHECK_VERSION,
                      "seconds_per_call_assumed": args.seconds_per_call, "rows": rows}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
