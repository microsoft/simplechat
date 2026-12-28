# agent_execution_context.py
"""Task-local identity and per-turn limits for agent execution."""

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field, replace
from threading import Event, Lock
from typing import Callable, Optional
import uuid

from action_usage_context import action_usage_identity, current_action_usage_identity
from functions_orchestration_execution_policy import (
    current_orchestration_file_policy,
    current_step_publications,
    orchestration_file_policy,
    step_publications_scope,
)
from functions_orchestration_invocation_capture import (
    OrchestrationInvocationCapture,
    require_invocation_capture,
)
from public_source_policy import (
    LEGACY_VISIBLE, current_public_source_policy, public_source_policy_context,
)


class AgentDelegationError(RuntimeError):
    """A safe, attributable delegation failure."""


class AgentExecutionCancelled(AgentDelegationError):
    """The invoking turn was stopped; remote effects are not rolled back."""


class AgentDelegationTimeout(AgentDelegationError, TimeoutError):
    """A measured delegation deadline, distinct from explicit user cancellation."""


# The function a kernel is running and the plugin name it was called under: (plugin, function).
_called_function = ContextVar("agent_called_function", default=None)


@contextmanager
def called_function(plugin_name, function_name):
    """The kernel call being run, for the record its plugin writes of it (from 1.0.261).

    A call's record carries the plugin's class label. The agent knows the same tool by the name
    it has on the kernel, the action's name, so the record keeps that name too.
    """
    token = _called_function.set((plugin_name, function_name))
    try:
        yield
    finally:
        _called_function.reset(token)


def called_plugin_name(function_name):
    """The plugin name ``function_name`` was called under, or ``None`` outside its kernel call.

    A function that another one calls directly has no kernel name of its own.
    """
    plugin_name, running = _called_function.get() or (None, None)
    return plugin_name or None if running == function_name else None


def running_plugin_name():
    """The plugin name of the kernel call being run, whichever of its functions is asking, or ``None``."""
    plugin_name, _running = _called_function.get() or (None, None)
    return plugin_name or None


@dataclass
class DelegationBudget:
    """One lock-protected budget shared by descendants, siblings and retries."""

    attempts: int = 0
    maximum: int = 10
    root_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    records: list = field(default_factory=list)
    _tool_invocations: list = field(default_factory=list, repr=False)
    # What the chat turn gathered for its agent before the agent ran, as the citations the reply
    # carries: the chat's own tabular results and context reads (from 1.0.160). They are part of
    # the turn's records, so a question the agent asks keeps them for its continuation.
    _turn_citations: list = field(default_factory=list, repr=False)
    _authentication_requirement: Optional[Exception] = field(default=None, repr=False)
    _authentication_published: bool = field(default=False, repr=False)
    _drained_records: dict = field(default_factory=dict, repr=False)
    _lock: Lock = field(default_factory=Lock, repr=False)

    def consume(self):
        with self._lock:
            self.attempts += 1
            if self.attempts > self.maximum:
                raise AgentDelegationError("The agent call limit for this turn was reached.")

    def record(self, record):
        with self._lock:
            if not any(item["invocation_id"] == record["invocation_id"] for item in self.records):
                self.records.append(deepcopy(record))

    def snapshot(self):
        with self._lock:
            return deepcopy(self.records)

    def record_tool_invocation(self, invocation):
        with self._lock:
            self._tool_invocations.append(invocation)

    def invocations(self):
        with self._lock:
            return list(self._tool_invocations)

    def keep_turn_citations(self, citations):
        """Keep what the turn gathered before its agent ran; replaces any kept before."""
        kept = deepcopy([citation for citation in citations or () if isinstance(citation, dict)])
        with self._lock:
            self._turn_citations = kept

    def turn_citations(self):
        with self._lock:
            return deepcopy(self._turn_citations)

    def require_authentication(self, error):
        with self._lock:
            if self._authentication_requirement is None:
                self._authentication_requirement = error

    def raise_authentication_requirement(self, identity):
        with self._lock:
            error = self._authentication_requirement
            publish = error is not None and not self._authentication_published
            if publish:
                self._authentication_published = True
        if error is not None:
            if publish and identity.publish_authentication_requirement:
                identity.publish_authentication_requirement(deepcopy(getattr(error, "auth_response", {}) or {}))
            raise error

    def drain_completed_records(self, consumer_id, excluded_ids=()):
        with self._lock:
            drained = self._drained_records.setdefault(consumer_id, set(excluded_ids))
            records = [
                record for record in self.records
                if record.get("success") and record["invocation_id"] not in drained
            ]
            drained.update(record["invocation_id"] for record in records)
            return deepcopy(records)


@dataclass(frozen=True)
class ExecutionIdentity:
    user_id: str
    conversation_id: Optional[str] = None
    bridge: Optional[Callable] = field(default=None, repr=False, compare=False)
    roles: tuple = ()
    email: Optional[str] = None
    publish_authentication_requirement: Optional[Callable] = field(default=None, repr=False, compare=False)
    public_source_policy: str = LEGACY_VISIBLE
    supports_user_input: bool = False
    workspace_type: str = ""
    group_id: str = ""
    public_workspace_id: str = ""


@dataclass(frozen=True)
class AgentExecutionFrame:
    identity: ExecutionIdentity
    caller: dict
    budget: DelegationBudget
    ancestors: tuple = ()
    depth: int = 0
    invocation_id: Optional[str] = None
    parent_invocation_id: Optional[str] = None
    action_id: Optional[str] = None
    deadline: Optional[float] = None
    cancel_requested: Optional[Callable] = field(default=None, repr=False, compare=False)
    orchestration_allow_generated_files: Optional[bool] = field(
        default_factory=current_orchestration_file_policy,
    )
    # Which step's declared publishers may save a file (from 1.0.478). None forbids it, as the policy does.
    orchestration_step_publications: Optional[object] = field(
        default_factory=current_step_publications, repr=False, compare=False,
    )
    invocation_capture: Optional[OrchestrationInvocationCapture] = field(default=None, repr=False, compare=False)
    invocation_settings: Optional[dict] = field(default=None, repr=False, compare=False)


_execution_frame = ContextVar("agent_execution_frame", default=None)
_workflow_identity = ContextVar("workflow_execution_identity", default=None)
# Whether the scope that bound that principal is still open. A copy of the context keeps the
# principal after the scope has ended; this says so to work that was handed on (from 1.0.413).
_workflow_scope = ContextVar("workflow_execution_scope", default=None)


def current_workflow_identity(user_id, conversation_id):
    identity = _workflow_identity.get()
    if identity is not None and (
        identity.user_id == user_id and identity.conversation_id == conversation_id
    ):
        return identity
    return None


@contextmanager
def workflow_identity_scope(identity):
    """Bind a server-authorized workflow principal without persisting session claims."""
    if type(identity) is not ExecutionIdentity or not identity.user_id or not identity.conversation_id:
        raise PermissionError("The workflow execution identity is unavailable.")
    token = _workflow_identity.set(identity)
    scope = Event()
    scope_token = _workflow_scope.set(scope)
    try:
        yield identity
    finally:
        scope.set()
        _workflow_scope.reset(scope_token)
        _workflow_identity.reset(token)


def workflow_scope_check():
    """A check, to call later or on another thread, that the workflow scope open here still is.

    It raises once that scope has ended. Where no workflow principal is bound it never does.
    """
    scope = _workflow_scope.get()

    def check():
        if scope is not None and scope.is_set():
            raise PermissionError("The workflow task this work belongs to has ended.")

    return check


def current_agent_execution():
    return _execution_frame.get()


def execution_user_id():
    frame = current_agent_execution()
    return frame.identity.user_id if frame else None


@contextmanager
def agent_execution(frame):
    if isinstance(frame, AgentExecutionFrame):
        active = current_agent_execution()
        inherited_capture = getattr(active, 'invocation_capture', None)
        capture = require_invocation_capture(frame.invocation_capture)
        if inherited_capture is not None:
            if (
                (capture is not None and capture is not inherited_capture)
                or frame.identity.user_id != active.identity.user_id
                or frame.identity.conversation_id != active.identity.conversation_id
            ):
                inherited_capture.refuse()
            inherited_settings = getattr(active, 'invocation_settings', None)
            if capture is not inherited_capture or frame.invocation_settings is not inherited_settings:
                frame = replace(
                    frame, invocation_capture=inherited_capture, invocation_settings=inherited_settings,
                )
    captured_policy = getattr(frame, 'orchestration_allow_generated_files', None)
    policy = (
        orchestration_file_policy(allow_generated_files=captured_policy)
        if captured_policy is not None else nullcontext()
    )
    source_policy = (
        public_source_policy_context(frame.identity.user_id, frame.identity.public_source_policy)
        if isinstance(frame, AgentExecutionFrame) else nullcontext()
    )
    usage_scope = (
        action_usage_identity(
            frame.identity.user_id, conversation_id=frame.identity.conversation_id or "",
            workspace_type=frame.identity.workspace_type, group_id=frame.identity.group_id,
            public_workspace_id=frame.identity.public_workspace_id,
        )
        if isinstance(frame, AgentExecutionFrame) and not current_action_usage_identity() else nullcontext()
    )
    # The policy clears the step's publications, so a frame that captured both restores both. Inside a
    # scope that forbids files, only the step already running there may keep its own.
    captured_publications = getattr(frame, 'orchestration_step_publications', None)
    if captured_policy is None or (
        current_orchestration_file_policy() is False and current_step_publications() is not captured_publications
    ):
        captured_publications = None
    publications = (
        step_publications_scope(captured_publications) if captured_publications is not None else nullcontext()
    )
    with policy, publications, source_policy, usage_scope:
        effective_policy = current_orchestration_file_policy()
        if isinstance(frame, AgentExecutionFrame) and captured_policy is not effective_policy:
            frame = replace(frame, orchestration_allow_generated_files=effective_policy)
        token = _execution_frame.set(frame)
        try:
            yield frame
        finally:
            _execution_frame.reset(token)


def capture_execution_identity(user_id, conversation_id=None, *, request_payload=None):
    """Capture authenticated identity and admitted retrieval limits, never workspace preferences.

    Flask is imported here because workers use the context types without a Flask
    dependency. The closure creates a distinct app/request context for every
    invocation; concurrent children never share ``g`` or a mutable session.
    """
    workflow_identity = current_workflow_identity(user_id, conversation_id)
    if workflow_identity is not None:
        return workflow_identity

    from flask import current_app, g, has_request_context, request, session
    from public_chat_scope_state import current_public_chat_scope, public_chat_scope_context

    if not has_request_context():
        return ExecutionIdentity(
            user_id, conversation_id, public_source_policy=current_public_source_policy(user_id),
        )
    authenticated_user = session.get("user") or {}
    if str(authenticated_user.get("oid") or "") != str(user_id or ""):
        raise PermissionError("The agent execution identity is unavailable.")
    app = current_app._get_current_object()
    origin = request.host_url
    identity_session = {"user": deepcopy(authenticated_user)}
    public_scope = deepcopy(current_public_chat_scope(user_id))
    source_policy = current_public_source_policy(user_id)
    root_session = session._get_current_object()
    if session.get("token_cache"):
        identity_session["token_cache"] = session["token_cache"]

    def publish_authentication_requirement(auth_response):
        # Only the trusted OAuth scope request crosses back into the original
        # session. Streamed consent URLs additionally re-enter a normal auth-init
        # request because this session may already have been saved with headers.
        # Child caches, roles and workspace preferences remain isolated.
        scopes = auth_response.get("scopes")
        if isinstance(scopes, (list, tuple)):
            root_session["requested_oauth_scopes"] = list(dict.fromkeys(
                scope.strip() for scope in scopes if isinstance(scope, str) and scope.strip()
            ))

    @contextmanager
    def bridge(agent):
        # An app context as well as a request context is needed to isolate g.
        with app.app_context(), app.test_request_context(
            "/internal/agent-execution", base_url=origin,
            **({"json": deepcopy(request_payload)} if request_payload is not None else {}),
        ), public_source_policy_context(user_id, source_policy):
            session.update(deepcopy(identity_session))
            g.conversation_id = conversation_id
            g.request_agent_info = deepcopy(agent)
            g.request_agent_name = agent.get("name")
            group_id = agent.get("group_id") if agent.get("is_group") else None
            g.authorized_chat_context = {
                "user_id": user_id,
                "conversation_id": conversation_id,
                "active_group_ids": [group_id] if group_id else [],
                "active_group_id": group_id,
                "active_public_workspace_ids": [],
                "active_public_workspace_id": None,
                "fact_memory_scope_type": "group" if group_id else "personal",
                "fact_memory_scope_id": group_id or user_id,
            }
            if group_id:
                g.conversation_group_id = group_id
            scope_context = (
                public_chat_scope_context(
                    user_id, public_scope["selection"], public_scope["workspace_ids"],
                    public_scope.get("resolve_public_chat_workspace_ids"),
                )
                if public_scope else nullcontext()
            )
            with scope_context:
                yield

    return ExecutionIdentity(
        user_id, conversation_id, bridge,
        tuple(authenticated_user.get("roles") or ()), authenticated_user.get("preferred_username"),
        publish_authentication_requirement,
        public_source_policy=source_policy,
        supports_user_input=(
            request.headers.get("X-SimpleChat-UI") == "v2"
            and (
                request.path == "/api/chat/stream"
                or request.path.startswith(("/api/v2/orchestration/", "/api/v2/user-input/"))
                or (request.path.startswith("/api/collaboration/") and request.path.endswith("/stream"))
            )
        ),
    )
