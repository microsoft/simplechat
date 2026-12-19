# functions_saved_report_checks.py
"""Parse a saved-result report and check its record references and numbers.

Version: 1.0.402
Implemented in: 1.0.402

Moved unchanged from ``functions_saved_analysis`` so workflow reporting can check a report without
importing saved Analyze.
"""

from collections.abc import Mapping
from decimal import Decimal
import json
import re

from functions_workflow_result_sections import WorkflowResultNotReadyError

__all__ = ['_report_json', '_report_numbers_supported', '_report_ref_key']


def _report_json(value):
    text = str(value or "").strip()
    if text.startswith("```") and text.endswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)[:-3].strip()
    try:
        parsed = json.loads(text, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    except (TypeError, ValueError) as exc:
        raise WorkflowResultNotReadyError("The selected model did not return a complete saved-result report. The saved data is unchanged.") from exc
    if not isinstance(parsed, dict):
        raise ValueError("The saved-result report must be an object.")
    return parsed


def _report_ref_key(reference):
    if not isinstance(reference, Mapping) or set(reference) != {"result_sha256", "record_id"}:
        raise ValueError("A report's supporting record reference is invalid.")
    if not all(isinstance(value, str) and value for value in reference.values()):
        raise ValueError("A report's supporting record reference is invalid.")
    return reference["result_sha256"], reference["record_id"]


def _report_numbers_supported(text, values):
    pattern = r"(?<![\w.])[-+]?\d+(?:,\d{3})*(?:\.\d+)?(?!\w)"

    def numbers(value):
        if isinstance(value, Mapping):
            return set().union(*(numbers(item) for item in value.values())) if value else set()
        if isinstance(value, list):
            return set().union(*(numbers(item) for item in value)) if value else set()
        return {Decimal(item.replace(",", "")) for item in re.findall(pattern, str(value))}

    return numbers(text).issubset(numbers(values))
