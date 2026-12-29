# orchestration_catalog_storage.py
"""Stored agents and actions of every kind, read through the real catalog builders.

Version: 1.0.423
Implemented in: 1.0.423
Only the Cosmos containers and the settings are doubled, with the SDK's own point responses. The
catalog builders, the getters they call, governance and the Microsoft 365 rules are the application's own. Every read returns new
storage metadata, as a read after a save that changed nothing does.
"""

import importlib
from copy import deepcopy

from test_support.offline_bootstrap import OfflineContainer

USER = 'owner'
GROUP = 'group-1'
NO_BINDING = {'model_id': '', 'model_endpoint_id': '', 'model_provider': '', 'actions_to_load': []}
CATALOG_SETTINGS = {
    'enable_semantic_kernel': True, 'enable_user_workspace': True, 'enable_group_workspaces': True,
    'allow_user_agents': True, 'allow_group_agents': True, 'allow_user_plugins': True, 'allow_group_plugins': True,
    'per_user_semantic_kernel': True, 'merge_global_semantic_kernel_with_workspace': True,
    'allow_user_custom_endpoints': False, 'allow_group_custom_endpoints': False,
    'enable_chat_orchestration_actions': True,
    'model_endpoints': [{
        'id': 'ep1', 'name': 'Endpoint one', 'provider': 'aoai', 'enabled': True,
        'models': [{'id': 'gpt-4o', 'deploymentName': 'gpt-4o', 'displayName': 'GPT-4o', 'enabled': True}],
    }],
}


class CatalogContainer(OfflineContainer):
    """One container of stored records. ``owner_field`` is the field its partition is read by."""

    def __init__(self, records, owner_field=None):
        super().__init__()
        self.items = {record['id']: record for record in records}
        self.owner_field, self.reads = owner_field, 0

    def query_items(self, query=None, parameters=None, partition_key=None, **kwargs):
        self.reads += 1
        values = {entry['name']: entry['value'] for entry in parameters or []}
        owner = partition_key if partition_key is not None else values.get('@scope_id')
        return [
            {**deepcopy(record), '_etag': f'"{self.reads}"', '_ts': 1790000000 + self.reads, '_rid': f'r{self.reads}'}
            for record in self.items.values()
            if not self.owner_field or owner is None or record.get(self.owner_field) == owner
        ]


def stored_agent(agent_id, name, **changes):
    return {
        'id': agent_id, 'name': name, 'display_name': name.title(), 'description': f'{name} reads readings.',
        'instructions': f'You are {name}.', 'agent_type': 'local', 'actions_to_load': ['p-openapi'],
        'tags': ['Field'], 'icon': {'kind': 'bootstrap', 'value': 'bi-stars'},
        'model_id': 'gpt-4o', 'model_endpoint_id': 'ep1', 'model_provider': 'aoai',
        'azure_openai_gpt_deployment': '', 'enable_agent_gpt_apim': False,
        'other_settings': {'assigned_knowledge': {'enabled': True, 'document_ids': ['d2', 'd1'], 'tags': ['b', 'a']}},
        **changes,
    }


def stored_action(action_id, action_type, **changes):
    return {
        'id': action_id, 'name': action_id, 'displayName': action_id.title(), 'description': 'Finds a record.',
        'type': action_type, 'endpoint': 'https://api.example.test/v1', 'auth': {'type': 'key', 'key': 'secret-name'},
        'metadata': {}, 'additionalFields': {}, 'is_enabled': True, **changes,
    }


class CatalogStorage:
    """An agent and an action of every kind and scope, for one person who is in one group."""

    def __init__(self, monkeypatch, settings):
        self.settings = settings
        self.agents = {
            'personal': CatalogContainer([
                stored_agent('pa1', 'personal-agent', user_id=USER),
                stored_agent('pa2', 'own-deployment-agent', user_id=USER, **NO_BINDING,
                             azure_openai_gpt_endpoint='https://own.example.test', azure_openai_gpt_deployment='own-model'),
                stored_agent('pa3', 'gateway-agent', user_id=USER, **NO_BINDING, enable_agent_gpt_apim=True,
                             azure_agent_apim_gpt_endpoint='https://gateway.example.test',
                             azure_agent_apim_gpt_deployment='gateway-model'),
            ], 'user_id'),
            'global': CatalogContainer([
                stored_agent('ga1', 'global-agent', is_global=True, is_enabled=True),
                stored_agent('ga2', 'global-foundry', is_global=True, is_enabled=True, agent_type='aifoundry'),
            ]),
            'group': CatalogContainer([stored_agent('gr1', 'group-agent', group_id=GROUP, is_group=True)], 'group_id'),
        }
        self.actions = {
            'personal': CatalogContainer([
                stored_action('p-openapi', 'openapi', user_id=USER),
                stored_action('p-sql', 'sql_query', user_id=USER),
                stored_action('p-mail', 'm365_email', user_id=USER),
            ], 'user_id'),
            'global': CatalogContainer([
                stored_action('g-openapi', 'openapi'), stored_action('g-graph', 'msgraph'),
                stored_action('g-calendar', 'm365_calendar'), stored_action('g-mail', 'm365_email'),
                stored_action('g-onedrive', 'm365_onedrive'), stored_action('g-sharepoint', 'm365_sharepoint'),
            ]),
            'group': CatalogContainer([stored_action('gr-openapi', 'openapi', group_id=GROUP)], 'group_id'),
        }
        groups = CatalogContainer([{
            'id': GROUP, 'name': 'Field team', 'owner': {'id': 'someone-else'}, 'admins': [], 'documentManagers': [],
            'users': [{'userId': USER, 'email': 'owner@example.test', 'displayName': 'Owner'}], 'model_endpoints': [],
        }])
        for kind, stores in (('agents', self.agents), ('actions', self.actions)):
            for scope, store in stores.items():
                for module in (f'functions_{scope}_{kind}', 'config'):
                    monkeypatch.setattr(
                        importlib.import_module(module), f'cosmos_{scope}_{kind}_container', store, raising=False,
                    )
        for module in ('functions_group', 'config'):
            monkeypatch.setattr(importlib.import_module(module), 'cosmos_groups_container', groups, raising=False)
        catalog = importlib.import_module('functions_agent_catalog')
        monkeypatch.setattr(catalog, 'ensure_migration_complete', lambda *args, **kwargs: None)
        monkeypatch.setattr(catalog, 'get_user_settings', lambda *args, **kwargs: {'settings': {}})
        for name in (
            'functions_settings', 'functions_governance', 'functions_agent_catalog', 'functions_m365_enterprise',
            'functions_personal_actions', 'functions_global_actions', 'functions_group_actions',
        ):
            module = importlib.import_module(name)
            if hasattr(module, 'get_settings'):
                monkeypatch.setattr(module, 'get_settings', lambda *args, **kwargs: deepcopy(self.settings))

    def read(self, *, roles=()):
        """Both catalogs, as a run's preparation reads them. Returns ``(agents, actions)``."""
        context = importlib.import_module('functions_orchestration_context')
        return (
            context.resolve_agent_catalog(USER, seeds={}, settings=deepcopy(self.settings)),
            context.resolve_action_catalog(USER, seeds={}, settings=deepcopy(self.settings), user_roles=list(roles)),
        )

    def stored(self, kind, name):
        """The stored record itself, for a test to change."""
        return next(
            doc for store in getattr(self, kind).values() for doc in store.items.values() if name in (doc['id'], doc['name'])
        )
