# functions_orchestration_capability_allowlist.py
"""The administrator's capability allowlist, and the workflow capability ids and settings keys.

``functions_orchestration_registry`` keeps every name here importable. These pieces sit below it so
the workflow availability checks the registry calls can use them.
"""

import logging

from functions_appinsights import log_event


CAPABILITY_WORKFLOW_PROPOSE = 'workflow_propose'
CAPABILITY_WORKFLOW_RUN = 'workflow_run'
CAPABILITY_WORKFLOW_RESULTS = 'workflow_results'
CAPABILITY_CASE_CONVERSATION_SEARCH = 'case_conversation_search'
CAPABILITY_OWN_CONVERSATION_SEARCH = 'own_conversation_search'
# What these read may go only into the answer, never into a file, another tool or a later plan.
ANSWER_ONLY_CAPABILITIES = (
    CAPABILITY_WORKFLOW_RESULTS, CAPABILITY_CASE_CONVERSATION_SEARCH, CAPABILITY_OWN_CONVERSATION_SEARCH,
)
CAPABILITY_WORKFLOW_HANDOFF = 'workflow_handoff'

# The settings key that must be exactly True before workflow proposals exist in a deployment.
WORKFLOW_PROPOSALS_SETTING = 'enable_chat_orchestration_workflows'
# The settings key that must be exactly True before a plan may start a saved workflow. It is
# independent of proposals: running is one approved run of a workflow the user already has, while a
# proposal creates standing work.
WORKFLOW_RUNS_SETTING = 'enable_chat_orchestration_workflow_runs'
# The settings key (Use Workflow Results In Chat) that must be exactly True before a plan may read
# the stored result of one of the user's finished workflow runs. It is the same key that shows a
# finished run's stored result in chat, so a plan never reads a result chat could not answer from.
WORKFLOW_RESULTS_SETTING = 'enable_chat_workflow_results'
# The settings key that must be exactly True before a plan may hand large work off to a one-time
# workflow. Hand-off also needs proposals, runs and results turned on, because it creates a
# workflow, starts its one run and posts that run's result back into the chat.
WORKFLOW_HANDOFF_SETTING = 'enable_chat_orchestration_workflow_handoff'

# Capability ids a saved allowlist may still name, and the capability that replaced each.
# The removed answering step was kept in every narrowed list, and Prepare content now writes
# the answer. The stored list is read through this map rather than rewritten, because a
# saved run's execution binding hashes the settings it ran under.
RETIRED_CAPABILITY_ALIASES = {'respond': 'compose'}


class CapabilityResolutionError(RuntimeError):
    """Capability access could not be checked, rather than being denied."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _allowed_ids(settings, allowed_ids):
    narrowed = None
    for source, values in (
        ('settings', settings.get('chat_orchestration_enabled_capabilities')),
        ('allowed_ids', allowed_ids),
    ):
        if values is None:
            continue
        if type(values) not in (list, tuple, set, frozenset) or any(
            type(value) is not str or not value.strip() for value in values
        ):
            log_event(
                '[ORCHESTRATION_REGISTRY] Invalid orchestration capability allowlist.',
                level=logging.WARNING, extra={'source': source},
            )
            raise CapabilityResolutionError('The orchestration capability configuration is invalid.')
        if not values:
            continue
        identifiers = {
            RETIRED_CAPABILITY_ALIASES.get(value.strip(), value.strip()) for value in values
        }
        narrowed = identifiers if narrowed is None else narrowed & identifiers
    return narrowed


def capability_allowlisted(settings, capability_id, allowed_ids=None):
    """Whether the administrator's capability allowlist admits ``capability_id``.

    An empty or missing allowlist admits every capability. A malformed one admits none, the same
    answer ``resolve_available_capabilities`` reaches by refusing to resolve.
    """
    try:
        narrowed = _allowed_ids(settings if isinstance(settings, dict) else {}, allowed_ids)
    except CapabilityResolutionError:
        return False
    return narrowed is None or capability_id in narrowed
