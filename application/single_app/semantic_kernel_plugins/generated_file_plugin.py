# generated_file_plugin.py
"""A typed way for an agent to name the rows of the file its reply owes (from 1.0.90).

A reply that owes a CSV, JSON, XML, DOCX or PDF file gets its rows from what the agent names:
the table in its reply, or this turn's action results, named here: its own, or one the
chat's tabular analysis computed for the turn (from 1.0.160). Before
this the server picked action rows itself, reached back to earlier turns, and let lists of
request phrases decide whether action rows could stand in for the reply. In run 18 (NASA-02
turn 3) an agent filtered a spreadsheet, wrote prose, and said a CSV was attached; none was
made, because the server's own choice found no rows it would write.

Offered only to the agent a turn was sent to, on a kernel built for that invocation, when the
turn owes a file. The call is recorded through the plugin invocation logger, as every action
call is, so the reply's ``agent_citations`` carry the selection as typed data: the file step
reads it from there, on the streaming chat route and after a form alike. A name this turn's
calls do not resolve goes back to the agent as a typed finding; nothing is selected.

From 1.0.261 the agent names a list of results. In run 25 (NASA-02 turn 3) "the exceptions" were
rows of three functions and the tool took one; the agent named a function it had called, with
the plugin name of its own tool list, and was told the function was not called, because the
call's record carried the plugin's class label only. Each named result now matches by either
name, may keep arguments of its calls as columns, and may keep only the rows that meet one
typed condition. What was kept, left out and dropped as a repeat is stated in the result.

From 1.0.307 a named result may be one of an earlier turn's, by how many turns back it is. In
run 26 (NASA-02 turn 3) the battery exceptions were rows of the first turn's calls, and the third
turn could name only its own; its one row result was a contact-register row, which became the
file. The earlier turns' calls come from the conversation's saved replies, read by the chat route
and kept with the invocation (and with a form's continuation); the file step reads the same calls.
"""

import json
import logging
from typing import Annotated, List, Optional

from pydantic import BaseModel, Field, field_validator
from semantic_kernel.functions import kernel_function

from agent_execution_context import current_agent_execution
from functions_action_credentials import _continuation
from functions_appinsights import log_event, workflow_log_context
from functions_generated_file_exports import (
    NAMED_ACTION_RESULT_FUNCTION_NAME,
    NAMED_ACTION_RESULT_PLUGIN_NAME,
    resolve_named_action_results,
)
from functions_orchestration_correction import finding_identity
from functions_orchestration_turn_ledger import FINDING_ASKED_AGAIN, current_ledger
from functions_user_input import services as user_input_services
from semantic_kernel_plugins.plugin_invocation_logger import plugin_function_logger


NAMED_ACTION_RESULT_RULE = "named_action_result"


class _NamedInput(BaseModel):
    """Written as JSON where a call's arguments are recorded."""

    def __str__(self):
        return self.model_dump_json(exclude_none=True)


class RowsWhere(_NamedInput):
    """The rows of one named result that the file keeps."""

    column: str = Field(default="", description="A column of this result, or one of its argument_columns.")
    values: List[str] = Field(
        default_factory=list,
        description="A row is kept when its cell in that column equals one of these values exactly. An empty text matches an empty cell.",
    )

    @field_validator("column", mode="before")
    @classmethod
    def _column_text(cls, value):
        return "" if value is None else value

    @field_validator("values", mode="before")
    @classmethod
    def _value_texts(cls, values):
        # A model may write a number, a flag or null for a cell that holds one.
        if not isinstance(values, list):
            return [] if values is None else values
        return [
            value if isinstance(value, str) else "" if value is None else json.dumps(value)
            for value in values
        ]


class NamedResult(_NamedInput):
    """One action result of this turn, named as rows of the file."""

    function_name: str = Field(
        default="", description="A function called this turn, without its plugin prefix, for example filter_rows.",
    )
    plugin_name: Optional[str] = Field(
        default=None, description="The function's plugin prefix. Needed only when the same function was called in two plugins.",
    )
    argument_columns: Optional[List[str]] = Field(
        default=None,
        description=(
            "Arguments of the calls to keep as columns on their rows, for a function called once per subject "
            "whose rows do not say which subject they are about, for example the parameter of a history call."
        ),
    )
    rows_where: Optional[RowsWhere] = Field(
        default=None, description="Keep only the rows that meet this condition. Leave out to keep every row.",
    )
    turn: Optional[int] = Field(
        default=None,
        description=(
            "Leave out, or 0, for a result of this turn. For a result of an earlier turn of this conversation, "
            "how many turns back it is (1 is the turn before this one), as the nameable results list it."
        ),
    )


def _selection_record(**facts):
    """Flags, counts and closed codes only; no function name, column or row."""
    identity = getattr(current_agent_execution(), "identity", None)
    return {
        **workflow_log_context(conversation_id=getattr(identity, "conversation_id", None)),
        "stage": "generated_file_selection", **facts,
    }


def turn_action_results():
    """This turn's action results, as citations: those kept before a form, then this invocation's.

    Each part holds what the chat computed for the agent before it ran (its tabular results,
    from 1.0.160) and then the agent's own calls. These are the records the file step reads
    after the reply, so a selection made here resolves there to the same rows. Before 1.0.160
    the chat's own results were read by the file step but not here, and a question the agent
    asked dropped them: in run 21 (NASA-02 turn 3) a form's continuation held none of the rows
    the chat had filtered for the turn.

    From 1.0.307 the earlier turns' action results follow, each marked with its turn
    (``earlier_turn_action_results``), as the chat route kept them on the invocation.
    """
    frame = current_agent_execution()
    descriptor = _continuation.get()
    descriptor = descriptor if isinstance(descriptor, dict) else {}
    retained = list(descriptor.get("retained_agent_citations") or [])
    earlier = list(descriptor.get("earlier_turn_results") or [])
    capture = user_input_services().capture_citations
    captured = list(capture(frame)) if frame is not None and capture is not None else []
    return [*retained, *captured, *earlier]


class GeneratedFilePlugin:
    """One plugin per invocation-owned kernel, as ``UserInputPlugin`` is."""

    @plugin_function_logger(NAMED_ACTION_RESULT_PLUGIN_NAME)
    @kernel_function(
        name=NAMED_ACTION_RESULT_FUNCTION_NAME,
        description=(
            "Name action results as the rows of the file this reply owes. Give one or more "
            "results in one call: functions called this turn, by you or by the tabular analysis run for this "
            "turn, or called in an earlier turn of this conversation (give its turn). The conversation context "
            "lists what can be named under owed_file. Their rows become the file's rows, in place of any table "
            "in your reply. A function's "
            "repeated calls are merged, and a row an earlier call already gave is dropped. With several "
            "results, each row says which result it came from and the columns are the union. A later call "
            "replaces an earlier selection. The result states the rows kept, left out and dropped and the "
            "file's columns, or what is wrong with each name and what can be named."
        ),
    )
    def use_action_result(
        self, results: Annotated[List[NamedResult], "The results whose rows the file holds, in file order."],
    ) -> str:
        resolved = resolve_named_action_results(
            turn_action_results(), [result.model_dump(exclude_none=True) for result in results],
        )
        if resolved.get("finding"):
            return _selection_finding(resolved)
        named = resolved["results"]
        log_event(
            "[GENERATED_FILE] An agent named action results as its file's rows.",
            extra=_selection_record(
                selected=True, result_count=len(named), row_count=resolved["row_count"],
                earlier_turn_result_count=sum(1 for item in named if item.get("turn")),
                call_count=sum(item["call_count"] for item in named), column_count=resolved["column_count"],
                argument_column_count=sum(len(item.get("argument_columns") or []) for item in named),
                condition_count=sum("rows_where" in item for item in named),
                rows_left_out=sum(item["rows_left_out"] for item in named),
                rows_dropped_as_repeats=sum(item["rows_dropped_as_repeats"] for item in named),
                rows_truncated=resolved["rows_truncated"],
            ),
        )
        # The file step reads this selection after the reply, so it names every result in full.
        return json.dumps(
            {"selected": True, **{key: value for key, value in resolved.items() if key != "rows"}},
            ensure_ascii=True, default=str,
        )


def _selection_finding(resolved):
    """Names this turn's calls do not resolve, returned to the agent as data."""
    code = resolved["finding"]
    finding = {
        "error_code": code, "selected": False,
        **{key: value for key, value in resolved.items() if key != "finding"},
    }
    ledger, place = current_ledger()
    ledger.append(
        "step", "agent", "finding", identity=finding_identity(finding), code=code,
        rule=NAMED_ACTION_RESULT_RULE, outcome=FINDING_ASKED_AGAIN, count=1, **place,
    )
    refused = resolved.get("refused_results") or []
    log_event(
        "[GENERATED_FILE] A named action result was returned to its author.",
        level=logging.WARNING,
        extra=_selection_record(
            selected=False, finding_code=code,
            finding_codes=sorted({item["error_code"] for item in refused}) or [code],
            refused_result_count=len(refused),
            nameable_result_count=len(resolved.get("nameable_results") or []),
        ),
    )
    return json.dumps({"finding": finding}, ensure_ascii=True, default=str)


def create_generated_file_plugin():
    """The plugin's name and a new instance, for one invocation-owned kernel."""
    return NAMED_ACTION_RESULT_PLUGIN_NAME, GeneratedFilePlugin()
