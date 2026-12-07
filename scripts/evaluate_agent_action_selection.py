"""Run explicit, opt-in model evaluations for action-selection guidance.

The default mode only lists committed synthetic cases. It neither loads SimpleChat
settings nor creates credentials, network connections, or Azure resources. Live
mode requires every provider setting explicitly and records only selected function
names, never prompts, guidance text, endpoints, keys, or raw provider errors.
"""

import argparse
import json
import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / "application" / "single_app"
FIXTURES = ROOT / "functional_tests" / "fixtures" / "action_selection_evaluation_cases.json"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from functions_action_guidance import build_agent_action_reference  # noqa: E402


class EvaluationConfigurationError(ValueError):
    """An evaluation was not explicitly configured for a real model call."""


def load_cases(path=FIXTURES):
    """Load and validate the committed source-only action-selection fixtures."""
    suite = json.loads(Path(path).read_text(encoding="utf-8"))
    if suite.get("schema_version") != 1:
        raise EvaluationConfigurationError("Action-selection fixtures have an unsupported schema version.")
    actions = suite.get("actions")
    cases = suite.get("cases")
    if not isinstance(actions, list) or not isinstance(cases, list) or len(actions) < 2 or len(cases) < 3:
        raise EvaluationConfigurationError("Action-selection fixtures must include two actions and three cases.")
    functions = set()
    for action in actions:
        if not isinstance(action, dict) or not isinstance(action.get("name"), str) or not isinstance(action.get("function_name"), str):
            raise EvaluationConfigurationError("Every action fixture needs a name and function_name.")
        if action["function_name"] in functions or not isinstance(action.get("agent_context"), dict):
            raise EvaluationConfigurationError("Action-selection fixture functions and guidance must be distinct.")
        functions.add(action["function_name"])
    if {case.get("id") for case in cases} != {
        "similarly-named-lookup-only", "similarly-named-update-only", "neither-action-applies",
    }:
        raise EvaluationConfigurationError("Action-selection fixtures must retain the required focused cases.")
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("request"), str):
            raise EvaluationConfigurationError("Each action-selection case needs a request.")
        expected = case.get("expected_function")
        if expected is not None and expected not in functions:
            raise EvaluationConfigurationError("A case expected an action that is not in the fixture.")
    return suite


def build_reference(suite):
    """Render the same bounded owner-guidance reference used by loaded agents."""
    entries = [
        {
            "order": position,
            "action_name": action["name"],
            "function_names": [action["function_name"]],
            "context": action["agent_context"],
        }
        for position, action in enumerate(suite["actions"])
    ]
    reference, truncated, _included, _omitted = build_agent_action_reference(entries)
    if truncated or not reference:
        raise EvaluationConfigurationError("Action-selection fixture guidance must fit in the runtime reference budget.")
    return reference


def _selected_function(response):
    choices = getattr(response, "choices", [])
    message = choices[0].message if choices else None
    calls = getattr(message, "tool_calls", []) if message is not None else []
    function = getattr(calls[0], "function", None) if calls else None
    name = getattr(function, "name", None)
    return name if isinstance(name, str) else None


def run_live(suite, args):
    """Run each fixture against a caller-selected Azure OpenAI deployment."""
    if not args.endpoint or not args.deployment or not args.api_version or not args.api_key_env:
        raise EvaluationConfigurationError("Live mode requires --endpoint, --deployment, --api-version, and --api-key-env.")
    api_key = os.environ.get(args.api_key_env)
    if not api_key:
        raise EvaluationConfigurationError("The named API-key environment variable is not set.")
    if args.call_cap < len(suite["cases"]):
        raise EvaluationConfigurationError("The call cap must cover every selected fixture.")

    from openai import AzureOpenAI

    client = AzureOpenAI(
        azure_endpoint=args.endpoint,
        api_version=args.api_version,
        api_key=api_key,
        max_retries=0,
    )
    reference = build_reference(suite)
    tools = [{
        "type": "function",
        "function": {
            "name": action["function_name"],
            "description": "A configured action function.",
            "parameters": {"type": "object", "properties": {}},
        },
    } for action in suite["actions"]]
    results = []
    for case in suite["cases"]:
        try:
            response = client.chat.completions.create(
                model=args.deployment,
                messages=[
                    {"role": "system", "content": reference},
                    {"role": "user", "content": case["request"]},
                ],
                tools=tools,
                tool_choice="auto",
                temperature=0,
                max_tokens=128,
            )
            observed = _selected_function(response)
            results.append({
                "id": case["id"],
                "expected_function": case["expected_function"],
                "observed_function": observed,
                "passed": observed == case["expected_function"],
            })
        except Exception:
            results.append({
                "id": case["id"],
                "expected_function": case["expected_function"],
                "observed_function": None,
                "passed": False,
                "status": "provider_error",
            })
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("list", "live"), default="list")
    parser.add_argument("--endpoint")
    parser.add_argument("--deployment")
    parser.add_argument("--api-version")
    parser.add_argument("--api-key-env")
    parser.add_argument("--call-cap", type=int, default=3)
    args = parser.parse_args(argv)
    try:
        suite = load_cases()
        if args.mode == "list":
            print(json.dumps({
                "status": "fixtures_only",
                "case_ids": [case["id"] for case in suite["cases"]],
                "action_count": len(suite["actions"]),
            }))
            return 0
        results = run_live(suite, args)
        print(json.dumps({"results": results}))
        return 0 if all(result["passed"] for result in results) else 1
    except EvaluationConfigurationError as error:
        print(json.dumps({"status": "configuration_error", "error": str(error)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
