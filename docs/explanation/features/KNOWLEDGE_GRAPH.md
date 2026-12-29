# Knowledge Graph

Version: 1.0.488 (settings, enablement, storage layer, extraction, the measurement run, building and publishing, spreadsheets, emails, JSON, XML and YAML, images, audio, video and XML schemas, conversations, memories, generated files, prompts and agents, themes and their summaries, the read API, retrieval, the V2 interface and Control Center)

Tracking issue: microsoft/simplechat#2238. Sub-issues: #2239 measure, #2240 foundation, #2241 retrieval, #2242 user interface, #2243 remaining file types, #2244 tabular, #2245 conversations and theme summaries.

## Overview

An optional knowledge graph for each workspace. A model extracts entities and relationships from content the workspace already holds, and the result is a second layer over that content next to Azure AI Search and the tabular analysis tools. Chat, agents and workflows read only the last published version of a graph.

Dependencies: Azure Cosmos DB, Azure AI Search, Azure Blob Storage, an Azure OpenAI chat model chosen by the admin. No new backing service.

## Shared contract

This section is the agreement between the pieces being built in parallel. A piece that needs to change a name or shape here changes this section in its own pull request and says so in the pull request description.

### Scope

- `scope_type` is `personal`, `group` or `public`.
- `scope_id` is the user id, group id or public workspace id.
- `scope_key` is built by one function, `build_knowledge_graph_scope_key(scope_type, scope_id)` in `functions_knowledge_graph_store.py`. It follows the format of `build_document_access_scope_key` in `functions_document_access_index.py` where the scope types line up.
- `graph_key` is `f"{scope_key}:v{version}"`. `version` is an integer starting at 1.

### Settings

Global, in `functions_settings.py` defaults:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `enable_knowledge_graph` | bool | `False` | Master switch |
| `enable_knowledge_graph_personal` | bool | `False` | Personal workspaces may opt in |
| `enable_knowledge_graph_group` | bool | `True` | Group workspaces may be enrolled |
| `enable_knowledge_graph_public` | bool | `True` | Public workspaces may be enrolled |
| `knowledge_graph_require_workspace_assignment` | bool | `True` | Only allowlisted group and public workspaces may enable it |
| `knowledge_graph_allowed_group_ids` | list of str | `[]` | Allowlist |
| `knowledge_graph_allowed_public_workspace_ids` | list of str | `[]` | Allowlist |
| `knowledge_graph_require_user_assignment` | bool | `True` | Only allowlisted users may have a personal graph |
| `knowledge_graph_allowed_user_ids` | list of str | `[]` | Allowlist of user ids. Never sent to non-admin pages |
| `knowledge_graph_personal_include_conversations`, `..._memories`, `..._generated_files`, `..._prompts`, `..._agents` | bool | `True` | What a personal graph may hold beside documents |
| `knowledge_graph_group_include_conversations`, `..._generated_files`, `..._prompts`, `..._agents` | bool | `True` | The same for a group's graph |
| `knowledge_graph_public_include_prompts` | bool | `True` | The same for a public workspace's graph |
| `knowledge_graph_extraction_model` | str | `''` | Deployment name of the chosen model, stored with the selection. While AI Connections are off, the selection is empty and this alone names the model |
| `knowledge_graph_extraction_model_selection` | object | `{'endpoint_id': '', 'model_id': '', 'provider': ''}` | Same shape and resolver as `metadata_extraction_model_selection` |
| `knowledge_graph_retained_versions` | int | `2` | Published versions kept per workspace, 1 to 10 |
| `knowledge_graph_theme_summaries` | bool | `True` | Questions may have theme summaries written. Off leaves the themes and the summaries already written |

Workspace level:

- Group and public workspace records carry `knowledge_graph: {"enabled": bool, "include_<source>": bool, ...}`. `enabled` is `False` by default and each `include_` switch `True`. A group has `include_conversations`, `include_generated_files`, `include_prompts` and `include_agents`; a public workspace has `include_prompts`. They are edited through a `knowledge_graph` section of the workspace settings APIs: `PATCH /api/groups/<id>/settings/knowledge-graph` and `PATCH /api/public-workspaces/<id>/settings/knowledge-graph`, body `{revision, enabled?, include_<source>?...}`, for the owner only (operation `edit_knowledge_graph`).
- User settings carry `knowledge_graph_enabled: bool` for the personal workspace, and `knowledge_graph_include_conversations`, `..._memories`, `..._generated_files`, `..._prompts` and `..._agents`, each `True` by default. They are set through `/api/user/settings`.

One resolver answers every "is it on" question: `is_knowledge_graph_enabled_for_scope(scope_type, scope_id, settings=None)` in `functions_knowledge_graph_settings.py`. No other module reads the keys above to decide enablement. A failed read of the workspace record is raised, not returned as "off".

One resolver answers what a graph includes: `get_knowledge_graph_sources_for_scope(scope_type, scope_id, settings=None)` in the same module.

The same module also offers:

- `is_knowledge_graph_allowed_for_scope(scope_type, scope_id, settings=None)`: the administrator's part alone, without the owner's toggle. It decides whether the toggle is offered. For a personal workspace, `scope_id` is the user the list is checked for.
- `get_knowledge_graph_extraction_model_selection(settings=None)`: the `model_selection` to pass to the extraction functions. While AI Connections are off, `model_id` is the classic deployment name.

Model catalog: each catalog model gains `graph_extraction_score`, an integer 0 to 5 or `None` when unmeasured. In a catalog record the key is `graphExtractionScore`, and `resolve_model_graph_extraction_score(model)` in `functions_model_capabilities.py` is the only reader. No record has one yet, so every model is unmeasured; adding values also needs the key in the catalog schema.

### Cosmos containers

All three are shared across scope types.

**`graph_extractions`**, partition key `/source_id`. Cached model output per source revision.

```
id: "{source_id}:{source_revision}:{part}"
source_type: "document" | "conversation" | "memory" | "generated_file"
source_id, source_revision, scope_key    # source_id: see "Source ids"
part, part_count                      # a large source is stored as several items
save_id                               # same on every part of one save; tells a finished save from a mixed one
extraction_model, ontology_revision
text_revision                         # hash of the text the model read; null when it read none, absent on older items
entities: [{local_id, name, type, description, source_refs: [{chunk_id, page_number}]}]
relationships: [{source_local_id, target_local_id, type, description, weight, source_refs}]
tables: []                            # filled for a spreadsheet, see Tabular sources; [] when read from an older item
token_usage: {prompt_tokens, completion_tokens}
created_at
size_bytes                            # UTF-8 size of the rest of the item, for Control Center
```

**`graph_elements`**, partition key `/graph_key`. One version of one workspace's merged graph. `item_type` is `node`, `edge` or `cluster`.

```
node:    id, graph_key, scope_key, version, item_type,
         node_kind: "entity" | "document" | "tag" | "classification" | "table" | "column" | "workspace"
                    | "conversation" | "memory" | "generated_file" | "prompt" | "agent",
         entity_type, name, name_normalized, description, aliases: [],
         degree, cluster_ids: [],
         source_document_ids: [], source_refs: [{document_id, chunk_id, page_number}],
         attributes: {}
edge:    id, graph_key, scope_key, version, item_type,
         source_node_id, target_node_id, relationship_type, description, weight,
         source_node_name, source_entity_type,         # the two ends as their nodes store them,
         target_node_name, target_entity_type,         # "" for the type of an end that has none
         source_node_name_normalized, target_node_name_normalized,
         source_document_ids: [], source_refs: [], attributes: {},
         required_source_ids: []                       # only on a link that names two sources
cluster: id, graph_key, scope_key, version, item_type,
         level, parent_cluster_id,             # 0 a theme, 1 a sub-theme of parent_cluster_id
         node_count, sub_theme_count,
         document_count,                       # documents that name its members; null in versions before 1.0.457
         top_node_ids: [],                     # up to 10 members, the most connected first
         title, summary, summary_generated_at, # null until a theme summary is written
         summary_source_ids: [],               # every document the summary was written from
         summary_node_ids: [], summary_edge_ids: [],   # what a summary of it is written from
         summary_input_hash                    # of the text, instructions and model it was written with
```

Every node and edge carries `source_document_ids`, with at least one document. Readers filter on it against current document access. The version build must:

- write the end names and types on every edge, from the nodes it writes;
- give an edge only source documents that both of its ends also list, or list in `required_source_ids` every source the edge names. An edge is shown to everyone who can read one of its documents, and it carries the names of its ends. An element with `required_source_ids` is shown only to someone who can read all of them.

**Source ids.** A document is named by its id. Any other source is named `"<type>:<id>"`: `conversation:`, `memory:`, `generated_file:`, `prompt:` or `agent:`. The same ids are used in jobs, `graph_extractions`, `source_document_ids`, `required_source_ids`, `source_refs[].document_id`, `document_ids` and `excluded_document_ids`. `split_source_id(source_id)` in the store returns the type and the item's own id. So every node and edge says which conversation it came from.

- **Node ids** are `<node_kind>-<hash>` and stay the same from version to version while the thing they stand for does. An entity's comes from its type and normalized name, a document's from the document id, a tag's or classification's from its normalized name.
- **Reserved relationship types:** `mentioned_in` (entity to document), `tagged` (document to tag) and `classified_as` (document to classification). They are added without a model call and have weight 1. The links of the other sources are under [Conversations and other content](#conversations-and-other-content).
- **Text of a group's conversations** is kept apart in `viewer_text` and `viewer_links`; see [Conversations and other content](#conversations-and-other-content). Whatever shows an element to a person passes it through `compose_for_viewer` first.
- **Edge ends:** the names and entity types of an edge's two nodes, with an empty type for a node that is not an entity. Each of an edge's `source_document_ids` is on both of its nodes too.
- **`cluster_ids`** on an entity is `[theme id]`, `[theme id, sub-theme id]` or `[]`. A theme's members are the nodes that list it. A cluster never decides who sees what: it is stored for the whole workspace, and whatever shows one to a person passes it through `compose_theme_for_viewer`. See [Themes](#themes).
- **Entity `attributes`:** `merged_from` lists the `[type, normalized name]` pairs that became this node, when there is more than one. `merge_pending` is true when the model could not be asked whether the entity is the same as another.
- **Document `attributes`:** `file_name`, `title`, `authors`, `keywords`, `publication_date` and `organization`, those that are set. The abstract is the node's description.

**`graph_versions`**, partition key `/scope_key`. `item_type` is `workspace_state`, `version`, `job`, `ontology` or `source_exclusions`.

```
workspace_state: id = scope_key, published_version, building_version, ontology_revision,
                 build: {total_documents, completed_documents, failed_documents, phase, phase_number, phase_count,
                         phase_completed, phase_total} | null,
                 node_count, edge_count, size_bytes, updated_at
version:         id = graph_key, version,
                 status: "building" | "published" | "superseded" | "failed",
                 node_count, edge_count, size_bytes, excluded_document_ids: [],
                 document_ids: [],             # every document its nodes and edges come from
                 started_at, published_at,
                 document_count, source_counts: {<source type>: n}, entity_index_ready, merge_pending_count,
                 theme_count, snapshot_path,
                 summary_bytes                 # added by summaries written after it was measured
job:             id, job_type: "extract_source" | "build_version" | "backfill_scope" | "index_version" | "scan_sources"
                           | "release_scope",
                 status: "queued" | "running" | "succeeded" | "failed",
                 source_type, source_id, source_revision, version,
                 outcome: "extracted" | "not_included" | "published" | "nothing_to_build" | "waiting"
                          | "indexed" | "nothing_to_index" | "index_missing" | "superseded"
                          | "described" | "scanned" | "released" | null,
                 source_marker, source_name, cited_document_ids,     # extract_source of another source than a document
                 source_digest,                                      # scan_sources
                 attempts, not_before, rerun, requested_by,
                 failure_code, failures, failed_at,                  # until it is asked for again or succeeds
                 lease_owner, lease_expires_at, error, created_at, updated_at
ontology:        id = "{scope_key}:ontology", revision,
                 entity_types: [{name, description}],
                 relationship_types: [{name, description}],
                 origin: "proposed" | "edited"
source_exclusions: id = "{scope_key}:exclusions", source_ids: [], updated_at     # items people removed
```

`build` is the progress of `building_version`. The job system writes it; publishing or deleting that version clears it.

### Azure AI Search

One index, `simplechat-graph-index`: `id`, `node_id`, `scope_key`, `graph_version`, `name`, `entity_type`, `description`, `embedding`, `embedding_profile_id`. The last one records which embedding model made the vector, as in the document indexes. Queries always filter on `scope_key` and `graph_version`.

### Document record fields

| Field | Values |
|---|---|
| `graph_status` | `not_included`, `queued`, `extracting`, `extracted`, `in_graph`, `failed`, or `None` while the workspace's graph is off |
| `graph_version` | The published version the document is in, or `None` |
| `graph_error` | Short safe message when `failed` |
| `graph_reason` | Short safe message when `not_included` and there is a reason to give; every other status clears it |
| `graph_updated_at` | ISO timestamp. It stays when the graph is turned off, and tells that something may have been read from the file |

### Store interface

`functions_knowledge_graph_store.py` is the only module that touches the three containers and the index. Other modules call it. Names other pieces may rely on:

```
build_knowledge_graph_scope_key(scope_type, scope_id)
get_workspace_graph_state(scope_key)
get_workspace_graph_summary(scope_key)        # {status, published_version, published_at, building_version, build,
                                              #  reading, failure, can_rebuild}
get_published_graph_key(scope_key)            # None when nothing is published
save_extraction_parts(source_type, source_id, source_revision, scope_key, parts)
get_extraction(source_id, source_revision)
get_extraction_of_text(source_id, text_revision)              # what the model found in exactly this text, or None
write_graph_elements(graph_key, items)
get_denied_document_ids(graph_key, readable_document_ids)     # what the reads below take
query_nodes(graph_key, *, query=None, entity_type=None, node_kind=None, sort="name", page=1, page_size=50,
            denied_document_ids=None, cluster_id=None)
get_node(graph_key, node_id, *, denied_document_ids=None)
get_nodes(graph_key, node_ids, *, denied_document_ids=None)   # {node_id: node}
query_clusters(graph_key, *, level=0, parent_cluster_id=None, page=1, page_size=50)   # not filtered for a reader
list_clusters(graph_key) / get_cluster(graph_key, cluster_id)                         # not filtered for a reader
get_edges(graph_key, edge_ids, *, denied_document_ids=None)   # {edge_id: edge}
save_cluster_summary(graph_key, cluster_id, **fields)         # keeps a summary that is already there
count_cluster_members(graph_key, denied_document_ids)         # {cluster_id: members the reader may see}
get_neighborhood(graph_key, node_id, *, depth=1, limit=200, denied_document_ids=None, edge_kind=None,
                 relationship_type=None)
query_edges(graph_key, *, query=None, relationship_type=None, node_id=None, page=1, page_size=50,
            denied_document_ids=None, edge_kind=None)
count_elements(graph_key, item_type, *, type_name=None, denied_document_ids=None)
get_ontology(scope_key) / save_ontology(scope_key, ontology)
create_version(scope_key) / delete_version(graph_key)
publish_version(scope_key, version, *, excluded_document_ids=None)
list_versions(scope_key)
measure_graph_size_bytes(scope_key)           # stored elements of the published version
measure_workspace_graph_storage(scope_key)    # everything Cosmos DB holds for the workspace's graph
index_graph_entities(graph_key, documents)    # [{node_id, name, entity_type, description, embedding}]
search_graph_entities(graph_key, *, search_text=None, vector=None, top=20, denied_document_ids=None)
delete_graph_index_entries(graph_key, node_ids=None)         # delete_version calls it without node_ids
```

For the job system only: `queue_graph_job`, `list_due_graph_jobs`, `claim_graph_job`, `renew_graph_job`, `finish_graph_job`, `delete_graph_job`, `list_source_jobs`, `has_unfinished_source_jobs`, `has_running_graph_jobs`, `list_failed_graph_jobs`, `delete_source_extractions`, `create_proposed_ontology`, `list_entity_nodes`, `list_entity_index_nodes`, `list_node_clusters`, `list_published_versions`, `count_unfinished_graph_jobs`, `set_build_progress` and `record_version_details`.

### Queue interface

`functions_knowledge_graph_queue.py` is what other code calls when something a graph depends on changes. No function here raises, and each does nothing where the graph is off.

```
notify_document_ready(document_id, user_id, *, file_name, group_id=None, public_workspace_id=None)
notify_document_deleted(document, user_id=None)
notify_document_metadata_changed(before, after, user_id=None)
notify_scope_enabled(scope_type, scope_id, user_id=None)     # also after the ontology changes
notify_scope_disabled(scope_type, scope_id, user_id=None)    # the owner turned it off; the one that works while it is off
notify_conversation_deleted(conversation, user_id=None)
notify_conversation_text_removed(conversation_id, user_id)   # a message was deleted or masked
notify_memory_deleted(user_id, memory_id)
notify_sources_changed(scope_type, scope_id, user_id=None)   # a source switched, or an item removed or added back
```

New and changed conversations, memories, generated files, prompts and agents are not reported. The scheduled scan finds them.

Rules callers can rely on:

- `query_nodes`, `query_edges`, `get_node`, `get_neighborhood` and `search_graph_entities` accept `None` as the graph key, which is what `get_published_graph_key` returns for an unpublished workspace, and then return nothing.
- `query_nodes` and `query_edges` return `{items, page, page_size, total}`, as the read API does. Nodes come by name, or most connected first with `sort="degree"`. Edges come heaviest first.
- `get_neighborhood` returns `{center_node_id, nodes, edges, truncated}`, the center first. `center_node_id` is `None` when the node is not found. Its `depth` is at most 3 and its `limit` at most 1,000; the read API allows less.
- `edge_kind` keeps one kind of edge: `EDGE_KIND_RELATIONSHIP` (`"relationship"`) for edges between two entities, `EDGE_KIND_LINK` (`"link"`) for edges that touch a document, tag or classification. It is part of the query, so totals, pages and `limit` count only what was asked for, and a neighborhood follows only those edges. `None`, the default, keeps both. Any other value raises `ValueError`. The two kinds are told apart by the ends' stored entity types, which are empty for a node that is not an entity.
- With `denied_document_ids`, a read leaves out the nodes and edges that come only from those documents, and `total` counts what is left. Without it nothing is filtered. This holds for `search_graph_entities` too.
- `get_denied_document_ids` takes the documents the caller can read and returns the version's other documents. It raises when the version does not list its documents, so a missing list never opens anything.
- `write_graph_elements` accepts a version that is `building` or `published`. It fills in `graph_key`, `scope_key`, `version` and the normalized names. It refuses a node or edge without source documents, a node without a name or a known `node_kind`, and an edge without its type, its ends and their names.
- One element must fit in a Cosmos item. `write_graph_elements` raises `KnowledgeGraphItemTooLargeError` over 1.8 MB, before it writes anything. The version build decides which `source_refs` to keep.
- `source_revision` is stored as text. `get_extraction` returns the parts joined as one object, or `None` when nothing is stored or a save did not finish.

### Read API

All under `/api/knowledge-graph/<scope_type>/<scope_id>`, with the same access rules as reading that workspace's documents. Every route returns only the published version unless stated.

| Route | Returns |
|---|---|
| `GET /status` | `{enabled, published_version, building_version, node_count, edge_count, size_bytes, updated_at, build, reading, failure, can_rebuild, status, published_at, sources}` |
| `POST /rebuild` | The new `/status`, for the workspace's owner and admins only. 409 when nothing failed |
| `GET /schema` | `{revision, entity_types, relationship_types, origin}` |
| `GET /nodes?query=&entity_type=&node_kind=&cluster_id=&sort=&page=&page_size=` | `{items: [node], page, page_size, total}` |
| `GET /nodes/<node_id>` | `{node, source_documents: [{id, file_name, title}], sources: [{id, source_type, name}], theme: {id, title} | null}` |
| `GET /nodes/<node_id>/neighborhood?depth=&limit=` | `{center_node_id, nodes: [node], edges: [edge], truncated}` |
| `GET /edges?query=&relationship_type=&node_id=&page=&page_size=` | `{items: [edge with end labels], page, page_size, total}` |
| `GET /themes?query=&level=&parent=&page=&page_size=` | `{items: [theme], page, page_size, total}`, the largest first. `level` is `0` (default) or `1`; `parent` keeps the sub-themes of one theme. `query` matches the names of a theme's entities, and a summary and its title that the caller may read |
| `GET /themes/<theme_id>` | `{theme, sub_themes: [theme], nodes: {items: [node], page, page_size, total}}`: the first 50 members, the most connected first. `/nodes?cluster_id=` has the rest |
| `GET /versions` | `{items: [version]}` (the workspace's owner and admins only) |
| `GET /sources?source_type=&query=&page=&page_size=` | `{items: [{id, source_type, name, updated_at, removed, in_graph, can_change}], page, page_size, total}`: conversations, memories and generated files, the newest first |
| `PATCH /sources/<source_id>` | Body `{included: bool}`. `{id, removed}`. 404 for an item that may not be in this graph, 403 for someone who may not change it |

Rules for every route:

- **Access.** A personal workspace is its user's alone, a group needs membership, and a public workspace is open to every signed-in user. Otherwise the answer is 401, 403 or 404, as for that workspace's documents.
- **Turned off.** Every route except `/status` answers 403 when the graph is not on for the workspace.
- **Nothing published.** Lists are empty and a node is a 404.
- **Documents.** Nodes and edges whose `source_document_ids` are all unreadable by the caller are left out, from totals and counts too. `source_document_ids` and `source_refs` name only readable documents.
- **Arguments.** A malformed argument is a 400. A number over its maximum is cut back to it.

Details the user interface relies on:

- **`/status` always answers a caller who may read the workspace.** When the graph is not turned on for the workspace it returns 200 with `enabled: false`, zero counts and `null` for the versions, `updated_at` and `build`. It is not a 403 or a 404.
- **`status`** is what the graph is doing: `building`, `queued` (documents still to be read, or a build waiting to start), `failed` (the last build failed for good), `ready` or `not_built`. It is `null` while the graph is off. The jobs decide it, so a build whose worker stopped for good is `failed`, and `building_version` and `build` are then `null`.
- **`published_at`** is when the version in use was published. `updated_at` also changes when a build starts or fails.
- **`sources`** on `/status` is `[{source_type, included, count}]`, one entry for each kind of source this workspace can hold beside documents: whether it is switched on, and how many the caller can see in the published version. It is empty while the graph is off.
- **`reading`** is `null` when no file is waiting to be read. Otherwise it is `{documents, other}`, each `{total, completed, failed}`, counted from the jobs that read them: those waiting, and those that ended since the build of the published version began. `other` counts conversations, memories and generated files of a personal workspace. A group's are not counted for anyone, because its members cannot all open the same ones.
- **`build`** is `null` when nothing is building. Otherwise it is the progress of `building_version`, so every member can see it, not only managers. By then every file has been read, so its three document counts are final. `phase` is the step the build is at (`embedding`, `merging`, `themes`, `writing`, `indexing`, `publishing`), `phase_number` of `phase_count`, with `phase_completed` of `phase_total` where the step can be counted. A client must accept a phase it does not know.
- **`failure`** is `null`, or `{code, message, failed_at, retry_at}` of the last build, or of the job that collects the workspace's files. `retry_at` is the next automatic try, while `status` is `queued`; it is `null` once the job gave up and `status` is `failed`. `message` is for people and holds nothing private.
- **`can_rebuild`** says that something failed, a build or files that could not be read, and that the caller may start it again.
- **`sort`** on `/nodes` is `name` (default) or `degree` (highest first). The graph view opens on the most connected node.
- **`/nodes/<node_id>`** lists only the source documents the caller can read. `title` may be an empty string.
- **`/neighborhood`** includes the center node in `nodes`, and every edge's two ends are in `nodes`. `truncated` is true when `limit` left connected nodes out; the most connected nodes are kept.
- **Edges in `/edges`** carry four more fields than a stored edge: `source_node_name`, `source_entity_type`, `target_node_name` and `target_entity_type`. `query` matches either end's name; `node_id` keeps the edges that touch that node.
- **A `theme`** is `{id, level, parent_id, title, entity_count, sub_theme_count, document_count, summary, summary_generated_at, top_entities: [{id, name, entity_type}]}`. Counts, title and top entities are the caller's own. `title` is up to three member names while there is no written title the caller may read. `document_count` is `null` when a document of the version is out of the caller's reach. `summary` is `null` until one is written, and for a caller who cannot read all of its documents. A theme of which the caller can see no member is not listed and is a 404.
- **Types in `/schema`** carry an optional `count`: the nodes of that entity type, or the edges of that relationship type, in the published version.
- **`page_size`** is at most 200 and `limit` at most 500. `depth` is 1 or 2.

### Retrieval

`hybrid_search` keeps its arguments and still returns a list of chunk rows. When a searched workspace has a published graph, every row also has:

| Field | Values |
|---|---|
| `retrieval_sources` | `["search"]`, `["graph"]` or `["search", "graph"]` |
| `graph_context` | On rows the graph points at: `{graph_version, entities: [{id, name, type}], relationships: [{source, type, target}]}`, only those that cite this chunk |

Retrieval relies on this from the version build: an edge has a `source_entity_type` and `target_entity_type` only where that end is an entity, `source_refs[].chunk_id` is the `id` of the chunk in the workspace's AI Search index, `source_refs[].document_id` is its document, and an index entry's `node_id` is the id of a node in the same `graph_key`.

What a graph did for a search is a finding, collected with `graph_search_report()` from `functions_knowledge_graph_findings.py`:

```
{type: "knowledge_graph_search", scope_type, scope_id, graph_version,
 status: "merged" | "no_match" | "cached" | "index_missing" | "unavailable",
 entity_count, added_chunk_count, confirmed_chunk_count,
 stage: "graph_lookup" | "graph_search" | "evidence_read", error_type}      # the last two only when unavailable
```

`run_graph_query(user_id, operation, arguments, search_scopes, *, accepts_row=None, private_conversation_id=None)` in `functions_knowledge_graph_query.py` answers questions of the graph itself. `operation` is `find_entities` (`query`), `neighborhood` (`entity`, `depth`, `relationship_type`), `path` (`from_entity`, `to_entity`), `list_entities` (`query`, `entity_type`) `list_relationships` (`relationship_type`) or `themes` (`query`, `theme`), each with `limit` and `page`. It returns `{operation, scopes, entities, relationships, paths, page, has_more, findings, evidence}`, and for `themes` also `themes`: a read API theme with `scope_type`, `scope_id`, `documents` and `summary_status`, which is `ready`, `written_now`, `not_written`, `withheld` or `unavailable`. `no_path_found` and `connected_only_through_documents` carry `search_complete`; it is `false` when the walk limit was reached, so a path or relationship may have been missed. Finding types: `no_published_graph`, `graph_unavailable`, `entity_not_found`, `similar_entity_used`, `ambiguous_entity`, `no_path_found`, `connected_only_through_documents`, `similar_names_unavailable`, `access_check_incomplete`, `evidence_limited`, `no_themes`, `no_matching_theme`, `theme_not_found`, `theme_summaries_limited`, `theme_summary_unavailable`, `theme_summary_needs_whole_workspace`.

### Activity types

`knowledge_graph_extraction`, `knowledge_graph_version_build`, `knowledge_graph_version_publish`, `knowledge_graph_rebuild_requested`, `knowledge_graph_theme_summary`, `knowledge_graph_settings_change`. An administrator's change to who may use the graph is an `admin_action` record with the action `knowledge_graph_access_updated`; see Settings and enablement. The first three and `knowledge_graph_theme_summary` carry `status` and, under `knowledge_graph`, counts and token usage. A document whose cached extraction is reused logs none.

Token usage is also recorded as `token_usage` activity with `additional_context.source` set to `knowledge_graph` and `step` to `propose_ontology`, `extract`, `merge_entities` or `embed_entities`, for the person whose change queued the work, or `summarize_theme`, for the person who asked.

### Tabular sources (#2244)

Design and evidence: [KNOWLEDGE_GRAPH_TABULAR.md](KNOWLEDGE_GRAPH_TABULAR.md). Built in 1.0.394. It adds to the shapes above and changes none of them.

A tabular document (CSV, XLSX, XLS, XLSM) joins the graph only when its original file is stored (`source_file_available` on the document). Otherwise its `graph_status` is `not_included` and `graph_reason` says that the original is not stored. Text extraction never reads a tabular document. Spreadsheets are not chunked like other files: with the original stored, the search index holds a summary of the file's tables, not its rows. The rows are read from the stored file.

Additions to existing shapes:

- **`edge`** has `attributes: {}`, as nodes have.
- **`graph_extractions` entities** of a tabular source carry `aliases: []`.
- **`source_refs` items** may carry `locator`. For a tabular source, `chunk_id` is the file's schema-summary chunk and `page_number` is 1.
- **No `sheet` node kind.** A table node carries its sheet. The file is its `document` node.

Tabular locator:

```
locator: {kind: "tabular", document_id, file_name, table_node_id,
          selector: {sheet, table_id | cell_range, header_row},
          column, value, key_column, key_value, row_count}
```

- `selector` is in the form a `tabular_analyze` dataset takes. `table_id` is a named table's own name, not a workbook manifest id. It holds `table_id` or `cell_range`, never both, and is `{}` for CSV.
- `value` is the cell text as written in that file.
- A locator of a relationship also has `target_column` and `target_value`.
- `selector` is null for a table a calculation cannot be pointed at: one without a header row, or with one below row 1000.
- In `graph_extractions` a locator holds `table_key` in place of `document_id`, `file_name`, `table_node_id` and `selector`. The version build completes it.
- Locators are only in `source_refs`, never in `attributes`, so they follow the limit of 20 references of one document per element.

**Access.** A merged entity can come from documents that different people may open. Readers drop every `source_refs` item, and the locator in it, whose document the caller cannot read, even when the node itself stays visible. Table and column nodes and their edges have one source document and are hidden with it. An alias that a spreadsheet gives an entity is on the node, like a name or description from any document, and is seen by everyone who sees the node.

Reserved `attributes` keys:

```
table node:   sheet, table_name, cell_range, header_row, row_count, column_count,
              row_represents, classified: bool, not_classified_reason, selector
column node:  table_node_id, position, role, entity_type, identifies, describes,
              value_delimiter, filled_count, distinct_count, distinct_count_estimated: bool,
              values_enumerated: bool
entity node:  possible_same_as: [node_id],         # an alias fits several entities, so none was joined
              merged_by_alias: [[type, name]]      # part of merged_from; decided again at every build
```

`role` is `entity`, `identifier`, `alias`, `attribute`, `measure`, `time`, `text` or `none`.

`weight` stays an integer from 1 to 10. An edge read from rows uses `min(10, number of digits in row_count)`.

Reserved `relationship_type` values, written by the tabular path and not by the model. Relationship types between entities come from the ontology, as for documents.

| Type | From, to | `attributes` |
|---|---|---|
| `has_table` | document, table | |
| `has_column` | table, column | |
| `has_value` | column, entity | `row_count` |
| `relates_to` | column, column in one table | `relationship_type`, `pair_count`, `pair_count_estimated: bool`, `pairs_enumerated: bool` |
| `joins_with` | column, column in different tables of one file | `source_distinct`, `target_distinct`, `overlap_count`, `source_unique: bool`, `target_unique: bool` |

`graph_extractions` items for a tabular source also carry `tables`, which the store splits across parts like `entities`:

```
tables: [{table_key, table_name, sheet, cell_range, header_row, row_count, row_represents, selector,
          columns: [{name, role, entity_type, identifies, describes, value_delimiter,
                     filled_count, distinct_count, distinct_count_estimated,
                     values_enumerated}],
          relationships: [{source_column, target_column, relationship_type,
                           pair_count, pair_count_estimated, pairs_enumerated}],
          column_names: [], source_refs: [{chunk_id, page_number}],
          classified, not_classified_reason}]
```

`not_classified_reason` is `table_limit`, `ambiguous_header`, `empty_table`, `too_many_columns`, `classification_invalid` or null. `columns` is empty for a table that was not read; `column_names` is then all that is known.

Settings, global, in `functions_settings.py` defaults, with their highest value in `KNOWLEDGE_GRAPH_TABULAR_LIMITS`:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `knowledge_graph_tabular_max_values_per_column` | int | `2000` | Distinct values of one entity column that become nodes; over it, none do |
| `knowledge_graph_tabular_max_entities_per_file` | int | `10000` | Entity nodes from one file |
| `knowledge_graph_tabular_max_pairs_per_relationship` | int | `20000` | Value pairs of one declared relationship that become edges; over it, none do |
| `knowledge_graph_tabular_max_tables_per_file` | int | `100` | Tables profiled and classified in one file |

Interfaces:

```
functions_knowledge_graph_extraction.py
    classify_table_columns(table_profiles, ontology, *, model_selection,
                           settings=None, identity_context=None, on_call=None)
        -> {tables: [{table_key, row_represents, columns, relationships,
                      classified, not_classified_reason}], token_usage}

functions_knowledge_graph_tabular.py                 # no storage of its own
    KnowledgeGraphTabularSource(document_id, file_name, path)   # context manager, local file
    list_tabular_tables(source)
    profile_tabular_table(source, table, *, limits=None, cancel_requested=None)
    profile_tabular_file(source, *, limits=None, cancel_requested=None)
        -> [{table, profile, reason}]
    build_tabular_extraction(source, entries, classification, *, chunk, limits=None, cancel_requested=None)
        -> {entities, relationships, tables}          # shapes as in graph_extractions

functions_knowledge_graph_tabular_jobs.py            # fetches the file for the worker
    is_tabular_without_file(document)
    get_tabular_source_revision(document, text_units, settings)
    read_tabular_document(document, text_units, ontology, lease, usage, *, model_selection,
                          settings, identity_context)
        -> {entities, relationships, tables}
```

### Media and XML schema sources (#2243)

All additions; no existing name, shape or default changes.

- **Document field** `graph_reason`: why a file is `not_included`.
- **`source_refs` items** of a video, and of audio since 1.0.452, carry `start_seconds`, the whole second where that stretch starts. No other file type has it, nor does a recording transcribed before its times were kept. It is on the cached extraction, on nodes and on edges.
- **Text units** of video and audio carry `start_seconds` too, and those of a video hold what was shown on screen. `load_document_text_units` takes an optional `file_name`, which is how it knows a recording.
- **`graph_extractions` entities** read from structure carry `structural: true` and `identity`, the exact key that decides whether two of them are the same. Their items have `extraction_model: null` and `ontology_revision: null`, because no model and no ontology was used.
- **Entity `attributes`:** `structural: true` on a node read from structure. The build never asks the model whether such a node is the same as another.
- **`/schema`** also lists the reserved types below when the published graph holds any, after the workspace's own types. They are not part of the stored ontology.

Reserved `entity_type` values: `XML schema`, `XML element`, `XML type`, `XML namespace`.

Reserved `relationship_type` values, all from an `XML schema` entity and with weight 1:

| Type | To |
|---|---|
| `declares_element` | `XML element` |
| `declares_type` | `XML type` |
| `has_target_namespace`, `imports_namespace` | `XML namespace` |
| `imports`, `includes` | `XML schema` |

An element or type is the same in two files when its namespace and its exact spelling are the same. A schema is identified by its path in the workspace.

### Email sources (#2243, #2464)

All additions. A saved email (`msg` or `eml`) whose original file is stored is read twice: the model reads its indexed text, as before, and the file itself says who wrote to whom, in which thread and with which attachments. One extraction holds both.

- Entities read from the file carry `structural: true` and `identity`, as those of an XML schema do, and `aliases`. The build never asks the model about them.
- **`text_revision`** on `graph_extractions` names the text the model read. When only the file or its reader changed, what the model found is taken from the stored extraction and no model call is made.
- **`READER_REVISIONS`** in the jobs module names the version of each reader that opens a stored file. It is part of the settings fingerprint, so raising one has every workspace read again once.
- **Failure code** `email_unreadable`.
- **`/schema`** lists the types below when the published graph holds any.

| Reserved `entity_type` | `identity` | Name |
|---|---|---|
| `Email message` | The message id; without one, the document | The subject |
| `Email thread` | The first message of its references, else the message it replies to, else its own id; without any id, Outlook's conversation id | The subject without "RE:" and the like. An `eml` file gives it in `Thread-Topic`, or the reader removes the prefixes |
| `Mailbox` | The email address in lower case; without one, the directory's name for the mailbox, else the name shown | The address, else the name shown |
| `Email attachment` | The message and the file name | The file name |

Reserved `relationship_type` values, with weight 1:

| Type | From, to |
|---|---|
| `sent_by`, `sent_to`, `copied_to`, `blind_copied_to` | `Email message`, `Mailbox` |
| `in_thread` | `Email message`, `Email thread` |
| `has_attachment` | `Email message`, `Email attachment` |
| `has_mailbox` | An entity the model found, `Mailbox` |

**People.** A correspondent is one mailbox by address, in every email. `has_mailbox` links it to an entity the model found in the same email whose name is exactly the name the mailbox is shown under. That entity joins the same person from other documents by the usual rules. The address is never an alias of the person: aliases are shown to everyone who sees a node, and the person may be known from documents whose readers cannot open the email.

**No link from a reply to the message it answers.** Its message may not be in the workspace, or not be readable by everyone who can read the reply. The thread and the sent dates give the order.

**Two formats.** `read_email_message` opens a file by what it is, not by its name, and both readers return the same record. The same types, mailboxes and threads follow, so an `eml` reply joins the thread of a message saved as `msg`, and one email saved in both formats is one `Email message`. An email attached to an `eml` file is an attachment, and a picture shown inside the body is not. The two formats share one reader version.

**Known limits between the formats:**

- A `msg` file can hold only the directory's name for a mailbox, without an email address. That mailbox does not join the one an `eml` file names by address.
- A `msg` file can lack an internet message id. An `eml` reply names the message it answers by that id, so it does not join that thread.

### JSON, XML and YAML sources (#2243)

A stored `json`, `xml`, `yaml` or `yml` file is read as tables of records and then takes the path of a spreadsheet: the same `tables`, columns, roles, limits, settings and reserved relationship types as under [Tabular sources](#tabular-sources-2244). All additions:

- **`tables` of an extraction and table `attributes`** also have `format` (`json`, `xml` or `yaml`), `path`, and `namespace` for XML records that have one. The extraction names the parent table in `parent_table_key`, the node in `parent_table_node_id`. `sheet`, `cell_range`, `header_row` and `selector` are null.
- **`nested_in`** is a reserved link from a table to the table whose records hold its records.
- **Locators** have `kind: "structured"` and `path` in place of `selector`. No calculation can open such a file, so graph answers do not offer them as table locations.
- **`source_refs`** cite the indexed chunk that holds the value, not a summary of the file.
- **An extraction** can hold entities from columns, which have a locator, beside entities the model found in prose, which have none. Only the second kind is put to the merge model.

What is a table:

| In the file | In the graph |
|---|---|
| An array of objects; an XML element that repeats under one parent anywhere in the file | A table, one row per record |
| JSON and YAML: an object with at least two values, all of them objects that have a key in common | A table with the key in the column `(key)` |
| The file itself, and each object inside a record | Columns, such as `customer.name`. The file is a table of one row |
| XML attributes, and the text of an element that also has attributes | The columns `@name` and `#text` |
| An array of plain values | One column in which a record has several values, each counted for itself |
| Records inside records | A table of their own, `nested_in` the outer one |
| Several documents in one YAML file | A table with one row per document |

Paths are written `$.orders[*].lines[*]`, `$.services.*` and `/orders/order/line`.

### Extraction interface

`functions_knowledge_graph_extraction.py` holds the model step as functions with no storage of their own:

```
propose_ontology(sample_texts, *, model_selection, settings=None, identity_context=None)
    -> {entity_types, relationship_types, origin: "proposed"} # the store assigns the revision
extract_from_text_units(text_units, ontology, *, model_selection, unit_size=4,
                        settings=None, identity_context=None)
    -> {entities, relationships, token_usage}                 # shapes as in graph_extractions
load_document_text_units(document_id, *, scope_type, scope_id, user_id=None) -> [text_unit]
```

A text unit is `{chunk_id, page_number, text}`. `chunk_id` is the chunk's AI Search document key (`id`).

- `model_selection` has the shape of `metadata_extraction_model_selection`. An incomplete one is refused; no other model is used in its place.
- `identity_context` is `{"user_id": ...}`, the person the model call is made for.
- `unit_size` is the number of consecutive text units one model call reads.
- `local_id` is unique within one extraction. The same entity found by two calls appears twice, and the version build merges it.
- `weight` is an integer from 1 to 10.
- An extraction is all or nothing. A failure raises `KnowledgeGraphExtractionError`, whose `code` is `model_unavailable`, `structured_output_rejected`, `throttled`, `timed_out`, `provider_unavailable`, `call_refused`, `call_failed`, `truncated`, `invalid_output`, `invalid_ontology` or `no_text`.
- `decide_entity_merges(questions, *, model_selection, settings=None, identity_context=None)` returns `{answers, token_usage}`: for each entity, the position of the candidate that is the same thing, or `None`.
- `propose_ontology_detailed` and `extract_from_text_units_detailed` also return a record of each call. The extraction one keeps what succeeded when a call fails.

## Technical specifications

Pieces not listed here are completed by the pull requests that build them.

### Jobs, build and publish

| Module | Holds |
|---|---|
| `functions_knowledge_graph_queue.py` | What document and settings code calls; the document `graph_*` fields |
| `functions_knowledge_graph_jobs.py` | The worker |
| `functions_knowledge_graph_failures.py` | Why a job failed, whether it is tried again and when, and what people are told |
| `functions_knowledge_graph_rebuild.py` | Starting a failed graph again, for owners and administrators |
| `functions_knowledge_graph_build.py` | Merging extractions into nodes and edges |
| `functions_knowledge_graph_themes.py` | Grouping entities into themes, and a reader's own counts of them |
| `functions_knowledge_graph_theme_summaries.py` | Writing summaries, and carrying them over to a new version |
| `functions_knowledge_graph_files.py` | Blob snapshots and stored embeddings |
| `route_backend_knowledge_graph_index.py` | How many published graphs are in the search index, and queueing the others |
| `run_knowledge_graph_job_loop` in `background_tasks.py` | The loop, in the main app and in the standalone scheduler |

```mermaid
flowchart LR
    ready[Document processed] --> extract[extract_source job]
    enabled[Graph turned on] --> backfill[backfill_scope job] --> extract
    extract --> cache[(graph_extractions)]
    meta[Tags or metadata changed] --> build
    deleted[Document deleted] --> build
    hourly[Every hour, or graph turned on] --> scan[scan_sources job] --> extract
    scan --> build
    cache --> build[build_version job]
    build -. failure that can pass .-> build
    off[Graph turned off] --> release[release_scope job] --> cleared[Files say nothing about a graph]
    build --> version[New version] --> publish[Publish] --> readers[Readers switch]
```

**What queues work.**

| Change | Work |
|---|---|
| A document finishes processing, is extracted again, or becomes current because a newer revision was deleted | Read it, then build |
| Title, authors, abstract, keywords, publication date, organization, classification, tags or file name change | Build only, no extraction |
| A document is deleted | Its cached extraction is deleted at once, then build |
| A conversation, memory, generated file, prompt or agent is new, changed or gone | Found by the hourly scan; see [Conversations and other content](#conversations-and-other-content) |
| An owner turns the graph on | Queue every document the workspace owns |
| An owner or administrator turns the graph off | Clear the graph status of the workspace's files. The graph is kept |
| An owner, a workspace admin or an application administrator starts a failed graph again | Read the files that failed, then build at once |
| An administrator changes who may use the graph, or the model | The same, for every workspace that is allowed and turned on. The loop notices the change; saving settings starts nothing itself |

**Jobs.** A job's id follows from its workspace, type and document, so asking twice is one job. The loop holds a lock only while it finds and claims jobs, and runs up to 3 at a time in each process. A running job renews a 5-minute lease every minute; when its process stops, another takes the job once the lease has passed. A job whose process stopped with it 3 times is not started again.

**Failures.** `classify_failure` gives every failure a code from the kind of error, its own code and its HTTP status, never from its text. The code decides whether the job is tried again:

| Tried again | Fails at once |
|---|---|
| `throttled`, `timed_out`, `provider_unavailable`, `call_failed`, `embedding_failed` | `model_unavailable` (also 401, 403 and 404), `structured_output_rejected`, `call_refused`, `truncated`, `invalid_output`, `embedding_unavailable` |
| `storage_unavailable` | `storage_refused` (400, 401, 403 and 413), `element_too_large` |
| `no_text`, `unexpected` | `invalid_ontology`, `tabular_unreadable`, `interrupted` |

A build waits 1 minute, 10 minutes, 1 hour, 4 hours and 12 hours before its further tries, about 17 hours in all, because nothing else asks for it again. Every other job waits 1 and then 10 minutes. A change in the workspace, or **Build again**, starts the tries over.

**Turned off.** A `release_scope` job sets `graph_status`, `graph_version`, `graph_error` and `graph_reason` of the workspace's files to `None`. It is the only job that runs while a graph is off, and it waits until no other job of the workspace is running, so a build that was under way cannot mark a file afterwards. Turning the master switch off, or taking a workspace off a list, queues one for every workspace concerned. The versions, cached readings and index entries stay, so turning the graph on again reads only what changed, and the next version puts the files back in the graph.

**Reading a document.** The text comes from the chunks in AI Search. The revision is a hash of the chunks, so an unchanged document is never paid for twice, not even after the graph was turned off and on. A failed part of a document is read again up to 2 times before the document fails. [File types](#file-types) lists what is included. Every other type is `not_included`, as are old revisions, documents that wait for approval and documents shared in from elsewhere.

### File types

A spreadsheet is read from its stored original. An email and a JSON, XML or YAML file are read from their text and their stored original. Every other file is read from the text and details the upload already stored.

| Extensions | What the graph reads | How | Left out when |
|---|---|---|---|
| `txt`, `md`, `html`, `log`, `doc`, `docm`, `docx`, `dotx`, `pdf`, `ppt`, `pptx`, `potx` | The indexed text | Model | No text was indexed |
| `msg`, `eml` | The indexed text of the email. With the original stored also sender, recipients, date, thread and the names of attachments | Model for the text; the file itself for the rest | No text was indexed |
| `one`, `onepkg`, `vsdx` | The indexed text. OneNote gives typed text only | Model | No text was indexed |
| `json`, `xml`, `yaml`, `yml` | The stored file: its records as tables and columns, and the names and links in them. The passages that hold prose. Without the original, the indexed text. See **Reading JSON, XML and YAML** below | Model for what each column holds and for the prose, then the file itself | It is over 50 MB, holds over a million values, or cannot be read as its format; without the original, when no text was indexed |
| `jpg`, `jpeg`, `png`, `bmp`, `tiff`, `tif`, `heif`, `heic` | Text read from the image, and the description from vision analysis when an administrator has turned that on | Model | The image has no text and no description |
| Audio (`AUDIO_EXTENSIONS` in `config.py`) | The transcript, with the time each part starts | Model | No speech was found |
| Video (`VIDEO_EXTENSIONS` in `config.py`) | For each 30 seconds: the transcript, on-screen text, and the people, places, topics, keywords and objects Video Indexer named | Model | Nothing was found in the video |
| `xsd` | Global elements and types, namespaces, and the schemas it includes and imports, from the document record | Structure, no model call | The schema declares no global elements or types and refers to no other schema |
| `csv`, `xlsx`, `xls`, `xlsm` | The stored file: its tables and columns, and the names and links in them. See **Reading a spreadsheet** below | Model for what each column holds, then the file itself | The original file is not stored, because enhanced citations were off at upload |
| Anything else | Nothing | | Always |

A file that is left out has the status `not_included`, and `graph_reason` says why.

Limits of what the upload stores:

- **Audio** evidence has the time its part of the transcript starts, for recordings uploaded or processed again since 1.0.452. Older ones have only the number of the part: the times are not known without transcribing again, which costs Speech usage, so it is not done by itself. Audio held for content screening is published without times. Speakers are not kept.
- **Video** speakers are not kept. People, places and topics are kept only inside the text, so the model reads them there; they are not nodes of their own accord.
- **XSD** names come from the document record, which holds the first 100 elements, 100 types and 100 references. Local elements, attributes, annotations and the type of an element are not kept, so they are not in the graph.
- **Email** gives its sender, recipients, thread and attachments only when the original is stored, which needs enhanced citations at upload. Without it the email is read as text alone. The content of attachments is not read. Pictures shown inside the body are not listed. `eml` files are not an accepted upload.
- **JSON, XML and YAML** without a stored original are read as text, as before 1.0.451. With one, the link between one record and the records inside it is not kept, only that between their tables. `$ref` and other pointers inside a file are not followed. XML files that define entities are left out.

Workspaces whose graph was on before 1.0.394 are read again once at the upgrade, which brings in their existing files of every type above. One that already ran 1.0.394 reads its existing images, audio, video and XSD files the next time an administrator changes a graph setting that has every workspace read again, such as who may use the graph or the model, or its owner turns the graph off and on. New uploads are read at once.

**Reading a spreadsheet.** The job downloads the stored file, reads it row by row for the counts and samples of every column, has the model say what each column holds, and reads the file again for the names and links. The model never sees all rows. The revision is a hash of the stored file's version, its summary and the limits, so changing a limit reads the workspaces' spreadsheets again. Workspaces whose graph was on before 1.0.394 get their spreadsheets the same way, without anyone asking. A process reads one spreadsheet at a time. A damaged or protected file fails and is not tried again.

**Reading an email.** The job has the model read the email's text, then downloads the stored file and reads its Outlook properties. Workspaces whose graph was on before 1.0.450 are read again once at the upgrade, and so for JSON, XML and YAML at 1.0.451. That costs no model call for documents that did not change: their emails gain the structure, and everything else is found in the cache. An email whose stored file is damaged fails and is not tried again.

**Reading JSON, XML and YAML.** The job downloads the stored file and parses it in memory, one file at a time per process. It counts and samples every column, has the model say what each column holds with one call per table, and reads the names and links from the file. The model then reads only the indexed chunks that hold a column of free text. So a data file costs one short call per table instead of all its text, and entities the model used to pick out of raw data are no longer there unless a column holds them. A file that was in a graph before is read this way once at the upgrade, which costs those calls.

**Ontology.** The first document read has the model propose the types from a sample of up to 12 documents. When two workers propose at once, the first one saved is used by both.

**Merging entities.**

1. The same type and the same normalized name are one node.
2. Names merged in the version before stay merged.
3. For every other new entity, the model is shown the 5 nearest entities by embedding and says which one is the same thing, if any. Nearness only chooses what is asked about. There is no similarity score above which two entities are merged.

Spreadsheets add two rules. An identifier or alias that a table gives for an entity joins it to the entity of that exact name and type; when it fits several, all stay apart and each lists the others as `possible_same_as`. And an entity found only in spreadsheets is not put to the model: it is among the entities a new one from a document is compared with.

An entity is asked about once, at its first build. When the model cannot be asked, the entities stay apart, are marked `merge_pending`, and are asked about at the next build.

**Limits per element.** A description holds up to 2,000 characters from different documents. A node or relationship keeps up to 200 source references, taken from its documents in turn, and at most 20 of one document. `source_document_ids` is always complete.

**Publishing.** A build starts when its workspace has no document left to read. Readers keep the version before until the new one is complete. A failed document is left out, listed in `excluded_document_ids`, and shows `failed` with a reason. A build that stops halfway is deleted and tried again. The first version is not published when no document could be read. Progress is recorded at every step of the build and at most every 15 seconds within one.

**Search index.** `simplechat-graph-index` goes through the same check, create and add-fields process as the other search indexes, and like them is created on an administrator's request. Until an administrator creates it, versions are published with `entity_index_ready: false`. Creating the index, or adding fields to it, queues one `index_version` job for each published version that is in use. The job reads the version's entities, embeds them, reusing stored vectors where the text is unchanged, writes them to the index, removes entries of entities that are gone, marks the version ready, and drops the workspace's cached searches. It never changes the graph, calls no chat model and leaves readers on the version they had. These jobs are claimed before others.

| Outcome | Meaning |
|---|---|
| `indexed` | The version can be searched |
| `nothing_to_index` | The graph is off, or the version is ready already |
| `index_missing` | The index is not there; the version stays not ready |
| `superseded` | A newer version was published meanwhile, and it fills the index itself |

| Admin route | Returns |
|---|---|
| `GET /api/admin/knowledge-graph/search-index` | `{published, waiting, jobs}`: published graphs in use, those that cannot be searched yet, and unfinished `index_version` jobs |
| `POST /api/admin/knowledge-graph/search-index/reindex` | `202 {queued}`. Queues the waiting graphs, or every one with the body `{"all": true}` |

**Blob files.** The private container `knowledge-graph` in the Enhanced Citations storage account holds one JSON snapshot for each kept version, and the entity embeddings of the last build. Without a storage account a graph still works; each build then embeds every entity again.

**Turning a graph off** stops its queued work. The published version stays stored but unread. Turning it on again brings it up to date.

**Known limits.**

- A build holds the merged graph of one workspace in memory. The size a plan can hold has not been measured.
- A workspace that receives new documents without a pause gets no new version until there is one.
- The facts of a deleted document stay in the retained earlier version until later versions replace it. Readers leave them out, because the document can no longer be read. While a graph is off, they also stay in the published version.

### Themes

A theme is a group of entities that are more connected to each other than to the rest of the graph. Every version build finds the themes of its graph and stores them as `cluster` elements. It takes no model call.

```mermaid
flowchart LR
    merged[Merged entities and relationships] --> documents[What documents say]
    documents --> louvain[Louvain grouping]
    earlier[(Themes of the version before)] --> louvain
    louvain --> themes[Themes, level 0]
    themes -->|more than 40 entities| parts[Sub-themes, level 1]
    themes --> stored[(graph_elements)]
    parts --> stored
```

**What ties two entities.** A relationship that a document states counts its weight. Being named in the same passage of a document counts 0.5, unless the passage names more than 12 entities. Links to documents, tags, tables and other items do not count.

**How they are grouped.** Louvain modularity, in the app's own code, so no library was added. It is not random: the same graph gives the same themes. It starts from the themes of the version before, and a theme that shares more than half of its entities with an earlier one keeps that one's id. So the themes of a part of the graph that did not change stay the same.

- A group of fewer than 3 entities joins the group it has the strongest ties with.
- A theme has at least 3 entities that a document's text names. Entities known only from the cells of a spreadsheet, the values of a JSON, XML or YAML record, an XML schema or an email's addresses, thread and attachments can join a theme but never make one.
- What is read from an email's or a schema's structure is tied by its relationships only, not by the passage it cites: all of an email's structure cites the passage with its header. It is listed after a theme's other entities and names a theme only when nothing else does.
- A theme of more than 40 entities is split once into sub-themes, when it has at least two.
- An entity can be in no theme. The numbers above are constants in `functions_knowledge_graph_themes.py`, set before any measurement.

**Access.** Nobody gets anything from a source they cannot open:

- **Grouping.** Only what documents say takes part. Conversations, memories and generated files tie nothing together, and an entity known only from them is in no theme. So the themes are the same as in a graph that never held them, for every reader, and a theme cannot hint at a conversation.
- **Members, counts and title** are those of the nodes the caller can read, from the same filtered reads as everywhere else. When a document is deleted, what came only from it leaves the themes at once.
- **A summary** is shown only to someone who can read every document in `summary_source_ids`, with the title that was written with it. Without that list it is not shown to anyone.

**When it fails.** Grouping is a step of the build, `themes`. An error in it fails the build with the same codes, waits and messages as any other step, and the published version stays.

**Cost.** Grouping 30,000 entities with 120,000 relationships took 3 seconds on one Windows machine, over made-up data. Listing themes reads one page of them, except while the caller cannot read one of the version's documents: then it reads the theme list of every node they can see, to count for them. A new version ends that.

**Written summaries.** A build writes none. When a graph question (`themes`) first needs a theme, the extraction model writes its title and a summary of three to six sentences, and it is kept on the published version.

```mermaid
flowchart LR
    question[Broad question] --> pick[Pick the themes]
    pick --> stored{Summary stored?}
    stored -->|yes, and all its documents readable| answer[Answer]
    stored -->|no, and fewer than 6 written| write[Extraction model writes it] --> keep[(cluster)] --> answer
    build[Next version] -->|same text| carry[Carried over] --> keep
```

- **Written from** the theme's 40 most connected entities and 60 heaviest relationships, up to 24,000 characters. An email's addresses, thread and attachments are chosen after the entities its text names. Only text that comes from documents alone is used. An entity that a conversation or memory also describes in a personal graph is given by name and type, and what a group's conversation says is never read.
- **Not written twice.** A new version keeps a summary when the text, the instructions and the model are the same. When a chosen entity or relationship changes, it is written again at the next question that needs it.
- **Limits.** At most 6 for one question, 3 at a time; `theme_summaries_limited` says how many were left. A failure is a finding, and the next question tries again.
- **Who gets it.** Only someone who can read every document it was written from. After a document is deleted, summaries that used it are withheld until the next version. A question limited to chosen documents or tags gets no summary. An agent that was given certain documents gets a summary only when it was written from those alone.
- **Counted and recorded.** Its bytes are in the graph's storage in Control Center and in `size_bytes` of `/status`. The activity record holds the number written and the tokens, no title or name.

A document search does not use themes: it writes no summary, shows none, and returns what it returned before. The graph's read API writes none either.

**Known limits.**

- In a personal graph a merged entity can keep a name that comes from a conversation, and that name can be in a summary, as it can in other answers.
- The Blob snapshot has only the summaries that were carried over at the build.
- The Themes tab shows summaries that questions had written. It has no way to have one written, because that uses tokens.
- Its search looks at the 200 most connected entities that match.

### Conversations and other content

microsoft/simplechat#2245.

| Module | Holds |
|---|---|
| `functions_knowledge_graph_content.py` | What each source is, the access rule, and reading its text |
| `functions_knowledge_graph_jobs.py` | The scan, the reading and the build |
| `functions_knowledge_graph_queue.py` | What deletion code calls |

**The access rule.** Nobody gets anything out of a graph that comes from a source they cannot open. No setting changes this. Two functions apply it, and nothing else decides it:

- `list_content_sources(scope_type, scope_id)` says which graph a source belongs to, from the stored records.
- `list_viewable_sources(user_id, sources)` says which of a group's conversations and their files one person can open now. It calls the application's own check, `assert_user_can_view_collaboration_conversation`.

The scan and the build ask the first, and every read asks both again. An item that is deleted is hidden at once, and someone removed from a conversation or from the group loses it at once, without a new version.

| Source | Decided from | Goes into | Seen by |
|---|---|---|---|
| A person's own conversation | `conversations.user_id`. Only the owner can open it. `chat_type`, `context` and `group_id` record which workspaces it searched, not who sees it | The owner's personal graph, also when it searched group or public documents | The owner |
| Shared conversation of a group, for every member or for invited members | `collaboration_conversations.scope.group_id` | The group's graph | Each member who can open the conversation |
| Shared conversation between people, outside a group | The same record | No graph | |
| Workflow conversations and the hidden records behind shared ones | `chat_type`, `conversation_kind`, `collaboration_conversation_id` | No graph | |
| Memory | `agent_facts.scope_type` and `scope_id` | A person's own: their personal graph. One saved for a group: no graph | The person |
| Generated file | Its conversation. A file that waits for approval, was refused or is not published is left out, and so is one already saved to a workspace, where it is a document | Where its conversation goes. A file whose access is checked for each person never enters a group graph, and a personal one only when its owner may open it | Whoever can open the conversation |
| Prompt | `prompts.user_id`, `group_prompts.group_id`, `public_prompts.public_id` | Its workspace's graph | Everyone who can open the workspace |
| Agent | `personal_agents.user_id`, `group_agents.group_id`. Global agents belong to no workspace | Its workspace's graph | Everyone who can open the workspace |

No conversation belongs to a public workspace, so a public graph holds prompts beside its documents and nothing else.

**What a member outside a conversation can tell.** Nothing from the graph, and this holds for the group's owner and admins too.

- **Elements.** A node or edge is left out unless the caller can open one of its sources. A link that names two sources needs both. An edge is never returned without its two ends.
- **Text.** What a group's conversation says is never written into the text every member reads. The build stores it apart on the element, by source, and `compose_for_viewer` adds the parts the caller can open:

    ```
    node, edge: viewer_text:  [{source_id, description, aliases (node) | weight (edge)}]
    node:       viewer_links: [{source_ids, count}]     # edges seen only by someone who can open one of these
    ```

    `description`, `aliases`, `weight` and `degree` on the element itself come from the sources every member has.
- **Names.** A node takes its name from a source every member has. Names that only conversations use become one node only when the same conversations use all of them. Otherwise they stay apart, because one node would show each reader a name from the others' conversation.
- **Spreadsheets.** An identifier or alias that a spreadsheet gives also joins a name from a conversation, and only people who can open the conversation are told. `possible_same_as` never lists a name that only conversations use, except on that name's own node. `merged_from`, `merged_by_alias` and `merge_pending` are not returned to anyone. A name found only in spreadsheets is not put to the model because a conversation uses it too.
- **Numbers.** Lists, totals, connection counts, type counts, `/status` and `/versions` are counted for the caller. `size_bytes` is `null` for a group, because it is that of the whole version. `excluded_document_ids` names only conversations the caller can open.
- **Types.** A group's types are proposed from its documents only. When a conversation is read before any document, the group gets a fixed general list, so that a type cannot tell what a conversation is about.
- **Search.** `search_graph_entities` checks its matches against the denied sources before it returns them. The index holds only the text every member has. A document search leaves out what comes from conversations alone for everyone, so its cached result is the same for each member.
- **Activity.** The group's owner and admins can read its activity. Records of reading or removing a conversation give the kind of source and the tokens spent, not which conversation, and a version that holds conversations is recorded without its totals.

**Choosing what is included.** Every source is on once the graph is on. Three levels can leave something out, and none can show anybody what they cannot open.

| Level | Who | Where | Stored in |
|---|---|---|---|
| A kind of source, for a kind of workspace | Administrator | Admin Settings, Knowledge Graph, both interfaces | `knowledge_graph_<type>_include_<source>` |
| A kind of source, for one workspace | Owner of the group or public workspace; a user for their own | Workspace **Settings**; **Preferences** > **Memory and data** | `knowledge_graph.include_<source>`; `knowledge_graph_include_<source>` |
| One conversation, memory or generated file | The user for their own graph; in a group its owner and admins, for the conversations they can open, and whoever started the conversation | The graph's **Sources** tab | `source_exclusions` |

What is left out is hidden from answers and from the graph view at once, what was read from it is deleted, and the next version is built without it. Adding it back reads it again. Removing a conversation does not remove its generated files; they are on the list too. Every change is recorded: an owner's or person's as `knowledge_graph_settings_change`, an administrator's with `knowledge_graph_access_updated`.

**How each joins.**

- **Conversations, memories and generated files** are read by the extraction model, cached by a hash of their text, and merged like documents. A message is one text unit; `chunk_id` is the message id and `page_number` its place in the conversation. Deleted, masked, blocked, retried and generated-file messages are not read.
- **Generated files** are read when they are stored as text: `.txt`, `.md`, `.json`, `.xml`, `.yaml`, `.yml`, `.html` and `.log`, up to 5 MB. Other files join by name and summary, because the app stores no text of them.
- **Prompts and agents** become a node from their name and description, with no model call. Prompt text and agent instructions are not copied.

| Relationship type | From, to |
|---|---|
| `mentioned_in` | entity, conversation or memory or generated file |
| `cited` | conversation, document its answers cite |
| `based_on` | generated file, document cited by the answer that made it |
| `from_conversation` | generated file or memory, conversation |
| `uses_knowledge` | agent, document or tag it was assigned, or the workspace when it reads all of it |
| `belongs_to` | prompt or agent, workspace |

A link is made only when both ends are in the graph. Something outside it, such as a group document cited in a personal conversation, is not named.

**Schedule.** Once an hour the job loop queues one `scan_sources` job for each workspace whose graph is on. Turning the graph on queues one too. The scan compares each item's marker (a hash of its title and time, or of its text) with the one it was last read at, queues what changed, drops what is gone, and asks for a build when something did. A conversation is read once it has been quiet for 30 minutes. Pinning or renaming costs no model call, and a change that leaves text, title and citations alone builds no version.

**Deleting.** Deleting a conversation, by a person or by retention, or deleting a memory, deletes what was read from it at once, also while the graph is off, with that of the conversation's generated files. Deleting or masking a message has the conversation read again without waiting for the schedule. The next version leaves the item out.

**Answers.** A document search uses these sources only through entities that documents mention too, because it adds document passages and nothing else. A graph question (`graph_query`) uses them when all of these hold: only the asker can read the conversation the answer goes into, the question covers the whole workspace rather than chosen documents or tags, and it comes from orchestration. The answer names them under `sources`. In every other case, agents included, what comes only from them is left out, and so are descriptions and other names that may have been written from them.

**Known limits.**

- An item removed in another way than those above, such as a prompt, is hidden at once but leaves the stored version at the next build.
- When an owner loses access to what a generated file was made from, the file stays in their own graph until it is read again.
- In a personal graph, a merged entity keeps the name most of its sources use, which can be one from a conversation. An answer in a shared conversation can show that name.
- Each read of a group's graph checks every conversation the version holds, with about three point reads each and eight at a time. The cost for a group with hundreds of conversations is not measured.
- A member who can open a conversation cannot find an entity by a name that only the conversation uses for it. The name shows on the entity itself.
- Retained earlier versions keep what they held until later versions replace them, as for documents.

### Settings and enablement

| Piece | Where |
|---|---|
| Defaults and allowlist normalizers | `functions_settings.py` |
| Resolver, extraction model selection, classic form parsing | `functions_knowledge_graph_settings.py` |
| Classic admin pane | `templates/admin/_panes/knowledge-graph.html`, `admin_settings.js`, `admin_model_endpoints.js`, `route_frontend_admin_settings.py` |
| V2 admin section `knowledge-graph-section` | `admin_settings_nav.py`, `admin_settings_fields.py`, `ModelPicker.tsx` |
| Workspace toggle | `functions_group_settings.py`, `functions_public_settings.py` and their policy modules, `WorkspaceSettingsSection.tsx` |
| Personal toggle | `route_backend_users.py`, `PreferencesTab.tsx` |
| Search index controls, shared with the other indexes | `route_backend_settings.py`, the index messages in `admin_settings.html` and `admin_settings.js`, `SearchIndexesPanel.tsx` |
| Search index status line and re-indexing | `KnowledgeGraphIndexPanel.tsx`, `setupKnowledgeGraphIndexStatus` in `admin_settings.js`, `route_backend_knowledge_graph_index.py` |
| Activity | `log_knowledge_graph_settings_change` (owners) and `log_knowledge_graph_access_change` (administrators) in `functions_activity_logging.py` |

- The owner's stored choice is kept while administrators disallow a workspace. It has no effect until they allow it again.
- The V2 bootstrap sends `features.enable_knowledge_graph_personal` as true only when the master switch and the personal switch are both on and the user is allowed. A user who turned their graph on and is no longer allowed sees that in Preferences, and can withdraw the choice.
- `POST /api/user/settings` answers 403 when a user who is not allowed turns the graph on.
- Saving admin settings records what changed about who may use the graph: each switch before and after, and the ids added to and removed from each list. A save that changes none of it adds no record.
- The extraction score is left out of a model profile's revision, so a new measurement does not invalidate saved orchestration plans.
- Removing or disabling the chosen model on a connection clears the choice, as it does for the metadata extraction model.

### Storage

`functions_knowledge_graph_store.py` holds all of it. The read API calls it.

**Containers.** `config.py` declares the three containers, and the Bicep, Terraform and Azure CLI deployers create them. An existing deployment gets them at the next start of the app: with a key through the data plane, and under managed identity through Azure Resource Manager (`functions_cosmos_container_provisioning.py`). They are created whether or not the feature is on, like every other container.

**Extractions.** `save_extraction_parts` splits the entities and relationships so that each item stays under 1.8 MB, measured as the SDK sends it. The limit of Cosmos is 2 MB. A new save of the same source revision overwrites the old parts and deletes the ones left over. Tokens are kept on the first piece of a split part, so their sum stays correct.

**Elements.** Writes go in transactional batches of at most 100 elements and 1.8 MB. Every read is a query or point read inside one `graph_key` partition. A neighborhood read runs one edge query and one node query per step and per 200 nodes, for at most 3 steps and 1,000 nodes. It looks at the heaviest edges first, up to 5 for each node of the limit, and when they lead to more nodes than fit it keeps the most connected ones.

**Versions.**

1. `create_version` takes the next number and records it as `building`. Two workers never get the same number.
2. `publish_version` counts and measures the stored elements and lists their documents on the version, then switches `workspace_state.published_version` in one conditional write. That write is the publish. It is refused when a newer version is already published.
3. The version is then marked `published`, and earlier published ones `superseded`.
4. Versions beyond `knowledge_graph_retained_versions` (2 when unset, never less than 1, the published one included) are deleted with their index entries. Builds older than the published version are deleted too, because they can no longer publish.

Running `publish_version` again after an interruption finishes the same publish. A failed deletion is logged, does not fail the publish, and is tried again at the next one. `delete_version` on the published version unpublishes the workspace first.

**Size.** `size_bytes` is the UTF-8 size of the stored elements of the published version, read back from Cosmos. It leaves out the retained previous version, the cached extractions, Cosmos's own index and the AI Search index.

**Ontology.** `save_ontology` raises `revision` only when the types change, because extractions are cached against it.

**AI Search index.** The schema is `static/json/ai_search-index-graph.json`, with copies in `artifacts/ai_search_index/`, `deployers/terraform/artifacts/` and `deployers/azurecli/`. The admin check, fix and create index actions accept `"indexType": "graph"`. The Bicep deployment creates the index with the others when it is missing. The Terraform and Azure CLI deployers create no index, so there it is created from the admin page, like the others. The admin pages check it with the other indexes while the knowledge graph is on, and the check adds missing fields. When the index is created or gets fields, the answer carries `reindexQueued`: the number of graphs queued, or `null` when queueing failed. Vector writes go through the same write gate and embedding model check as document chunks. The index is on the list that is checked before the embedding model changes: a graph index that holds entries blocks the change, as the document indexes do.

### Read API

| Piece | Where |
|---|---|
| Routes, arguments and error answers | `route_backend_knowledge_graph.py` |
| Workspace access, readable documents, payloads | `functions_knowledge_graph_reads.py` |
| Filtered reads | `functions_knowledge_graph_store.py` |

`open_published_graph(user_id, scope_type, scope_id)` in the read module checks access and enablement and returns the published graph key with the caller's readable and denied documents. Any other feature that reads a graph for a user can call it.

**Readable documents.** A document is readable when it belongs to the workspace, or was shared with it and accepted, and is not held for approval or content screening. An older revision stays readable, so a graph keeps its content between an upload of a new revision and the next published version. A deleted document is readable by nobody, so what came only from it disappears at once.

**Cost of a request.** Each one reads the access fields of the workspace's documents in one query, then compares them with the version's list. Only the documents the caller cannot read are sent with the graph queries, which is normally none.

**Known limits.**

- A node's description, other names and connection count were merged from all of its documents when the version was built. A caller who can read only some of them sees the merged text and the full count.
- A version's document list is one Cosmos item, which holds about 45,000 documents.
- One graph query takes at most about 12,000 unreadable documents. Past that it fails; publishing a new version shortens the list.

### Extraction (`functions_knowledge_graph_extraction.py`)

The model is resolved and called the way metadata extraction does it. Every reply is held to a strict JSON schema whose entity and relationship types are the ontology's names, and is checked against that schema. A model that does not accept structured output fails with `structured_output_rejected`; there is no fallback to free text.

The prompt numbers the text units of a call, and the model cites those numbers. They become `source_refs`. An entity that cites no real unit, or a relationship to an entity the reply did not record, is left out and counted in the call's record.

**Extraction unit.** One call reads a group of consecutive chunks: 4 by default, fewer when the next chunk would take the group past 24,000 characters.

- The instructions and the ontology are paid for once per call, so single chunks cost more for the same text.
- A relationship that crosses a chunk boundary is only visible when both chunks are in the call.
- Very long input makes a model miss entities, so a whole document is not sent at once.

The default is a starting point. The measurement compares 1, 4 and 8 and settles it.

### Measurement run (`functions_knowledge_graph_measure.py`)

An admin diagnostic that works with the knowledge graph off. All routes are under `/api/admin/knowledge-graph/measure`.

| Route | Does |
|---|---|
| `GET /options` | Lists the available models, the defaults and the limits |
| `POST /runs` | Starts a run in the background; returns its first report |
| `GET /runs` | Lists runs, newest first |
| `GET /runs/<run_id>` | Returns the report, which is also the progress. `?download=1` returns a file |
| `GET /runs/<run_id>/extractions/<document_id>` | Returns one document's raw extraction. `?download=1` returns a file |
| `POST /runs/<run_id>/cancel` | Stops the run after the model call it is making |
| `DELETE /runs/<run_id>` | Deletes a finished run's files |

Fields of `POST /runs`:

| Field | Meaning |
|---|---|
| `scope_type`, `scope_id` | The workspace. Required |
| `model_selection` | `{endpoint_id, model_id}` from `/options`. Required |
| `document_limit` | 1 to 200, default 30. Documents are taken one file type at a time in turn, so the mix is kept |
| `unit_size` | 1 to 32, default 4 |
| `pricing` | `{input_per_million, output_per_million, currency}`. The app holds no price list; without this, costs are `null` |
| `document_ids` | Measure exactly these documents |
| `baseline_run_id` | Reuse that run's ontology and text documents, so two runs differ only in what you changed |

- **Storage.** A run writes only to the private Blob container `knowledge-graph-measure` in the Enhanced Citations storage account. The container is created on the first run. The files stay until the run is deleted.
- **Access.** A run holds workspace content, so an admin can only start or open runs over a workspace they can already read: their own personal workspace, a group they belong to, or a public workspace.
- **Documents.** Only documents the workspace owns are measured, not documents shared into it.
- **One at a time.** A second run is refused while one is in progress, because the two would share the model's rate limit and the process's memory.
- **Restarts.** A run ends if the app restarts. It then shows as `stalled` after 30 minutes without progress.
- **Averages** cover only documents whose every call succeeded. The totals include tokens spent on the others.
- **Pages.** `page_count` is the document's page count. For formats without pages, such as text and Markdown, it is the number of chunks.
- **Spreadsheets and CSV files** are loaded with the tabular tools' own loader. `dataframe_bytes` is the size of the loaded tables. `process_memory_growth_bytes` is how much the whole app process grew at its peak while loading, so run it at a quiet time. Tables the loader cannot open without a person's choice are listed in `skipped_tables`.

### V2 user interface

The first slice of #2242. It is built against the read API above and shows nothing until an administrator allows the workspace to use the feature.

**Where the section comes from.** The server reports a `graph` section, in the `knowledge` group, for personal (`functions_workspace_sections.py`), group and public (`functions_workspace_context.py`) workspaces only where `is_knowledge_graph_allowed_for_scope` says administrators allow it: the same answer that offers the owner the toggle. Until the owner turns it on, the section says so and names where the toggle is. When the section isn't reported, the interface shows no trace of it: no navigation entry, no locked card on the overview. This is the one section handled that way (`hideWhenUnreported`), because every other section is always reported with a reason. In a group or public workspace the section opens to everyone who can view the workspace, including a signed-in reader of a public workspace who is not a member.

**What it shows.**

| Tab | Content |
|---|---|
| Graph | One neighborhood at a time, opening on the most connected node. Click a node to select it and load its connections. Search, a type filter for the search, and a toggle for each type shown. |
| Themes | The themes, the largest first, with search. Opening one shows its sub-themes and its most connected entities, each of which opens in the graph. |
| Schema | Entity types and relationship types with their descriptions and counts. Read-only for now. |
| Entities | Every entity, with search, a type filter, paging and **Show in graph**. |
| Relationships | Every relationship as a sentence, with search, a type filter and paging. |
| Sources | What the graph includes beside documents, and removing a conversation, memory or generated file or adding it back. |
| Versions | The version in use, progress, and for the owner and admins the version history. |

The details panel gives the selected node's description, type, other names, theme, source files and connections. The theme opens in the Themes tab, whose address (`?tab=themes&theme=<id>`) can be shared. Source files link to the document in group and public workspaces; a personal document has no address of its own, so it is named without a link.

**How much is loaded.** Opening a node asks for 60 neighbors, most connected first, and **Show more connections** asks for up to 500. The view holds at most 3,000 nodes and says when it is full. Nodes already drawn never move when others arrive; **Rearrange** lays the whole view out again.

**Ask about this.** `NodeDetailsPanel` takes an optional `onAskAboutNode`. Nothing passes it yet, so no button is shown. The retrieval work (#2241) passes a handler that opens a chat about the node.

**Files.**

| File (under `application/v2_ui/src/`) | Purpose |
|---|---|
| `lib/knowledgeGraph.ts` | Typed client and validators for every read route, and the document status wording |
| `lib/knowledgeGraphView.ts` | Merging neighborhoods, type filter, colors and node placement, with no React |
| `lib/knowledgeGraphSource.ts` | Chooses the read API or, in development only, made-up data |
| `lib/knowledgeGraphFixtures.ts` | Seeded graph generator and in-memory client |
| `components/knowledgeGraph/` | Tabs, details panel, drawing and hooks |
| `pages/workspace/KnowledgeGraphSection.tsx` | The section |

**Progress and failures.** Above the tabs the section shows how many files were read out of those to read, and then the step the build is at. When the last build failed it shows why and when it is tried again. The owner and admins of the workspace get **Build again**, or **Try those files again** when a version was published without files that could not be read. The details in Control Center show the same for administrators.

**Overview and documents.** The Knowledge graph card on a workspace overview says **On**, **On, updating**, **On, building**, **On, update failed**, **On, build failed**, **On, nothing published**, **Not turned on** or **Status unavailable**, from `/status`. While documents wait or a version is being built, it is read again every 30 seconds. A document that carries `graph_status` shows a badge beside its processing status in the table, the tiles and the details pane. A document without one shows nothing, and where the graph is turned off no document shows one. A badge that says queued, being read or read is refreshed every 30 seconds, for up to two hours after its last change.

### Control Center

Graph storage is a value of its own, `knowledge_graph_size`, next to the AI Search and storage account sizes. `functions_knowledge_graph_storage.py` measures it.

**Where it is kept.** In `metrics.document_metrics` of a group or public workspace record, and in `settings.metrics.document_metrics` of a user's. The refresh that computes the other storage figures writes it: **Refresh** in Control Center and the scheduled refresh. Since 1.0.447 those two cover public workspaces as well as users and groups. `metrics.knowledge_graph` holds the parts and the graph's state at that time. When the graph cannot be measured, the last figures are kept.

**What is counted.**

| Part | Counted as |
|---|---|
| Published and retained versions in `graph_elements` | The size recorded when each was published |
| A version that is being built | Its stored elements, read at the refresh |
| Cached extractions in `graph_extractions` | The sum of their `size_bytes`, which covers entities, relationships and a spreadsheet's `tables` |
| Versions, jobs, ontology and state in `graph_versions` | As stored |
| Files in the `knowledge-graph` Blob container | Snapshots and stored entity embeddings, as Blob Storage reports them |
| Share of `simplechat-graph-index` | **An estimate**: for each entity of an indexed version, its vector (dimensions x 4 bytes) and 1 KB of text and keys |

**What is not counted.**

- Cosmos DB's own index, system fields and replicas, and the overhead of Azure AI Search. Azure bills more than this figure for that reason.
- Extractions saved before 1.0.409, which carry no `size_bytes`. They are counted once their document is read again.
- Files of measurement runs, in `knowledge-graph-measure`.
- Activity log records and token usage, and cached searches.

A graph that is turned off still counts, because it stays stored. `size_bytes` in `/status` is smaller: it is the published version alone.

**Where it is shown.**

| Place | Shows |
|---|---|
| V2 users, groups and public workspaces lists | A **Graph storage** column |
| V2 details of a user, group or public workspace | On or off, published version and when, build status, graph storage and its three parts. The state is read live, the sizes come from the last refresh |
| Classic lists | Graph storage and state in the document metrics column, for a workspace that has the graph on or stores something for one |
| Group, public workspace and profile statistics, classic and V2 | A slice of the storage chart, when it is not zero |
| CSV exports of the lists and the statistics | A column or row, always |

**Who sees a group's total.** Control Center administrators, and the owner and admins of the group in its statistics. It covers the whole graph, including what was read from content they may not be able to open, such as conversations. It is shown as a byte count like the other storage figures, with no names or counts from the graph.

The activity trends export lists documents one by one and has no graph size, because a graph is not stored per document.

### Graph library: Cytoscape.js

Measured on 2026-12-21 in headless Chromium at 1200 x 800, over random labelled graphs, on one Windows machine. Pan times are the average gap between frames.

| | Cytoscape.js 3.35.1 | Sigma.js 4.1.1 with graphology |
|---|---|---|
| License | MIT | MIT |
| Bundle, minified / gzip | 453 KB / 146 KB | 474 KB / 122 KB |
| Packages added | 1 | 3 direct, 2 indirect |
| Renderer | Canvas, optional WebGL | WebGL2 only |
| Pan, 6,000 nodes, no GPU | 22 ms | 319 ms |
| Pan, 6,000 nodes, GPU | 23 ms | 17 ms |
| First draw, 6,000 nodes, no GPU | 3.8 s | 1.3 s |
| First draw, 6,000 nodes, GPU | 3.8 s | 0.4 s |
| Add 200 nodes to 6,000, no GPU | 0.5 s | 0.9 s |
| Add 200 nodes to 6,000, GPU | 0.6 s | 0.2 s |

- **Why Cytoscape.js.** It needs no WebGL, which virtual desktops and locked-down browsers often lack or emulate slowly. Its weak point, the first draw of thousands of nodes at once, is one this view avoids by loading a neighborhood at a time.
- **When to reconsider.** If the whole graph ever has to be drawn at once, Sigma.js is much faster on a machine with a GPU.
- **How to read the pan times.** Cytoscape.js moves a cached picture while panning, so its figure shows the page stays responsive rather than how fast it redraws.
- **Others.** force-graph (235 KB, 15 indirect packages) and vis-network (665 KB) were sized but not timed. `@xyflow/react`, already used for workflows, draws every node as page elements and does not suit graphs of this size.
- **Accessibility.** None of these exposes its nodes to a screen reader or the keyboard. Every action in the drawing is therefore also an ordinary control: search, the details panel's connections, and the Entities and Relationships tabs.

The library is pinned exactly, loads only when the Graph tab opens (its own 457 KB file, outside the main bundle), and has its notice in `public/licenses/knowledge-graph-notices.txt`.

### Retrieval

| Piece | Where |
|---|---|
| Graph evidence and merging | `functions_knowledge_graph_retrieval.py` |
| Graph questions | `functions_knowledge_graph_query.py` |
| Findings | `functions_knowledge_graph_findings.py` |
| Search merge and chunk reader | `functions_search.py` |
| Orchestration step `graph_query` | `functions_orchestration_registry.py`, `run_graph_query_step` in `functions_orchestration_adapters.py` |
| Agent functions | `semantic_kernel_plugins/knowledge_graph_plugin.py` |

**In every search.** The graph is not a separate mode. `hybrid_search` serves classic chat, orchestration, agents, workflows and prompt variables, so all of them get it at once:

1. AI Search runs as before.
2. The query finds up to 5 entities in the graph index of the same workspace and published version.
3. Each entity's own chunks come first, then the chunks of its relationships with other entities, heaviest first. At most 40 are read.
4. Those chunks are read from the workspace's document index with the filters of the search itself: access, chosen documents, tags and selected sources.
5. Chunks that AI Search did not return are added after its rows, into free places. When its rows fill the page, the lowest make room for at most a quarter of it. AI Search rows keep their order and score. An added row takes the score of the last AI Search row, because the two scores cannot be compared.

A row's text is always the document's own text, so citations and sources by name need no change. The limits are constants in `functions_knowledge_graph_retrieval.py`. They were set before any measurement.

A workspace without a published graph returns what it returned before, with the same cache key. With one, the graph version is part of the cache key. When a graph cannot be read, the search continues without it, the failure is logged and reported as a finding, and the result is not cached.

**Graph questions.** The planner is offered `graph_query` only while the feature is on and a workspace of the person has a published graph. That check is kept for one minute per user; each query checks its own workspaces again. The planner decides from the capability's description. There are no keywords or triggers. The step returns the same three outputs as a document search (`evidence`, `sources`, `prepared`), with the graph under `prepared.graph`. Paths follow relationships in either direction, up to 6 steps, and up to 3 paths that share no relationship are returned.

**Links to documents.** A version also links every entity to the documents that mention it, and documents to their tags and classification. Two entities of one document are therefore always two steps apart. Retrieval leaves these links out of a search, a neighborhood, a path and an untyped listing, so they do not crowd out relationships between entities. The store leaves them out in its queries (`edge_kind`), so an entity with thousands of documents is still answered in full. They are used when the question starts at a document or tag, when `relationship_type` names one, and for a path that no relationship gives; that answer carries `connected_only_through_documents`. At most 1,000 nodes are walked around an entity. When that is reached, `has_more` or `search_complete` says so. `list_entities` lists entities only, the most connected first.

**Without the entity index.** Until an administrator creates `simplechat-graph-index`, a search runs without the graph and reports `index_missing`. Graph questions still answer for exact names and aliases; a name that would need the index gives `similar_names_unavailable`. Creating the index from Admin Settings queues the published versions for indexing; when one is indexed, its workspace's cached searches are dropped, because their cache key names the same version.

**Access.** A graph question first leaves out what comes only from documents that cannot be read in the workspace now, with the same check as the read API. An entity or relationship is then returned only when a chunk it cites was read for the caller through the search filters, and a relationship only with both of its ends. References are tried until one can be read, up to 600 per workspace and query; past that the answer carries `access_check_incomplete`. `documents` on each element lists only documents that were read. A description is written from all of an element's documents, so it can reflect one the caller cannot read; this follows the read API's rule for showing an element.

## Usage instructions

The feature is off by default. Once it is on for a workspace, its graph is built in the background. Once a version is published, searches and graph questions use it.

### Turn it on (administrators)

Everything is on **Admin Settings** > **Knowledge** > **Knowledge Graph**, in both interfaces. The new interface keeps the lists under **Assigned workspaces** and **Assigned users**, and step 4 under **Building the graph**; select a group to open it. Before you start, Azure AI Search must be connected and at least one chat model available.

1. Turn on **Enable the knowledge graph**. The rest of the settings appear.
2. Choose the kinds of workspace that may use it. Group and public workspaces are on; personal workspaces are off.
    Under **What a graph includes beside documents**, switch off any source these workspaces should not use. Conversations, memories and generated files are read by the model, which uses tokens; prompts and agents are not.
3. Say who may use it:
    - **Group and public workspaces:** **Only assigned group and public workspaces** is on by default. Add the groups and public workspaces to its two lists, or turn the switch off to allow all of them. With nothing on the lists, none can use it.
    - **Personal workspaces:** once **Personal workspaces** is on, **Only assigned users** appears, on by default. Add the users to its list, or turn the switch off to allow everyone. With nobody on the list, no user can use it.
4. Choose the **Extraction Model**. The list holds the chat models you have made available, each with its score from 0 to 5 or "not measured". The highest score is suggested.
5. Save.
6. Create the search index where the other search indexes are created:
    - **New interface:** open **Admin Settings** > **Knowledge** > **Search Index** > **Azure AI Search**. Under **Search indexes**, select **Create index** beside **Knowledge graph**.
    - **Classic interface:** after the save in step 5, the message **Knowledge graph index** appears at the top of the page. Select **Create graph Index**.

    The Bicep deployment creates the index for you. If creation fails because the app's identity may not create indexes, create it from `ai_search-index-graph.json` in the Azure portal, as for the other indexes. **Search index** in the Knowledge Graph settings says when it is ready.
7. Tell the owners of those workspaces that they can turn it on. Nothing is built, and no tokens are used, until they do.

Later:

- **An update of the app needs new index fields.** They are added when the indexes are checked, as for the other indexes. If that fails, the same place names the missing fields and offers to add them.
- **Graphs were built before the index existed.** The app adds them after it creates or updates the index. For an index created outside the app, select **Index them now** in the Knowledge Graph settings. **Index all graphs again** refills an index that lost entries.
- **You remove a workspace or user from a list.** Its graph stops being used and updated at once. The stored graph and the owner's choice are kept, and both count again when you allow it again.

### Turn it on for a workspace (owners)

- **Group or public workspace:** the owner opens the workspace's **Settings** in the new interface and turns on **Build a knowledge graph**. The card appears only when an administrator allows that workspace. Admins of the workspace can see the choice but not change it.
- **Personal workspace:** open **Settings** > **Preferences** > **Memory and data** in the new interface and turn on **Build a knowledge graph for my workspace**. The control appears only when an administrator allows you to have one.

Once it is on, the switches under it choose what the graph includes beside documents. To leave out a single conversation, memory or generated file, open the workspace's **Knowledge graph**, choose **Sources** and select **Remove**. **Add back** undoes it.

Every change is recorded as **Knowledge graph setting changed** in the Control Center activity log.

**Turning it off** keeps the stored graph. Within about a minute the files no longer show a graph status. When you turn it on again, only what changed in between is read.

**When a build fails**, the workspace's **Knowledge graph** page says why. A problem that can pass, such as a busy model service, is tried again by itself for about 17 hours. For anything else, have an administrator correct what the message names, then select **Build again**.

### Use it

Nothing to choose. Ask in chat as usual: a search of a workspace with a published graph includes its evidence, once the entity index exists. Questions about how things relate, such as "How is Contoso connected to the Fabrikam contract?" or "Which systems does the finance team depend on?", can use the graph directly. Agents have the same questions as functions while the feature is on.

A saved workflow that repeats a chat plan may include `graph_query`. It only reads, and access is checked at every run.

### Working on the interface without a graph

Run the V2 dev server (`npm run dev` in `application/v2_ui`) and set this in the browser console, then reload:

```
localStorage.setItem('simplechat-dev-knowledge-graph', '320')
```

Every workspace then shows the section over that many made-up nodes. Use a larger number, such as `5000`, to try a large graph, and remove the item to go back to the read API. A production build contains neither the switch nor the data.

## Testing and validation

`test_knowledge_graph_control_center_storage.py` covers what is counted, the caching for each kind of record, a failed read, and the status in every state. `ui_tests/test_v2_knowledge_graph_document_badges.py` covers the file badges that move on by themselves and are hidden where the graph is off.

Jobs, build and publish:

- `functional_tests/test_knowledge_graph_job_queue.py`: what queues work, one worker per job, takeover, repeats, and that a graph failure never reaches a document operation.
- `functional_tests/test_knowledge_graph_tabular_build.py`: spreadsheets through the real jobs, merging with documents, limits, selectors a calculation accepts, who sees a location, and classification.
- `functional_tests/test_knowledge_graph_email_structure.py`: the Outlook properties, threads, mailboxes shared by emails and linked to people, no second model call when only the reader changed, emails without a stored file, a damaged file, and who sees what came from an email.
- `functional_tests/test_knowledge_graph_structured_files.py`: JSON, XML and YAML as tables, the chunk each value cites, prose, limits, damaged and hostile files, files without a stored original, and who sees what came from a file.
- `functional_tests/test_knowledge_graph_entity_index.py`: indexing graphs that were built without the index, repeats, a missing index, a newer version, failures, and the admin routes.
- `functional_tests/test_knowledge_graph_build_recovery.py`: which failures are tried again and when, starting again, progress while reading and building, and the status of files when a graph is turned off and on.
- `functional_tests/test_knowledge_graph_worker.py`: reading, caching, merging, failed documents, interrupted builds, deletion during a job, retention, and publishing without the index or storage.
- `functional_tests/test_knowledge_graph_media_and_schemas.py`: images, audio, video and XML schemas through the real job, cache, build and publish path, the times of recordings, schemas that refer to each other, no model call for a schema, and the reason on every file that is left out.
- `functional_tests/test_audio_transcript_times.py`: the times of an uploaded recording through both ways of transcribing, across the pieces it is sent in.

Themes:

- `functional_tests/test_knowledge_graph_themes.py`: grouping and its limits, themes that stay the same between versions, emails and records in themes, a failure while grouping, and the routes. A conversation that ties two themes together changes neither for anyone; a deleted document takes its members, counts and names out at once; a summary is withheld from anyone who cannot read all of its documents.

- `functional_tests/test_knowledge_graph_theme_summaries.py`: when a summary is written, reused, carried over and tried again; that nothing from a conversation, or from a document that is gone, is sent to the model for one; who gets it; the search; storage, tokens and activity.

Whether the themes and summaries of a real workspace are good, what they cost, and whether broad questions are answered better has not been measured. The new queries have not been run against live Azure services.

Conversations and other content:

- `functional_tests/test_knowledge_graph_content_sources.py`: every source from its record to the published version, attempts to get each one into a graph it does not belong in, an audience that shrinks after reading, the schedule, deletion, and which answers may use them.
- `functional_tests/test_knowledge_graph_conversation_viewers.py`: a member in a conversation beside one outside it, one removed after publishing, and the group's owner, over every route, the index, a document search, every graph question and the activity records. An outsider's answers are compared with those of a graph that never held the conversation.
- `functional_tests/test_knowledge_graph_source_controls.py`: the three levels of control through the real resolver and routes, who may change what, and that no control lets in what the audience cannot see.
- `functional_tests/test_knowledge_graph_removal_hooks.py`: retention and memory deletion report what they deleted.

These use in-memory Azure services and a scripted model. No image, recording, video, schema or email has gone through a deployed installation. The email tests write the properties of an Outlook message themselves; no message saved by Outlook has been read. The jobs have not been run against live Azure services or a real model.

Settings and enablement:

- `functional_tests/test_knowledge_graph_settings_resolver.py`: every combination of switches, allowlist and owner toggle for the three scope types.
- `functional_tests/test_knowledge_graph_settings_apis.py`: the group and public settings section, and the personal setting.
- `functional_tests/test_knowledge_graph_admin_settings.py`: defaults, classic and V2 parity, saving, the extraction score, sanitizing and the activity record.

- `functional_tests/test_admin_settings_diagnostics_routes.py`: creating, checking and updating the graph index through the real admin routes.
- `ui_tests/test_v2_admin_knowledge_graph.py` and `ui_tests/test_admin_knowledge_graph_classic.py`: the graph index beside the other indexes, its status line, and the user list in both admin interfaces, and what Preferences shows.

Creating the index and re-indexing have not been run against a live search service.

Known limits: Classic workspace pages have no control for the toggle.

Storage:

- `functional_tests/test_knowledge_graph_store.py`: scope keys, splitting, unfinished saves, create, publish, supersede, retention, interrupted publish, concurrent writers, neighborhood and page reads, unpublished workspaces.
- `functional_tests/test_knowledge_graph_index_schema.py`: index fields, deployer copies, container declarations.

These tests use in-memory containers and a stand-in for AI Search. The queries, batches and index have not been run against live Azure services.

Read API:

- `functional_tests/test_knowledge_graph_read_api.py`: every route's response shape, access for the three kinds of workspace, a graph that is turned off, documents that are deleted, held or no longer shared, a build in progress, arguments and failures. It also passes the real responses through the V2 client.

Retrieval:

- `functional_tests/test_knowledge_graph_retrieval.py`: merging, order and limits, unchanged results without a graph, failures as findings, cache keys, unreadable documents, and every graph question.
- `functional_tests/test_orchestration_graph_query.py`: when the step is offered, argument checks, kept results and citations, workflow planning, agent citations.
- `functional_tests/test_knowledge_graph_build_and_retrieve.py`: a graph built and published by the real job system, then read by a search and by every graph question.

Storage, AI Search and the model are stand-ins. No comparison of answers with and without a graph has been run.

Extraction and measurement:

- `functional_tests/test_knowledge_graph_extraction_shapes.py`: grouping, shapes, source references, token counts, the reply schema and the typed failures.
- `functional_tests/test_knowledge_graph_measure_run.py`: the run report, costs, failures, cancelling, baselines, access, the tabular loader and the routes.

Both stub the model. Quality and cost come only from the procedure below.

V2 user interface:

- `functional_tests/test_v2_knowledge_graph_section.py` runs the TypeScript checks in `test_v2_knowledge_graph_logic.ts` (route addresses, validators, view model, generator, badge wording), then the real server builders with the switch off and on, the library pin and notice, and that made-up data stays out of a production build.
- `ui_tests/test_v2_knowledge_graph_section.py` drives the production build for personal, group and public workspaces: opening, expanding by keyboard and by clicking the drawing, search, filters, every tab, failures with a retry, the overview, and a 5,000-node graph. It checks that the drawing has painted something, not only that nodes were counted.
- `ui_tests/test_v2_document_graph_badge.py` checks each `graph_status` in the table, the tiles and the details pane.

The browser tests run on generated data. `test_knowledge_graph_read_api.py` checks that this data has the fields of the read API's real responses, and that the interface's typed client accepts those responses. The pages have not been opened on a real graph, because nothing builds one yet.

### Measurement procedure (microsoft/simplechat#2239)

**1. Prepare.** Deploy this version. Enhanced Citations storage must be configured, and with managed identity the app must be allowed to create a Blob container. Sign in as an admin.

**2. Pick a workspace.** Use one real group workspace you belong to, with at least 30 processed documents:

- PDF, Word and PowerPoint files, some long and some short;
- at least one email, one text or Markdown file, and one audio or video transcript if you use them;
- two or three large spreadsheets or CSV files, the largest you expect people to upload.

**3. Run the baseline.** Use the strongest model you have, at the default unit size. There is no page for this, so run it from the browser's developer console on a page of the app:

```js
const root = '/api/admin/knowledge-graph/measure';
const call = async (path, method = 'GET', body) => {
    const response = await fetch(root + path, {
        method,
        headers: body ? { 'Content-Type': 'application/json' } : {},
        body: body ? JSON.stringify(body) : undefined,
    });
    return response.json();
};

(await call('/options')).models;

const baseline = await call('/runs', 'POST', {
    scope_type: 'group',
    scope_id: '<group id>',
    model_selection: { endpoint_id: '<endpoint id>', model_id: '<model id>' },
    document_limit: 30,
    pricing: { input_per_million: 0, output_per_million: 0, currency: 'USD' },
});

await call(`/runs/${baseline.run_id}`);
```

Enter the model's real prices per million tokens. Repeat the last line until `status` is no longer `running`. Read the proposed `ontology` in the report: if its types do not suit the workspace, delete the run and start again, because every later run uses it.

**4. Run the comparisons.** Pass `baseline_run_id: baseline.run_id` each time, with that model's prices:

- once for every other available model, at unit size 4;
- twice more with the baseline model, at unit sizes 1 and 8.

**5. Review a sample by hand.** Choose 8 text documents that cover the file types. Before opening any extraction, read each document and list its key entities and relationships. Then open `/runs/<run_id>/extractions/<document_id>?download=1` for each model and count:

| Measure | How to count it |
|---|---|
| Precision | Correct items ÷ items extracted |
| Recall | Items on your list that were found ÷ items on your list |
| F1 | 2 × precision × recall ÷ (precision + recall) |
| Source accuracy | Items whose cited page supports them ÷ items extracted |

Work out F1 once for entities and once for relationships. Count an entity found by several calls as one item. For a long extraction, check the first 30 entities and the first 30 relationships.

**6. Score each model.** Take the mean of its entity F1 and relationship F1 over the 8 documents, and `failed_call_rate` from its run at unit size 4.

| Score | Mean F1 | Failed calls |
|---|---|---|
| 5 | 0.80 or more | 2% or fewer |
| 4 | 0.70 or more | 10% or fewer |
| 3 | 0.60 or more | 10% or fewer |
| 2 | 0.45 or more | 10% or fewer |
| 1 | Below 0.45 | 10% or fewer |
| 0 | Any | More than 10%, or structured output rejected |

- Take one point off, down to 1, when source accuracy is below 90%: a graph that cites the wrong page cannot be checked.
- If `failures_by_code` shows `throttled`, `timed_out` or `provider_unavailable`, wait and run that model again before scoring it.
- Cost does not change the score. Report `cost_per_1000_documents` next to it, so an admin can weigh the two.

These thresholds are a starting point. If every model lands on the same score, move them before publishing the scores, and record what you used.

**7. Write it up in microsoft/simplechat#2238.**

- Score and cost per 1,000 documents for each model.
- Entities, relationships and `extraction_bytes` per document, which estimate the size of `graph_extractions` in Cosmos.
- The unit size to use: the largest whose F1 is within 0.03 of the best, since larger units cost less.
- `dataframe_bytes` and `process_memory_growth_bytes` against `file_bytes` for the large tables.
- Whether the worker app is needed from the start: compare `elapsed_ms_per_document` × the documents in your largest workspace, and the peak memory, with what the App Service plan has free.

Delete the runs when the write-up is done.
