# route_backend_action_credentials.py
"""Credential-only interaction API. General workspace authoring stays unchanged."""

from functools import wraps
import hashlib
import hmac
import logging
from datetime import datetime, timezone

from flask import Response, jsonify, request, session, stream_with_context

from action_credential_contracts import ActionCredentialError, ActionCredentialsRequired
from agent_interaction_contracts import AgentInteractionRequired
from action_runtime_contracts import ActionRecoveryError
from functions_action_recovery import check_chat_actions, read_recovery, report_action_failure
from functions_authentication import get_current_user_id, login_required, user_required
from functions_appinsights import log_event, workflow_log_context
from functions_chat_turn_end import end_turn_with_failure_reply
from functions_interaction_csrf import get_interaction_csrf_token as _csrf_token
from functions_person_wait import interaction_person_wait, waiting_frames
from functions_person_wait_alerts import alert_person_wait, close_person_wait_alerts
from functions_action_credentials import (
    authorize_conversation, authorize_request, credential_continuation, credential_services,
    pending_execution_ids, request_conversation, safe_request, submit_credentials,
)
import functions_action_credential_state as state
from swagger_wrapper import swagger_route, get_auth_security


CONTINUATION_FAILURE_CODES = frozenset({
    "credential_execution_changed", "credential_checkpoint_changed", "credential_request_changed",
    "credential_continuation_unavailable", "credential_request_closed", "credentials_unavailable",
    "action_credentials_required", "trusted_origin_required",
})


def _log_continuation_failure(error, item, stage):
    code = error.code if isinstance(error, ActionCredentialError) else None
    log_event("[PLUGINS] Credential continuation stopped.", level=logging.WARNING, extra={
        **workflow_log_context(conversation_id=item["conversation_id"], turn_id=item["id"]),
        "stage": stage, "error_type": type(error).__name__,
        "failure_code": code if code in CONTINUATION_FAILURE_CODES else "credentials_unavailable",
    })


def _body(fields):
    expected = session.get("action_credentials_csrf_token") or ""
    supplied = request.headers.get("X-CSRFToken") or ""
    if not expected or not hmac.compare_digest(expected, supplied):
        raise ActionCredentialError("credential_csrf_invalid", 403)
    if request.content_length is not None and request.content_length > 32768:
        raise ActionCredentialError("invalid_request", 400)
    value = request.get_json(silent=True)
    if type(value) is not dict or set(value) != fields:
        raise ActionCredentialError("invalid_request", 400)
    if type(value.get("expected_etag")) is not str or not value["expected_etag"]:
        raise ActionCredentialError("invalid_request", 400)
    return value


def _credential_boundary(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            response = function(*args, **kwargs)
        except (PermissionError, LookupError):
            response = jsonify({"error": "Credential request not found.", "code": "not_found"}), 404
        except ActionCredentialError as error:
            response = jsonify({"error": "Refresh the credential request and try again.", "code": error.code}), error.status_code
        except Exception as error:
            # No payloads, provider text, or exception tracebacks at this secret-bearing boundary.
            log_event("[PLUGINS] Credential interaction failed.", extra={"error_type": type(error).__name__})
            response = jsonify({"error": "Action credentials could not be saved or resumed.", "code": "credentials_unavailable"}), 503
        from flask import make_response

        result = make_response(response)
        result.headers["Cache-Control"] = "no-store"
        result.headers["Pragma"] = "no-cache"
        return result
    return guarded


def _recovery_boundary(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            response = function(*args, **kwargs)
        except ActionRecoveryError:
            response = jsonify({"error": "Action recovery changed or expired. Recheck the selected agent."}), 409
        except (PermissionError, LookupError):
            response = jsonify({"error": "This action recovery is unavailable."}), 404
        except ActionCredentialError as error:
            response = jsonify({"error": "Refresh action recovery and try again."}), error.status_code
        except (TypeError, ValueError):
            response = jsonify({"error": "Invalid action recovery request."}), 400
        except Exception as error:
            log_event("[PLUGINS] Action recovery could not be completed.",
                      extra={"error_type": type(error).__name__}, level=logging.WARNING)
            response = jsonify({"error": "Action recovery could not be confirmed. Recheck or retry."}), 503
        from flask import make_response

        result = make_response(response)
        result.headers["Cache-Control"] = "no-store"
        result.headers["Pragma"] = "no-cache"
        return result
    return guarded


def _recovery_body(fields):
    expected = session.get("action_credentials_csrf_token") or ""
    supplied = request.headers.get("X-CSRFToken") or ""
    if not expected or not hmac.compare_digest(expected, supplied):
        raise ActionCredentialError("credential_csrf_invalid", 403)
    if request.content_length is None or request.content_length > state.MAX_CHECKPOINT_BYTES:
        raise ValueError("Invalid request size.")
    body = request.get_json(silent=True)
    if type(body) is not dict or set(body) != fields:
        raise ValueError("Invalid request.")
    return body


def _finish_request(user_id, request_id, claim, status, record_type="credential_request"):
    current = state.read(user_id, request_id, record_type=record_type)
    if current["status"] == "continuing" and current.get("continuation_claim") == claim:
        state.replace(user_id, current, {"status": status}, current["_etag"])


def finish_chat_turn_wait(item, user_id, end_state, event=None):
    """The chat turn that waited on this request ends as its continuation did (from 1.0.194).

    ``end_state`` is the turn's end: completed, failed, or interrupted when the person stopped it.
    ``event`` is the interaction the continuation stopped on, when it stopped for the person
    again. Returns the frames that continuation sends for it: the interaction frame with its
    typed wait and the waiting frame. The alert for the ended wait is removed. Never raises:
    the saved answer is not undone by a status write.
    """
    waiting = None
    try:
        # Storage and the chat route are composed only after runtime initialization, as in the
        # continuations below. Inside the guard: a missing one is logged like any other failure.
        from config import cosmos_conversation_handoffs_container, cosmos_messages_container
        from functions_chat_retry import end_chat_turn_wait
        from functions_personal_conversation_access import _authorize_personal_conversation_access

        context = request_conversation(item)
        visible_id = context.get("credential_visible_conversation_id", item["conversation_id"])
        _record, waiting = end_chat_turn_wait(
            cosmos_conversation_handoffs_container, cosmos_messages_container,
            actor_id=user_id, conversation_id=item["conversation_id"],
            destination_ids=(item["conversation_id"], visible_id), request_id=item["id"],
            state=end_state, next_event=event,
            authorize=lambda: _authorize_personal_conversation_access(user_id, item["conversation_id"]),
        )
        # The ended wait's alert goes; a new wait gets its own below.
        close_person_wait_alerts(request_id=item["id"])
        if event is not None and waiting is None:
            # No saved turn waits on this request: the new wait belongs to the conversation.
            waiting = interaction_person_wait(event, subject_type="chat_turn", subject_id=item["conversation_id"])
        if waiting is not None and context.get("credential_conversation_kind", "personal") == "personal":
            alert_person_wait(
                user_id, waiting, link_url=f"/chats?conversationId={visible_id}",
            )
    except Exception as error:
        log_event("[PLUGINS] The waiting turn's end could not be recorded.", level=logging.WARNING, extra={
            "stage": "chat_turn_wait_end", "error_type": type(error).__name__,
        })
    return waiting_frames(event, waiting) if event is not None and waiting is not None else (
        [event] if event is not None else []
    )


class _CredentialExecution:
    """Complete interaction state on the durable worker, not the browser socket."""

    def __init__(self, execution, item, user_id):
        self.execution, self.item, self.user_id = execution, item, user_id

    def execute(self, **kwargs):
        try:
            yield from self.execution.execute(**kwargs)
        finally:
            try:
                status = self.execution.credential_continuation_status(self.item)
                _finish_request(
                    self.user_id, self.item["id"], self.item["continuation_claim"], status,
                    record_type=self.item.get("record_type", "credential_request"),
                )
            except Exception as error:
                log_event("[PLUGINS] Credential continuation outcome could not be confirmed.", level=logging.WARNING, extra={
                    **workflow_log_context(
                        run_id=self.item["continuation"]["run_id"], conversation_id=self.item["conversation_id"],
                        step_id=self.item["continuation"]["step_id"],
                    ),
                    "stage": "credential_continuation_finalization", "error_type": type(error).__name__,
                })
                raise

    def close(self):
        return self.execution.close()


def _orchestration_continue(item, user_id):
    from agent_execution_context import capture_execution_identity
    from config import cosmos_messages_container
    from functions_settings import get_settings
    from functions_orchestration_continuation import ContinuationCheckpoints, claim_run_continuation
    from functions_orchestration_execution import prepare_harness_execution
    from functions_orchestration_attempt_follow import _follow_attempt, request_driver
    from functions_orchestration_attempt_inputs import _conversation_context_for_run, _request_identity
    from functions_orchestration_progress import reactive_loop_enabled
    from route_backend_orchestration import _attempt_hooks, _stream_execution

    conversation_id, run_id = item["conversation_id"], item["continuation"]["run_id"]
    owned = claim_run_continuation(
        run_id, user_id, conversation_id,
        authorize=lambda: request_conversation(item),
        message_container=cosmos_messages_container,
        **({"input_request_id": item["id"]} if item.get("record_type") == "user_input_request"
           else {"credential_request_id": item["id"]}),
    )
    if owned is None:
        raise ActionCredentialError("credential_execution_busy")
    record, lease = owned
    try:
        settings = get_settings()
        snapshot = _conversation_context_for_run(record, user_id, settings)
        record = {**record, "conversation_context": snapshot}
        # Harness initialization reacquires current capability/source permissions.
        execution = prepare_harness_execution(
            record, settings=settings, identity_context=_request_identity(user_id),
            execution_identity=capture_execution_identity(user_id, conversation_id),
            lease=lease, checkpoint_factory=ContinuationCheckpoints,
        )
        # The attempt an answer continues is followed as one its request started (from 1.0.426).
        _follow_attempt(
            execution, run_id=run_id, conversation_id=conversation_id, user_id=user_id,
            settings=settings, followed=reactive_loop_enabled(settings), driver=request_driver(),
        )
        after, terminal = _attempt_hooks(run_id, conversation_id, user_id, settings)
    except BaseException:
        lease.close()
        raise
    return _stream_execution(
        _CredentialExecution(execution, item, user_id),
        run_id=run_id, conversation_id=conversation_id, settings=settings,
        after=after, terminal=terminal,
    )


def _chat_continue(item, user_id):
    from agent_execution_context import AgentExecutionFrame, DelegationBudget, agent_execution, capture_execution_identity
    from agent_delegation_runtime import _build_local_agent, close_agent_resources
    from functions_agent_delegation import resolve_delegation_agent
    from functions_settings import get_settings
    from functions_action_credential_continuation import invoke_credential_agent
    from route_backend_chats import _persist_screened_assistant
    from functions_orchestration_events import serialize_sse
    import asyncio

    descriptor = {**item["continuation"], "resume": True}
    stage = "credential_checkpoint_validation"
    try:
        checkpoint = state.read(user_id, descriptor["checkpoint_id"], record_type="credential_checkpoint")
        if checkpoint["conversation_id"] != item["conversation_id"] or "root" not in checkpoint["value"]:
            raise ActionCredentialError("credential_checkpoint_changed")
        stage = "credential_reconstruction"
        identity = capture_execution_identity(user_id, item["conversation_id"])
        settings = get_settings()
        target = resolve_delegation_agent(descriptor["agent_reference"], user_id=user_id, settings=settings)
        frame = AgentExecutionFrame(identity, target, DelegationBudget())
        # Reconstruct a new invocation-local kernel under the current actor's bridge.
        with identity.bridge(target), agent_execution(frame):
            profile = descriptor.get("construction_profile")
            # Existing requests retain their historical agent-core path; no backfill/replay.
            kernel, agent = (
                _build_local_agent(target, settings) if profile is None
                else _build_local_agent(target, settings, construction_profile=profile)
            )
    except Exception as error:
        _log_continuation_failure(error, item, stage)
        raise

    async def execute():
        with identity.bridge(target), agent_execution(frame), credential_continuation(descriptor):
            try:
                request_conversation(item)
                return await invoke_credential_agent(agent, None)
            finally:
                await close_agent_resources(kernel)

    @stream_with_context
    def frames():
        stage = "credential_tool_resume"
        # The turn's reply once it is saved: a failure after that names it (from 1.0.220).
        saved = None
        context = None
        delivered = False
        try:
            result = asyncio.run(execute())
            stage = "credential_response_persistence"
            context = request_conversation(item)
            message = {
                "id": "credential_answer_" + hashlib.sha256(item["id"].encode()).hexdigest(),
                "conversation_id": item["conversation_id"], "user_id": user_id,
                "role": "assistant", "content": str(result),
                "created_at": datetime.now(timezone.utc).isoformat(),
                # The time a conversation is ordered by (from 1.0.2): without it the answer
                # was listed before the first question.
                "timestamp": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
                "metadata": {"action_credential_continuation": True},
                "agent_name": target.get("name"),
                "agent_display_name": target.get("display_name") or target.get("name"),
            }
            saved = _persist_screened_assistant(message, user_id, settings=settings)
            publish = credential_services().publish_chat_result
            if publish:
                saved = publish(user_id, item, saved)
            delivered = True
            stage = "credential_continuation_finalization"
            _finish_request(user_id, item["id"], item["continuation_claim"], "completed")
            finish_chat_turn_wait(item, user_id, "completed")
            yield serialize_sse({"content": saved["content"]})
            yield serialize_sse({
                "done": True,
                "conversation_id": context.get("credential_visible_conversation_id", item["conversation_id"]),
                "conversation_kind": context.get("credential_conversation_kind", "personal"),
                "message_id": saved["id"],
                "reload_messages": True,
            })
        except AgentInteractionRequired as error:
            _finish_request(user_id, item["id"], item["continuation_claim"], "superseded")
            for frame in finish_chat_turn_wait(item, user_id, "interrupted", error.event):
                yield serialize_sse(frame)
        except Exception as error:
            status = "failed"
            if descriptor.get("visible_conversation_id") and stage in {
                "credential_response_persistence", "credential_continuation_finalization",
            }:
                # The journal is already complete: an explicit retry may deliver its
                # saved response, but must not invoke the external operation again.
                status = "ready"
            _finish_request(user_id, item["id"], item["continuation_claim"], status)
            if status == "failed":
                finish_chat_turn_wait(item, user_id, "failed")
            _log_continuation_failure(error, item, stage)
            if status == "ready" and not delivered:
                # The reply is saved and waits for the person's explicit retry, which delivers
                # it to the shared conversation without running the work again.
                yield serialize_sse({"error": "Saved work could not be continued. Refresh this conversation."})
                return
            # The turn ends with a saved reply that says it failed; a reply delivered before
            # the failure is named instead (from 1.0.220). Before, the frame was an error with
            # no done and no message.
            publish = credential_services().publish_chat_result
            yield serialize_sse(end_turn_with_failure_reply(
                message_id="credential_answer_" + hashlib.sha256(item["id"].encode()).hexdigest(),
                conversation_id=item["conversation_id"], user_id=user_id,
                content="The saved work could not be continued. It was not automatically replayed.",
                code="credential_continuation_failed", saved=saved,
                persist=lambda message, owner: _persist_screened_assistant(message, owner, settings=settings),
                publish=(lambda reply: publish(user_id, item, reply)) if publish else None,
                frame_conversation_id=(context or {}).get("credential_visible_conversation_id"),
                agent_name=target.get("name"), agent_display_name=target.get("display_name"),
            ))

    return Response(frames(), mimetype="text/event-stream", headers={"Cache-Control": "no-store"})


def register_route_backend_action_credentials(bp):
    @bp.route("/api/action-recovery/context", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_recovery_boundary
    def action_recovery_context():
        return jsonify({"csrf_token": _csrf_token()})

    @bp.route("/api/chat/action-health", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_recovery_boundary
    def action_recovery_health():
        body = _recovery_body({"request"})
        if type(body["request"]) is not dict:
            raise ValueError("Invalid request.")
        return jsonify(check_chat_actions(body["request"]))

    @bp.route("/api/action-recovery/<request_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_recovery_boundary
    def action_recovery_read(request_id):
        return jsonify(read_recovery(request_id))

    @bp.route("/api/action-recovery/<request_id>/report", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_recovery_boundary
    def action_recovery_report(request_id):
        body = _recovery_body({"action_key"})
        if type(body["action_key"]) is not str or len(body["action_key"]) != 64:
            raise ValueError("Invalid action key.")
        return jsonify(report_action_failure(request_id, body["action_key"]))

    @bp.route("/api/action-recovery/<request_id>/cancel", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_recovery_boundary
    def action_recovery_cancel(request_id):
        _recovery_body(set())
        user_id = get_current_user_id()
        item = state.read(user_id, request_id, record_type="action_recovery")
        authorize_conversation(user_id, item["conversation_id"])
        if item["status"] != "pending":
            raise ActionRecoveryError()
        state.replace(user_id, item, {"status": "cancelled"}, item["_etag"])
        return jsonify({"cancelled": True})

    @bp.route("/api/action-credentials/pending", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_credential_boundary
    def action_credentials_pending():
        user_id = get_current_user_id()
        conversation_id = request.args.get("conversation_id")
        context = authorize_conversation(user_id, conversation_id)
        requests = []
        for execution_id in pending_execution_ids(context, conversation_id):
            for row in state.pending(user_id, execution_id):
                try:
                    item, manifest = authorize_request(user_id, row["id"])
                    requests.append(safe_request(item, manifest))
                except (PermissionError, LookupError):
                    continue
                except ActionCredentialError as error:
                    if error.status_code >= 500:
                        raise
        return jsonify({"requests": requests, "csrf_token": _csrf_token()})

    @bp.route("/api/action-credentials/<request_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_credential_boundary
    def action_credentials_request(request_id):
        item, manifest = authorize_request(get_current_user_id(), request_id)
        return jsonify({"credential_request": safe_request(item, manifest), "csrf_token": _csrf_token()})

    @bp.route("/api/action-credentials/<request_id>/submit", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_credential_boundary
    def action_credentials_submit(request_id):
        body = _body({"expected_etag", "slots"})
        dto = submit_credentials(get_current_user_id(), request_id, body["expected_etag"], body["slots"])
        return jsonify({"credential_request": dto})

    @bp.route("/api/action-credentials/<request_id>/continue", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_credential_boundary
    def action_credentials_continue(request_id):
        body = _body({"expected_etag"})
        user_id = get_current_user_id()
        item, _manifest = authorize_request(user_id, request_id)
        descriptor = item.get("continuation") or {}
        if descriptor.get("mode") not in {"chat", "orchestration"}:
            raise ActionCredentialError("credential_continuation_unavailable")
        claimed = state.claim_request(user_id, item, body["expected_etag"])
        # The person gave the credentials: the alert for this request has done its work (from 1.0.194).
        close_person_wait_alerts(request_id=request_id)
        try:
            return _orchestration_continue(claimed, user_id) if descriptor["mode"] == "orchestration" else _chat_continue(claimed, user_id)
        except Exception:
            # Neither response generator has started: an admission/preparation
            # failure cannot have executed the blocked operation.
            _finish_request(user_id, claimed["id"], claimed["continuation_claim"], "ready")
            raise

    @bp.route("/api/action-credentials/<request_id>/cancel", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_credential_boundary
    def action_credentials_cancel(request_id):
        body = _body({"expected_etag"})
        user_id = get_current_user_id()
        item, manifest = authorize_request(user_id, request_id)
        if item["status"] not in {"pending", "ready"}:
            raise ActionCredentialError("credential_request_closed")
        item = state.replace(user_id, item, {"status": "cancelled"}, body["expected_etag"])
        if item["continuation"].get("run_id"):
            from functions_orchestration_recovery import request_cancellation

            request_cancellation(
                item["continuation"]["run_id"], user_id, item["conversation_id"],
                lambda: request_conversation(item),
            )
        return jsonify({"credential_request": safe_request(item, manifest)})
