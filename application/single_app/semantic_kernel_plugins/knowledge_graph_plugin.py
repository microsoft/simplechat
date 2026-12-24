# knowledge_graph_plugin.py
"""Lets an agent ask the published knowledge graphs of the workspaces its user can search.

Each function is one operation of ``functions_knowledge_graph_query.run_graph_query``. The
workspaces come from the same resolver as the agent's document search, and the excerpts
come back as document search results, so an agent cites them the same way.
"""

from typing import Annotated, Any, Dict

from semantic_kernel.functions import kernel_function

from content_screening.contracts import ScreeningError
from functions_agent_document_citations import annotate_document_search_payload
from functions_authentication import get_current_user_id
from functions_call_outcomes import failed_result
from functions_knowledge_graph_query import (
    OPERATION_FIND_ENTITIES,
    OPERATION_LIST_ENTITIES,
    OPERATION_LIST_RELATIONSHIPS,
    OPERATION_NEIGHBORHOOD,
    OPERATION_PATH,
    OPERATION_THEMES,
    GraphQueryArgumentError,
    run_graph_query,
)
from functions_search_service import build_search_request
from functions_workflow_document_selection import selected_source_matches
from semantic_kernel_plugins.base_plugin import BasePlugin
from semantic_kernel_plugins.plugin_invocation_logger import plugin_function_logger


SCOPE_ARGUMENTS = ('doc_scope', 'active_group_ids', 'active_public_workspace_id')
SCOPE_HELP = 'all, personal, group, or public.'
RESULT_HELP = (
    'Returns entities, relationships, paths and findings, and "results", the document excerpts they come from. '
    'Every result carries a "citation" value; copy it verbatim into your answer whenever you use that excerpt. '
    'A finding says what could not be answered.'
)


class KnowledgeGraphPlugin(BasePlugin):
    # Loaded for every agent while the feature is on, so it is not an action type to configure.
    internal_only = True

    def __init__(self, manifest: Dict[str, Any] = None):
        super().__init__(manifest)

    @property
    def display_name(self) -> str:
        return 'Knowledge Graph'

    @property
    def metadata(self) -> Dict[str, Any]:
        return {
            'name': 'knowledge_graph_plugin',
            'type': 'knowledge_graph',
            'description': (
                'Entities and relationships extracted from the documents of personal, group, and public workspaces.'
            ),
            'methods': [
                {
                    'name': name,
                    'description': description,
                    'parameters': [
                        {'name': parameter, 'type': 'str', 'description': parameter.replace('_', ' '), 'required': True}
                        for parameter in required
                    ],
                    'returns': {'type': 'dict', 'description': RESULT_HELP},
                }
                for name, description, required in (
                    ('find_graph_entities', 'Look up entities by name.', ('query',)),
                    ('get_related_entities', 'Read everything linked to one entity.', ('entity',)),
                    ('find_entity_connection', 'Find how two entities are connected.', ('from_entity', 'to_entity')),
                    ('list_graph_entities', 'List the entities of the workspaces.', ()),
                    ('list_graph_relationships', 'List the relationships of the workspaces.', ()),
                    ('get_graph_themes', 'Read the main themes of the workspaces.', ()),
                )
            ],
        }

    def _run(self, function_name, operation, doc_scope, **arguments):
        user_id = get_current_user_id()
        if not user_id:
            return failed_result({
                'error': 'User context is unavailable for the knowledge graph.', 'error_type': 'user_context_unavailable',
            })
        try:
            # The resolver needs a query; only the workspaces it settles on are used.
            request = build_search_request(
                query=operation, user_id=user_id, doc_scope=doc_scope or 'all', include_all_public_workspaces=True,
            )
            payload = run_graph_query(
                user_id, operation, arguments,
                [{name: request[name] for name in SCOPE_ARGUMENTS if name in request}],
                accepts_row=lambda row: selected_source_matches(
                    user_id, row.get('document_id'), row.get('scope'), row.get('scope_id'),
                ),
            )
        except ScreeningError as error:
            return failed_result({
                'error': error.public_message, 'error_type': 'document_unavailable',
                'error_code': error.code, 'status_code': error.status_code,
            })
        except GraphQueryArgumentError as error:
            return failed_result({'error': str(error), 'error_type': 'invalid_arguments'})
        except Exception as error:
            return failed_result({
                'error': 'The knowledge graph could not be read.', 'error_type': type(error).__name__,
            })
        payload['results'] = payload.pop('evidence')
        return annotate_document_search_payload(payload, function_name)

    @plugin_function_logger('KnowledgeGraphPlugin')
    @kernel_function(
        name='find_graph_entities',
        description=f'Look up people, organizations, systems and other entities by name. {RESULT_HELP}',
    )
    def find_graph_entities(
        self,
        query: Annotated[str, 'The name to look up.'],
        doc_scope: Annotated[str, SCOPE_HELP] = '',
        limit: Annotated[int, 'Maximum number of entities, up to 50.'] = 0,
    ) -> Annotated[dict, 'Matching entities with evidence.']:
        return self._run('find_graph_entities', OPERATION_FIND_ENTITIES, doc_scope, query=query, limit=limit)

    @plugin_function_logger('KnowledgeGraphPlugin')
    @kernel_function(
        name='get_related_entities',
        description=f'Read everything linked to one entity, up to three relationships away. {RESULT_HELP}',
    )
    def get_related_entities(
        self,
        entity: Annotated[str, 'The name or id of the entity.'],
        depth: Annotated[int, 'How many relationships away to read, 1 to 3.'] = 1,
        relationship_type: Annotated[str, 'Optional exact relationship type.'] = '',
        doc_scope: Annotated[str, SCOPE_HELP] = '',
        limit: Annotated[int, 'Maximum number of entities, up to 50.'] = 0,
    ) -> Annotated[dict, 'Related entities and relationships with evidence.']:
        return self._run(
            'get_related_entities', OPERATION_NEIGHBORHOOD, doc_scope, entity=entity, depth=depth,
            relationship_type=relationship_type, limit=limit,
        )

    @plugin_function_logger('KnowledgeGraphPlugin')
    @kernel_function(
        name='find_entity_connection',
        description=f'Find how two entities are connected, through other entities if needed. {RESULT_HELP}',
    )
    def find_entity_connection(
        self,
        from_entity: Annotated[str, 'The name or id of the first entity.'],
        to_entity: Annotated[str, 'The name or id of the second entity.'],
        doc_scope: Annotated[str, SCOPE_HELP] = '',
    ) -> Annotated[dict, 'Paths between the entities with evidence.']:
        return self._run(
            'find_entity_connection', OPERATION_PATH, doc_scope, from_entity=from_entity, to_entity=to_entity,
        )

    @plugin_function_logger('KnowledgeGraphPlugin')
    @kernel_function(
        name='list_graph_entities',
        description=f'List the entities found across the workspaces, optionally of one type. {RESULT_HELP}',
    )
    def list_graph_entities(
        self,
        query: Annotated[str, 'Optional text the name contains.'] = '',
        entity_type: Annotated[str, 'Optional exact entity type.'] = '',
        doc_scope: Annotated[str, SCOPE_HELP] = '',
        limit: Annotated[int, 'Maximum number of entities, up to 50.'] = 0,
        page: Annotated[int, 'Page to read, from 1. Raise it while has_more is true.'] = 1,
    ) -> Annotated[dict, 'A page of entities with evidence.']:
        return self._run(
            'list_graph_entities', OPERATION_LIST_ENTITIES, doc_scope, query=query, entity_type=entity_type,
            limit=limit, page=page,
        )

    @plugin_function_logger('KnowledgeGraphPlugin')
    @kernel_function(
        name='list_graph_relationships',
        description=f'List the relationships found across the workspaces, optionally of one type. {RESULT_HELP}',
    )
    def list_graph_relationships(
        self,
        relationship_type: Annotated[str, 'Optional exact relationship type.'] = '',
        doc_scope: Annotated[str, SCOPE_HELP] = '',
        limit: Annotated[int, 'Maximum number of relationships, up to 50.'] = 0,
        page: Annotated[int, 'Page to read, from 1. Raise it while has_more is true.'] = 1,
    ) -> Annotated[dict, 'A page of relationships with evidence.']:
        return self._run(
            'list_graph_relationships', OPERATION_LIST_RELATIONSHIPS, doc_scope,
            relationship_type=relationship_type, limit=limit, page=page,
        )

    @plugin_function_logger('KnowledgeGraphPlugin')
    @kernel_function(
        name='get_graph_themes',
        description=(
            'Read what the workspaces are about as a whole: the main subjects, concerns or patterns across many '
            f'documents, as themes with a written summary where there is one. {RESULT_HELP}'
        ),
    )
    def get_graph_themes(
        self,
        query: Annotated[str, 'Optional subject. Leave empty for the main themes of the whole workspace.'] = '',
        theme: Annotated[str, 'Optional id of one theme, to read it with its sub-themes.'] = '',
        doc_scope: Annotated[str, SCOPE_HELP] = '',
        limit: Annotated[int, 'Maximum number of themes, up to 20.'] = 0,
        page: Annotated[int, 'Page to read, from 1. Raise it while has_more is true.'] = 1,
    ) -> Annotated[dict, 'Themes with evidence.']:
        return self._run(
            'get_graph_themes', OPERATION_THEMES, doc_scope, query=query, theme=theme, limit=limit, page=page,
        )
