# plugin_invocation_logger.py
"""
Semantic Kernel Plugin Invocation Logger

This module provides comprehensive logging for all plugin invocations in Semantic Kernel,
capturing function calls, parameters, results, and execution times before they're sent to the model.
"""

import json
import time
import logging
import functools
import inspect
import math
import re
import threading
import uuid
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from agent_execution_context import called_plugin_name, current_agent_execution, running_plugin_name
from typing import Any, Dict, List, Optional, Callable
from datetime import datetime
from dataclasses import dataclass, asdict
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from functions_appinsights import log_event, get_appinsights_logger
from functions_authentication import get_current_user_id
from functions_debug import debug_print
from functions_m365_citations import captured_m365_records
from functions_native_audit import sanitize_native_audit_transport
from action_usage import current_action_origin, report_action_usage_failure
from functions_call_outcomes import (
    call_action_key, call_outcome, is_failed_result, is_refused_result, result_object,
)


REDACTED_INVOCATION_VALUE = "***REDACTED***"
CONTENT_NOT_LOGGED = "[not logged]"
MAX_SAFE_INVOCATION_STRING_LENGTH = 20000
SENSITIVE_KEY_NAMES = {
    "apikey",
    "api_key",
    "authorization",
    "bearer",
    "clientsecret",
    "client_secret",
    "connectionstring",
    "connection_string",
    "cookie",
    "key",
    "password",
    "sas",
    "secret",
    "setcookie",
    "subscriptionkey",
    "subscription_key",
    "token",
}
SENSITIVE_KEY_FRAGMENTS = (
    "accesstoken",
    "accountkey",
    "apikey",
    "authorization",
    "clientsecret",
    "connectionstring",
    "credential",
    "password",
    "privatekey",
    "secret",
    "sharedaccesssignature",
    "subscriptionkey",
)
SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(api[-_]?key|access[-_]?token|client[-_]?secret|connection[-_]?string|password|secret|subscription[-_]?key|token)=([^&\s,;]+)"
)
AUTHORIZATION_VALUE_RE = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+")
# The root-relative tile template the Azure Maps action returns starts with this
# (AZURE_MAPS_TILE_PROXY_ROUTE in functions_azure_maps.py). Its token is not a credential:
# it is encrypted with the app's secret key, expires, only works on SimpleChat's own
# signed-in tile proxy, and the browser needs it to load map tiles. Redacting it left every
# stored map without tiles, so only that token, in that position, is kept.
AZURE_MAPS_TILE_PROXY_QUERY_PREFIX = "/api/azure-maps/tile?"


class PluginInvocationResult(str):
    """String tool result with server-only metadata retained in invocation history."""

    def __new__(cls, value: str, internal_metadata: Optional[Dict[str, Any]] = None):
        instance = super().__new__(cls, value)
        instance.internal_metadata = dict(internal_metadata or {})
        return instance


@dataclass
class _PluginInvocationOutcome:
    error_message: Optional[str] = None


_plugin_invocation_outcome: ContextVar[Optional[_PluginInvocationOutcome]] = ContextVar(
    "plugin_invocation_outcome", default=None,
)


@contextmanager
def _capture_plugin_invocation_outcome(outcome=None):
    outcome = outcome if outcome is not None else _PluginInvocationOutcome()
    token = _plugin_invocation_outcome.set(outcome)
    try:
        yield outcome
    finally:
        _plugin_invocation_outcome.reset(token)


def report_plugin_invocation_failure(error_message: str) -> None:
    """Report a connector-declared failure without changing its returned value or raising.

    Only the current decorated invocation is affected. Direct helper callers without a
    logger scope retain their existing behavior. A plugin that returns an error result states
    the same with ``functions_call_outcomes.failed_result``, which the logger reads (1.0.329).
    """
    if not isinstance(error_message, str) or not error_message.strip():
        raise ValueError("A plugin failure requires an error message.")
    report_action_usage_failure()
    outcome = _plugin_invocation_outcome.get()
    if outcome is not None and outcome.error_message is None:
        outcome.error_message = error_message


def _failed_result_text(result: Any) -> str:
    """The error a failed result states, in its own typed parts: its error, type or code."""
    value = result_object(result)
    for name in ("error", "error_type", "error_code"):
        if isinstance(value.get(name), str) and value[name].strip():
            return value[name]
    return "The function returned an error."


def _validate_numeric_plugin_result(value: Any) -> None:
    """Reject raw non-finite numbers, without interpreting strings or business fields."""
    pending = [value]
    visited = set()
    while pending:
        item = pending.pop()
        if (
            isinstance(item, float) and not math.isfinite(item)
            or isinstance(item, Decimal) and not item.is_finite()
        ):
            raise ValueError("Tool returned an invalid non-finite numeric result. No valid numeric result was produced.")
        if isinstance(item, (dict, list, tuple, set, frozenset)):
            identity = id(item)
            if identity not in visited:
                visited.add(identity)
                pending.extend(item.values() if isinstance(item, dict) else item)


def _normalize_sensitive_key(key: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key or "").strip().lower())


def _is_sensitive_key(key: Any) -> bool:
    normalized_key = _normalize_sensitive_key(key)
    if not normalized_key:
        return False
    if normalized_key in SENSITIVE_KEY_NAMES:
        return True
    return any(fragment in normalized_key for fragment in SENSITIVE_KEY_FRAGMENTS)


def _redact_url(value: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError:
        return value

    if not parts.scheme or not parts.netloc:
        return value

    netloc = parts.netloc
    if "@" in netloc:
        netloc = f"{REDACTED_INVOCATION_VALUE}@{netloc.rsplit('@', 1)[1]}"

    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    if query_pairs:
        query_pairs = [
            (key, REDACTED_INVOCATION_VALUE if _is_sensitive_key(key) else item)
            for key, item in query_pairs
        ]

    return urlunsplit((parts.scheme, netloc, parts.path, urlencode(query_pairs, doseq=True, safe="*"), parts.fragment))


def _redact_secret_assignment(match: "re.Match[str]") -> str:
    is_tile_proxy_token = (
        match.group(1).lower() == "token"
        and match.string.endswith(AZURE_MAPS_TILE_PROXY_QUERY_PREFIX, 0, match.start())
    )
    if is_tile_proxy_token:
        return match.group(0)
    return f"{match.group(1)}={REDACTED_INVOCATION_VALUE}"


def _sanitize_invocation_string(value: str, max_string_length: Optional[int]) -> str:
    sanitized = _redact_url(value)
    sanitized = SECRET_ASSIGNMENT_RE.sub(_redact_secret_assignment, sanitized)
    sanitized = AUTHORIZATION_VALUE_RE.sub(lambda match: f"{match.group(1)} {REDACTED_INVOCATION_VALUE}", sanitized)
    if max_string_length and len(sanitized) > max_string_length:
        return f"{sanitized[:max_string_length]}... [truncated]"
    return sanitized


def sanitize_plugin_invocation_value(
    value: Any,
    max_string_length: Optional[int] = MAX_SAFE_INVOCATION_STRING_LENGTH,
    _depth: int = 0,
    _native_value: bool = False,
) -> Any:
    """Return a browser/model-safe copy of plugin invocation parameters or results."""
    if _depth > 8:
        return "[truncated: nested value too deep]"

    if value is None or isinstance(value, (int, float, bool)):
        return value

    if isinstance(value, str):
        return _sanitize_invocation_string(value, max_string_length)

    if isinstance(value, dict):
        sanitized = {}
        for key, item in value.items():
            key_text = str(key)
            if _is_sensitive_key(key_text):
                sanitized[key_text] = REDACTED_INVOCATION_VALUE
            else:
                native = sanitize_native_audit_transport(
                    item, lambda child: sanitize_plugin_invocation_value(
                        child, max_string_length=max_string_length, _native_value=True,
                    ),
                ) if key_text == "native_audit" and not _native_value else None
                sanitized[key_text] = (
                    native if native is not None else sanitize_plugin_invocation_value(
                        item, max_string_length=max_string_length, _depth=_depth + 1,
                        _native_value=_native_value,
                    )
                )
        return sanitized

    if isinstance(value, (list, tuple, set)):
        return [
            sanitize_plugin_invocation_value(
                item,
                max_string_length=max_string_length,
                _depth=_depth + 1,
                _native_value=_native_value,
            )
            for item in value
        ]

    return _sanitize_invocation_string(str(value), max_string_length)


@dataclass
class PluginInvocationStart:
    """Data class for tracking plugin invocation starts."""
    plugin_name: str
    function_name: str
    parameters: Dict[str, Any]
    user_id: Optional[str]
    timestamp: str
    conversation_id: Optional[str] = None
    invocation_id: Optional[str] = None
    provenance: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for logging."""
        return asdict(self)

    def to_safe_dict(self) -> Dict[str, Any]:
        """Convert to dictionary with secret-bearing values redacted for browser/model use."""
        payload = self.to_dict()
        payload["parameters"] = sanitize_plugin_invocation_value(payload.get("parameters"))
        return payload


@dataclass
class PluginInvocation:
    """Data class for tracking plugin invocations."""
    plugin_name: str
    function_name: str
    parameters: Dict[str, Any]
    result: Any
    start_time: float
    end_time: float
    duration_ms: float
    user_id: Optional[str]
    timestamp: str
    success: bool
    conversation_id: Optional[str] = None
    invocation_id: Optional[str] = None
    error_message: Optional[str] = None
    provenance: Optional[Dict[str, Any]] = None
    # Citation records a Microsoft 365 plugin attached to its own result, kept before any
    # serialization or truncation; None for every other tool.
    m365_items: Optional[List[Dict[str, Any]]] = None
    # The plugin name the function was called under on the agent's kernel (the action's name),
    # beside plugin_name, the plugin's class label. None for a call no agent kernel made.
    called_plugin_name: Optional[str] = None
    # What the call came to: returned, not_found or failed (functions_call_outcomes). Set once,
    # by log_plugin_invocation, and copied by every record of the call (from 1.0.330).
    outcome: Optional[str] = None
    # False when what the call was given and returned stays out of the logs, because it can be
    # personal, such as an address someone looks up. Citations and callbacks still have it.
    log_content: bool = True
    # Which action the call went to, as one opaque key (functions_call_outcomes.call_action_key,
    # from 1.0.414): plugin_name is a class label that two actions of one type share. None for a
    # call the application made to its own plugin, outside any action.
    action_key: Optional[str] = None
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for logging."""
        payload = asdict(self)
        # How this server logs the call, not part of the call's record.
        payload.pop("log_content", None)
        return payload

    def to_safe_dict(self) -> Dict[str, Any]:
        """Convert to dictionary with secret-bearing values redacted for browser/model use."""
        payload = self.to_dict()
        payload["parameters"] = sanitize_plugin_invocation_value(payload.get("parameters"))
        payload["result"] = sanitize_plugin_invocation_value(payload.get("result"))
        payload["error_message"] = sanitize_plugin_invocation_value(payload.get("error_message"))
        return payload
    
    def to_json(self) -> str:
        """Convert to JSON string with secret-bearing values redacted."""
        return json.dumps(self.to_safe_dict(), default=str, indent=2)


def _compact_plugin_log_value(value: Any, max_length: int = 160) -> Any:
    """Return a compact logging-safe representation for structured plugin summaries."""
    if value is None or isinstance(value, (int, float, bool)):
        return value

    if isinstance(value, str):
        return value if len(value) <= max_length else f"{value[:max_length]}... [truncated]"

    if isinstance(value, list):
        compact_items = [_compact_plugin_log_value(item, max_length=max_length) for item in value[:5]]
        if len(value) > 5:
            compact_items.append({'remaining_items': len(value) - 5})
        return compact_items

    if isinstance(value, dict):
        compact_mapping = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 8:
                compact_mapping['remaining_keys'] = len(value) - 8
                break
            compact_mapping[str(key)] = _compact_plugin_log_value(item, max_length=max_length)
        return compact_mapping

    return str(value)


def _summarize_plugin_parameter_value(value: Any) -> Dict[str, Any]:
    """Return low-sensitivity shape metadata for plugin function parameters."""
    if value is None:
        return {"type": "None"}
    if isinstance(value, (str, bytes, list, tuple, set, dict)):
        return {"type": type(value).__name__, "length": len(value)}
    return {"type": type(value).__name__}


def _summarize_plugin_result_preview(value: Any) -> str:
    """Return a low-sensitivity result preview without copying tool response content."""
    if value is None:
        return "<None>"
    if isinstance(value, dict):
        keys = sorted(str(key) for key in value.keys())[:10]
        remaining = max(0, len(value) - len(keys))
        suffix = f", remaining_keys={remaining}" if remaining else ""
        return f"<dict> keys={keys}{suffix}"
    if isinstance(value, (list, tuple, set)):
        return f"<{type(value).__name__}> length={len(value)}"
    if isinstance(value, str):
        return f"<str> length={len(value)}"
    return f"<{type(value).__name__}>"


def _build_plugin_result_logging_payload(plugin_name: str, function_name: str, result: Any) -> tuple:
    """Build preview and structured summary payloads for plugin invocation logs."""
    safe_result = sanitize_plugin_invocation_value(result, max_string_length=500)
    result_preview = _summarize_plugin_result_preview(safe_result)
    result_summary = None

    if plugin_name != 'TabularProcessingPlugin' or safe_result is None:
        return result_preview, result_summary

    try:
        result_payload = json.loads(safe_result) if isinstance(safe_result, str) else safe_result
    except Exception:
        return result_preview, result_summary

    if not isinstance(result_payload, dict):
        return result_preview, result_summary

    summary = {}
    key_names = (
        'filename',
        'selected_sheet',
        'column',
        'search_value',
        'search_operator',
        'searched_columns',
        'matched_columns',
        'return_columns',
        'lookup_column',
        'target_column',
        'operation',
        'filter_applied',
        'normalize_match',
        'extract_mode',
        'extract_pattern',
        'url_path_segments',
        'distinct_count',
        'returned_values',
        'row_count',
        'rows_scanned',
        'total_matches',
        'returned_rows',
        'matched_cell_count',
        'extracted_match_count',
        'sheets_searched',
        'sheets_matched',
        'source_sheet',
        'target_sheet',
        'relationship_type',
        'source_cohort_size',
        'matched_target_row_count',
        'error',
    )
    for key_name in key_names:
        if key_name in result_payload:
            summary[key_name] = _compact_plugin_log_value(result_payload.get(key_name))

    if isinstance(result_payload.get('values'), list):
        summary['values_count'] = len(result_payload['values'])

    if isinstance(result_payload.get('data'), list):
        summary['data_sample_count'] = min(len(result_payload['data']), 5)

    if summary:
        result_summary = summary

    return result_preview, result_summary


def _logged_error_message(invocation: PluginInvocation, max_string_length: Optional[int] = None) -> Any:
    """The error a log record may carry: an exception's text can repeat what the call was given."""
    if invocation.error_message is not None and not invocation.log_content:
        return CONTENT_NOT_LOGGED
    return sanitize_plugin_invocation_value(invocation.error_message, max_string_length=max_string_length)


class PluginInvocationLogger:
    """Centralized logger for all Semantic Kernel plugin invocations."""
    
    def __init__(self):
        self.invocations: List[PluginInvocation] = []
        self.max_history = 1000  # Keep last 1000 invocations in memory
        self.logger = get_appinsights_logger() or logging.getLogger(__name__)
        self._callbacks: Dict[str, List[Callable[[PluginInvocation], None]]] = {}
        self._start_callbacks: Dict[str, List[Callable[[PluginInvocationStart], None]]] = {}
        self._callback_lock = threading.Lock()

    def log_invocation_start(self, invocation_start: PluginInvocationStart):
        """Fire callbacks for the start of a plugin invocation."""
        self._fire_start_callbacks(invocation_start)
        
    def log_invocation(self, invocation: PluginInvocation):
        """Log a plugin invocation to Application Insights and local history."""
        frame = current_agent_execution()
        if frame is not None:
            frame.budget.record_tool_invocation(invocation)
        # Add to local history
        self.invocations.append(invocation)

        # Trim history if needed
        if len(self.invocations) > self.max_history:
            self.invocations = self.invocations[-self.max_history:]

        # Enhanced terminal logging
        self._log_to_terminal(invocation)

        # Log to Application Insights
        self._log_to_appinsights(invocation)

        # Log to standard logging
        self._log_to_standard(invocation)

        # Fire registered thought callbacks
        self._fire_callbacks(invocation)
    
    def _log_to_terminal(self, invocation: PluginInvocation):
        """Log detailed invocation information to terminal."""
        try:
            status = "SUCCESS" if invocation.success else "ERROR"
            
            # Keep minimal print for real-time monitoring
            debug_print(f"[PLUGIN_INVOCATION] {status} {invocation.plugin_name}.{invocation.function_name} ({invocation.duration_ms:.1f}ms)")
            
            # Comprehensive structured logging for production
            log_data = {
                "plugin_name": invocation.plugin_name,
                "function_name": invocation.function_name,
                "duration_ms": invocation.duration_ms,
                "success": invocation.success,
                "user_id": invocation.user_id,
                "timestamp": invocation.timestamp
            }
            
            if invocation.parameters:
                log_data["parameter_count"] = len(invocation.parameters)
            if invocation.parameters and invocation.log_content:
                safe_parameters = sanitize_plugin_invocation_value(
                    invocation.parameters,
                    max_string_length=100,
                )
                sanitized_params = {}
                for key, value in safe_parameters.items():
                    if isinstance(value, str) and len(value) > 100:
                        sanitized_params[key] = f"{value[:100]}... [truncated]"
                    else:
                        sanitized_params[key] = str(value)[:100]
                log_data["parameters"] = sanitized_params
            
            if invocation.success:
                if invocation.result:
                    safe_result = sanitize_plugin_invocation_value(
                        invocation.result,
                        max_string_length=500,
                    )
                    result_preview, result_summary = _build_plugin_result_logging_payload(
                        invocation.plugin_name,
                        invocation.function_name,
                        safe_result,
                    )
                    log_data["result_preview"] = result_preview
                    if result_summary:
                        log_data["result_summary"] = result_summary
                    log_data["result_type"] = type(invocation.result).__name__
                
                log_event(f"Plugin function executed successfully", 
                         extra=log_data, 
                         level=logging.INFO)
            else:
                log_data["error_message"] = _logged_error_message(invocation)
                log_event(f"Plugin function execution failed", 
                         extra=log_data, 
                         level=logging.ERROR)
                         
        except Exception as e:
            log_event(f"[PLUGIN_INVOCATION] Error logging to terminal",
                     extra={"error_message": str(e)}, 
                     level=logging.ERROR)
    
    def _log_to_appinsights(self, invocation: PluginInvocation):
        """Log invocation to Application Insights."""
        try:
            # Prepare sanitized data for Application Insights
            log_data = {
                "plugin_name": invocation.plugin_name,
                "function_name": invocation.function_name,
                "duration_ms": invocation.duration_ms,
                "success": invocation.success,
                "user_id": invocation.user_id,
                "timestamp": invocation.timestamp,
                "parameter_count": len(invocation.parameters) if invocation.parameters else 0,
                "result_type": type(invocation.result).__name__ if invocation.result is not None else "None",
                "error_message": _logged_error_message(invocation)
            }
            
            # Add sanitized parameters (truncate large values)
            if invocation.parameters and invocation.log_content:
                safe_parameters = sanitize_plugin_invocation_value(
                    invocation.parameters,
                    max_string_length=200,
                )
                sanitized_params = {}
                for key, value in safe_parameters.items():
                    if isinstance(value, str) and len(value) > 200:
                        sanitized_params[key] = f"{value[:200]}... [truncated]"
                    elif isinstance(value, (dict, list)):
                        sanitized_params[key] = f"<{type(value).__name__}> length: {len(value)}"
                    else:
                        sanitized_params[key] = str(value)[:100]
                log_data["parameters"] = sanitized_params
            
            # Add sanitized result
            if invocation.result is not None:
                safe_result = sanitize_plugin_invocation_value(
                    invocation.result,
                    max_string_length=500,
                )
                result_preview, result_summary = _build_plugin_result_logging_payload(
                    invocation.plugin_name,
                    invocation.function_name,
                    safe_result,
                )
                if len(str(safe_result)) > 500:
                    log_data["result_preview"] = f"{result_preview[:500]}... [truncated]"
                else:
                    log_data["result_preview"] = result_preview
                if result_summary:
                    log_data["result_summary"] = result_summary
            
            log_event(
                "[PLUGIN_INVOCATION] Plugin function invoked",
                extra=log_data,
                level=logging.INFO if invocation.success else logging.ERROR
            )
            
        except Exception as e:
            self.logger.error(f"Failed to log plugin invocation to Application Insights: {e}")
    
    def _log_to_standard(self, invocation: PluginInvocation):
        """Log invocation to standard Python logging."""
        try:
            if invocation.success:
                log_event("[PLUGIN] Plugin function executed successfully", extra={"plugin_name": invocation.plugin_name, "operation_name": invocation.function_name, "duration_ms": round(invocation.duration_ms, 2)})
            else:
                safe_error_message = _logged_error_message(invocation, max_string_length=500)
                log_event("[PLUGIN] Plugin function failed", extra={"plugin_name": invocation.plugin_name, "operation_name": invocation.function_name, "duration_ms": round(invocation.duration_ms, 2), "error": str(safe_error_message)}, level=logging.WARNING if is_refused_result(invocation.result) else logging.ERROR)
        except Exception as e:
            self.logger.error(f"Failed to log plugin invocation to standard logging: {e}")
    
    def get_recent_invocations(self, limit: int = 50) -> List[PluginInvocation]:
        """Get recent plugin invocations."""
        return self.invocations[-limit:] if self.invocations else []
    
    def get_invocations_for_user(self, user_id: str, limit: int = 50) -> List[PluginInvocation]:
        """Get recent plugin invocations for a specific user."""
        user_invocations = [inv for inv in self.invocations if inv.user_id == user_id]
        return user_invocations[-limit:] if user_invocations else []
    
    def get_invocations_for_conversation(self, user_id: str, conversation_id: str, limit: int = 50) -> List[PluginInvocation]:
        """Get recent plugin invocations for a specific user and conversation."""
        conversation_invocations = [
            inv for inv in self.invocations 
            if inv.user_id == user_id and inv.conversation_id == conversation_id
        ]
        return conversation_invocations[-limit:] if conversation_invocations else []
    
    def clear_invocations_for_conversation(self, user_id: str, conversation_id: str):
        """Clear plugin invocations for a specific user and conversation.
        
        This ensures each message only shows citations for tools executed 
        during that specific interaction, not accumulated from the entire conversation.
        """
        self.invocations = [
            inv for inv in self.invocations 
            if not (inv.user_id == user_id and inv.conversation_id == conversation_id)
        ]
    
    def get_plugin_stats(self) -> Dict[str, Any]:
        """Get statistics about plugin usage."""
        if not self.invocations:
            return {}
        
        stats = {
            "total_invocations": len(self.invocations),
            "successful_invocations": sum(1 for inv in self.invocations if inv.success),
            "failed_invocations": sum(1 for inv in self.invocations if not inv.success),
            "average_duration_ms": sum(inv.duration_ms for inv in self.invocations) / len(self.invocations),
            "plugins": {},
        }
        
        # Per-plugin stats
        for invocation in self.invocations:
            plugin_name = invocation.plugin_name
            if plugin_name not in stats["plugins"]:
                stats["plugins"][plugin_name] = {
                    "total_calls": 0,
                    "successful_calls": 0,
                    "failed_calls": 0,
                    "average_duration_ms": 0,
                    "functions": {}
                }
            
            plugin_stats = stats["plugins"][plugin_name]
            plugin_stats["total_calls"] += 1
            
            if invocation.success:
                plugin_stats["successful_calls"] += 1
            else:
                plugin_stats["failed_calls"] += 1
            
            # Function-level stats
            func_name = invocation.function_name
            if func_name not in plugin_stats["functions"]:
                plugin_stats["functions"][func_name] = {
                    "total_calls": 0,
                    "successful_calls": 0,
                    "failed_calls": 0,
                    "total_duration_ms": 0
                }
            
            func_stats = plugin_stats["functions"][func_name]
            func_stats["total_calls"] += 1
            func_stats["total_duration_ms"] += invocation.duration_ms
            
            if invocation.success:
                func_stats["successful_calls"] += 1
            else:
                func_stats["failed_calls"] += 1
        
        # Calculate averages
        for plugin_name, plugin_stats in stats["plugins"].items():
            if plugin_stats["total_calls"] > 0:
                plugin_durations = [inv.duration_ms for inv in self.invocations 
                                  if inv.plugin_name == plugin_name]
                plugin_stats["average_duration_ms"] = sum(plugin_durations) / len(plugin_durations)
            
            for func_name, func_stats in plugin_stats["functions"].items():
                if func_stats["total_calls"] > 0:
                    func_stats["average_duration_ms"] = func_stats["total_duration_ms"] / func_stats["total_calls"]
        
        return stats
    
    def clear_history(self):
        """Clear the invocation history."""
        self.invocations.clear()

    def register_callback(self, key, callback):
        """Register a callback fired on each plugin invocation for the given key.

        Args:
            key: A string key, typically f"{user_id}:{conversation_id}".
            callback: Called with the PluginInvocation after it is logged.
        """
        with self._callback_lock:
            if key not in self._callbacks:
                self._callbacks[key] = []
            self._callbacks[key].append(callback)

    def register_start_callback(self, key, callback):
        """Register a callback fired when a plugin invocation starts for the given key."""
        with self._callback_lock:
            if key not in self._start_callbacks:
                self._start_callbacks[key] = []
            self._start_callbacks[key].append(callback)

    def deregister_callbacks(self, key):
        """Remove all completion and start callbacks for the given key."""
        with self._callback_lock:
            self._callbacks.pop(key, None)
            self._start_callbacks.pop(key, None)

    def _fire_start_callbacks(self, invocation_start):
        """Fire matching callbacks for the start of a plugin invocation."""
        key = f"{invocation_start.user_id}:{invocation_start.conversation_id}"
        with self._callback_lock:
            callbacks = list(self._start_callbacks.get(key, []))
            root_id = (getattr(invocation_start, 'provenance', None) or {}).get('root_id')
            if root_id:
                callbacks.extend(self._start_callbacks.get(f'{key}:{root_id}', []))
        for cb in callbacks:
            try:
                cb(invocation_start)
            except Exception as e:
                log_event(f"Plugin invocation start callback error: {e}", level="WARNING")

    def _fire_callbacks(self, invocation):
        """Fire matching callbacks for this invocation's user+conversation."""
        key = f"{invocation.user_id}:{invocation.conversation_id}"
        with self._callback_lock:
            callbacks = list(self._callbacks.get(key, []))
            root_id = (getattr(invocation, 'provenance', None) or {}).get('root_id')
            if root_id:
                callbacks.extend(self._callbacks.get(f'{key}:{root_id}', []))
        for cb in callbacks:
            try:
                cb(invocation)
            except Exception as e:
                log_event(f"Plugin invocation callback error: {e}", level="WARNING")


# Global instance
_plugin_logger = PluginInvocationLogger()


def get_plugin_logger() -> PluginInvocationLogger:
    """Get the global plugin invocation logger."""
    return _plugin_logger


def _resolve_invocation_context(conversation_id: Optional[str] = None):
    """Resolve user and conversation context for plugin invocation logging."""
    frame = current_agent_execution()
    if frame is not None:
        return frame.identity.user_id, frame.identity.conversation_id
    try:
        user_id = get_current_user_id()
    except Exception:
        user_id = None

    if conversation_id is None:
        try:
            from flask import g
            conversation_id = getattr(g, 'conversation_id', None)
        except Exception:
            conversation_id = None

    return user_id, conversation_id


def log_plugin_invocation_started(
    plugin_name: str,
    function_name: str,
    parameters: Dict[str, Any],
    conversation_id: Optional[str] = None,
    invocation_id: Optional[str] = None,
    provenance: Optional[Dict[str, Any]] = None,
):
    """Convenience function to log the start of a plugin invocation."""
    user_id, resolved_conversation_id = _resolve_invocation_context(conversation_id)

    invocation_start = PluginInvocationStart(
        plugin_name=plugin_name,
        function_name=function_name,
        parameters=parameters,
        user_id=user_id,
        conversation_id=resolved_conversation_id,
        timestamp=datetime.utcnow().isoformat(),
        invocation_id=invocation_id or str(uuid.uuid4()),
        provenance=provenance or _execution_provenance(),
    )

    _plugin_logger.log_invocation_start(invocation_start)


def _capture_m365_items(result: Any) -> Optional[List[Dict[str, Any]]]:
    """Keep the citation records a Microsoft 365 plugin attached to its own result.

    Records come only from the result object the plugin built from Microsoft Graph data. Nothing
    is read back out of a result's shape, which any other tool could imitate. Never fails the call.
    """
    try:
        items = captured_m365_records(result)
    except Exception as exc:
        log_event(
            "[PLUGIN_INVOCATION] Microsoft 365 citation records could not be captured",
            extra={"error_type": type(exc).__name__},
            level=logging.WARNING,
        )
        return None
    return items or None


def log_plugin_invocation(plugin_name: str, function_name: str, 
                         parameters: Dict[str, Any], result: Any,
                         start_time: float, end_time: float, 
                         success: bool = True, error_message: Optional[str] = None,
                         conversation_id: Optional[str] = None,
                         invocation_id: Optional[str] = None,
                         provenance: Optional[Dict[str, Any]] = None,
                         log_content: bool = True):
    """Convenience function to log a plugin invocation."""
    user_id, resolved_conversation_id = _resolve_invocation_context(conversation_id)
    
    invocation = PluginInvocation(
        plugin_name=plugin_name,
        function_name=function_name,
        parameters=parameters,
        result=result,
        start_time=start_time,
        end_time=end_time,
        duration_ms=(end_time - start_time) * 1000,
        user_id=user_id,
        conversation_id=resolved_conversation_id,
        invocation_id=invocation_id or str(uuid.uuid4()),
        timestamp=datetime.utcnow().isoformat(),
        success=success,
        error_message=error_message,
        provenance=provenance or _execution_provenance(),
        m365_items=_capture_m365_items(result) if success else None,
        called_plugin_name=called_plugin_name(function_name),
        outcome=call_outcome(result, reported_failure=not success),
        log_content=log_content,
        action_key=call_action_key(
            origin=current_action_origin(), delegation_action_id=(provenance or {}).get("action_id"),
            kernel_name=running_plugin_name(),
        ),
    )
    
    _plugin_logger.log_invocation(invocation)


def _execution_provenance():
    frame = current_agent_execution()
    if frame is None:
        return None
    return {
        "root_id": frame.budget.root_id,
        "parent_invocation_id": frame.invocation_id,
        "depth": frame.depth,
    }


def plugin_function_logger(plugin_name: str, *, log_content: bool = True):
    """Decorator to automatically log plugin function invocations.

    With ``log_content=False`` the logs keep the function, duration and success, and leave out what
    the call was given and any error text. The call's citation is unchanged.
    """
    def decorator(func: Callable) -> Callable:
        log_event(f"[PLUGIN_FUNCTION_LOGGER] Decorating function for plugin",
                 extra={"function_name": func.__name__, "plugin_name": plugin_name}, 
                 level=logging.DEBUG)

        try:
            unwrapped_func = inspect.unwrap(func)
        except Exception:
            unwrapped_func = func

        # Only skip the first positional argument when the wrapped callable
        # explicitly declares a conventional instance/class receiver.
        skip_first_positional_arg = False
        # The names of the parameters a positional argument can fill, in order.
        positional_names = []
        try:
            signature = inspect.signature(unwrapped_func)
            parameters = list(signature.parameters.values())
            if parameters:
                first_parameter = parameters[0]
                if (
                    first_parameter.kind in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    )
                    and first_parameter.name in {"self", "cls"}
                ):
                    skip_first_positional_arg = True
            positional_names = [
                parameter.name for parameter in parameters[1 if skip_first_positional_arg else 0:]
                if parameter.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
        except (TypeError, ValueError):
            # Keep all args if the callable cannot be introspected.
            skip_first_positional_arg = False

        is_async_callable = inspect.iscoroutinefunction(unwrapped_func)
        
        def _build_parameters(args, kwargs):
            """The call's arguments by the function's own parameter names, however they were given.

            A record names its arguments the same way for a call through the kernel and for one a
            plugin makes of its own function (from 1.0.414). Before, a positional argument was
            ``arg_0``, so the record of an MCP tool's own function did not say which tool it ran.
            Only what no parameter names keeps its position.
            """
            parameters = {}
            if args:
                positional_args = args[1:] if skip_first_positional_arg else args
                parameters.update({
                    positional_names[i] if i < len(positional_names) else f"arg_{i}": arg
                    for i, arg in enumerate(positional_args)
                })
            parameters.update(kwargs)
            return parameters

        def _log_start(function_name: str):
            log_event(
                f"[PLUGIN_FUNCTION_LOGGER] Function call started",
                extra={"plugin_name": plugin_name, "function_name": function_name},
                level=logging.DEBUG
            )

        def _log_parameters(function_name: str, parameters: Dict[str, Any]):
            parameter_names = sorted(str(key) for key in parameters.keys()) if parameters else []
            parameter_shapes = {
                str(key): _summarize_plugin_parameter_value(value)
                for key, value in parameters.items()
            } if parameters else {}
            log_event(
                f"[PLUGIN_FUNCTION_LOGGER] Function parameters",
                extra={
                    "plugin_name": plugin_name,
                    "function_name": function_name,
                    "parameter_count": len(parameter_names),
                    "parameter_names": parameter_names,
                    "parameter_shapes": parameter_shapes
                },
                level=logging.DEBUG
            )

        def _log_success(function_name: str, result: Any, duration_ms: float):
            result_preview, result_summary = _build_plugin_result_logging_payload(
                plugin_name,
                function_name,
                result,
            )
            log_event(
                f"[PLUGIN_FUNCTION_LOGGER] Function completed successfully",
                extra={
                    "plugin_name": plugin_name,
                    "function_name": function_name,
                    "result_preview": result_preview,
                    "result_summary": result_summary,
                    "duration_ms": duration_ms,
                    "full_function_name": f"{plugin_name}.{function_name}"
                },
                level=logging.INFO
            )

        def _log_failure(function_name: str, error: Any, duration_ms: float, refused: bool = False):
            log_event(
                f"[PLUGIN_FUNCTION_LOGGER] Function failed with error",
                extra={
                    "plugin_name": plugin_name,
                    "function_name": function_name,
                    "duration_ms": duration_ms,
                    "error_message": (
                        sanitize_plugin_invocation_value(str(error), max_string_length=500)
                        if log_content else CONTENT_NOT_LOGGED
                    ),
                    "full_function_name": f"{plugin_name}.{function_name}"
                },
                # A call refused for what it asked did nothing and may be asked again.
                level=logging.WARNING if refused else logging.ERROR
            )

        def _resolve_function_name(wrapper_func: Callable) -> str:
            return (
                getattr(wrapper_func, '__kernel_function_name__', None)
                or getattr(func, '__kernel_function_name__', None)
                or getattr(func, '__name__', 'unknown')
            )

        def _log_completion(function_name, result, parameters, start_time, invocation_id, outcome):
            _validate_numeric_plugin_result(result)
            end_time = time.time()
            duration_ms = (end_time - start_time) * 1000
            error_message = sanitize_plugin_invocation_value(outcome.error_message)
            refused = False
            if error_message is None and is_failed_result(result):
                # The plugin returned an error typed as a failed call (functions_call_outcomes,
                # from 1.0.329). Its record says so, as for one the plugin reported: every route
                # reads this record. Before, only reported calls were failed here.
                error_message = sanitize_plugin_invocation_value(_failed_result_text(result))
                refused = is_refused_result(result)
                report_action_usage_failure()
            if error_message is None:
                _log_success(function_name, result, duration_ms)
            else:
                _log_failure(function_name, error_message, duration_ms, refused=refused)
            log_plugin_invocation(
                plugin_name=plugin_name,
                function_name=function_name,
                parameters=parameters,
                result=result,
                start_time=start_time,
                end_time=end_time,
                success=error_message is None,
                error_message=error_message,
                invocation_id=invocation_id,
                log_content=log_content,
            )

        if is_async_callable:
            @functools.wraps(func)
            async def wrapper(*args, **kwargs):
                start_time = time.time()
                invocation_id = str(uuid.uuid4())
                function_name = _resolve_function_name(wrapper)
                _log_start(function_name)
                parameters = _build_parameters(args, kwargs)
                _log_parameters(function_name, parameters)
                log_plugin_invocation_started(
                    plugin_name=plugin_name,
                    function_name=function_name,
                    parameters=parameters,
                    invocation_id=invocation_id,
                )

                try:
                    with _capture_plugin_invocation_outcome() as outcome:
                        result = await func(*args, **kwargs)
                    _log_completion(function_name, result, parameters, start_time, invocation_id, outcome)

                    return result

                except (Exception, asyncio.CancelledError) as e:
                    end_time = time.time()
                    duration_ms = (end_time - start_time) * 1000
                    _log_failure(function_name, e, duration_ms)

                    log_plugin_invocation(
                        plugin_name=plugin_name,
                        function_name=function_name,
                        parameters=parameters,
                        result=None,
                        start_time=start_time,
                        end_time=end_time,
                        success=False,
                        error_message="Agent execution was cancelled." if isinstance(e, asyncio.CancelledError) else str(e),
                        invocation_id=invocation_id,
                        log_content=log_content,
                    )

                    raise
        else:
            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                start_time = time.time()
                invocation_id = str(uuid.uuid4())
                function_name = _resolve_function_name(wrapper)
                _log_start(function_name)
                parameters = _build_parameters(args, kwargs)
                _log_parameters(function_name, parameters)
                log_plugin_invocation_started(
                    plugin_name=plugin_name,
                    function_name=function_name,
                    parameters=parameters,
                    invocation_id=invocation_id,
                )

                try:
                    with _capture_plugin_invocation_outcome() as outcome:
                        result = func(*args, **kwargs)
                    if inspect.isawaitable(result):
                        log_event(
                            "[PLUGIN_FUNCTION_LOGGER] Awaitable returned from sync wrapper; deferring completion logging",
                            extra={
                                "plugin_name": plugin_name,
                                "function_name": function_name,
                                "full_function_name": f"{plugin_name}.{function_name}",
                            },
                            level=logging.WARNING,
                        )

                        async def _await_and_log(awaitable_result):
                            try:
                                with _capture_plugin_invocation_outcome(outcome):
                                    awaited_value = await awaitable_result
                                _log_completion(
                                    function_name, awaited_value, parameters, start_time, invocation_id, outcome,
                                )
                                return awaited_value
                            except (Exception, asyncio.CancelledError) as await_error:
                                end_time = time.time()
                                duration_ms = (end_time - start_time) * 1000
                                _log_failure(function_name, await_error, duration_ms)
                                log_plugin_invocation(
                                    plugin_name=plugin_name,
                                    function_name=function_name,
                                    parameters=parameters,
                                    result=None,
                                    start_time=start_time,
                                    end_time=end_time,
                                    success=False,
                                    error_message="Agent execution was cancelled." if isinstance(await_error, asyncio.CancelledError) else str(await_error),
                                    invocation_id=invocation_id,
                                    log_content=log_content,
                                )
                                raise

                        return _await_and_log(result)

                    _log_completion(function_name, result, parameters, start_time, invocation_id, outcome)

                    return result

                except Exception as e:
                    end_time = time.time()
                    duration_ms = (end_time - start_time) * 1000
                    _log_failure(function_name, e, duration_ms)

                    log_plugin_invocation(
                        plugin_name=plugin_name,
                        function_name=function_name,
                        parameters=parameters,
                        result=None,
                        start_time=start_time,
                        end_time=end_time,
                        success=False,
                        error_message=str(e),
                        invocation_id=invocation_id,
                        log_content=log_content,
                    )

                    raise

        setattr(wrapper, '__plugin_invocation_logger_wrapped__', True)

        return wrapper
    return decorator


def wrap_kernel_function(original_func: Callable, plugin_name: str) -> Callable:
    """Wrap a kernel function to add logging."""
    return plugin_function_logger(plugin_name)(original_func)


def auto_wrap_plugin_functions(plugin_instance, plugin_name: str):
    """Automatically wrap all kernel_function decorated methods in a plugin instance."""
    for attr_name in dir(plugin_instance):
        if attr_name.startswith('_'):
            continue

        attr = getattr(plugin_instance, attr_name)

        # Check if it's a method with the kernel_function decorator
        if not callable(attr):
            continue

        if getattr(attr, '__plugin_invocation_logger_wrapped__', False):
            continue

        if getattr(attr, '__kernel_function__', False) or getattr(attr, '__sk_function__', False):
            # Wrap the method
            wrapped_method = plugin_function_logger(plugin_name)(attr)
            object.__setattr__(plugin_instance, attr_name, wrapped_method)

    return plugin_instance
