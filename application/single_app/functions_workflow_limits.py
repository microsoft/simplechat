# functions_workflow_limits.py
"""Validated ceilings and floors shared by workflow administration, saving and loop admission."""

from collections.abc import Mapping
from functions_workflow_limit_policy import (
    WORKFLOW_LOOP_ITEMS_DEFAULT,
    WORKFLOW_LOOP_ITEMS_MIN,
    WORKFLOW_LOOP_ITEMS_MAX,
    WORKFLOW_REPEAT_ITERATIONS_DEFAULT,
    WORKFLOW_REPEAT_ITERATIONS_MIN,
    WORKFLOW_REPEAT_ITERATIONS_MAX,
    WORKFLOW_MIN_SCHEDULE_INTERVAL_DEFAULT,
    WORKFLOW_MIN_SCHEDULE_INTERVAL_MIN,
    WORKFLOW_MIN_SCHEDULE_INTERVAL_MAX,
    CHAT_ORCHESTRATION_MAX_WORKFLOWS_DEFAULT,
    CHAT_ORCHESTRATION_MAX_WORKFLOWS_MIN,
    CHAT_ORCHESTRATION_MAX_WORKFLOWS_MAX,
    CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_DEFAULT,
    CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_MIN,
    CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_MAX,
    CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_DEFAULT,
    CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_MIN,
    CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_MAX,
    WorkflowLoopInputError,
    WorkflowLoopLimitError,
    validate_workflow_max_loop_items,
    validate_workflow_max_repeat_iterations,
    validate_workflow_min_schedule_interval_seconds,
    _whole_number,
    validate_chat_orchestration_max_workflows_per_user,
    validate_chat_orchestration_max_workflow_handoffs_per_day,
    validate_chat_orchestration_workflow_run_wait_max_seconds,
)

# The names other modules import from here, including those defined in functions_workflow_limit_policy.
__all__ = [
    "CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_DEFAULT",
    "CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_MAX",
    "CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_MIN",
    "CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_SETTING",
    "CHAT_ORCHESTRATION_MAX_WORKFLOWS_DEFAULT",
    "CHAT_ORCHESTRATION_MAX_WORKFLOWS_MAX",
    "CHAT_ORCHESTRATION_MAX_WORKFLOWS_MIN",
    "CHAT_ORCHESTRATION_MAX_WORKFLOWS_SETTING",
    "CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_DEFAULT",
    "CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_MAX",
    "CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_MIN",
    "CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_SETTING",
    "WORKFLOW_LOOP_ITEMS_DEFAULT",
    "WORKFLOW_LOOP_ITEMS_MAX",
    "WORKFLOW_LOOP_ITEMS_MIN",
    "WORKFLOW_LOOP_LIMIT_SETTING",
    "WORKFLOW_MAX_EXECUTION_ADMISSIONS",
    "WORKFLOW_MIN_SCHEDULE_INTERVAL_DEFAULT",
    "WORKFLOW_MIN_SCHEDULE_INTERVAL_MAX",
    "WORKFLOW_MIN_SCHEDULE_INTERVAL_MIN",
    "WORKFLOW_MIN_SCHEDULE_INTERVAL_SETTING",
    "WORKFLOW_REPEAT_ITERATIONS_DEFAULT",
    "WORKFLOW_REPEAT_ITERATIONS_MAX",
    "WORKFLOW_REPEAT_ITERATIONS_MIN",
    "WORKFLOW_REPEAT_LIMIT_SETTING",
    "WorkflowLoopInputError",
    "WorkflowLoopLimitError",
    "_whole_number",
    "assert_workflow_loop_item_count",
    "effective_workflow_loop_limit",
    "get_chat_orchestration_max_workflow_handoffs_per_day",
    "get_chat_orchestration_max_workflows_per_user",
    "get_chat_orchestration_workflow_run_wait_max_seconds",
    "get_orchestration_workflow_min_interval_seconds",
    "get_workflow_loop_item_limit",
    "get_workflow_max_loop_items",
    "get_workflow_max_repeat_iterations",
    "get_workflow_min_schedule_interval_seconds",
    "validate_chat_orchestration_max_workflow_handoffs_per_day",
    "validate_chat_orchestration_max_workflows_per_user",
    "validate_chat_orchestration_workflow_run_wait_max_seconds",
    "validate_workflow_max_loop_items",
    "validate_workflow_max_repeat_iterations",
    "validate_workflow_min_schedule_interval_seconds",
]


WORKFLOW_LOOP_LIMIT_SETTING = "workflow_max_loop_items"
WORKFLOW_MAX_EXECUTION_ADMISSIONS = 5000
WORKFLOW_REPEAT_LIMIT_SETTING = "workflow_max_repeat_iterations"
WORKFLOW_MIN_SCHEDULE_INTERVAL_SETTING = "workflow_min_schedule_interval_seconds"
CHAT_ORCHESTRATION_MAX_WORKFLOWS_SETTING = "chat_orchestration_max_workflows_per_user"
CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_SETTING = "chat_orchestration_max_workflow_handoffs_per_day"
CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_SETTING = "chat_orchestration_workflow_run_wait_max_seconds"


def get_workflow_max_loop_items(settings=None):
    """Read the current policy, without normalizing or writing the settings document."""
    if settings is None:
        # Settings initialize application clients; load them only at a request boundary.
        from functions_settings import get_settings

        settings = get_settings()
    if not isinstance(settings, Mapping):
        raise WorkflowLoopLimitError("The workflow item limit is temporarily unavailable.")
    return validate_workflow_max_loop_items(
        settings.get(WORKFLOW_LOOP_LIMIT_SETTING, WORKFLOW_LOOP_ITEMS_DEFAULT)
    )


def get_workflow_loop_item_limit(settings=None):
    """Return the validated administrator ceiling to snapshot at new-run admission."""
    return get_workflow_max_loop_items(settings)


def get_workflow_max_repeat_iterations(settings=None):
    """Read new-run policy without changing an admitted run's frozen allowance."""
    if settings is None:
        # Settings initialize application clients; load them only at a request boundary.
        from functions_settings import get_settings

        settings = get_settings()
    if not isinstance(settings, Mapping):
        raise WorkflowLoopLimitError(
            "The workflow Repeat limit is temporarily unavailable.",
            code="workflow_repeat_limit_unavailable",
        )
    return validate_workflow_max_repeat_iterations(
        settings.get(WORKFLOW_REPEAT_LIMIT_SETTING, WORKFLOW_REPEAT_ITERATIONS_DEFAULT)
    )


def get_workflow_min_schedule_interval_seconds(settings=None):
    """Read the schedule floor for a save; saved schedules are never re-checked against it."""
    if settings is None:
        # Settings initialize application clients; load them only at a request boundary.
        from functions_settings import get_settings

        settings = get_settings()
    if not isinstance(settings, Mapping):
        raise WorkflowLoopLimitError(
            "The workflow schedule minimum is temporarily unavailable.",
            code="workflow_schedule_interval_limit_unavailable",
        )
    return validate_workflow_min_schedule_interval_seconds(
        settings.get(WORKFLOW_MIN_SCHEDULE_INTERVAL_SETTING, WORKFLOW_MIN_SCHEDULE_INTERVAL_DEFAULT)
    )


def get_chat_orchestration_max_workflows_per_user(settings=None):
    """Read the per-user cap on orchestration-created workflows."""
    if settings is None:
        # Settings initialize application clients; load them only at a request boundary.
        from functions_settings import get_settings

        settings = get_settings()
    if not isinstance(settings, Mapping):
        raise WorkflowLoopLimitError(
            "The limit on workflows created from chat is temporarily unavailable.",
            code="chat_orchestration_workflow_limit_unavailable",
        )
    return validate_chat_orchestration_max_workflows_per_user(
        settings.get(CHAT_ORCHESTRATION_MAX_WORKFLOWS_SETTING, CHAT_ORCHESTRATION_MAX_WORKFLOWS_DEFAULT)
    )


def get_chat_orchestration_max_workflow_handoffs_per_day(settings=None):
    """Read the rolling 24-hour hand-off limit; a corrupt stored value fails closed."""
    if settings is None:
        # Settings initialize application clients; load them only at a request boundary.
        from functions_settings import get_settings

        settings = get_settings()
    if not isinstance(settings, Mapping):
        raise WorkflowLoopLimitError(
            "The daily limit on hand-offs from chat is temporarily unavailable.",
            code="chat_orchestration_handoff_limit_unavailable",
        )
    return validate_chat_orchestration_max_workflow_handoffs_per_day(
        settings.get(
            CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_SETTING, CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_DEFAULT,
        )
    )


def get_chat_orchestration_workflow_run_wait_max_seconds(settings=None):
    """Read the cap on one in-plan workflow wait; a corrupt stored value fails closed."""
    if settings is None:
        # Settings initialize application clients; load them only at a request boundary.
        from functions_settings import get_settings

        settings = get_settings()
    if not isinstance(settings, Mapping):
        raise WorkflowLoopLimitError(
            "The limit on waiting for a workflow from chat is temporarily unavailable.",
            code="chat_orchestration_workflow_run_wait_limit_unavailable",
        )
    return validate_chat_orchestration_workflow_run_wait_max_seconds(
        settings.get(
            CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_SETTING,
            CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_DEFAULT,
        )
    )


def get_orchestration_workflow_min_interval_seconds(settings=None):
    """Use the same administrator minimum for chat planning as for every workflow editor."""
    return get_workflow_min_schedule_interval_seconds(settings)


def effective_workflow_loop_limit(max_items=None, *, settings=None, policy=None):
    """Combine an authored ceiling with a run's admitted policy or current settings."""
    if policy is None:
        admin_limit = get_workflow_max_loop_items(settings)
    else:
        if not isinstance(policy, Mapping) or "max_items" not in policy:
            raise WorkflowLoopLimitError("The admitted workflow item limit is unavailable.")
        admin_limit = validate_workflow_max_loop_items(policy["max_items"])
    author_limit = admin_limit if max_items is None else validate_workflow_max_loop_items(max_items)
    return min(admin_limit, author_limit)


def assert_workflow_loop_item_count(count, *, limit, count_exact=True):
    """Reject oversized inputs before body execution, preserving lower-bound wording."""
    limit = validate_workflow_max_loop_items(limit)
    if type(count) is not int or count < 0:
        raise WorkflowLoopLimitError("The workflow input count could not be confirmed.")
    if count > limit:
        qualifier = "" if count_exact else "at least "
        raise WorkflowLoopLimitError(
            f"This selection contains {qualifier}{count:,} items. This run allows "
            f"{limit:,} items. Narrow the query or select {limit:,} or fewer items "
            "before starting a new run.",
            code="workflow_loop_item_limit_exceeded",
            count=count,
            count_exact=count_exact,
            limit=limit,
        )
    return count
