# functions_workflow_alert_safety.py
"""Public projections for current and historical workflow alert diagnostics."""

from copy import deepcopy


WORKFLOW_ALERT_EVALUATION_ERROR_CODE = "workflow_alert_evaluation_failed"
WORKFLOW_ALERT_EVALUATION_ERROR_MESSAGE = (
    "Alert conditions could not be evaluated. Review the workflow model configuration or contact an administrator."
)
WORKFLOW_ALERT_EVALUATOR_UNAVAILABLE_MESSAGE = "No model evaluator was available for this run."
WORKFLOW_ALERT_EVALUATOR_UNAVAILABLE_CODE = "workflow_alert_evaluator_unavailable"
# A model judged condition is judged on the whole of its scoped output or not at all (from 1.0.322).
WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE = "workflow_alert_input_exceeds_model"
WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_MESSAGE = (
    "The run's output is longer than the alert model can read in one request, so this condition was not judged."
)
# An output text regex is searched over the whole text or not at all.
WORKFLOW_ALERT_REGEX_TEXT_LIMIT_CODE = "workflow_alert_text_exceeds_regex_limit"
WORKFLOW_ALERT_REGEX_TEXT_LIMIT_MESSAGE = (
    "The output is longer than an output text pattern can search, so this condition was not checked."
)
# A record value condition is checked on every retained record of its task or not at all (from 1.0.333).
WORKFLOW_ALERT_RECORDS_NONE_CODE = "workflow_alert_records_none"
WORKFLOW_ALERT_RECORDS_NONE_MESSAGE = (
    "The task did not calculate records from a spreadsheet in this run, so this condition was not checked."
)
WORKFLOW_ALERT_RECORDS_INCOMPLETE_CODE = "workflow_alert_records_incomplete"
WORKFLOW_ALERT_RECORDS_INCOMPLETE_MESSAGE = (
    "The task's calculated records are incomplete, so this condition was not checked."
)
WORKFLOW_ALERT_RECORD_FIELD_MISSING_CODE = "workflow_alert_record_field_missing"
WORKFLOW_ALERT_RECORD_FIELD_MISSING_MESSAGE = (
    "The task's calculated records have no field with this name, so this condition was not checked."
)
WORKFLOW_ALERT_RECORD_FIELD_AMBIGUOUS_CODE = "workflow_alert_record_field_ambiguous"
WORKFLOW_ALERT_RECORD_FIELD_AMBIGUOUS_MESSAGE = (
    "The task calculated more than one set of records with this field, so this condition was not checked."
)
WORKFLOW_ALERT_RECORD_VALUE_NOT_COMPARABLE_CODE = "workflow_alert_record_value_not_comparable"
WORKFLOW_ALERT_RECORD_VALUE_NOT_COMPARABLE_MESSAGE = (
    "The field's values cannot be compared with the rule's value, so this condition was not checked."
)
WORKFLOW_ALERT_RECORDS_UNAVAILABLE_CODE = "workflow_alert_records_unavailable"
WORKFLOW_ALERT_RECORDS_UNAVAILABLE_MESSAGE = (
    "The task's calculated records could not be opened, so this condition was not checked."
)
# Why a rule was not evaluated, as a closed list, with the reviewed sentence shown for each.
WORKFLOW_ALERT_UNEVALUATED_MESSAGES = {
    WORKFLOW_ALERT_EVALUATION_ERROR_CODE: WORKFLOW_ALERT_EVALUATION_ERROR_MESSAGE,
    WORKFLOW_ALERT_EVALUATOR_UNAVAILABLE_CODE: WORKFLOW_ALERT_EVALUATOR_UNAVAILABLE_MESSAGE,
    WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE: WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_MESSAGE,
    WORKFLOW_ALERT_REGEX_TEXT_LIMIT_CODE: WORKFLOW_ALERT_REGEX_TEXT_LIMIT_MESSAGE,
    WORKFLOW_ALERT_RECORDS_NONE_CODE: WORKFLOW_ALERT_RECORDS_NONE_MESSAGE,
    WORKFLOW_ALERT_RECORDS_INCOMPLETE_CODE: WORKFLOW_ALERT_RECORDS_INCOMPLETE_MESSAGE,
    WORKFLOW_ALERT_RECORD_FIELD_MISSING_CODE: WORKFLOW_ALERT_RECORD_FIELD_MISSING_MESSAGE,
    WORKFLOW_ALERT_RECORD_FIELD_AMBIGUOUS_CODE: WORKFLOW_ALERT_RECORD_FIELD_AMBIGUOUS_MESSAGE,
    WORKFLOW_ALERT_RECORD_VALUE_NOT_COMPARABLE_CODE: WORKFLOW_ALERT_RECORD_VALUE_NOT_COMPARABLE_MESSAGE,
    WORKFLOW_ALERT_RECORDS_UNAVAILABLE_CODE: WORKFLOW_ALERT_RECORDS_UNAVAILABLE_MESSAGE,
}
_REVIEWED_EVALUATION_ERRORS = {
    WORKFLOW_ALERT_EVALUATOR_UNAVAILABLE_MESSAGE: WORKFLOW_ALERT_EVALUATOR_UNAVAILABLE_CODE,
    WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_MESSAGE: WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE,
}
_LEGACY_ERROR_PREFIX = "Alert condition could not be evaluated:"
_RENDERED_FIELDS = ("message", "title", "alert_detail", "alert_summary", "trigger_reason")


def _is_diagnostic_match(match):
    if not isinstance(match, dict):
        return False
    reason = match.get("reason")
    legacy_error = (
        not match.get("source")
        and match.get("condition_type") == "model_evaluation"
        and isinstance(reason, str) and reason.startswith(_LEGACY_ERROR_PREFIX)
    )
    return (
        legacy_error or match.get("source") == "model_evaluation_error"
        or match.get("reason_code") == WORKFLOW_ALERT_EVALUATION_ERROR_CODE
    )


def _diagnostic_reasons(payload):
    return [
        match["reason"] for match in payload.get("matched_rules") or []
        if _is_diagnostic_match(match) and isinstance(match.get("reason"), str)
    ]


def _replace_rendered_reasons(payload, reasons):
    for field in _RENDERED_FIELDS:
        text = payload.get(field)
        if not isinstance(text, str):
            continue
        for reason in reasons:
            if reason:
                text = text.replace(reason, WORKFLOW_ALERT_EVALUATION_ERROR_MESSAGE)
        payload[field] = text


def sanitize_workflow_alert_decision(decision):
    """Remove known diagnostic fields without altering legitimate model explanations."""
    if not isinstance(decision, dict):
        raise ValueError("Workflow alert decisions must be objects.")
    cleaned = deepcopy(decision)
    reasons = _diagnostic_reasons(cleaned)
    for match in cleaned.get("matched_rules") or []:
        if _is_diagnostic_match(match):
            match["reason"] = WORKFLOW_ALERT_EVALUATION_ERROR_MESSAGE
            match["reason_code"] = WORKFLOW_ALERT_EVALUATION_ERROR_CODE
    if isinstance(cleaned.get("reasons"), list):
        cleaned["reasons"] = [
            WORKFLOW_ALERT_EVALUATION_ERROR_MESSAGE if reason in reasons else reason
            for reason in cleaned["reasons"]
        ]
    evaluation = cleaned.get("model_evaluation")
    if isinstance(evaluation, dict) and evaluation.get("error"):
        reviewed_code = _REVIEWED_EVALUATION_ERRORS.get(evaluation["error"])
        if reviewed_code:
            evaluation["error_code"] = reviewed_code
        else:
            evaluation["error"] = WORKFLOW_ALERT_EVALUATION_ERROR_MESSAGE
            evaluation["error_code"] = WORKFLOW_ALERT_EVALUATION_ERROR_CODE
    if "unevaluated_rules" in cleaned:
        cleaned["unevaluated_rules"] = _project_unevaluated_rules(cleaned.get("unevaluated_rules"))
    _replace_rendered_reasons(cleaned, reasons)
    return cleaned


def _project_unevaluated_rules(rules):
    """Keep only rules with a reviewed reason code, with the reviewed sentence for that code."""
    projected = []
    for rule in rules if isinstance(rules, list) else []:
        if not isinstance(rule, dict):
            continue
        code = rule.get("reason_code")
        if code not in WORKFLOW_ALERT_UNEVALUATED_MESSAGES:
            continue
        projected.append({
            "rule_id": str(rule.get("rule_id") or ""),
            "rule_name": str(rule.get("rule_name") or ""),
            "condition_type": str(rule.get("condition_type") or ""),
            "reason_code": code,
            "reason": WORKFLOW_ALERT_UNEVALUATED_MESSAGES[code],
        })
    return projected


def sanitize_workflow_alert_record(record):
    """Project stored runs and workflow notifications without mutating their records."""
    if not isinstance(record, dict):
        raise ValueError("Workflow alert records must be objects.")
    cleaned = dict(record)
    if isinstance(record.get("alert_decision"), dict):
        cleaned["alert_decision"] = sanitize_workflow_alert_decision(record["alert_decision"])
    if record.get("notification_type") == "workflow_priority_alert" and isinstance(record.get("metadata"), dict):
        reasons = _diagnostic_reasons(record["metadata"])
        cleaned["metadata"] = sanitize_workflow_alert_decision(record["metadata"])
        _replace_rendered_reasons(cleaned, reasons)
    return cleaned
