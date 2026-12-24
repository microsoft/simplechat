# monitoring_world.py
"""An in-memory SimpleChat for the workspace monitoring tests.

Version: 1.0.472
Implemented in: 1.0.472

The services, routes, scheduler entry, workflow runtime, durable worker and runner are the
production ones. Only storage, the search index and the model are stand-ins. Use ``build_world``
from a fixture, after ``install_offline_cosmos``.
"""

import copy
import importlib
import json
import re
import sys
import traceback
from datetime import datetime, timezone
from types import SimpleNamespace

from azure.cosmos.exceptions import CosmosResourceNotFoundError
from flask import Flask

from test_support.orchestration_revisions import AtomicMemoryContainer

NOW = 1_790_000_000
DAY = 86400
WEEKDAYS = {'kind': 'calendar', 'frequency': 'weekdays', 'time_of_day': '06:00', 'timezone': 'UTC'}
GROUP = {
    'id': 'gx', 'name': 'Vendor review', 'status': 'active',
    'owner': {'id': 'olga', 'displayName': 'Olga Owner', 'email': 'olga@example.test'},
    'admins': ['adam'], 'documentManagers': ['dora'],
    'users': [
        {'userId': 'olga', 'displayName': 'Olga Owner'}, {'userId': 'adam', 'displayName': 'Adam Admin'},
        {'userId': 'dora', 'displayName': 'Dora Documents'}, {'userId': 'uma', 'displayName': 'Uma User'},
    ],
}
SETTINGS = {
    'enable_group_workspaces': True, 'enable_workspace_follow_ups': True, 'allow_group_workflows': True,
    'enable_workspace_monitoring': True, 'enable_legal_hold': True,
}


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class Store(AtomicMemoryContainer):
    """Storage that reads the simple queries these features send, and refuses any other."""

    own_fields_only = False

    def _save(self, body):
        assert not self.own_fields_only or not any(key.startswith('_') for key in body), (
            'system fields must not be written back')
        return super()._save(body)

    def delete_item(self, item, partition_key, **_options):
        self.read_item(item, partition_key)
        del self.items[(partition_key, item)]

    def query_items(self, query, parameters=None, partition_key=None, **_options):
        values = {entry['name']: entry['value'] for entry in parameters or []}
        assert all(name in query for name in values), 'every parameter must be used'
        from functions_personal_workflows import WORKFLOW_PUBLIC_RUN_ITEMS_FILTER
        # The application applies this one again to each row it reads.
        select, _, rest = query.replace(WORKFLOW_PUBLIC_RUN_ITEMS_FILTER, '').partition(' FROM c')
        where, _, tail = rest.partition('ORDER BY')
        rows = [copy.deepcopy(row) for (partition, _), row in self.items.items() if partition_key in (None, partition)]
        for condition in filter(None, (part.strip() for part in where.replace('WHERE', '').split(' AND '))):
            rows = [row for row in rows if self._matches(row, condition, values)]
        if tail:
            field, direction = re.match(r'\s*c\.(\w+)\s+(ASC|DESC)', tail).groups()
            rows.sort(key=lambda row: row.get(field) or '', reverse=direction == 'DESC')
        page = re.search(r'OFFSET (\S+) LIMIT (\S+)', tail)
        if page:
            start, count = (values[part] if part.startswith('@') else int(part) for part in page.groups())
            rows = rows[start:start + count]
        if 'VALUE COUNT(1)' in select:
            return iter([len(rows)])
        field = re.search(r'VALUE c\.(\w+)', select)
        if field:
            return iter([row[field[1]] for row in rows])
        return iter(rows)

    @staticmethod
    def _matches(row, condition, values):
        due = re.fullmatch(r'c\.next_run_at <= @now_iso', condition)
        if due:
            return row['next_run_at'] <= values['@now_iso']
        if condition == 'ARRAY_CONTAINS(@trigger_types, c.trigger_type)':
            return row.get('trigger_type') in values['@trigger_types']
        if condition == 'IS_DEFINED(c.next_run_at)':
            return 'next_run_at' in row
        path, sign, wanted = re.fullmatch(r'c\.([\w.]+) (=|!=) (\S+)', condition).groups()
        value = row
        for name in path.split('.'):
            value = (value or {}).get(name)
        wanted = values[wanted] if wanted.startswith('@') else json.loads(wanted)
        return (value == wanted) is (sign == '=')


class Lease:
    """Drives the real run journal in this thread. The renewing lease has its own tests."""

    def __init__(self, store, owner_id):
        self.store, self.owner_id, self.token = store, owner_id, None

    def __enter__(self):
        self.token = self.store.claim(owner_id=self.owner_id)
        return self

    def check(self):
        return self.store.assert_owned(self.token)

    def __exit__(self, *_error):
        from functions_workflow_runtime_contract import WorkflowRuntimeConflict
        try:
            self.store.release(self.token)
        except WorkflowRuntimeConflict:
            pass  # A wait or an ending already released it.
        return False


class World:
    """A group with documents, follow-ups and a monitor. ``answers`` is what the model replies, in order."""

    def __init__(self):
        self.user, self.now = 'olga', NOW
        self.settings = copy.deepcopy(SETTINGS)
        self.groups = {'gx': copy.deepcopy(GROUP), 'gy': {**copy.deepcopy(GROUP), 'id': 'gy'}}
        self.records, self.follow_ups = Store('group_id'), Store('group_id')
        self.records.own_fields_only = self.follow_ups.own_fields_only = True
        self.workflows, self.runs, self.run_items = Store('group_id'), Store('group_id'), Store('run_id')
        self.documents, self.passages = {}, {}
        self.activity, self.notices, self.logs, self.token_logs = [], {}, [], []
        self.answers, self.requests, self.searches = [], [], []
        self.tokens, self.held, self.accepted = 1000, set(), set()

    # -- what the workspace holds ------------------------------------------------

    def add_document(self, identity, text, *, at=None, group='gx', **fields):
        at = self.now if at is None else at
        self.documents[identity] = {
            'id': identity, 'group_id': group, 'file_name': f'{identity}.pdf', 'version': 1,
            'revision_family_id': f'family-{identity}', 'is_current_version': True, 'percentage_complete': 100,
            'status': 'Processing complete', 'upload_date': stamp(at), '_ts': at, 'type': 'document_metadata', **fields,
        }
        self.passages[identity] = [text] if isinstance(text, str) else list(text)

    def add_follow_up(self, title, **fields):
        status, payload = self.call('POST', path='/follow-ups', title=title, **fields)
        assert status == 201, payload
        return payload['follow_up']

    # -- people ------------------------------------------------------------------

    def call(self, method, path='/monitoring', user='olga', group='gx', query=None, **body):
        self.user = user
        with self.client.session_transaction() as session:
            session['user'] = {'oid': user, 'name': user.title(), 'preferred_username': f'{user}@example.test'}
        response = self.client.open(
            f'/api/groups/{group}{path}', method=method, query_string=query,
            **({'json': body} if method != 'GET' else {}),
        )
        return response.status_code, response.get_json()

    def ok(self, *args, **kwargs):
        status, payload = self.call(*args, **kwargs)
        assert status in (200, 201, 202), (status, payload)
        return payload

    def set_up(self, *, turn_on=True, look_back_days=0, **fields):
        payload = self.ok('PUT', schedule=WEEKDAYS, **fields)
        if turn_on:
            payload = self.ok('POST', '/monitoring/turn-on', look_back_days=look_back_days)
        return payload

    # -- the scheduler and the worker ----------------------------------------------

    @property
    def workflow(self):
        from functions_workspace_monitoring_policy import monitor_workflow_id
        return self.workflows.items[('gx', monitor_workflow_id('gx'))]

    @property
    def monitor(self):
        return self.records.items[('gx', 'monitor')]

    @property
    def findings(self):
        return [row for row in self.records.items.values() if row['record_type'] == 'finding']

    def run(self, *answers, seconds=60):
        """One run by hand, carried out by the durable worker. Returns the run's record."""
        self.now += seconds
        self.answers.extend(answers)
        run_id = self.ok('POST', '/monitoring/run')['run']['id']
        return self.work(run_id)

    def work(self, run_id):
        import functions_workflow_runtime_worker as worker
        worker.continue_durable_workflow_run(self.workflow, run_id)
        return self.runs.items[('gx', run_id)]


def finding(relation, statement, *quotes, follow_up=None):
    """One finding as the model writes it. Each quote is ``(ref, text)``."""
    record = {'relation': relation, 'statement': statement, 'quotes': [{'ref': ref, 'text': text} for ref, text in quotes]}
    return {'follow_up': follow_up, **record} if follow_up else record


def reply(*findings):
    return json.dumps({'findings': list(findings)})


def build_world(monkeypatch):
    import config
    import functions_activity_logging as activity_logging
    import functions_authentication as authentication
    import functions_follow_ups as follow_ups
    import functions_group
    import functions_group_workflows as group_workflows
    import functions_legal_hold as legal_hold
    import functions_settings
    import functions_workflow_document_selection as selection
    import functions_workflow_loop_inputs as loop_inputs
    import functions_workflow_runner as runner
    import functions_workflow_runtime_worker as worker
    import functions_workspace_agreement as agreement
    import functions_workspace_monitoring as monitoring
    import functions_workspace_monitoring_run as monitor_run

    world = World()

    class Groups:
        def read_item(self, item, partition_key, **_options):
            if item not in world.groups:
                raise CosmosResourceNotFoundError(status_code=404, message='missing')
            return AtomicMemoryContainer('id')._response(world.groups[item])

    class Activity:
        def create_item(self, body):
            world.activity.append(copy.deepcopy(body))
            return body

    storage = {
        'cosmos_groups_container': Groups(), 'cosmos_group_follow_ups_container': world.follow_ups,
        'cosmos_group_monitoring_records_container': world.records,
        'cosmos_group_workflows_container': world.workflows, 'cosmos_group_workflow_runs_container': world.runs,
        'cosmos_group_workflow_run_items_container': world.run_items, 'cosmos_activity_logs_container': Activity(),
    }
    modules = (config, functions_group, group_workflows, activity_logging)
    for name, container in storage.items():
        for module in modules:
            if hasattr(module, name):
                monkeypatch.setattr(module, name, container)

    def get_settings(*_args, **_kwargs):
        return world.settings

    # Every module that already loaded it reads this world's settings.
    real = functions_settings.get_settings
    for module in list(sys.modules.values()):
        if getattr(module, 'get_settings', None) is real:
            monkeypatch.setattr(module, 'get_settings', get_settings)
    monkeypatch.setattr(agreement, 'has_accepted', lambda _group, user_id, _agreement: user_id in world.accepted)
    monkeypatch.setattr(legal_hold, 'list_held_group_ids', lambda: world.held)
    for module in (follow_ups, monitoring):
        monkeypatch.setattr(module, 'log_event', lambda *args, **kwargs: world.logs.append((args, kwargs)))

    def log_failure(*args, **kwargs):
        world.logs.append((args, kwargs))
        traceback.print_exc()  # The person gets a fixed sentence, so a failing test needs the cause.

    def notify(**fields):
        world.notices.setdefault((fields['user_id'], fields['idempotency_key']), fields)

    monkeypatch.setattr(monitoring, 'create_notification', notify)
    monkeypatch.setattr(selection.time, 'time', lambda: world.now)
    monkeypatch.setattr(monitor_run, 'time', SimpleNamespace(time=lambda: world.clock()))
    world.clock = lambda: datetime.now(timezone.utc).timestamp()

    # The document catalog: the real selection rules over this world's documents.
    def iter_documents(_workflow, iterable, *, match_filters=None, check=None, capture_metadata=None, max_items, **bounds):
        rows = [row for row in world.documents.values() if row['is_current_version']]
        if iterable['kind'] == 'documents':
            wanted = [entry['document_id'] for entry in iterable['documents']]
            rows = [world.documents[identity] for identity in wanted]
        elif bounds.get('uploaded_after'):
            rows = [row for row in rows if row['upload_date'][:19] >= bounds['uploaded_after']]
        rows = sorted(rows, key=lambda row: (row['upload_date'], row['id'])) if iterable['kind'] != 'documents' else rows
        for row in rows:
            if check:
                check()
            if match_filters is None or match_filters(copy.deepcopy(row), {}):
                yield {'document': {'document_id': row['id'], 'scope_type': 'group', 'scope_id': 'gx'}}
        capture_metadata.update(complete=True, count_exact=True)

    def passage(identity, index, text):
        row = world.documents[identity]
        return {
            'document_id': identity, 'group_id': row['group_id'], 'chunk_id': index, 'chunk_text': text, 'file_name': row['file_name'],
            'version': row['version'], 'page_number': index + 1, 'upload_date': row['upload_date'],
        }

    def search(text, user_id, document_ids=None, top_n=12, doc_scope='all', active_group_ids=None):
        world.searches.append({
            'text': text, 'user_id': user_id, 'document_ids': document_ids, 'top_n': top_n,
            'doc_scope': doc_scope, 'group_ids': active_group_ids,
        })
        if world.search_fails:
            return None
        words = {word.lower() for word in re.findall(r'\w{4,}', text)}
        found = [
            passage(identity, index, content)
            for identity, contents in world.passages.items() if document_ids is None or identity in document_ids
            for index, content in enumerate(contents)
            if words & {word.lower() for word in re.findall(r'\w{4,}', content)}
        ]
        return found[:top_n]

    world.search_fails = False

    def complete(_create, request, response_format=None, capabilities=None):
        world.requests.append({**request, 'response_format': response_format})
        answer = world.answers.pop(0) if world.answers else reply()
        if isinstance(answer, BaseException):
            raise answer
        if callable(answer):
            answer = answer(request)
        usage = SimpleNamespace(prompt_tokens=world.tokens, completion_tokens=0, total_tokens=world.tokens)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=answer))], usage=usage if world.tokens else None)

    model = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=None)))
    monkeypatch.setattr(loop_inputs, 'iter_workflow_loop_documents', iter_documents)
    monkeypatch.setattr(runner, 'hybrid_search', search)
    monkeypatch.setattr(runner, 'create_completion_with_response_format', complete)
    monkeypatch.setattr(runner, '_resolve_model_workflow_client', lambda _workflow, _settings: (model, 'gpt-test', 'aoai'))
    monkeypatch.setattr(runner, 'log_token_usage', lambda **fields: world.token_logs.append(fields))
    monkeypatch.setattr(runner, 'get_document_record', lambda _user, identity, group_id: copy.deepcopy(world.documents.get(identity)))
    monkeypatch.setattr(runner, 'get_ordered_document_chunks', lambda identity, _user, group_id: [
        passage(identity, index, text) for index, text in enumerate(world.passages[identity])
    ])
    monkeypatch.setattr(worker, 'WorkflowRuntimeLease', Lease)

    for name in ('login_required', 'user_required'):
        monkeypatch.setattr(authentication, name, lambda function: function)
    monkeypatch.setattr(authentication, 'get_current_user_id', lambda: world.user)
    world.app = Flask(__name__)
    world.app.secret_key = 'monitoring-test'
    for name in ('route_backend_follow_ups', 'route_backend_workspace_monitoring'):
        monkeypatch.delitem(sys.modules, name, raising=False)
        routes = importlib.import_module(name)
        monkeypatch.setattr(routes, 'get_settings', get_settings)
        monkeypatch.setattr(routes, 'log_event', log_failure)
        getattr(routes, f'register_{name}')(world.app)
    world.client = world.app.test_client()
    return world


def forget_routes():
    """The route modules were loaded with this world's stand-ins, so no later test may reuse them."""
    for name in ('route_backend_follow_ups', 'route_backend_workspace_monitoring'):
        sys.modules.pop(name, None)
