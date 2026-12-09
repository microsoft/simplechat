# functions_agent_refusal_round.py
"""One more round for an agent that ended its turn on a correctable refusal (from 1.0.102).

In run 19 (AGT-02) an agent called Yamcs ``get_parameter_values`` with a parameter named in
words. The plugin refused the call for its argument (``functions_argument_refusal``) and gave
the instance's qualified names, and the agent answered without calling again. The refused
call had done nothing, so the answer rested on no reading.

When the results of the model's last round of calls in an agent's turn include such a refusal,
and the model then replies without another call, the reply is given back to it once with the
typed finding ``argument_refusal_not_acted_on``. The finding names each refused call, with its
arguments as made, and the correction the function gave: its code, the argument and what is
valid. The agent continues the same thread, nothing is run again, and the person is never shown
the held reply. Written again, the reply stands. If the agent ends the round without writing,
the reply it wrote before the correction is delivered (from 1.0.150): a reply that went back to
its agent is never lost.

The round is given once per agent turn. It is recorded in the ledger of the turn the
invocation runs in, logged with codes and counts only, and kept as a record the chat turn
stores in its message metadata (``AgentExecution.last_run_metadata``). The continuation loop
(``functions_action_credential_continuation``) drives it for the chat agent, for agents an
orchestration ``agent_invoke`` step runs, and for delegated agents.
"""

from contextlib import contextmanager
from contextvars import ContextVar
import json

from semantic_kernel.contents import FunctionCallContent, FunctionResultContent
from semantic_kernel.contents.utils.author_role import AuthorRole
from semantic_kernel.filters import FilterTypes

from agent_execution_context import current_agent_execution
from functions_appinsights import log_event, workflow_log_context
from functions_argument_refusal import read_argument_refusal, refusal_correction
from functions_orchestration_correction import finding_identity
from functions_orchestration_turn_ledger import FINDING_ASKED_AGAIN, current_ledger


ARGUMENT_REFUSAL_NOT_ACTED_ON_CODE = "argument_refusal_not_acted_on"
ARGUMENT_REFUSAL_ROUND_RULE = "once_per_agent_turn"
# The key of the record a chat turn keeps in its message metadata.
ARGUMENT_REFUSAL_ROUND_METADATA_KEY = "argument_refusal_round"
# How the extra round ended: the agent called again, or answered and its answer stands.
ROUND_CALLED_AGAIN = "called_again"
ROUND_ANSWER_STANDS = "answer_stands"
# The agent ended the extra round with no text: the reply it wrote before the correction was
# delivered (from 1.0.150).
ROUND_EARLIER_REPLY_DELIVERED = "earlier_reply_delivered"
# The turn stopped in the round, for a question, a failure or a cancelled stream.
ROUND_NOT_COMPLETED = "not_completed"

_round = ContextVar("agent_argument_refusal_round", default=None)
# Where the running chat turn keeps the record of its round; None where nothing keeps it.
_records = ContextVar("agent_argument_refusal_round_records", default=None)


class RefusalRound:
    """The model's last round of calls in one agent turn, and the extra round if it was given."""

    def __init__(self):
        self.request_index = None
        # One entry per call of the model's last request: (call, refusal or None).
        self.batch = []
        # Whether the model replied after the last request's results.
        self.replied = False
        self.given = False
        self.record = None
        self.calls_after_note = 0
        # Whether the extra round ended with no text, so the earlier reply was delivered.
        self.earlier_reply_delivered = False

    def note_result(self, request_index, call, refusal):
        if request_index != self.request_index:
            self.request_index = request_index
            self.batch = []
        self.batch.append((call, refusal))
        self.replied = False
        if self.given:
            self.calls_after_note += 1

    def note_reply(self, item):
        """Note one reply item: the model's own message, not a call or a call's result."""
        role = getattr(item, "role", None)
        items = getattr(item, "items", None) or []
        if role == AuthorRole.ASSISTANT and not any(
            isinstance(part, (FunctionCallContent, FunctionResultContent)) for part in items
        ):
            self.replied = True

    def refused_calls(self):
        return [(call, refusal) for call, refusal in self.batch if refusal is not None]

    def due(self):
        """Whether the model's reply after a refused call goes back to it with the correction."""
        return not self.given and self.replied and bool(self.refused_calls())

    def give(self):
        """The finding given in place of the reply, as JSON, recorded once; ``None`` if not due."""
        if not self.due():
            return None
        refused = self.refused_calls()
        finding = {
            "error_code": ARGUMENT_REFUSAL_NOT_ACTED_ON_CODE,
            "refused_calls": [
                {
                    "function": call["function"],
                    "arguments": call["arguments"],
                    "correction": refusal_correction(refusal),
                }
                for call, refusal in refused
            ],
            "refused_call_performed_nothing": True,
            "call_admitted_with_corrected_arguments": True,
            "reply_delivered": False,
            "reply_stands_if_written_again": True,
        }
        self.given = True
        self.request_index = None
        self.batch = []
        self.replied = False
        self.record = {
            "code": ARGUMENT_REFUSAL_NOT_ACTED_ON_CODE,
            "rule": ARGUMENT_REFUSAL_ROUND_RULE,
            "refused_calls": [
                {
                    "plugin_name": call["plugin_name"], "function_name": call["function_name"],
                    "refusal_code": refusal["code"], "argument": refusal["argument"],
                }
                for call, refusal in refused
            ],
        }
        ledger, place = current_ledger()
        ledger.append(
            "step", "agent", "finding", identity=finding_identity(finding),
            code=ARGUMENT_REFUSAL_NOT_ACTED_ON_CODE, rule=ARGUMENT_REFUSAL_ROUND_RULE,
            outcome=FINDING_ASKED_AGAIN, count=len(refused), **place,
        )
        log_event(
            "[AGENT_REFUSAL] An agent's reply after a refused call was returned to it with the correction.",
            extra=_round_log_fields(self.record, stage="agent_reply"),
        )
        return json.dumps({"finding": finding}, ensure_ascii=True, default=str)

    def note_earlier_reply_delivered(self):
        """The agent's end after the correction had no text: its earlier reply was delivered."""
        self.earlier_reply_delivered = True

    def restore(self, findings):
        """A continued turn whose restored thread already holds the finding is not given it again."""
        if ARGUMENT_REFUSAL_NOT_ACTED_ON_CODE in (findings or ()):
            self.given = True

    def finish(self, completed):
        """Record how the extra round ended, once, if it was given in this invocation."""
        if self.record is None or "outcome" in self.record:
            return
        refused_again = bool(self.refused_calls())
        self.record.update({
            "calls_after_note": self.calls_after_note,
            "ended_on_refusal": refused_again,
            "outcome": (
                ROUND_NOT_COMPLETED if not completed
                else ROUND_EARLIER_REPLY_DELIVERED if self.earlier_reply_delivered
                else ROUND_CALLED_AGAIN if self.calls_after_note else ROUND_ANSWER_STANDS
            ),
        })
        log_event(
            "[AGENT_REFUSAL] The round given after a refused call ended.",
            extra=_round_log_fields(self.record, stage="agent_reply_round"),
        )


def _round_log_fields(record, *, stage):
    """Codes, counts and flags only: never a plugin's or a function's name, nor an argument value."""
    identity = getattr(current_agent_execution(), "identity", None)
    fields = {
        **workflow_log_context(conversation_id=getattr(identity, "conversation_id", None)),
        "stage": stage,
        "finding_code": record["code"],
        "finding_rule": record["rule"],
        "refused_call_count": len(record["refused_calls"]),
        "refusal_codes": sorted({call["refusal_code"] for call in record["refused_calls"]}),
        "refused_arguments": sorted({call["argument"] for call in record["refused_calls"]}),
    }
    if "outcome" in record:
        fields.update({
            "round_outcome": record["outcome"],
            "calls_after_note": record["calls_after_note"],
            "ended_on_refusal": record["ended_on_refusal"],
        })
    return fields


def _call_arguments(call):
    arguments = getattr(call, "arguments", None)
    if isinstance(arguments, str):
        try:
            return json.loads(arguments)
        except (TypeError, ValueError):
            return arguments
    return dict(arguments) if arguments is not None else {}


async def _refusal_boundary(context, next):
    await next(context)
    state = _round.get()
    if state is None:
        return
    call = context.function_call_content
    result = context.function_result
    plugin_name = str(getattr(call, "plugin_name", "") or "")
    function_name = str(getattr(call, "function_name", "") or "")
    state.note_result(
        getattr(context, "request_sequence_index", None),
        {
            "plugin_name": plugin_name, "function_name": function_name,
            # The name the model calls the function by.
            "function": f"{plugin_name}-{function_name}" if plugin_name else function_name,
            "arguments": _call_arguments(call),
        },
        read_argument_refusal(result.value if result is not None else None),
    )


def install_refusal_filter(kernel):
    if kernel is None or not hasattr(kernel, "add_filter"):
        return
    filters = getattr(kernel, "auto_function_invocation_filters", None) or []
    if not any(existing is _refusal_boundary for _identity, existing in filters):
        kernel.add_filter(FilterTypes.AUTO_FUNCTION_INVOCATION, _refusal_boundary)


def _reset(variable, token):
    try:
        variable.reset(token)
    except ValueError:
        # A stream closed from another context: that context is discarded with the stream.
        pass


@contextmanager
def refusal_round(agent):
    """Track one agent turn's calls; the round's record goes where the chat turn keeps it.

    An agent invoked inside this turn, by a delegated call, tracks its own turn and keeps no
    record here: the chat turn's metadata describes the agent it was sent to.
    """
    install_refusal_filter(getattr(agent, "kernel", None))
    state = RefusalRound()
    sink = _records.get()
    round_token = _round.set(state)
    records_token = _records.set(None)
    completed = False
    try:
        yield state
        completed = True
    finally:
        _reset(_records, records_token)
        _reset(_round, round_token)
        state.finish(completed)
        if sink is not None and state.record is not None:
            sink.append(state.record)


@contextmanager
def refusal_round_records(records):
    """Keep the record of the round given in the agent turn run inside, in ``records``."""
    token = _records.set(records)
    try:
        yield records
    finally:
        _records.reset(token)


def refusal_round_metadata(records):
    """The message metadata of a chat agent's turn: its round's record, when one was given."""
    return {ARGUMENT_REFUSAL_ROUND_METADATA_KEY: dict(records[-1])} if records else {}
