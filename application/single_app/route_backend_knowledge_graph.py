# route_backend_knowledge_graph.py
"""Routes of a workspace's published knowledge graph, of the single items it leaves out, and to
start it again after it failed.

The workspace is always the one in the path. Access, filtering and payloads are decided in
``functions_knowledge_graph_reads``; the shapes are the "Read API" section of
``docs/explanation/features/KNOWLEDGE_GRAPH.md``.
"""

import logging
from functools import wraps

from flask import jsonify, request
from werkzeug.exceptions import HTTPException

from functions_appinsights import log_event
from functions_authentication import get_current_user_id, login_required, user_required
from functions_knowledge_graph_reads import (
    KnowledgeGraphReadError,
    read_graph_edges,
    read_graph_neighborhood,
    read_graph_node,
    read_graph_nodes,
    read_graph_schema,
    read_graph_status,
    read_graph_theme,
    read_graph_themes,
    read_graph_versions,
)
from functions_knowledge_graph_rebuild import rebuild_graph
from functions_knowledge_graph_source_items import (
    REMOVABLE_SOURCE_TYPES,
    read_graph_source_items,
    set_graph_source_item,
)
from functions_knowledge_graph_store import MAX_PAGE_SIZE, NODE_KINDS, NODE_SORTS
from swagger_wrapper import swagger_route, get_auth_security


DEFAULT_PAGE_SIZE = 50
DEFAULT_NEIGHBORHOOD_LIMIT = 200
MAX_NEIGHBORHOOD_LIMIT = 500
MAX_NEIGHBORHOOD_DEPTH = 2
MAX_PAGE = 100_000
THEME_LEVELS = ('0', '1')


def _knowledge_graph_read_boundary(function):
    """Answer with the read's payload, or a stable error that carries no internal detail."""
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            payload, status = function(*args, **kwargs), 200
        except HTTPException as error:
            payload, status = {'error': error.description}, error.code
        except Exception as error:  # noqa: BLE001 - logged and mapped to one stable response
            log_event(
                '[KNOWLEDGE_GRAPH] A knowledge graph read failed.',
                extra={'operation': function.__name__, 'error_type': type(error).__name__},
                level=logging.ERROR,
            )
            payload, status = {'error': 'The knowledge graph could not be read. Try again.'}, 500
        response = jsonify(payload)
        response.headers['Cache-Control'] = 'no-store'
        return response, status
    return guarded


def _text(name):
    return request.args.get(name, '').strip() or None


def _number(name, default, maximum):
    """Read a positive whole number; one over the maximum is cut back to it."""
    value = _text(name)
    if value is None:
        return default
    if not value.isascii() or not value.isdecimal() or len(value) > 9 or int(value) < 1:
        raise KnowledgeGraphReadError(f'{name} must be a positive whole number.', 400)
    return min(int(value), maximum)


def _choice(name, allowed, default=None):
    value = _text(name) or default
    if value is not None and value not in allowed:
        raise KnowledgeGraphReadError(f"{name} must be one of: {', '.join(sorted(allowed))}.", 400)
    return value


def _page():
    return {
        'page': _number('page', 1, MAX_PAGE),
        'page_size': _number('page_size', DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE),
    }


def register_route_backend_knowledge_graph(bp):
    """Register the knowledge graph routes."""

    @bp.route('/api/knowledge-graph/<scope_type>/<scope_id>/status', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_knowledge_graph_read_boundary
    def api_knowledge_graph_status(scope_type, scope_id):
        """Read whether the graph is on, its published version, its size and any build in progress."""
        return read_graph_status(get_current_user_id(), scope_type, scope_id)

    @bp.route('/api/knowledge-graph/<scope_type>/<scope_id>/rebuild', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_knowledge_graph_read_boundary
    def api_knowledge_graph_rebuild(scope_type, scope_id):
        """Read what failed again and build a new version, for the owner and admins. Returns the status."""
        return rebuild_graph(get_current_user_id(), scope_type, scope_id)

    @bp.route('/api/knowledge-graph/<scope_type>/<scope_id>/schema', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_knowledge_graph_read_boundary
    def api_knowledge_graph_schema(scope_type, scope_id):
        """Read the workspace's entity and relationship types."""
        return read_graph_schema(get_current_user_id(), scope_type, scope_id)

    @bp.route('/api/knowledge-graph/<scope_type>/<scope_id>/nodes', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_knowledge_graph_read_boundary
    def api_knowledge_graph_nodes(scope_type, scope_id):
        """List nodes: ``query``, ``entity_type``, ``node_kind``, ``cluster_id``, ``sort``, ``page``, ``page_size``."""
        return read_graph_nodes(
            get_current_user_id(), scope_type, scope_id,
            query=_text('query'), entity_type=_text('entity_type'), node_kind=_choice('node_kind', NODE_KINDS),
            cluster_id=_text('cluster_id'), sort=_choice('sort', NODE_SORTS, 'name'), **_page(),
        )

    @bp.route('/api/knowledge-graph/<scope_type>/<scope_id>/nodes/<node_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_knowledge_graph_read_boundary
    def api_knowledge_graph_node(scope_type, scope_id, node_id):
        """Read one node and the documents it comes from."""
        return read_graph_node(get_current_user_id(), scope_type, scope_id, node_id)

    @bp.route('/api/knowledge-graph/<scope_type>/<scope_id>/nodes/<node_id>/neighborhood', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_knowledge_graph_read_boundary
    def api_knowledge_graph_neighborhood(scope_type, scope_id, node_id):
        """Read the nodes and edges around one node: ``depth`` is 1 or 2, ``limit`` caps the nodes."""
        return read_graph_neighborhood(
            get_current_user_id(), scope_type, scope_id, node_id,
            depth=_number('depth', 1, MAX_NEIGHBORHOOD_DEPTH),
            limit=_number('limit', DEFAULT_NEIGHBORHOOD_LIMIT, MAX_NEIGHBORHOOD_LIMIT),
        )

    @bp.route('/api/knowledge-graph/<scope_type>/<scope_id>/edges', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_knowledge_graph_read_boundary
    def api_knowledge_graph_edges(scope_type, scope_id):
        """List edges: ``query``, ``relationship_type``, ``node_id``, ``page``, ``page_size``."""
        return read_graph_edges(
            get_current_user_id(), scope_type, scope_id,
            query=_text('query'), relationship_type=_text('relationship_type'), node_id=_text('node_id'), **_page(),
        )

    @bp.route('/api/knowledge-graph/<scope_type>/<scope_id>/themes', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_knowledge_graph_read_boundary
    def api_knowledge_graph_themes(scope_type, scope_id):
        """List themes, the largest first: ``query``, ``level`` (0 or 1), ``parent`` (a theme's id), ``page``, ``page_size``."""
        return read_graph_themes(
            get_current_user_id(), scope_type, scope_id,
            query=_text('query'), level=int(_choice('level', THEME_LEVELS, '0')), parent=_text('parent'), **_page(),
        )

    @bp.route('/api/knowledge-graph/<scope_type>/<scope_id>/themes/<theme_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_knowledge_graph_read_boundary
    def api_knowledge_graph_theme(scope_type, scope_id, theme_id):
        """Read one theme, its sub-themes and its most connected members."""
        return read_graph_theme(get_current_user_id(), scope_type, scope_id, theme_id)

    @bp.route('/api/knowledge-graph/<scope_type>/<scope_id>/versions', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_knowledge_graph_read_boundary
    def api_knowledge_graph_versions(scope_type, scope_id):
        """List the retained versions, for the workspace's owner and admins."""
        return read_graph_versions(get_current_user_id(), scope_type, scope_id)

    @bp.route('/api/knowledge-graph/<scope_type>/<scope_id>/sources', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_knowledge_graph_read_boundary
    def api_knowledge_graph_sources(scope_type, scope_id):
        """List conversations, memories and generated files: ``source_type``, ``query``, ``page``, ``page_size``."""
        return read_graph_source_items(
            get_current_user_id(), scope_type, scope_id, query=_text('query'),
            source_type=_choice('source_type', REMOVABLE_SOURCE_TYPES), **_page(),
        )

    @bp.route('/api/knowledge-graph/<scope_type>/<scope_id>/sources/<source_id>', methods=['PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_knowledge_graph_read_boundary
    def api_knowledge_graph_source_update(scope_type, scope_id, source_id):
        """Remove one item from the graph or add it back: ``{included}``."""
        body = request.get_json(silent=True)
        return set_graph_source_item(
            get_current_user_id(), scope_type, scope_id, source_id,
            body.get('included') if isinstance(body, dict) else None,
        )
