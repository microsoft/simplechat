# test_agent_action_selection_evaluation.py
"""Keep focused action-selection evaluation fixtures runnable without cloud access.

Version: 1.0.209
Implemented in: 1.0.209
"""

import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import evaluate_agent_action_selection as evaluation  # noqa: E402


def test_required_action_selection_cases_render_the_loaded_agent_reference():
    suite = evaluation.load_cases()
    reference = evaluation.build_reference(suite)
    expected = {case["id"]: case["expected_function"] for case in suite["cases"]}

    assert expected == {
        "similarly-named-lookup-only": "contact_lookup-find",
        "similarly-named-update-only": "contact_update-save",
        "neither-action-applies": None,
    }
    assert "contact_lookup (functions: contact_lookup-find)" in reference
    assert "contact_update (functions: contact_update-save)" in reference
    assert "find, view, or verify a contact" in reference
    assert "create, edit, or delete a contact" in reference
    assert "If none applies, answer without one." in reference


def test_default_evaluator_mode_is_fixture_only_and_never_needs_credentials(capsys):
    assert evaluation.main([]) == 0
    result = json.loads(capsys.readouterr().out)

    assert result == {
        "status": "fixtures_only",
        "case_ids": [
            "similarly-named-lookup-only",
            "similarly-named-update-only",
            "neither-action-applies",
        ],
        "action_count": 2,
    }


def test_live_mode_requires_explicit_connection_values_before_any_model_call(capsys):
    assert evaluation.main(["--mode", "live"]) == 2
    result = json.loads(capsys.readouterr().err)

    assert result["status"] == "configuration_error"
    assert "requires --endpoint" in result["error"]
