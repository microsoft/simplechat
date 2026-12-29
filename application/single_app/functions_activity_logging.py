# functions_activity_logging.py
"""
Activity logging functions for tracking chat and user interactions.
This module provides functions to log various types of user activity
for analytics and monitoring purposes.
"""

import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Optional, Dict, Any
from azure.cosmos.exceptions import CosmosResourceExistsError
from functions_appinsights import log_event
from functions_debug import debug_print
from config import cosmos_activity_logs_container
from runtime_usage import UsageTarget, build_usage_record


# Names other modules take from this one, through `from functions_activity_logging import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "coerce_activity_log_user_id",
    "maybe_log_authenticated_request_login",
]


def log_runtime_usage(target, **fields):
    """Persist only the explicit metadata contract; never log a tool invocation object."""
    try:
        record = build_usage_record(target, **fields)
        _create_activity_record(record, idempotency_key=f"runtime:{fields['attempt_id']}")
    except Exception as error:
        log_event(
            "[ACTIVITY_LOGGING] Runtime usage could not be recorded.",
            extra={"error_type": type(error).__name__, "outcome": "usage_write_failed"},
            level=logging.ERROR,
        )


def build_activity_log_id(activity_type, user_id, idempotency_key):
    """Build the stable activity record ID used for idempotent writes."""
    if not isinstance(idempotency_key, str) or not idempotency_key or len(idempotency_key) > 512:
        raise ValueError("The activity idempotency key is invalid.")
    return str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"simplechat:{activity_type}:{user_id}:{idempotency_key}",
    ))


def _create_activity_record(record, idempotency_key=None):
    if idempotency_key is not None:
        record["id"] = build_activity_log_id(
            record['activity_type'], record['user_id'], idempotency_key
        )
    try:
        cosmos_activity_logs_container.create_item(body=record)
    except CosmosResourceExistsError:
        if idempotency_key is None:
            raise
        return cosmos_activity_logs_container.read_item(item=record["id"], partition_key=record["user_id"])
    return record


def coerce_activity_log_user_id(user_id: Any) -> str:
    """Extract a stable string user id from a scalar or session-style identity payload."""
    if user_id is None:
        return ''

    if isinstance(user_id, str):
        return user_id.strip()

    if isinstance(user_id, dict):
        for key in ('oid', 'sub', 'id', 'user_id'):
            candidate = user_id.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return ''

    return str(user_id).strip()


USER_LOGIN_ACTIVITY_SESSION_KEY = 'last_user_login_activity_epoch'
USER_LOGIN_ACTIVITY_MIN_INTERVAL_SECONDS = 15 * 60


def _parse_session_epoch(session_state: Optional[dict], session_key: str) -> Optional[int]:
    """Safely parse an epoch value stored in session state."""
    if session_state is None:
        return None

    raw_epoch = session_state.get(session_key)
    if raw_epoch is None:
        return None

    try:
        return int(float(raw_epoch))
    except (TypeError, ValueError):
        return None


def record_user_login_session_activity(
    session_state: Optional[dict],
    now_epoch: Optional[int] = None
) -> Optional[int]:
    """Persist the last time login activity was recorded for the current session."""
    if session_state is None:
        return None

    resolved_epoch = int(now_epoch if now_epoch is not None else time.time())
    session_state[USER_LOGIN_ACTIVITY_SESSION_KEY] = resolved_epoch

    if hasattr(session_state, 'modified'):
        session_state.modified = True

    return resolved_epoch


def maybe_log_authenticated_request_login(
    user_id: str,
    session_state: Optional[dict],
    request_path: str,
    request_method: str = 'GET',
    now_epoch: Optional[int] = None,
    login_method: str = 'authenticated_request',
    min_interval_seconds: int = USER_LOGIN_ACTIVITY_MIN_INTERVAL_SECONDS
) -> bool:
    """
    Log a throttled login-style activity for authenticated browser requests.

    This captures passive SSO/session-based access that never re-enters the
    explicit OAuth callback, while preventing per-request log spam.
    """
    if not user_id or session_state is None:
        return False

    normalized_method = (request_method or '').upper()
    if normalized_method != 'GET':
        return False

    resolved_epoch = int(now_epoch if now_epoch is not None else time.time())
    last_logged_epoch = _parse_session_epoch(session_state, USER_LOGIN_ACTIVITY_SESSION_KEY)
    if last_logged_epoch is not None and (resolved_epoch - last_logged_epoch) < min_interval_seconds:
        return False

    log_user_login(
        user_id,
        login_method,
        activity_details={
            'auth_signal': 'authenticated_request',
            'request_path': request_path,
            'request_method': normalized_method,
            'is_interactive_login': False
        }
    )
    record_user_login_session_activity(session_state, resolved_epoch)
    return True


def _parse_activity_timestamp_sort_value(timestamp_value: Any) -> Optional[float]:
    """Convert an activity timestamp string into a comparable UTC epoch value."""
    if not timestamp_value:
        return None

    try:
        parsed_timestamp = datetime.fromisoformat(str(timestamp_value).replace('Z', '+00:00'))
        if parsed_timestamp.tzinfo is None:
            parsed_timestamp = parsed_timestamp.replace(tzinfo=timezone.utc)
        return parsed_timestamp.timestamp()
    except (TypeError, ValueError):
        return None


def _select_latest_activity_timestamp(activity_records: list) -> Optional[str]:
    """Return the newest timestamp or created_at value from activity records."""
    fallback_timestamp = None
    latest_timestamp = None
    latest_sort_value = None

    for record in activity_records:
        if not isinstance(record, dict):
            continue

        for timestamp_value in (record.get('timestamp'), record.get('created_at')):
            if not timestamp_value:
                continue

            timestamp_text = str(timestamp_value)
            if fallback_timestamp is None:
                fallback_timestamp = timestamp_text

            sort_value = _parse_activity_timestamp_sort_value(timestamp_text)
            if sort_value is None:
                continue

            if latest_sort_value is None or sort_value > latest_sort_value:
                latest_sort_value = sort_value
                latest_timestamp = timestamp_text

    return latest_timestamp or fallback_timestamp


def get_user_login_activity_summary(user_id: Any) -> Dict[str, Any]:
    """Return live login activity metrics from activity_logs for one user."""
    normalized_user_id = coerce_activity_log_user_id(user_id)
    summary = {
        'total_logins': 0,
        'last_login': None,
        'total_logins_lookup_succeeded': False,
        'last_login_lookup_succeeded': False,
    }

    if not normalized_user_id:
        return summary

    login_params = [{'name': '@user_id', 'value': normalized_user_id}]

    try:
        total_logins_query = """
            SELECT VALUE COUNT(1) FROM c
            WHERE c.user_id = @user_id AND c.activity_type = 'user_login'
        """
        total_logins = list(cosmos_activity_logs_container.query_items(
            query=total_logins_query,
            parameters=login_params,
            partition_key=normalized_user_id
        ))
        summary['total_logins'] = int(total_logins[0] or 0) if total_logins else 0
        summary['total_logins_lookup_succeeded'] = True
    except Exception as ex:
        debug_print(f"[ACTIVITY_LOGGING] Could not query login count for user {normalized_user_id}: {ex}")
        log_event(
            message=f"[ActivityLogging] Error querying user login count: {ex}",
            extra={'user_id': normalized_user_id, 'error': str(ex)},
            level=logging.ERROR,
            debug_only=True
        )

    try:
        latest_login_records = []
        for order_by_field in ('timestamp', 'created_at'):
            latest_login_query = f"""
                SELECT TOP 1 c.timestamp, c.created_at FROM c
                WHERE c.user_id = @user_id
                AND c.activity_type = 'user_login'
                AND IS_DEFINED(c.{order_by_field})
                ORDER BY c.{order_by_field} DESC
            """
            latest_login_records.extend(list(cosmos_activity_logs_container.query_items(
                query=latest_login_query,
                parameters=login_params,
                partition_key=normalized_user_id
            )))

        summary['last_login'] = _select_latest_activity_timestamp(latest_login_records)
        summary['last_login_lookup_succeeded'] = True
    except Exception as ex:
        debug_print(f"[ACTIVITY_LOGGING] Could not query latest login for user {normalized_user_id}: {ex}")
        log_event(
            message=f"[ActivityLogging] Error querying latest user login: {ex}",
            extra={'user_id': normalized_user_id, 'error': str(ex)},
            level=logging.ERROR,
            debug_only=True
        )

    return summary


def _get_email_domain(email: str) -> str:
    """Return only the email domain for low-sensitivity audit metadata."""
    normalized_email = (email or '').strip()
    if '@' not in normalized_email:
        return ''
    return normalized_email.split('@', 1)[1].lower()


def _build_contact_metadata(name: str, email: str, organization: str) -> Dict[str, Any]:
    """Reduce contact fields to the minimum metadata needed for audit and telemetry."""
    return {
        'name_provided': bool((name or '').strip()),
        'email_domain': _get_email_domain(email),
        'organization_length': len((organization or '').strip()),
    }

def log_chat_activity(
    user_id: str,
    conversation_id: str,
    message_type: str,
    message_length: int = 0,
    has_document_search: bool = False,
    has_image_generation: bool = False,
    document_scope: Optional[str] = None,
    chat_context: Optional[str] = None,
    workspace_type: Optional[str] = None,
    group_id: Optional[str] = None,
    public_workspace_id: Optional[str] = None,
    additional_context: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Log chat activity to activity_logs and App Insights.
    
    Args:
        user_id (str): The ID of the user performing the action
        conversation_id (str): The ID of the conversation
        message_type (str): Type of message (e.g., 'user_message', 'assistant_message')
        message_length (int, optional): Length of the message content
        has_document_search (bool, optional): Whether document search was used
        has_image_generation (bool, optional): Whether image generation was used
        document_scope (str, optional): Scope of document search if used
        chat_context (str, optional): Context or type of chat session
        workspace_type (str, optional): Workspace category for the message
        group_id (str, optional): Group id for group-scoped conversations
        public_workspace_id (str, optional): Public workspace id when applicable
        additional_context (dict, optional): Additional message context for analytics
    """

    try:
        normalized_document_scope = str(document_scope or '').strip() or None
        normalized_chat_context = str(chat_context or '').strip() or None
        normalized_workspace_type = str(workspace_type or '').strip() or None
        normalized_group_id = str(group_id or '').strip() or None
        normalized_public_workspace_id = str(public_workspace_id or '').strip() or None
        normalized_additional_context = dict(additional_context or {}) if isinstance(additional_context, dict) else None

        if not normalized_workspace_type and normalized_document_scope in {'personal', 'group', 'public'}:
            normalized_workspace_type = normalized_document_scope

        activity_record = {
            'id': str(uuid.uuid4()),
            'activity_type': 'chat_activity',
            'user_id': user_id,
            'timestamp': datetime.utcnow().isoformat(),
            'conversation_id': conversation_id,
            'message_type': message_type,
            'message_length': max(0, int(message_length or 0)),
            'has_document_search': bool(has_document_search),
            'has_image_generation': bool(has_image_generation),
            'document_scope': normalized_document_scope,
            'chat_context': normalized_chat_context,
        }

        if normalized_workspace_type:
            activity_record['workspace_type'] = normalized_workspace_type
        if normalized_group_id:
            activity_record['group_id'] = normalized_group_id
        if normalized_public_workspace_id:
            activity_record['public_workspace_id'] = normalized_public_workspace_id
        if normalized_additional_context:
            activity_record['additional_context'] = normalized_additional_context

        activity_log_persisted = False
        activity_log_error = None
        try:
            cosmos_activity_logs_container.create_item(body=activity_record)
            activity_log_persisted = True
        except Exception as persistence_error:
            activity_log_error = str(persistence_error)
            debug_print(f"Error persisting chat activity for user {user_id}: {activity_log_error}")

        # Log to Application Insights for monitoring
        log_event(
            message="Chat activity logged",
            extra={
                'user_id': user_id,
                'conversation_id': conversation_id,
                'message_type': message_type,
                'message_length': activity_record['message_length'],
                'has_document_search': has_document_search,
                'has_image_generation': has_image_generation,
                'document_scope': normalized_document_scope,
                'chat_context': normalized_chat_context,
                'workspace_type': normalized_workspace_type,
                'group_id': normalized_group_id,
                'public_workspace_id': normalized_public_workspace_id,
                'activity_type': 'chat_activity',
                'activity_record_id': activity_record['id'],
                'activity_log_persisted': activity_log_persisted,
                'activity_log_error': activity_log_error,
                'additional_context': normalized_additional_context,
            },
            level=logging.INFO if activity_log_persisted else logging.WARNING
        )
        debug_print(
            f"Logged chat activity: {message_type} for user {user_id} "
            f"(persisted={activity_log_persisted})"
        )
        
    except Exception as e:
        # Log error but don't break the chat flow
        log_event(
            message=f"Error logging chat activity: {str(e)}",
            extra={
                'user_id': user_id,
                'conversation_id': conversation_id,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"Error logging chat activity for user {user_id}: {str(e)}")


def log_user_activity(
    user_id: str,
    activity_type: str,
    activity_details: Optional[dict] = None
) -> None:
    """
    Log general user activity for analytics and monitoring.
    
    Args:
        user_id (str): The ID of the user performing the action
        activity_type (str): Type of activity (e.g., 'login', 'logout', 'file_upload')
        activity_details (dict, optional): Additional details about the activity
    """
    
    try:
        # Create activity data
        activity_data = {
            'user_id': user_id,
            'activity_type': activity_type,
            'timestamp': datetime.utcnow().isoformat()
        }
        
        # Add additional details if provided
        if activity_details:
            activity_data.update(activity_details)
        
        # Log to Application Insights
        log_event(
            message="User activity logged",
            extra=activity_data,
            level=logging.INFO
        )
        debug_print(f"Logged user activity: {activity_type} for user {user_id}")
        
    except Exception as e:
        # Log error but don't break the user flow
        log_event(
            message=f"Error logging user activity: {str(e)}",
            extra={
                'user_id': user_id,
                'activity_type': activity_type,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"Error logging user activity for user {user_id}: {str(e)}")


def log_admin_feedback_email_submission(
    user_id: str,
    admin_email: str,
    feedback_type: str,
    reporter_name: str,
    reporter_email: str,
    organization: str,
    details: str,
    recipient_email: str = 'simplechat@microsoft.com'
) -> None:
    """
    Log an admin-initiated feedback email draft event to the activity log.

    This records that an admin prepared a bug report or feature request email
    from Admin Settings.
    """

    feedback_metadata = {
        'feedback_type': feedback_type,
        'details_length': len(details or ''),
        **_build_contact_metadata(reporter_name, reporter_email, organization),
    }

    try:
        timestamp = datetime.utcnow().isoformat()
        activity_record = {
            'id': str(uuid.uuid4()),
            'partitionKey': user_id,
            'user_id': user_id,
            'timestamp': timestamp,
            'activity_type': 'admin_feedback_email_submission',
            'submission_channel': 'mailto',
            'recipient_email': recipient_email,
            'feedback_submission': feedback_metadata,
        }

        cosmos_activity_logs_container.create_item(body=activity_record)

        log_event(
            message='[Admin Feedback] Mailto draft prepared',
            extra={
                'user_id': user_id,
                'activity_type': 'admin_feedback_email_submission',
                'submission_channel': 'mailto',
                'recipient_email': recipient_email,
                **feedback_metadata,
            },
            level=logging.INFO
        )
        debug_print(f"[ADMIN_FEEDBACK] Logged feedback email submission for user {user_id}")

    except Exception:
        log_event(
            message='[Admin Feedback] Failed to record feedback mailto draft',
            extra={
                'user_id': user_id,
                'feedback_type': feedback_type,
                'activity_type': 'admin_feedback_email_submission',
                'recipient_email': recipient_email,
                'details_length': len(details or ''),
                **_build_contact_metadata(reporter_name, reporter_email, organization),
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )
        debug_print(f"[ADMIN_FEEDBACK] Failed to log feedback email submission for user {user_id}")


def log_user_support_feedback_email_submission(
    user_id: str,
    user_email: str,
    feedback_type: str,
    reporter_name: str,
    reporter_email: str,
    organization: str,
    details: str,
    recipient_email: str,
    source: str = 'support_menu'
) -> None:
    """Log a user-initiated support feedback email draft event."""

    feedback_metadata = {
        'feedback_type': feedback_type,
        'details_length': len(details or ''),
        **_build_contact_metadata(reporter_name, reporter_email, organization),
    }

    try:
        timestamp = datetime.utcnow().isoformat()
        activity_record = {
            'id': str(uuid.uuid4()),
            'partitionKey': user_id,
            'user_id': user_id,
            'timestamp': timestamp,
            'activity_type': 'user_support_feedback_email_submission',
            'submission_channel': 'mailto',
            'recipient_email': recipient_email,
            'source': source,
            'feedback_submission': feedback_metadata,
        }

        cosmos_activity_logs_container.create_item(body=activity_record)

        log_event(
            message='[Support Feedback] Mailto draft prepared',
            extra={
                'user_id': user_id,
                'activity_type': 'user_support_feedback_email_submission',
                'submission_channel': 'mailto',
                'recipient_email': recipient_email,
                'source': source,
                **feedback_metadata,
            },
            level=logging.INFO
        )
        debug_print(f"[SUPPORT_FEEDBACK] Logged support feedback email submission for user {user_id}")

    except Exception:
        log_event(
            message='[Support Feedback] Failed to record support feedback mailto draft',
            extra={
                'user_id': user_id,
                'feedback_type': feedback_type,
                'activity_type': 'user_support_feedback_email_submission',
                'recipient_email': recipient_email,
                'source': source,
                'details_length': len(details or ''),
                **_build_contact_metadata(reporter_name, reporter_email, organization),
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )
        debug_print(f"[SUPPORT_FEEDBACK] Failed to log support feedback email submission for user {user_id}")


def log_admin_release_notifications_registration(
    user_id: str,
    admin_email: str,
    registrant_name: str,
    registrant_email: str,
    organization: str,
    registered_at: str,
    updated_at: str,
    recipient_email: str = 'simplechat@microsoft.com',
    source: str = 'admin_settings'
) -> None:
    """
    Log an admin release notifications registration email draft event.

    This records that an admin prepared a registration email for release
    and community call notifications from Admin Settings.
    """

    registration_metadata = {
        'registered': True,
        'registered_at': registered_at,
        'updated_at': updated_at,
        **_build_contact_metadata(registrant_name, registrant_email, organization),
    }

    try:
        activity_record = {
            'id': str(uuid.uuid4()),
            'partitionKey': user_id,
            'user_id': user_id,
            'timestamp': datetime.utcnow().isoformat(),
            'activity_type': 'admin_release_notifications_registration',
            'registration_channel': 'mailto',
            'recipient_email': recipient_email,
            'source': source,
            'release_notifications_registration': registration_metadata,
        }

        cosmos_activity_logs_container.create_item(body=activity_record)

        log_event(
            message='[Admin Release Notifications] Mailto registration prepared',
            extra={
                'user_id': user_id,
                'activity_type': 'admin_release_notifications_registration',
                'registration_channel': 'mailto',
                'recipient_email': recipient_email,
                'source': source,
                **registration_metadata,
            },
            level=logging.INFO
        )
        debug_print(f"[ADMIN_RELEASE_NOTIFICATIONS] Logged registration for user {user_id}")

    except Exception:
        log_event(
            message='[Admin Release Notifications] Failed to record registration mailto draft',
            extra={
                'user_id': user_id,
                'activity_type': 'admin_release_notifications_registration',
                'recipient_email': recipient_email,
                'source': source,
                **registration_metadata,
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )
        debug_print(f"[ADMIN_RELEASE_NOTIFICATIONS] Failed to log registration for user {user_id}")


def log_web_search_consent_acceptance(
    user_id: str,
    admin_email: str,
    consent_text: str,
    source: str = 'admin_settings'
) -> None:
    """
    Log web search consent acceptance to activity_logs and App Insights.

    Args:
        user_id (str): Admin user ID who accepted the consent.
        admin_email (str): Admin email who accepted the consent.
        consent_text (str): Consent message accepted by the admin.
        source (str, optional): Origin of the consent action.
    """
    try:
        activity_record = {
            'id': str(uuid.uuid4()),
            'activity_type': 'web_search_consent_acceptance',
            'user_id': user_id,
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'accepted_by': {
                'user_id': user_id,
                'email': admin_email
            },
            'source': source,
            'description': consent_text
        }

        cosmos_activity_logs_container.create_item(body=activity_record)

        log_event(
            message=consent_text,
            extra=activity_record,
            level=logging.INFO
        )
        debug_print(f"Logged web search consent acceptance for user {user_id}")

    except Exception as e:
        log_event(
            message=f"Error logging web search consent acceptance: {str(e)}",
            extra={
                'user_id': user_id,
                'admin_email': admin_email,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"Error logging web search consent acceptance for user {user_id}: {str(e)}")


def log_index_auto_fix(
    index_type: str,
    missing_fields: list,
    user_id: str = 'system',
    admin_email: Optional[str] = None
) -> None:
    """
    Log automatic Azure AI Search index field fixes to activity_logs and App Insights.

    Args:
        index_type (str): Type of index fixed ('user', 'group', or 'public').
        missing_fields (list): List of field names that were added.
        user_id (str, optional): User ID triggering the fix. Defaults to 'system'.
        admin_email (str, optional): Admin email if triggered by admin.
    """
    try:
        activity_record = {
            'id': str(uuid.uuid4()),
            'activity_type': 'index_auto_fix',
            'user_id': user_id,
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'index_type': index_type,
            'missing_fields': missing_fields,
            'fields_added': len(missing_fields),
            'trigger': 'automatic',
            'description': f"Automatically added {len(missing_fields)} missing field(s) to {index_type} index: {', '.join(missing_fields)}"
        }

        if admin_email:
            activity_record['admin_email'] = admin_email

        cosmos_activity_logs_container.create_item(body=activity_record)

        log_event(
            message=f"Auto-fixed {index_type} index: added {len(missing_fields)} field(s)",
            extra=activity_record,
            level=logging.INFO
        )
        debug_print(f"Logged index auto-fix for {index_type} index: {', '.join(missing_fields)}")

    except Exception as e:
        log_event(
            message=f"Error logging index auto-fix: {str(e)}",
            extra={
                'user_id': user_id,
                'index_type': index_type,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"Error logging index auto-fix for {index_type}: {str(e)}")


def log_document_upload(
    user_id: str,
    container_type: str,
    document_id: str,
    file_size: int = 0,
    file_type: Optional[str] = None
) -> None:
    """
    Log document upload activity for monitoring.
    Document data is already stored in documents containers.
    
    Args:
        user_id (str): The ID of the user uploading the document
        container_type (str): Type of container ('personal', 'group', 'public')
        document_id (str): The ID of the uploaded document
        file_size (int, optional): Size of the uploaded file in bytes
        file_type (str, optional): Type/extension of the uploaded file
    """
    
    try:
        # Log to Application Insights for monitoring
        log_event(
            message="Document upload logged",
            extra={
                'user_id': user_id,
                'container_type': container_type,
                'document_id': document_id,
                'file_size': file_size,
                'file_type': file_type,
                'activity_type': 'document_upload'
            },
            level=logging.INFO
        )
        debug_print(f"Logged document upload for user {user_id}")
        
    except Exception as e:
        # Log error but don't break the upload flow
        log_event(
            message=f"Error logging document upload activity: {str(e)}",
            extra={
                'user_id': user_id,
                'document_id': document_id,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"Error logging document upload for user {user_id}: {str(e)}")


def log_document_creation_transaction(
    user_id: str,
    document_id: str,
    workspace_type: str,
    file_name: str,
    file_type: Optional[str] = None,
    file_size: Optional[int] = None,
    page_count: Optional[int] = None,
    embedding_tokens: Optional[int] = None,
    embedding_model: Optional[str] = None,
    version: Optional[int] = None,
    author: Optional[str] = None,
    title: Optional[str] = None,
    subject: Optional[str] = None,
    publication_date: Optional[str] = None,
    keywords: Optional[list] = None,
    abstract: Optional[str] = None,
    group_id: Optional[str] = None,
    public_workspace_id: Optional[str] = None,
    additional_metadata: Optional[dict] = None,
    *,
    idempotency_key: Optional[str] = None,
) -> Optional[dict]:
    """
    Log comprehensive document creation transaction to activity_logs container.
    This creates a permanent record of the document creation that persists even if the document is deleted.
    
    Args:
        user_id (str): The ID of the user who created the document
        document_id (str): The ID of the created document
        workspace_type (str): Type of workspace ('personal', 'group', 'public')
        file_name (str): Name of the uploaded file
        file_type (str, optional): File extension/type (.pdf, .docx, etc.)
        file_size (int, optional): Size of the file in bytes
        page_count (int, optional): Number of pages/chunks processed
        embedding_tokens (int, optional): Total embedding tokens used
        embedding_model (str, optional): Embedding model deployment name
        version (int, optional): Document version
        author (str, optional): Document author (from metadata)
        title (str, optional): Document title (from metadata)
        subject (str, optional): Document subject (from metadata)
        publication_date (str, optional): Document publication date (from metadata)
        keywords (list, optional): Document keywords (from metadata)
        abstract (str, optional): Document abstract (from metadata)
        group_id (str, optional): Group ID if group workspace
        public_workspace_id (str, optional): Public workspace ID if public workspace
        additional_metadata (dict, optional): Any additional metadata to store
    """
    
    try:
        # Create comprehensive activity log record
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'document_creation',
            'workspace_type': workspace_type,
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'document': {
                'document_id': document_id,
                'file_name': file_name,
                'file_type': file_type,
                'file_size_bytes': file_size,
                'page_count': page_count,
                'version': version
            },
            'embedding_usage': {
                'total_tokens': embedding_tokens,
                'model_deployment_name': embedding_model
            },
            'document_metadata': {
                'author': author,
                'title': title,
                'subject': subject,
                'publication_date': publication_date,
                'keywords': keywords or [],
                'abstract': abstract
            },
            'workspace_context': {}
        }
        
        # Add workspace-specific context
        if workspace_type == 'group' and group_id:
            activity_record['workspace_context']['group_id'] = group_id
        elif workspace_type == 'public' and public_workspace_id:
            activity_record['workspace_context']['public_workspace_id'] = public_workspace_id
            
        # Add any additional metadata
        if additional_metadata:
            activity_record['additional_metadata'] = additional_metadata
            
        # Save to activity_logs container for permanent record
        activity_record = _create_activity_record(activity_record, idempotency_key)
        
        # Also log to Application Insights for monitoring
        log_event(
            message="[ACTIVITY_LOGGING] Document creation transaction recorded.",
            extra={"document_id": document_id, "workspace_type": workspace_type},
            level=logging.INFO
        )
        debug_print(f"Logged document creation transaction: {document_id} for user {user_id}")
        return activity_record

        
    except Exception as e:
        # Log error but don't break the document creation flow
        log_event(
            message="[ACTIVITY_LOGGING] Document creation transaction could not be recorded.",
            extra={
                'user_id': user_id,
                'document_id': document_id,
                'workspace_type': workspace_type,
                'error_type': type(e).__name__
            },
            level=logging.ERROR
        )
        return None


def log_document_deletion_transaction(
    user_id: str,
    document_id: str,
    workspace_type: str,
    file_name: str,
    file_type: Optional[str] = None,
    page_count: Optional[int] = None,
    version: Optional[int] = None,
    group_id: Optional[str] = None,
    public_workspace_id: Optional[str] = None,
    document_metadata: Optional[dict] = None
) -> None:
    """
    Log document deletion transaction to activity_logs container.
    This creates a permanent record of the document deletion.
    
    Args:
        user_id (str): The ID of the user who deleted the document
        document_id (str): The ID of the deleted document
        workspace_type (str): Type of workspace ('personal', 'group', 'public')
        file_name (str): Name of the deleted file
        file_type (str, optional): File extension/type (.pdf, .docx, etc.)
        page_count (int, optional): Number of pages/chunks that were stored
        version (int, optional): Document version
        group_id (str, optional): Group ID if group workspace
        public_workspace_id (str, optional): Public workspace ID if public workspace
        document_metadata (dict, optional): Full document metadata for reference
    """
    
    try:
        import uuid
        
        # Create deletion activity log record
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'document_deletion',
            'workspace_type': workspace_type,
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'document': {
                'document_id': document_id,
                'file_name': file_name,
                'file_type': file_type,
                'page_count': page_count,
                'version': version
            },
            'workspace_context': {}
        }
        
        # Add workspace-specific context
        if workspace_type == 'group' and group_id:
            activity_record['workspace_context']['group_id'] = group_id
        elif workspace_type == 'public' and public_workspace_id:
            activity_record['workspace_context']['public_workspace_id'] = public_workspace_id
            
        # Add full document metadata if provided
        if document_metadata:
            activity_record['deleted_document_metadata'] = document_metadata
            
        # Save to activity_logs container for permanent record
        cosmos_activity_logs_container.create_item(body=activity_record)
        
        # Also log to Application Insights for monitoring
        log_event(
            message="Document deletion transaction logged",
            extra=activity_record,
            level=logging.INFO
        )
        
        debug_print(f"Logged document deletion transaction: {document_id} for user {user_id}")
        
    except Exception as e:
        # Log error but don't break the document deletion flow
        log_event(
            message=f"Error logging document deletion transaction: {str(e)}",
            extra={
                'user_id': user_id,
                'document_id': document_id,
                'workspace_type': workspace_type,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"Error logging document deletion transaction for user {user_id}: {str(e)}")


def log_document_metadata_update_transaction(
    user_id: str,
    document_id: str,
    workspace_type: str,
    file_name: str,
    updated_fields: dict,
    file_type: Optional[str] = None,
    group_id: Optional[str] = None,
    public_workspace_id: Optional[str] = None,
    additional_metadata: Optional[dict] = None
) -> None:
    """
    Log document metadata update transaction to activity_logs container.
    This creates a permanent record of metadata modifications.
    
    Args:
        user_id (str): The ID of the user who updated the metadata
        document_id (str): The ID of the updated document
        workspace_type (str): Type of workspace ('personal', 'group', 'public')
        file_name (str): Name of the document file
        updated_fields (dict): Dictionary of fields that were updated with their new values
        file_type (str, optional): File extension/type (.pdf, .docx, etc.)
        group_id (str, optional): Group ID if group workspace
        public_workspace_id (str, optional): Public workspace ID if public workspace
        additional_metadata (dict, optional): Any additional metadata to store
    """
    
    try:
        import uuid
        
        # Create metadata update activity log record
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'document_metadata_update',
            'workspace_type': workspace_type,
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'document': {
                'document_id': document_id,
                'file_name': file_name,
                'file_type': file_type
            },
            'updated_fields': updated_fields,
            'workspace_context': {}
        }
        
        # Add workspace-specific context
        if workspace_type == 'group' and group_id:
            activity_record['workspace_context']['group_id'] = group_id
        elif workspace_type == 'public' and public_workspace_id:
            activity_record['workspace_context']['public_workspace_id'] = public_workspace_id
            
        # Add any additional metadata
        if additional_metadata:
            activity_record['additional_metadata'] = additional_metadata
            
        # Save to activity_logs container for permanent record
        cosmos_activity_logs_container.create_item(body=activity_record)
        
        # Also log to Application Insights for monitoring
        log_event(
            message="Document metadata update transaction logged",
            extra=activity_record,
            level=logging.INFO
        )
        
        debug_print(f"Logged document metadata update transaction: {document_id} for user {user_id}")
        
    except Exception as e:
        # Log error but don't break the document update flow
        log_event(
            message=f"Error logging document metadata update transaction: {str(e)}",
            extra={
                'user_id': user_id,
                'document_id': document_id,
                'workspace_type': workspace_type,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"Error logging document metadata update transaction for user {user_id}: {str(e)}")


def log_token_usage(
    user_id: str,
    token_type: str,
    total_tokens: int,
    model: str,
    workspace_type: Optional[str] = None,
    prompt_tokens: Optional[int] = None,
    completion_tokens: Optional[int] = None,
    document_id: Optional[str] = None,
    file_name: Optional[str] = None,
    conversation_id: Optional[str] = None,
    message_id: Optional[str] = None,
    group_id: Optional[str] = None,
    public_workspace_id: Optional[str] = None,
    additional_context: Optional[dict] = None,
    *,
    idempotency_key: Optional[str] = None,
) -> Optional[dict]:
    """
    Log token usage to activity_logs container for easy reporting and analytics.
    Supports both embedding tokens (document processing) and chat tokens (conversations).
    
    Args:
        user_id (str): The ID of the user whose action consumed tokens
        token_type (str): Type of token usage ('embedding' or 'chat')
        total_tokens (int): Total tokens consumed
        model (str): Model deployment name used
        workspace_type (str, optional): Type of workspace ('personal', 'group', 'public')
        prompt_tokens (int, optional): Prompt tokens (for chat)
        completion_tokens (int, optional): Completion tokens (for chat)
        document_id (str, optional): Document ID (for embedding)
        file_name (str, optional): File name (for embedding)
        conversation_id (str, optional): Conversation ID (for chat)
        message_id (str, optional): Message ID (for chat)
        group_id (str, optional): Group ID if group workspace
        public_workspace_id (str, optional): Public workspace ID if public workspace
        additional_context (dict, optional): Any additional context to store
    """
    
    try:
        # Create token usage activity log record
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'token_usage',
            'token_type': token_type,
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'usage': {
                'total_tokens': total_tokens,
                'model': model
            },
            'workspace_type': workspace_type,
            'workspace_context': {}
        }
        
        # Add token type specific details
        if token_type == 'embedding':
            activity_record['embedding_details'] = {
                'document_id': document_id,
                'file_name': file_name
            }
        elif token_type == 'chat':
            activity_record['usage']['prompt_tokens'] = prompt_tokens
            activity_record['usage']['completion_tokens'] = completion_tokens
            activity_record['chat_details'] = {
                'conversation_id': conversation_id,
                'message_id': message_id
            }
        
        # Add workspace-specific context
        if group_id:
            activity_record['workspace_context']['group_id'] = group_id
        if public_workspace_id:
            activity_record['workspace_context']['public_workspace_id'] = public_workspace_id
            
        # Add any additional context
        if additional_context:
            activity_record['additional_context'] = additional_context
            
        # Save to activity_logs container
        activity_record = _create_activity_record(activity_record, idempotency_key)
        
        # Also log to Application Insights for monitoring
        log_event(
            message=f"[ACTIVITY_LOGGING] Token usage recorded: {token_type} - {total_tokens} tokens.",
            extra=activity_record,
            level=logging.INFO
        )
        debug_print(f"Logged token usage: {token_type} - {total_tokens} tokens for user {user_id}")
        return activity_record
        
    except Exception as e:
        # Log error but don't break the flow
        log_event(
            message="[ACTIVITY_LOGGING] Token usage could not be recorded.",
            extra={
                'user_id': user_id,
                'token_type': token_type,
                'total_tokens': total_tokens,
                'error_type': type(e).__name__
            },
            level=logging.ERROR
        )
        return None


def log_conversation_creation(
    user_id: str,
    conversation_id: str,
    title: str,
    workspace_type: str = 'personal',
    context: list = None,
    tags: list = None,
    group_id: str = None,
    public_workspace_id: str = None,
    additional_context: dict = None
) -> None:
    """
    Log conversation creation to the activity_logs container.
    
    Args:
        user_id (str): The ID of the user creating the conversation
        conversation_id (str): The unique ID of the conversation
        title (str): The conversation title
        workspace_type (str, optional): Type of workspace ('personal', 'group', 'public')
        context (list, optional): Conversation context array
        tags (list, optional): Conversation tags array
        group_id (str, optional): Group ID if in group workspace
        public_workspace_id (str, optional): Public workspace ID if applicable
        additional_context (dict, optional): Any additional context information
    """
    try:
        # Build activity log
        activity_log = {
            'id': str(uuid.uuid4()),
            'activity_type': 'conversation_creation',
            'user_id': user_id,
            'timestamp': datetime.utcnow().isoformat(),
            'conversation': {
                'conversation_id': conversation_id,
                'title': title,
                'context': context or [],
                'tags': tags or []
            },
            'workspace_type': workspace_type,
            'workspace_context': {}
        }
        
        # Add workspace-specific context
        if workspace_type == 'group' and group_id:
            activity_log['workspace_context']['group_id'] = group_id
        elif workspace_type == 'public' and public_workspace_id:
            activity_log['workspace_context']['public_workspace_id'] = public_workspace_id
        
        # Add additional context if provided
        if additional_context:
            activity_log['additional_context'] = additional_context
        
        # Save to activity logs container
        cosmos_activity_logs_container.upsert_item(activity_log)
        
        debug_print(f"✅ Logged conversation creation: {conversation_id}")
        
    except Exception as e:
        # Non-blocking error handling
        debug_print(f"⚠️ Error logging conversation creation: {str(e)}")
        log_event(
            message=f"Error logging conversation creation: {str(e)}",
            extra={
                'user_id': user_id,
                'conversation_id': conversation_id,
                'error': str(e)
            },
            level=logging.ERROR
        )


def log_conversation_deletion(
    user_id: str,
    conversation_id: str,
    title: str,
    workspace_type: str = 'personal',
    context: list = None,
    tags: list = None,
    is_archived: bool = False,
    is_bulk_operation: bool = False,
    group_id: str = None,
    public_workspace_id: str = None,
    additional_context: dict = None
) -> None:
    """
    Log conversation deletion to the activity_logs container.
    
    Args:
        user_id (str): The ID of the user deleting the conversation
        conversation_id (str): The unique ID of the conversation
        title (str): The conversation title
        workspace_type (str, optional): Type of workspace ('personal', 'group', 'public')
        context (list, optional): Conversation context array
        tags (list, optional): Conversation tags array
        is_archived (bool, optional): Whether the conversation was archived before deletion
        is_bulk_operation (bool, optional): Whether this is part of a bulk deletion
        group_id (str, optional): Group ID if in group workspace
        public_workspace_id (str, optional): Public workspace ID if applicable
        additional_context (dict, optional): Any additional context information
    """
    try:
        # Build activity log
        activity_log = {
            'id': str(uuid.uuid4()),
            'activity_type': 'conversation_deletion',
            'user_id': user_id,
            'timestamp': datetime.utcnow().isoformat(),
            'conversation': {
                'conversation_id': conversation_id,
                'title': title,
                'context': context or [],
                'tags': tags or []
            },
            'deletion_details': {
                'is_archived': is_archived,
                'is_bulk_operation': is_bulk_operation
            },
            'workspace_type': workspace_type,
            'workspace_context': {}
        }
        
        # Add workspace-specific context
        if workspace_type == 'group' and group_id:
            activity_log['workspace_context']['group_id'] = group_id
        elif workspace_type == 'public' and public_workspace_id:
            activity_log['workspace_context']['public_workspace_id'] = public_workspace_id
        
        # Add additional context if provided
        if additional_context:
            activity_log['additional_context'] = additional_context
        
        # Save to activity logs container
        cosmos_activity_logs_container.upsert_item(activity_log)
        
        debug_print(f"✅ Logged conversation deletion: {conversation_id} (archived: {is_archived}, bulk: {is_bulk_operation})")
        
    except Exception as e:
        # Non-blocking error handling
        debug_print(f"⚠️ Error logging conversation deletion: {str(e)}")
        log_event(
            message=f"Error logging conversation deletion: {str(e)}",
            extra={
                'user_id': user_id,
                'conversation_id': conversation_id,
                'error': str(e)
            },
            level=logging.ERROR
        )


def log_conversation_archival(
    user_id: str,
    conversation_id: str,
    title: str,
    workspace_type: str = 'personal',
    context: list = None,
    tags: list = None,
    group_id: str = None,
    public_workspace_id: str = None,
    additional_context: dict = None
) -> None:
    """
    Log conversation archival to the activity_logs container.
    
    Args:
        user_id (str): The ID of the user archiving the conversation
        conversation_id (str): The unique ID of the conversation
        title (str): The conversation title
        workspace_type (str, optional): Type of workspace ('personal', 'group', 'public')
        context (list, optional): Conversation context array
        tags (list, optional): Conversation tags array
        group_id (str, optional): Group ID if in group workspace
        public_workspace_id (str, optional): Public workspace ID if applicable
        additional_context (dict, optional): Any additional context information
    """
    try:
        # Build activity log
        activity_log = {
            'id': str(uuid.uuid4()),
            'activity_type': 'conversation_archival',
            'user_id': user_id,
            'timestamp': datetime.utcnow().isoformat(),
            'conversation': {
                'conversation_id': conversation_id,
                'title': title,
                'context': context or [],
                'tags': tags or []
            },
            'workspace_type': workspace_type,
            'workspace_context': {}
        }
        
        # Add workspace-specific context
        if workspace_type == 'group' and group_id:
            activity_log['workspace_context']['group_id'] = group_id
        elif workspace_type == 'public' and public_workspace_id:
            activity_log['workspace_context']['public_workspace_id'] = public_workspace_id
        
        # Add additional context if provided
        if additional_context:
            activity_log['additional_context'] = additional_context
        
        # Save to activity logs container
        cosmos_activity_logs_container.upsert_item(activity_log)
        
        debug_print(f"✅ Logged conversation archival: {conversation_id}")
        
    except Exception as e:
        # Non-blocking error handling
        debug_print(f"⚠️ Error logging conversation archival: {str(e)}")
        log_event(
            message=f"Error logging conversation archival: {str(e)}",
            extra={
                'user_id': user_id,
                'conversation_id': conversation_id,
                'error': str(e)
            },
            level=logging.ERROR
        )


def log_user_login(
    user_id: str,
    login_method: str = 'azure_ad',
    activity_details: Optional[Dict[str, Any]] = None
) -> None:
    """
    Log user login activity to the activity_logs container.
    
    Args:
        user_id (str): The ID of the user logging in
        login_method (str, optional): Method used for login (e.g., 'azure_ad', 'local')
    """
    
    try:
        # Create login activity record
        login_details = {
            'login_method': login_method,
            'success': True
        }
        if activity_details:
            login_details.update({
                key: value for key, value in activity_details.items()
                if value is not None
            })

        login_activity = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'user_login',
            'login_method': login_method,
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'details': login_details
        }

        for key, value in login_details.items():
            if key not in {'login_method', 'success'}:
                login_activity[key] = value
        
        # Save to activity_logs container
        cosmos_activity_logs_container.create_item(body=login_activity)
        
        # Also log to Application Insights for monitoring
        log_event(
            message="User login logged",
            extra=login_activity,
            level=logging.INFO
        )
        debug_print(f"✅ User login activity logged for user {user_id} via {login_method}")
        
    except Exception as e:
        # Log error but don't break the login flow
        log_event(
            message=f"Error logging user login activity: {str(e)}",
            extra={
                'user_id': user_id,
                'login_method': login_method,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log user login activity for user {user_id}: {str(e)}")


def log_group_status_change(
    group_id: str,
    group_name: str,
    old_status: str,
    new_status: str,
    changed_by_user_id: str,
    changed_by_email: str,
    reason: Optional[str] = None
) -> None:
    """
    Log group status change to activity_logs container for audit trail.
    
    Args:
        group_id (str): The ID of the group whose status is changing
        group_name (str): The name of the group
        old_status (str): Previous status value
        new_status (str): New status value
        changed_by_user_id (str): User ID of admin who made the change
        changed_by_email (str): Email of admin who made the change
        reason (str, optional): Optional reason for the status change
    """
    
    try:
        import uuid
        
        # Create status change activity record
        status_change_activity = {
            'id': str(uuid.uuid4()),
            'activity_type': 'group_status_change',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'group': {
                'group_id': group_id,
                'group_name': group_name
            },
            'status_change': {
                'old_status': old_status,
                'new_status': new_status,
                'changed_at': datetime.utcnow().isoformat()
            },
            'changed_by': {
                'user_id': changed_by_user_id,
                'email': changed_by_email
            },
            'workspace_type': 'group',
            'workspace_context': {
                'group_id': group_id
            }
        }
        
        # Add reason if provided
        if reason:
            status_change_activity['status_change']['reason'] = reason
        
        # Save to activity_logs container for permanent audit trail
        cosmos_activity_logs_container.create_item(body=status_change_activity)
        
        # Also log to Application Insights for monitoring
        log_event(
            message="Group status changed",
            extra=status_change_activity,
            level=logging.INFO
        )
        
        debug_print(f"✅ Group status change logged: {group_id} -> {new_status}")
        
    except Exception as e:
        # Log error but don't break the status update flow
        log_event(
            message=f"Error logging group status change: {str(e)}",
            extra={
                'group_id': group_id,
                'new_status': new_status,
                'changed_by_user_id': changed_by_user_id,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log group status change: {str(e)}")


def log_group_member_deleted(
    removed_by_user_id: str,
    removed_by_email: str,
    removed_by_role: str,
    member_user_id: str,
    member_email: str,
    member_name: str,
    group_id: str,
    group_name: str,
    action: str,
    description: Optional[str] = None
) -> None:
    """
    Log group member deletion/removal transaction to activity_logs container.
    This creates a permanent record when users are removed from groups.
    
    Args:
        removed_by_user_id (str): ID of user performing the removal
        removed_by_email (str): Email of user performing the removal
        removed_by_role (str): Role of user performing the removal (Owner, Admin, Member)
        member_user_id (str): ID of the member being removed
        member_email (str): Email of the member being removed
        member_name (str): Display name of the member being removed
        group_id (str): ID of the group
        group_name (str): Name of the group
        action (str): Specific action ('member_left_group' or 'admin_removed_member')
        description (str, optional): Human-readable description of the action
    """
    
    try:
        import uuid
        
        # Create group member deletion activity log record
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': removed_by_user_id,  # Person who performed the action (for partitioning)
            'activity_type': 'group_member_deleted',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'removed_by': {
                'user_id': removed_by_user_id,
                'email': removed_by_email,
                'role': removed_by_role
            },
            'removed_member': {
                'user_id': member_user_id,
                'email': member_email,
                'name': member_name
            },
            'group': {
                'group_id': group_id,
                'group_name': group_name
            },
            'description': description or f"{removed_by_role} removed member from group"
        }
        
        # Save to activity_logs container for permanent record
        cosmos_activity_logs_container.create_item(body=activity_record)
        
        # Also log to Application Insights for monitoring
        log_event(
            message="Group member deleted",
            extra=activity_record,
            level=logging.INFO
        )
        
        debug_print(f"✅ Group member deletion logged to activity_logs: {member_user_id} from group {group_id}")
        
    except Exception as e:
        # Log error but don't break the member removal flow
        log_event(
            message=f"Error logging group member deletion: {str(e)}",
            extra={
                'removed_by_user_id': removed_by_user_id,
                'member_user_id': member_user_id,
                'group_id': group_id,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log group member deletion: {str(e)}")


def log_public_workspace_status_change(
    workspace_id: str,
    workspace_name: str,
    old_status: str,
    new_status: str,
    changed_by_user_id: str,
    changed_by_email: str,
    reason: Optional[str] = None
) -> None:
    """
    Log public workspace status change to activity_logs container for audit trail.
    
    Args:
        workspace_id (str): The ID of the public workspace whose status is changing
        workspace_name (str): The name of the public workspace
        old_status (str): Previous status value
        new_status (str): New status value
        changed_by_user_id (str): User ID of admin who made the change
        changed_by_email (str): Email of admin who made the change
        reason (str, optional): Optional reason for the status change
    """
    
    try:
        import uuid
        
        # Create status change activity record
        status_change_activity = {
            'id': str(uuid.uuid4()),
            'activity_type': 'public_workspace_status_change',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'public_workspace': {
                'workspace_id': workspace_id,
                'workspace_name': workspace_name
            },
            'status_change': {
                'old_status': old_status,
                'new_status': new_status,
                'changed_at': datetime.utcnow().isoformat()
            },
            'changed_by': {
                'user_id': changed_by_user_id,
                'email': changed_by_email
            },
            'workspace_type': 'public_workspace',
            'workspace_context': {
                'public_workspace_id': workspace_id
            }
        }
        
        # Add reason if provided
        if reason:
            status_change_activity['status_change']['reason'] = reason
        
        # Save to activity_logs container for permanent audit trail
        cosmos_activity_logs_container.create_item(body=status_change_activity)
        
        # Also log to Application Insights for monitoring
        log_event(
            message="Public workspace status changed",
            extra=status_change_activity,
            level=logging.INFO
        )
        
        debug_print(f"✅ Logged public workspace status change: {workspace_name} ({workspace_id}) {old_status} -> {new_status}")
        
    except Exception as e:
        # Log error but don't fail the operation
        log_event(
            message=f"Error logging public workspace status change: {str(e)}",
            extra={
                'workspace_id': workspace_id,
                'old_status': old_status,
                'new_status': new_status,
                'changed_by_user_id': changed_by_user_id,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log public workspace status change: {str(e)}")


def log_user_agreement_accepted(
    user_id: str,
    workspace_type: str,
    workspace_id: str,
    workspace_name: Optional[str] = None,
    action_context: Optional[str] = None
) -> None:
    """
    Log when a user accepts a user agreement in a workspace.
    This record is used to track acceptance and support daily acceptance features.
    
    Args:
        user_id (str): The ID of the user who accepted the agreement
        workspace_type (str): Type of workspace ('personal', 'group', 'public')
        workspace_id (str): The ID of the workspace
        workspace_name (str, optional): The name of the workspace
        action_context (str, optional): The context/action that triggered the agreement 
                                        (e.g., 'file_upload', 'chat')
    """
    
    try:
        import uuid
        
        # Create user agreement acceptance record
        acceptance_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'user_agreement_accepted',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'accepted_date': datetime.utcnow().strftime('%Y-%m-%d'),  # Date only for daily lookup
            'workspace_type': workspace_type,
            'workspace_context': {
                f'{workspace_type}_workspace_id': workspace_id,
                'workspace_name': workspace_name
            },
            'action_context': action_context
        }
        
        # Save to activity_logs container
        cosmos_activity_logs_container.create_item(body=acceptance_record)
        
        # Also log to Application Insights for monitoring
        log_event(
            message="User agreement accepted",
            extra=acceptance_record,
            level=logging.INFO
        )
        
        debug_print(f"✅ Logged user agreement acceptance: user {user_id} in {workspace_type} workspace {workspace_id}")
        
    except Exception as e:
        # Log error but don't fail the operation
        log_event(
            message=f"Error logging user agreement acceptance: {str(e)}",
            extra={
                'user_id': user_id,
                'workspace_type': workspace_type,
                'workspace_id': workspace_id,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log user agreement acceptance: {str(e)}")


def log_terms_of_use_accepted(
    user_id: str,
    terms_hash: str,
    frequency: str,
    source: str,
    accepted_date: str,
    auth_state: Optional[str] = None,
    terms_version: Optional[int] = None,
) -> None:
    """Log when a user accepts the terms of use."""
    try:
        acceptance_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'terms_of_use_accepted',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'accepted_date': accepted_date,
            'terms_hash': terms_hash,
            'terms_version': terms_version,
            'frequency': frequency,
            'source': source,
            'auth_state': auth_state or 'authenticated',
        }

        cosmos_activity_logs_container.create_item(body=acceptance_record)
        log_event(
            message="Terms of Use accepted",
            extra=acceptance_record,
            level=logging.INFO,
        )
    except Exception as e:
        log_event(
            message=f"Error logging terms of use acceptance: {str(e)}",
            extra={
                'user_id': user_id,
                'terms_hash': terms_hash,
                'frequency': frequency,
                'source': source,
                'error': str(e),
            },
            level=logging.ERROR,
        )
        debug_print(f"⚠️  Warning: Failed to log terms of use acceptance: {str(e)}")


def log_terms_of_use_declined(
    user_id: str,
    terms_hash: str,
    frequency: str,
    source: str,
    redirect_url: str,
    auth_state: Optional[str] = None,
    terms_version: Optional[int] = None,
) -> None:
    """Log when a signed-in user declines the terms of use."""
    try:
        decline_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'terms_of_use_declined',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'declined_date': datetime.utcnow().strftime('%Y-%m-%d'),
            'terms_hash': terms_hash,
            'terms_version': terms_version,
            'frequency': frequency,
            'source': source,
            'redirect_url': redirect_url,
            'auth_state': auth_state or 'authenticated',
        }

        cosmos_activity_logs_container.create_item(body=decline_record)
        log_event(
            message="Terms of Use declined",
            extra=decline_record,
            level=logging.INFO,
        )
    except Exception as e:
        log_event(
            message=f"Error logging terms of use decline: {str(e)}",
            extra={
                'user_id': user_id,
                'terms_hash': terms_hash,
                'frequency': frequency,
                'source': source,
                'redirect_url': redirect_url,
                'error': str(e),
            },
            level=logging.ERROR,
        )
        debug_print(f"⚠️  Warning: Failed to log terms of use decline: {str(e)}")


def has_user_accepted_agreement_today(
    user_id: str,
    workspace_type: str,
    workspace_id: str
) -> bool:
    """
    Check if a user has already accepted the user agreement today for a given workspace.
    Used to implement the "accept once per day" feature.
    
    Args:
        user_id (str): The ID of the user
        workspace_type (str): Type of workspace ('personal', 'group', 'public')
        workspace_id (str): The ID of the workspace
        
    Returns:
        bool: True if user has accepted today, False otherwise
    """
    
    try:
        today_date = datetime.utcnow().strftime('%Y-%m-%d')
        
        # Query for today's acceptance record
        query = """
            SELECT VALUE COUNT(1) FROM c 
            WHERE c.user_id = @user_id 
            AND c.activity_type = 'user_agreement_accepted'
            AND c.accepted_date = @today_date
            AND c.workspace_type = @workspace_type
            AND c.workspace_context[@workspace_id_key] = @workspace_id
        """
        
        workspace_id_key = f'{workspace_type}_workspace_id'
        
        params = [
            {"name": "@user_id", "value": user_id},
            {"name": "@today_date", "value": today_date},
            {"name": "@workspace_type", "value": workspace_type},
            {"name": "@workspace_id_key", "value": workspace_id_key},
            {"name": "@workspace_id", "value": workspace_id}
        ]
        
        results = list(cosmos_activity_logs_container.query_items(
            query=query,
            parameters=params,
            enable_cross_partition_query=False  # Query by partition key (user_id)
        ))
        
        count = results[0] if results else 0
        
        debug_print(f"🔍 User agreement check: user {user_id}, workspace {workspace_id}, today={today_date}, accepted={count > 0}")
        
        return count > 0
        
    except Exception as e:
        # Log error and return False (require re-acceptance on error)
        log_event(
            message=f"Error checking user agreement acceptance: {str(e)}",
            extra={
                'user_id': user_id,
                'workspace_type': workspace_type,
                'workspace_id': workspace_id,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"⚠️  Error checking user agreement acceptance: {str(e)}")
        return False


def log_retention_policy_force_push(
    admin_user_id: str,
    admin_email: str,
    scopes: list,
    results: dict,
    total_updated: int
) -> None:
    """
    Log retention policy force push action to activity_logs container.
    
    This creates a permanent audit record when an admin forces organization
    default retention policies to be applied to all workspaces.
    
    Args:
        admin_user_id (str): User ID of the admin performing the force push
        admin_email (str): Email of the admin performing the force push
        scopes (list): List of workspace types affected (e.g., ['personal', 'group', 'public'])
        results (dict): Breakdown of updates per workspace type
        total_updated (int): Total number of workspaces/users updated
    """
    
    try:
        # Create force push activity record
        force_push_activity = {
            'id': str(uuid.uuid4()),
            'user_id': admin_user_id,  # Partition key
            'activity_type': 'retention_policy_force_push',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'admin': {
                'user_id': admin_user_id,
                'email': admin_email
            },
            'force_push_details': {
                'scopes': scopes,
                'results': results,
                'total_updated': total_updated,
                'executed_at': datetime.utcnow().isoformat()
            },
            'workspace_type': 'admin',
            'workspace_context': {
                'action': 'retention_policy_force_push'
            }
        }
        
        # Save to activity_logs container for permanent audit trail
        cosmos_activity_logs_container.create_item(body=force_push_activity)
        
        # Also log to Application Insights for monitoring
        log_event(
            message="Retention policy force push executed",
            extra=force_push_activity,
            level=logging.INFO
        )
        
        debug_print(f"✅ Retention policy force push logged: {scopes} by {admin_email}, updated {total_updated}")
        
    except Exception as e:
        # Log error but don't break the force push flow
        log_event(
            message=f"Error logging retention policy force push: {str(e)}",
            extra={
                'admin_user_id': admin_user_id,
                'scopes': scopes,
                'total_updated': total_updated,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log retention policy force push: {str(e)}")


def log_general_admin_action(
    admin_user_id: str,
    admin_email: str,
    action: str,
    description: Optional[str] = None,
    additional_context: Optional[dict] = None
) -> bool:
    """
    Log a general admin action to the activity_logs container.

    Args:
        admin_user_id (str): User ID of the admin performing the action
        admin_email (str): Email of the admin performing the action
        action (str): Action name or identifier
        description (str, optional): Human-readable description for display
        additional_context (dict, optional): Additional context to store
    """

    normalized_admin_user_id = str(admin_user_id or 'unknown')
    try:
        normalized_admin_user_id = coerce_activity_log_user_id(admin_user_id)
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': normalized_admin_user_id,
            'activity_type': 'admin_action',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'admin': {
                'user_id': normalized_admin_user_id,
                'email': admin_email
            },
            'action': action,
            'description': description or action,
            'workspace_type': 'admin',
            'workspace_context': {
                'action': action
            }
        }

        if additional_context:
            activity_record['additional_context'] = additional_context

        cosmos_activity_logs_container.create_item(body=activity_record)

        log_event(
            message="Admin action logged",
            extra=activity_record,
            level=logging.INFO
        )
        debug_print(f"✅ Admin action logged: {action} by {admin_email}")
        return True

    except Exception as e:
        log_event(
            message=f"Error logging admin action: {str(e)}",
            extra={
                'admin_user_id': normalized_admin_user_id,
                'admin_email': admin_email,
                'action': action,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log admin action: {str(e)}")
        return False


def log_legal_hold_placed(
    group_id: str,
    user_id: str,
    user_email: str,
    reason: str,
    case_number: str = '',
    from_control_center: bool = False
) -> None:
    """
    Record that a group was put on legal hold. The hold itself also names who placed it and why.

    Args:
        group_id (str): ID of the group
        user_id (str): User ID of the person who placed the hold
        user_email (str): Email of the person who placed the hold
        reason (str): Why the hold was placed
        case_number (str): The matter it belongs to, if one was given
        from_control_center (bool): True when an administrator placed it in Control Center
    """
    try:
        actor_id = coerce_activity_log_user_id(user_id)
        now = datetime.utcnow().isoformat()
        cosmos_activity_logs_container.create_item(body={
            'id': str(uuid.uuid4()),
            'user_id': actor_id,
            'activity_type': 'legal_hold_placed',
            'timestamp': now,
            'created_at': now,
            'actor': {'user_id': actor_id, 'email': user_email},
            'workspace_type': 'group',
            'workspace_context': {'scope_type': 'group', 'group_id': group_id},
            'legal_hold': {
                'source': 'control_center' if from_control_center else 'workspace',
                'reason': reason,
                'case_number': case_number,
            },
            'description': 'Placed a legal hold on the group',
        })
    except Exception as error:
        log_event(
            message='A legal hold was placed but its activity record could not be saved.',
            extra={'group_id': group_id, 'error_type': type(error).__name__},
            level=logging.ERROR
        )


def log_legal_workspace_created(
    group_id: str,
    group_name: str,
    user_id: str,
    user_email: str
) -> None:
    """
    Record that a legal workspace was created, which also placed it on legal hold.

    Args:
        group_id (str): ID of the group
        group_name (str): Name of the group
        user_id (str): User ID of the person who created it, who owns it
        user_email (str): Email of the person who created it
    """
    try:
        actor_id = coerce_activity_log_user_id(user_id)
        now = datetime.utcnow().isoformat()
        cosmos_activity_logs_container.create_item(body={
            'id': str(uuid.uuid4()),
            'user_id': actor_id,
            'activity_type': 'legal_workspace_created',
            'timestamp': now,
            'created_at': now,
            'actor': {'user_id': actor_id, 'email': user_email},
            'workspace_type': 'group',
            'workspace_context': {'scope_type': 'group', 'group_id': group_id, 'group_name': group_name},
            'description': 'Created a legal workspace, on legal hold',
        })
    except Exception as error:
        log_event(
            message='A legal workspace was created but its activity record could not be saved.',
            extra={'group_id': group_id, 'error_type': type(error).__name__},
            level=logging.ERROR
        )


def log_case_details_changed(group_id: str, user_id: str, user_email: str, changes: Dict[str, Any]) -> None:
    """
    Record a change to a legal workspace's case details, with the values before and after.

    Related cases are recorded as group ids. Only Control Center administrators see the values; the
    group's own activity feed says just that the details changed.

    Args:
        group_id (str): ID of the group
        user_id (str): User ID of the person who changed them
        user_email (str): Email of the person who changed them
        changes (Dict[str, Any]): {field: {'from': value, 'to': value}}
    """
    try:
        actor_id = coerce_activity_log_user_id(user_id)
        now = datetime.utcnow().isoformat()
        cosmos_activity_logs_container.create_item(body={
            'id': str(uuid.uuid4()),
            'user_id': actor_id,
            'activity_type': 'case_details_changed',
            'timestamp': now,
            'created_at': now,
            'actor': {'user_id': actor_id, 'email': user_email},
            'workspace_type': 'group',
            'workspace_context': {'scope_type': 'group', 'group_id': group_id},
            'case_changes': changes,
            'description': 'Changed the case details',
        })
    except Exception as error:
        log_event(
            message='Case details were changed but the activity record could not be saved.',
            extra={'group_id': group_id, 'fields': sorted(changes), 'error_type': type(error).__name__},
            level=logging.ERROR
        )


def log_workspace_agreement_changed(
    group_id: str, user_id: str, user_email: str, before: Dict[str, Any], after: Dict[str, Any],
) -> None:
    """
    Record a change to a group's workspace agreement, with the text before and after.

    Args:
        group_id (str): ID of the group
        user_id (str): User ID of the Owner who changed it
        user_email (str): Email of the Owner who changed it
        before (Dict[str, Any]): {'enabled', 'version', 'text', 'ask_on'} before the change
        after (Dict[str, Any]): the same fields after it
    """
    try:
        actor_id = coerce_activity_log_user_id(user_id)
        now = datetime.utcnow().isoformat()
        cosmos_activity_logs_container.create_item(body={
            'id': str(uuid.uuid4()),
            'user_id': actor_id,
            'activity_type': 'workspace_agreement_changed',
            'timestamp': now,
            'created_at': now,
            'actor': {'user_id': actor_id, 'email': user_email},
            'workspace_type': 'group',
            'workspace_context': {'scope_type': 'group', 'group_id': group_id},
            'agreement_change': {'from': before, 'to': after},
            'description': 'Changed the workspace agreement',
        })
    except Exception as error:
        log_event(
            message='A workspace agreement was changed but the activity record could not be saved.',
            extra={'group_id': group_id, 'version': after.get('version'), 'error_type': type(error).__name__},
            level=logging.ERROR
        )


def log_legal_hold_released(group_id: str, hold: Dict[str, Any]) -> None:
    """
    Record that a group's legal hold was released. The group keeps the released hold too.

    Args:
        group_id (str): ID of the group
        hold (Dict[str, Any]): The released hold, as functions_legal_hold.release_legal_hold returns it
    """
    try:
        approver = hold['release_approved_by']
        actor_id = coerce_activity_log_user_id(approver['user_id'])
        now = datetime.utcnow().isoformat()
        cosmos_activity_logs_container.create_item(body={
            'id': str(uuid.uuid4()),
            'user_id': actor_id,
            'activity_type': 'legal_hold_released',
            'timestamp': now,
            'created_at': now,
            'actor': {'user_id': actor_id, 'email': approver['email']},
            'workspace_type': 'group',
            'workspace_context': {'scope_type': 'group', 'group_id': group_id},
            'legal_hold': {
                'reason': hold['release_reason'],
                'case_number': hold.get('case_number', ''),
                'requested_by': hold['release_requested_by']['email'],
                'approval_id': hold['release_request_id'],
            },
            'description': 'Released the legal hold on the group',
        })
    except Exception as error:
        log_event(
            message='A legal hold was released but its activity record could not be saved.',
            extra={'group_id': group_id, 'error_type': type(error).__name__},
            level=logging.ERROR
        )


def log_held_item_deleted(approval: Dict[str, Any], item: Dict[str, Any]) -> None:
    """
    Record that one item was deleted while its group stayed on legal hold.

    Args:
        approval (Dict[str, Any]): The approved request
        item (Dict[str, Any]): The item, as functions_held_item_delete.delete_held_item returns it
    """
    try:
        actor_id = coerce_activity_log_user_id(approval['approved_by_id'])
        now = datetime.utcnow().isoformat()
        cosmos_activity_logs_container.create_item(body={
            'id': str(uuid.uuid4()),
            'user_id': actor_id,
            'activity_type': 'held_item_deleted',
            'timestamp': now,
            'created_at': now,
            'actor': {'user_id': actor_id, 'email': approval.get('approved_by_email')},
            'workspace_type': 'group',
            'workspace_context': {'scope_type': 'group', 'group_id': approval['group_id']},
            'legal_hold': {
                'reason': approval.get('reason'),
                'case_number': item.get('case_number', ''),
                'requested_by': approval.get('requester_email'),
                'approval_id': approval.get('id'),
                'item_type': item['item_type'],
                'item_id': item['item_id'],
                'item_title': item['item_title'],
                'item_state': item['item_state'],
            },
            'description': 'Deleted an item on legal hold',
        })
    except Exception as error:
        log_event(
            message='A held item was deleted but its activity record could not be saved.',
            extra={'group_id': approval.get('group_id'), 'error_type': type(error).__name__},
            level=logging.ERROR
        )


CONVERSATION_ACCESS_ACTIVITIES = {
    'conversation_content_viewed': 'Read a conversation',
    'case_conversations_searched': 'Searched the conversations of a legal workspace',
    'conversation_access_granted': 'Approved access to conversations',
    'conversation_access_revoked': 'Revoked access to conversations',
    'conversation_access_ended': 'Access to conversations ended because the reader no longer runs the group',
}


def log_conversation_access_event(
    activity_type: str,
    user_id: str,
    user_email: str,
    group_id: str,
    details: Optional[dict] = None
) -> bool:
    """
    Record that approved access to a group's conversations was given, used or ended.

    A read is refused when this returns False, so nobody reads a conversation without a record.

    Args:
        activity_type (str): One of CONVERSATION_ACCESS_ACTIVITIES
        user_id (str): User ID of the person who read, approved or revoked
        user_email (str): Email of that person
        group_id (str): ID of the group whose documents the conversations used
        details (dict, optional): The grant, and the conversation for a read. For a search, the words
            searched and the conversations found. Never message text
    """
    try:
        description = CONVERSATION_ACCESS_ACTIVITIES[activity_type]
        actor_id = coerce_activity_log_user_id(user_id)
        now = datetime.utcnow().isoformat()
        cosmos_activity_logs_container.create_item(body={
            'id': str(uuid.uuid4()),
            'user_id': actor_id,
            'activity_type': activity_type,
            'timestamp': now,
            'created_at': now,
            'actor': {'user_id': actor_id, 'email': user_email},
            'workspace_type': 'group',
            'workspace_context': {'scope_type': 'group', 'group_id': group_id},
            'conversation_access': {
                key: value for key, value in (details or {}).items() if value not in (None, '')
            },
            'description': description,
        })
        return True
    except Exception as error:
        log_event(
            message='Access to a conversation could not be recorded.',
            extra={'group_id': group_id, 'activity_type': activity_type, 'error_type': type(error).__name__},
            level=logging.ERROR
        )
        return False


def log_follow_up_event(
    event: str,
    group_id: str,
    follow_up_id: str,
    title: str,
    user_id: str,
    user_email: str,
    details: Optional[Dict[str, Any]] = None
) -> None:
    """
    Record that someone added, edited, closed or reopened a follow-up. Its own history has the
    values before and after.

    Args:
        event (str): 'created', 'edited', 'closed' or 'reopened'
        group_id (str): ID of the group
        follow_up_id (str): ID of the follow-up
        title (str): Its title after the change
        user_id (str): User ID of the person who made the change
        user_email (str): Email of that person
        details (dict, optional): 'changed' field names for an edit, or the 'reason' for a close
    """
    try:
        actor_id = coerce_activity_log_user_id(user_id)
        now = datetime.utcnow().isoformat()
        cosmos_activity_logs_container.create_item(body={
            'id': str(uuid.uuid4()),
            'user_id': actor_id,
            'activity_type': f'follow_up_{event}',
            'timestamp': now,
            'created_at': now,
            'actor': {'user_id': actor_id, 'email': user_email},
            'workspace_type': 'group',
            'workspace_context': {'scope_type': 'group', 'group_id': group_id},
            'follow_up': {'follow_up_id': follow_up_id, 'title': title, **(details or {})},
            'description': f'Follow-up {event}',
        })
    except Exception as error:
        log_event(
            message='A follow-up was changed but its activity record could not be saved.',
            extra={'group_id': group_id, 'event': event, 'error_type': type(error).__name__},
            level=logging.ERROR
        )


def log_workspace_monitoring_event(
    event: str,
    group_id: str,
    details: Optional[Dict[str, Any]] = None,
    user_id: Optional[str] = None,
    user_email: str = ''
) -> None:
    """
    Record a change to a group's monitoring, one of its runs, or a decision about a finding.

    Args:
        event (str): 'turned_on', 'changed', 'paused', 'resumed', 'turned_off', 'run_requested', 'run',
            'finding_accepted', 'finding_dismissed' or 'finding_reopened'
        group_id (str): ID of the group
        details (dict, optional): What changed, a run's numbers, or the finding and the reason
        user_id (str, optional): User ID of the person who did it. A run is recorded without one
        user_email (str): Email of that person
    """
    try:
        actor_id = coerce_activity_log_user_id(user_id) if user_id else 'system'
        now = datetime.utcnow().isoformat()
        cosmos_activity_logs_container.create_item(body={
            'id': str(uuid.uuid4()),
            'user_id': actor_id,
            'activity_type': f'workspace_monitoring_{event}',
            'timestamp': now,
            'created_at': now,
            'actor': {'user_id': actor_id, 'email': user_email},
            'workspace_type': 'group',
            'workspace_context': {'scope_type': 'group', 'group_id': group_id},
            'monitoring': dict(details or {}),
            'description': f'Workspace monitoring: {event.replace("_", " ")}',
        })
    except Exception as error:
        log_event(
            message='Workspace monitoring changed or ran but its activity record could not be saved.',
            extra={'group_id': group_id, 'event': event, 'error_type': type(error).__name__},
            level=logging.ERROR
        )


def log_workspace_archive_event(
    event: str,
    group_id: str,
    archive_id: str,
    user_id: str,
    user_email: str,
    reason: str,
    case_number: str = '',
    details: Optional[Dict[str, Any]] = None
) -> None:
    """
    Record a step in the life of a group's archive package.

    Args:
        event (str): 'requested', 'approved', 'sealed', 'archived', 'failed', 'retried' or 'canceled'
        group_id (str): ID of the group
        archive_id (str): ID of the package, which is also the ID of its job
        user_id (str): User ID of the person who acted, or who asked for the package
        user_email (str): Email of that person
        reason (str): Why the package was asked for
        case_number (str): The matter it belongs to, if one was given
        details (dict, optional): What is known about the package at this step
    """
    try:
        actor_id = coerce_activity_log_user_id(user_id)
        now = datetime.utcnow().isoformat()
        cosmos_activity_logs_container.create_item(body={
            'id': str(uuid.uuid4()),
            'user_id': actor_id,
            'activity_type': f'workspace_archive_{event}',
            'timestamp': now,
            'created_at': now,
            'actor': {'user_id': actor_id, 'email': user_email},
            'workspace_type': 'group',
            'workspace_context': {'scope_type': 'group', 'group_id': group_id},
            'workspace_archive': {
                'archive_id': archive_id, 'reason': reason, 'case_number': case_number, **(details or {}),
            },
            'description': f'Workspace archive {event}',
        })
    except Exception as error:
        log_event(
            message='The activity record of a workspace archive could not be saved.',
            extra={'group_id': group_id, 'archive_id': archive_id, 'event': event, 'error_type': type(error).__name__},
            level=logging.ERROR
        )


def log_conversation_list_access(
    user_id: str,
    user_email: str,
    scope_type: str,
    scope_id: str,
    exported: bool = False,
    from_control_center: bool = False,
    filters: Optional[dict] = None
) -> bool:
    """
    Record that someone viewed or exported the conversations that used a workspace.

    Who talked about a workspace's documents is itself sensitive, so the caller refuses the
    request when this returns False.

    Args:
        user_id (str): User ID of the person reading the list
        user_email (str): Email of the person reading the list
        scope_type (str): personal, group or public
        scope_id (str): ID of the workspace
        exported (bool): True for a CSV export, False for a view
        from_control_center (bool): True when an administrator read it in Control Center
        filters (dict, optional): The filters that were applied
    """
    activity_type = 'conversation_list_exported' if exported else 'conversation_list_viewed'
    try:
        reader_id = coerce_activity_log_user_id(user_id)
        now = datetime.utcnow().isoformat()
        context = {'scope_type': scope_type}
        if scope_type == 'group':
            context['group_id'] = scope_id
        elif scope_type == 'public':
            context['public_workspace_id'] = scope_id
        else:
            context['personal_workspace_id'] = scope_id
        verb = 'Exported' if exported else 'Viewed'
        cosmos_activity_logs_container.create_item(body={
            'id': str(uuid.uuid4()),
            'user_id': reader_id,
            'activity_type': activity_type,
            'timestamp': now,
            'created_at': now,
            'actor': {'user_id': reader_id, 'email': user_email},
            'workspace_type': scope_type,
            'workspace_context': context,
            'conversation_list': {
                'source': 'control_center' if from_control_center else 'workspace',
                'filters': {key: value for key, value in (filters or {}).items() if value},
            },
            'description': f'{verb} the list of conversations that used this workspace',
        })
        return True
    except Exception as error:
        log_event(
            message='Conversation list access could not be recorded.',
            extra={'scope_type': scope_type, 'activity_type': activity_type, 'error_type': type(error).__name__},
            level=logging.ERROR
        )
        return False


def log_file_sync_activity(
    user_id: str,
    action: str,
    scope_type: str,
    source_id: str,
    source_name: Optional[str] = None,
    group_id: Optional[str] = None,
    public_workspace_id: Optional[str] = None,
    additional_context: Optional[dict] = None
) -> None:
    """Log a File Sync activity event to the activity_logs container."""
    normalized_user_id = coerce_activity_log_user_id(user_id)
    now = datetime.utcnow().isoformat()
    try:
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': normalized_user_id,
            'activity_type': 'file_sync',
            'timestamp': now,
            'created_at': now,
            'action': action,
            'description': f"File Sync {action.replace('_', ' ')}",
            'workspace_type': scope_type,
            'workspace_context': {
                'scope_type': scope_type,
                'source_id': source_id,
                'source_name': source_name,
                'group_id': group_id,
                'public_workspace_id': public_workspace_id
            }
        }

        if additional_context:
            activity_record['additional_context'] = additional_context

        cosmos_activity_logs_container.create_item(body=activity_record)
        log_event(
            message=f"File Sync activity logged: {action}",
            extra=activity_record,
            level=logging.INFO
        )
        debug_print(f"File Sync activity logged: {action}")
    except Exception as e:
        log_event(
            message=f"Error logging File Sync activity: {str(e)}",
            extra={
                'user_id': normalized_user_id,
                'action': action,
                'scope_type': scope_type,
                'source_id': source_id,
                'error': str(e)
            },
            level=logging.ERROR
        )
        debug_print(f"Warning: Failed to log File Sync activity: {str(e)}")


def log_governance_change(
    admin_user_id: str,
    admin_email: str,
    action: str,
    scope: str,
    target_id: str,
    before_state: Optional[Dict[str, Any]] = None,
    after_state: Optional[Dict[str, Any]] = None,
    change_details: Optional[Dict[str, Any]] = None,
) -> None:
    """Log governance mutations with detailed before/after payloads."""
    normalized_admin_user_id = coerce_activity_log_user_id(admin_user_id)
    timestamp = datetime.utcnow().isoformat()
    activity_record = {
        'id': str(uuid.uuid4()),
        'user_id': normalized_admin_user_id,
        'activity_type': 'governance',
        'type': 'governance',
        'timestamp': timestamp,
        'created_at': timestamp,
        'admin': {
            'user_id': normalized_admin_user_id,
            'email': admin_email,
        },
        'action': action,
        'workspace_type': 'admin',
        'workspace_context': {
            'action': action,
            'scope': scope,
            'target_id': target_id,
        },
        'governance_change': {
            'scope': scope,
            'target_id': target_id,
            'before': before_state or {},
            'after': after_state or {},
            'details': change_details or {},
        },
    }

    try:
        cosmos_activity_logs_container.create_item(body=activity_record)
        log_event(
            message="Governance change logged",
            extra=activity_record,
            level=logging.INFO,
        )
        debug_print(f"✅ Governance change logged: {action} on {scope}/{target_id}")
    except Exception as e:
        log_event(
            message=f"Error logging governance change: {str(e)}",
            extra={
                'admin_user_id': normalized_admin_user_id,
                'admin_email': admin_email,
                'action': action,
                'scope': scope,
                'target_id': target_id,
                'error': str(e),
            },
            level=logging.ERROR,
        )
        debug_print(f"⚠️  Warning: Failed to log governance change: {str(e)}")


# === AGENT & ACTION ACTIVITY LOGGING ===
def log_agent_creation(
    user_id: str,
    agent_id: str,
    agent_name: str,
    agent_display_name: Optional[str] = None,
    scope: str = 'personal',
    group_id: Optional[str] = None
) -> None:
    """
    Log an agent creation activity.

    Args:
        user_id: The ID of the user who created the agent
        agent_id: The unique ID of the new agent
        agent_name: The name of the agent
        agent_display_name: The display name of the agent
        scope: 'personal', 'group', or 'global'
        group_id: The group ID (only for group scope)
    """
    try:
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'agent_creation',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'entity_type': 'agent',
            'operation': 'create',
            'entity': {
                'id': agent_id,
                'name': agent_name,
                'display_name': agent_display_name or agent_name
            },
            'workspace_type': scope,
            'workspace_context': {}
        }
        if scope == 'group' and group_id:
            activity_record['workspace_context']['group_id'] = group_id

        cosmos_activity_logs_container.create_item(body=activity_record)
        log_event(
            message="Agent created",
            extra=activity_record,
            level=logging.INFO
        )
        debug_print(f"✅ Agent creation logged: {agent_name} ({scope})")
    except Exception as e:
        log_event(
            message=f"Error logging agent creation: {str(e)}",
            extra={'user_id': user_id, 'agent_id': agent_id, 'scope': scope, 'error': str(e)},
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log agent creation: {str(e)}")


def log_agent_update(
    user_id: str,
    agent_id: str,
    agent_name: str,
    agent_display_name: Optional[str] = None,
    scope: str = 'personal',
    group_id: Optional[str] = None
) -> None:
    """
    Log an agent update activity.

    Args:
        user_id: The ID of the user who updated the agent
        agent_id: The unique ID of the agent
        agent_name: The name of the agent
        agent_display_name: The display name of the agent
        scope: 'personal', 'group', or 'global'
        group_id: The group ID (only for group scope)
    """
    try:
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'agent_update',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'entity_type': 'agent',
            'operation': 'update',
            'entity': {
                'id': agent_id,
                'name': agent_name,
                'display_name': agent_display_name or agent_name
            },
            'workspace_type': scope,
            'workspace_context': {}
        }
        if scope == 'group' and group_id:
            activity_record['workspace_context']['group_id'] = group_id

        cosmos_activity_logs_container.create_item(body=activity_record)
        log_event(
            message="Agent updated",
            extra=activity_record,
            level=logging.INFO
        )
        debug_print(f"✅ Agent update logged: {agent_name} ({scope})")
    except Exception as e:
        log_event(
            message=f"Error logging agent update: {str(e)}",
            extra={'user_id': user_id, 'agent_id': agent_id, 'scope': scope, 'error': str(e)},
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log agent update: {str(e)}")


def log_agent_deletion(
    user_id: str,
    agent_id: str,
    agent_name: str,
    scope: str = 'personal',
    group_id: Optional[str] = None
) -> None:
    """
    Log an agent deletion activity.

    Args:
        user_id: The ID of the user who deleted the agent
        agent_id: The unique ID of the agent
        agent_name: The name of the agent
        scope: 'personal', 'group', or 'global'
        group_id: The group ID (only for group scope)
    """
    try:
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'agent_deletion',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'entity_type': 'agent',
            'operation': 'delete',
            'entity': {
                'id': agent_id,
                'name': agent_name
            },
            'workspace_type': scope,
            'workspace_context': {}
        }
        if scope == 'group' and group_id:
            activity_record['workspace_context']['group_id'] = group_id

        cosmos_activity_logs_container.create_item(body=activity_record)
        log_event(
            message="Agent deleted",
            extra=activity_record,
            level=logging.INFO
        )
        debug_print(f"✅ Agent deletion logged: {agent_name} ({scope})")
    except Exception as e:
        log_event(
            message=f"Error logging agent deletion: {str(e)}",
            extra={'user_id': user_id, 'agent_id': agent_id, 'scope': scope, 'error': str(e)},
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log agent deletion: {str(e)}")


def log_agent_run(
    user_id: str,
    agent_id: Optional[str],
    agent_name: str,
    agent_display_name: Optional[str] = None,
    scope: str = 'personal',
    group_id: Optional[str] = None,
    conversation_id: Optional[str] = None,
    message_id: Optional[str] = None,
    model: Optional[str] = None,
    agent_catalog_key: Optional[str] = None,
    *,
    attempt_id: Optional[str] = None,
    outcome: str = 'unknown',
    duration_ms: Optional[float] = None,
    agent_type: str = 'unknown',
    scope_id: Optional[str] = None,
    workflow_id: str = '',
    run_id: str = '',
    trigger_type: str = '',
    workspace_type: str = '',
    workspace_group_id: Optional[str] = None,
    workspace_public_workspace_id: Optional[str] = None,
) -> None:
    """Log an agent runtime invocation for analytics and popularity ranking."""
    try:
        attempt_id = attempt_id or str(uuid.uuid4())
        activity_record = build_usage_record(
            UsageTarget(
                'agent', agent_id or '', agent_display_name or agent_name,
                scope_type=scope,
                scope_id=scope_id or group_id or ('global' if scope == 'global' else user_id),
                entity_type=agent_type,
            ),
            user_id=user_id, attempt_id=attempt_id, outcome=outcome,
            duration_ms=duration_ms, workspace_type=workspace_type,
            group_id=workspace_group_id or '', public_workspace_id=workspace_public_workspace_id or '',
            conversation_id=conversation_id or '',
            workflow_id=workflow_id, run_id=run_id, trigger_type=trigger_type,
        )
        activity_record.update({
            'agent_catalog_key': agent_catalog_key,
            'agent': {
                'id': agent_id,
                'name': agent_name,
                'display_name': agent_display_name or agent_name,
            },
            'conversation_id': conversation_id,
            'message_id': message_id,
            'model_deployment_name': model,
        })
        _create_activity_record(activity_record, idempotency_key=f"runtime:{attempt_id}")
    except Exception as e:
        log_event(
            message="[ACTIVITY_LOGGING] Agent usage could not be recorded.",
            extra={
                'user_id': user_id,
                'agent_id': agent_id,
                'scope': scope,
                'error_type': type(e).__name__,
            },
            level=logging.ERROR,
        )


def log_action_creation(
    user_id: str,
    action_id: str,
    action_name: str,
    action_type: Optional[str] = None,
    scope: str = 'personal',
    group_id: Optional[str] = None
) -> None:
    """
    Log an action/plugin creation activity.

    Args:
        user_id: The ID of the user who created the action
        action_id: The unique ID of the new action
        action_name: The name of the action
        action_type: The type of the action (e.g., 'openapi', 'sql_query')
        scope: 'personal', 'group', or 'global'
        group_id: The group ID (only for group scope)
    """
    try:
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'action_creation',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'entity_type': 'action',
            'operation': 'create',
            'entity': {
                'id': action_id,
                'name': action_name,
                'type': action_type
            },
            'workspace_type': scope,
            'workspace_context': {}
        }
        if scope == 'group' and group_id:
            activity_record['workspace_context']['group_id'] = group_id

        cosmos_activity_logs_container.create_item(body=activity_record)
        log_event(
            message="Action created",
            extra=activity_record,
            level=logging.INFO
        )
        debug_print(f"✅ Action creation logged: {action_name} ({scope})")
    except Exception as e:
        log_event(
            message=f"Error logging action creation: {str(e)}",
            extra={'user_id': user_id, 'action_id': action_id, 'scope': scope, 'error': str(e)},
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log action creation: {str(e)}")


def log_action_update(
    user_id: str,
    action_id: str,
    action_name: str,
    action_type: Optional[str] = None,
    scope: str = 'personal',
    group_id: Optional[str] = None
) -> None:
    """
    Log an action/plugin update activity.

    Args:
        user_id: The ID of the user who updated the action
        action_id: The unique ID of the action
        action_name: The name of the action
        action_type: The type of the action
        scope: 'personal', 'group', or 'global'
        group_id: The group ID (only for group scope)
    """
    try:
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'action_update',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'entity_type': 'action',
            'operation': 'update',
            'entity': {
                'id': action_id,
                'name': action_name,
                'type': action_type
            },
            'workspace_type': scope,
            'workspace_context': {}
        }
        if scope == 'group' and group_id:
            activity_record['workspace_context']['group_id'] = group_id

        cosmos_activity_logs_container.create_item(body=activity_record)
        log_event(
            message="Action updated",
            extra=activity_record,
            level=logging.INFO
        )
        debug_print(f"✅ Action update logged: {action_name} ({scope})")
    except Exception as e:
        log_event(
            message=f"Error logging action update: {str(e)}",
            extra={'user_id': user_id, 'action_id': action_id, 'scope': scope, 'error': str(e)},
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log action update: {str(e)}")


def log_action_deletion(
    user_id: str,
    action_id: str,
    action_name: str,
    action_type: Optional[str] = None,
    scope: str = 'personal',
    group_id: Optional[str] = None
) -> None:
    """
    Log an action/plugin deletion activity.

    Args:
        user_id: The ID of the user who deleted the action
        action_id: The unique ID of the action
        action_name: The name of the action
        action_type: The type of the action
        scope: 'personal', 'group', or 'global'
        group_id: The group ID (only for group scope)
    """
    try:
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'action_deletion',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'entity_type': 'action',
            'operation': 'delete',
            'entity': {
                'id': action_id,
                'name': action_name,
                'type': action_type
            },
            'workspace_type': scope,
            'workspace_context': {}
        }
        if scope == 'group' and group_id:
            activity_record['workspace_context']['group_id'] = group_id

        cosmos_activity_logs_container.create_item(body=activity_record)
        log_event(
            message="Action deleted",
            extra=activity_record,
            level=logging.INFO
        )
        debug_print(f"✅ Action deletion logged: {action_name} ({scope})")
    except Exception as e:
        log_event(
            message=f"Error logging action deletion: {str(e)}",
            extra={'user_id': user_id, 'action_id': action_id, 'scope': scope, 'error': str(e)},
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log action deletion: {str(e)}")


def log_workflow_creation(
    user_id: str,
    workflow_id: str,
    workflow_name: str,
    runner_type: Optional[str] = None,
    trigger_type: Optional[str] = None,
    workspace_type: str = 'personal',
    group_id: Optional[str] = None,
    public_workspace_id: Optional[str] = None,
) -> None:
    """Log a workflow creation activity."""
    try:
        workspace_context = {}
        if group_id:
            workspace_context['group_id'] = group_id
        if public_workspace_id:
            workspace_context['public_workspace_id'] = public_workspace_id
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'workflow_creation',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'entity_type': 'workflow',
            'operation': 'create',
            'entity': {
                'id': workflow_id,
                'name': workflow_name,
                'runner_type': runner_type,
                'trigger_type': trigger_type,
            },
            'workspace_type': workspace_type or 'personal',
            'workspace_context': workspace_context,
        }
        cosmos_activity_logs_container.create_item(body=activity_record)
        log_event(
            message="[WorkflowActivity] Workflow created",
            extra=activity_record,
            level=logging.INFO,
        )
    except Exception as e:
        log_event(
            message=f"[WorkflowActivity] Error logging workflow creation: {str(e)}",
            extra={'user_id': user_id, 'workflow_id': workflow_id, 'error': str(e)},
            level=logging.ERROR,
        )


def log_workflow_update(
    user_id: str,
    workflow_id: str,
    workflow_name: str,
    runner_type: Optional[str] = None,
    trigger_type: Optional[str] = None,
    workspace_type: str = 'personal',
    group_id: Optional[str] = None,
    public_workspace_id: Optional[str] = None,
) -> None:
    """Log a workflow update activity."""
    try:
        workspace_context = {}
        if group_id:
            workspace_context['group_id'] = group_id
        if public_workspace_id:
            workspace_context['public_workspace_id'] = public_workspace_id
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'workflow_update',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'entity_type': 'workflow',
            'operation': 'update',
            'entity': {
                'id': workflow_id,
                'name': workflow_name,
                'runner_type': runner_type,
                'trigger_type': trigger_type,
            },
            'workspace_type': workspace_type or 'personal',
            'workspace_context': workspace_context,
        }
        cosmos_activity_logs_container.create_item(body=activity_record)
        log_event(
            message="[WorkflowActivity] Workflow updated",
            extra=activity_record,
            level=logging.INFO,
        )
    except Exception as e:
        log_event(
            message=f"[WorkflowActivity] Error logging workflow update: {str(e)}",
            extra={'user_id': user_id, 'workflow_id': workflow_id, 'error': str(e)},
            level=logging.ERROR,
        )


def log_workflow_deletion(
    user_id: str,
    workflow_id: str,
    workflow_name: str,
    workspace_type: str = 'personal',
    group_id: Optional[str] = None,
    public_workspace_id: Optional[str] = None,
) -> None:
    """Log a workflow deletion activity."""
    try:
        workspace_context = {}
        if group_id:
            workspace_context['group_id'] = group_id
        if public_workspace_id:
            workspace_context['public_workspace_id'] = public_workspace_id
        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': 'workflow_deletion',
            'timestamp': datetime.utcnow().isoformat(),
            'created_at': datetime.utcnow().isoformat(),
            'entity_type': 'workflow',
            'operation': 'delete',
            'entity': {
                'id': workflow_id,
                'name': workflow_name,
            },
            'workspace_type': workspace_type or 'personal',
            'workspace_context': workspace_context,
        }
        cosmos_activity_logs_container.create_item(body=activity_record)
        log_event(
            message="[WorkflowActivity] Workflow deleted",
            extra=activity_record,
            level=logging.INFO,
        )
    except Exception as e:
        log_event(
            message=f"[WorkflowActivity] Error logging workflow deletion: {str(e)}",
            extra={'user_id': user_id, 'workflow_id': workflow_id, 'error': str(e)},
            level=logging.ERROR,
        )


def log_workflow_run(
    user_id: str,
    workflow_id: str,
    workflow_name: str,
    status: str,
    trigger_source: str,
    run_id: Optional[str] = None,
    conversation_id: Optional[str] = None,
    runner_type: Optional[str] = None,
    error: Optional[str] = None,
    workspace_type: str = 'personal',
    group_id: Optional[str] = None,
    public_workspace_id: Optional[str] = None,
    started_at: Optional[str] = None,
    completed_at: Optional[str] = None,
    duration_ms: Optional[float] = None,
    outcome: Optional[str] = None,
    scope_id: Optional[str] = None,
) -> None:
    """Log a workflow run activity."""
    try:
        workspace_context = {}
        if group_id:
            workspace_context['group_id'] = group_id
        if public_workspace_id:
            workspace_context['public_workspace_id'] = public_workspace_id
        if duration_ms is None and started_at and completed_at:
            try:
                start = datetime.fromisoformat(started_at.replace('Z', '+00:00'))
                end = datetime.fromisoformat(completed_at.replace('Z', '+00:00'))
                duration_ms = (end - start).total_seconds() * 1000
            except (AttributeError, TypeError, ValueError, OverflowError):
                duration_ms = None
        outcome = outcome or {
            'completed_partial': 'partial', 'incomplete': 'partial',
            'invalid': 'failed', 'skipped': 'succeeded',
        }.get(status, status)
        attempt_id = f"workflow:{workflow_id}:{run_id}" if run_id else str(uuid.uuid4())
        activity_record = build_usage_record(
            UsageTarget(
                'workflow', workflow_id, workflow_name,
                scope_type=workspace_type or 'personal',
                scope_id=scope_id or group_id or public_workspace_id or user_id,
                entity_type=runner_type or 'unknown',
            ),
            user_id=user_id, attempt_id=attempt_id, outcome=outcome,
            duration_ms=duration_ms, workspace_type=workspace_type or 'personal',
            group_id=group_id or '', public_workspace_id=public_workspace_id or '',
            workflow_id=workflow_id, run_id=run_id or '',
            conversation_id=conversation_id or '', trigger_type=trigger_source,
        )
        activity_record.update({
            'entity': {
                'id': workflow_id,
                'name': workflow_name,
                'runner_type': runner_type,
            },
            'workspace_type': workspace_type or 'personal',
            'workspace_context': workspace_context,
            'run': {
                'id': run_id,
                'status': status,
                'trigger_source': trigger_source,
                'conversation_id': conversation_id,
                'error': None,
            },
        })
        _create_activity_record(activity_record, idempotency_key=f"runtime:{attempt_id}")
    except Exception as e:
        log_event(
            message="[ACTIVITY_LOGGING] Workflow usage could not be recorded.",
            extra={'user_id': user_id, 'workflow_id': workflow_id, 'error_type': type(e).__name__},
            level=logging.ERROR,
        )


def _log_agent_template_activity(
    user_id: str,
    template_id: str,
    template_name: str,
    operation: str,
    scope: str = 'personal',
    actor: Optional[Dict[str, Any]] = None,
    template_display_name: Optional[str] = None,
    template_status: Optional[str] = None,
    submitter: Optional[Dict[str, Any]] = None,
    review_reason: Optional[str] = None,
    review_notes: Optional[str] = None
) -> None:
    """Persist an agent template lifecycle activity entry."""
    try:
        activity_type_map = {
            'submit': 'agent_template_submission',
            'approve': 'agent_template_approval',
            'reject': 'agent_template_rejection',
            'delete': 'agent_template_deletion',
        }
        activity_type = activity_type_map.get(operation, f'agent_template_{operation}')
        timestamp = datetime.utcnow().isoformat()

        activity_record = {
            'id': str(uuid.uuid4()),
            'user_id': user_id,
            'activity_type': activity_type,
            'timestamp': timestamp,
            'created_at': timestamp,
            'entity_type': 'agent_template',
            'operation': operation,
            'entity': {
                'id': template_id,
                'name': template_name,
                'display_name': template_display_name or template_name,
                'status': template_status,
            },
            'workspace_type': scope,
            'workspace_context': {},
        }

        if actor:
            activity_record['actor'] = {
                'user_id': actor.get('userId') or actor.get('user_id') or user_id,
                'email': actor.get('email'),
                'display_name': actor.get('displayName') or actor.get('display_name'),
            }

        if submitter:
            activity_record['submitter'] = {
                'user_id': submitter.get('userId') or submitter.get('user_id'),
                'email': submitter.get('email'),
                'display_name': submitter.get('displayName') or submitter.get('display_name'),
            }

        if review_reason:
            activity_record['review_reason'] = review_reason
        if review_notes:
            activity_record['review_notes'] = review_notes

        cosmos_activity_logs_container.create_item(body=activity_record)
        log_event(
            message="Agent template change logged",
            extra={**(activity_record or {}), "operation": operation},
            level=logging.INFO
        )
        debug_print(f"✅ Agent template {operation} logged: {template_name} ({scope})")
    except Exception as e:
        log_event(
            message=f"Error logging agent template {operation}: {str(e)}",
            extra={'user_id': user_id, 'template_id': template_id, 'scope': scope, 'error': str(e)},
            level=logging.ERROR
        )
        debug_print(f"⚠️  Warning: Failed to log agent template {operation}: {str(e)}")


def log_agent_template_submission(
    user_id: str,
    template_id: str,
    template_name: str,
    template_display_name: Optional[str] = None,
    scope: str = 'personal',
    template_status: Optional[str] = None,
    submitter: Optional[Dict[str, Any]] = None
) -> None:
    _log_agent_template_activity(
        user_id=user_id,
        template_id=template_id,
        template_name=template_name,
        template_display_name=template_display_name,
        template_status=template_status,
        scope=scope,
        operation='submit',
        actor=submitter,
        submitter=submitter,
    )


def log_agent_template_approval(
    user_id: str,
    template_id: str,
    template_name: str,
    template_display_name: Optional[str] = None,
    scope: str = 'personal',
    template_status: Optional[str] = None,
    approver: Optional[Dict[str, Any]] = None,
    submitter: Optional[Dict[str, Any]] = None,
    review_notes: Optional[str] = None
) -> None:
    _log_agent_template_activity(
        user_id=user_id,
        template_id=template_id,
        template_name=template_name,
        template_display_name=template_display_name,
        template_status=template_status,
        scope=scope,
        operation='approve',
        actor=approver,
        submitter=submitter,
        review_notes=review_notes,
    )


def log_agent_template_rejection(
    user_id: str,
    template_id: str,
    template_name: str,
    template_display_name: Optional[str] = None,
    scope: str = 'personal',
    template_status: Optional[str] = None,
    approver: Optional[Dict[str, Any]] = None,
    submitter: Optional[Dict[str, Any]] = None,
    review_reason: Optional[str] = None,
    review_notes: Optional[str] = None
) -> None:
    _log_agent_template_activity(
        user_id=user_id,
        template_id=template_id,
        template_name=template_name,
        template_display_name=template_display_name,
        template_status=template_status,
        scope=scope,
        operation='reject',
        actor=approver,
        submitter=submitter,
        review_reason=review_reason,
        review_notes=review_notes,
    )


def log_agent_template_deletion(
    user_id: str,
    template_id: str,
    template_name: str,
    template_display_name: Optional[str] = None,
    scope: str = 'personal',
    template_status: Optional[str] = None,
    actor: Optional[Dict[str, Any]] = None,
    submitter: Optional[Dict[str, Any]] = None
) -> None:
    _log_agent_template_activity(
        user_id=user_id,
        template_id=template_id,
        template_name=template_name,
        template_display_name=template_display_name,
        template_status=template_status,
        scope=scope,
        operation='delete',
        actor=actor,
        submitter=submitter,
    )
