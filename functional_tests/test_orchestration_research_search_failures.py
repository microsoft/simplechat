#!/usr/bin/env python3
# test_orchestration_research_search_failures.py
"""
Functional test for the record of a research search that returned nothing.
Version: 1.0.19
Implemented in: 1.0.19

This test ensures that each field of the record of a failed research search (item 92 of
ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md) reaches telemetry as its value: the search's position
and the step's number of searches, the step's failure code and the provider's own code and
status, and whether the step kept what its other searches returned. The research step itself,
which keeps those results and reports each failed search, is exercised with its searches
doubled in test_orchestration_deep_research.py, and the search loop's source in
test_orchestration_run15_findings.py.
"""

import importlib
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))


def test_the_record_of_a_failed_research_search_reaches_the_log_as_values():
    print("Testing the log fields of a failed research search...")
    telemetry = importlib.import_module("functions_appinsights")
    # The fields run_deep_research writes for one failed search (asserted there).
    for kept, provider_status in ((True, None), (False, 429)):
        fields = {
            "capability_id": "deep_research", "search_position": 2, "search_count": 3,
            "failure_code": "provider_rate_limited", "provider_code": "rate_limit_exceeded",
            "provider_status": provider_status, "step_kept_results": kept,
        }
        properties = telemetry._build_logger_extra("A research search returned no results.", fields)
        for key, value in fields.items():
            if value is not None:
                assert properties.get(f"sc_{key}") == value, key
    # A provider code that is not a code never reaches the log.
    dropped = telemetry._build_logger_extra("A record.", {"provider_code": "A PRIVATE sentence."})
    assert "sc_provider_code" not in dropped
    print("Test passed!")


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
