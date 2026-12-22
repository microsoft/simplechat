# Knowledge Graph

Version: 1.0.352 (storage, settings and read API; no graph is built yet)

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
| `knowledge_graph_extraction_model` | str | `''` | Deployment name of the chosen model, stored with the selection. While AI Connections are off, the selection is empty and this alone names the model |
| `knowledge_graph_extraction_model_selection` | object | `{'endpoint_id': '', 'model_id': '', 'provider': ''}` | Same shape and resolver as `metadata_extraction_model_selection` |
| `knowledge_graph_retained_versions` | int | `2` | Published versions kept per workspace, 1 to 10 |

Workspace level:

- Group and public workspace records carry `knowledge_graph: {"enabled": bool, "include_conversations": bool}`, both `False` by default, edited through a `knowledge_graph` section of the workspace settings APIs: `PATCH /api/groups/<id>/settings/knowledge-graph` and `PATCH /api/public-workspaces/<id>/settings/knowledge-graph`, body `{revision, enabled?, include_conversations?}`, for the owner only (operation `edit_knowledge_graph`).
- User settings carry `knowledge_graph_enabled: bool` for the personal workspace, set through `/api/user/settings`.

One resolver answers every "is it on" question: `is_knowledge_graph_enabled_for_scope(scope_type, scope_id, settings=None)` in `functions_knowledge_graph_settings.py`. No other module reads the keys above to decide enablement. A failed read of the workspace record is raised, not returned as "off".

The same module also offers:

- `is_knowledge_graph_allowed_for_scope(scope_type, scope_id, settings=None)`: the administrator's part alone, without the owner's toggle. It decides whether the toggle is offered.
- `get_knowledge_graph_extraction_model_selection(settings=None)`: the `model_selection` to pass to the extraction functions. While AI Connections are off, `model_id` is the classic deployment name.

Model catalog: each catalog model gains `graph_extraction_score`, an integer 0 to 5 or `None` when unmeasured. In a catalog record the key is `graphExtractionScore`, and `resolve_model_graph_extraction_score(model)` in `functions_model_capabilities.py` is the only reader. No record has one yet, so every model is unmeasured; adding values also needs the key in the catalog schema.

### Cosmos containers

All three are shared across scope types.

**`graph_extractions`**, partition key `/source_id`. Cached model output per source revision.

```
id: "{source_id}:{source_revision}:{part}"
source_type: "document" | "conversation"
source_id, source_revision, scope_key
part, part_count                      # a large source is stored as several items
save_id                               # same on every part of one save; tells a finished save from a mixed one
extraction_model, ontology_revision
entities: [{local_id, name, type, description, source_refs: [{chunk_id, page_number}]}]
relationships: [{source_local_id, target_local_id, type, description, weight, source_refs}]
token_usage: {prompt_tokens, completion_tokens}
created_at
```

**`graph_elements`**, partition key `/graph_key`. One version of one workspace's merged graph. `item_type` is `node`, `edge` or `cluster`.

```
node:    id, graph_key, scope_key, version, item_type,
         node_kind: "entity" | "document" | "tag" | "classification" | "table" | "column" | "conversation",
         entity_type, name, name_normalized, description, aliases: [],
         degree, cluster_ids: [],
         source_document_ids: [], source_refs: [{document_id, chunk_id, page_number}],
         attributes: {}
edge:    id, graph_key, scope_key, version, item_type,
         source_node_id, target_node_id, relationship_type, description, weight,
         source_node_name, source_entity_type,         # the two ends as their nodes store them,
         target_node_name, target_entity_type,         # "" for the type of an end that has none
         source_node_name_normalized, target_node_name_normalized,
         source_document_ids: [], source_refs: []
cluster: id, graph_key, scope_key, version, item_type,
         level, parent_cluster_id, node_count, title,
         summary, summary_generated_at          # null until a theme summary is built
```

Every node and edge carries `source_document_ids`, with at least one document. Readers filter on it against current document access. The version build must:

- write the end names and types on every edge, from the nodes it writes;
- give an edge only source documents that both of its ends also list. An edge is shown to everyone who can read one of its documents, and it carries the names of its ends.

**`graph_versions`**, partition key `/scope_key`. `item_type` is `workspace_state`, `version`, `job` or `ontology`.

```
workspace_state: id = scope_key, published_version, building_version, ontology_revision,
                 build: {total_documents, completed_documents, failed_documents} | null,
                 node_count, edge_count, size_bytes, updated_at
version:         id = graph_key, version,
                 status: "building" | "published" | "superseded" | "failed",
                 node_count, edge_count, size_bytes, excluded_document_ids: [],
                 document_ids: [],             # every document its nodes and edges come from
                 started_at, published_at
job:             id, job_type: "extract_source" | "build_version",
                 status: "queued" | "running" | "succeeded" | "failed",
                 source_type, source_id, source_revision, version,
                 attempts, lease_owner, lease_expires_at, error, created_at, updated_at
ontology:        id = "{scope_key}:ontology", revision,
                 entity_types: [{name, description}],
                 relationship_types: [{name, description}],
                 origin: "proposed" | "edited"
```

`build` is the progress of `building_version`. The job system writes it; publishing or deleting that version clears it.

### Azure AI Search

One index, `simplechat-graph-index`: `id`, `node_id`, `scope_key`, `graph_version`, `name`, `entity_type`, `description`, `embedding`, `embedding_profile_id`. The last one records which embedding model made the vector, as in the document indexes. Queries always filter on `scope_key` and `graph_version`.

### Document record fields

| Field | Values |
|---|---|
| `graph_status` | `not_included`, `queued`, `extracting`, `extracted`, `in_graph`, `failed` |
| `graph_version` | The published version the document is in, or `None` |
| `graph_error` | Short safe message when `failed` |
| `graph_updated_at` | ISO timestamp |

### Store interface

`functions_knowledge_graph_store.py` is the only module that touches the three containers and the index. Other modules call it. Names other pieces may rely on:

```
build_knowledge_graph_scope_key(scope_type, scope_id)
get_workspace_graph_state(scope_key)
get_published_graph_key(scope_key)            # None when nothing is published
save_extraction_parts(source_type, source_id, source_revision, scope_key, parts)
get_extraction(source_id, source_revision)
write_graph_elements(graph_key, items)
get_denied_document_ids(graph_key, readable_document_ids)     # what the reads below take
query_nodes(graph_key, *, query=None, entity_type=None, node_kind=None, sort="name", page=1, page_size=50,
            denied_document_ids=None)
get_node(graph_key, node_id, *, denied_document_ids=None)
get_neighborhood(graph_key, node_id, *, depth=1, limit=200, denied_document_ids=None)
query_edges(graph_key, *, query=None, relationship_type=None, node_id=None, page=1, page_size=50,
            denied_document_ids=None)
count_elements(graph_key, item_type, *, type_name=None, denied_document_ids=None)
get_ontology(scope_key) / save_ontology(scope_key, ontology)
create_version(scope_key) / delete_version(graph_key)
publish_version(scope_key, version, *, excluded_document_ids=None)
list_versions(scope_key)
measure_graph_size_bytes(scope_key)           # stored elements of the published version
index_graph_entities(graph_key, documents)    # [{node_id, name, entity_type, description, embedding}]
search_graph_entities(graph_key, *, search_text=None, vector=None, top=20)
delete_graph_index_entries(graph_key)         # delete_version calls it
```

Rules callers can rely on:

- `query_nodes`, `query_edges`, `get_node`, `get_neighborhood` and `search_graph_entities` accept `None` as the graph key, which is what `get_published_graph_key` returns for an unpublished workspace, and then return nothing.
- `query_nodes` and `query_edges` return `{items, page, page_size, total}`, as the read API does. Nodes come by name, or most connected first with `sort="degree"`. Edges come heaviest first.
- `get_neighborhood` returns `{center_node_id, nodes, edges, truncated}`, the center first. `center_node_id` is `None` when the node is not found. Its `depth` is at most 3 and its `limit` at most 1,000; the read API allows less.
- With `denied_document_ids`, a read leaves out the nodes and edges that come only from those documents, and `total` counts what is left. Without it nothing is filtered. `search_graph_entities` never filters: check its results with `get_node`.
- `get_denied_document_ids` takes the documents the caller can read and returns the version's other documents. It raises when the version does not list its documents, so a missing list never opens anything.
- `write_graph_elements` accepts a version that is `building` or `published`. It fills in `graph_key`, `scope_key`, `version` and the normalized names. It refuses a node or edge without source documents, a node without a name or a known `node_kind`, and an edge without its type, its ends and their names.
- One element must fit in a Cosmos item. `write_graph_elements` raises `KnowledgeGraphItemTooLargeError` over 1.8 MB, before it writes anything. The version build decides which `source_refs` to keep.
- `source_revision` is stored as text. `get_extraction` returns the parts joined as one object, or `None` when nothing is stored or a save did not finish.

### Read API

All under `/api/knowledge-graph/<scope_type>/<scope_id>`, with the same access rules as reading that workspace's documents. Every route returns only the published version unless stated.

| Route | Returns |
|---|---|
| `GET /status` | `{enabled, published_version, building_version, node_count, edge_count, size_bytes, updated_at, build}` |
| `GET /schema` | `{revision, entity_types, relationship_types, origin}` |
| `GET /nodes?query=&entity_type=&node_kind=&sort=&page=&page_size=` | `{items: [node], page, page_size, total}` |
| `GET /nodes/<node_id>` | `{node, source_documents: [{id, file_name, title}]}` |
| `GET /nodes/<node_id>/neighborhood?depth=&limit=` | `{center_node_id, nodes: [node], edges: [edge], truncated}` |
| `GET /edges?query=&relationship_type=&node_id=&page=&page_size=` | `{items: [edge with end labels], page, page_size, total}` |
| `GET /versions` | `{items: [version]}` (the workspace's owner and admins only) |

Rules for every route:

- **Access.** A personal workspace is its user's alone, a group needs membership, and a public workspace is open to every signed-in user. Otherwise the answer is 401, 403 or 404, as for that workspace's documents.
- **Turned off.** Every route except `/status` answers 403 when the graph is not on for the workspace.
- **Nothing published.** Lists are empty and a node is a 404.
- **Documents.** Nodes and edges whose `source_document_ids` are all unreadable by the caller are left out, from totals and counts too. `source_document_ids` and `source_refs` name only readable documents.
- **Arguments.** A malformed argument is a 400. A number over its maximum is cut back to it.

Details the user interface relies on:

- **`/status` always answers a caller who may read the workspace.** When the graph is not turned on for the workspace it returns 200 with `enabled: false`, zero counts and `null` for the versions, `updated_at` and `build`. It is not a 403 or a 404.
- **`build`** is `null` when nothing is building. Otherwise it is `{total_documents, completed_documents, failed_documents}` for `building_version`, so every member can see progress, not only managers.
- **`sort`** on `/nodes` is `name` (default) or `degree` (highest first). The graph view opens on the most connected node.
- **`/nodes/<node_id>`** lists only the source documents the caller can read. `title` may be an empty string.
- **`/neighborhood`** includes the center node in `nodes`, and every edge's two ends are in `nodes`. `truncated` is true when `limit` left connected nodes out; the most connected nodes are kept.
- **Edges in `/edges`** carry four more fields than a stored edge: `source_node_name`, `source_entity_type`, `target_node_name` and `target_entity_type`. `query` matches either end's name; `node_id` keeps the edges that touch that node.
- **Types in `/schema`** carry an optional `count`: the nodes of that entity type, or the edges of that relationship type, in the published version.
- **`page_size`** is at most 200 and `limit` at most 500. `depth` is 1 or 2.

### Activity types

`knowledge_graph_extraction`, `knowledge_graph_version_build`, `knowledge_graph_version_publish`, `knowledge_graph_settings_change`. Model calls also log token usage.

### Extraction interface

`functions_knowledge_graph_extraction.py` holds the model step as functions with no storage of their own:

```
propose_ontology(sample_texts, *, model_selection)            -> ontology
extract_from_text_units(text_units, ontology, *, model_selection)
    -> {entities, relationships, token_usage}                 # shapes as in graph_extractions
```

A text unit is `{chunk_id, page_number, text}`.

## Technical specifications

Pieces not listed here are completed by the pull requests that build them.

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

**AI Search index.** The schema is `static/json/ai_search-index-graph.json`, with copies in `artifacts/ai_search_index/`, `deployers/terraform/artifacts/` and `deployers/azurecli/`. The admin check, fix and create index actions accept `"indexType": "graph"`. No deployer and no admin page creates or checks the index by itself, so an installation that does not use the feature has no fourth index. Vector writes go through the same write gate and embedding model check as document chunks. The index is on the list that is checked before the embedding model changes: a graph index that holds entries blocks the change, as the document indexes do.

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

### Settings and enablement

| Piece | Where |
|---|---|
| Defaults and allowlist normalizers | `functions_settings.py` |
| Resolver, extraction model selection, classic form parsing | `functions_knowledge_graph_settings.py` |
| Classic admin pane | `templates/admin/_panes/knowledge-graph.html`, `admin_settings.js`, `admin_model_endpoints.js`, `route_frontend_admin_settings.py` |
| V2 admin section `knowledge-graph-section` | `admin_settings_nav.py`, `admin_settings_fields.py`, `ModelPicker.tsx` |
| Workspace toggle | `functions_group_settings.py`, `functions_public_settings.py` and their policy modules, `WorkspaceSettingsSection.tsx` |
| Personal toggle | `route_backend_users.py`, `PreferencesTab.tsx` |
| Activity | `log_knowledge_graph_settings_change` in `functions_activity_logging.py` |

- The owner's stored choice is kept while administrators disallow a workspace. It has no effect until they allow it again.
- The V2 bootstrap sends `features.enable_knowledge_graph_personal` as true only when the master switch and the personal switch are both on.
- The extraction score is left out of a model profile's revision, so a new measurement does not invalidate saved orchestration plans.
- Removing or disabling the chosen model on a connection clears the choice, as it does for the metadata extraction model.

The other pieces are completed by the pull requests that build them.

## Usage instructions

The feature is off by default. The settings below can be saved now; no graph is built until the pieces that build one ship.

### Turn it on (administrators)

1. Open **Admin Settings** > **Knowledge** > **Knowledge Graph** and turn on **Enable the knowledge graph**.
2. Choose the kinds of workspace that may use it. Group and public workspaces are on; personal workspaces are off.
3. Assign the group and public workspaces that may use it. **Only assigned group and public workspaces** is on by default, so with nothing assigned no group or public workspace can turn it on. Turn that switch off to allow all of them.
4. Choose the **Extraction Model**. The list holds the chat models you have made available, each with its score from 0 to 5 or "not measured". The highest score is suggested.
5. Save.

### Turn it on for a workspace (owners)

- **Group or public workspace:** the owner opens the workspace's **Settings** in the new interface and turns on **Build a knowledge graph**. The card appears only when an administrator allows that workspace. Admins of the workspace can see the choice but not change it.
- **Personal workspace:** open **Settings** > **Preferences** > **Memory and data** in the new interface and turn on **Build a knowledge graph for my workspace**. The control appears only when an administrator allows personal workspaces.

Every change is recorded as **Knowledge graph setting changed** in the Control Center activity log.

## Testing and validation

Storage:

- `functional_tests/test_knowledge_graph_store.py`: scope keys, splitting, unfinished saves, create, publish, supersede, retention, interrupted publish, concurrent writers, neighborhood and page reads, unpublished workspaces.
- `functional_tests/test_knowledge_graph_index_schema.py`: index fields, deployer copies, container declarations.

Read API:

- `functional_tests/test_knowledge_graph_read_api.py`: every route's response shape, access for the three kinds of workspace, a graph that is turned off, documents that are deleted, held or no longer shared, a build in progress, arguments and failures.

These tests use in-memory containers and a stand-in for AI Search. The queries, batches and index have not been run against live Azure services.

Settings and enablement:

- `functional_tests/test_knowledge_graph_settings_resolver.py`: every combination of switches, allowlist and owner toggle for the three scope types.
- `functional_tests/test_knowledge_graph_settings_apis.py`: the group and public settings section, and the personal setting.
- `functional_tests/test_knowledge_graph_admin_settings.py`: defaults, classic and V2 parity, saving, the extraction score, sanitizing and the activity record.

Known limits: `include_conversations` is accepted and stored by the API but has no control yet, because conversations are not part of a graph until microsoft/simplechat#2245. Classic workspace pages have no control for the toggle.

The other pieces are completed by the pull requests that build them.
