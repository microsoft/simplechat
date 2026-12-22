# Knowledge Graph

Version: 1.0.334 (contract); 1.0.342 (V2 interface, hidden until `enable_knowledge_graph` is on)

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
| `knowledge_graph_extraction_model_selection` | object | `{'endpoint_id': '', 'model_id': '', 'provider': ''}` | Same shape and resolver as `metadata_extraction_model_selection` |
| `knowledge_graph_retained_versions` | int | `2` | Published versions kept per workspace |

Workspace level:

- Group and public workspace records carry `knowledge_graph: {"enabled": bool, "include_conversations": bool}`, both `False` by default, edited through a `knowledge_graph` section of the workspace settings APIs.
- User settings carry `knowledge_graph_enabled: bool` for the personal workspace.

One resolver answers every "is it on" question: `is_knowledge_graph_enabled_for_scope(scope_type, scope_id, settings=None)` in `functions_knowledge_graph_settings.py`. No other module reads the keys above to decide enablement.

Model catalog: each catalog model gains `graph_extraction_score`, an integer 0 to 5 or `None` when unmeasured.

### Cosmos containers

All three are shared across scope types.

**`graph_extractions`**, partition key `/source_id`. Cached model output per source revision.

```
id: "{source_id}:{source_revision}:{part}"
source_type: "document" | "conversation"
source_id, source_revision, scope_key
part, part_count                      # a large source is stored as several items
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

One index, `simplechat-graph-index`: `id`, `node_id`, `scope_key`, `graph_version`, `name`, `entity_type`, `description`, `embedding`. Queries always filter on `scope_key` and `graph_version`.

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
query_nodes(graph_key, *, query=None, entity_type=None, node_kind=None, sort="name", page=1, page_size=50)
get_node(graph_key, node_id)
get_neighborhood(graph_key, node_id, *, depth=1, limit=200)
query_edges(graph_key, *, query=None, relationship_type=None, node_id=None, page=1, page_size=50)
get_ontology(scope_key) / save_ontology(scope_key, ontology)
create_version(scope_key) / publish_version(scope_key, version) / delete_version(graph_key)
list_versions(scope_key)
measure_graph_size_bytes(scope_key)
```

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

Nodes and edges whose `source_document_ids` are all unreadable by the caller are left out.

Details the user interface relies on:

- **`/status` always answers a caller who may read the workspace.** When the graph is not turned on for the workspace it returns 200 with `enabled: false`, zero counts and `null` for the versions, `updated_at` and `build`. It is not a 403 or a 404.
- **`build`** is `null` when nothing is building. Otherwise it is `{total_documents, completed_documents, failed_documents}` for `building_version`, so every member can see progress, not only managers.
- **`sort`** on `/nodes` is `name` (default) or `degree` (highest first). The graph view opens on the most connected node.
- **`/nodes/<node_id>`** lists only the source documents the caller can read. `title` may be an empty string.
- **`/neighborhood`** includes the center node in `nodes`, and every edge's two ends are in `nodes`. `truncated` is true when `limit` left connected nodes out; the most connected nodes are kept.
- **Edges in `/edges`** carry four more fields than a stored edge: `source_node_name`, `source_entity_type`, `target_node_name` and `target_entity_type`. `query` matches either end's name; `node_id` keeps the edges that touch that node.
- **Types in `/schema`** may carry an optional `count`: the nodes of that entity type, or the edges of that relationship type, in the published version.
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

To be completed by the pull requests that build each piece.

### V2 user interface (1.0.342)

The first slice of #2242. It is built against the read API above and shows nothing until an administrator turns the feature on.

**Where the section comes from.** The server reports a `graph` section, in the `knowledge` group, for personal (`functions_workspace_sections.py`), group and public (`functions_workspace_context.py`) workspaces only while `enable_knowledge_graph` is on. When it isn't reported, the interface shows no trace of it: no navigation entry, no locked card on the overview. This is the one section handled that way (`hideWhenUnreported`), because every other section is always reported with a reason. When the settings resolver ships, `knowledge_graph_section_reported` is the one function to point at it. In a group or public workspace the section opens to everyone who can view the workspace, including a signed-in reader of a public workspace who is not a member.

**What it shows.**

| Tab | Content |
|---|---|
| Graph | One neighborhood at a time, opening on the most connected node. Click a node to select it and load its connections. Search, a type filter for the search, and a toggle for each type shown. |
| Schema | Entity types and relationship types with their descriptions and counts. Read-only for now. |
| Entities | Every entity, with search, a type filter, paging and **Show in graph**. |
| Relationships | Every relationship as a sentence, with search, a type filter and paging. |
| Versions | The version in use, build progress, and for the owner and admins the version history. |

The details panel gives the selected node's description, type, other names, source files and connections. Source files link to the document in group and public workspaces; a personal document has no address of its own, so it is named without a link.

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

**Overview and documents.** The Knowledge graph card on a workspace overview says **On**, **On, updating**, **On, building**, **Not turned on** or **Status unavailable**, from `/status`. A document that carries `graph_status` shows a badge beside its processing status in the table, the tiles and the details pane. A document without one shows nothing.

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

## Usage instructions

To be completed when the feature can be enabled.

### Working on the interface without a graph

Run the V2 dev server (`npm run dev` in `application/v2_ui`) and set this in the browser console, then reload:

```
localStorage.setItem('simplechat-dev-knowledge-graph', '320')
```

Every workspace then shows the section over that many made-up nodes. Use a larger number, such as `5000`, to try a large graph, and remove the item to go back to the read API. A production build contains neither the switch nor the data.

## Testing and validation

To be completed by the pull requests that build each piece.

### V2 user interface

- `functional_tests/test_v2_knowledge_graph_section.py` runs the TypeScript checks in `test_v2_knowledge_graph_logic.ts` (route addresses, validators, view model, generator, badge wording), then the real server builders with the switch off and on, the library pin and notice, and that made-up data stays out of a production build.
- `ui_tests/test_v2_knowledge_graph_section.py` drives the production build for personal, group and public workspaces: opening, expanding by keyboard and by clicking the drawing, search, filters, every tab, failures with a retry, the overview, and a 5,000-node graph. It checks that the drawing has painted something, not only that nodes were counted.
- `ui_tests/test_v2_document_graph_badge.py` checks each `graph_status` in the table, the tiles and the details pane.

The read API does not exist yet, so the interface has been run only against generated data that follows the contract, never against a real graph.
