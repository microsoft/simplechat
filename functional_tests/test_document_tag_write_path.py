#!/usr/bin/env python3
# test_document_tag_write_path.py
"""
Functional tests for the one way tags are saved on documents, and for File Sync keeping other tags.
Version: 1.0.492
Implemented in: 1.0.492

This test ensures that a tag change that loses to another write is applied to the newer copy, in
personal, group and public workspaces; that File Sync removes only tags it is recorded as having added
and never puts back a tag a person removed; and that search is asked for every tag change.
"""

import ast
import copy
import logging
import os
import sys
import types
from functools import lru_cache
from pathlib import Path

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(str(Path(__file__).resolve().parents[1] / 'application' / 'single_app'))

from functions_document_tag_sources import (  # noqa: E402
    TAG_SOURCES_FIELD, add_tags, carried_tag_sources, file_sync_tags, remove_tags, rename_tag, set_tags,
)
from test_document_search_metadata_sync import DOCUMENTS_PATH, Harness  # noqa: E402

APP = DOCUMENTS_PATH.parent
SCOPES = {
    'personal': {},
    'group': {'group_id': 'group-1'},
    'public': {'public_workspace_id': 'public-1'},
}


@lru_cache(maxsize=None)
def functions_from(path, names):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in nodes} == set(names)
    return compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec')


class Workspace:
    """One document in a workspace, the real save code, and File Sync's real tag code."""

    def __init__(self, scope, tags=(), **fields):
        self.scope, self.ids = scope, SCOPES[scope]
        self.harness = harness = Harness()
        if scope == 'personal':
            harness.add_personal_document('doc', tags=list(tags), **fields)
            self.container, self.search = harness.user_documents, harness.user_search
        elif scope == 'group':
            harness.add_group_document('doc', tags=list(tags), **fields)
            self.container, self.search = harness.group_documents, harness.group_search
        else:
            self.container, self.search = harness.public_documents, harness.public_search
            self.container.documents['doc'] = {
                'id': 'doc', 'public_workspace_id': 'public-1', 'user_id': 'editor-1', 'tags': list(tags),
                'version': 1, 'status': 'Processing Complete', 'percentage_complete': 100, '_etag': 'first', **fields,
            }
            self.search.add_chunk({'id': 'doc_001', 'document_id': 'doc', 'public_workspace_id': 'public-1', 'document_tags': []})
        self.user = 'owner-1' if scope == 'personal' else 'editor-1'
        self.defined = []
        self.before_save = None
        harness.namespace['_normalize_document_enhanced_citations'] = lambda document: document
        exec(functions_from(DOCUMENTS_PATH, frozenset({'get_document_metadata'})), harness.namespace)

        def update_document(**kwargs):
            interrupt, self.before_save = self.before_save, None
            if interrupt:
                interrupt()
            return harness['update_document'](**kwargs)

        documents = types.ModuleType('functions_documents')
        documents.DOCUMENT_SEARCH_SYNC_STATUS_NOT_REQUIRED = 'not_required'
        documents.get_document_metadata = harness['get_document_metadata']
        documents.get_or_create_tag_definition = lambda user_id, tag, **scope: self.defined.append((tag, scope['workspace_type']))
        documents.update_document = update_document
        original = sys.modules.get('functions_documents')
        sys.modules['functions_documents'] = documents
        try:
            self.tagging = types.ModuleType('functions_document_tagging')
            exec(compile((APP / 'functions_document_tagging.py').read_text(encoding='utf-8'), 'tagging', 'exec'), self.tagging.__dict__)
        finally:
            if original is None:
                del sys.modules['functions_documents']
            else:
                sys.modules['functions_documents'] = original

        self.logged = []
        self.sync_module = {
            'Any': object, 'Dict': dict, 'List': list, 'Optional': types.SimpleNamespace(), 'Tuple': tuple,
            'FILE_SYNC_SCOPE_GROUP': 'group', 'FILE_SYNC_SCOPE_PUBLIC': 'public', 'logging': logging,
            '_source_scope_id': lambda source: source['scope_id'],
            '_safe_tag_from_text': lambda text: text.lower().replace(' ', '-'),
            'validate_tags': lambda tags: (True, None, list(dict.fromkeys(tags))),
            'file_sync_tags': file_sync_tags, 'save_document_tags': self.tagging.save_document_tags,
            'log_event': lambda message, **kwargs: self.logged.append((message, kwargs)),
        }
        tree = ast.parse((APP / 'functions_file_sync.py').read_text(encoding='utf-8'))
        names = {'_derive_tags_for_remote_file', '_document_context_for_source', '_apply_sync_tags_to_existing_document'}
        nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
        for node in nodes:  # Annotations name typing objects these tests don't need.
            node.returns = None
            for argument in node.args.args:
                argument.annotation = None
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'file_sync', 'exec'), self.sync_module)

    @property
    def document(self):
        return self.container.documents['doc']

    @property
    def tags(self):
        return self.document['tags']

    def person(self, change):
        return self.tagging.save_document_tags(change, document_id='doc', user_id=self.user, **self.ids)

    def sync(self, tags, source_id='source-1'):
        source = {
            'id': source_id, 'scope_type': self.scope, 'user_id': self.user,
            'scope_id': next(iter(self.ids.values()), self.user),
            'filters': {'fixed_tags': list(tags), 'folder_tag_mode': 'none'},
        }
        changed = self.sync_module['_apply_sync_tags_to_existing_document'](source, {'document_id': 'doc'}, {'relative_path': 'a.pdf'})
        assert not self.logged, self.logged
        return changed

    def run_search_sync(self):
        assert self.harness.sync_records()
        self.harness['run_document_search_metadata_sync'](f'document_search_metadata_sync:{self.scope}:doc')
        return [chunk['document_tags'] for chunk in self.search.chunks.values()]


@pytest.fixture(params=list(SCOPES))
def scope(request):
    return request.param


# --- Two writers at once ------------------------------------------------------------------------

def test_two_people_tagging_at_once_both_keep_their_tag(scope):
    workspace = Workspace(scope, ['kept'])
    workspace.before_save = lambda: workspace.person(add_tags(['second'], user_id='other'))
    saved = workspace.person(add_tags(['first'], user_id=workspace.user))
    assert workspace.tags == ['kept', 'second', 'first'] == saved['tags']


def test_a_write_that_lands_after_the_check_is_not_overwritten(scope):
    """The other write lands between the last read and the save, so only Cosmos can refuse it."""
    workspace = Workspace(scope, ['kept'])
    replace, raced = workspace.container.replace_item, []

    def replace_item(item, body, **kwargs):
        if not raced:
            raced.append(True)
            newer = {**workspace.document, 'tags': ['kept', 'second'], '_etag': 'newer'}
            workspace.container.documents['doc'] = newer
        return replace(item, body, **kwargs)

    workspace.container.replace_item = replace_item
    workspace.person(add_tags(['first'], user_id=workspace.user))
    assert raced and workspace.tags == ['kept', 'second', 'first']


def test_a_person_and_file_sync_at_once_both_keep_their_tag(scope):
    workspace = Workspace(scope, ['kept'], file_sync={'source_id': 'source-1'})
    workspace.before_save = lambda: workspace.person(add_tags(['mine'], user_id=workspace.user))
    assert workspace.sync(['synced']) is True
    assert workspace.tags == ['kept', 'mine', 'synced']


@pytest.mark.parametrize('scope', ['personal', 'public'])
def test_a_processing_update_keeps_a_tag_added_meanwhile(scope):
    """Processing saves its progress over the whole document without a check in these two workspaces."""
    workspace = Workspace(scope, ['kept'])
    read, tagged = workspace.container.query_items, []

    def query_items(**kwargs):
        rows = read(**kwargs)
        if not tagged:
            tagged.append(True)
            workspace.person(add_tags(['mine'], user_id=workspace.user))
        return rows

    workspace.container.query_items = query_items
    workspace.harness['update_document'](document_id='doc', user_id=workspace.user, status='Processing page 2', **workspace.ids)
    assert workspace.tags == ['kept', 'mine'] and workspace.document['status'] == 'Processing page 2'


def test_saving_a_whole_list_keeps_a_tag_added_meanwhile(scope):
    workspace = Workspace(scope, ['a', 'b'])
    workspace.before_save = lambda: workspace.person(add_tags(['meanwhile'], user_id='other'))
    workspace.person(set_tags(['b', 'c'], user_id=workspace.user))
    assert workspace.tags == ['b', 'meanwhile', 'c']


def test_a_document_that_keeps_changing_is_refused_and_not_overwritten(scope):
    workspace = Workspace(scope, ['kept'])

    def change_again():
        workspace.container._store({**workspace.document, 'title': workspace.document.get('title', '') + '.'})
        workspace.before_save = change_again

    workspace.before_save = change_again
    with pytest.raises(Exception) as refused:
        workspace.person(add_tags(['first'], user_id=workspace.user))
    assert getattr(refused.value, 'status_code', None) in (409, 412)
    assert workspace.tags == ['kept']


# --- Person changes -----------------------------------------------------------------------------

def test_adding_a_tag_again_writes_nothing_and_keeps_the_order(scope):
    workspace = Workspace(scope, ['b', 'a'])
    workspace.person(add_tags(['c'], user_id=workspace.user))
    writes = len(workspace.container.writes)
    again = workspace.person(add_tags(['c', 'a'], user_id=workspace.user))
    assert workspace.tags == ['b', 'a', 'c'] and again['changed'] is False
    assert len(workspace.container.writes) == writes


def test_rename_and_remove_keep_the_other_tags(scope):
    workspace = Workspace(scope, ['a', 'old', 'z'])
    workspace.person(rename_tag('old', 'new', user_id=workspace.user))
    assert workspace.tags == ['a', 'new', 'z']
    workspace.person(remove_tags(['a'], user_id=workspace.user))
    assert workspace.tags == ['new', 'z']


def test_a_missing_document_is_reported(scope):
    workspace = Workspace(scope)
    assert workspace.tagging.save_document_tags(
        add_tags(['a'], user_id='u'), document_id='missing', user_id='u', **workspace.ids) is None


# --- File Sync ----------------------------------------------------------------------------------

def test_the_first_sync_after_the_upgrade_adds_and_removes_nothing(scope):
    """No tag has a record yet, so every one of them may be somebody's."""
    workspace = Workspace(scope, ['by-a-person', 'by-the-old-sync', 'invoices'], file_sync={'source_id': 'source-1'})
    assert workspace.sync(['invoices', 'finance']) is True
    assert workspace.tags == ['by-a-person', 'by-the-old-sync', 'invoices', 'finance']
    # A later change of the source removes only what File Sync is known to have added.
    workspace.sync(['archive'])
    assert workspace.tags == ['by-a-person', 'by-the-old-sync', 'invoices', 'archive']


def test_a_document_that_is_already_right_is_not_written(scope):
    """A write would make every synced document look updated to workflows that read by change date."""
    workspace = Workspace(scope, ['finance', 'by-a-person'], file_sync={'source_id': 'source-1'})
    assert workspace.sync(['finance']) is False
    assert workspace.container.writes == [] and workspace.defined == []


def test_a_tag_a_person_removed_is_not_put_back(scope):
    workspace = Workspace(scope, file_sync={'source_id': 'source-1'})
    workspace.sync(['finance', 'invoices'])
    workspace.person(remove_tags(['finance'], user_id=workspace.user))
    writes = len(workspace.container.writes)
    assert workspace.sync(['finance', 'invoices']) is False
    assert workspace.tags == ['invoices'] and len(workspace.container.writes) == writes
    workspace.person(add_tags(['finance'], user_id=workspace.user))
    assert workspace.sync(['invoices']) is False
    assert workspace.tags == ['invoices', 'finance']


def test_an_unrecorded_tag_a_person_removes_is_not_put_back(scope):
    workspace = Workspace(scope, ['finance'], file_sync={'source_id': 'source-1'})
    workspace.person(set_tags([], user_id=workspace.user))
    assert workspace.sync(['finance']) is False and workspace.tags == []


def test_a_renamed_sync_tag_keeps_its_new_name(scope):
    workspace = Workspace(scope, file_sync={'source_id': 'source-1'})
    workspace.sync(['finance'])
    workspace.person(rename_tag('finance', 'accounting', user_id=workspace.user))
    workspace.sync(['finance'])
    assert workspace.tags == ['accounting']


def test_a_changed_source_tag_replaces_only_its_own(scope):
    workspace = Workspace(scope, ['by-a-person'], file_sync={'source_id': 'source-1'})
    workspace.sync(['2025'])
    workspace.person(add_tags(['later'], user_id=workspace.user))
    assert workspace.sync(['2026']) is True
    assert workspace.tags == ['by-a-person', 'later', '2026']


@pytest.mark.parametrize('person_first', [True, False])
def test_a_tag_that_a_person_and_file_sync_both_added_stays(scope, person_first):
    workspace = Workspace(scope, file_sync={'source_id': 'source-1'})
    steps = [
        lambda: workspace.person(add_tags(['finance'], user_id=workspace.user)),
        lambda: workspace.sync(['finance']),
    ]
    for step in steps if person_first else reversed(steps):
        step()
    workspace.sync([])
    assert workspace.tags == ['finance']


def test_saving_the_edit_form_does_not_claim_the_sync_tags(scope):
    """The form sends every tag back, which says nothing about who wants them."""
    workspace = Workspace(scope, file_sync={'source_id': 'source-1'})
    workspace.sync(['2025'])
    workspace.person(set_tags(['2025', 'mine'], user_id=workspace.user))
    workspace.sync(['2026'])
    assert workspace.tags == ['mine', '2026']


def test_a_tag_two_sources_give_stays_until_neither_does(scope):
    workspace = Workspace(scope, file_sync={'source_id': 'source-1'})
    workspace.sync(['finance'], 'source-1')
    workspace.sync(['finance'], 'source-2')
    workspace.sync([], 'source-1')
    assert workspace.tags == ['finance']
    workspace.sync([], 'source-2')
    assert workspace.tags == []


def test_file_sync_defines_only_the_tags_it_adds(scope):
    workspace = Workspace(scope, ['kept'], file_sync={'source_id': 'source-1'})
    workspace.sync(['finance'])
    workspace.sync(['finance'])
    assert workspace.defined == [('finance', scope)]


def test_a_new_version_of_a_synced_file_keeps_other_tags():
    """The new version starts as a copy of the last one's tags and record. File Sync then merges its own."""
    previous = {'tags': ['mine', '2025'], 'tag_sources': {
        'tags': {'2025': {'file_sync': ['source-1']}}, 'removed': {'finance': {'user_id': 'u', 'at': 'then'}}}}
    version = {'tags': list(previous['tags']), TAG_SOURCES_FIELD: carried_tag_sources(previous)}
    changes = file_sync_tags('source-1', ['2026', 'finance'])(version)
    assert changes['tags'] == ['mine', '2026']
    assert changes[TAG_SOURCES_FIELD]['removed'] == previous['tag_sources']['removed']


def test_a_new_version_carries_the_record():
    source = DOCUMENTS_PATH.read_text(encoding='utf-8')
    namespace = {'ensure_list': lambda value: value or [], 'TAG_SOURCES_FIELD': TAG_SOURCES_FIELD, 'carried_tag_sources': carried_tag_sources}
    exec(functions_from(DOCUMENTS_PATH, frozenset({'_build_carried_forward_metadata'})), namespace)
    record = {'removed': {'a': {'user_id': 'u', 'at': 'then'}}}
    assert namespace['_build_carried_forward_metadata']({'tag_sources': record})[TAG_SOURCES_FIELD] == record
    assert 'document_metadata[TAG_SOURCES_FIELD] = carried_forward[TAG_SOURCES_FIELD]' in source


# --- Search -------------------------------------------------------------------------------------

def test_search_gets_every_tag_change(scope):
    workspace = Workspace(scope, file_sync={'source_id': 'source-1'})
    expected = [
        (lambda: workspace.person(add_tags(['a', 'b'], user_id=workspace.user)), ['a', 'b']),
        (lambda: workspace.sync(['2025']), ['a', 'b', '2025']),
        (lambda: workspace.person(remove_tags(['a'], user_id=workspace.user)), ['b', '2025']),
        (lambda: workspace.person(rename_tag('b', 'c', user_id=workspace.user)), ['c', '2025']),
        (lambda: workspace.sync(['2026']), ['c', '2026']),
        (lambda: workspace.person(set_tags(['only'], user_id=workspace.user)), ['only']),
    ]
    for change, tags in expected:
        change()
        assert workspace.tags == tags
        chunks = workspace.run_search_sync()
        assert chunks and all(chunk == tags for chunk in chunks)


def test_search_gets_both_tags_when_two_writes_meet(scope):
    workspace = Workspace(scope)
    workspace.before_save = lambda: workspace.person(add_tags(['second'], user_id='other'))
    workspace.person(add_tags(['first'], user_id=workspace.user))
    assert all(chunk == ['second', 'first'] for chunk in workspace.run_search_sync())


# --- The record stays on the server -------------------------------------------------------------

def test_the_record_is_never_sent_to_a_browser():
    source = (APP / 'content_screening' / 'access.py').read_text(encoding='utf-8')
    assert '"tag_sources",' in source.split('GENERATED_ARTIFACT_REQUEST_FIELDS')[0]


def test_no_route_writes_tags_past_the_shared_path():
    for name in ('route_backend_documents', 'route_backend_group_documents', 'route_backend_public_documents',
                 'functions_group_document_management', 'functions_public_document_management', 'functions_file_sync'):
        for call in ast.walk(ast.parse((APP / f'{name}.py').read_text(encoding='utf-8'))):
            if isinstance(call, ast.Call) and getattr(call.func, 'id', '') == 'update_document':
                assert 'tags' not in {keyword.arg for keyword in call.keywords}, f'{name}:{call.lineno}'


def test_changes_do_not_alter_the_document_they_read():
    document = {'tags': ['a'], 'file_sync': {}, 'tag_sources': {'tags': {'a': {'file_sync': ['s']}}}}
    before = copy.deepcopy(document)
    for change in (add_tags(['a', 'b'], user_id='u'), remove_tags(['a'], user_id='u'), rename_tag('a', 'b', user_id='u'),
                   set_tags(['c'], user_id='u'), file_sync_tags('s', []), file_sync_tags('t', ['a'])):
        assert change(document)
        assert document == before


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
