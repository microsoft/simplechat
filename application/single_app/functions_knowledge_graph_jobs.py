# functions_knowledge_graph_jobs.py
"""The knowledge graph worker: reads documents, builds versions and publishes them.

``background_tasks.run_knowledge_graph_job_loop`` calls ``KnowledgeGraphWorker.tick`` over and
over. Nothing is held only in memory, so any process of any instance can run any job, and the
loop can move to a separate worker app as it is.

- A ``backfill_scope`` job queues every document a workspace already has.
- An ``extract_source`` job has the model read one document, unless this exact content was read before.
   An XML schema is read from its document record instead, without the model.
- A ``scan_sources`` job compares a workspace's conversations, memories, generated files, prompts
  and agents with what was read before, on a schedule, and queues the changed ones.
- A ``build_version`` job merges what was read into a new version and publishes it. It waits
  until the workspace has no other job left, so a version never misses a file that is still
  being read. A file that failed is left out and named in the version.
- A ``release_scope`` job clears the graph status of a workspace's files after its graph was
  turned off. It is the only job that runs while a graph is off.
"""

import hashlib
import json
import logging
import os
import threading
import time
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from functools import partial

import numpy
from azure.core.exceptions import AzureError, ResourceNotFoundError
from azure.cosmos.exceptions import CosmosResourceNotFoundError

from config import (
    cosmos_groups_container,
    cosmos_public_workspaces_container,
    cosmos_user_settings_container,
)
from functions_activity_logging import log_knowledge_graph_activity, log_token_usage
from functions_appinsights import log_event
from functions_content import generate_embeddings_batch
from functions_document_revisions import select_current_documents
from functions_document_status import is_document_processing_complete
from functions_embedding_compatibility import active_embedding_profile, read_embedding_settings
from functions_embeddings import EmbeddingVector
from functions_group_document_policy import group_document_approval_pending
from functions_knowledge_graph_build import GraphDraft, entity_embedding_text
from functions_knowledge_graph_content import (
    build_text_units,
    cited_document_ids,
    conversation_text_units,
    get_included_source,
    list_included_sources,
    read_answers_with_file,
    read_conversation_messages,
)
from functions_knowledge_graph_email_jobs import (
    READER_REVISION as EMAIL_READER_REVISION,
    get_email_source_revision,
    is_email_with_file,
    read_email_document,
    split_model_part,
)
from functions_knowledge_graph_extraction import (
    CODE_NO_TEXT,
    DEFAULT_UNIT_SIZE,
    MODEL_WIDE_FAILURE_CODES,
    KnowledgeGraphExtractionError,
    decide_entity_merges,
    empty_token_usage,
    extract_from_text_units_detailed,
    group_text_units,
    load_document_text_units,
    propose_ontology_detailed,
)
from functions_knowledge_graph_failures import (
    KnowledgeGraphJobInterruptedError,
    classify_failure,
    describe_failure,
    retry_delay_seconds,
)
from functions_knowledge_graph_files import get_knowledge_graph_files
from functions_knowledge_graph_measure import (
    ONTOLOGY_SAMPLE_CHARS,
    ONTOLOGY_SAMPLE_DOCUMENTS,
    ONTOLOGY_SAMPLE_UNITS,
)
from functions_knowledge_graph_queue import (
    GRAPH_STATUS_EXTRACTED,
    GRAPH_STATUS_EXTRACTING,
    GRAPH_STATUS_FAILED,
    GRAPH_STATUS_IN_GRAPH,
    GRAPH_STATUS_NOT_INCLUDED,
    GRAPH_STATUS_QUEUED,
    clear_document_graph_status,
    get_document_container,
    get_document_scope,
    is_graph_document_type,
    is_graph_tabular_type,
    mark_document_not_held,
    queue_document_extraction,
    queue_graph_build,
    queue_scope_backfill,
    queue_source_scan,
    set_document_graph_status,
)
from functions_knowledge_graph_records_jobs import (
    READER_REVISION as RECORDS_READER_REVISION,
    KnowledgeGraphSourceNotHeldError,
    get_record_source_revision,
    is_record_file,
    read_record_document,
)
from functions_knowledge_graph_settings import (
    KNOWLEDGE_GRAPH_SOURCE_SETTINGS,
    get_knowledge_graph_extraction_model_selection,
    is_knowledge_graph_allowed_for_scope,
    is_knowledge_graph_enabled_for_scope,
)
from functions_knowledge_graph_sources import (
    REASON_NO_STORED_FILE,
    build_schema_extraction,
    describe_missing_content,
    is_schema_file,
    schema_revision,
)
from functions_knowledge_graph_store import (
    JOB_BACKFILL_SCOPE,
    JOB_BUILD_VERSION,
    JOB_EXTRACT_SOURCE,
    JOB_FAILED,
    JOB_INDEX_VERSION,
    JOB_RELEASE_SCOPE,
    JOB_SCAN_SOURCES,
    JOB_SUCCEEDED,
    SOURCE_CONVERSATION,
    SOURCE_DOCUMENT,
    SOURCE_GENERATED_FILE,
    SOURCE_MEMORY,
    VERSION_BUILDING,
    KnowledgeGraphJobLostError,
    KnowledgeGraphVersionError,
    KnowledgeGraphVersionSupersededError,
    build_knowledge_graph_scope_key,
    claim_graph_job,
    count_unfinished_graph_jobs,
    create_proposed_ontology,
    create_version,
    delete_graph_index_entries,
    delete_graph_job,
    delete_source_extractions,
    delete_version,
    finish_graph_job,
    get_extraction,
    get_extraction_of_text,
    get_last_source_scan,
    get_ontology,
    get_published_graph_key,
    get_reconciled_settings_fingerprint,
    has_running_graph_jobs,
    has_unfinished_source_jobs,
    index_graph_entities,
    is_document_source,
    list_clusters,
    list_due_graph_jobs,
    list_entity_index_nodes,
    list_entity_nodes,
    list_node_clusters,
    list_published_versions,
    list_source_jobs,
    list_versions,
    publish_version,
    queue_graph_job,
    record_version_details,
    renew_graph_job,
    save_extraction_parts,
    save_last_source_scan,
    save_reconciled_settings_fingerprint,
    set_build_progress,
    write_graph_elements,
)
from functions_knowledge_graph_tabular_jobs import (
    READER_REVISION as TABULAR_READER_REVISION,
    get_tabular_source_revision,
    is_tabular_without_file,
    read_tabular_document,
)
from functions_knowledge_graph_theme_summaries import prepare_theme_summaries
from functions_knowledge_graph_themes import LEVEL_THEME, detect_themes
from functions_settings import get_settings
from functions_simplechat_operations import (
    assert_generated_chat_artifact_is_published_for_user,
    download_blob_content,
)
from model_catalog_runtime import catalog_scope
from utils_cache import (
    invalidate_group_search_cache,
    invalidate_personal_search_cache,
    invalidate_public_workspace_search_cache,
)


CONCURRENT_JOBS = 3
# A job whose process went down is taken over once this has passed.
JOB_LEASE_SECONDS = 300
LEASE_RENEW_SECONDS = 60
# A job whose process went down with it this many times is not started again. Tries that ended in a
# recorded failure are counted apart; functions_knowledge_graph_failures.py says how many there are.
MAX_ATTEMPTS = 3
# Failed groups of a document are read again before the document fails, so that one bad reply
# does not cost reading the whole document again.
GROUP_RETRIES = 2
GROUP_RETRY_WAIT_SECONDS = 10

EMBEDDING_BATCH = 64
WRITE_BATCH = 500

# The steps of a build after its files were read, in order. A step that is added goes in here.
PHASE_EMBEDDING = "embedding"
PHASE_MERGING = "merging"
PHASE_THEMES = "themes"
PHASE_WRITING = "writing"
PHASE_INDEXING = "indexing"
PHASE_PUBLISHING = "publishing"
BUILD_PHASES = (
    PHASE_EMBEDDING, PHASE_MERGING, PHASE_THEMES, PHASE_WRITING, PHASE_INDEXING, PHASE_PUBLISHING,
)
PROGRESS_WRITE_SECONDS = 15
# Files whose graph status is cleared between two looks at whether the job is still wanted.
RELEASE_BATCH = 50

# The types of a group whose only text so far comes from conversations. Types proposed from those
# would be shown to every member, and could tell what a conversation they cannot open is about.
GENERAL_ONTOLOGY = {
    "entity_types": [{"name": name, "description": description} for name, description in (
        ("Person", "A named person."), ("Organization", "A company, team or institution."),
        ("Product", "A product, service or system."), ("Project", "A project, program or initiative."),
        ("Topic", "A subject, concept or field."), ("Event", "A meeting, milestone or incident."),
        ("Location", "A place, site or region."),
    )],
    "relationship_types": [{"name": name, "description": description} for name, description in (
        ("works_for", "A person belongs to an organization."), ("works_on", "Someone works on something."),
        ("owns", "One thing owns or is responsible for another."), ("uses", "One thing uses or depends on another."),
        ("part_of", "One thing is part of another."), ("located_in", "Something is at a place."),
        ("related_to", "Two things are connected in another way."),
    )],
}

OUTCOME_EXTRACTED = "extracted"
OUTCOME_NOT_INCLUDED = "not_included"
# In the graph by its record alone: a generated file the app has no readable text of.
OUTCOME_DESCRIBED = "described"

SOURCE_SCAN_MINUTES = 60
# A conversation somebody is still having is read once it rests, not at every scan.
CONVERSATION_REST_MINUTES = 30
# Generated files that are text as they are stored. The others join by name and summary.
READABLE_FILE_EXTENSIONS = frozenset({".txt", ".md", ".json", ".xml", ".yaml", ".yml", ".html", ".log"})
MAX_FILE_TEXT_BYTES = 5_000_000

RECONCILED_SETTINGS = (
    "enable_knowledge_graph", "enable_knowledge_graph_personal", "enable_knowledge_graph_group",
    "enable_knowledge_graph_public", "knowledge_graph_require_workspace_assignment",
    "knowledge_graph_allowed_group_ids", "knowledge_graph_allowed_public_workspace_ids",
    "knowledge_graph_require_user_assignment", "knowledge_graph_allowed_user_ids",
    "knowledge_graph_extraction_model", "knowledge_graph_extraction_model_selection",
    "enable_multi_model_endpoints", *KNOWLEDGE_GRAPH_SOURCE_SETTINGS,
    "knowledge_graph_tabular_max_values_per_column", "knowledge_graph_tabular_max_entities_per_file",
    "knowledge_graph_tabular_max_pairs_per_relationship", "knowledge_graph_tabular_max_tables_per_file",
)

# The readers that open a stored file. A file read by one is read again when its number changes.
READER_REVISIONS = {
    "email": EMAIL_READER_REVISION, "records": RECORDS_READER_REVISION, "tabular": TABULAR_READER_REVISION,
}

# Two documents of a new workspace must not both propose its types. The store settles it
# between processes; this saves the second model call within one.
_ontology_lock = threading.Lock()


class _Lease:
    """Keeps a running job, and stops the work when the job is no longer this worker's.

    A thread renews it, because one model call can take longer than the lease.
    """

    def __init__(self, job):
        self._job, self._lost, self._done = job, False, threading.Event()

    def __enter__(self):
        threading.Thread(target=self._renew, daemon=True, name="knowledge-graph-lease").start()
        return self

    def __exit__(self, *_exc):
        self._done.set()

    def _renew(self):
        while not self._done.wait(LEASE_RENEW_SECONDS):
            try:
                renew_graph_job(self._job, JOB_LEASE_SECONDS)
            except KnowledgeGraphJobLostError:
                self._lost = True
                return
            except Exception as error:
                # The lease outlasts several renewals, so the next one can still save it.
                log_event(
                    "[KNOWLEDGE_GRAPH] A job's lease could not be renewed.",
                    extra={"job_type": self._job["job_type"], "error_type": type(error).__name__},
                    level=logging.WARNING,
                )

    def keep(self, *_ignored):
        """Call between steps; raises when the job was deleted or taken over."""
        if self._lost:
            raise KnowledgeGraphJobLostError("Another worker holds this job now.")


class _Scope:
    def __init__(self, scope_key, requested_by=None):
        self.key = scope_key
        self.type, _, self.id = scope_key.partition(":")
        # Whose name the model calls and their tokens are recorded under.
        self.user_id = self.id if self.type == "personal" else requested_by

    @property
    def workspace_arguments(self):
        return {
            "group_id": self.id if self.type == "group" else None,
            "public_workspace_id": self.id if self.type == "public" else None,
        }


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------

def _read_document(scope, document_id):
    try:
        return get_document_container(scope.type).read_item(item=document_id, partition_key=document_id)
    except CosmosResourceNotFoundError:
        return None


def _list_own_documents(scope):
    """Every document record the workspace owns, old revisions included, shared ones not."""
    owner_field = {"personal": "user_id", "group": "group_id", "public": "public_workspace_id"}[scope.type]
    return [
        document for document in get_document_container(scope.type).query_items(
            query=f"SELECT * FROM c WHERE c.{owner_field} = @scope_id",
            parameters=[{"name": "@scope_id", "value": scope.id}],
            enable_cross_partition_query=True,
        )
        if get_document_scope(document) == (scope.type, scope.id)
    ]


def _belongs_in_graph(document):
    """Whether a current document is of a kind, and in a state, that the graph holds."""
    return (
        is_graph_document_type(document.get("file_name")) and not is_tabular_without_file(document)
        and not group_document_approval_pending(document)
    )


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

def _source_revision(text_units):
    """Identifies what the model reads. A tag or title edit leaves it alone; a new revision and an
    extraction again do not, although the latter keeps the document's id and version."""
    digest = hashlib.sha256()
    for unit in text_units:
        digest.update(json.dumps([unit["chunk_id"], unit["text"]], ensure_ascii=False).encode("utf-8"))
    return digest.hexdigest()


def _load_text_units(scope, document):
    return load_document_text_units(
        document["id"], scope_type=scope.type, scope_id=scope.id, user_id=scope.user_id,
        file_name=document.get("file_name"),
    )


def _log_tokens(scope, step, usage, selection, **context):
    if usage["prompt_tokens"] or usage["completion_tokens"]:
        log_token_usage(
            user_id=scope.user_id, token_type="chat", model=selection["model_id"],
            total_tokens=usage["prompt_tokens"] + usage["completion_tokens"],
            prompt_tokens=usage["prompt_tokens"], completion_tokens=usage["completion_tokens"],
            workspace_type=scope.type, additional_context={"source": "knowledge_graph", "step": step, **context},
            **scope.workspace_arguments,
        )


def _ontology_samples(scope, first_document, first_units, lease):
    """Text from the start, middle and end of a dozen documents, the one at hand first.

    ``first_units`` is None for a source whose text not every viewer of the graph may see.
    """
    others = [
        document for document in select_current_documents(_list_own_documents(scope))
        if document["id"] != first_document["id"] and _belongs_in_graph(document)
        and not is_schema_file(document.get("file_name"))
        and is_document_processing_complete(document.get("status"))
    ][:ONTOLOGY_SAMPLE_DOCUMENTS - 1]
    samples = []
    for document in ([first_document] if first_units is not None else []) + others:
        try:
            units = first_units if document is first_document else _load_text_units(scope, document)
        except Exception as error:
            # The document's own job records why it cannot be read.
            log_event(
                "[KNOWLEDGE_GRAPH] A document could not be read for the ontology sample.",
                extra={"error_type": type(error).__name__}, level=logging.WARNING,
            )
            continue
        if units:
            last = len(units) - 1
            positions = sorted({
                round(last * step / (ONTOLOGY_SAMPLE_UNITS - 1)) for step in range(ONTOLOGY_SAMPLE_UNITS)
            })
            samples.extend(units[position]["text"][:ONTOLOGY_SAMPLE_CHARS] for position in positions)
        lease.keep()
    return samples


def _get_or_propose_ontology(scope, document, text_units, selection, settings, lease):
    ontology = get_ontology(scope.key)
    if ontology is not None:
        return ontology
    with _ontology_lock:
        ontology = get_ontology(scope.key)
        if ontology is not None:
            return ontology
        samples = _ontology_samples(scope, document, text_units, lease)
        if not samples and text_units is None:
            return create_proposed_ontology(scope.key, {**GENERAL_ONTOLOGY, "origin": "proposed"})
        proposal = propose_ontology_detailed(
            samples,
            model_selection=selection, settings=settings, identity_context={"user_id": scope.user_id},
        )
        _log_tokens(scope, "propose_ontology", proposal["call"]["token_usage"], selection)
        return create_proposed_ontology(scope.key, proposal["ontology"])


def _read_all_groups(text_units, ontology, lease, usage, **model_arguments):
    """Read every group of text units, reading a failed one again before giving up."""
    groups = group_text_units(text_units, DEFAULT_UNIT_SIZE)
    result = extract_from_text_units_detailed(
        text_units, ontology, unit_size=DEFAULT_UNIT_SIZE, on_call=lease.keep, **model_arguments,
    )
    entities, relationships = result["entities"], result["relationships"]
    usage.update(result["token_usage"])
    failed = {call["group"] - 1: call["code"] for call in result["calls"] if call["code"]}
    for attempt in range(1, GROUP_RETRIES + 1):
        if not failed or MODEL_WIDE_FAILURE_CODES.intersection(failed.values()):
            break
        time.sleep(GROUP_RETRY_WAIT_SECONDS * attempt)
        for index in list(failed):
            again = extract_from_text_units_detailed(
                groups[index], ontology, unit_size=len(groups[index]), on_call=lease.keep, **model_arguments,
            )
            usage.update(again["token_usage"])
            code = again["calls"][-1]["code"]
            if code:
                failed[index] = code
                continue
            del failed[index]
            # Each call numbers its entities from the start, so keep them apart from the first pass.
            prefix = f"r{index + 1}-"
            entities.extend({**item, "local_id": prefix + item["local_id"]} for item in again["entities"])
            relationships.extend({
                **item, "source_local_id": prefix + item["source_local_id"],
                "target_local_id": prefix + item["target_local_id"],
            } for item in again["relationships"])
    if failed:
        raise KnowledgeGraphExtractionError(next(iter(failed.values())))
    return entities, relationships


def _extract_with_model(
    job, scope, settings, lease, document, text_units, source_type=SOURCE_DOCUMENT, per_viewer=False,
):
    """Have the model read a source, unless it read this exact content before. Returns the revision.

    ``document`` is a document's record, or ``{"id": source_id}`` for any other source.
    ``per_viewer`` is for a source that only some viewers of the graph can open.
    """
    source_id = document["id"]
    selection = get_knowledge_graph_extraction_model_selection(settings)
    ontology = _get_or_propose_ontology(
        scope, document, None if per_viewer else text_units, selection, settings, lease,
    )
    tabular = is_graph_tabular_type(document.get("file_name"))
    is_email = source_type == SOURCE_DOCUMENT and is_email_with_file(document)
    is_records = source_type == SOURCE_DOCUMENT and is_record_file(document)
    text_revision = _source_revision(text_units)
    if tabular:
        revision = get_tabular_source_revision(document, text_units, settings)
    elif is_email:
        revision = get_email_source_revision(document, text_revision, settings)
    elif is_records:
        revision = get_record_source_revision(document, text_revision, settings)
    else:
        revision = text_revision
    cached = get_extraction(source_id, revision)
    if cached is None or cached["ontology_revision"] != ontology["revision"]:
        usage, tables, model = Counter(empty_token_usage()), [], selection["model_id"]
        model_arguments = {
            "model_selection": selection, "settings": settings, "identity_context": {"user_id": scope.user_id},
        }
        # What the model found in this exact text is kept when only the file's reader changed.
        read_before = get_extraction_of_text(source_id, text_revision) if is_email else None
        try:
            if tabular:
                read = read_tabular_document(document, text_units, ontology, lease, usage, **model_arguments)
                entities, relationships, tables = read["entities"], read["relationships"], read["tables"]
            elif is_records:
                read = read_record_document(
                    document, text_units, ontology, lease, usage,
                    lambda units: _read_all_groups(units, ontology, lease, usage, **model_arguments), **model_arguments,
                )
                entities, relationships, tables = read["entities"], read["relationships"], read["tables"]
            elif read_before is not None and read_before["ontology_revision"] == ontology["revision"]:
                entities, relationships = split_model_part(read_before)
                model = read_before["extraction_model"]
            else:
                entities, relationships = _read_all_groups(text_units, ontology, lease, usage, **model_arguments)
            if is_email:
                lease.keep()
                structure = read_email_document(document, text_units, entities, settings)
                entities = [*entities, *structure["entities"]]
                relationships = [*relationships, *structure["relationships"]]
        finally:
            _log_tokens(
                scope, "extract", usage, selection, **_named_in_activity(source_type, source_id, per_viewer),
            )
        _save_extraction(
            job, scope, source_id, revision, entities, relationships, tables=tables, source_type=source_type,
            model=model, ontology_revision=ontology["revision"], usage=dict(usage),
            per_viewer=per_viewer, text_revision=None if tabular or is_records else text_revision,
        )
    return revision


def _extract_schema(job, scope, document, extraction):
    """Store what an XML schema declares, unless it is stored. No model call. Returns the revision."""
    revision = schema_revision(extraction)
    if get_extraction(document["id"], revision) is None:
        _save_extraction(
            job, scope, document["id"], revision, extraction["entities"], extraction["relationships"],
            model=None, ontology_revision=None, usage=empty_token_usage(),
        )
    return revision


def _save_extraction(job, scope, source_id, revision, entities, relationships, *, model, ontology_revision, usage,
                     tables=(), source_type=SOURCE_DOCUMENT, per_viewer=False, text_revision=None):
    renew_graph_job(job, JOB_LEASE_SECONDS)
    save_extraction_parts(source_type, source_id, revision, scope.key, [{
        "extraction_model": model, "ontology_revision": ontology_revision, "text_revision": text_revision,
        "entities": entities, "relationships": relationships, "tables": list(tables), "token_usage": usage,
    }])
    delete_source_extractions(source_id, keep_revision=revision)
    log_knowledge_graph_activity(
        "knowledge_graph_extraction", scope.user_id, scope.type, scope.id, "succeeded", {
            **_named_in_activity(source_type, source_id, per_viewer), "model": model, "token_usage": usage,
            **({} if per_viewer else {
                "entity_count": len(entities), "relationship_count": len(relationships),
            }),
        },
    )


def _run_extract_source(job, scope, settings, lease):
    if _is_content_job(job):
        return _run_extract_content(job, scope, settings, lease)
    document_id = job["source_id"]
    document = _read_document(scope, document_id)
    if document is None:
        delete_source_extractions(document_id)
        delete_graph_job(scope.key, JOB_EXTRACT_SOURCE, document_id)
        queue_graph_build(scope.key, job.get("requested_by"))
        return None
    scope.user_id = scope.user_id or document.get("user_id")

    text_units, schema = [], None
    reason = REASON_NO_STORED_FILE if is_tabular_without_file(document) else None
    is_schema = is_schema_file(document.get("file_name"))
    if (
        get_document_scope(document) == (scope.type, scope.id)
        and document.get("is_current_version") is not False and _belongs_in_graph(document)
        and is_document_processing_complete(document.get("status"))
    ):
        set_document_graph_status(scope.type, document_id, GRAPH_STATUS_EXTRACTING)
        text_units = _load_text_units(scope, document)
        if not text_units and document.get("num_chunks"):
            # AI Search has not shown the new chunks yet. Retried like any other failure.
            raise KnowledgeGraphExtractionError(CODE_NO_TEXT)
        if is_schema and text_units:
            schema = build_schema_extraction(document, text_units)
        if not (schema if is_schema else text_units):
            reason = describe_missing_content(document.get("file_name"))
    revision = None
    if is_schema and schema:
        revision = _extract_schema(job, scope, document, schema)
    elif not is_schema and text_units:
        try:
            revision = _extract_with_model(job, scope, settings, lease, document, text_units)
        except KnowledgeGraphSourceNotHeldError as not_held:
            reason = str(not_held)
    if revision is None:
        set_document_graph_status(
            scope.type, document_id, GRAPH_STATUS_NOT_INCLUDED, reason=reason, graph_version=None,
        )
        queue_graph_build(scope.key, job.get("requested_by"))
        return {"outcome": OUTCOME_NOT_INCLUDED, "source_revision": None}

    set_document_graph_status(scope.type, document_id, GRAPH_STATUS_EXTRACTED)
    queue_graph_build(scope.key, job.get("requested_by"))
    return {"outcome": OUTCOME_EXTRACTED, "source_revision": revision}


# ---------------------------------------------------------------------------
# Conversations, memories, generated files, prompts and agents
# ---------------------------------------------------------------------------

def _named_in_activity(source_type, source_id, per_viewer):
    """How an activity record names a source. A group's owner reads those records and may not be in
    the conversation, so then only the kind of source is given."""
    if source_type == SOURCE_DOCUMENT:
        return {"document_id": source_id}
    return {"source_type": source_type, **({} if per_viewer else {"source_id": source_id})}


def _is_content_job(job):
    return (job.get("source_type") or SOURCE_DOCUMENT) != SOURCE_DOCUMENT


def _forget_source(scope, source_id):
    """Drop an item that is not in the graph's audience, or not in the graph, any more."""
    # The job goes first: a worker that loses its job deletes what it saved after this.
    delete_graph_job(scope.key, JOB_EXTRACT_SOURCE, source_id)
    delete_source_extractions(source_id)


def _is_resting(source):
    """Whether a conversation has been quiet long enough to read. Without a usable time it has."""
    try:
        updated_at = datetime.fromisoformat(source.updated_at.replace("Z", "+00:00"))
    except ValueError:
        return True
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    return updated_at <= datetime.now(timezone.utc) - timedelta(minutes=CONVERSATION_REST_MINUTES)


def _run_scan_sources(job, scope, settings, lease):
    """Queue what is new or changed, drop what is gone, and build when either happened."""
    current = list_included_sources(scope.type, scope.id, settings=settings)
    known = {entry["source_id"]: entry for entry in list_source_jobs(scope.key) if _is_content_job(entry)}
    changed = False
    for source_id in known.keys() - current.keys():
        _forget_source(scope, source_id)
        changed = True
    for source_id, source in current.items():
        # An item that failed keeps its marker, so it is tried again when it changes, like a document.
        if not source.is_read or (known.get(source_id) or {}).get("source_marker") == source.marker:
            continue
        if source.source_type == SOURCE_CONVERSATION and not _is_resting(source):
            continue
        queue_graph_job(
            scope.key, JOB_EXTRACT_SOURCE, source_type=source.source_type, source_id=source_id,
            source_marker=source.marker, requested_by=source.owner_id or job.get("requested_by"),
        )
        lease.keep()
    # Prompts and agents need no reading, so only a build can take their changes in.
    records = sorted((source_id, source.marker) for source_id, source in current.items() if not source.is_read)
    digest = hashlib.sha256(json.dumps(records).encode("utf-8")).hexdigest() if records else ""
    if changed or digest != (job.get("source_digest") or ""):
        queue_graph_build(scope.key, job.get("requested_by"))
    return {"outcome": "scanned", "source_digest": digest}


def _read_generated_file(source, scope):
    """Return ``(text_units, cited_ids)`` of a generated file, or None when its owner may not open it."""
    try:
        # What a file was made from can need its own permission, which its conversation does not show.
        assert_generated_chat_artifact_is_published_for_user(source.owner_id, source.record)
    except (PermissionError, LookupError, ValueError):
        return None
    cited = cited_document_ids(read_answers_with_file(source))
    if os.path.splitext(source.record.get("filename") or "")[1].lower() not in READABLE_FILE_EXTENSIONS:
        return [], cited
    content = download_blob_content(source.record.get("blob_container"), source.record.get("blob_path"))
    if len(content) > MAX_FILE_TEXT_BYTES:
        log_event(
            "[KNOWLEDGE_GRAPH] A generated file is too large to read. It joins by name and summary.",
            extra={"scope_type": scope.type, "file_bytes": len(content)}, level=logging.WARNING,
        )
        return [], cited
    return build_text_units(source.item_id, content.decode("utf-8", errors="replace"), 1), cited


def _run_extract_content(job, scope, settings, lease):
    """Read one conversation, memory or generated file, after asking again whether it belongs here."""
    source_id = job["source_id"]
    source = get_included_source(scope.type, scope.id, source_id, settings)
    if source is None:
        _forget_source(scope, source_id)
        queue_graph_build(scope.key, job.get("requested_by"))
        return None
    scope.user_id = scope.user_id or source.owner_id
    if source.source_type == SOURCE_CONVERSATION:
        messages = read_conversation_messages(source)
        text_units, cited = conversation_text_units(messages), cited_document_ids(messages)
    elif source.source_type == SOURCE_MEMORY:
        text_units, cited = build_text_units(source.item_id, source.description, 1), []
    else:
        text_units, cited = _read_generated_file(source, scope) or (None, [])
    results = {"cited_document_ids": cited, "source_name": source.name, "source_revision": None}
    if text_units:
        results.update(
            outcome=OUTCOME_EXTRACTED,
            source_revision=_extract_with_model(
                job, scope, settings, lease, {"id": source_id}, text_units, source_type=source.source_type,
                per_viewer=source.per_viewer,
            ),
        )
    else:
        # What was read from it before is not its text any more.
        delete_source_extractions(source_id)
        described = source.source_type == SOURCE_GENERATED_FILE and text_units is not None
        results["outcome"] = OUTCOME_DESCRIBED if described else OUTCOME_NOT_INCLUDED
    # A change that leaves the text, title and citations alone, such as pinning, needs no new version.
    if any(job.get(name) != value for name, value in results.items()):
        queue_graph_build(scope.key, job.get("requested_by"))
    return results


def _collect_content(scope, job, draft, settings, lease):
    """Add the workspace's content sources to the draft. Returns ``{source_id: error}`` of the failed.

    They are listed again here, so an item whose audience changed after it was read stays out.
    """
    known = {entry["source_id"]: entry for entry in list_source_jobs(scope.key) if _is_content_job(entry)}
    failed, missing = {}, False
    for source_id, source in list_included_sources(scope.type, scope.id, settings=settings).items():
        if not source.is_read:
            draft.add_source(source)
            continue
        entry = known.get(source_id)
        if entry is None:
            continue  # Not read yet; a scan queues it.
        if entry["status"] == JOB_FAILED:
            failed[source_id] = entry.get("error") or describe_failure(JOB_EXTRACT_SOURCE, None, is_document=False)
        elif entry.get("outcome") == OUTCOME_DESCRIBED:
            draft.add_source(source, cited_ids=entry.get("cited_document_ids"))
        elif entry.get("outcome") == OUTCOME_EXTRACTED:
            extraction = get_extraction(source_id, entry["source_revision"])
            if extraction is None:
                queue_graph_job(
                    scope.key, JOB_EXTRACT_SOURCE, source_type=source.source_type, source_id=source_id,
                    requested_by=source.owner_id or job.get("requested_by"),
                )
                missing = True
                continue
            draft.add_source(source, extraction, entry.get("cited_document_ids"))
        lease.keep()
    if missing:
        raise _MissingExtraction()
    return failed


def _workspace_name(scope):
    if scope.type == "personal":
        return "Personal workspace"
    # Imported here: only a graph with prompts or agents needs the workspace's name.
    from functions_group import find_group_by_id
    from functions_public_workspaces import find_public_workspace_by_id

    record = (find_group_by_id if scope.type == "group" else find_public_workspace_by_id)(scope.id) or {}
    return " ".join(str(record.get("name") or "").split()) or "Workspace"


# ---------------------------------------------------------------------------
# Backfill
# ---------------------------------------------------------------------------

def _run_backfill_scope(job, scope, _settings, lease):
    """Queue the workspace's documents. Those read before cost no model call."""
    for document in select_current_documents(_list_own_documents(scope)):
        if not is_graph_document_type(document.get("file_name")):
            mark_document_not_held(scope.type, document["id"])
        elif is_tabular_without_file(document):
            mark_document_not_held(scope.type, document["id"], REASON_NO_STORED_FILE)
        elif _belongs_in_graph(document) and is_document_processing_complete(document.get("status")):
            queue_document_extraction(
                scope.type, scope.id, document["id"], requested_by=job.get("requested_by") or document.get("user_id"),
            )
        lease.keep()
    queue_source_scan(scope.key, requested_by=job.get("requested_by"))
    queue_graph_build(scope.key, job.get("requested_by"))
    return {}


def _run_release_scope(job, scope, _settings, _lease):
    """Clear what the files of a workspace say about its graph, which was turned off."""
    marked = [document for document in _list_own_documents(scope) if document.get("graph_status")]
    for number, document in enumerate(marked):
        if number % RELEASE_BATCH == 0:
            # Turning the graph on again deletes this job, and then this raises.
            renew_graph_job(job, JOB_LEASE_SECONDS)
        clear_document_graph_status(scope.type, document["id"])
    return {"outcome": "released"}


# ---------------------------------------------------------------------------
# Version build
# ---------------------------------------------------------------------------

class _BuildProgress:
    """Records how far a build is, at each new phase and otherwise now and then.

    Losing a progress record never stops a build.
    """

    def __init__(self, scope_key, **file_counts):
        self._scope_key, self._file_counts = scope_key, file_counts
        self._phase, self._total, self._written = None, None, 0.0

    def report(self, phase, completed=None, total=None):
        now = time.monotonic()
        if (phase, total) == (self._phase, self._total) and now - self._written < PROGRESS_WRITE_SECONDS:
            return
        self._phase, self._total, self._written = phase, total, now
        try:
            set_build_progress(self._scope_key, {
                **self._file_counts, "phase": phase, "phase_number": BUILD_PHASES.index(phase) + 1,
                "phase_count": len(BUILD_PHASES), "phase_completed": completed, "phase_total": total,
            })
        except (AzureError, RuntimeError) as error:
            log_event(
                "[KNOWLEDGE_GRAPH] A build's progress could not be recorded.",
                extra={"phase": phase, "error_type": type(error).__name__}, level=logging.WARNING,
            )


def _ignore_progress(_completed, _total):
    """For work that nobody follows."""


class _MissingExtraction(Exception):
    """A document that was read has no stored extraction; it is queued to be read again."""


def _collect_sources(scope, job, documents, draft, lease):
    """Add every document that was read to the draft. Returns ``{document_id: error}`` of the failed."""
    failed, missing = {}, False
    for source in list_source_jobs(scope.key):
        document = documents.get(source["source_id"])
        if document is None or not _belongs_in_graph(document):
            continue
        if source["status"] == JOB_FAILED:
            failed[document["id"]] = source.get("error") or describe_failure(JOB_EXTRACT_SOURCE, None)
        elif source.get("outcome") == OUTCOME_EXTRACTED:
            extraction = get_extraction(document["id"], source["source_revision"])
            if extraction is None:
                queue_document_extraction(
                    scope.type, scope.id, document["id"], requested_by=job.get("requested_by"),
                )
                missing = True
                continue
            draft.add_document(document, extraction)
        lease.keep()
    if missing:
        raise _MissingExtraction()
    return failed


def _embed_entities(scope, texts, files, lease, *, keep=True, report=_ignore_progress):
    """Return ``(profile, vectors)``, one row per text, embedding only text not seen at the last build.

    ``keep`` stores the vectors for the next build, in place of those of the last one.
    """
    profile = active_embedding_profile(read_embedding_settings())
    hashes = [hashlib.sha256(text.encode("utf-8")).hexdigest() for text in texts]
    known = {}
    if files is not None:
        try:
            known = files.load_embeddings(scope.key, profile.profile_id)
        except (AzureError, OSError, ValueError, KeyError) as error:
            log_event(
                "[KNOWLEDGE_GRAPH] The stored entity embeddings could not be used; they are made again.",
                extra={"error_type": type(error).__name__}, level=logging.WARNING,
            )
    # 32-bit rows: as Python lists the vectors of a large graph would take many times the memory.
    vectors = numpy.empty((len(texts), profile.dimensions), dtype=numpy.float32)
    new = []
    for row, text_hash in enumerate(hashes):
        if text_hash in known:
            vectors[row] = known[text_hash]
        else:
            new.append(row)
    tokens = 0
    for start in range(0, len(new), EMBEDDING_BATCH):
        report(start, len(new))
        rows = new[start:start + EMBEDDING_BATCH]
        for row, (vector, usage) in zip(
            rows, generate_embeddings_batch([texts[row] for row in rows], profile=profile), strict=True,
        ):
            vectors[row] = vector
            tokens += (usage or {}).get("total_tokens", 0)
        lease.keep()
    if tokens:
        log_token_usage(
            user_id=scope.user_id, token_type="embedding", total_tokens=tokens, model=profile.deployment,
            workspace_type=scope.type, additional_context={"source": "knowledge_graph", "step": "embed_entities"},
            **scope.workspace_arguments,
        )
    if keep and files is not None and new:
        try:
            files.save_embeddings(scope.key, profile.profile_id, hashes, vectors)
        except (AzureError, OSError) as error:
            log_event(
                "[KNOWLEDGE_GRAPH] The entity embeddings could not be stored for the next build.",
                extra={"error_type": type(error).__name__}, level=logging.WARNING,
            )
    return profile, vectors


def _merge_entities(scope, draft, keys, vectors, settings, lease):
    selection = get_knowledge_graph_extraction_model_selection(settings)
    usage, model_failed = Counter(empty_token_usage()), False

    def decide(questions):
        nonlocal model_failed
        lease.keep()
        if model_failed:
            return None
        try:
            result = decide_entity_merges(
                questions, model_selection=selection, settings=settings,
                identity_context={"user_id": scope.user_id},
            )
        except KnowledgeGraphExtractionError as error:
            # The graph is right without these merges, only less joined up. The next build asks again.
            usage.update(error.token_usage)
            model_failed = error.code in MODEL_WIDE_FAILURE_CODES
            return None
        usage.update(result["token_usage"])
        return result["answers"]

    draft.merge_new_entities(keys, vectors, decide)
    _log_tokens(scope, "merge_entities", usage, selection)
    return dict(usage)


def _index_entities(graph_key, nodes, entity_keys, rows, profile, vectors, lease, report=_ignore_progress):
    """Fill the entity index. Returns False when an administrator has not created it."""
    by_id = {node["id"]: node for node in nodes}
    node_ids = list(entity_keys)
    try:
        for start in range(0, len(node_ids), WRITE_BATCH):
            report(start, len(node_ids))
            index_graph_entities(graph_key, [{
                "node_id": node_id, "name": by_id[node_id]["name"], "entity_type": by_id[node_id]["entity_type"],
                "description": by_id[node_id]["description"],
                "embedding": EmbeddingVector(vectors[rows[entity_keys[node_id]]].tolist(), profile),
            } for node_id in node_ids[start:start + WRITE_BATCH]])
            lease.keep()
    except ResourceNotFoundError:
        log_event(
            "[KNOWLEDGE_GRAPH] The graph search index does not exist. The version cannot be searched yet.",
            level=logging.WARNING,
        )
        return False
    return True


def _save_snapshot(files, scope, version, content):
    if files is None:
        return None
    try:
        return files.save_snapshot(scope.key, version, content)
    except (AzureError, OSError, RuntimeError) as error:
        log_event(
            "[KNOWLEDGE_GRAPH] The version's snapshot could not be stored. The version is published without it.",
            extra={"version": version, "error_type": type(error).__name__}, level=logging.WARNING,
        )
        return None


def _discard_version(graph_key):
    try:
        delete_version(graph_key)
    except (AzureError, RuntimeError) as error:
        # The next publish removes builds older than itself.
        log_event(
            "[KNOWLEDGE_GRAPH] An unfinished version could not be removed.",
            extra={"error_type": type(error).__name__}, level=logging.WARNING,
        )


def _update_document_statuses(scope, all_documents, included, failed, version):
    """Show on each document whether the published version holds it."""
    for document in all_documents:
        document_id = document["id"]
        if document_id in included:
            values = {"status": GRAPH_STATUS_IN_GRAPH, "graph_version": version}
        elif document_id in failed:
            values = {"status": GRAPH_STATUS_FAILED, "error": failed[document_id], "graph_version": None}
        elif document.get("graph_version") is not None:
            # An older revision, or a document that no longer belongs in the graph.
            values = {"status": GRAPH_STATUS_NOT_INCLUDED, "graph_version": None}
        else:
            continue
        try:
            set_document_graph_status(scope.type, document_id, values.pop("status"), **values)
        except AzureError as error:
            log_event(
                "[KNOWLEDGE_GRAPH] A document's graph status could not be updated.",
                extra={"document_id": document_id, "error_type": type(error).__name__}, level=logging.WARNING,
            )


def _run_build_version(job, scope, settings, lease):
    all_documents = _list_own_documents(scope)
    draft = GraphDraft()
    try:
        failed = _collect_sources(
            scope, job, {document["id"]: document for document in select_current_documents(all_documents)},
            draft, lease,
        )
        failed.update(_collect_content(scope, job, draft, settings, lease))
    except _MissingExtraction:
        return {"outcome": "waiting"}  # Reading it again queues another build.
    published_key = get_published_graph_key(scope.key)
    included = {document["id"] for document in draft.documents}
    if not included and not draft.sources and published_key is None:
        _update_document_statuses(scope, all_documents, included, failed, None)
        return {"outcome": "nothing_to_build"}

    failed_documents = sum(is_document_source(source_id) for source_id in failed)
    record = create_version(scope.key)
    graph_key, version = record["id"], record["version"]
    progress = _BuildProgress(
        scope.key, total_documents=len(included) + failed_documents, completed_documents=len(included),
        failed_documents=failed_documents,
    )
    try:
        progress.report(PHASE_EMBEDDING)
        if any(not source.is_read for source, _cited in draft.sources):
            draft.workspace_name = _workspace_name(scope)
        files = get_knowledge_graph_files(settings)
        draft.carry_forward(list_entity_nodes(published_key))
        draft.merge_aliases()
        keys = draft.ordered_keys()
        profile, vectors = _embed_entities(
            scope, [draft.embedding_text(key) for key in keys], files, lease,
            report=partial(progress.report, PHASE_EMBEDDING),
        ) if keys else (None, None)
        progress.report(PHASE_MERGING)
        usage = _merge_entities(scope, draft, keys, vectors, settings, lease) if keys else empty_token_usage()

        nodes, edges, entity_keys = draft.build()
        progress.report(PHASE_THEMES)
        clusters = detect_themes(nodes, edges, list_node_clusters(published_key))
        carried = prepare_theme_summaries(clusters, nodes, edges, list_clusters(published_key), settings)
        lease.keep()
        elements = [*nodes, *edges, *clusters]
        for start in range(0, len(elements), WRITE_BATCH):
            progress.report(PHASE_WRITING, start, len(elements))
            write_graph_elements(graph_key, elements[start:start + WRITE_BATCH])
            lease.keep()
        progress.report(PHASE_INDEXING)
        indexed = _index_entities(
            graph_key, nodes, entity_keys, {key: row for row, key in enumerate(keys)}, profile, vectors, lease,
            report=partial(progress.report, PHASE_INDEXING),
        )
        progress.report(PHASE_PUBLISHING)
        snapshot_path = _save_snapshot(files, scope, version, {
            "scope_key": scope.key, "version": version, "ontology": get_ontology(scope.key),
            "excluded_document_ids": list(failed), "nodes": nodes, "edges": edges, "clusters": clusters,
        })
        details = {
            "version": version, "document_count": len(included), "excluded_document_count": len(failed),
            "source_counts": dict(Counter(source.source_type for source, _cited in draft.sources)),
            "node_count": len(nodes), "edge_count": len(edges), "entity_index_ready": indexed,
            "merge_pending_count": len(draft.merge_pending),
            "theme_count": sum(cluster["level"] == LEVEL_THEME for cluster in clusters),
            "carried_summary_count": carried,
        }
        record_version_details(
            graph_key, snapshot_path=snapshot_path,
            **{name: details[name] for name in (
                "document_count", "source_counts", "entity_index_ready", "merge_pending_count", "theme_count",
            )},
        )
        # Totals of a version that holds conversations tell of those a reader of the activity cannot open.
        reported = {
            name: value for name, value in details.items()
            if name not in ("node_count", "edge_count", "source_counts", "merge_pending_count", "excluded_document_count")
        } if any(source.per_viewer for source, _cited in draft.sources) else details
        log_knowledge_graph_activity(
            "knowledge_graph_version_build", scope.user_id, scope.type, scope.id, "succeeded",
            {**reported, "token_usage": usage},
        )
        # The last moment to notice that another worker took over; after this readers switch.
        renew_graph_job(job, JOB_LEASE_SECONDS)
        published = publish_version(scope.key, version, excluded_document_ids=list(failed))
    except KnowledgeGraphVersionSupersededError:
        _discard_version(graph_key)
        return {"outcome": "superseded"}
    except BaseException:
        if get_published_graph_key(scope.key) != graph_key:
            _discard_version(graph_key)
        raise
    set_build_progress(scope.key, None)
    log_knowledge_graph_activity(
        "knowledge_graph_version_publish", scope.user_id, scope.type, scope.id, "succeeded",
        {**reported, **({"size_bytes": published["size_bytes"]} if reported is details else {})},
    )
    _update_document_statuses(scope, all_documents, included, failed, version)
    if files is not None:
        try:
            files.delete_other_snapshots(scope.key, {entry["version"] for entry in list_versions(scope.key)})
        except AzureError as error:
            log_event(
                "[KNOWLEDGE_GRAPH] Snapshots of removed versions could not be deleted. The next publish tries again.",
                extra={"error_type": type(error).__name__}, level=logging.WARNING,
            )
    return {"outcome": "published", "version": version}


_SEARCH_CACHE_RESETS = {
    "personal": invalidate_personal_search_cache, "group": invalidate_group_search_cache,
    "public": invalidate_public_workspace_search_cache,
}


def _run_index_version(job, scope, settings, lease):
    """Put the published version in the entity index, for one that was built without it.

    Entry ids follow from the version and the node, so running this again changes nothing.
    """
    graph_key = get_published_graph_key(scope.key)
    nodes = list_entity_index_nodes(graph_key)
    if graph_key is None:
        return {"outcome": "nothing_to_index"}
    profile = vectors = None
    if nodes:
        # Not kept: the build's own vectors also hold entities that were merged away.
        profile, vectors = _embed_entities(
            scope, [
                entity_embedding_text(node["name"], node["entity_type"], node.get("description") or "")
                for node in nodes
            ], get_knowledge_graph_files(settings), lease, keep=False,
        )
    if not _index_entities(
        graph_key, nodes, {node["id"]: node["id"] for node in nodes},
        {node["id"]: row for row, node in enumerate(nodes)}, profile, vectors, lease,
    ):
        return {"outcome": "index_missing"}
    try:
        record_version_details(graph_key, entity_index_ready=True)
    except KnowledgeGraphVersionError:
        # A newer version was published and this one removed while it was being indexed.
        delete_graph_index_entries(graph_key, [node["id"] for node in nodes])
        return {"outcome": "superseded"}
    # A search kept from before found nothing in this version, which has the same number now.
    _SEARCH_CACHE_RESETS[scope.type](scope.id)
    return {"outcome": "indexed"}


# ---------------------------------------------------------------------------
# Running jobs
# ---------------------------------------------------------------------------

_RUNNERS = {
    JOB_EXTRACT_SOURCE: _run_extract_source,
    JOB_BACKFILL_SCOPE: _run_backfill_scope,
    JOB_BUILD_VERSION: _run_build_version,
    JOB_INDEX_VERSION: _run_index_version,
    JOB_SCAN_SOURCES: _run_scan_sources,
    JOB_RELEASE_SCOPE: _run_release_scope,
}
_ACTIVITY_TYPES = {
    JOB_EXTRACT_SOURCE: "knowledge_graph_extraction", JOB_BUILD_VERSION: "knowledge_graph_version_build",
}


def _record_failure(job, scope, error):
    job_type, code = job["job_type"], classify_failure(error)
    reads_source = job_type == JOB_EXTRACT_SOURCE
    is_document = reads_source and not _is_content_job(job)
    message = describe_failure(job_type, code, is_document=is_document)
    retry_in = retry_delay_seconds(job_type, code, int(job.get("failures") or 0))
    log_event(
        "[KNOWLEDGE_GRAPH] A job failed.",
        extra={
            "job_type": job_type, "scope_type": scope.type, "attempts": job["attempts"],
            "will_retry": retry_in is not None, "error_type": type(error).__name__, "code": code,
        },
        level=logging.WARNING if retry_in is not None else logging.ERROR,
        exceptionTraceback=not isinstance(error, KnowledgeGraphExtractionError),
    )
    saved = finish_graph_job(
        job, status=JOB_FAILED, error=message, failure_code=code, retry_in_seconds=retry_in,
        # The next reading is news to the graph even when it finds what the last good one found.
        **({"outcome": None} if reads_source and not is_document else {}),
    )
    if job_type == JOB_BUILD_VERSION:
        _clear_stopped_build(scope, given_up=saved["status"] == JOB_FAILED)
    if reads_source:
        if saved["status"] == JOB_FAILED:
            if is_document:
                set_document_graph_status(
                    scope.type, job["source_id"], GRAPH_STATUS_FAILED, error=message, graph_version=None,
                )
            # The other documents are published without this one.
            queue_graph_build(scope.key, job.get("requested_by"))
        elif is_document:
            set_document_graph_status(scope.type, job["source_id"], GRAPH_STATUS_QUEUED)
    if saved["status"] == JOB_FAILED and job_type in _ACTIVITY_TYPES:
        log_knowledge_graph_activity(
            _ACTIVITY_TYPES[job_type], scope.user_id, scope.type, scope.id, "failed",
            {
                **_named_in_activity(
                    job.get("source_type") or SOURCE_DOCUMENT, job.get("source_id"), scope.type == "group",
                ),
                "error": message, "code": code, "attempts": job["attempts"],
            },
        )


def _clear_stopped_build(scope, *, given_up):
    set_build_progress(scope.key, None)
    if given_up:
        # A build removes its own version when it fails, but not when its process went down with it.
        for record in list_versions(scope.key):
            if record["status"] == VERSION_BUILDING:
                _discard_version(record["id"])


def _drop_job(job, scope):
    """The workspace's graph was turned off, or on again before its files' status was cleared."""
    delete_graph_job(scope.key, job["job_type"], job.get("source_id"))
    if job["job_type"] == JOB_EXTRACT_SOURCE and not _is_content_job(job):
        clear_document_graph_status(scope.type, job["source_id"])


def run_graph_job(job):
    """Run one claimed job and record how it ended. Never raises."""
    scope = _Scope(job["scope_key"], job.get("requested_by"))
    try:
        settings = get_settings()
        enabled = is_knowledge_graph_enabled_for_scope(scope.type, scope.id, settings)
        if enabled == (job["job_type"] == JOB_RELEASE_SCOPE):
            _drop_job(job, scope)
            return
        if job["attempts"] - int(job.get("failures") or 0) > MAX_ATTEMPTS:
            # Its lease ran out every time: the process went down with it, or it takes too long.
            raise KnowledgeGraphJobInterruptedError("The job did not finish within its attempts.")
        with _Lease(job) as lease:
            results = _RUNNERS[job["job_type"]](job, scope, settings, lease)
        if results is not None:
            finish_graph_job(job, status=JOB_SUCCEEDED, **results)
    except KnowledgeGraphJobLostError:
        _clean_up_after_lost_job(job, scope)
    except Exception as error:
        try:
            _record_failure(job, scope, error)
        except KnowledgeGraphJobLostError:
            _clean_up_after_lost_job(job, scope)
        except Exception as record_error:
            # The lease runs out and another worker takes the job.
            log_event(
                "[KNOWLEDGE_GRAPH] A job's failure could not be recorded.",
                extra={"job_type": job["job_type"], "error_type": type(record_error).__name__},
                level=logging.ERROR,
            )


def _clean_up_after_lost_job(job, scope):
    """An item deleted while it was being read must not leave its content behind."""
    log_event(
        "[KNOWLEDGE_GRAPH] A job was taken over or deleted while it ran.",
        extra={"job_type": job["job_type"], "scope_type": scope.type}, level=logging.INFO,
    )
    if job["job_type"] == JOB_EXTRACT_SOURCE:
        try:
            read = (
                get_included_source(scope.type, scope.id, job["source_id"]) if _is_content_job(job)
                else _read_document(scope, job["source_id"])
            )
            if read is None:
                delete_source_extractions(job["source_id"])
        except AzureError as error:
            log_event(
                "[KNOWLEDGE_GRAPH] The extraction of a deleted document could not be removed.",
                extra={"document_id": job["source_id"], "error_type": type(error).__name__}, level=logging.ERROR,
            )


def claim_due_jobs(limit):
    """Claim up to ``limit`` jobs: documents first, then builds that have nothing left to wait for.

    Indexing a finished graph goes ahead of both. It is short, and until it is done search
    finds nothing in that graph.
    """
    claimed = []
    for job_type in (JOB_INDEX_VERSION, JOB_BACKFILL_SCOPE, JOB_SCAN_SOURCES, JOB_EXTRACT_SOURCE):
        if len(claimed) < limit:
            for job in list_due_graph_jobs(job_type, limit - len(claimed)):
                claimed.append(claim_graph_job(job, JOB_LEASE_SECONDS))
            claimed = [job for job in claimed if job]
    if len(claimed) < limit:
        # A workspace has one build job, so this list is as long as there are workspaces with one due.
        for job in list_due_graph_jobs(JOB_BUILD_VERSION, 1000):
            if len(claimed) == limit:
                break
            if not has_unfinished_source_jobs(job["scope_key"]):
                build = claim_graph_job(job, JOB_LEASE_SECONDS)
                if build:
                    claimed.append(build)
    if len(claimed) < limit:
        claimed.extend(_claim_release_jobs(limit - len(claimed)))
    return claimed


def _claim_release_jobs(limit):
    """Claim up to ``limit`` jobs that clear files' status, of workspaces no other job is at work on.

    A build that was running when the graph was turned off would write the status again.
    """
    claimed = []
    for job in list_due_graph_jobs(JOB_RELEASE_SCOPE, 1000):
        if len(claimed) == limit:
            break
        if not has_running_graph_jobs(job["scope_key"]):
            release = claim_graph_job(job, JOB_LEASE_SECONDS)
            if release:
                claimed.append(release)
    return claimed


# ---------------------------------------------------------------------------
# Changed admin settings
# ---------------------------------------------------------------------------

def _settings_fingerprint(settings):
    values = {key: settings.get(key) for key in RECONCILED_SETTINGS}
    # A reader that changed has every workspace read again once. Unchanged files cost nothing then.
    values["reader_revisions"] = READER_REVISIONS
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _scopes_turned_on_by_owners():
    for scope_type, container, field in (
        ("group", cosmos_groups_container, "c.knowledge_graph.enabled"),
        ("public", cosmos_public_workspaces_container, "c.knowledge_graph.enabled"),
        ("personal", cosmos_user_settings_container, "c.settings.knowledge_graph_enabled"),
    ):
        for scope_id in container.query_items(
            query=f"SELECT VALUE c.id FROM c WHERE {field} = true", enable_cross_partition_query=True,
        ):
            yield scope_type, scope_id


def reconcile_changed_settings(settings):
    """Queue a backfill for every workspace that an administrator's change may have let in.

    The files of a workspace that is not allowed, or no longer, have their graph status cleared.
    An owner's choice is kept while administrators disallow it, so allowing workspaces again
    turns their graphs back on without any request from the owner. Choosing another model also
    comes through here, which gives documents that failed on the old one another try.
    Returns the fingerprint of the settings handled.
    """
    fingerprint = _settings_fingerprint(settings)
    if get_reconciled_settings_fingerprint() != fingerprint:
        for scope_type, scope_id in _scopes_turned_on_by_owners():
            scope_key = build_knowledge_graph_scope_key(scope_type, scope_id)
            if is_knowledge_graph_allowed_for_scope(scope_type, scope_id, settings):
                queue_scope_backfill(scope_key)
            else:
                queue_graph_job(scope_key, JOB_RELEASE_SCOPE)
        save_reconciled_settings_fingerprint(fingerprint)
    return fingerprint


def queue_due_source_scans(settings, now=None):
    """Once per interval, have every workspace whose graph is on look for changed sources.

    Returns when the next one is due. Conversations and the rest are picked up here, on a
    schedule, and not when they change.
    """
    now, interval = now or datetime.now(timezone.utc), timedelta(minutes=SOURCE_SCAN_MINUTES)
    last = get_last_source_scan()
    if last is not None and datetime.fromisoformat(last) + interval > now:
        return datetime.fromisoformat(last) + interval
    for scope_type, scope_id in _scopes_turned_on_by_owners():
        if is_knowledge_graph_allowed_for_scope(scope_type, scope_id, settings):
            queue_source_scan(build_knowledge_graph_scope_key(scope_type, scope_id))
    save_last_source_scan(now.isoformat())
    return now + interval


# ---------------------------------------------------------------------------
# The entity index, for administrators
# ---------------------------------------------------------------------------

def _published_versions_in_use(settings):
    """The published version of every workspace whose graph is on now."""
    turned_on = {
        build_knowledge_graph_scope_key(scope_type, scope_id)
        for scope_type, scope_id in _scopes_turned_on_by_owners()
        if is_knowledge_graph_allowed_for_scope(scope_type, scope_id, settings)
    }
    return [version for version in list_published_versions() if version["scope_key"] in turned_on]


def get_entity_index_progress(settings):
    """Return ``{published, waiting, jobs}``: graphs in use, those not searchable yet, and unfinished jobs."""
    versions = _published_versions_in_use(settings)
    return {
        "published": len(versions),
        "waiting": sum(not version["entity_index_ready"] for version in versions),
        "jobs": count_unfinished_graph_jobs(JOB_INDEX_VERSION),
    }


def queue_entity_index_jobs(settings, *, requested_by=None, everything=False):
    """Queue a job for every graph that is not searchable yet and return how many.

    ``everything`` also takes the graphs recorded as indexed, for an index that was created
    again or was given new fields and holds nothing of theirs.
    """
    versions = [
        version for version in _published_versions_in_use(settings)
        if everything or not version["entity_index_ready"]
    ]
    for version in versions:
        if version["entity_index_ready"]:
            record_version_details(version["graph_key"], entity_index_ready=False)
        queue_graph_job(version["scope_key"], JOB_INDEX_VERSION, requested_by=requested_by)
    return len(versions)


# ---------------------------------------------------------------------------
# The loop's side
# ---------------------------------------------------------------------------

class KnowledgeGraphWorker:
    """Runs due jobs on a few threads of this process."""

    def __init__(self, *, acquire_lock, release_lock, app=None):
        self._acquire_lock, self._release_lock, self._app = acquire_lock, release_lock, app
        self._threads, self._fingerprint, self._next_scan = [], None, None
        # The settings with which the graph was off everywhere and nothing was left to clear.
        self._at_rest = None

    def _is_at_rest(self, settings):
        """Whether the graph is off for the whole application and no file still says otherwise."""
        fingerprint = _settings_fingerprint(settings)
        if self._at_rest != fingerprint and (
            get_reconciled_settings_fingerprint() is None  # It was never on.
            or (self._fingerprint == fingerprint and not count_unfinished_graph_jobs(JOB_RELEASE_SCOPE))
        ):
            self._at_rest = fingerprint
        return self._at_rest == fingerprint

    def tick(self):
        """Start what is due and there is room for. Returns the number of jobs started."""
        self._threads = [thread for thread in self._threads if thread.is_alive()]
        free, settings = CONCURRENT_JOBS - len(self._threads), get_settings()
        turned_on = settings.get("enable_knowledge_graph", False)
        if not free or (not turned_on and self._is_at_rest(settings)):
            return 0
        lock = self._acquire_lock("knowledge_graph_job_scan", lease_seconds=300)
        if not lock:
            return 0
        try:
            if self._fingerprint != _settings_fingerprint(settings):
                self._fingerprint = reconcile_changed_settings(settings)
            if not turned_on:
                jobs = _claim_release_jobs(free)
            else:
                if self._next_scan is None or self._next_scan <= datetime.now(timezone.utc):
                    self._next_scan = queue_due_source_scans(settings)
                jobs = claim_due_jobs(free)
        finally:
            self._release_lock(lock)
        for job in jobs:
            # Daemon threads, so a job never holds up the process when it is told to stop.
            thread = threading.Thread(target=self._run, args=(job,), daemon=True, name="knowledge-graph-job")
            thread.start()
            self._threads.append(thread)
        return len(jobs)

    def _run(self, job):
        with catalog_scope(), self._app.app_context() if self._app is not None else nullcontext():
            run_graph_job(job)


__all__ = [
    "KnowledgeGraphWorker", "claim_due_jobs", "get_entity_index_progress", "queue_entity_index_jobs",
    "queue_due_source_scans", "reconcile_changed_settings", "run_graph_job",
]
