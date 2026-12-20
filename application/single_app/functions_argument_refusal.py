# functions_argument_refusal.py
"""The correctable refusal: an action function's answer to a call it refused for its arguments.

A function that refuses a call because of its arguments has done nothing, and the caller can
make the call again with corrected arguments. From 1.0.102 every action plugin that refuses a
call for its arguments answers in this one shape, built by ``argument_refusal``:

- ``success``: ``False``
- ``error``: what was refused and why, in words
- ``error_type``: ``invalid_argument`` (``ARGUMENT_REFUSED``)
- ``code``: the plugin's own code for the check that refused the call, a lowercase token
- ``argument``: the name of the argument the check refused, a lowercase token
- what is valid, in the fields of ``VALID_FIELDS``, each from the action's own facts (its
  configuration, its own checks or a read it already makes): never a guess or a near match
- any other fact the plugin already holds about the refusal, such as the refused names

In run 19 (AGT-02) a Yamcs agent was refused a parameter named in words, was given the
instance's qualified names, and answered without calling again. Yamcs was the only action
with a typed correctable refusal; the others answered ``error_type: validation`` or no type at
all. The agent runtime reads this shape with ``read_argument_refusal``
(``functions_agent_refusal_round``), and an orchestration action step records it as a finding
the action's model may act on (``functions_orchestration_actions``).
"""

import json
import re

from functions_call_outcomes import failed_result


ARGUMENT_REFUSED = "invalid_argument"

# The fields a refusal says what is valid with, and the type each holds.
VALID_FIELDS = {
    # The values the argument may take, such as the statements a read-only query may start with.
    "allowed_values": list,
    # The names the action addresses things by, such as a Yamcs instance's parameter names.
    "qualified_names": list,
    # The form the argument must take, such as catalog.schema.table of simple identifiers.
    "expected_format": str,
    # The JSON schema the arguments must satisfy, as the action's tool declares it.
    "input_schema": dict,
}

_TOKEN = re.compile(r"[a-z][a-z0-9_]{0,79}")
# Fields the shape owns; a fact of the plugin's own may not replace them.
_SHAPE_FIELDS = frozenset({"success", "error", "error_type", "code", "argument", "outcome"})


def argument_refusal(message, *, code, argument, **facts):
    """The answer to a call refused for its arguments, in the shared shape.

    ``code`` and ``argument`` are lowercase tokens. ``facts`` holds what is valid, in the
    fields of ``VALID_FIELDS``, and any other fact the plugin already holds about the refusal.
    A malformed refusal is a fault in the plugin, so it raises rather than answer the model in
    another shape.
    """
    if not isinstance(message, str) or not message.strip():
        raise ValueError("An argument refusal states what was refused.")
    for name, value in (("code", code), ("argument", argument)):
        if not isinstance(value, str) or not _TOKEN.fullmatch(value):
            raise ValueError(f"An argument refusal's {name} is a lowercase token.")
    overlap = _SHAPE_FIELDS.intersection(facts)
    if overlap:
        raise ValueError(f"An argument refusal's own fields cannot be given as facts: {sorted(overlap)}.")
    for name, kind in VALID_FIELDS.items():
        if name in facts and not isinstance(facts[name], kind):
            raise ValueError(f"An argument refusal's {name} is a {kind.__name__}.")
    # A refused call failed and did nothing (typed for every route from 1.0.XXX).
    return failed_result({
        "success": False,
        "error": message,
        "error_type": ARGUMENT_REFUSED,
        "code": code,
        "argument": argument,
        **facts,
    })


def read_argument_refusal(value):
    """The argument refusal a function's result holds, or ``None``.

    ``value`` is what the function returned: the refusal itself, or the same object as JSON
    text. Only the shared shape is read: ``success`` false, ``error_type`` ``invalid_argument``
    and a token ``code`` and ``argument``. Any other result, a failed call of another kind
    included, is not a refusal of its arguments.
    """
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    if not isinstance(value, dict):
        return None
    if value.get("success") is not False or value.get("error_type") != ARGUMENT_REFUSED:
        return None
    code, argument = value.get("code"), value.get("argument")
    if not (isinstance(code, str) and _TOKEN.fullmatch(code)):
        return None
    if not (isinstance(argument, str) and _TOKEN.fullmatch(argument)):
        return None
    return value


def refusal_correction(refusal):
    """What a refusal told its caller: the code, the argument, why, and what is valid.

    The refusal's own facts, as the plugin gave them, without the fields that only say it is a
    refusal (``outcome``, from 1.0.XXX, says the call failed).
    """
    return {key: value for key, value in refusal.items() if key not in ("success", "error_type", "outcome")}
