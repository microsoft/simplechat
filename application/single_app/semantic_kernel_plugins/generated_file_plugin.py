# generated_file_plugin.py
"""A typed way for an agent to name the rows of the file its reply owes (from 1.0.90).

A reply that owes a CSV, JSON, XML, DOCX or PDF file gets its rows from what the agent names:
the table in its reply, or one of this turn's action results, named here: its own, or one the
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
"""

import json
import logging

from semantic_kernel.functions import kernel_function

from agent_execution_context import current_agent_execution
from functions_action_credentials import _continuation
from functions_appinsights import log_event, workflow_log_context
from functions_generated_file_exports import (
    NAMED_ACTION_RESULT_FUNCTION_NAME,
    NAMED_ACTION_RESULT_PLUGIN_NAME,
    resolve_named_action_result,
)
from functions_orchestration_correction import finding_identity
from functions_orchestration_turn_ledger import FINDING_ASKED_AGAIN, current_ledger
from functions_user_input import services as user_input_services
from semantic_kernel_plugins.plugin_invocation_logger import plugin_function_logger


NAMED_ACTION_RESULT_RULE = "named_action_result"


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
    """
    frame = current_agent_execution()
    descriptor = _continuation.get()
    retained = list(descriptor.get("retained_agent_citations") or []) if isinstance(descriptor, dict) else []
    capture = user_input_services().capture_citations
    captured = list(capture(frame)) if frame is not None and capture is not None else []
    return [*retained, *captured]


class GeneratedFilePlugin:
    """One plugin per invocation-owned kernel, as ``UserInputPlugin`` is."""

    @plugin_function_logger(NAMED_ACTION_RESULT_PLUGIN_NAME)
    @kernel_function(
        name=NAMED_ACTION_RESULT_FUNCTION_NAME,
        description=(
            "Name one of this turn's action results as the rows of the file this reply owes. "
            "function_name is the name of a function called this turn, by you or by the tabular analysis "
            "run for this turn, without its plugin prefix, "
            "for example filter_rows. Every row that function returned this turn becomes the file's "
            "rows, its pages merged, in place of any table in your reply. Give plugin_name only when the "
            "result reports the name as ambiguous. The result states the rows and columns the file will "
            "hold, or what is wrong with the name."
        ),
    )
    def use_action_result(self, function_name: str, plugin_name: str = "") -> str:
        resolved = resolve_named_action_result(turn_action_results(), function_name, plugin_name)
        if resolved.get("finding"):
            return _selection_finding(resolved)
        log_event(
            "[GENERATED_FILE] An agent named an action result as its file's rows.",
            extra=_selection_record(
                selected=True, row_count=resolved["row_count"], call_count=resolved["call_count"],
                column_count=len(resolved["columns"]), rows_truncated=bool(resolved["rows_truncated"]),
            ),
        )
        return json.dumps({
            "selected": True,
            "function_name": resolved["function_name"],
            "plugin_name": resolved["plugin_name"],
            "row_count": resolved["row_count"],
            "call_count": resolved["call_count"],
            "columns": resolved["columns"],
            "rows_truncated": bool(resolved["rows_truncated"]),
        }, ensure_ascii=True)


def _selection_finding(resolved):
    """A name this turn's calls do not resolve, returned to the agent as data."""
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
    log_event(
        "[GENERATED_FILE] A named action result was returned to its author.",
        level=logging.WARNING,
        extra=_selection_record(
            selected=False, finding_code=code,
            nameable_function_count=len(resolved.get("nameable_functions") or []),
            plugin_name_count=len(resolved.get("plugin_names") or []),
            call_count=resolved.get("call_count", 0),
        ),
    )
    return json.dumps({"finding": finding}, ensure_ascii=True)


def create_generated_file_plugin():
    """The plugin's name and a new instance, for one invocation-owned kernel."""
    return NAMED_ACTION_RESULT_PLUGIN_NAME, GeneratedFilePlugin()
