# person_request_plugin.py
"""How an action step's model states that it needs something only the person can give.

Version: 1.0.269
Implemented in: 1.0.269

The model names a function of its action, one of that function's parameters, and in a few words which
email, invite or action it is for, so the form can say so. The server writes the form from the function's own definition (functions_orchestration_call_requests).
A local agent has its own question function instead (``user_input_plugin``).
"""

import json
from typing import Annotated, Any

from semantic_kernel.functions import kernel_function

from functions_operation_journal_context import current_step_calls


class PersonRequestPlugin:
    def __init__(self, kernel):
        # One plugin is added to one kernel, which is built for one step.
        self._kernel = kernel

    def call_only_reads(self, function_name, arguments=None):
        """A question changes nothing outside the conversation."""
        return True

    @kernel_function(
        name='ask_person',
        description=(
            'Ask the user for values a function of this action needs, when the task, the named inputs and '
            'function results do not hold them and no function here can look them up. The server writes the '
            'form and this step waits for the answer. Ask once, for everything missing, before any call that '
            'sends or changes something: after one, nothing can be asked. Do not ask for a value that was '
            'already given, for a password or key, or for permission.'
        ),
    )
    def ask_person(
        self,
        fields: Annotated[Any, (
            'A list of objects, each {"function": a function of this action, "field": one of its parameters, "for": '
            'a few words that tell the user which one it is for, such as the subject of the email}.'
        )],
    ) -> str:
        return json.dumps(current_step_calls().request(self._kernel, fields), ensure_ascii=False)
