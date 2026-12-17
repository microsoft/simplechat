# claim_check_stand_in.py
"""A stand-in model for the calls of the claim check, for tests about something else.

Version: 1.0.201
Implemented in: 1.0.201

From 1.0.201 every answer check is made claim by claim (``functions_claim_check``). A test
whose model stands in for a step, a planner or a correction, and that needs the answer check
to pass, gives the check's calls to ``claim_check_reply``: it returns the reply for a claim
check stage, or None for any other stage, which the test's own model answers.

The replies follow the response format each call is given, so they hold for any answer:

- items: one item for the person's request, naming every part of it, and one for each of the
  step's deliverables;
- labels: every part a statement from the sources that addresses every item, and a placed
  chart or image ``placed``;
- evidence: every claim ``supports`` by the first piece (``verdict`` and ``piece`` change it);
- conclusions: every conclusion follows.
"""

import json
import re

CLAIM_STAGES = frozenset((
    "completeness_claim_items", "completeness_claim_labels",
    "completeness_claim_evidence", "completeness_claim_conclusions",
))

_REQUEST_PART = re.compile(r"⟦(r\d+)⟧")
# The response format each claim check call is given names its stage.
_FORMAT_STAGES = {
    "requested_items": "completeness_claim_items",
    "answer_part_labels": "completeness_claim_labels",
    "claim_verdicts": "completeness_claim_evidence",
    "claim_conclusions": "completeness_claim_conclusions",
}


def claim_stage(response_format):
    """The claim check stage a model call is, from its response format, or None."""
    if not isinstance(response_format, dict):
        return None
    return _FORMAT_STAGES.get((response_format.get("json_schema") or {}).get("name"))


def policy_stage(messages):
    """The claim check stage a model call is, from the policy one of its messages opens with."""
    import functions_claim_check as claims

    policies = (
        (claims.ITEMS_POLICY, "completeness_claim_items"), (claims.LABEL_POLICY, "completeness_claim_labels"),
        (claims.ASK_POLICY, "completeness_claim_evidence"), (claims.FOLLOWS_POLICY, "completeness_claim_conclusions"),
    )
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            for policy, stage in policies:
                if content.startswith(policy):
                    return stage
    return None


def _call_format(kwargs):
    # Composition names the stage and carries the format in the call's metadata.
    metadata = kwargs.get("metadata") if isinstance(kwargs.get("metadata"), dict) else {}
    return kwargs.get("response_format") or metadata.get("response_format")


def call_stage(kwargs):
    """The claim check stage a chat completion call (its keyword arguments) is, or None."""
    stage = kwargs.get("stage") if kwargs.get("stage") in CLAIM_STAGES else claim_stage(_call_format(kwargs))
    # A model without structured output is given the call's policy alone.
    return stage or policy_stage(kwargs.get("messages") or ())


def reply_to_completion(kwargs, *, verdict="supports", gaps=None):
    """The reply to a chat completion call (its keyword arguments) when it is a claim check
    call, or None. For a stand-in client that sees no stage."""
    stage = call_stage(kwargs)
    if stage is None:
        return None
    return claim_check_reply(stage, kwargs["messages"], _call_format(kwargs), verdict=verdict, gaps=gaps)


def _schema(response_format):
    if not isinstance(response_format, dict):
        return {}
    return (response_format.get("json_schema") or {}).get("schema") or {}


def _unit_texts(answer):
    """Each part's text by its id, read from the numbered answer the labels call is given."""
    texts = {}
    for piece in (answer or "").split("\u27e6")[1:]:
        unit_id, _, rest = piece.partition("\u27e7")
        texts[unit_id] = rest.split("\n")[0].strip()
    return texts


def claim_check_reply(stage, messages, response_format=None, *, verdict="supports", piece=None, gaps=None):
    """The reply to one claim check call, or None when ``stage`` is not one.

    ``verdict`` is every claim's verdict, or a function of the claim (its ``id``, ``kind`` and
    ``text``) that returns it. ``gaps`` maps the text of an answer part to what would fill the gap it states:
    ``information_missing``, ``person_only`` or ``deliverable_missing``. That part is labelled an
    absence claim that addresses every item, and no piece is found to hold what it says is
    missing; a ``person_only`` part is named as one only the person can supply, and for a
    ``deliverable_missing`` part the request's item is provided only by the deliverables other
    than the answer.
    """
    gaps = dict(gaps or {})
    if stage not in CLAIM_STAGES:
        return None
    payload = json.loads(messages[-1]["content"])
    schema = _schema(response_format)
    if stage == "completeness_claim_items":
        fields = (((schema.get("properties") or {}).get("items") or {}).get("items") or {}).get("properties")
        extra = {name: [] for name in ("deliverables", "delivered") if fields is None or name in fields}
        items = []
        parts = _REQUEST_PART.findall(payload.get("request") or "")
        if parts:
            item = {"what": "What the person asked for", "request_parts": parts, **extra}
            if "deliverables" in extra and "deliverable_missing" in gaps.values():
                named = (((fields or {}).get("deliverables") or {}).get("items") or {}).get("enum") or []
                item["deliverables"] = [value for value in named if value != "answer"]
            items.append(item)
        if fields is None or "only_when" in fields:
            extra["only_when"] = ""
            items = [{**item, "only_when": ""} for item in items]
        for entry in payload.get("this_step_delivers") or ():
            items.append({
                "what": entry.get("description") or entry["id"], "request_parts": [],
                **extra, **({"deliverables": [entry["id"]]} if "deliverables" in extra else {}),
            })
        return json.dumps({"items": items})
    if stage == "completeness_claim_labels":
        units = ((schema.get("properties") or {}).get("labels") or {}).get("properties") or {}
        definitions = schema.get("$defs") or {}
        address = (
            ((definitions.get("label") or {}).get("properties") or {}).get("addresses") or {}
        ).get("items", {}).get("enum") or [item["id"] for item in payload.get("items") or ()]
        texts = _unit_texts(payload.get("answer"))
        labels, person_only = {}, []
        for unit_id in payload["label"]:
            placed = (units.get(unit_id) or {}).get("$ref") == "#/$defs/placed"
            gap = gaps.get(texts.get(unit_id))
            labels[unit_id] = {
                "role": "placed" if placed else "absence" if gap else "source",
                "addresses": [] if placed else list(address), "rests_on": [],
            }
            if gap == "person_only":
                person_only.append(unit_id)
        called = {"not_called_for": []} if "not_called_for" in (schema.get("properties") or {}) else {}
        return json.dumps({"labels": labels, "person_only": person_only, **called})
    if stage == "completeness_claim_evidence":
        fields = (((schema.get("$defs") or {}).get("verdict") or {}).get("properties")) or {}
        named = [value for value in (fields.get("piece") or {}).get("enum") or () if value]
        if not fields:
            named = list(payload.get("evidence") or {})
        chosen = piece or (named[0] if named else "")
        verdicts = {}
        for claim in payload["claims"]:
            # ``verdict`` may decide each claim: a function of the claim the call asks about.
            given = (verdict(claim) if callable(verdict) else verdict) if chosen else "silent"
            # What an absence claim says is missing is found in no piece.
            said = "silent" if claim.get("kind") == "absence" else given
            entry = {"verdict": said, "piece": chosen if said != "silent" else "", "wording": ""}
            if "same_subject" in fields:
                entry.update(same_subject=True, link="")
            if "awaits" in fields:
                entry["awaits"] = ""
            verdicts[claim["id"]] = entry
        return json.dumps({"verdicts": verdicts})
    return json.dumps({"conclusions": {
        item["id"]: {"follows": True, "reason": ""} for item in payload["conclusions"]
    }})
