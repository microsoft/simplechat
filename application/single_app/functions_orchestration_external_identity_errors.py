# functions_orchestration_external_identity_errors.py
"""The errors raised when the signed-in user's current authorization cannot be read.

``ExternalIdentityServiceError`` is a safe operational failure with a closed, retry-classified
code, never an empty or denied identity; ``ExternalIdentityCancelledError`` means an owning
execution check stopped the read. The identity reader raises them; artifact output checks, the
executor, the scheduler and the routes recognize them. They need only the invocation markers, so
they sit below all of them.
"""

from functions_orchestration_invocation_capture import (
    OrchestrationInvocationCancelledError, OrchestrationInvocationServiceError,
)


_SERVICE_ERRORS = {
    "external_identity_service_unavailable": True,
    "external_identity_timeout": True,
    "external_identity_throttled": True,
    "external_identity_incomplete": True,
    "external_identity_response_invalid": False,
    "external_identity_pagination_invalid": False,
    "external_identity_limit_exceeded": False,
    "external_identity_callback_invalid": False,
}


class ExternalIdentityServiceError(OrchestrationInvocationServiceError):
    """Safe operational failure, never an empty/denied identity.

    The owner may map retryable failures to a temporary service response rather
    than reporting revoked access. Provider exception text is never retained.
    """

    def __init__(self, code="external_identity_service_unavailable"):
        if type(code) is not str or code not in _SERVICE_ERRORS:
            raise ValueError("Invalid external identity error code.")
        self.code = code
        self.retryable = _SERVICE_ERRORS[code]
        super().__init__("Current user authorization could not be verified.")


class ExternalIdentityCancelledError(OrchestrationInvocationCancelledError):
    """An owning execution check explicitly stopped current authorization."""

    code = "external_identity_cancelled"

    def __init__(self):
        super().__init__("Current user authorization was cancelled.")
