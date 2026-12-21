# functions_orchestration_external_configuration_contracts.py
"""The external acquisition version and the errors raised when source configuration cannot be read.

``EXTERNAL_ACQUISITION_VERSION`` names the acquisition record contract that research planning,
the Foundry runtime and the configuration and metadata readers write.
``ExternalConfigurationServiceError`` is a safe inability to verify metadata, with a closed,
retry-classified code; ``ExternalConfigurationCancelledError`` means execution stopped. They need
only the invocation markers, so they sit below every module that reads or recognizes them.
"""

from functions_orchestration_invocation_capture import (
    OrchestrationInvocationCancelledError, OrchestrationInvocationServiceError,
)


EXTERNAL_ACQUISITION_VERSION = "orchestration-external-acquisition-v1"


_SERVICE_CODES = {
    "external_configuration_service_unavailable": True,
    "external_configuration_timeout": True,
    "external_configuration_throttled": True,
    "external_configuration_metadata_invalid": False,
    "external_configuration_limit_exceeded": False,
}


class ExternalConfigurationServiceError(OrchestrationInvocationServiceError):
    """Safe inability to verify metadata, distinct from revoked configuration."""

    def __init__(self, code="external_configuration_service_unavailable"):
        if type(code) is not str or code not in _SERVICE_CODES:
            raise ValueError("Invalid external configuration error code.")
        self.code = code
        self.retryable = _SERVICE_CODES[code]
        super().__init__("Current source configuration could not be verified.")


class ExternalConfigurationCancelledError(OrchestrationInvocationCancelledError):
    """Execution stopped; this is not a source authorization decision."""

    def __init__(self):
        self.code = "external_configuration_cancelled"
        super().__init__("Current source configuration verification was cancelled.")
