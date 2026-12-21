#!/usr/bin/env python3
# test_document_analysis_token_quota.py
"""
Functional test for document analysis that meets a used-up token quota.
Version: 1.0.291
Implemented in: 1.0.291

This test ensures that a window refused because the token quota is used up is not tried again,
that the windows after it are not sent, and that an analysis with no window done raises the
quota error, so the task that ran it can name the quota. Any other failure is retried as before.
"""

import httpx
import openai
import pytest

from test_support.document_analysis import (
    USER_ID, FixtureAnalysisClient, document_analysis_runtime, original_document,
)
from functions_model_endpoint_diagnostics import GATEWAY_LIMIT_HEADER, GATEWAY_TOKEN_QUOTA
from functions_orchestration_model_failures import model_limit_failure


def refused(status=403, headers=None):
    return openai.PermissionDeniedError(
        "PRIVATE", body=None,
        response=httpx.Response(status, headers=headers, request=httpx.Request("POST", "https://offline.invalid")),
    )


class RefusingClient(FixtureAnalysisClient):
    def __init__(self, error):
        super().__init__()
        self.error = error

    def invoke_prompt(self, prompt, stage="window_analysis", metadata=None):
        self.calls.append({"stage": stage})
        raise self.error


def analyze(runtime, client, result_version):
    return runtime.producer.run_document_analysis(
        user_id=USER_ID, analysis_prompt="Explain the findings.", document_ids=["quota-doc"],
        invoke_prompt=client.invoke_prompt, doc_scope="all", window_size=1, max_documents=10,
        max_retries_per_window=2, result_version=result_version,
    )


DOCUMENTS = {"quota-doc": original_document("quota-doc", ["One.", "Two.", "Three."])}


@pytest.mark.parametrize("result_version", [None, "analyze-final-v1"])
def test_a_used_up_quota_sends_one_request_and_names_the_quota(result_version):
    client = RefusingClient(refused(headers={GATEWAY_LIMIT_HEADER: GATEWAY_TOKEN_QUOTA}))
    with document_analysis_runtime(DOCUMENTS) as runtime:
        with pytest.raises(Exception) as raised:
            analyze(runtime, client, result_version)
    requests_sent = len(client.calls)
    assert requests_sent == 1, "no retry, and no later window is sent"
    failure = model_limit_failure(raised.value)
    assert failure["code"] == "provider_quota_exceeded"


def test_an_ordinary_403_is_still_retried_on_every_window():
    client = RefusingClient(refused())
    with document_analysis_runtime(DOCUMENTS) as runtime:
        with pytest.raises(Exception) as raised:
            analyze(runtime, client, None)
    requests_sent = len(client.calls)
    assert requests_sent == 9, "three windows, three attempts each"
    failure = model_limit_failure(raised.value)
    assert failure is None
