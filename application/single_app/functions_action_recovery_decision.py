# functions_action_recovery_decision.py
"""The one-shot recovery decision of a chat request, applied while its actions load.

The loader calls ``apply_action_recovery``; ``functions_action_recovery`` calls the loader. This
part therefore sits below both. Authentication and chat access stay request-local imports, as in
``functions_action_recovery``, so a cold import does not start the application.
"""

from hashlib import sha256
import hmac
import json

from flask import g, has_request_context, request, session

from action_runtime_contracts import ActionRecoveryError, action_binding_key
import functions_action_credential_state as state


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def request_fingerprint(body):
    return _digest({key: value for key, value in body.items() if key != "action_recovery"})


def manifest_fingerprint(manifests):
    return _digest(sorted(
        [(action_binding_key(manifest), dict(manifest)) for manifest in manifests],
        key=lambda item: item[0],
    ))


def _actor():
    # Authentication and interaction services are initialized by the web owner.
    from functions_authentication import get_current_user_id

    return get_current_user_id()


def apply_action_recovery(manifests):
    """Reauthorize the unchanged action set before consuming a one-shot decision."""
    if not has_request_context() or getattr(g, "action_health_probe", False):
        return manifests
    body = request.get_json(silent=True) or {}
    decision = body.get("action_recovery")
    if decision is None:
        return manifests
    expected = session.get("action_credentials_csrf_token") or ""
    if not expected or not hmac.compare_digest(expected, request.headers.get("X-CSRFToken") or ""):
        raise ActionRecoveryError()
    if type(decision) is not dict or set(decision) != {"id", "decision"} or decision["decision"] != "continue":
        raise ActionRecoveryError()
    from functions_action_credentials import authorize_conversation

    user_id = _actor()
    authorize_conversation(user_id, body.get("conversation_id"))
    item = state.read(user_id, decision["id"], record_type="action_recovery")
    if (
        item["conversation_id"] != body.get("conversation_id")
        or item["request_fingerprint"] != request_fingerprint(body)
        or item["manifest_fingerprint"] != manifest_fingerprint(manifests)
    ):
        raise ActionRecoveryError()
    claim = getattr(g, "action_recovery_claim", None)
    if claim != item["id"]:
        if item["status"] != "pending":
            raise ActionRecoveryError()
        state.replace(user_id, item, {"status": "continued"}, item["_etag"])
        g.action_recovery_claim = item["id"]
    failed = set(item["failed"])
    g.action_recovery_excluded_keys = failed
    return [manifest for manifest in manifests if action_binding_key(manifest) not in failed]
