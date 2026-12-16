# functions_chat_agent_selection.py
"""Resolve the agent a person selected in chat to one they may use."""

from functions_global_agents import get_global_agents
from functions_group import find_group_by_id, get_user_role_in_group, require_active_group
from functions_group_agents import get_group_agents
from functions_personal_agents import get_personal_agents


def _build_user_accessible_chat_agents(user_id, settings, requested_agent=None):
    """Build canonical agent records the current user may invoke in chat."""
    requested_agent = requested_agent if isinstance(requested_agent, dict) else {}
    candidates = []

    for agent in get_personal_agents(user_id):
        candidate = dict(agent)
        candidate['is_global'] = False
        candidate['is_group'] = False
        candidate['group_id'] = None
        candidate['group_name'] = None
        candidates.append(candidate)

    include_global_agents = (
        bool(requested_agent.get('is_global'))
        or not settings.get('per_user_semantic_kernel', False)
        or (
            settings.get('per_user_semantic_kernel', False)
            and settings.get('merge_global_semantic_kernel_with_workspace', False)
        )
    )
    if include_global_agents:
        for agent in get_global_agents():
            candidate = dict(agent)
            candidate['is_global'] = True
            candidate['is_group'] = False
            candidate['group_id'] = None
            candidate['group_name'] = None
            candidates.append(candidate)

    requested_group_id = str(requested_agent.get('group_id') or '').strip()
    if requested_agent.get('is_group') and not requested_group_id:
        try:
            requested_group_id = require_active_group(user_id)
        except (ValueError, LookupError, PermissionError):
            # No active group, the group is gone, or the user is no longer a member.
            requested_group_id = ''

    if requested_group_id:
        group_doc = find_group_by_id(requested_group_id)
        if group_doc and get_user_role_in_group(group_doc, user_id):
            group_name = requested_agent.get('group_name') or group_doc.get('name')
            for agent in get_group_agents(requested_group_id):
                candidate = dict(agent)
                candidate['is_global'] = False
                candidate['is_group'] = True
                candidate['group_id'] = requested_group_id
                candidate['group_name'] = group_name
                candidates.append(candidate)

    return candidates


def _chat_agent_scope_matches(candidate, requested_agent):
    requested_is_global = bool(requested_agent.get('is_global', False))
    requested_is_group = bool(requested_agent.get('is_group', False))
    requested_group_id = str(requested_agent.get('group_id') or '').strip()
    candidate_is_global = bool(candidate.get('is_global', False))
    candidate_is_group = bool(candidate.get('is_group', False))

    if requested_is_group:
        if not candidate_is_group:
            return False
        return not requested_group_id or str(candidate.get('group_id') or '') == requested_group_id
    if requested_is_global:
        return candidate_is_global and not candidate_is_group
    return not candidate_is_global and not candidate_is_group


def _resolve_canonical_chat_agent(user_id, settings, requested_agent):
    """Resolve a browser-supplied agent selection to a trusted stored agent record."""
    if isinstance(requested_agent, str):
        requested_agent = {'name': requested_agent}
    if not isinstance(requested_agent, dict) or not requested_agent:
        return None

    requested_id = str(requested_agent.get('id') or '').strip()
    requested_name = str(requested_agent.get('name') or '').strip()
    if not requested_id and not requested_name:
        return None

    candidates = _build_user_accessible_chat_agents(user_id, settings, requested_agent=requested_agent)
    if requested_id:
        match = next(
            (
                candidate
                for candidate in candidates
                if str(candidate.get('id') or '') == requested_id
                and _chat_agent_scope_matches(candidate, requested_agent)
            ),
            None,
        )
        if match:
            return match

    if requested_name:
        return next(
            (
                candidate
                for candidate in candidates
                if candidate.get('name') == requested_name
                and _chat_agent_scope_matches(candidate, requested_agent)
            ),
            None,
        )

    return None
