# functions_workspace_archive.py
"""Copy everything a group workspace holds into one archive package.

The package holds the group's documents with every version, its prompts, its agent memory,
its follow-ups, its monitoring findings, and every conversation that used its documents.
``functions_workspace_archive_package`` defines the format. ``functions_data_management`` runs the
work as a durable job and calls ``run_workspace_archive`` with the destination and a checkpoint; this
module never imports it.

The work is one saved item per document version and per conversation, so a restart carries on
from the last finished item. Each item ends as written, absent, a gap, or failed:

- absent: the source says there is nothing to copy, such as a file that was not kept at upload.
- gap: the source says there is something to copy, and it is missing or belongs to something else.
- failed: an error that a retry may fix.

A package with a failed item is never sealed, so it never looks finished. Records are read directly
from their containers: the functions that serve a page drop deleted messages, stop at a page limit,
or answer an error with an empty list, and a record must not lose anything that way.

``config`` is loaded inside functions, as in ``functions_workspace_conversation_usage``.
"""

import hashlib
import logging
import time
from collections import Counter
from datetime import datetime, timezone
from itertools import chain

from azure.core.exceptions import ResourceNotFoundError
from azure.cosmos.exceptions import CosmosResourceExistsError, CosmosResourceNotFoundError
from azure.storage.blob import ContentSettings

from content_screening.contracts import SCREENING_FIELD
from cosmos_document_utils import normalize_cosmos_document
from functions_activity_logging import log_workspace_archive_event
from functions_appinsights import log_event
from functions_case_records import (
    KIND_CONVERSATION as RECORDED_CONVERSATION, KIND_MESSAGE, KIND_THOUGHT, iter_case_record, read_case_record,
    record_is_complete,
)
from functions_document_status import is_document_being_processed
from functions_document_version_receipt import VERSION_RECEIPT_FIELD
from functions_follow_ups_policy import RECORD_FOLLOW_UP, RECORD_NOTE
from functions_group import find_group_by_id
from functions_m365_data_lifecycle import strip_m365_runtime_references
from functions_settings import get_settings
from functions_workspace_archive_package import (
    MANIFEST_PATH, MAX_REPORTED_PROBLEMS, OUTCOME_ABSENT, OUTCOME_FAILED, OUTCOME_GAP, OUTCOME_WRITTEN,
    SEALABLE_OUTCOMES, SEAL_PATH, WORKSPACE_ARCHIVE_OPERATION, build_manifest, count_outcomes, file_entry, hash_chunks,
    json_bytes, json_line, safe_segment, seal_line, stored_file_name, verify_package,
)
from functions_workspace_monitoring_policy import (
    RECORD_FINDING, RECORD_MONITOR, RECORD_OUTSIDE_CHECK, RECORD_OUTSIDE_SEARCH, RECORD_SEEN_RESULT,
    SOURCE_WEB,
)
from functions_workspace_archive_state import workspace_archive_enabled
from functions_workspace_conversation_usage import (
    USAGE_KIND_WORKFLOW_RUN, USAGE_STATE_ACTIVE, USAGE_STATE_DELETED,
    USAGE_STATE_RETENTION_DELETED, usage_item_id, usage_scope_key,
)
from functions_workspace_conversation_usage_backfill import get_usage_backfill_status
from public_errors import PublicError, PublicLookupError, PublicPermissionError, PublicValueError


WORKSPACE_ARCHIVE_CONTAINER_NAME = 'simplechat-workspace-archives'
ARCHIVE_ITEM_TYPE = 'workspace_archive_item'
ARCHIVE_REASON_MAX_LENGTH = 1000
ARCHIVE_CASE_NUMBER_MAX_LENGTH = 100
ARCHIVE_LIST_LIMIT = 100

KIND_WORKSPACE = 'workspace'
KIND_PROMPTS = 'prompts'
KIND_AGENT_MEMORY = 'agent_memory'
KIND_FOLLOW_UPS = 'follow_ups'
KIND_MONITORING = 'monitoring'
KIND_DOCUMENT = 'documents'
KIND_CONVERSATION = 'conversations'
ITEM_KINDS = (
    KIND_WORKSPACE, KIND_PROMPTS, KIND_AGENT_MEMORY, KIND_FOLLOW_UPS, KIND_MONITORING, KIND_DOCUMENT, KIND_CONVERSATION,
)

# Named in every manifest, so a reader is never left to guess what the package leaves out.
NOT_INCLUDED = (
    'activity_log', 'agent_and_action_configuration', 'approvals', 'chat_attachment_files', 'conversation_access_records',
    'documents_shared_from_other_groups', 'extracted_text', 'membership_history',
    'readable_transcripts', 'related_cases', 'workflow_definitions', 'workflow_run_steps',
    'workspace_agreement_acceptances',
)
NOTE_GROUP_WAS_READ_ONLY = 'group_was_read_only_while_building'
NOTE_LATER_MESSAGES_LEFT_OUT = 'messages_after_the_approval_were_left_out'
NOTE_CHAT_STAYED_OPEN = 'group_documents_could_be_used_in_chat_while_building'
NOTE_PAST_CONVERSATIONS_FAILED = 'some_past_conversations_could_not_be_read'

PHASE_PLAN = 'plan'
PHASE_ITEMS = 'items'
PHASE_MANIFEST = 'manifest'
PHASE_VERIFY = 'verify'
PHASE_DONE = 'done'

HEARTBEAT_SECONDS = 15
# The source or the destination is down. Going on would only mark every other item as failed.
MAX_FAILURES_IN_A_ROW = 10

# An allow-list. A group also holds model endpoints, whose settings can include credentials.
GROUP_FIELDS = (
    'id', 'name', 'description', 'status', 'statusHistory', 'lifecycle', 'retention_policy',
    'disable_file_downloads', 'createdDate', 'modifiedDate', 'workspace_type',
    'case_details', 'workspace_agreement',
)
MEMBER_FIELDS = ('owner', 'admins', 'documentManagers', 'users', 'pendingUsers')
# The archive changes these itself, and nobody else can until it is finished.
GROUP_FIELDS_OF_THE_ARCHIVE = ('status', 'statusHistory', 'lifecycle', 'modifiedDate')
# Derived from the fact's text, and large.
FACT_FIELDS_LEFT_OUT = ('value_embedding',)

# Every place a conversation can be, as (folder, conversation container, message container). One
# conversation can be in several: a deleted message is copied to the archive while its
# conversation goes on, and Orchestrate keeps a record under its shared conversation's id.
CONVERSATION_STORES = (
    ('conversations', 'cosmos_conversations_container', 'cosmos_messages_container'),
    ('collaboration', 'cosmos_collaboration_conversations_container', 'cosmos_collaboration_messages_container'),
    ('group', 'cosmos_group_conversations_container', 'cosmos_group_messages_container'),
    ('archived', 'cosmos_archived_conversations_container', 'cosmos_archived_messages_container'),
)
# (file name, container attribute, fields left out), read by conversation id across partitions.
CONVERSATION_RECORDS = (
    ('thoughts.jsonl', 'cosmos_thoughts_container', ()),
    ('archived_thoughts.jsonl', 'cosmos_archived_thoughts_container', ()),
    ('agent_facts.jsonl', 'cosmos_agent_facts_container', FACT_FIELDS_LEFT_OUT),
)
SOURCE_CONVERSATION_FIELDS = ('source_conversation_id', 'legacy_source_conversation_id')
WORKFLOW_RUN_CONTAINERS = ('cosmos_personal_workflow_runs_container', 'cosmos_group_workflow_runs_container')
# On a file that screening published: the hash of the bytes it published, which a review can have changed.
SCREENED_CONTENT_HASH = 'screening_content_hash'


class WorkspaceArchiveConflictError(PublicError):
    """The group already has a package being built."""


class WorkspaceArchiveIncompleteError(Exception):
    """The package could not be finished. It is not sealed, and a retry carries on from here."""


def _text(value):
    return str(value or '').strip()


def _now():
    return datetime.now(timezone.utc).isoformat()


def _moment(value):
    """A saved time as an aware datetime, or ``None``. Records without a time zone are in UTC."""
    try:
        moment = datetime.fromisoformat(_text(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _is_later(record, names, plan):
    """Whether a record was made after the approval. One without a date counts as earlier."""
    made = next(filter(None, (_moment(record.get(name)) for name in names)), None)
    return made is not None and made > _moment(plan['content_until'])


def _state_of(records):
    """A value that changes when any of these stored records is changed, added or removed."""
    return hash_chunks([json_bytes(sorted([record['id'], record.get('_etag')] for record in records))])[0]


def group_state_of(group):
    """A value that changes when the group's details, rules or members are changed.

    Some of them can still be changed while the group is archived, and the job may wait in the queue
    after the approval, so this is how the package knows that its copy is what was approved.
    """
    return hash_chunks([json_bytes({
        name: group[name] for name in GROUP_FIELDS + MEMBER_FIELDS
        if name in group and name not in GROUP_FIELDS_OF_THE_ARCHIVE
    })])[0]


def _container(name):
    import config
    return getattr(config, name)


# ---------------------------------------------------------------------------
# Starting and reading a package
# ---------------------------------------------------------------------------

def _archive_jobs(where, parameters, limit):
    return list(_container('cosmos_data_management_jobs_container').query_items(
        query=f'SELECT * FROM c WHERE c.operation = @operation AND {where} ORDER BY c.created_at DESC OFFSET 0 LIMIT @limit',
        parameters=[
            {'name': '@operation', 'value': WORKSPACE_ARCHIVE_OPERATION}, *parameters,
            {'name': '@limit', 'value': limit},
        ],
        enable_cross_partition_query=True,
    ))


def plan_workspace_archive(group_id, *, user_id, user_email, user_name, reason, case_number=''):
    """Return the plan of a new package, or refuse when one can't be built for this group."""
    if not workspace_archive_enabled(get_settings()):
        raise PublicPermissionError('Workspace archive is not turned on.')
    reason, case_number = _text(reason), _text(case_number)
    if not reason:
        raise PublicValueError('Enter a reason for the archive.')
    if len(reason) > ARCHIVE_REASON_MAX_LENGTH or len(case_number) > ARCHIVE_CASE_NUMBER_MAX_LENGTH:
        raise PublicValueError('The reason or case number is too long.')
    group = find_group_by_id(group_id)
    if not group:
        raise PublicLookupError('Group not found.')
    # Until past conversations have been read once, the list of conversations is known to be short.
    past = get_usage_backfill_status()
    if not past.get('full_completed_at'):
        raise WorkspaceArchiveConflictError(
            'Past conversations are still being read. Start the archive when that has finished.'
        )
    if _archive_jobs(
        'c.archive_plan.group_id = @group_id AND ARRAY_CONTAINS(@unfinished, c.status)',
        [{'name': '@group_id', 'value': group_id}, {'name': '@unfinished', 'value': ['queued', 'running']}], 1,
    ):
        raise WorkspaceArchiveConflictError('An archive of this group is already being built.')
    return {
        'group_id': group_id, 'group_name': _text(group.get('name')),
        'reason': reason, 'case_number': case_number, 'requested_at': _now(),
        'requested_by': {'user_id': user_id, 'email': _text(user_email), 'display_name': _text(user_name)},
        'past_conversations': {
            'read_at': past['full_completed_at'],
            'failed': sum(int(counts.get('failed') or 0) for counts in (past.get('counts') or {}).values()),
        },
    }


def archive_job_is_ready(job):
    """Whether the package was sealed, read back and matched. Only then can a person rely on it."""
    state = job.get('archive_state') or {}
    return state.get('phase') == PHASE_DONE and (state.get('verification') or {}).get('verified') is True


def public_workspace_archive(job):
    """What an administrator sees of one package, field by field."""
    plan, state = job.get('archive_plan') or {}, job.get('archive_state') or {}
    verification = state.get('verification') or {}
    return {
        'id': job.get('id'), 'group_id': plan.get('group_id'), 'group_name': plan.get('group_name'),
        'reason': plan.get('reason'), 'case_number': plan.get('case_number'),
        'requested_by': plan.get('requested_by'), 'requested_at': plan.get('requested_at'),
        'status': job.get('status'), 'message': job.get('last_message'),
        'progress': job.get('progress') or {}, 'phase': state.get('phase'),
        'cancel_requested': bool(job.get('cancel_requested_at')),
        'item_counts': state.get('item_counts') or {},
        'ready': archive_job_is_ready(job),
        'completeness': state.get('completeness'), 'gaps': state.get('gaps') or [],
        'gap_count': state.get('gap_count') or 0, 'gap_reasons': state.get('gap_reasons') or [],
        'sealed_at': state.get('sealed_at'), 'manifest_sha256': state.get('manifest_sha256'),
        'file_count': state.get('file_count'), 'total_bytes': state.get('total_bytes'),
        'verification': verification,
        'location': {'container': WORKSPACE_ARCHIVE_CONTAINER_NAME, 'folder': archive_prefix(plan.get('group_id'), job.get('id'))},
    }


def list_workspace_archives(group_id):
    return [
        public_workspace_archive(job) for job in _archive_jobs(
            'c.archive_plan.group_id = @group_id', [{'name': '@group_id', 'value': group_id}], ARCHIVE_LIST_LIMIT,
        )
    ]


# ---------------------------------------------------------------------------
# The destination
# ---------------------------------------------------------------------------

def archive_prefix(group_id, archive_id):
    return f'{safe_segment(group_id)}/{safe_segment(archive_id)}/'


class ArchiveDestination:
    """One package's folder in a Blob Storage container. Hashes are taken from the bytes sent."""

    def __init__(self, container_client, group_id, archive_id):
        self._container = container_client
        self._prefix = archive_prefix(group_id, archive_id)

    def prepare(self):
        if not self._container.exists():
            self._container.create_container()
        if self._container.get_container_properties().public_access:
            raise RuntimeError('The archive container allows public access.')

    def write(self, path, chunks, beat):
        """Stream one file and return its manifest entry."""
        sent = []

        def counted():
            for chunk in chunks:
                beat()
                sent.append(len(chunk))
                digest.update(chunk)
                yield chunk

        digest = hashlib.sha256()
        self._upload(path, counted())
        return file_entry(path, digest.hexdigest(), sum(sent))

    def write_bytes(self, path, data):
        self._upload(path, data)
        return file_entry(path, *hash_chunks([data]))

    def _upload(self, path, data):
        kind = {'json': 'application/json', 'jsonl': 'application/x-ndjson', 'sha256': 'text/plain'}
        self._container.upload_blob(
            name=self._prefix + path, data=data, overwrite=True,
            content_settings=ContentSettings(
                content_type=kind.get(path.rsplit('.', 1)[-1], 'application/octet-stream'),
            ),
        )

    def read_chunks(self, path):
        try:
            yield from self._container.get_blob_client(self._prefix + path).download_blob().chunks()
        except ResourceNotFoundError as error:
            raise FileNotFoundError(path) from error

    def list_paths(self):
        for blob in self._container.list_blobs(name_starts_with=self._prefix, include=['metadata']):
            # An account with a hierarchical namespace lists its folders too.
            if (blob.metadata or {}).get('hdi_isfolder') != 'true':
                yield blob.name[len(self._prefix):]

    def delete(self, path):
        try:
            self._container.delete_blob(self._prefix + path)
        except ResourceNotFoundError:
            log_event('[WORKSPACE_ARCHIVE] A file to remove was already gone.', extra={'path': path}, debug_only=True)


# ---------------------------------------------------------------------------
# Items: what is saved about each part of the package
# ---------------------------------------------------------------------------

def _item(archive_id, kind, source_id, **details):
    return {
        'id': f'archive.{kind}.{safe_segment(source_id)}', 'job_id': archive_id, 'type': ARCHIVE_ITEM_TYPE,
        'kind': kind, 'source_id': source_id, 'outcome': '', 'reason': '', 'files': [], 'index': {},
        'attempts': 0, **details,
    }


def _document_location(document):
    """The saved place of a version's file, or ``None``.

    Never the place computed from the file name: every version of a file shares that one, so it
    can hold another version's bytes.
    """
    path = _text(document.get('blob_path'))
    if not path and document.get('blob_path_mode') == 'archived_revision':
        path = _text(document.get('archived_blob_path'))
    if not path:
        return None
    return _text(document.get('blob_container')) or _container('storage_account_group_documents_container_name'), path


def _group_prompts(plan):
    return list(_container('cosmos_group_prompts_container').query_items(
        query="SELECT * FROM c WHERE c.group_id = @group_id AND c.type = 'group_prompt'",
        parameters=[{'name': '@group_id', 'value': plan['group_id']}], enable_cross_partition_query=True,
    ))


def _group_memory(plan):
    return list(_container('cosmos_agent_facts_container').query_items(
        query="SELECT * FROM c WHERE c.scope_id = @group_id AND c.scope_type = 'group'",
        parameters=[{'name': '@group_id', 'value': plan['group_id']}], partition_key=plan['group_id'],
    ))


def _group_follow_ups(plan):
    """Every follow-up and history entry of the group."""
    return list(_container('cosmos_group_follow_ups_container').query_items(
        query='SELECT * FROM c WHERE c.group_id = @group_id',
        parameters=[{'name': '@group_id', 'value': plan['group_id']}], partition_key=plan['group_id'],
    ))


def _group_monitoring(plan):
    """The group's monitoring setup, every finding, and what it looked up on the web."""
    return list(_container('cosmos_group_monitoring_records_container').query_items(
        query='SELECT * FROM c WHERE c.group_id = @group_id',
        parameters=[{'name': '@group_id', 'value': plan['group_id']}], partition_key=plan['group_id'],
    ))


def _planned_items(plan, archive_id):
    """List the parts of the package. ``listed_as`` is how a part was then, so a later change is noticed."""
    group_id = plan['group_id']
    yield _item(archive_id, KIND_WORKSPACE, group_id, listed_as=plan.get('group_state'))
    yield _item(archive_id, KIND_PROMPTS, group_id, listed_as=_state_of(_group_prompts(plan)))
    yield _item(archive_id, KIND_AGENT_MEMORY, group_id, listed_as=_state_of(_group_memory(plan)))
    # Follow-ups are listed even while they are turned off, because that keeps the records.
    yield _item(archive_id, KIND_FOLLOW_UPS, group_id, listed_as=_state_of(_group_follow_ups(plan)))
    yield _item(archive_id, KIND_MONITORING, group_id, listed_as=_state_of(_group_monitoring(plan)))
    documents = list(_container('cosmos_group_documents_container').query_items(
        query=(
            'SELECT c.id, c.blob_container, c.blob_path, c.blob_path_mode, c.archived_blob_path, c.status, c._etag '
            'FROM c WHERE c.group_id = @group_id'
        ),
        parameters=[{'name': '@group_id', 'value': group_id}], enable_cross_partition_query=True,
    ))
    locations = Counter(_document_location(document) for document in documents)
    for document in documents:
        location = _document_location(document)
        yield _item(
            archive_id, KIND_DOCUMENT, document['id'],
            shared_location=location is not None and locations[location] > 1,
            # A document that was still being processed may finish.
            listed_as=None if is_document_being_processed(document.get('status')) else document.get('_etag'),
        )
    for used in _container('cosmos_workspace_conversation_usage_container').query_items(
        query='SELECT c.conversation_id, c.first_used_at FROM c WHERE c.scope_key = @scope_key',
        parameters=[{'name': '@scope_key', 'value': usage_scope_key('group', group_id)}],
        partition_key=usage_scope_key('group', group_id),
    ):
        if not _is_later(used, ('first_used_at',), plan):
            yield _item(archive_id, KIND_CONVERSATION, used['conversation_id'])


def _read_items(archive_id):
    items = list(_container('cosmos_data_management_job_items_container').query_items(
        query='SELECT * FROM c WHERE c.job_id = @job_id AND c.type = @type',
        parameters=[{'name': '@job_id', 'value': archive_id}, {'name': '@type', 'value': ARCHIVE_ITEM_TYPE}],
        partition_key=archive_id,
    ))
    return sorted(items, key=lambda item: (ITEM_KINDS.index(item['kind']), item['source_id']))


def _save_item(item):
    _container('cosmos_data_management_job_items_container').upsert_item(body=item)


# ---------------------------------------------------------------------------
# Section writers. Each fills the item and returns (outcome, reason).
# ---------------------------------------------------------------------------

def _stored_record(record, leave_out=()):
    """A stored record as it is, without system fields and live action authorizations."""
    record = strip_m365_runtime_references(normalize_cosmos_document(record), log_event=log_event)
    return {key: value for key, value in record.items() if not key.startswith('_') and key not in leave_out}


def _read_record(container_name, record_id, partition_key):
    try:
        return normalize_cosmos_document(
            _container(container_name).read_item(item=record_id, partition_key=partition_key)
        )
    except CosmosResourceNotFoundError:
        return None


class _ItemFiles:
    """Writes one item's files and keeps their manifest entries on the item."""

    def __init__(self, item, destination, beat):
        self._item, self._destination, self._beat = item, destination, beat
        item['files'] = []

    def json(self, path, value):
        return self._keep(self._destination.write_bytes(path, json_bytes(value)))

    def stream(self, path, chunks):
        return self._keep(self._destination.write(path, chunks, self._beat))

    def hash_of(self, chunks):
        """Hash a file that is not copied, keeping the job's lease while it is read."""
        def beating():
            for chunk in chunks:
                self._beat()
                yield chunk
        return hash_chunks(beating())[0]

    def lines(self, path, records, leave_out=()):
        """Write one JSON line per record, or no file when there are none. Returns whether it did."""
        records = iter(records)
        first = next(records, None)
        if first is None:
            return False
        self.stream(path, (json_line(_stored_record(record, leave_out)) for record in chain([first], records)))
        return True

    def _keep(self, entry):
        self._item['files'].append(entry)
        return entry


def _write_workspace(item, plan, files, _source_blobs):
    group = find_group_by_id(plan['group_id'])
    if not group:
        return OUTCOME_GAP, 'group_missing'
    record = {name: group[name] for name in GROUP_FIELDS if name in group}
    if isinstance(record.get('case_details'), dict):
        # A package is read by people who may not be members of a related case. NOT_INCLUDED names it.
        record['case_details'] = {
            name: value for name, value in record['case_details'].items() if name != 'related_cases'
        }
    files.json('workspace/group.json', record)
    files.json('workspace/members.json', {name: group[name] for name in MEMBER_FIELDS if name in group})
    # Names only: the group record also holds connections with credentials.
    files.json('workspace/fields_not_copied.json', sorted(
        name for name in group if name not in GROUP_FIELDS + MEMBER_FIELDS and not name.startswith('_')
    ))
    return _written_unless_changed(item, group_state_of(group))


def _written_unless_changed(item, state_now):
    """The group is read-only, so a part that changed since it was listed was changed some other way.

    What is stored now is in the package. It is a named gap, because it isn't what was approved.
    """
    if item.get('listed_as') not in (None, state_now):
        return OUTCOME_GAP, 'changed_while_archiving'
    return OUTCOME_WRITTEN, ''


def _write_prompts(item, plan, files, _source_blobs):
    stored = _group_prompts(plan)
    prompts = sorted((_stored_record(prompt) for prompt in stored), key=lambda prompt: prompt['id'])
    item['index'] = {'count': len(prompts)}
    files.json('prompts/prompts.json', prompts)
    return _written_unless_changed(item, _state_of(stored))


def _write_agent_memory(item, plan, files, _source_blobs):
    stored = _group_memory(plan)
    facts = sorted((_stored_record(fact, FACT_FIELDS_LEFT_OUT) for fact in stored), key=lambda fact: fact['id'])
    item['index'] = {'count': len(facts)}
    files.json('agent_memory/facts.json', facts)
    return _written_unless_changed(item, _state_of(stored))


def _write_follow_ups(item, plan, files, _source_blobs):
    stored = _group_follow_ups(plan)
    records = [_stored_record(record) for record in stored]
    follow_ups = sorted((row for row in records if row['record_type'] == RECORD_FOLLOW_UP), key=lambda row: row['id'])
    notes = sorted((row for row in records if row['record_type'] == RECORD_NOTE), key=lambda row: (row['at'], row['id']))
    item['index'] = {'count': len(follow_ups), 'note_count': len(notes)}
    files.json('follow_ups/follow_ups.json', follow_ups)
    files.lines('follow_ups/notes.jsonl', notes)
    return _written_unless_changed(item, _state_of(stored))


def _write_monitoring(item, plan, files, _source_blobs):
    stored = _group_monitoring(plan)
    records = [_stored_record(record) for record in stored]
    findings = sorted((row for row in records if row['record_type'] == RECORD_FINDING), key=lambda row: (row['found_at'], row['id']))
    item['index'] = {'count': len(findings)}
    files.json('monitoring/monitor.json', next((row for row in records if row['record_type'] == RECORD_MONITOR), None))
    files.lines('monitoring/findings.jsonl', findings)
    # Only a group whose monitoring searched the web, or asked an agent, has these.
    for record_type, of_web, of_agents in (
        (RECORD_OUTSIDE_SEARCH, 'web_searches', 'agent_requests'), (RECORD_SEEN_RESULT, 'web_results', 'agent_results'),
        (RECORD_OUTSIDE_CHECK, 'web_checks', 'agent_checks'),
    ):
        rows = sorted((row for row in records if row['record_type'] == record_type), key=lambda row: row['id'])
        for name, from_web in ((of_web, True), (of_agents, False)):
            named = [row for row in rows if (row['source'] == SOURCE_WEB) is from_web]
            if named:
                files.lines(f'monitoring/{name}.jsonl', named)
    return _written_unless_changed(item, _state_of(stored))


def _received_hash(document):
    """The hash recorded when this version arrived, or ``''``. Never one calculated later."""
    receipt = document.get(VERSION_RECEIPT_FIELD)
    recorded = receipt.get('sha256') if isinstance(receipt, dict) else None
    return (_text(recorded) or _text(document.get('xsd_sha256'))).lower()


def _write_document(item, plan, files, source_blobs):
    document_id = item['source_id']
    item['index'] = {'document_id': document_id}
    document = _read_record('cosmos_group_documents_container', document_id, document_id)
    if document is None or document.get('group_id') != plan['group_id']:
        return OUTCOME_GAP, 'record_missing'
    family_id = _text(document.get('revision_family_id')) or document_id
    folder = f'documents/{safe_segment(family_id)}/{safe_segment(document_id)}'
    item['index'].update({
        'family_id': family_id, 'folder': folder, 'file_name': document.get('file_name'),
        'title': document.get('title'), 'version': document.get('version'),
        'is_current_version': document.get('is_current_version'), 'upload_date': document.get('upload_date'),
    })
    received = _received_hash(document)
    screening = document.get(SCREENING_FIELD)
    item['index'].update({
        # Empty when the version arrived without one. The hash of the copy is on ``original``.
        'received_sha256': received,
        'screening_state': screening.get('state') if isinstance(screening, dict) else None,
    })
    files.json(f'{folder}/record.json', _stored_record(document))

    location = _document_location(document)
    if location is None:
        if screening is not None:
            # Screening keeps the file in its own storage until the document is released.
            return OUTCOME_GAP, 'original_held_by_screening'
        if document.get('source_file_available') is True:
            return OUTCOME_GAP, 'original_location_missing'
        if is_document_being_processed(document.get('status')):
            return OUTCOME_GAP, 'original_not_stored_yet'
        return OUTCOME_ABSENT, 'original_not_kept_at_upload'
    client = source_blobs()
    if client is None:
        raise RuntimeError('Document storage is not configured.')
    blob = client.get_blob_client(container=location[0], blob=location[1])
    try:
        properties = blob.get_blob_properties()
    except ResourceNotFoundError:
        return OUTCOME_GAP, 'original_missing'
    # An upload stamps the file with its version's id. A later version can have replaced it here.
    metadata = properties.metadata or {}
    stamped_id = _text(metadata.get('document_id'))
    unproven = ''
    if stamped_id and stamped_id != document_id:
        unproven = 'original_replaced_by_another_version'
    elif not stamped_id and item.get('shared_location'):
        unproven = 'original_shared_with_another_version'
    # The hash recorded at arrival settles it. It is read first, so no other version's file is copied here.
    if unproven and not (received and files.hash_of(blob.download_blob().chunks()) == received):
        return OUTCOME_GAP, unproven
    original = files.stream(
        f"{folder}/{stored_file_name(document.get('file_name'))}", blob.download_blob().chunks(),
    )
    if original['bytes'] != properties.size:
        raise RuntimeError('The file changed while it was being copied.')
    item['index']['original'] = original
    screened = _text(metadata.get(SCREENED_CONTENT_HASH)).lower()
    if received and received != original['sha256']:
        if screened == original['sha256']:
            return OUTCOME_GAP, 'original_changed_by_screening_review'
        return OUTCOME_GAP, 'original_differs_from_recorded_hash'
    if screened not in ('', original['sha256']):
        return OUTCOME_GAP, 'original_differs_from_recorded_hash'
    return _written_unless_changed(item, document.get('_etag'))


def _until_the_approval(records, item, plan):
    """Leave out records made after the approval, and count them and the ones changed after it.

    Chat goes on while a group is archived. Without this, what a conversation has in the package
    would depend on when it was copied, and a retry would add to it.
    """
    until = _moment(plan['content_until']).timestamp()
    for record in records:
        if _is_later(record, ('timestamp', 'created_at'), plan):
            item['index']['left_out_after_approval'] += 1
            continue
        if (record.get('_ts') or 0) > until:
            item['index']['changed_after_approval'] += 1
        yield record


def _write_conversation_stores(folder, conversation_id, files, item, plan):
    """Write every stored copy of one conversation. Returns its records."""
    records = []
    for store, conversations, messages in CONVERSATION_STORES:
        record = _read_record(conversations, conversation_id, conversation_id)
        if record is not None:
            records.append(record)
            files.json(f'{folder}/{store}/conversation.json', _stored_record(record))
        files.lines(f'{folder}/{store}/messages.jsonl', _until_the_approval(_container(messages).query_items(
            query='SELECT * FROM c WHERE c.conversation_id = @conversation_id',
            parameters=[{'name': '@conversation_id', 'value': conversation_id}], partition_key=conversation_id,
        ), item, plan))
    for name, container, leave_out in CONVERSATION_RECORDS:
        files.lines(f'{folder}/{name}', _until_the_approval(_container(container).query_items(
            query='SELECT * FROM c WHERE c.conversation_id = @conversation_id',
            parameters=[{'name': '@conversation_id', 'value': conversation_id}], enable_cross_partition_query=True,
        ), item, plan), leave_out)
    return records


def _write_case_record(folder, files, item, plan, usage):
    """Write a legal workspace's own copy of a conversation.

    Returns ``None`` when it has none, else what the copy lacks, or ``''``. Bringing the copy up to
    date writes only to the case record, so a locked group doesn't stop it.
    """
    header = read_case_record(find_group_by_id(plan['group_id']), usage['conversation_id'], usage)
    if header is None:
        return None
    folder = f'{folder}/case_record'
    files.json(f'{folder}/record.json', _stored_record(header))
    conversations = list(iter_case_record(header, RECORDED_CONVERSATION))
    files.lines(f'{folder}/conversations.jsonl', conversations)
    files.lines(f'{folder}/messages.jsonl', _until_the_approval(iter_case_record(header, KIND_MESSAGE), item, plan))
    files.lines(f'{folder}/thoughts.jsonl', _until_the_approval(iter_case_record(header, KIND_THOUGHT), item, plan))
    if not record_is_complete(header, usage):
        return 'case_record_incomplete'
    copied = {conversation['id'] for conversation in conversations}
    sources = {_text(conversation.get(name)) for conversation in conversations for name in SOURCE_CONVERSATION_FIELDS}
    return 'source_conversation_missing' if sources - copied - {''} else ''


def _write_workflow_run(folder, run_id, files):
    for container in WORKFLOW_RUN_CONTAINERS:
        for run in _container(container).query_items(
            query='SELECT * FROM c WHERE c.id = @run_id',
            parameters=[{'name': '@run_id', 'value': run_id}], enable_cross_partition_query=True,
        ):
            files.json(f'{folder}/workflow_run.json', _stored_record(run))
            return True
    return False


def _write_conversation(item, plan, files, _source_blobs):
    conversation_id = item['source_id']
    item['index'] = {'conversation_id': conversation_id}
    usage = _read_record(
        'cosmos_workspace_conversation_usage_container',
        usage_item_id('group', plan['group_id'], conversation_id), usage_scope_key('group', plan['group_id']),
    )
    if usage is None:
        return OUTCOME_GAP, 'usage_record_missing'
    folder = f'conversations/{safe_segment(conversation_id)}'
    state = usage.get('conversation_state') or USAGE_STATE_ACTIVE
    item['index'].update({
        'folder': folder, 'kind': usage.get('conversation_kind'), 'state': state,
        'title': usage.get('conversation_title') or '',
        'user': {
            'user_id': usage.get('user_id'), 'display_name': usage.get('user_display_name') or '',
            'email': usage.get('user_email') or '',
        },
        'first_used_at': usage.get('first_used_at'), 'last_used_at': usage.get('last_used_at'),
        'turn_count': usage.get('turn_count') or 0, 'document_count': usage.get('document_count') or 0,
        # The whole conversation is here. The documents of these other workspaces are not.
        'other_workspaces': usage.get('other_workspaces') or [],
        'left_out_after_approval': 0, 'changed_after_approval': 0,
    })
    # Which of the group's documents it used. Kept even when the conversation itself is gone.
    files.json(f'{folder}/usage.json', _stored_record(usage))
    if usage.get('conversation_kind') == USAGE_KIND_WORKFLOW_RUN:
        return (OUTCOME_WRITTEN, '') if _write_workflow_run(folder, conversation_id, files) else (OUTCOME_GAP, 'workflow_run_missing')

    records = _write_conversation_stores(folder, conversation_id, files, item, plan)
    # A shared conversation runs its AI turns in a hidden conversation of its own.
    sources = {_text(record.get(name)) for record in records for name in SOURCE_CONVERSATION_FIELDS}
    missing_source = False
    for source_id in sorted(sources - {'', conversation_id}):
        found = _write_conversation_stores(f'{folder}/source/{safe_segment(source_id)}', source_id, files, item, plan)
        missing_source = missing_source or not found
    # The row counts what was left out of the copy the package relies on, not of both.
    lacks = _write_case_record(
        folder, files, item if not records else {'index': {'left_out_after_approval': 0, 'changed_after_approval': 0}},
        plan, usage,
    )
    if records:
        return (OUTCOME_GAP, 'source_conversation_missing') if missing_source else (OUTCOME_WRITTEN, '')
    if lacks is not None:
        # The person removed it from their list. The case kept its own copy.
        item['index']['copied_from'] = 'case_record'
        return (OUTCOME_GAP, lacks) if lacks else (OUTCOME_WRITTEN, '')
    if state in (USAGE_STATE_DELETED, USAGE_STATE_RETENTION_DELETED):
        return OUTCOME_ABSENT, 'deleted_before_the_archive'
    return OUTCOME_GAP, 'conversation_missing'


ITEM_WRITERS = {
    KIND_WORKSPACE: _write_workspace, KIND_PROMPTS: _write_prompts, KIND_AGENT_MEMORY: _write_agent_memory,
    KIND_FOLLOW_UPS: _write_follow_ups, KIND_MONITORING: _write_monitoring,
    KIND_DOCUMENT: _write_document, KIND_CONVERSATION: _write_conversation,
}


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

class _Progress:
    """Saves the job's state, at each phase and at most every few seconds in between.

    The checkpoint raises when the job was canceled or another worker took it over. The error is
    kept, so an item that was being written when it came does not end as a failed item.
    """

    def __init__(self, state, checkpoint):
        self.state, self.message, self.completed, self.total = state, '', 0, 1
        self.interrupted = None
        self._checkpoint, self._saved_at = checkpoint, 0.0

    def save(self, message, event=''):
        self.message = message
        try:
            self._checkpoint(self.state, message, self.completed, self.total, event)
        except Exception as error:
            self.interrupted = error
            raise
        self._saved_at = time.monotonic()

    def beat(self):
        if time.monotonic() - self._saved_at >= HEARTBEAT_SECONDS:
            self.save(self.message)


def _run_items(archive_id, plan, destination, source_blobs, progress):
    items = _read_items(archive_id)
    progress.total = len(items) + 1
    progress.completed = sum(item['outcome'] in SEALABLE_OUTCOMES for item in items)
    progress.save(f'Archiving {len(items)} items')
    failures = 0
    for item in items:
        if item['outcome'] in SEALABLE_OUTCOMES:
            continue
        progress.beat()
        item['attempts'] += 1
        try:
            item['outcome'], item['reason'] = ITEM_WRITERS[item['kind']](
                item, plan, _ItemFiles(item, destination, progress.beat), source_blobs,
            )
            failures = 0
            progress.completed += 1
        except Exception as error:
            if progress.interrupted is not None:
                raise progress.interrupted
            failures += 1
            item['outcome'], item['reason'], item['files'] = OUTCOME_FAILED, type(error).__name__, []
            log_event(
                '[WORKSPACE_ARCHIVE] An item could not be archived.',
                extra={'archive_id': archive_id, 'kind': item['kind'], 'source_id': item['source_id'],
                       'error_type': type(error).__name__},
                level=logging.ERROR, exceptionTraceback=True,
            )
        _save_item(item)
        if failures >= MAX_FAILURES_IN_A_ROW:
            break
    return items


def _listed_gaps(gaps, items):
    """What the person who accepts the gaps reads: how many there are for each reason, and the first ones.

    Documents are named. A conversation is not, because its title belongs to the people in it.
    """
    names = {
        item['source_id']: {name: item['index'].get(name) for name in ('file_name', 'version')}
        for item in items if item['kind'] == KIND_DOCUMENT
    }
    reasons = Counter((gap['kind'], gap['reason']) for gap in gaps)
    return {
        'gap_count': len(gaps),
        'gap_reasons': [
            {'kind': kind, 'reason': reason, 'count': count} for (kind, reason), count in reasons.items()
        ],
        'gaps': [
            {**gap, **(names.get(gap['id'], {}) if gap['kind'] == KIND_DOCUMENT else {})}
            for gap in gaps[:ARCHIVE_LIST_LIMIT]
        ],
    }


def _write_manifest(archive_id, plan, items, destination, progress):
    """Write the indexes and the manifest. The package has no seal yet."""
    from config import VERSION
    files = [entry for item in items for entry in item['files']]
    for kind in (KIND_DOCUMENT, KIND_CONVERSATION):
        files.append(destination.write_bytes(f'{kind}/index.json', json_bytes([
            {**item['index'], 'outcome': item['outcome'], 'reason': item['reason']}
            for item in items if item['kind'] == kind
        ])))
    manifest = build_manifest(
        archive={
            'id': archive_id, 'manifest_written_at': _now(), 'planned_at': progress.state['planned_at'],
            'content_until': plan['content_until'],
            **{name: plan[name] for name in (
                'reason', 'case_number', 'requested_by', 'requested_at', 'approval_id', 'approved_by', 'approved_at',
                'past_conversations',
            )},
        },
        group={'id': plan['group_id'], 'name': plan['group_name']},
        sections=ITEM_KINDS, items=items, files=files,
        built_with={'application': 'SimpleChat', 'version': VERSION},
        notes=[NOTE_GROUP_WAS_READ_ONLY, NOTE_CHAT_STAYED_OPEN, NOTE_LATER_MESSAGES_LEFT_OUT, *([NOTE_PAST_CONVERSATIONS_FAILED] if plan['past_conversations']['failed'] else [])],
    )
    manifest['not_included'] = list(NOT_INCLUDED)
    # An attempt that failed can have left files that the finished item did not write again.
    for path in set(destination.list_paths()) - {entry['path'] for entry in files} - {MANIFEST_PATH}:
        destination.delete(path)
        progress.beat()
    manifest_entry = destination.write_bytes(MANIFEST_PATH, json_bytes(manifest))
    progress.state.update({
        'phase': PHASE_VERIFY, 'manifest_sha256': manifest_entry['sha256'],
        'completeness': manifest['completeness'], **_listed_gaps(manifest['gaps'], items),
        'file_count': manifest['file_count'], 'total_bytes': manifest['total_bytes'],
    })


def _verify_and_seal(items, destination, progress):
    """Read every file back, and write the seal only when all of them match the manifest.

    A stop at any point before that leaves a package without a seal, never one that looks checked.
    """
    progress.save('Checking every file in the package', event='verifying')

    def read_chunks(path):
        # Per chunk, not per file: one large file can take longer to read than the job's lease.
        for chunk in destination.read_chunks(path):
            progress.beat()
            yield chunk

    result = verify_package(
        read_chunks, destination.list_paths,
        expected_manifest_sha256=progress.state['manifest_sha256'], sealed=False,
    )
    progress.state['verification'] = {
        **result, 'problems': result['problems'][:MAX_REPORTED_PROBLEMS],
        'problem_count': len(result['problems']), 'verified_at': _now(),
    }
    if result['verified']:
        # Checks that this worker still holds the job, right before the package becomes one.
        progress.save('Sealing the package')
        destination.write_bytes(SEAL_PATH, seal_line(progress.state['manifest_sha256']))
        progress.state.update({'phase': PHASE_DONE, 'sealed_at': _now()})
        progress.completed = progress.total
        progress.save('The package was sealed and checked', event='sealed')
        return
    # There is one only when an earlier attempt stopped right after sealing.
    destination.delete(SEAL_PATH)
    problem_paths = {problem['path'] for problem in result['problems']}
    for item in items:
        if any(entry['path'] in problem_paths for entry in item['files']):
            item.update({'outcome': OUTCOME_FAILED, 'reason': 'verification_failed', 'files': []})
            _save_item(item)
    progress.state.update({'phase': PHASE_ITEMS, 'manifest_sha256': None, 'item_counts': count_outcomes(items)})
    progress.save('The package did not match its manifest and was not sealed')
    raise WorkspaceArchiveIncompleteError('The package did not match its manifest and was not sealed.')


def _log_archive(event, archive_id, plan, state):
    log_workspace_archive_event(
        event, group_id=plan['group_id'], archive_id=archive_id, user_id=plan['requested_by']['user_id'],
        user_email=plan['requested_by']['email'], reason=plan['reason'], case_number=plan['case_number'],
        details={name: state.get(name) for name in ('completeness', 'gap_count', 'manifest_sha256', 'item_counts')},
    )


def run_workspace_archive(archive_id, plan, state, *, destination, source_blobs, checkpoint):
    """Build, seal and check one package. Safe to call again after a stop or a failure.

    ``checkpoint(state, message, completed, total, event)`` saves the job. ``source_blobs()``
    returns the storage client that holds the documents. Returns the warnings of a sealed package,
    and raises ``WorkspaceArchiveIncompleteError`` when it could not be sealed.
    """
    state.setdefault('phase', PHASE_PLAN)
    state.setdefault('planned_at', _now())
    # Fixed by the approval, so it is the same however often the package is tried.
    approved_at = plan['approved_at']
    plan = {**plan, 'content_until': approved_at if _moment(approved_at) else state['planned_at']}
    progress = _Progress(state, checkpoint)
    try:
        destination.prepare()
        if state['phase'] == PHASE_PLAN:
            progress.save('Listing what the group holds', event='planning')
            for item in _planned_items(plan, archive_id):
                try:
                    _container('cosmos_data_management_job_items_container').create_item(body=item)
                except CosmosResourceExistsError:
                    # Listed by an earlier attempt that stopped before it finished listing.
                    log_event('[WORKSPACE_ARCHIVE] An item was already listed.', extra={'item_id': item['id']}, debug_only=True)
                progress.beat()
            state['phase'] = PHASE_ITEMS
        if state['phase'] == PHASE_ITEMS:
            items = _run_items(archive_id, plan, destination, source_blobs, progress)
            state['item_counts'] = count_outcomes(items)
            unfinished = sum(item['outcome'] not in SEALABLE_OUTCOMES for item in items)
            if unfinished:
                message = f'{unfinished} of {len(items)} items could not be archived. The package was not sealed.'
                progress.save(message)
                raise WorkspaceArchiveIncompleteError(message)
            state['phase'] = PHASE_MANIFEST
        items = _read_items(archive_id)
        if state['phase'] == PHASE_MANIFEST:
            _write_manifest(archive_id, plan, items, destination, progress)
        if state['phase'] == PHASE_VERIFY:
            _verify_and_seal(items, destination, progress)
    except Exception as error:
        if progress.interrupted is None:
            _log_archive('failed', archive_id, plan, state)
        raise progress.interrupted or error
    _log_archive('sealed', archive_id, plan, state)
    warnings = []
    if state['gap_count']:
        warnings.append(f"The package has {state['gap_count']} gap(s): items that should exist and could not be found.")
    if plan['past_conversations']['failed']:
        warnings.append('Some past conversations could not be read, so the list of conversations may be short.')
    return warnings
