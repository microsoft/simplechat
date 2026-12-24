# knowledge_graph_world.py
"""
In-memory installation for the knowledge graph job tests.

Version: 1.0.416
Implemented in: 1.0.362

Cosmos, AI Search and Blob are in memory and the model is scripted; the store, queue, extraction,
build and worker modules run for real. A document's text is a list of chunks. In a chunk each line
is either ``Name | Type | description`` for an entity or ``Name > relationship > Name``.
"""

import hashlib
import json
import re
from copy import deepcopy
from types import SimpleNamespace

from azure.core.exceptions import ResourceNotFoundError
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import CosmosResourceNotFoundError

import functions_collaboration_participation as participation
import functions_group
import functions_knowledge_graph_content as content
import functions_knowledge_graph_extraction as extraction
import functions_knowledge_graph_files as files
import functions_knowledge_graph_jobs as jobs
import functions_knowledge_graph_queue as queue
import functions_knowledge_graph_reads as reads
import functions_knowledge_graph_settings as graph_settings
import functions_knowledge_graph_store as store
from test_knowledge_graph_store import GraphContainer, SearchIndex
from test_support.cosmos_query_guard import assert_cosmos_query_supported


GROUP = "g-1"
SCOPE = f"group:{GROUP}"
USER = "user-1"
DUE_JOBS = (
    "SELECT * FROM c WHERE c.item_type = 'job' AND c.job_type = @job_type AND "
    "((c.status = 'queued' AND c.not_before <= @now) OR "
    "(c.status = 'running' AND c.lease_expires_at <= @now)) "
    "ORDER BY c.created_at OFFSET 0 LIMIT @limit"
)
UNFINISHED_JOBS = (
    "SELECT VALUE COUNT(1) FROM c WHERE c.item_type = 'job' AND "
    "ARRAY_CONTAINS(@job_types, c.job_type) AND ARRAY_CONTAINS(@statuses, c.status)"
)
OLDER_EXTRACTIONS = "SELECT VALUE c.id FROM c WHERE c.source_revision != @revision"
INDEX_NODES = (
    "SELECT c.id, c.name, c.entity_type, c.description FROM c "
    "WHERE c.item_type = 'node' AND c.node_kind = 'entity'"
)
PUBLISHED_STATES = (
    "SELECT c.scope_key, c.published_version FROM c "
    "WHERE c.item_type = 'workspace_state' AND c.published_version > 0"
)
PUBLISHED_VERSIONS = (
    "SELECT c.id, c.scope_key, c.version, c.entity_index_ready FROM c "
    "WHERE c.item_type = 'version' AND c.status = 'published'"
)
JOB_COUNT = (
    "SELECT VALUE COUNT(1) FROM c WHERE c.item_type = 'job' AND c.job_type = @job_type AND "
    "(c.status = 'queued' OR c.status = 'running')"
)
ENTITY_NODES = (
    "SELECT c.id, c.name, c.entity_type, c.aliases, c.attributes FROM c "
    "WHERE c.item_type = 'node' AND c.node_kind = 'entity'"
)


class JobGraphContainer(GraphContainer):
    """The store tests' container plus the queries of the job system, each matched word for word."""

    def query_items(self, query, parameters=None, partition_key=None, enable_cross_partition_query=False):
        params = {entry["name"]: entry["value"] for entry in parameters or []}
        rows = [
            deepcopy(row) for (partition, _), row in self.items.items()
            if enable_cross_partition_query or partition == partition_key
        ]
        if query == DUE_JOBS:
            assert enable_cross_partition_query and partition_key is None
            now = params["@now"]
            rows = [row for row in rows if row["item_type"] == "job" and row["job_type"] == params["@job_type"] and (
                (row["status"] == "queued" and row["not_before"] <= now)
                or (row["status"] == "running" and row["lease_expires_at"] <= now)
            )]
            answer = sorted(rows, key=lambda row: row["created_at"])[:params["@limit"]]
        elif query == UNFINISHED_JOBS:
            answer = [sum(
                row["item_type"] == "job" and row["job_type"] in params["@job_types"]
                and row["status"] in params["@statuses"] for row in rows
            )]
        elif query == OLDER_EXTRACTIONS:
            answer = [row["id"] for row in rows if row["source_revision"] != params["@revision"]]
        elif query.startswith("SELECT c.id, c.source_id FROM c WHERE c.source_id = @source_id"):
            assert enable_cross_partition_query
            prefix = params.get("@child_prefix")
            answer = [
                {"id": row["id"], "source_id": row["source_id"]} for row in rows
                if row["source_id"] == params["@source_id"] or (prefix and row["source_id"].startswith(prefix))
            ]
        elif query == INDEX_NODES:
            answer = [
                {name: row.get(name) for name in ("id", "name", "entity_type", "description")}
                for row in rows if row["item_type"] == "node" and row["node_kind"] == "entity"
            ]
        elif query == PUBLISHED_STATES:
            assert enable_cross_partition_query
            answer = [
                {name: row[name] for name in ("scope_key", "published_version")} for row in rows
                if row["item_type"] == "workspace_state" and (row["published_version"] or 0) > 0
            ]
        elif query == PUBLISHED_VERSIONS:
            assert enable_cross_partition_query
            answer = [
                {name: row[name] for name in ("id", "scope_key", "version", "entity_index_ready") if name in row}
                for row in rows if row["item_type"] == "version" and row["status"] == "published"
            ]
        elif query == JOB_COUNT:
            assert enable_cross_partition_query
            answer = [sum(
                row["item_type"] == "job" and row["job_type"] == params["@job_type"]
                and row["status"] in ("queued", "running") for row in rows
            )]
        elif query == ENTITY_NODES:
            answer = [
                {name: row.get(name) for name in ("id", "name", "entity_type", "aliases", "attributes")}
                for row in rows if row["item_type"] == "node" and row["node_kind"] == "entity"
            ]
        else:
            assert not enable_cross_partition_query, "Only the job loop and the index status read every workspace."
            return super().query_items(query, parameters, partition_key)
        assert_cosmos_query_supported(query)
        return iter(answer)


class DocumentContainer:
    """Document records with the patch and the owner query the graph modules use."""

    def __init__(self, owner_field):
        self.owner_field, self.items = owner_field, {}

    def read_item(self, item, partition_key):
        assert item == partition_key
        if item not in self.items:
            raise CosmosResourceNotFoundError(status_code=404, message="Test document not found")
        return CosmosDict(deepcopy(self.items[item]), response_headers={})

    def patch_item(self, item, partition_key, patch_operations):
        self.read_item(item, partition_key)
        assert len(patch_operations) <= 10, "Cosmos takes at most ten operations in one patch."
        for operation in patch_operations:
            assert operation["op"] == "set" and operation["path"].startswith("/graph_")
            self.items[item][operation["path"][1:]] = operation["value"]

    def query_items(self, query, parameters, enable_cross_partition_query):
        assert query == f"SELECT * FROM c WHERE c.{self.owner_field} = @scope_id" and enable_cross_partition_query
        assert_cosmos_query_supported(query)
        return iter([
            deepcopy(item) for item in self.items.values()
            if item.get(self.owner_field) == parameters[0]["value"]
        ])


class RecordContainer:
    """Conversation, message, memory, prompt and agent records, with the queries the content module makes."""

    QUERY = re.compile(r"SELECT (?P<fields>.+?) FROM c WHERE (?P<where>.+?)(?P<order> ORDER BY c\.timestamp ASC)?")
    CONDITION = re.compile(r"c\.(?P<path>[\w.]+) = (?P<value>@\w+|'\w+'|true)")

    def __init__(self, partition_field="id"):
        self.partition_field, self.items, self.queries = partition_field, {}, []

    def add(self, **record):
        self.items[record["id"]] = record
        return record

    def read_item(self, item, partition_key):
        if item not in self.items:
            raise CosmosResourceNotFoundError(status_code=404, message="Test record not found")
        return CosmosDict(deepcopy(self.items[item]), response_headers={})

    def query_items(self, query, parameters, partition_key=None, enable_cross_partition_query=False):
        assert_cosmos_query_supported(query)
        assert bool(partition_key) != enable_cross_partition_query, "A query names its partition or says it has none."
        self.queries.append(query)
        params, parsed = {entry["name"]: entry["value"] for entry in parameters}, self.QUERY.fullmatch(query)
        rows = [
            deepcopy(row) for row in self.items.values()
            if (partition_key is None or row.get(self.partition_field) == partition_key)
            and all(self._holds(condition, row, params) for condition in parsed["where"].split(" AND "))
        ]
        if parsed["order"]:
            rows.sort(key=lambda row: row["timestamp"])
        if parsed["fields"] == "*":
            return iter(rows)
        fields = [re.fullmatch(r'c\.(\w+)|c\["(\w+)"\]', name) for name in parsed["fields"].split(", ")]
        names = [match[1] or match[2] for match in fields]
        return iter([{name: row[name] for name in names if name in row} for row in rows])

    def _holds(self, condition, row, params):
        if condition == "ARRAY_CONTAINS(@conversation_ids, c.conversation_id)":
            return row.get("conversation_id") in params["@conversation_ids"]
        parsed, value = self.CONDITION.fullmatch(condition), row
        assert parsed, f"The test container does not know this condition: {condition}"
        for name in parsed["path"].split("."):
            value = value.get(name) if isinstance(value, dict) else None
        wanted = parsed["value"]
        return value == (params[wanted] if wanted.startswith("@") else True if wanted == "true" else wanted.strip("'"))


class IdContainer:
    """Workspace and user records, of which only the ids that are turned on are asked for."""

    def __init__(self):
        self.turned_on = []

    def query_items(self, query, enable_cross_partition_query):
        assert_cosmos_query_supported(query)
        assert query.endswith("knowledge_graph.enabled = true") or query.endswith("knowledge_graph_enabled = true")
        return iter(self.turned_on)


class BlobService:
    """The calls ``KnowledgeGraphFiles`` makes, on one dict."""

    def __init__(self):
        self.blobs = {}

    def get_blob_client(self, container, blob):
        def upload(data, overwrite):
            assert overwrite
            self.blobs[blob] = data

        def download():
            if blob not in self.blobs:
                raise ResourceNotFoundError("Test blob not found")
            return SimpleNamespace(readall=lambda: self.blobs[blob])

        return SimpleNamespace(upload_blob=upload, download_blob=download)

    def get_container_client(self, container):
        return SimpleNamespace(
            list_blobs=lambda name_starts_with: [
                SimpleNamespace(name=name) for name in self.blobs if name.startswith(name_starts_with)
            ],
            delete_blob=self.blobs.pop,
        )


class Model:
    """Answers the three structured calls from the text it is given."""

    def __init__(self):
        self.calls, self.same, self.failures = [], set(), {}
        self.before_reply = None
        # Answers a spreadsheet's table: ``classify(content)`` returns the reply.
        self.classify = None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def count(self, name):
        return sum(call == name for call, _ in self.calls)

    def _create(self, *, model, messages, response_format):
        name, content = response_format["json_schema"]["name"], messages[1]["content"]
        self.calls.append((name, content))
        if self.before_reply:
            self.before_reply(name, content)
        for text, remaining in self.failures.items():
            if text in content and name != "knowledge_graph_ontology" and remaining:
                self.failures[text] = remaining - 1
                raise ConnectionError("Private test model failure")
        reply = {
            "knowledge_graph_ontology": self._ontology, "knowledge_graph_extraction": self._extract,
            "knowledge_graph_merges": self._merge, "knowledge_graph_table_columns": self.classify,
            "knowledge_graph_theme": self._theme,
        }[name](content)
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=10),
            choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(reply)))],
        )

    @staticmethod
    def _ontology(_content):
        return {
            "entity_types": [{"name": name, "description": ""} for name in ("Person", "Company")],
            "relationship_types": [{"name": name, "description": ""} for name in ("works_for", "owns")],
        }

    @staticmethod
    def _extract(content):
        entities, relationships, numbers = [], [], {}
        for unit, text in enumerate(content.split("[Unit ")[1:], start=1):
            for line in text.splitlines()[1:]:
                if " | " in line:
                    name, entity_type, description = line.split(" | ")
                    numbers[name] = len(entities) + 1
                    entities.append({"id": numbers[name], "name": name, "type": entity_type,
                                     "description": description, "source_units": [unit]})
                elif " > " in line:
                    source, relationship, target = line.split(" > ")
                    relationships.append({"source_id": numbers[source], "target_id": numbers[target],
                                          "type": relationship, "description": "", "weight": 5,
                                          "source_units": [unit]})
        return {"entities": entities, "relationships": relationships}

    def _theme(self, content):
        """A summary that repeats all it was given, so a test can see what it was written from."""
        return {"title": f"About {self.count('knowledge_graph_theme')}", "summary": content}

    def _merge(self, content):
        decisions = []
        for number, entry in enumerate(content.split("[Entry ")[1:], start=1):
            first, *candidates = entry.splitlines()
            name = first.split("] ")[1].split(" (")[0]
            for position, candidate in enumerate((line for line in candidates if "Candidate" in line), start=1):
                other = candidate.split(": ", 1)[1].split(" (")[0]
                if frozenset((name, other)) in self.same:
                    decisions.append({"entry": number, "same_as": position})
        return {"decisions": decisions}


class World:
    def __init__(self, monkeypatch):
        self.settings = {
            "enable_knowledge_graph": True, "enable_multi_model_endpoints": False,
            "knowledge_graph_extraction_model": "gpt-test",
        }
        self.enabled = True
        self.versions, self.elements = JobGraphContainer("scope_key"), JobGraphContainer("graph_key")
        self.extractions = JobGraphContainer("source_id")
        self.index, self.model, self.blob = SearchIndex(), Model(), BlobService()
        self.documents = {
            "personal": DocumentContainer("user_id"), "group": DocumentContainer("group_id"),
            "public": DocumentContainer("public_workspace_id"),
        }
        self.owners = {name: IdContainer() for name in ("group", "public", "personal")}
        self.chunks, self.logs, self.activity, self.tokens, self.embedded = {}, [], [], [], []
        profile = SimpleNamespace(profile_id="p-1", dimensions=8, deployment="embed-test", legacy=False)

        def log(message=None, *args, **kwargs):
            self.logs.append((message, kwargs.get("extra")))

        monkeypatch.setattr(store, "cosmos_graph_versions_container", self.versions)
        monkeypatch.setattr(store, "cosmos_graph_elements_container", self.elements)
        monkeypatch.setattr(store, "cosmos_graph_extractions_container", self.extractions)
        monkeypatch.setitem(store.CLIENTS, store.GRAPH_SEARCH_CLIENT, self.index)
        monkeypatch.setattr(store, "_execute_document_search_write", self.index.write)
        for module in (store, extraction, jobs):
            if hasattr(module, "get_settings"):
                monkeypatch.setattr(module, "get_settings", lambda: self.settings)
        for module in (store, extraction, queue, jobs):
            monkeypatch.setattr(module, "log_event", log)
        monkeypatch.setattr(queue, "_DOCUMENT_CONTAINERS", self.documents)
        for module in (queue, jobs):
            monkeypatch.setattr(module, "is_knowledge_graph_enabled_for_scope", lambda *args: self.enabled)
        monkeypatch.setattr(jobs, "is_knowledge_graph_allowed_for_scope", lambda *args: self.enabled)
        monkeypatch.setattr(jobs, "cosmos_groups_container", self.owners["group"])
        monkeypatch.setattr(jobs, "cosmos_public_workspaces_container", self.owners["public"])
        monkeypatch.setattr(jobs, "cosmos_user_settings_container", self.owners["personal"])
        monkeypatch.setattr(jobs, "load_document_text_units", self._text_units)
        monkeypatch.setattr(jobs, "get_knowledge_graph_files", lambda settings: self.files)
        monkeypatch.setattr(jobs, "read_embedding_settings", lambda: {})
        monkeypatch.setattr(jobs, "active_embedding_profile", lambda settings: profile)
        monkeypatch.setattr(jobs, "generate_embeddings_batch", self._embed)
        monkeypatch.setattr(jobs, "GROUP_RETRY_WAIT_SECONDS", 0)
        monkeypatch.setattr(jobs, "log_token_usage", lambda **fields: self.tokens.append(fields))
        monkeypatch.setattr(jobs, "log_knowledge_graph_activity", lambda *fields: self.activity.append(fields))
        self.cache_resets = []
        monkeypatch.setattr(jobs, "_SEARCH_CACHE_RESETS", {
            scope_type: lambda scope_id, scope_type=scope_type: self.cache_resets.append((scope_type, scope_id))
            for scope_type in jobs._SEARCH_CACHE_RESETS
        })
        monkeypatch.setattr(extraction, "_resolve_model", self._resolve_model)
        self.files = files.KnowledgeGraphFiles(self.blob)
        self.records = {
            "conversations": RecordContainer(), "collaboration_conversations": RecordContainer(),
            "messages": RecordContainer("conversation_id"), "collaboration_messages": RecordContainer("conversation_id"),
            "agent_facts": RecordContainer("scope_id"), "user_prompts": RecordContainer(),
            "group_prompts": RecordContainer(), "public_prompts": RecordContainer(),
            "personal_agents": RecordContainer("user_id"), "group_agents": RecordContainer("group_id"),
        }
        # Who can open a shared conversation is the application's own check, over these records.
        self.group = {
            "id": GROUP, "name": "Finance team", "status": "active", "owner": {"id": USER}, "admins": [],
            "documentManagers": [], "users": [{"userId": USER}],
        }
        self.user_states = RecordContainer("user_id")
        monkeypatch.setattr(participation, "cosmos_collaboration_user_state_container", self.user_states)
        for module in (participation, functions_group):
            monkeypatch.setattr(
                module, "find_group_by_id", lambda group_id: self.group if group_id == self.group["id"] else None,
            )
        for name, container in self.records.items():
            monkeypatch.setattr(content, f"cosmos_{name}_container", container)
        # The kinds of source an administrator or owner switched off.
        self.switched_off = set()
        for module in (content, reads):
            monkeypatch.setattr(module, "get_knowledge_graph_sources_for_scope", self._included_sources)
        self.file_bytes, self.refused_files = {}, set()
        monkeypatch.setattr(jobs, "download_blob_content", lambda container, path: self.file_bytes[path])
        monkeypatch.setattr(jobs, "assert_generated_chat_artifact_is_published_for_user", self._authorize_file)
        monkeypatch.setattr(jobs, "_workspace_name", lambda scope: "Finance team")

    # --- Boundaries ----------------------------------------------------------------------

    def _resolve_model(self, selection, settings, identity_context):
        if not selection["model_id"]:
            raise extraction.KnowledgeGraphExtractionError(extraction.CODE_MODEL_UNAVAILABLE)
        return self.model, selection["model_id"]

    def _text_units(self, document_id, *, scope_type, scope_id, user_id, file_name=None):
        return [
            {"chunk_id": f"{document_id}_{number}", "page_number": number, "text": text}
            for number, text in enumerate(self.chunks.get(document_id, []), start=1)
        ]

    def _embed(self, texts, *, profile):
        self.embedded.extend(texts)
        return [
            ([byte / 255 for byte in hashlib.sha256(text.encode()).digest()[:profile.dimensions]],
             {"total_tokens": 7}) for text in texts
        ]

    def _included_sources(self, scope_type, scope_id, settings=None):
        return [
            name for name in graph_settings.KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE[scope_type] if name not in self.switched_off
        ]

    def _authorize_file(self, user_id, message):
        assert user_id
        if message["id"] in self.refused_files:
            raise PermissionError("Private test refusal")

    # --- Test steps ----------------------------------------------------------------------

    def converse(self, conversation_id, *texts, user_id=USER, cited=(), **fields):
        """A person's own conversation: the texts are by turns the person's and the assistant's."""
        self.records["conversations"].add(**{
            "id": conversation_id, "user_id": user_id, "title": f"Chat {conversation_id}", "chat_type": "personal_single_user",
            "last_updated": "2026-12-01T10:00:00", "context": [], **fields,
        })
        self.say("messages", conversation_id, texts, cited)

    def converse_in_group(self, conversation_id, *texts, group_id=GROUP, visibility_mode=None, cited=(), **fields):
        """A shared conversation of a group. Without a visibility mode, every member can open it."""
        scope = {"type": "group", "group_id": group_id}
        if visibility_mode:
            scope["visibility_mode"] = visibility_mode
        self.records["collaboration_conversations"].add(**{
            "id": conversation_id, "title": f"Chat {conversation_id}", "conversation_kind": "collaborative",
            "chat_type": "group_multi_user", "status": "active", "created_by_user_id": USER, "scope": scope,
            "updated_at": "2026-12-01T10:00:00", "source_conversation_id": f"{conversation_id}-hidden", **fields,
        })
        self.say("collaboration_messages", conversation_id, texts, cited)

    def join_group(self, *user_ids):
        self.group["users"].extend({"userId": user_id} for user_id in user_ids)

    def invite(self, conversation_id, user_id, status="accepted"):
        """Record a person's place in a shared conversation, as the application stores it."""
        state_id = participation.get_collaboration_user_state_doc_id(user_id, conversation_id)
        self.user_states.add(
            id=state_id, user_id=user_id, conversation_id=conversation_id, membership_status=status,
        )

    def say(self, container, conversation_id, texts, cited=()):
        messages = self.records[container]
        for text in texts:
            number = len(messages.items) + 1
            messages.add(
                id=f"m{number}", conversation_id=conversation_id, timestamp=f"{number:04}", content=text, metadata={},
                role="user" if number % 2 else "assistant",
                cited_hybrid_citations=[{"document_id": document_id} for document_id in cited],
            )

    def scan(self, *scope_keys):
        """Let the schedule come round, then run what it queues."""
        for scope_key in scope_keys or (SCOPE,):
            queue.queue_source_scan(scope_key)
        self.run()

    def upload(self, document_id, *chunks, scope_type="group", ready=True, **fields):
        owner = {"group": {"group_id": GROUP}, "personal": {"user_id": USER},
                 "public": {"public_workspace_id": GROUP}}[scope_type]
        self.chunks[document_id] = list(chunks)
        self.documents[scope_type].items[document_id] = {
            "id": document_id, "file_name": f"{document_id}.pdf", "title": f"Title {document_id}", "version": 1,
            "is_current_version": True, "revision_family_id": document_id, "status": "Processing complete",
            "num_chunks": len(chunks), "tags": [], "document_classification": "None", **owner, **fields,
        }
        document = self.document(document_id, scope_type)
        if ready:
            queue.notify_document_ready(
                document_id, USER, file_name=document["file_name"], group_id=document.get("group_id"),
                public_workspace_id=document.get("public_workspace_id"),
            )

    def document(self, document_id, scope_type="group"):
        return self.documents[scope_type].items[document_id]

    def job(self, job_type, source_id=None, scope_key=SCOPE):
        return self.versions.items.get((scope_key, store._job_id(scope_key, job_type, source_id)))

    def make_due(self):
        """Let every waiting time pass."""
        for item in self.versions.items.values():
            if item["item_type"] == "job" and item["status"] == "queued":
                item["not_before"] = ""

    def run(self, rounds=20):
        """Run jobs, passing over every delay, until none is left."""
        for _ in range(rounds):
            self.make_due()
            claimed = jobs.claim_due_jobs(10)
            if not claimed:
                return
            for job in claimed:
                jobs.run_graph_job(job)
        raise AssertionError("The jobs never came to an end.")

    def graph(self, scope_key=SCOPE):
        """The published elements by name: ``(nodes, edges)``."""
        graph_key = store.get_published_graph_key(scope_key)
        items = [item for (key, _), item in self.elements.items.items() if key == graph_key]
        nodes = {item["name"]: item for item in items if item["item_type"] == "node"}
        edges = {
            (item["source_node_name"], item["relationship_type"], item["target_node_name"]): item
            for item in items if item["item_type"] == "edge"
        }
        return nodes, edges
