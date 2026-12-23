# functions_knowledge_graph_source_items.py
"""Removing single conversations, memories and generated files from a graph, and adding them back.

A person sees and changes the items they can open, and only those. For the others the answer is
that of an item that does not exist, for a group's owner too. A person changes their own graph. In
a group, the owner and admins can change the items they can open, and whoever started a
conversation can change that conversation and its files.

A removed item is hidden from answers at once and is gone from the next version. Prompts and
agents have no switch of their own: they are there by name only, and a whole kind can be off.
"""

import logging

from functions_activity_logging import log_knowledge_graph_settings_change
from functions_appinsights import log_event
from functions_knowledge_graph_content import get_content_source, list_content_sources, list_viewable_sources
from functions_knowledge_graph_queue import notify_sources_changed
from functions_knowledge_graph_reads import (
    VERSION_READER_ROLES,
    KnowledgeGraphReadError,
    require_knowledge_graph_scope_access,
)
from functions_knowledge_graph_settings import (
    get_knowledge_graph_sources_for_scope,
    is_knowledge_graph_enabled_for_scope,
)
from functions_knowledge_graph_store import (
    SOURCE_CONVERSATION,
    SOURCE_GENERATED_FILE,
    SOURCE_MEMORY,
    build_knowledge_graph_scope_key,
    get_excluded_source_ids,
    get_published_graph_key,
    list_version_source_ids,
    set_source_excluded,
    split_source_id,
)


REMOVABLE_SOURCE_TYPES = (SOURCE_CONVERSATION, SOURCE_MEMORY, SOURCE_GENERATED_FILE)


def _open_scope(user_id, scope_type, scope_id):
    role = require_knowledge_graph_scope_access(user_id, scope_type, scope_id)
    if not is_knowledge_graph_enabled_for_scope(scope_type, scope_id):
        raise KnowledgeGraphReadError('The knowledge graph is not turned on for this workspace.', 403)
    return role


def _may_change(user_id, role, source):
    return role in VERSION_READER_ROLES or source.owner_id == user_id


def read_graph_source_items(user_id, scope_type, scope_id, *, source_type=None, query=None, page=1, page_size=50):
    """Return a page of the items that can be removed or added back, the newest first."""
    role = _open_scope(user_id, scope_type, scope_id)
    included = set(get_knowledge_graph_sources_for_scope(scope_type, scope_id)).intersection(REMOVABLE_SOURCE_TYPES)
    if source_type is not None:
        included &= {source_type}
    scope_key = build_knowledge_graph_scope_key(scope_type, scope_id)
    removed, held = get_excluded_source_ids(scope_key), set(list_version_source_ids(get_published_graph_key(scope_key)))
    words = ' '.join((query or '').split()).casefold()
    sources = [
        source for source in list_viewable_sources(
            user_id, list_content_sources(scope_type, scope_id, included),
        ).values()
        if words in source.name.casefold()
    ] if included else []
    sources.sort(key=lambda source: (source.updated_at, source.source_id), reverse=True)
    start = (page - 1) * page_size
    return {
        'items': [{
            'id': source.source_id, 'source_type': source.source_type, 'name': source.name,
            'updated_at': source.updated_at or None, 'removed': source.source_id in removed,
            'in_graph': source.source_id in held, 'can_change': _may_change(user_id, role, source),
        } for source in sources[start:start + page_size]],
        'page': page, 'page_size': page_size, 'total': len(sources),
    }


def set_graph_source_item(user_id, scope_type, scope_id, source_id, included):
    """Remove one item from the graph, or add it back. Returns ``{id, removed}``."""
    role = _open_scope(user_id, scope_type, scope_id)
    if not isinstance(included, bool):
        raise KnowledgeGraphReadError('Set included to true or false.', 400)
    source = (
        get_content_source(scope_type, scope_id, source_id)
        if split_source_id(source_id)[0] in REMOVABLE_SOURCE_TYPES else None
    )
    # An item outside this graph's audience gets the answer of one that does not exist.
    if source is None or not list_viewable_sources(user_id, {source_id: source}):
        raise KnowledgeGraphReadError('This item cannot be in this knowledge graph.', 404)
    if not _may_change(user_id, role, source):
        raise KnowledgeGraphReadError(
            'Only the owner, an admin or the person who started the conversation can do this.', 403,
        )
    if set_source_excluded(build_knowledge_graph_scope_key(scope_type, scope_id), source_id, not included):
        # A group's owner reads its activity and may not be in the conversation, so the record
        # does not say which one. The log for operators does.
        named = {'source_type': source.source_type, **({} if source.per_viewer else {'source_id': source_id})}
        log_knowledge_graph_settings_change(
            user_id, scope_type, scope_id, {**named, 'included': not included}, {**named, 'included': included},
        )
        log_event(
            '[KNOWLEDGE_GRAPH] An item was removed from a graph or added back.',
            extra={'user_id': user_id, 'scope_type': scope_type, 'source_id': source_id, 'included': included},
            level=logging.INFO,
        )
        notify_sources_changed(scope_type, scope_id, user_id)
    return {'id': source.source_id, 'removed': not included}


__all__ = ['REMOVABLE_SOURCE_TYPES', 'read_graph_source_items', 'set_graph_source_item']
