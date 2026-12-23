# functions_knowledge_graph_rebuild.py
"""Starting a graph again after it failed, by the people who run its workspace or the application."""

from functions_activity_logging import log_knowledge_graph_activity
from functions_knowledge_graph_queue import request_graph_rebuild
from functions_knowledge_graph_reads import (
    VERSION_READER_ROLES,
    KnowledgeGraphReadError,
    read_graph_status,
    require_knowledge_graph_scope_access,
)
from functions_knowledge_graph_settings import is_knowledge_graph_enabled_for_scope
from functions_knowledge_graph_store import build_knowledge_graph_scope_key, get_workspace_graph_summary


def _rebuild(user_id, scope_type, scope_id, *, requested_by):
    if not is_knowledge_graph_enabled_for_scope(scope_type, scope_id):
        raise KnowledgeGraphReadError('The knowledge graph is not turned on for this workspace.', 403)
    if not get_workspace_graph_summary(build_knowledge_graph_scope_key(scope_type, scope_id))['can_rebuild']:
        raise KnowledgeGraphReadError('Nothing in this knowledge graph failed, so there is nothing to try again.', 409)
    documents = request_graph_rebuild(scope_type, scope_id, requested_by=requested_by)
    log_knowledge_graph_activity(
        'knowledge_graph_rebuild_requested', user_id, scope_type, scope_id, 'succeeded', {'document_count': documents},
    )


def rebuild_graph(user_id, scope_type, scope_id):
    """Try again as the workspace's owner or an admin of it, and return its new status."""
    if require_knowledge_graph_scope_access(user_id, scope_type, scope_id) not in VERSION_READER_ROLES:
        raise KnowledgeGraphReadError('Only the owner and admins can start a build of this graph.', 403)
    _rebuild(user_id, scope_type, scope_id, requested_by=user_id)
    return read_graph_status(user_id, scope_type, scope_id)


def rebuild_graph_as_administrator(user_id, scope_type, scope_id):
    """Try again from Control Center, whose access the route has checked."""
    if build_knowledge_graph_scope_key(scope_type, scope_id) is None:
        raise KnowledgeGraphReadError('The workspace type must be personal, group or public.', 404)
    _rebuild(user_id, scope_type, scope_id, requested_by=None)


__all__ = ['rebuild_graph', 'rebuild_graph_as_administrator']
