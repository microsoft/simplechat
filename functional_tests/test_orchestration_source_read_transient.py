#!/usr/bin/env python3
# test_orchestration_source_read_transient.py
"""
Functional test for a source check whose service does not answer: a read with no effect, retried in place.
Version: 1.0.223
Implemented in: 1.0.223

This test ensures that a step whose source check (the current configuration or identity of a
source a retained result came from) meets a service that does not answer fails with its own
transient code, ``source_verification_unavailable``, with the service's code beside it; that the
retry in place asks it again under the shared wait policy, before a reused step as well as inside
a step; that a step which acts outside the conversation, and a refusal that would come back the
same way, are raised as before; and that an attempt whose check never answers ends as a failed
attempt with a saved reply, never as an interrupted one with its step left running (run 24,
OWEB-08).
"""

import importlib
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401 (fixtures)
from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.orchestration_harness_execution import compose_step  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

failures = importlib.import_module("functions_orchestration_failures")
configuration = importlib.import_module("functions_orchestration_external_configuration_contracts")
identity = importlib.import_module("functions_orchestration_external_identity_errors")
CODE = "source_verification_unavailable"


def _executor():
    return importlib.import_module("functions_orchestration_executor")


def _service_errors():
    """Every code either source service can raise, with whether it may pass."""
    return [
        *((configuration.ExternalConfigurationServiceError, code, retryable)
          for code, retryable in configuration._SERVICE_CODES.items()),
        *((identity.ExternalIdentityServiceError, code, retryable)
          for code, retryable in identity._SERVICE_ERRORS.items()),
    ]


def test_every_source_service_code_that_may_pass_has_the_transient_failure(initialized_application):
    """Completeness: each code of each source service, not a list of the ones seen."""
    print("Testing the failure of every source service code...")
    executor = _executor()
    assert CODE in failures.FAILURE_MESSAGES and CODE in failures.TRANSIENT_FAILURE_CODES
    assert failures.failure_is_transient(failures.build_failure(CODE))
    for error_type, code, retryable in _service_errors():
        error = error_type(code)
        failure = executor.source_verification_failure(error)
        if retryable:
            assert failure == {
                "code": CODE, "message": failures.FAILURE_MESSAGES[CODE], "execution_code": code,
            }, code
            # Wrapped by an application-owned failure, it is still read.
            wrapper = RuntimeError("wrapped")
            wrapper.__cause__ = error
            assert executor.source_verification_failure(wrapper)["execution_code"] == code
        else:
            # A refusal that would come back the same way is raised as before.
            assert failure is None, code
    assert executor.source_verification_failure(ValueError("other")) is None
    print("Test passed!")


def test_the_retry_in_place_admits_it_for_a_step_that_reads_only(initialized_application):
    print("Testing which steps the retry in place asks again...")
    executor = _executor()
    failed = {
        "status": "failed", "failure": failures.build_failure(CODE, execution_code="external_configuration_timeout"),
        executor.SOURCE_READ_FAILED: True,
    }
    compose = {"step_id": "write", "capability_id": "compose"}
    assert executor._should_retry_transient(compose, failed, lambda: False) is True
    assert executor._should_retry_transient(compose, {**failed, executor.SOURCE_READ_FAILED: False}, lambda: False) is False
    assert executor._should_retry_transient(compose, failed, lambda: True) is False
    for capability_id in sorted(executor.external_effect_capability_ids() | executor.approval_floor_capability_ids()):
        if executor.get_capability(capability_id) and executor.get_capability(capability_id).get("retry_on_transient"):
            continue
        assert executor._should_retry_transient(
            {"step_id": "act", "capability_id": capability_id}, failed, lambda: False,
        ) is False, capability_id
    print("Test passed!")


class _Checkpoints:
    def __init__(self, errors):
        self.errors = list(errors)
        self.asked = 0

    def before_step(self, step):
        self.asked += 1
        if self.errors:
            raise self.errors.pop(0)
        return {"step_id": step["step_id"]}


@pytest.fixture
def no_wait(monkeypatch):
    monkeypatch.setattr(importlib.import_module("functions_provider_conditions"), "TRANSIENT_RETRY_WAIT_SECONDS", 0)


def test_a_reused_steps_source_check_is_asked_again_then_fails_typed(initialized_application, no_wait):
    print("Testing the source check before a reused step...")
    executor = _executor()
    step = {"step_id": "look", "capability_id": "web_search"}
    # It answers the second time: the saved result is reused.
    once = _Checkpoints([configuration.ExternalConfigurationServiceError()])
    assert executor._checked_reuse(once, step, lambda: False) == ({"step_id": "look"}, None)
    assert once.asked == 2
    # It never answers: the step fails with the typed failure after the one wait.
    never = _Checkpoints([configuration.ExternalConfigurationServiceError()] * 5)
    reused, failure = executor._checked_reuse(never, step, lambda: False)
    assert reused is None and failure["code"] == CODE and never.asked == 2
    # A refusal that would come back the same way, and a step that acts, are raised as before.
    with pytest.raises(configuration.ExternalConfigurationServiceError):
        executor._checked_reuse(
            _Checkpoints([configuration.ExternalConfigurationServiceError("external_configuration_metadata_invalid")]),
            step, lambda: False,
        )
    acting = sorted(executor.external_effect_capability_ids())[0]
    with pytest.raises(configuration.ExternalConfigurationServiceError):
        executor._checked_reuse(
            _Checkpoints([configuration.ExternalConfigurationServiceError()]),
            {"step_id": "act", "capability_id": acting}, lambda: False,
        )
    print("Test passed!")


def _fail_source_checks(monkeypatch, times):
    """The answer step's source check does not answer ``times`` times."""
    executor = _executor()
    real = executor.resolve_step_inputs
    asked = []

    def resolve(step, context):
        asked.append(step["step_id"])
        if len(asked) <= times:
            raise configuration.ExternalConfigurationServiceError()
        return real(step, context)

    monkeypatch.setattr(executor, "resolve_step_inputs", resolve)
    return asked


def test_a_step_whose_source_check_answers_on_the_second_ask_completes(harness, monkeypatch, no_wait):
    print("Testing a source check that answers after one wait...")
    asked = _fail_source_checks(monkeypatch, 1)
    harness.create([compose_step()], replies=["The answer."])
    harness.prepare().execute()
    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    assert asked == ["prepare", "prepare"]
    print("Test passed!")


def test_an_attempt_whose_source_check_never_answers_ends_failed_with_its_reply(harness, monkeypatch, no_wait):
    """OWEB-08: the error ended the attempt as interrupted, with its answer step left running."""
    print("Testing an attempt whose source check never answers...")
    asked = _fail_source_checks(monkeypatch, 10)
    harness.create([compose_step()], replies=["The answer."])
    harness.prepare().execute()
    saved = harness.read()
    assert asked == ["prepare", "prepare"]
    assert saved["status"] == "failed" and saved["message_saved"] is True
    assert saved["failure"]["code"] == CODE
    [row] = harness.run_store.list_run_steps(saved["id"], "owner", "conversation-1")
    assert row["status"] == "failed"
    assert (row["failure"]["code"], row["failure"]["execution_code"]) == (
        CODE, "external_configuration_service_unavailable",
    )
    # The mark the retry in place reads is never saved with the step.
    assert "source_read_failed" not in row
    # The saved reply names the cause in the application's own words.
    assert failures.FAILURE_MESSAGES[CODE] in harness.assistant_messages()[-1]["content"]
    # A transient failure: the server follows it with the same plan, within the round limit.
    progress = importlib.import_module("functions_orchestration_progress")
    assert progress._failed_transiently(saved) is True
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
