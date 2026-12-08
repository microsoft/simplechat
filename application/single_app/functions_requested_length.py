# functions_requested_length.py
"""The length a classic chat request asks for, as a typed fact, and one revision to reach it.

In runs 17 to 20 the classic chat case that asks for "about 1,000 words" got 1,141, 1,251,
1,171, 1,204 and then 1,388 words. Nothing told the reply model the target as a fact, and
nothing counted the reply.

From 1.0.114:

* One strict-schema model call reads the request and returns ``{unit, value, bound}`` for the
  length the user set for the whole reply, or nothing. Classic chat has no request-understanding
  call that runs on every turn (the request-intent check only runs when a file export or a
  background run is nominated), so this is a new call: it starts in the background as soon as the
  model client is ready, and is collected just before the reply model is called.
* The reply model is told the target and the range the server will accept.
* The server counts the reply deterministically. When the count is outside the range, one
  revision pass is given the reply, the count, the target and the range, and returns the
  revised reply. The server counts again and keeps whichever version is nearer the range.
* A request that sets no length is left exactly as before.

Nothing here reads the reply's wording to decide anything; the only reading of model text is the
count.
"""

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor

from functions_appinsights import log_event

REQUESTED_LENGTH_CONTRACT_VERSION = "requested-length-v1"

UNIT_WORDS = "words"
UNIT_CHARACTERS = "characters"
REQUESTED_LENGTH_UNITS = (UNIT_WORDS, UNIT_CHARACTERS)

BOUND_ABOUT = "about"
BOUND_AT_MOST = "at_most"
BOUND_AT_LEAST = "at_least"
REQUESTED_LENGTH_BOUNDS = (BOUND_ABOUT, BOUND_AT_MOST, BOUND_AT_LEAST)

# "About N" accepts N +/- 20%.
REQUESTED_LENGTH_TOLERANCE = 0.20
REQUESTED_LENGTH_READ_TOKENS = 200
REQUESTED_LENGTH_READ_TIMEOUT_SECONDS = 12.0
REQUESTED_LENGTH_USER_MESSAGE_MAX_CHARS = 12000
REQUESTED_LENGTH_REQUEST_FOR_REVISION_MAX_CHARS = 4000
REQUESTED_LENGTH_MAX_VALUE = 50000
# Output room for the revision: tokens per counted unit, with a floor for reasoning models.
REQUESTED_LENGTH_REVISION_TOKENS_PER_WORD = 3
REQUESTED_LENGTH_REVISION_TOKENS_PER_CHARACTER = 1
REQUESTED_LENGTH_REVISION_MIN_TOKENS = 4000
REQUESTED_LENGTH_REVISION_TIMEOUT_SECONDS = 90.0

STATUS_IN_RANGE = "in_range"
STATUS_REVISED = "revised"
STATUS_REVISION_OUT_OF_RANGE = "revision_out_of_range"
STATUS_REVISION_FAILED = "revision_failed"

REQUESTED_LENGTH_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["length_requested", "unit", "value", "bound"],
    "properties": {
        "length_requested": {"type": "boolean"},
        "unit": {"type": "string", "enum": [UNIT_WORDS, UNIT_CHARACTERS, "other"]},
        "value": {"type": "integer"},
        "bound": {"type": "string", "enum": list(REQUESTED_LENGTH_BOUNDS)},
    },
}

REQUESTED_LENGTH_READ_INSTRUCTIONS = (
    "You read one chat request and report the length the user asks the reply to be. "
    "Set length_requested to true only when the request sets the length of the whole reply it "
    "asks for, as a number of words or characters (a number written in words counts). A number "
    "that describes something else, such as the length of a source, a part of the reply, or a "
    "count of items, is not a reply length. When the reply length is given in another unit, such "
    "as pages, paragraphs, sentences or minutes, set length_requested to true and unit to other. "
    "Set value to the number (the middle of a range), and bound to about for an approximate or "
    "exact length, at_most for a limit, and at_least for a minimum. When no reply length is set, "
    "set length_requested to false, unit to other, value to 0 and bound to about."
)

REQUESTED_LENGTH_REVISION_INSTRUCTIONS = (
    "You revise a chat reply so its length is inside the range the user asked for. The server "
    "counted the reply and gives you the count, the target and the accepted range. Keep the "
    "reply's meaning, facts, order, headings, markdown, links, code blocks and citation markers; "
    "cut or expand prose to reach the target. Do not mention the revision or the count. Return "
    "only the revised reply."
)

_executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="requested-length")


def _format_number(value):
    return f"{int(value):,}"


def accepted_range(requested_length):
    """The inclusive ``(low, high)`` count the server accepts; ``high`` is None when unbounded."""
    value = int(requested_length["value"])
    bound = requested_length["bound"]
    if bound == BOUND_AT_MOST:
        return 0, value
    if bound == BOUND_AT_LEAST:
        return value, None
    low = int(value * (1 - REQUESTED_LENGTH_TOLERANCE))
    high = int(round(value * (1 + REQUESTED_LENGTH_TOLERANCE)))
    return low, high


def revision_target(requested_length):
    """The count the revision aims for: inside the range with some margin from its edges."""
    value = int(requested_length["value"])
    bound = requested_length["bound"]
    if bound == BOUND_AT_MOST:
        return max(1, int(value * 0.9))
    if bound == BOUND_AT_LEAST:
        return int(round(value * 1.1))
    return value


def _prose_lines(text):
    """The reply's lines outside fenced code blocks (charts, diagrams and code are not prose)."""
    in_fence = False
    fence_marker = ""
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if not in_fence and (stripped.startswith("```") or stripped.startswith("~~~")):
            in_fence, fence_marker = True, stripped[:3]
            continue
        if in_fence:
            if stripped.startswith(fence_marker):
                in_fence = False
            continue
        yield line


def count_reply_units(text, unit):
    """Count a reply deterministically.

    Words are whitespace-separated tokens holding at least one letter or digit, so markdown
    marks such as ``#``, ``-``, ``|`` and ``**`` alone are not words. Characters are the prose
    characters with runs of whitespace counted as one. Fenced code blocks are left out of both.
    """
    lines = list(_prose_lines(text))
    if unit == UNIT_CHARACTERS:
        return len(" ".join(" ".join(lines).split()))
    return sum(
        1
        for line in lines
        for token in line.split()
        if any(character.isalnum() for character in token)
    )


def count_in_range(count, requested_length):
    low, high = accepted_range(requested_length)
    return count >= low and (high is None or count <= high)


def _distance_from_range(count, requested_length):
    low, high = accepted_range(requested_length)
    if count < low:
        return low - count
    if high is not None and count > high:
        return count - high
    return 0


def normalize_requested_length(reply):
    """The typed requested length from the model's structured answer, or None."""
    if not isinstance(reply, dict) or reply.get("length_requested") is not True:
        return None
    unit = reply.get("unit")
    bound = reply.get("bound")
    value = reply.get("value")
    if unit not in REQUESTED_LENGTH_UNITS or bound not in REQUESTED_LENGTH_BOUNDS:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= REQUESTED_LENGTH_MAX_VALUE:
        return None
    return {
        "contract_version": REQUESTED_LENGTH_CONTRACT_VERSION,
        "unit": unit,
        "value": value,
        "bound": bound,
    }


def read_requested_length(create_completion, model, user_message):
    """Ask once for the reply length the request sets; the typed length, or None.

    None means the request sets no length in a unit the server can count, or that the call
    failed, which is logged. Either way the turn goes on as it did before 1.0.114.
    """
    message = str(user_message or "").strip()
    if not callable(create_completion) or not model or not message:
        return None
    started = time.monotonic()
    try:
        response = create_completion(
            model=model,
            messages=[
                {"role": "system", "content": REQUESTED_LENGTH_READ_INSTRUCTIONS},
                {"role": "user", "content": message[:REQUESTED_LENGTH_USER_MESSAGE_MAX_CHARS]},
            ],
            response_format={"type": "json_schema", "json_schema": {
                "name": "requested_length", "strict": True, "schema": REQUESTED_LENGTH_SCHEMA,
            }},
            max_completion_tokens=REQUESTED_LENGTH_READ_TOKENS,
        )
        reply = json.loads(response.choices[0].message.content or "")
    except Exception as error:
        log_event(
            "[REQUESTED_LENGTH] The requested reply length could not be read.",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        return None
    requested_length = normalize_requested_length(reply)
    log_event(
        "[REQUESTED_LENGTH] Read the requested reply length.",
        extra={
            "length_requested": bool(isinstance(reply, dict) and reply.get("length_requested") is True),
            "unit": (reply or {}).get("unit") if isinstance(reply, dict) else None,
            "countable": requested_length is not None,
            "value": requested_length["value"] if requested_length else None,
            "bound": requested_length["bound"] if requested_length else None,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        },
        level=logging.INFO,
    )
    return requested_length


class RequestedLengthRead:
    """A requested-length read started in the background; ``result()`` collects it once."""

    def __init__(self, future=None, timeout_seconds=REQUESTED_LENGTH_READ_TIMEOUT_SECONDS):
        self._future = future
        self._timeout_seconds = timeout_seconds
        self._collected = False
        self._value = None

    def result(self):
        if self._collected:
            return self._value
        self._collected = True
        if self._future is None:
            return None
        try:
            self._value = self._future.result(timeout=self._timeout_seconds)
        except Exception as error:
            log_event(
                "[REQUESTED_LENGTH] The requested reply length was not ready in time.",
                extra={"error_type": type(error).__name__},
                level=logging.WARNING,
            )
            self._value = None
        return self._value


def start_requested_length_read(create_completion, model, user_message):
    """Start reading the requested length now, so it costs no wait when the reply is written."""
    if not callable(create_completion) or not model or not str(user_message or "").strip():
        return RequestedLengthRead()
    future = _executor.submit(read_requested_length, create_completion, model, user_message)
    return RequestedLengthRead(future)


def build_requested_length_system_message(requested_length):
    """The fact the reply model is given: the target and the range the server accepts."""
    if not requested_length:
        return None
    unit = requested_length["unit"]
    value = _format_number(requested_length["value"])
    low, high = accepted_range(requested_length)
    if requested_length["bound"] == BOUND_AT_MOST:
        target_text = f"at most {value} {unit}"
        range_text = f"no more than {value} {unit}"
    elif requested_length["bound"] == BOUND_AT_LEAST:
        target_text = f"at least {value} {unit}"
        range_text = f"at least {value} {unit}"
    else:
        target_text = f"about {value} {unit}"
        range_text = f"between {_format_number(low)} and {_format_number(high)} {unit}"
    return {
        "role": "system",
        "content": (
            f"Requested reply length: {target_text}. Write the whole reply to that length. The "
            f"server counts the {unit} of the reply, leaving out code blocks, and accepts "
            f"{range_text}; a reply outside that range is revised before it is shown."
        ),
    }


def _revision_max_tokens(requested_length):
    per_unit = (
        REQUESTED_LENGTH_REVISION_TOKENS_PER_CHARACTER
        if requested_length["unit"] == UNIT_CHARACTERS
        else REQUESTED_LENGTH_REVISION_TOKENS_PER_WORD
    )
    return max(REQUESTED_LENGTH_REVISION_MIN_TOKENS, int(requested_length["value"]) * per_unit * 2)


def _usage_summary(response):
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    return {
        "prompt_tokens": getattr(usage, "prompt_tokens", None),
        "completion_tokens": getattr(usage, "completion_tokens", None),
        "total_tokens": getattr(usage, "total_tokens", None),
        "request_count": 1,
    }


def fit_reply_to_requested_length(reply_text, requested_length, *, create_completion, model, user_message):
    """Count the reply and, when it is outside the range, revise it once.

    Returns ``(text, record, token_usage)``. ``record`` is None when no length was requested,
    and is otherwise stored on the message as ``metadata.requested_length``. ``text`` is the
    reply to keep: the original when it is in range, or the version nearer the range.
    """
    if not requested_length or not str(reply_text or "").strip():
        return reply_text, None, None
    unit = requested_length["unit"]
    low, high = accepted_range(requested_length)
    original_count = count_reply_units(reply_text, unit)
    record = {
        "contract_version": REQUESTED_LENGTH_CONTRACT_VERSION,
        "unit": unit,
        "value": requested_length["value"],
        "bound": requested_length["bound"],
        "accepted_range": [low, high],
        "original_count": original_count,
        "final_count": original_count,
        "revised": False,
        "status": STATUS_IN_RANGE,
    }
    if count_in_range(original_count, requested_length):
        return reply_text, record, None

    target = revision_target(requested_length)
    payload = {
        "request": str(user_message or "")[:REQUESTED_LENGTH_REQUEST_FOR_REVISION_MAX_CHARS],
        "unit": unit,
        "counted": original_count,
        "target": target,
        "accepted_range": {"low": low, "high": high},
        "reply": reply_text,
    }
    started = time.monotonic()
    revised_text = ""
    token_usage = None
    try:
        if not callable(create_completion) or not model:
            raise RuntimeError("no model is available for the revision")
        response = create_completion(
            model=model,
            messages=[
                {"role": "system", "content": REQUESTED_LENGTH_REVISION_INSTRUCTIONS},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            max_completion_tokens=_revision_max_tokens(requested_length),
        )
        token_usage = _usage_summary(response)
        revised_text = str(response.choices[0].message.content or "").strip()
    except Exception as error:
        record["status"] = STATUS_REVISION_FAILED
        log_event(
            "[REQUESTED_LENGTH] The reply could not be revised to the requested length.",
            extra={"error_type": type(error).__name__, "unit": unit, "value": requested_length["value"],
                   "original_count": original_count},
            level=logging.WARNING,
        )
        return reply_text, record, token_usage

    revised_count = count_reply_units(revised_text, unit) if revised_text else 0
    record["revised_count"] = revised_count
    keep_revision = bool(revised_text) and (
        _distance_from_range(revised_count, requested_length)
        < _distance_from_range(original_count, requested_length)
    )
    if keep_revision:
        record.update({"revised": True, "final_count": revised_count})
        record["status"] = (
            STATUS_REVISED if count_in_range(revised_count, requested_length) else STATUS_REVISION_OUT_OF_RANGE
        )
    else:
        record["status"] = STATUS_REVISION_OUT_OF_RANGE
    log_event(
        "[REQUESTED_LENGTH] Revised a reply outside the requested length.",
        extra={
            "unit": unit,
            "value": requested_length["value"],
            "bound": requested_length["bound"],
            "original_count": original_count,
            "revised_count": revised_count,
            "kept_revision": keep_revision,
            "status": record["status"],
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        },
        level=logging.INFO,
    )
    return (revised_text if keep_revision else reply_text), record, token_usage
