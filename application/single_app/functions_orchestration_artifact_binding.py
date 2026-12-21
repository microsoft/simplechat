# functions_orchestration_artifact_binding.py
"""The retained orchestration output's source binding: its kind, its key prefix and its shape check.

Generated-file source dispatch reads these without loading the output service, so they sit below
both. The output service builds and authorizes bindings with them.
"""

import re
from copy import deepcopy

from functions_orchestration_output_store import (
    MAX_AUTOMATIC_ATTEMPTS,
    MAX_MANUAL_ATTEMPTS,
    OutputUnavailableError,
    safe_identity,
)
from functions_orchestration_result_contracts import ProducerIdentity


ORCHESTRATION_ARTIFACT_KIND = "orchestration_retained_output"
ORCHESTRATION_ARTIFACT_VERSION = 1
ORCHESTRATION_ARTIFACT_KEY_PREFIX = "orchestration-output:v1:"
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_OUTPUT_ID = re.compile(r"orender_[a-f0-9]{64}\Z")
_SOURCE_FIELDS = frozenset({
    "version", "kind", "producer", "output_id", "intent_id", "attempt_number",
    "source_digest", "spec_digest",
})


def is_orchestration_artifact_source(value):
    return type(value) is dict and value.get("kind") == ORCHESTRATION_ARTIFACT_KIND


def validate_orchestration_artifact_binding(value):
    if (
        type(value) is not dict or set(value) != _SOURCE_FIELDS
        or type(value["version"]) is not int or value["version"] != ORCHESTRATION_ARTIFACT_VERSION
        or value["kind"] != ORCHESTRATION_ARTIFACT_KIND
        or type(value["output_id"]) is not str or _OUTPUT_ID.fullmatch(value["output_id"]) is None
        or type(value["attempt_number"]) is not int
        or not 1 <= value["attempt_number"] <= MAX_AUTOMATIC_ATTEMPTS + MAX_MANUAL_ATTEMPTS
        or any(type(value[name]) is not str or _DIGEST.fullmatch(value[name]) is None for name in (
            "intent_id", "source_digest", "spec_digest",
        ))
    ):
        raise OutputUnavailableError("output_binding_invalid")
    try:
        producer = ProducerIdentity.from_dict(value["producer"])
        for field in ("user_id", "conversation_id", "run_id", "step_id"):
            safe_identity(getattr(producer, field))
    except ValueError as exc:
        raise OutputUnavailableError("output_binding_invalid") from exc
    if producer.capability_id != "render_file":
        raise OutputUnavailableError("output_binding_invalid")
    return deepcopy(value)
