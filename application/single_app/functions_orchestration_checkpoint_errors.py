# functions_orchestration_checkpoint_errors.py
"""The error the orchestration checkpoint store raises.

``CheckpointError`` carries a closed failure code, its application-owned message and the rule and
stage that refused. The checkpoint store raises it; the output storage checks, the native results
step, the scheduler and plan replay recognize it. It needs only the failure vocabulary, so it sits
below all of them.
"""

from functions_orchestration_failures import build_failure
from functions_orchestration_invocation_capture import OrchestrationInvocationControlError


class CheckpointError(OrchestrationInvocationControlError):
    def __init__(
        self, code='checkpoint_unavailable', *, rule=None, stage=None, producer_capability_id=None,
    ):
        self.failure = build_failure(code)
        self.code = self.failure['code']
        self.validation_rule = rule
        self.stage = stage
        self.producer_capability_id = producer_capability_id
        super().__init__(self.failure['message'])
