# functions_orchestration_step_kernel.py
"""The kernel of an orchestrated step: it sees a call before its arguments are checked.

Version: 1.0.269
Implemented in: 1.0.269

Semantic Kernel answers a call without a required argument itself, before any filter runs, so no
filter can count it or complete it. ``StepKernel`` gives each call to the running step first
(functions_orchestration_call_requests). With no such step it is the plain kernel.
"""

import json

from semantic_kernel import Kernel
from semantic_kernel.contents import FunctionResultContent

from functions_operation_journal_context import current_step_calls


class StepKernel(Kernel):
    async def invoke_function_call(self, function_call, chat_history, **kwargs):
        calls = current_step_calls()
        if calls is not None:
            function_call, answer = calls.prepare(self, function_call, kwargs.get('request_index'))
            if answer is not None:
                chat_history.add_message(FunctionResultContent.from_function_call_content_and_result(
                    function_call_content=function_call, result=json.dumps(answer, ensure_ascii=False),
                ).to_chat_message_content())
                return None
        return await super().invoke_function_call(function_call, chat_history, **kwargs)
