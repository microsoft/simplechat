# functions_user_input.py
"""Actor-private questions on the existing expiring interaction checkpoint store."""

from copy import deepcopy
from dataclasses import dataclass
import json
import time
from typing import Callable

from azure.cosmos.exceptions import CosmosHttpResponseError

from agent_interaction_contracts import QuestionWithheld, UserInputRequired, UserInputError
from agent_execution_context import current_agent_execution, current_workflow_identity
from functions_action_credentials import _continuation, request_conversation
import functions_action_credential_state as state
from action_credential_contracts import ActionCredentialError
from functions_display_check import public_display_check
from functions_orchestration_person_fields import form_values


# How a form the server wrote before a step names what asks, and what the person can do with it.
STEP_FIELDS_FORM = "step_fields"
STEP_FIELDS_AUTHOR = "This reply"
STEP_FIELDS_CHOICES = ("answer", "continue_without", "stop")


@dataclass(frozen=True)
class UserInputServices:
    normalize_question: Callable
    normalize_answer: Callable
    # The chat content check of model-written text (from 1.0.195). Injected: the check reads the
    # application's settings, and the credential modules import this module.
    check_display_text: Callable
    capture_citations: Callable | None = None


_services = None


def configure_user_input(services):
    global _services
    _services = services


def services():
    if _services is None:
        raise UserInputError("input_unavailable", 503, rule="services_not_configured")
    return _services


def safe_request(item):
    """The one projection of a saved question. A question whose text the content check
    withheld is served without it: ``display`` says so, with the notice (from 1.0.195)."""
    context = request_conversation(item)
    display = public_display_check(item.get("display_check"))
    return {
        "id": item["id"], "revision": 1,
        "actor_id": item["user_id"],
        "conversation_id": context.get("credential_visible_conversation_id", item["conversation_id"]),
        "conversation_kind": context.get("credential_conversation_kind", "personal"),
        **({"question": deepcopy(item["question"])} if not question_withheld(item) else {}),
        **({"display": display} if display else {}),
        "status": item["status"],
        "cancel_requested": bool(item.get("cancel_requested")),
        "agent_name": item["agent_name"],
        # A form the server wrote before a step (from 1.0.268): the finished results it concerns,
        # each opened on demand, and that the person may go on without answering.
        **({"form": STEP_FIELDS_FORM, "about": deepcopy(item["field_request"]["about"]),
            "choices": list(STEP_FIELDS_CHOICES)} if item.get("field_request") else {}),
        **({"submission_id": item["submission_id"], "response": deepcopy(item["response"])}
           if item.get("submission_id") else {}),
        **{key: item["continuation"][key] for key in ("run_id", "turn_id", "step_id")
           if item["continuation"].get(key)},
    }


def question_withheld(item):
    """Whether the content check withheld this saved question's text from the person."""
    return (public_display_check(item.get("display_check")) or {}).get("state") == "withheld"


def checked_request(user_id, item, record_incident):
    """The saved question with its content check as it stands now, for serving it.

    The decision saved with the question is used as is when its text and the content settings
    are unchanged. Otherwise the question is checked once more and the new decision saved; a
    record changed by another read at the same time keeps that read's decision. Outside
    check-before-display mode the question is served as it was saved (from 1.0.195).

    ``record_incident(user_id, item, stamp)`` records a finding as a chat content incident. The
    route passes it in: the credential modules import this module, so it imports no review owner.
    """
    decision = services().check_display_text(
        "agent_question", item["question"], user_id=user_id, stamp=item.get("display_check"),
    )
    if decision.state == "not_required":
        return {key: value for key, value in item.items() if key != "display_check"}
    if not decision.checked:
        return item
    if decision.state == "withheld" and decision.reason == "findings":
        record_incident(user_id, item, decision.stamp)
    try:
        return state.replace(user_id, item, {"display_check": decision.stamp}, item["_etag"])
    except ActionCredentialError:
        return {**item, "display_check": decision.stamp}


def read_request(user_id, request_id):
    item = state.read(user_id, request_id, record_type="user_input_request")
    request_conversation(item)
    return item


def pending_requests(user_id, conversation_ids, record_incident):
    result = []
    for conversation_id in conversation_ids:
        rows = state.container().query_items(
            query="SELECT c.id FROM c WHERE c.user_id = @user AND c.conversation_id = @conversation "
                  "AND c.record_type = 'user_input_request' AND c.status IN ('pending', 'answered', 'continuing') "
                  "AND c.expires_at > @now",
            parameters=[
                {"name": "@user", "value": user_id}, {"name": "@conversation", "value": conversation_id},
                {"name": "@now", "value": time.time()},
            ], partition_key=user_id,
        )
        for row in rows:
            result.append(safe_request(checked_request(user_id, read_request(user_id, row["id"]), record_incident)))
    return result


SPECIFICATION_MAX_BYTES = 32768
_JSON_KINDS = {list: "array", str: "string", int: "number", float: "number", bool: "boolean", type(None): "null"}


def specification_refusal(rule, **detail):
    """A fault in the specification a question's author wrote, which that author can correct.

    ``detail`` says where in indexes, counts, limits and closed codes, never the question's text.
    """
    return UserInputError("input_invalid", 400, rule=rule, detail=detail, in_specification=True)


def question_run_state():
    """How a run stood when its agent was given, or called, the question function.

    Flags and closed codes for logs. A refusal names the one condition that failed; these say
    whether the run had the state that condition reads, so a run that lost it can be told from
    a run that never had it.
    """
    frame, descriptor = current_agent_execution(), _continuation.get()
    continuation = descriptor if isinstance(descriptor, dict) else {}
    mode = continuation.get("mode")
    return {
        "agent_execution_present": frame is not None,
        "continuation_present": descriptor is not None,
        "continuation_mode": mode if isinstance(mode, str) else None,
        "continuation_resumed": bool(continuation.get("resume")),
        "continuation_allows_questions": bool(continuation.get("user_input_enabled")),
        "request_allows_questions": bool(getattr(getattr(frame, "identity", None), "supports_user_input", False)),
        "agent_depth": getattr(frame, "depth", None),
    }


def request_user_input(specification, call_id):
    frame, descriptor = current_agent_execution(), _continuation.get()
    # Each condition is named, because they all end the same way for the person asking.
    not_interactive = (
        "agent_execution_missing" if not frame else
        "continuation_missing" if not descriptor else
        "user_input_not_enabled" if not descriptor.get("user_input_enabled") else
        "tool_call_id_missing" if not call_id else
        "continuation_mode_unsupported" if descriptor.get("mode") not in {"chat", "orchestration"} else
        None
    )
    if not_interactive:
        raise UserInputError("input_not_interactive", rule=not_interactive)
    if current_workflow_identity(frame.identity.user_id, frame.identity.conversation_id) is not None:
        raise UserInputError("input_not_interactive", rule="workflow_execution")
    if not isinstance(specification, str):
        raise specification_refusal("specification_not_text", expected_type="string")
    if len(specification.encode("utf-8")) > SPECIFICATION_MAX_BYTES:
        raise specification_refusal(
            "specification_too_large", specification_bytes=len(specification.encode("utf-8")),
            schema_limit=SPECIFICATION_MAX_BYTES,
        )
    try:
        spec = json.loads(specification)
    except (ValueError, TypeError) as error:
        # Where the text stopped being JSON; the parser's position is a count, not content.
        position = {
            name: getattr(error, attribute)
            for name, attribute in (
                ("json_error_position", "pos"), ("json_error_line", "lineno"), ("json_error_column", "colno"),
            )
            if type(getattr(error, attribute, None)) is int
        }
        raise specification_refusal("specification_not_json", **position) from error
    if type(spec) is not dict:
        raise specification_refusal(
            "specification_not_object", expected_type="object", specification_kind=_JSON_KINDS.get(type(spec), "other"),
        )
    user_id, conversation_id = frame.identity.user_id, frame.identity.conversation_id
    item_id = f"input_{state.key_for(descriptor['checkpoint_id'], call_id)}"
    fingerprint = state.key_for(spec)
    created = False
    try:
        item = read_request(user_id, item_id)
    except LookupError:
        question = services().normalize_question(spec, descriptor["checkpoint_id"])
        question.update(elicitation_id=item_id, turn_id=descriptor.get("turn_id", item_id), revision=1)
        # The question's text is the agent's; in check-before-display mode it passes the reply's
        # check before it is saved. Withheld, nothing is saved and the agent is told why.
        display = services().check_display_text("agent_question", question, user_id=user_id)
        if display.state == "withheld":
            raise QuestionWithheld(display)
        now = time.time()
        item = {
            "id": item_id, "record_type": "user_input_request",
            "conversation_id": conversation_id, "fingerprint": fingerprint,
            "question": question, "status": "pending", "continuation": deepcopy(descriptor),
            "agent_name": frame.caller.get("display_name") or frame.caller.get("name") or "Agent",
            "budget": {
                "attempts": frame.budget.attempts, "maximum": frame.budget.maximum,
                "root_id": frame.budget.root_id, "records": frame.budget.snapshot(),
            },
            "retained_agent_citations": [
                *descriptor.get("retained_agent_citations", []),
                *(services().capture_citations(frame) if services().capture_citations else []),
            ],
            "created_at": now, "expires_at": now + state.REQUEST_TTL, "ttl": state.REQUEST_TTL,
            **({"display_check": display.stamp} if display.stamp else {}),
        }
        try:
            item = state.create(user_id, item)
            created = True
        except CosmosHttpResponseError as error:
            if error.status_code != 409:
                raise
            item = read_request(user_id, item_id)
    if item["conversation_id"] != conversation_id:
        raise UserInputError("input_changed", rule="saved_request_conversation_differs")
    if item["fingerprint"] != fingerprint:
        raise UserInputError("input_changed", rule="saved_request_specification_differs")
    if item["status"] in {"answered", "continuing", "completed"}:
        response, context = services().normalize_answer(
            item["question"], item["response"], item.get("answer_context"), user_id, conversation_id,
        )
        return json.dumps({"response": response, "context": context}, ensure_ascii=True)
    if item["status"] != "pending":
        raise UserInputError("input_closed", rule="saved_request_closed")
    raise UserInputRequired(safe_request(item), created=created)


class FieldAnswerError(UserInputError):
    """A value its field cannot hold. ``public_message`` is the server's own sentence for the person."""

    def __init__(self, message):
        super().__init__("input_invalid", 400, rule="field_value_invalid")
        self.public_message = message


def request_step_fields(question, entry, descriptor, *, about, user_id, conversation_id, before_save):
    """Save the form the server wrote before a step. Returns ``(item, created)`` (from 1.0.268).

    It is the same actor-private question an agent's form is, under an id made of what it asks,
    so raising it again finds it. ``before_save(request_id, expires_at)`` runs before it is saved:
    the run records the form first, and a page never shows one its run does not know.
    """
    item_id = "input_" + state.key_for(
        descriptor["checkpoint_id"], STEP_FIELDS_FORM, [point["key"] for point in entry["points"]],
    )
    try:
        item = state.read(user_id, item_id, record_type="user_input_request", allow_expired=True)
    except LookupError:
        item = None
    if item is not None:
        before_save(item_id, item["expires_at"])
        return item, False
    question = services().normalize_question(question, descriptor["checkpoint_id"])
    question.update(elicitation_id=item_id, turn_id=descriptor.get("turn_id", item_id), revision=1)
    # Its words are the server's, but it names the plan's steps, whose titles a model wrote.
    display = services().check_display_text("agent_question", question, user_id=user_id)
    if display.state == "withheld":
        raise QuestionWithheld(display)
    now = time.time()
    expires_at = now + state.REQUEST_TTL
    before_save(item_id, expires_at)
    return state.create(user_id, {
        "id": item_id, "record_type": "user_input_request", "conversation_id": conversation_id,
        "fingerprint": state.key_for(question["requested_schema"]), "question": question, "status": "pending",
        "continuation": deepcopy(descriptor), "agent_name": STEP_FIELDS_AUTHOR,
        "field_request": {"points": deepcopy(entry["points"]), "about": deepcopy(about)},
        "created_at": now, "expires_at": expires_at, "ttl": state.REQUEST_TTL,
        **({"display_check": display.stamp} if display.stamp else {}),
    }), True


def read_field_form(user_id, request_id):
    """A form the server wrote, its time to answer passed or not; None once it is deleted."""
    try:
        return state.read(user_id, request_id, record_type="user_input_request", allow_expired=True)
    except LookupError:
        return None


def close_field_form(user_id, request_id):
    """Withdraw a form nothing waits for any more. An answered one is left as it is."""
    item = read_field_form(user_id, request_id)
    if item is not None and item["status"] in {"pending", "answered"}:
        state.replace(user_id, item, {"status": "cancelled"}, item["_etag"])


def answer_request(user_id, request_id, body):
    item = read_request(user_id, request_id)
    if (
        type(body) is not dict or set(body) != {"revision", "submission_id", "response", "context"}
        or type(body["revision"]) is not int or body["revision"] != 1
        or not isinstance(body["submission_id"], str) or not 1 <= len(body["submission_id"]) <= 200
    ):
        raise UserInputError("input_invalid", 400)
    if question_withheld(item) and (
        type(body["response"]) is not dict or body["response"].get("action") != "cancel"
    ):
        # A question the person could not read is cancelled, never answered.
        raise UserInputError("input_changed", rule="question_withheld")
    response, context = services().normalize_answer(
        item["question"], body["response"], body["context"], user_id, item["conversation_id"],
    )
    if item.get("field_request") and response["action"] == "accept":
        _values, problem = form_values(item["field_request"]["points"], response["content"])
        if problem is not None:
            raise FieldAnswerError(problem)
    fingerprint = state.key_for(response, context)
    if item["status"] != "pending":
        if item.get("submission_id") == body["submission_id"] and item.get("answer_fingerprint") == fingerprint:
            return item
        raise UserInputError("input_changed")
    return state.replace(user_id, item, {
        "response": response, "answer_context": context,
        "submission_id": body["submission_id"], "answer_fingerprint": fingerprint,
        "status": "cancelled" if response["action"] == "cancel" else "answered",
    }, item["_etag"])


def finish_request(user_id, request_id, claim, status, outcome=None):
    current = read_request(user_id, request_id)
    if current["status"] != "continuing" or current.get("continuation_claim") != claim:
        raise UserInputError("input_changed")
    return state.replace(user_id, current, {
        "status": status, **({"outcome": outcome} if outcome is not None else {}),
    }, current["_etag"])


def stop_request(user_id, request_id, submission_id):
    """The owner can stop their interaction without reopening a revoked source."""
    item = state.read(user_id, request_id, record_type="user_input_request")
    if not isinstance(submission_id, str) or not submission_id or item.get("submission_id") != submission_id:
        raise UserInputError("input_changed")
    if item["continuation"].get("mode") != "chat":
        raise UserInputError("input_invalid", 400)
    if item["status"] in {"completed", "failed", "cancelled", "superseded"} or item.get("cancel_requested"):
        return item
    if item["status"] not in {"answered", "continuing"}:
        raise UserInputError("input_changed")
    return state.replace(user_id, item, {
        "cancel_requested": True,
        "status": "cancelled" if item["status"] == "answered" else "continuing",
    }, item["_etag"])
