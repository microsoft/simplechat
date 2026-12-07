# test_action_credentials_chat_reconstruction_lifecycle.py
"""Fresh-agent reconstruction: profiles, identity lifecycle and rejected changes.

Version: 1.0.72
Implemented in: 1.0.72

These scenarios run the same cold-subprocess probe as
test_action_credentials_chat_reconstruction.py, which held all 24 probes and ran
for 14 to 15 minutes in the full suite, against a 900-second per-file limit.
They moved here unchanged so each file finishes well inside that limit.
"""

import json

import pytest

from test_action_credentials_chat_reconstruction import PROBE
from test_orchestration_result_imports import run_probe


@pytest.mark.parametrize("scenario", [
    {"scope": "personal", "identity": "select", "fact_memory": False},
    {"scope": "group", "identity": "rotate", "fact_memory": True},
    {"profile": "global", "identity": "select"},
    {"profile": "agent-core"},
    {"streaming": True},
    {"prior_history": True},
])
def test_reconstruction_preserves_profiles_and_identity_lifecycle(scenario):
    run_probe(PROBE, (json.dumps(scenario),), False)


@pytest.mark.parametrize("mutation", ["instructions", "model", "tools", "destination", "ownership", "group"])
def test_fresh_reconstruction_rejects_real_changes(mutation):
    scenario = {"mutation": mutation, "scope": "group" if mutation == "group" else "global"}
    run_probe(PROBE, (json.dumps(scenario),), False)
