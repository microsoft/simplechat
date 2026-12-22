# Knowledge Graph

Version: 1.0.334 (contract only; no behaviour shipped yet)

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
query_nodes(graph_key, *, query=None, entity_type=None, node_kind=None, page=1, page_size=50)
get_node(graph_key, node_id)
get_neighborhood(graph_key, node_id, *, depth=1, limit=200)
query_edges(graph_key, *, relationship_type=None, page=1, page_size=50)
get_ontology(scope_key) / save_ontology(scope_key, ontology)
create_version(scope_key) / publish_version(scope_key, version) / delete_version(graph_key)
list_versions(scope_key)
measure_graph_size_bytes(scope_key)
```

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

### Activity types

`knowledge_graph_extraction`, `knowledge_graph_version_build`, `knowledge_graph_version_publish`, `knowledge_graph_settings_change`. Model calls also log token usage.

### Tabular sources (#2244)

Design and evidence: [KNOWLEDGE_GRAPH_TABULAR.md](KNOWLEDGE_GRAPH_TABULAR.md). The owner accepted the main decisions of that design on 2026-12-21. The profile functions exist from 1.0.345 and nothing calls them yet; the rest is not built. It adds to the shapes above and changes none of them.

A tabular document (CSV, XLSX, XLS, XLSM) joins the graph only when its original file is stored (`source_file_available` on the document). Otherwise its `graph_status` is `not_included`. Text extraction skips tabular documents in both cases: their chunks are a schema summary or raw rows, not prose.

Additions to existing shapes:

- **`edge`** gains `attributes: {}`, as nodes have.
- **`graph_extractions` entities** gain `aliases: []` and `attributes: {}`; **relationships** gain `attributes: {}`.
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

**Access.** A merged entity can come from documents that different people may open. Readers drop every locator, `source_refs` item and `joins_with` edge whose document the caller cannot read, even when the node itself stays visible.

Reserved `attributes` keys:

```
table node:   sheet, table_name, cell_range, header_row, row_count, column_count,
              row_represents, classified: bool, not_classified_reason, selector
column node:  table_node_id, position, role, entity_type, identifies, describes,
              value_delimiter, filled_count, distinct_count, distinct_count_estimated: bool,
              values_enumerated: bool
entity node:  tabular_locations: [locator], tabular_location_count,
              possible_same_as: [node_id]
entity edge:  row_count
```

`role` is `entity`, `identifier`, `alias`, `attribute`, `measure`, `time`, `text` or `none`.

`weight` stays an integer from 1 to 10. An edge read from rows uses `min(10, number of digits in row_count)`.

Reserved `relationship_type` values, written by the tabular path and not by the model. Relationship types between entities come from the ontology, as for documents.

| Type | From, to | `attributes` |
|---|---|---|
| `has_table` | document, table | |
| `has_column` | table, column | |
| `has_value` | column, entity | `row_count` |
| `relates_to` | column, column in one table | `relationship_type`, `pair_count`, `pairs_enumerated: bool` |
| `joins_with` | column, column in different tables | `source_distinct`, `target_distinct`, `overlap_count`, `source_unique: bool`, `target_unique: bool` |

`graph_extractions` items for a tabular source also carry `tables`, which the store splits across parts like `entities`:

```
tables: [{table_key, table_name, sheet, cell_range, header_row, row_count, row_represents, selector,
          columns: [{name, role, entity_type, identifies, describes, value_delimiter,
                     filled_count, distinct_count, distinct_count_estimated,
                     values_enumerated, value_index_blob}],
          relationships: [{source_column, target_column, relationship_type,
                           pair_count, pairs_enumerated}],
          classified, not_classified_reason}]
```

Settings, global, in `functions_settings.py` defaults:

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
                           settings=None, identity_context=None)
        -> {tables: [{table_key, row_represents, columns, relationships}], token_usage}

functions_knowledge_graph_tabular.py                 # no storage of its own
    KnowledgeGraphTabularSource(document_id, file_name, path)   # context manager, local file
    list_tabular_tables(source)
    profile_tabular_table(source, table, *, limits=None, cancel_requested=None)
    build_tabular_extraction(source, tables, classification, *, limits)
        -> {entities, relationships, tables}          # shapes as in graph_extractions
```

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

## Usage instructions

To be completed when the feature can be enabled.

## Testing and validation

To be completed by the pull requests that build each piece.
