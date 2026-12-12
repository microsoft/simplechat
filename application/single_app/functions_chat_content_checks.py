# functions_chat_content_checks.py
"""Shared chat checkpoints, independent of document admission and review.

Application settings, clients, logging, and Flask context are resolved only at
execution boundaries. The evaluator can be imported without bootstrapping Azure.
Private check results are never part of the ordinary browser message contract.
"""

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
from typing import Literal

from content_screening.contracts import (
    ContentUnit, ScreeningValidationError, hash_payload, screening_active, text_fingerprint,
)
from content_screening.engine import inspect_text_units
from content_screening.policies import compose_policy, policy_is_active
from functions_content_safety import (
    analyze_content_safety_text,
    build_content_safety_violation_message,
    get_content_safety_category_label,
    get_content_safety_category_threshold,
)
from functions_person_wait import carries_person_wait


CHECK_METADATA = "chat_content_checks"
CHECK_CONTEXT_KEY = "simplechat.chat_content_checks"
SCANNERS = ("content_screening", "content_safety")
CHECKPOINTS = ("chat_input", "chat_output")
REMOVED_REPLY_MESSAGE = "This AI reply was removed because it did not meet the application's content rules."
UNCHECKED_REPLY_MESSAGE = "This AI reply is unavailable because the required content checks could not finish."
BLOCKED_INPUT_MESSAGE = "Your message was blocked by the application's content rules. Please revise it and try again."
UNCHECKED_INPUT_MESSAGE = "The required content checks could not finish. Please try sending your message again."
SAFE_MESSAGE_FIELDS = (
    "id", "conversation_id", "timestamp", "created_at", "updated_at",
    "model_deployment_name", "model_icon", "agent_name", "agent_display_name",
    "agent_icon", "agent_tags", "reply_to_message_id", "message_kind",
)
SAFE_METADATA_FIELDS = (
    "thread_info", "user_info", "sender", "token_usage", "model_selection",
    "response_attempt",
    "source_conversation_id", "source_message_id", "source_thought_user_id",
    "explicit_ai_invocation", "orchestration_turn_id",
)
ANSWER_FIELDS = (
    "hybrid_citations", "web_search_citations", "agent_citations",
    "cited_hybrid_citations", "cited_web_search_citations", "m365_citations",
    "generated_artifacts", "generated_analysis_artifacts", "generated_tabular_outputs",
)

CHAT_CONTENT_FORM_DEFAULTS = {
    "enable_content_screening_workspace_uploads": True,
    "enable_content_screening_chat_input": False,
    "enable_content_screening_chat_output": False,
    "enable_content_safety_chat_input": True,
    "enable_content_safety_chat_output": False,
    "chat_content_output_mode": "stream_then_check",
    "chat_content_scan_failure_action": "allow_unchecked",
}


def chat_content_form_updates(form_data, current_settings):
    """Old open forms must not reset controls added after the page was loaded."""
    return {
        key: (
            form_data.get(key) == "on" if isinstance(default, bool)
            else form_data.get(key, default)
        ) if form_data.get("chat_content_settings_present") == "1"
        else current_settings.get(key, default)
        for key, default in CHAT_CONTENT_FORM_DEFAULTS.items()
    }


@dataclass(frozen=True)
class ChatContentDecision:
    checkpoint: Literal["chat_input", "chat_output"]
    status: Literal["not_required", "passed", "findings", "not_checked"]
    decision: Literal["allow", "allow_unchecked", "block"]
    metadata: dict
    notice: str | None = None

    @property
    def blocked(self):
        return self.decision == "block"


def _timestamp():
    return datetime.now(timezone.utc).isoformat()


def enabled_chat_scanners(settings, checkpoint):
    if checkpoint not in CHECKPOINTS:
        raise ValueError("Invalid chat checkpoint.")
    return [
        scanner for scanner in SCANNERS
        # Withheld Content Screening never checks chat and never reads its policy.
        if (scanner != "content_screening" or screening_active())
        and settings.get(f"enable_{scanner}") is True
        and settings.get(
            f"enable_{scanner}_{checkpoint}",
            scanner == "content_safety" and checkpoint == "chat_input",
        ) is True
    ]


def _unchecked(scanner, code):
    return {
        "scanner": scanner, "status": "not_checked", "complete": False,
        "finding_count": 0, "error_code": code,
    }


def evaluate_chat_content(
    text, checkpoint, settings, *, baseline_loader=None, safety_client=None,
    model_evaluator=None, required_scanners=None, log=None,
):
    """Evaluate exactly this text; a known finding always overrides allow-on-error."""
    enabled = enabled_chat_scanners(settings, checkpoint)
    required = list(required_scanners) if required_scanners is not None else enabled
    if any(scanner not in SCANNERS for scanner in required) or len(set(required)) != len(required):
        raise ValueError("Invalid chat scanners.")
    if not isinstance(text, str):
        raise ScreeningValidationError("Chat content must be text.")
    try:
        fingerprint = text_fingerprint(text)
    except UnicodeError:
        raise ScreeningValidationError("Chat text must contain valid Unicode.") from None
    if not required or not text.strip():
        return ChatContentDecision(checkpoint, "not_required", "allow", {})

    results = []
    for scanner in required:
        if scanner not in enabled:
            results.append(_unchecked(scanner, "chat_scanner_disabled"))
            continue
        if scanner == "content_screening":
            try:
                baseline = baseline_loader() if callable(baseline_loader) else None
                if not isinstance(baseline, dict):
                    results.append(_unchecked(scanner, "screening_policy_unavailable"))
                    continue
                policy = compose_policy(baseline)
                if not policy_is_active(policy):
                    results.append(_unchecked(scanner, "screening_policy_empty"))
                    continue
                inspection = inspect_text_units(
                    [ContentUnit("chat-text", text, {"kind": "chat_text"})],
                    policy, model_evaluator=model_evaluator,
                )
                complete = inspection.status in ("pass", "findings") and inspection.error_code is None
                results.append({
                    "scanner": scanner,
                    "status": "findings" if inspection.findings else "passed" if complete else "not_checked",
                    "complete": complete,
                    "finding_count": len(inspection.findings),
                    "policy_fingerprint": policy["fingerprint"],
                    "error_code": inspection.error_code,
                    "categories": sorted({finding.category for finding in inspection.findings}),
                    "rule_ids": sorted({finding.rule_id for finding in inspection.findings})[:100],
                    "coverage": {
                        "units_total": inspection.units_total,
                        "required_windows": sum(item.get("required_windows", 0) for item in inspection.detectors),
                        "completed_windows": sum(item.get("completed_windows", 0) for item in inspection.detectors),
                    },
                })
            except Exception as error:
                results.append(_unchecked(scanner, "screening_check_failed"))
                if log:
                    log(scanner, "screening_check_failed", type(error).__name__)
        else:
            try:
                analysis = analyze_content_safety_text(text, safety_client, settings=settings)
                results.append({
                    "scanner": scanner, "status": analysis.status, "complete": analysis.complete,
                    "finding_count": sum(
                        item["severity"] >= item.get(
                            "threshold",
                            get_content_safety_category_threshold(settings, item.get("category")),
                        )
                        for item in analysis.categories
                    )
                    + analysis.blocklist_match_count,
                    "categories": analysis.categories,
                    "blocklist_match_count": analysis.blocklist_match_count,
                    "error_code": analysis.error_code,
                    "coverage": {
                        "required_windows": analysis.required_windows,
                        "completed_windows": analysis.completed_windows,
                    },
                })
            except Exception as error:
                results.append(_unchecked(scanner, "content_safety_check_failed"))
                if log:
                    log(scanner, "content_safety_check_failed", type(error).__name__)

    for result in results:
        if not result["complete"] and log:
            log(result["scanner"], result.get("error_code") or "chat_check_incomplete", None)
    findings = any(result["finding_count"] for result in results)
    complete = all(result["complete"] for result in results)
    status = "findings" if findings else "passed" if complete else "not_checked"
    decision = (
        "block" if findings or not complete and settings.get("chat_content_scan_failure_action") == "block"
        else "allow" if complete else "allow_unchecked"
    )
    metadata = {
        "schema_version": 1, "checkpoint": checkpoint,
        "origin": "user" if checkpoint == "chat_input" else "assistant",
        "status": status, "complete": complete, "decision": decision,
        "content_fingerprint": fingerprint,
        "attempted_at": _timestamp(), "scanners": results,
    }
    notice = None
    if decision == "block":
        if checkpoint == "chat_output":
            notice = REMOVED_REPLY_MESSAGE if findings else UNCHECKED_REPLY_MESSAGE
        elif not findings:
            notice = UNCHECKED_INPUT_MESSAGE
        elif any(item["scanner"] == "content_safety" and item["finding_count"] for item in results):
            safety = next(item for item in results if item["scanner"] == "content_safety")
            triggered = [
                item for item in safety.get("categories", [])
                if item["severity"] >= item.get(
                    "threshold",
                    get_content_safety_category_threshold(settings, item.get("category")),
                )
            ]
            reasons = [
                f"{get_content_safety_category_label(item.get('category'))} severity >= "
                f"{item.get('threshold', get_content_safety_category_threshold(settings, item.get('category')))}"
                for item in triggered
            ] or ["Content Safety policy violation"]
            notice = build_content_safety_violation_message(
                settings, reasons, triggered, [],
            )
        else:
            notice = BLOCKED_INPUT_MESSAGE
    return ChatContentDecision(checkpoint, status, decision, metadata, notice)


def _request_context():
    # Background Flask request copies share this server-owned environ, not client JSON.
    from flask import has_request_context, request

    if not has_request_context():
        return None
    return request.environ.setdefault(CHECK_CONTEXT_KEY, {"inputs": {}, "messages": {}})


def content_settings_fingerprint(settings):
    """The hash of every setting a chat content check reads: its scanners, modes and thresholds."""
    return hash_payload({
        key: value for key, value in settings.items()
        if key.startswith(("enable_content_", "chat_content_", "content_safety_"))
    })


def check_chat_content(text, checkpoint, *, user_id, settings=None, required_scanners=None):
    """Wire application dependencies only for a checkpoint that is actually enabled."""
    if settings is None:
        from functions_settings import get_settings

        settings = get_settings()
    enabled = enabled_chat_scanners(settings, checkpoint)
    if not enabled and required_scanners is None:
        return ChatContentDecision(checkpoint, "not_required", "allow", {})
    from functions_appinsights import log_event

    context = _request_context()
    settings_fingerprint = content_settings_fingerprint(settings)
    try:
        content_fingerprint = text_fingerprint(text)
    except (UnicodeError, ScreeningValidationError):
        log_event(
            "[CHAT_CONTENT_CHECKS] Invalid chat text was rejected.",
            extra={"checkpoint": checkpoint}, level=logging.WARNING,
        )
        raise ScreeningValidationError("Chat text must contain valid Unicode.") from None
    cache_key = (str(user_id), checkpoint, content_fingerprint, settings_fingerprint)
    if checkpoint == "chat_input" and context is not None and required_scanners is None:
        cached = context["inputs"].get(cache_key)
        if cached is not None:
            return cached

    def baseline_loader():
        from content_screening.repository import get_repository

        document = get_repository().get_policy("global", "global")
        return document["policy"] if document else None

    def log_failure(scanner, code, error_type):
        log_event(
            "[CHAT_CONTENT_CHECKS] Required chat check did not complete.",
            extra={"scanner": scanner, "checkpoint": checkpoint, "code": code, "error_type": error_type},
            level=logging.WARNING,
        )

    safety_client = None
    if "content_safety" in enabled:
        from config import CLIENTS

        safety_client = CLIENTS.get("content_safety_client")
    result = evaluate_chat_content(
        text, checkpoint, settings,
        baseline_loader=baseline_loader, safety_client=safety_client,
        required_scanners=required_scanners, log=log_failure,
    )
    if result.metadata:
        result.metadata["actor_user_id"] = str(user_id)
    if checkpoint == "chat_input" and context is not None and required_scanners is None:
        context["inputs"][cache_key] = result
    return result


# Model-written text shown to the person outside a reply (from 1.0.195). In check-before-display
# mode it passes the check a reply passes, once, where it is saved; the decision is kept on the
# item's own record as ``display_check`` and read again wherever the item is served.
DISPLAY_TEXT_KINDS = ("agent_question",)
DISPLAY_CHECK_SCHEMA_VERSION = 1
DISPLAY_CHECK_STATES = ("shown", "withheld")
DISPLAY_CHECK_REASONS = ("findings", "not_checked")
# The parts of a saved question the application writes; everything else in it the agent wrote.
_APPLICATION_QUESTION_FIELDS = frozenset({
    "elicitation_id", "contract_version", "run_id", "revision", "turn_id",
})


@dataclass(frozen=True)
class DisplayTextDecision:
    """``state`` is shown, withheld or not_required; ``reason`` is set only when withheld.

    ``stamp`` is what the item's record keeps (``None`` outside the mode), ``checked`` says
    whether this call ran the scanners, and ``result`` is that check, kept private.
    """
    state: Literal["shown", "withheld", "not_required"]
    reason: Literal["findings", "not_checked"] | None = None
    stamp: dict | None = None
    checked: bool = False
    result: ChatContentDecision | None = None

    @property
    def notice(self):
        """The withheld notice a removed reply shows, for the same two reasons."""
        if self.state != "withheld":
            return None
        return REMOVED_REPLY_MESSAGE if self.reason == "findings" else UNCHECKED_REPLY_MESSAGE


def display_check_required(settings):
    """The two conditions under which a reply is checked before display, read as a reply reads them."""
    return (
        settings.get("chat_content_output_mode") == "check_before_display"
        and bool(enabled_chat_scanners(settings, "chat_output"))
    )


def _text_units(value, units):
    # Every name and string, in order: what is shown is read from these, whichever field it is.
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                units.append(key)
            _text_units(item, units)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _text_units(item, units)
    elif isinstance(value, str):
        units.append(value)


def display_text_units(kind, document):
    """Every string the model wrote in one item, in order, read by the item's typed shape.

    No field is chosen by its content. For a question, every top-level field the application
    does not write is read whole, names included, so a field added later cannot be shown
    unchecked.
    """
    if kind not in DISPLAY_TEXT_KINDS:
        raise ValueError("Invalid display text kind.")
    if not isinstance(document, dict):
        raise ValueError("Display text must be a document.")
    units = []
    for key, value in document.items():
        if key in _APPLICATION_QUESTION_FIELDS:
            continue
        _text_units(value, units)
    return [unit for unit in units if unit.strip()]


def public_display_check(stamp):
    """What the page is told of a saved decision: its state, its reason and the notice."""
    if not isinstance(stamp, dict) or stamp.get("state") not in DISPLAY_CHECK_STATES:
        return None
    if stamp["state"] == "shown":
        return {"state": "shown"}
    reason = stamp.get("reason") if stamp.get("reason") in DISPLAY_CHECK_REASONS else "not_checked"
    return {
        "state": "withheld", "reason": reason,
        "notice": REMOVED_REPLY_MESSAGE if reason == "findings" else UNCHECKED_REPLY_MESSAGE,
    }


def _saved_decision(stamp, kind, content_fingerprint, settings_fingerprint):
    if (
        not isinstance(stamp, dict) or stamp.get("schema_version") != DISPLAY_CHECK_SCHEMA_VERSION
        or stamp.get("kind") != kind or stamp.get("state") not in DISPLAY_CHECK_STATES
        or stamp.get("content_fingerprint") != content_fingerprint
        or stamp.get("settings_fingerprint") != settings_fingerprint
    ):
        return None
    reason = stamp.get("reason") if stamp["state"] == "withheld" else None
    if stamp["state"] == "withheld" and reason not in DISPLAY_CHECK_REASONS:
        return None
    return DisplayTextDecision(stamp["state"], reason, deepcopy(stamp))


def check_display_text(kind, document, *, user_id, settings=None, stamp=None):
    """Check model-written text shown outside a reply, as a reply is checked.

    Outside check-before-display mode this returns ``not_required`` and nothing is kept. In the
    mode, a saved ``stamp`` for the same text and the same content settings is the decision,
    with no scanner call; otherwise the text is checked once by ``check_chat_content`` at the
    reply's checkpoint, so its scanners, failure action and private record apply unchanged.
    """
    if settings is None:
        from functions_settings import get_settings

        settings = get_settings()
    if not display_check_required(settings):
        return DisplayTextDecision("not_required")
    joined = "\n".join(display_text_units(kind, document))
    try:
        content_fingerprint = text_fingerprint(joined)
    except UnicodeError:
        raise ScreeningValidationError("Display text must contain valid Unicode.") from None
    settings_fingerprint = content_settings_fingerprint(settings)
    saved = _saved_decision(stamp, kind, content_fingerprint, settings_fingerprint)
    if saved is not None:
        return saved
    result = check_chat_content(joined, "chat_output", user_id=user_id, settings=settings)
    withheld = result.blocked
    reason = ("findings" if result.status == "findings" else "not_checked") if withheld else None
    decision_stamp = {
        "schema_version": DISPLAY_CHECK_SCHEMA_VERSION, "kind": kind,
        "state": "withheld" if withheld else "shown", "reason": reason,
        "content_fingerprint": content_fingerprint, "settings_fingerprint": settings_fingerprint,
        "checked_at": _timestamp(), CHECK_METADATA: deepcopy(result.metadata),
    }
    from functions_appinsights import log_event

    log_event(
        "[CHAT_CONTENT_CHECKS] Model-written display text was checked.",
        extra={
            "display_text_kind": kind, "display_state": decision_stamp["state"],
            "display_reason": reason, "check_status": result.status,
            "text_unit_count": len(display_text_units(kind, document)),
        },
        level=logging.WARNING if withheld else logging.INFO,
    )
    return DisplayTextDecision(decision_stamp["state"], reason, decision_stamp, True, result)


def attach_chat_check(message, result):
    if result.status != "not_required":
        message.setdefault("metadata", {})[CHECK_METADATA] = deepcopy(result.metadata)
        message["metadata"]["content_moderation"] = {
            "revision": result.metadata.get("attempted_at"),
        }
    return message


def orchestration_input_text(message, answered_questions):
    parts = [str(message or "")]
    for question in answered_questions or []:
        answer = question.get("answer") if isinstance(question, dict) else None
        if answer is not None:
            parts.append(answer if isinstance(answer, str) else json.dumps(answer, sort_keys=True, ensure_ascii=False))
    return "\n\n".join(parts)


def blocked_chat_payload(result, *, conversation_id=None, message_id=None):
    return {
        "done": True, "blocked": True, "role": "safety", "replace_content": True,
        "reply": result.notice, "content": result.notice, "full_content": result.notice,
        "conversation_id": conversation_id, "message_id": message_id,
        "hybrid_citations": [], "web_search_citations": [], "agent_citations": [], "m365_citations": [],
    }


def retract_message_content(message, result):
    """Return an ordinary-history replacement without rejected content or derived links."""
    previous = message.get("metadata") or {}
    metadata = {key: deepcopy(previous[key]) for key in SAFE_METADATA_FIELDS if key in previous}
    metadata[CHECK_METADATA] = deepcopy(result.metadata)
    orchestration = previous.get("orchestration")
    if isinstance(orchestration, dict):
        metadata["orchestration"] = {
            key: deepcopy(orchestration[key])
            for key in ("run_id", "turn_id", "attempt_index", "retry_of_run_id", "status", "outcome")
            if key in orchestration
        }
    metadata["content_moderation"] = {
        "removed": True, "revision": result.metadata.get("attempted_at") or _timestamp(),
    }
    safe = {key: deepcopy(message[key]) for key in SAFE_MESSAGE_FIELDS if key in message}
    safe.update({
        "role": "safety", "content": result.notice, "metadata": metadata, "augmented": False,
        **{key: [] for key in ANSWER_FIELDS},
    })
    return safe


def prepare_checked_reply(message, *, user_id, settings=None):
    """Check before normal reply persistence and remember the authoritative transport form."""
    if message.get("role") != "assistant" or not isinstance(message.get("content"), str):
        return message
    result = check_chat_content(
        message["content"], "chat_output", user_id=user_id, settings=settings,
    )
    if result.status == "not_required":
        return message
    if result.blocked:
        replacement = retract_message_content(message, result)
        message.clear()
        message.update(replacement)
    else:
        attach_chat_check(message, result)
    context = _request_context()
    if context is not None and message.get("id"):
        context["messages"][message["id"]] = deepcopy(message)
    return message


def remember_checked_reply(message):
    context = _request_context()
    if context is not None and message.get("id"):
        context["messages"][message["id"]] = deepcopy(message)
    return message


def strip_private_chat_checks(value, *, metadata=False):
    """Keep failure diagnostics out of public JSON, SSE, inspectors, and exports."""
    if isinstance(value, dict):
        return {
            key: strip_private_chat_checks(item, metadata=key == "metadata")
            for key, item in value.items() if not (metadata and key == CHECK_METADATA)
        }
    if isinstance(value, list):
        return [strip_private_chat_checks(item) for item in value]
    return value


def public_chat_payload(payload):
    """A terminal replacement must beat any accumulated text and stale caller variables."""
    if not isinstance(payload, dict):
        return strip_private_chat_checks(payload)
    context = _request_context()
    message = context["messages"].get(payload.get("message_id")) if context is not None else None
    result = dict(payload)
    if message is not None:
        result.update({
            "full_content": message["content"], "replace_content": True, "role": message["role"],
            "metadata": message.get("metadata", {}),
        })
        for key in ("reply", "content", "partial_content"):
            if key in result:
                result[key] = message["content"]
        if message["role"] == "safety":
            result = {
                key: result[key] for key in (
                    "conversation_id", "conversation_title", "conversation_kind",
                    "message_id", "user_message_id", "request_id", "m365_pending_actions",
                ) if key in result
            }
            result.update({
                "done": True, "blocked": True, "content": message["content"],
                "reply": message["content"], "full_content": message["content"],
                "role": "safety", "replace_content": True,
                "metadata": message.get("metadata", {}),
                "augmented": False, **{key: [] for key in ANSWER_FIELDS},
            })
    return strip_private_chat_checks(result)


def should_withhold_chat_event(payload, settings):
    if (
        settings.get("chat_content_output_mode") != "check_before_display"
        or not enabled_chat_scanners(settings, "chat_output")
        or not isinstance(payload, dict)
        or payload.get("done") or payload.get("error")
        or payload.get("auth_required") is True
        or payload.get("cancelled") or payload.get("canceled")
    ):
        return False
    if payload.get("type") in (
        "user_message_persisted", "conversation_metadata", "m365_pending_action",
        "m365_approval_required", "m365_sign_in_required",
    ):
        return False
    # A frame that stands for a wait on the person carries the typed wait the server built, not
    # reply text, so it is never held back (from 1.0.194; in run 23 an agent's question was
    # withheld and the turn ended with no form and no reply).
    if carries_person_wait(payload):
        return False
    return True
