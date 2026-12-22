# Knowledge Graph

Version: 1.0.350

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
         source_document_ids: [], source_refs: []
cluster: id, graph_key, scope_key, version, item_type,
         level, parent_cluster_id, node_count, title,
         summary, summary_generated_at          # null until a theme summary is built
```

Every node and edge carries `source_document_ids`. Readers filter on it against current document access.

**`graph_versions`**, partition key `/scope_key`. `item_type` is `workspace_state`, `version`, `job` or `ontology`.

```
workspace_state: id = scope_key, published_version, building_version, ontology_revision,
                 node_count, edge_count, size_bytes, updated_at
version:         id = graph_key, version,
                 status: "building" | "published" | "superseded" | "failed",
                 node_count, edge_count, size_bytes, excluded_document_ids: [],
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
query_nodes(graph_key, *, query=None, entity_type=None, node_kind=None, page=1, page_size=50)
get_node(graph_key, node_id)
get_neighborhood(graph_key, node_id, *, depth=1, limit=200)
query_edges(graph_key, *, relationship_type=None, page=1, page_size=50)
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
- `query_nodes` and `query_edges` return `{items, page, page_size, total}`, as the read API does. Nodes come most connected first and edges heaviest first. `get_neighborhood` returns `{nodes, edges}`.
- None of them filters on document access. The caller does, with `source_document_ids`.
- `write_graph_elements` accepts a version that is `building` or `published`, and refuses a node or edge without a `source_document_ids` list. It fills in `graph_key`, `scope_key`, `version` and `name_normalized`.
- One element must fit in a Cosmos item. `write_graph_elements` raises `KnowledgeGraphItemTooLargeError` over 1.8 MB, before it writes anything. The version build decides which `source_refs` to keep.
- `source_revision` is stored as text. `get_extraction` returns the parts joined as one object, or `None` when nothing is stored or a save did not finish.

### Read API

All under `/api/knowledge-graph/<scope_type>/<scope_id>`, with the same access rules as reading that workspace's documents. Every route returns only the published version unless stated.

| Route | Returns |
|---|---|
| `GET /status` | `{enabled, published_version, building_version, node_count, edge_count, size_bytes, updated_at}` |
| `GET /schema` | `{revision, entity_types, relationship_types, origin}` |
| `GET /nodes?query=&entity_type=&node_kind=&page=&page_size=` | `{items: [node], page, page_size, total}` |
| `GET /nodes/<node_id>/neighborhood?depth=&limit=` | `{nodes: [node], edges: [edge]}` |
| `GET /edges?relationship_type=&page=&page_size=` | `{items: [edge], page, page_size, total}` |
| `GET /versions` | `{items: [version]}` (managers only) |

Nodes and edges whose `source_document_ids` are all unreadable by the caller are left out.

### Retrieval

`hybrid_search` keeps its arguments and still returns a list of chunk rows. When a searched workspace has a published graph, every row also has:

| Field | Values |
|---|---|
| `retrieval_sources` | `["search"]`, `["graph"]` or `["search", "graph"]` |
| `graph_context` | On rows the graph points at: `{graph_version, entities: [{id, name, type}], relationships: [{source, type, target}]}`, only those that cite this chunk |

Retrieval relies on this from the version build: `source_refs[].chunk_id` is the `id` of the chunk in the workspace's AI Search index, `source_refs[].document_id` is its document, and an index entry's `node_id` is the id of a node in the same `graph_key`.

What a graph did for a search is a finding, collected with `graph_search_report()` from `functions_knowledge_graph_findings.py`:

```
{type: "knowledge_graph_search", scope_type, scope_id, graph_version,
 status: "merged" | "no_match" | "cached" | "unavailable",
 entity_count, added_chunk_count, confirmed_chunk_count,
 stage: "graph_lookup" | "graph_search" | "evidence_read", error_type}      # the last two only when unavailable
```

`run_graph_query(user_id, operation, arguments, search_scopes, *, accepts_row=None)` in `functions_knowledge_graph_query.py` answers questions of the graph itself. `operation` is `find_entities` (`query`), `neighborhood` (`entity`, `depth`, `relationship_type`), `path` (`from_entity`, `to_entity`), `list_entities` (`query`, `entity_type`) or `list_relationships` (`relationship_type`), each with `limit` and `page`. It returns `{operation, scopes, entities, relationships, paths, page, has_more, findings, evidence}`. Finding types: `no_published_graph`, `graph_unavailable`, `entity_not_found`, `similar_entity_used`, `ambiguous_entity`, `no_path_found`, `access_check_incomplete`, `evidence_limited`.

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

`functions_knowledge_graph_store.py` holds all of it.

**Containers.** `config.py` declares the three containers, and the Bicep, Terraform and Azure CLI deployers create them. An existing deployment gets them at the next start of the app: with a key through the data plane, and under managed identity through Azure Resource Manager (`functions_cosmos_container_provisioning.py`). They are created whether or not the feature is on, like every other container.

**Extractions.** `save_extraction_parts` splits the entities and relationships so that each item stays under 1.8 MB, measured as the SDK sends it. The limit of Cosmos is 2 MB. A new save of the same source revision overwrites the old parts and deletes the ones left over. Tokens are kept on the first piece of a split part, so their sum stays correct.

**Elements.** Writes go in transactional batches of at most 100 elements and 1.8 MB. Every read is a query or point read inside one `graph_key` partition. A neighborhood read runs one edge query and one node query per step and per 200 nodes, for at most 3 steps and 1,000 nodes, and follows the heaviest edges first.

**Versions.**

1. `create_version` takes the next number and records it as `building`. Two workers never get the same number.
2. `publish_version` counts and measures the stored elements, then switches `workspace_state.published_version` in one conditional write. That write is the publish. It is refused when a newer version is already published.
3. The version is then marked `published`, and earlier published ones `superseded`.
4. Versions beyond `knowledge_graph_retained_versions` (2 when unset, never less than 1, the published one included) are deleted with their index entries. Builds older than the published version are deleted too, because they can no longer publish.

Running `publish_version` again after an interruption finishes the same publish. A failed deletion is logged, does not fail the publish, and is tried again at the next one. `delete_version` on the published version unpublishes the workspace first.

**Size.** `size_bytes` is the UTF-8 size of the stored elements of the published version, read back from Cosmos. It leaves out the retained previous version, the cached extractions, Cosmos's own index and the AI Search index.

**Ontology.** `save_ontology` raises `revision` only when the types change, because extractions are cached against it.

**AI Search index.** The schema is `static/json/ai_search-index-graph.json`, with copies in `artifacts/ai_search_index/`, `deployers/terraform/artifacts/` and `deployers/azurecli/`. The admin check, fix and create index actions accept `"indexType": "graph"`. No deployer and no admin page creates or checks the index by itself, so an installation that does not use the feature has no fourth index. Vector writes go through the same write gate and embedding model check as document chunks. The index is on the list that is checked before the embedding model changes: a graph index that holds entries blocks the change, as the document indexes do.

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
3. Each entity's own chunks come first, then the chunks of its relationships, heaviest first. At most 40 are read.
4. Those chunks are read from the workspace's document index with the filters of the search itself: access, chosen documents, tags and selected sources.
5. Chunks that AI Search did not return are added after its rows, into free places. When its rows fill the page, the lowest make room for at most a quarter of it. AI Search rows keep their order and score. An added row takes the score of the last AI Search row, because the two scores cannot be compared.

A row's text is always the document's own text, so citations and sources by name need no change. The limits are constants in `functions_knowledge_graph_retrieval.py`. They were set before any measurement.

A workspace without a published graph returns what it returned before, with the same cache key. With one, the graph version is part of the cache key. When a graph cannot be read, the search continues without it, the failure is logged and reported as a finding, and the result is not cached.

**Graph questions.** The planner is offered `graph_query` only while the feature is on and a workspace of the person has a published graph. That check is kept for one minute per user; each query checks its own workspaces again. The planner decides from the capability's description. There are no keywords or triggers. The step returns the same three outputs as a document search (`evidence`, `sources`, `prepared`), with the graph under `prepared.graph`. Paths follow relationships in either direction, up to 6 steps, and up to 3 paths that share no relationship are returned.

**Access.** An entity or relationship is returned only when a chunk it cites was read for the caller through the search filters, and a relationship only with both of its ends. References are tried until one can be read, up to 600 per workspace and query; past that the answer carries `access_check_incomplete`. `documents` on each element lists only documents that were read. A description is written from all of an element's documents, so it can reflect one the caller cannot read; this follows the read API's rule for showing an element.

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

### Use it

Nothing to choose. Ask in chat as usual: a search of a workspace with a published graph includes its evidence. Questions about how things relate, such as "How is Contoso connected to the Fabrikam contract?" or "Which systems does the finance team depend on?", can use the graph directly. Agents have the same questions as functions while the feature is on.

A saved workflow that repeats a chat plan may include `graph_query`. It only reads, and access is checked at every run.

## Testing and validation

Retrieval:

- `functional_tests/test_knowledge_graph_retrieval.py`: merging, order and limits, unchanged results without a graph, failures as findings, cache keys, unreadable documents, and every graph question.
- `functional_tests/test_orchestration_graph_query.py`: when the step is offered, argument checks, kept results and citations, workflow planning, agent citations.

Not run: AI Search and Cosmos DB themselves, and any comparison of answers with and without a graph.

Storage:

- `functional_tests/test_knowledge_graph_store.py`: scope keys, splitting, unfinished saves, create, publish, supersede, retention, interrupted publish, concurrent writers, neighborhood and page reads, unpublished workspaces.
- `functional_tests/test_knowledge_graph_index_schema.py`: index fields, deployer copies, container declarations.

These tests use in-memory containers and a stand-in for AI Search. The queries, batches and index have not been run against live Azure services.

Settings and enablement:

- `functional_tests/test_knowledge_graph_settings_resolver.py`: every combination of switches, allowlist and owner toggle for the three scope types.
- `functional_tests/test_knowledge_graph_settings_apis.py`: the group and public settings section, and the personal setting.
- `functional_tests/test_knowledge_graph_admin_settings.py`: defaults, classic and V2 parity, saving, the extraction score, sanitizing and the activity record.

Known limits: `include_conversations` is accepted and stored by the API but has no control yet, because conversations are not part of a graph until microsoft/simplechat#2245. Classic workspace pages have no control for the toggle.

The other pieces are completed by the pull requests that build them.
