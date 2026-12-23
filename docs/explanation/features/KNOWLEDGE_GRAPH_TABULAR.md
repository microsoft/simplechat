# Knowledge Graph: Tabular Files

Version: 1.0.394 (design, and build steps 1 to 4 with the settings; see [What was built](#what-was-built))

Tracking issue: microsoft/simplechat#2244, part of microsoft/simplechat#2238. Shared contract: [KNOWLEDGE_GRAPH.md](KNOWLEDGE_GRAPH.md).

## Overview

This document is the investigation half of #2244: how CSV, XLSX, XLS and XLSM files enter the workspace knowledge graph, and how the graph then makes tabular answers better. It reports what the code offers today, what local experiments showed, the recommended design, the decisions, a build plan and what has to be measured through the deployed application.

Dependencies: the foundation in #2240 (store, jobs, extraction interface), the existing tabular readers, Azure Blob Storage (enhanced citations), the admin-selected graph extraction model.

### The design in one page

1. A tabular file is read in two streamed passes by a durable graph job. Nothing is loaded as a whole DataFrame.
2. **Pass 1, profile.** Every table of the file is read once, row by row. For each column the job keeps counts, a bounded set of distinct values and a few samples. No model call.
3. **Classification.** The model receives the profile (not the rows) and returns typed output: one role per column, what one row represents, and which columns relate to which. The server checks the answer against the table and returns closed-code findings for one correction round. There are no word lists and no name matching.
4. **Pass 2, values and relationships.** For columns classified as entities, distinct values become entity nodes when the column is within its limit. Relationships the model declared between two columns become edges, one per distinct pair of values with its row count, again within a limit. A column or relationship over its limit is recorded at schema level only, with its counts, and says so.
5. **Structure.** The file is the existing `document` node. Each table and each column is a node. Every entity records a tabular locator: document, sheet, table, column, the value as written in the file, and its key column and key value.
6. **Merge.** Tabular entities are written in the same extraction shape as document entities, so the version build merges them with the same code. Alias columns and identifier columns supply aliases.
7. **Use.** When a question matches an entity, graph results carry its tabular locators. They hold a selector in the form a `tabular_analyze` dataset takes, so the planner can point the calculation at the right file, sheet and column, and filter on the value exactly as the file spells it.
8. Tabular files join the graph only when the original file is stored (enhanced citations on).

## Findings

### 1. What exists to build on

There are two separate tabular stacks in the application. This matters more than anything else in this section, because the #2244 proposal names the first and the design should use the second.

**The chat plugin stack (pandas).** `semantic_kernel_plugins/tabular_processing_plugin.py`.

- Loader: `_read_tabular_blob_to_dataframe` (`tabular_processing_plugin.py:3583`). It downloads the whole blob into memory and caches the bytes (`:518-540`), reads CSV fully with `dtype=str` (`:3646`), or builds a Python list of every Excel row and then a DataFrame (`:3649-3671`). It caches the DataFrame and returns a copy (`:3688-3693`). There is no row limit.
- `get_distinct_values` (`:4915`) returns `{filename, selected_sheet, column, filter_applied, normalize_match, distinct_count, returned_values, values, values_limited}` (`:5061-5072`), 100 values by default. It reads the whole table first.
- Group-by, count, filter and search functions follow the same pattern: whole table in memory, then pandas.
- The only automatic relationship detection in the codebase is here: `_build_workbook_relationship_metadata` (`:3137`). It works inside one workbook only, on the first 500 distinct values per column (`RELATIONSHIP_VALUE_SAMPLE_LIMIT`, `:170`), and decides which columns are "entity-like" from a fixed list of 20 English words (`RELATIONSHIP_COLUMN_HINT_TOKENS`, `:147-168`; used at `:3032-3034`). Sheet roles come from row-count thresholds and sheet-name words (`:3082-3135`). On the manifest path it runs on preview rows only and labels its output "bounded table previews, not full-data validation" (`:3350-3359`). This is the kind of heuristic the project rules exclude, so the graph must not reuse it.

**The orchestration stack (streamed records).** `functions_tabular_merge.py`, used by `tabular_inspect`, `tabular_merge` and `tabular_analyze`.

- `read_tabular_source_records` (`functions_tabular_merge.py:808`) yields `(columns, rows, sheet)` where rows is a generator of `(row_number, {column: value})`. It supports `sheet`, `header_row`, `cell_range` and `table_id` selectors, typed errors (`TabularMergeError` with closed codes) and cancellation. For workbooks it opens the file with openpyxl in read-only mode, a second time when formula values are required (`:2641-2650`); it does not use `ExcelWorkbookReader`. The two readers name tables differently, which section 5 deals with.
- `prepare_tabular_source_context` (`:1061`) already builds a profile of one fully read table: per-column value kinds and how the column reads (`_column_values`, `:898`), distinct text values up to 50 per column, and key profiles with `distinct_count`, `multiplicity_counts` and `null_count` for named column sets (`:1247-1257`). It is capped at 96 KB of output (`:890`).
- `TabularMergeLimits` (`:176-189`): 250,000 rows, 100 MB per source, 256 columns, 100 sheets. A calculation uses the administrator's merge row limit (`functions_orchestration_merge.py:139-157`).
- `functions_tabular_relational.py` does not discover relationships. It evaluates a program in which every join is declared: `on` pairs, `how`, a stated `cardinality` and a `normalization` (`:255-274`). The issue text "reusing the cross-table relationship logic" therefore has less to reuse than expected: the evaluator can verify a declared join, but nothing proposes one. The graph has to supply that.

**By file type and enhanced-citations setting.**

| | Enhanced citations on | Enhanced citations off |
|---|---|---|
| Stored file | Original in Blob; document gets `blob_container`, `blob_path`, `source_file_available`, `enhanced_citations` (`functions_documents.py:7832-7836`) | No file stored |
| Indexed content | One schema-summary chunk (`:10473-10536`) | Every row, as text chunks of about 800 characters with the header repeated (`process_single_tabular_sheet`, `:10273`) |
| Tabular tools | Work | Cannot open the file |
| Excel inventory (XLSX, XLSM, XLS; not CSV) | Comments, objects, tables, defined names, hyperlinks, validations, image analyses, in private artifact storage; reference in `excel_native_inventory` on the document (`functions_excel_inventory.py:26-34`, `:168`) | Same, when the storage client is configured (`functions_documents.py:10406-10414`) |

- The schema summary (`_build_tabular_schema_summary`, `functions_documents.py:10215`) is text, not data. It shows at most 8 sheets, 20 tables, 12 columns per table and 3 preview rows, with cells cut at 60 characters (`:10107-10110`, `:10239`). It is not saved on the document record; only the chunk holds it.
- The Excel manifest (`ExcelWorkbookReader.build_manifest`, `excel_workbook_reader.py:695`) lists every sheet and every table (named or inferred) with id, range, header row, header status and columns. It is the right source for table and column nodes. It is rebuilt from the file when needed and cached in memory by content hash; it is not persisted.
- XLS goes through `xlrd` inside the same reader (`excel_workbook_reader.py:318-327`). Named tables and cell ranges are XLSX and XLSM only (`functions_tabular_merge.py:823-824`).
- A comment record in the inventory has `sheet, kind, cell, text, author, date, id, parent_id, resolved` plus the commented cell's value and `table_ids` (`functions_excel_accessibility.py:797-806`, `:1004-1016`), so a comment can be tied to a table node.

**Conclusion.** Build on `ExcelWorkbookReader` and `read_tabular_source_records`, not on the plugin's DataFrame loader. The streamed reader already has the selectors, the typed errors and the limits object, and its selector is the one `tabular_analyze` uses. The profile code itself is new: the existing preparation context is capped at 96 KB and expects the caller to name the columns.

### 2. Column classification

**What the model needs to see.** The schema summary alone is not enough, for a structural reason: it does not list every column. On the eleven test tables (five from `functional_tests/fixtures/orchestration_run22_tre10`, six generated) it shows 106 of 127 columns, and for a workbook it shows at most 20 tables. A profile built from a full read shows every column, with: filled count, distinct count, numeric share, mean length, the five most frequent values with counts, and five samples spread through the file. For those eleven tables the profile is 63 KB of JSON, about 500 bytes per column.

**Typed output.** One object per table:

```
row_represents: short noun phrase
columns: [{name, role, entity_type, identifies, describes, value_delimiter}]
relationships: [{source_column, target_column, relationship_type, description}]
```

`role` is a closed list: `entity`, `identifier`, `alias`, `attribute`, `measure`, `time`, `text`, `none`. The issue lists four roles. The experiments needed four more: dates, free text, columns that carry nothing (a constant label in every row), and alias columns. `identifier` covers the issue's "key": `identifies` names the entity column it is the id of, or `row`, or `other_table`. `value_delimiter` is set when one cell holds several values (an alias list separated by a bar).

The probe below used seven of these roles and no `relationships` list. The `alias` role, `value_delimiter` and declared relationships were added to the design afterwards and have not been probed.

**Stability, measured locally.** Eight runs: two input levels, two model sizes, two repeats each. "Acceptable roles" is a key written for this test before scoring, with more than one role allowed where a column is honestly ambiguous. The classifiers were Claude models run as stand-ins, not the admin-selected Azure OpenAI model, so the figures show what the input level does and are not a quality score for a deployment.

| Input | Columns classified | Within the acceptable roles | Same role, any two of the four runs | Columns with any disagreement |
|---|---|---|---|---|
| Schema summary as indexed today | 106 of 127 | 103 to 106 of 106 | 97 to 105 of 106 | 10 |
| Full-read profile | 127 of 127 | 126 of 127 in every run | 122 to 126 of 127 | 6 |

- With the profile, all four runs agreed on 18 entity columns; one run added two more.
- The one profile "miss" was the same in all four runs and is arguably right: a reference column that holds one value in every row was classified `none`. The schema summary cannot show that a column is constant.
- One schema-summary run classified three id columns as entities (`invoice_ref`, `po_ref`, `fund_id`). No profile run did.
- All six disagreements with the profile sit on real boundaries: a line number (`none` or `attribute`), a region (`entity` or `attribute`), an email (`identifier` or `attribute`), a numeric code column with a meaningless header.
- Identifier links were identical in all four profile runs: `vendor_ref` identifies `vendor_name`, `customer_id` identifies `customer_name`, `Emp #` identifies `Name`, and a store number under the header `F1` was still read as a store identifier pointing at another table.
- Headers that say nothing (`F1` to `F6`) or are abbreviated (`Mgr`, `Loc`, `Emp #`) were classified sensibly at both input levels. None of them contains a word from the plugin's list.

**What this implies.**

- Classify from the profile. Classification is cached per document revision in `graph_extractions`, so a role does not change between builds unless the file, the model or the ontology changes. Run-to-run variation then matters once per file, not once per build.
- No confidence score from the model and no threshold on one. The server validates structure only and returns closed codes for one correction round: a column missing from the answer, a column that is not in the table, a role outside the list, `identifies` or `describes` naming a column that does not exist, a relationship naming a column that is not an entity column.
- The boundary cases (`region`: entity or attribute) change how many nodes a file produces, not whether an answer is right. They are the reason an owner override per column is listed under decisions.

### 3. From rows to graph

**Full reads, not sampling.** A sample gives a wrong distinct count, misses values, and cannot say whether an identifier maps to one name. Reading every row is affordable when streamed (section 4). Sampling is used in one place only: choosing which values the model is shown.

**Which rows are nodes.** Rows are never nodes by default. A million-row order table has a million orders and they are not graph entities; the tabular tools answer questions about them. A row becomes a node only when the model says the table has one row per entity and names the entity column (a vendor list, a staff roster, a system inventory) and that column is within its limit. Its attribute columns then become node attributes.

**Entity values.** For each `entity` column within its limit, each distinct value becomes one entity. Its identifier column, when the model named one, supplies the key value; its alias column supplies aliases.

**Relationships.** For each relationship the model declared between two entity columns of a table (`Owner` owns `System`, `Mgr` manages `Name`, `customer_name` ordered `product`), pass 2 counts distinct value pairs. Each pair becomes one edge with the count in `attributes.row_count`. The contract's `weight` is an integer from 1 to 10 for document edges (microsoft/simplechat#2345), and the store returns the heaviest edges first, so a raw row count there would push every document edge out of view. Tabular edges use `min(10, number of digits in row_count)`. No measure totals are stored on edges: totals go stale and depend on filters the question has not asked yet. The graph points; the tabular tools compute.

**What the limits are for.** Measured on the generated order table:

| Rows | `customer` values | `customer` x `product` pairs | `product` x `site` pairs | `site` x `region` pairs |
|---|---|---|---|---|
| 10,000 | 100 | 7,835 | 4,369 | 125 |
| 100,000 | 1,000 | 78,758 | 5,000 | 125 |
| 1,000,000 | 10,000 | 786,837 | 5,000 | 125 |

Node counts grow slowly; pair counts between two large columns grow with the rows. The edge limit does most of the work.

**Proposed limits** (admin settings, defaults to be confirmed by measurement):

| Setting | Default | Applies to |
|---|---|---|
| `knowledge_graph_tabular_max_values_per_column` | 2,000 | Distinct values of one entity column |
| `knowledge_graph_tabular_max_entities_per_file` | 10,000 | All entity values of one file |
| `knowledge_graph_tabular_max_pairs_per_relationship` | 20,000 | Distinct pairs of one declared relationship |
| `knowledge_graph_tabular_max_tables_per_file` | 100 | Tables profiled and classified in one file |

How they are decided: each entity is one Cosmos item of roughly 1 KB, one embedded search document and one thing a person may meet in the viewer; each edge is one Cosmos item. The defaults keep one file under about 10,000 nodes and a few tens of thousands of edges. They are budgets, and they play no part in deciding a column's role.

**One rule for every size.** A column or relationship is enumerated whole or not at all. A partial list would make an entity that is in the file look absent. Every entity column always gets its column node with its distinct count; a column over its limit carries `values_enumerated: false`. Every declared relationship always gets a column-to-column edge with its pair count; a relationship over its limit has that edge only. When a file's columns together exceed the per-file budget, columns are enumerated in ascending order of distinct count until the budget is spent. A small table is simply the case where everything fits.

**A million-row file.** For the generated CSV (which an administrator would have to raise the 150 MB upload limit to accept), with the defaults: 12 column nodes, 1 table node, 234 entity nodes (products, sites, regions, statuses if classified as entities), about 5,125 value edges. The customer column (10,000 values) is over its limit, so it is a column node saying "10,000 customers live here" and nothing more, until the next point.

**Entities in over-limit columns: match, do not create.** The goal in #2244 is that a question can move between a document and the rows about the same entity. For a column with 10,000 or a million values that cannot mean a node per value. It can mean: when the version build already holds an entity from documents, and that entity's name or alias is a value of the column, attach a locator to the existing node. For every identifier column and every over-limit entity column, the job keeps the distinct values with their row counts as a compressed Blob artifact per document revision (a value index), and the version build intersects it with the entity names it has. Nodes stay bounded by what documents mention; the file is not read again. The same index is what lets the build measure how two files join (section 5). Matching over-limit columns is a later build step, and the node counts above hold without it. The memory and size of a value index for a column with a million distinct values were not measured.

### 4. Memory and time

Measured on one Windows development machine, Python 3.12, one measurement per process, peak working set from the operating system. The generated table has 12 columns; the baseline process with pandas imported is about 95 MB. The 1,000,000-row CSV is 163 MB, which is over the default 150 MB upload limit (`functions_settings.py:2598`); the 1,000,000-row XLSX is 89 MB.

| File | Path | Seconds | Peak memory |
|---|---|---|---|
| CSV, 100,000 rows (16 MB) | Plugin loader (full DataFrame) | 0.6 | 260 MB |
| | Existing chunked CSV reader, profile | 5.1 | 204 MB |
| | Streamed profile (pandas chunks from the file) | 2.3 | 170 MB |
| CSV, 1,000,000 rows (163 MB) | Plugin loader (full DataFrame) | 3.6 | 1,575 MB |
| | Existing chunked CSV reader, profile | 47.0 | 1,082 MB |
| | Streamed profile (pandas chunks from the file) | 19.8 | 205 MB |
| | Streamed pair counting, four relationships | 12.1 | 379 MB |
| XLSX, 10,000 rows (0.9 MB) | Manifest only | 3.3 | 95 MB |
| | Streamed profile | 6.6 | 97 MB |
| | Plugin loader | 7.3 | 105 MB |
| XLSX, 100,000 rows (8.8 MB) | Manifest only | 32.3 | 104 MB |
| | Streamed profile (manifest, then one row pass) | 64.6 | 104 MB |
| | Plugin loader | 64.9 | 215 MB |
| XLSX, 1,000,000 rows (89 MB) | Any path through `ExcelWorkbookReader` | Refused | |

The orchestration reader (`read_tabular_source_records`), with its row and byte limits raised for the test and without pandas in the process (baseline about 50 MB):

| File | Seconds | Peak memory |
|---|---|---|
| CSV, 100,000 rows | 1.4 | 145 MB |
| CSV, 1,000,000 rows | 12.6 | 1,021 MB |
| XLSX, 100,000 rows | 83.7 | 89 MB |
| XLSX, 1,000,000 rows | 748.1 | 330 MB |

What the numbers say:

- **The plugin loader must not be used for graph work.** A million-row CSV costs 1.6 GB in one call, about ten times the file size, and the plugin caches both the bytes and the DataFrame.
- **The existing "bounded" CSV reader is not bounded in memory.** `read_tabular_csv` reads the whole file into bytes, decodes it into one string and wraps that in a `StringIO` before pandas chunks it (`functions_tabular_csv_query.py:17-37`). Chunking bounds the DataFrame, not the file: 1.08 GB at a million rows.
- **A real streamed pass is flat.** About 205 MB at a million rows, against 170 MB at 100,000 and a 95 MB baseline. The test read UTF-8 only; the real reader must also try the encodings and detect the delimiter as the current one does (`_CsvReader`), from the stream.
- **The orchestration reader has the same CSV problem.** It decodes the whole file into one string before reading rows (`_CsvReader`, `functions_tabular_merge.py:2520-2523`): 1.0 GB at a million rows. Its default limits (250,000 rows, 100 MB) keep that from happening today, and they would also keep a larger file out of the graph.
- **A million-row workbook has no manifest.** `ExcelWorkbookReader` refuses a sheet whose XML is larger than 256 MB uncompressed (`EXCEL_SHEET_MAX_BYTES`, `excel_workbook_reader.py:33`; raised at `:949-950`). The generated 1,000,000-row, 12-column sheet is over that. By the code, the schema summary at ingest then falls back to the sheet-name summary (`functions_documents.py:10492-10497`) and the plugin, which uses the same reader, cannot load the sheet; ingest of such a file was not run here. The orchestration reader, which uses openpyxl, did read the same workbook with its limits raised: 748 seconds and 330 MB. The graph takes its table list from the manifest, so it inherits the manifest's bound: such a workbook gets its document node and nothing else.
- **Excel is slow, not large.** The reader parses the sheet XML in Python. Memory stays near the baseline, but the time is roughly 0.3 seconds per thousand rows of this 12-column table for a manifest and about the same again for a row pass (0.8 seconds per thousand rows through openpyxl), and it holds the interpreter lock while it runs. Ingest already pays the manifest cost once, on the upload thread (`functions_documents.py:10236-10237`).
- **Main app or worker.** Memory does not force a worker once the read is streamed. Time does, for large workbooks: a job that spends minutes parsing XML competes with request threads in the same process. The recommendation is one tabular graph job at a time per process, in the main app by default, and the worker app for deployments that hold workbooks beyond roughly 100,000 rows. The size of App Service plans in real deployments was not available to this investigation, so the threshold is an estimate to confirm.

**A calculation has its own row limit.** The graph can profile a table that `tabular_analyze` will then refuse, because a calculation reads at most the administrator's merge row limit. The table node carries `row_count`, so the planner can see this before it plans the step.

Not measured: XLS (no local writer for the legacy format was installed) and XLSM (same reader path as XLSX).

### 5. Merging, and what a tabular entity records

**Merging.** The tabular job writes entities and relationships in the `graph_extractions` shape, so the version build merges them with document entities by the same rules. Three things are specific to tables:

- An `alias` column fills `aliases`. In the fixture, `vendor.csv` has `documented_aliases` holding `N7-VA-OLD|Cedar Ledger Supplies|Cedar Services` for Cedar Ledger Supply LLC. The model also returns the delimiter it sees, as typed output, and the server splits on it.
- An `identifier` value is an alias of its entity, scoped to the entity type, so `N7-VA` in an invoice file and Cedar Ledger Supply LLC in the vendor file become one node.
- An ambiguous name must not merge. The same fixture has a ledger row whose vendor is `Cedar Services`, which `vendor.csv` lists as a documented alias of two different vendors, and the file's own rule says that several alias candidates stay ambiguous and that name similarity is no proof. When a name or alias matches more than one entity of a type, the build keeps the entities apart and records the candidates on each as `possible_same_as`. Merging on exact normalized names and aliases only, never on similarity, is the proposal to the extraction work.

**The tabular locator.** One per place an entity appears, on the node under `attributes.tabular_locations` and on its `source_refs`:

```
{kind: "tabular", document_id, file_name, table_node_id,
 selector: {sheet, table_id | cell_range, header_row},
 column, value, key_column, key_value, row_count}
```

- `selector` is written in the form a `tabular_analyze` dataset takes (`functions_orchestration_native_results_contracts.py:139-151`, `functions_tabular_relational.py:216-222`), so it can be copied into `preparation_request.datasets` or a `relational_spec` dataset. The job builds it from the manifest, and it is not a plain copy, because the two Excel readers name tables differently:
  - A manifest id is a hash (`table-…` or `region-…`; `excel_workbook_reader.py:211`, `:642`). The calculation's `table_id` is the named table's own name in the workbook (`functions_tabular_merge.py:1375`). A named table therefore stores its name, and any other table stores `cell_range` and `header_row`.
  - A selector holds a table or a range, never both, and a range needs its header row (`functions_tabular_merge.py:821-826`).
  - XLS accepts neither, only `sheet` and `header_row`. A second table on one XLS sheet cannot be pointed at.
  - `header_row` is at most 1000. A table that starts lower has no selector, and its table node says so.
- `value` is the cell text as written in that file. A merged entity may be spelled three ways in three files; a filter has to use each file's own spelling.
- `key_column` and `key_value` give the identifier to filter or join on where one exists.
- `row_count` tells the planner how much data is behind the pointer.
- A node keeps at most 50 locators and the total count, because one graph element must fit in a Cosmos item.
- **Locators must be filtered on read.** A merged entity can come from files that different people may open. The contract drops a node only when all of its source documents are unreadable, so a node that stays visible could still show file names, columns and values from a file the reader cannot open. Readers must drop each locator, source reference and join edge whose document the caller cannot read. This is part of the proposed contract change.

**How the graph improves a tabular answer.** The examples describe intended behaviour. None has been run. Today the planner chooses files, sheets and columns from the schema-summary chunk (12 columns, 3 rows) or from `tabular_inspect` (first visible sheet by default, at most 10 sample rows; `functions_tabular_merge.py:2938-2941`). It cannot see values, so it cannot know which of forty files mention a customer, which spelling each uses, or which column joins two files.

*Example 1: one entity, several spellings.* "How much did we post to Cedar Ledger Supply in September?" In `ledger.csv` that vendor appears as `Cedar Ledger Supply LLC` under `N7-VA` and as `Cedar Ledger Supplies` under `N7-VA-OLD`. The September postings are 550.00 under the first (4 rows) and 3,600.00 under the second (2 rows). A filter on the name in the question matches neither spelling exactly, and a filter on the legal name returns 550.00 when the answer is 4,150.00. With the graph, the entity resolves from `vendor.csv`, its aliases include both the old id and the old name, and its locators for `ledger.csv` list both `vendor_ref` values. The planner writes one filter on `vendor_ref` in `[N7-VA, N7-VA-OLD]` and sums `posted_usd`. The `Cedar Services` row (300.00) is not included, and the answer can say that one posting is ambiguous, because the graph recorded it as a candidate and did not merge it.

*Example 2: from a contract to the rows.* "What is the ceiling in the Juniper Systems agreement, and how much have we invoiced against it?" Suppose the agreement is a PDF; the invoices are `invoice.csv`, where the vendor appears only as `N7-VB`, on four lines, and never by name. Document extraction gives the entity Juniper Systems LLC from the PDF. The tabular job gives the same entity from `vendor.csv` with key `N7-VB`, and a measured join edge between `invoice.csv.vendor_ref` and `vendor.csv.vendor_id`. Graph retrieval returns the contract passage and a locator for `invoice.csv`, `vendor_ref = N7-VB`. The plan is one document read and one `tabular_analyze` over the right file with the right filter, instead of a search that returns a schema-summary chunk with three unrelated preview rows.

*Example 3: a workbook with many sheets.* "Which site had the most returns of Product 017?" in an imagined 30-sheet workbook. Today an analysis without a sheet fails with `sheet_required` (`functions_tabular_merge.py:832-833`) and the planner has to inspect sheets one at a time; the indexed summary shows 8 of the 30. With the graph, Product 017 has a locator for sheet `Orders`, column `product`, next to a `site` column that the model declared related to it. The first tabular call goes to the right table.

A fourth gain needs no entity at all: column nodes for `measure` and `time` columns tell the planner which column holds amounts and which holds dates in every file, including the columns the 12-column summary cuts off.

### 6. Many sheets and tables, and enhanced citations off

**Many sheets and tables.** The unit is the table, not the sheet: the manifest already finds several tables on one sheet. Sheets are not nodes; a table node carries its sheet name, so an empty or chart-only sheet adds nothing. The reader's own bounds apply first (100 sheets, 5,000 tables; `excel_workbook_reader.py:36-37`). Beyond `knowledge_graph_tabular_max_tables_per_file`, tables keep a table node from the manifest (name, sheet, range, columns as attributes) and are not profiled or classified; the document node records how many. Tables are taken in manifest order. A table whose header is ambiguous (`header_status` in the manifest) is recorded the same way, unclassified, because its columns are not known. Tables of one workbook with the same columns (twelve monthly sheets) are classified once: the classification is keyed by the column list, and the profile is merged.

**Enhanced citations off.** No file is stored and the tabular tools cannot open the document, so a locator would point at nothing. The rows are in the index as text chunks, and sending those through text extraction would cost thousands of model calls for a large file and produce an entity per cell. The recommendation is to confirm proposed decision 7 of #2238: a tabular file without a stored file has `graph_status: not_included`. Its document node, tags and metadata still join the graph, like any document. The text extraction step must skip tabular documents explicitly, in both modes, because the row chunks and the schema-summary chunk are not prose.

**Excel comments.** Read from the stored inventory (`open_stored_excel_inventory`, `functions_excel_inventory.py:255`), not from chunks, and passed through `extract_from_text_units` as text. The job keeps the sheet and cell of each comment beside its text unit, whose own shape does not change, and links the entities found in it to the table node the comment's cell belongs to.

### 7. Changes to the shared contract

Made in [KNOWLEDGE_GRAPH.md](KNOWLEDGE_GRAPH.md) under "Tabular sources":

1. Edges, and entities and relationships in `graph_extractions`, gain `attributes: {}`. Entities there also gain `aliases: []`: a node has aliases, but nothing in the extraction shape can supply them today.
2. `source_refs` items may carry `locator` (the tabular locator above). `chunk_id` is the file's schema-summary chunk, so citations keep working.
3. Readers drop locators, source references and join edges of documents the caller cannot read.
4. Reserved `attributes` keys for `table`, `column` and tabular `entity` nodes.
5. Reserved structural relationship types: `has_table`, `has_column`, `has_value`, `relates_to`, `joins_with`.
6. `graph_extractions` items for a tabular source carry a `tables` list with the profile summary and the classification. It is a list, not one object, so the store can split it across items as it does `entities` and `relationships`. The store in microsoft/simplechat#2344 keeps only the fields it knows, so it needs a small change to accept these additions.
7. Four settings (the limits in section 3).
8. One function in the extraction interface, `classify_table_columns`, and the tabular module's entry points.
9. No `sheet` node kind. `table` and `column` stay as they are.

## Recommended design

### Module

`functions_knowledge_graph_tabular.py`, no storage of its own, called by the `extract_source` job for a tabular document:

```
list_tabular_tables(source)                      -> tables from the manifest (or the one CSV table)
profile_tabular_table(source, table, *, limits)  -> profile (pass 1)
build_tabular_extraction(source, tables, classification, *, limits)
    -> {entities, relationships, tables}         # pass 2; shapes as in graph_extractions
```

`classify_table_columns(table_profiles, ontology, *, model_selection, settings=None, identity_context=None)` lives in `functions_knowledge_graph_extraction.py` with the other model steps, and fails with the same typed `KnowledgeGraphExtractionError` codes.

### Job flow for one file

1. Skip unless the document has a stored file. Set `graph_status` accordingly.
2. List tables. Record table and column structure.
3. Pass 1 over each table within the table limit.
4. Classify, validate, correct once. A table whose classification still fails validation is recorded unclassified with the closed code; the file does not fail.
5. Pass 2 over tables that have an entity column or a declared relationship.
6. Read Excel comments from the inventory and extract them as text.
7. Write the value indexes, then save parts with `save_extraction_parts`.

Passes read through a streamed source. CSV needs a reader that does not hold the whole file as one string (section 4); that fix belongs with the first build step.

### At version build

- Entities merge with document entities by the shared rules, with aliases and identifiers as above.
- `joins_with` edges: for each pair of identifier or entity columns of the same entity type in different tables of the workspace, the build intersects their value sets (from the value indexes and the extracted entities) and writes an edge with the measured figures: distinct counts on each side, overlap count, and whether each side is unique. A pair with no overlap gets no edge. The edge states what was measured and no threshold decides anything.
- Over-limit columns: existing entities whose name or alias is in a column's value index gain a locator.

### At question time

- Graph results for an entity include its tabular locators; results for a table or column node include the selector.
- The orchestration planner receives them with the search results, so a `tabular_analyze` step can be written with the right `document_ids`, dataset selectors, filter values and join columns. A join the graph measured is still declared in the program, with the cardinality the graph found.
- The chat plugin gets the same locators in its preloaded file context. Its word-list relationship hints can then be retired for workspaces with a published graph; that removal is a follow-up, not part of #2244.

## Decisions

The owner accepted the recommendations on decisions 1, 3, 4, 6 and 10 on 2026-12-21, and on the other seven on 2026-12-22. The limits in 3 are starting values and the row threshold in 6 is an estimate; both are confirmed by the measurement run. Decision 10 is built for the names and aliases that tables give; names from documents are still put to the model.

| # | Decision | Recommendation |
|---|---|---|
| 1 | Build on the streamed orchestration reader instead of the plugin's DataFrame functions named in the issue | Yes. The plugin loader costs about ten times the file size in memory and its relationship logic is a word list |
| 2 | Tabular in the graph requires a stored file (enhanced citations on); tabular documents are excluded from text extraction in both modes | Yes; confirms proposed decision 7 of #2238 |
| 3 | Limits: 2,000 values per column, 10,000 entities per file, 20,000 pairs per relationship, 100 tables per file, as admin settings | Accept as starting defaults; confirm in the measurement run |
| 4 | Over a limit: whole column or nothing, recorded at schema level | Yes. A partial list misleads |
| 5 | Over-limit columns: attach locators to entities that documents already produced, using a value index in Blob | Yes, as a later step |
| 6 | Where tabular graph jobs run | Main app, one at a time; worker app recommended for deployments with workbooks beyond about 100,000 rows |
| 7 | Sheets as nodes | No. Sheet is an attribute of the table node |
| 8 | Measure totals on edges | No. Row counts only; tools compute totals at question time |
| 9 | Owner override of a column's role in the viewer | Later. Cached classification is stable; an override is an ontology-style edit that triggers a rebuild |
| 10 | Merge by exact normalized name and alias only; ambiguous matches kept apart and recorded | Yes; to be agreed with the extraction work |
| 11 | Budget order when a file exceeds its entity limit | Ascending distinct count, so the most columns are covered |
| 12 | Locators filtered against document access at read time, not only whole nodes | Yes. Without it a merged entity can show values from a file the reader cannot open |

### Profile pass (built in 1.0.358)

`functions_knowledge_graph_tabular.py` opens one file on local disk, which the caller has authorized and downloaded, lists its tables and profiles each one.

- `KnowledgeGraphTabularSource(document_id, file_name, path)` is a context manager for one file.
- `list_tabular_tables(source)` returns a record per table: `table_key, table_name, origin, sheet, sheet_state, cell_range, header_row, header_status, row_count, columns`. A CSV is one table whose row count is unknown until it is profiled.
- `profile_tabular_table(source, table, *, limits=None, cancel_requested=None)` returns `table_key, table_name, sheet, row_count, rows_with_extra_values` and, per column, `name, position, filled_count, distinct_count, distinct_count_estimated, value_kinds, mean_characters, error_count, unsaved_formula_count, top_values, samples`.

How it behaves:

- **Value kinds** come from `tabular_value_kind`, the reading every calculation applies, and replace the numeric share the probe used. A column also says how many cells hold dates.
- **Distinct counts** are exact up to `max_values_per_column`. Above it nothing is enumerated, so the count is an estimate from a fixed 16 KB sketch (standard error about 0.8%) and `distinct_count_estimated` is true. An exact count would need memory that grows with the file.
- **Top values** of such a column rank the values met first, up to the limit, each with its exact count over the whole table.
- **CSV text** is decoded as the file is read, in the encoding and with the delimiter a calculation uses.
- **Workbook errors and formulas without a saved value** are counted and never become values.
- **Failures** raise `KnowledgeGraphTabularError` with a closed `code`: `unsupported_file_type`, `unreadable_csv`, `unreadable_workbook`, `empty_table`, `ambiguous_header`, `too_many_columns` (over 256), `unknown_table` or `cancelled`.

Measured on the same machine and files as section 4, with a 74 MB baseline: 100,000 CSV rows in 3.7 seconds at 78 MB, and 1,000,000 rows in 31.5 seconds at 79 MB. The streamed prototype in section 4 needed 205 MB. The runs shared the machine with others, so the times are on the high side.

Two known costs: several tables on one sheet are read one after another, each from the top of the sheet; and a workbook larger than `ExcelWorkbookReader` supports has no tables at all.

## What was built

Spreadsheets join the graph from 1.0.394. The names, limits and shapes are in [KNOWLEDGE_GRAPH.md](KNOWLEDGE_GRAPH.md) under "Tabular sources". Where the build differs from the design above:

- **Locators** are only in `source_refs`. A second copy in `attributes.tabular_locations` would have needed its own access filter. The limit is 20 references of one document per element.
- **Pair row counts** are in the locator of the relationship, not in the edge's attributes, because one edge can come from several files with different readers.
- **`joins_with`** connects columns of one file only. An edge between two files would have to be hidden from everyone who cannot open both. Files connect through the entities they share.
- **Names found only in spreadsheets** are not put to the model for merging, because one file can bring thousands. A spreadsheet name that arrives after a similar document name joins it only by exact name or alias.
- **Attribute values** are described at column level and not copied to entities.
- **The same short code in two unrelated files**, with the same entity type and no file that names it, becomes one node, by the rule for equal names.

Not built: over-limit columns matched to known entities (decision 5), changing a column's role by hand (decision 9), Excel comments, handing locations to the tabular planner beyond the graph query result, and changes to the graph viewer.

Reading both passes, without the model call, on one development machine: 100,000 CSV rows in 5.0 seconds and 1,000,000 rows in 43 seconds, at 69 MB or less of process memory.

## Build plan

Each step is one pull request against `feature/knowledge-graph`. Steps 1 and 2 have no dependency on the other knowledge graph work beyond the contract.

1. **Profile pass (built in 1.0.358).** `functions_knowledge_graph_tabular.py` with table listing and `profile_tabular_table`; a streamed CSV read; limits; functional tests on generated files, including memory on a large one.
2. **Column classification (built in 1.0.394).** `classify_table_columns` with typed output, validation codes and one correction round; functional tests with a stubbed model for the validation paths.
3. **Extraction (built in 1.0.394, without value indexes and Excel comments).** Pass 2, structural nodes, entity values, relationships, locators and their selectors, value indexes, Excel comments; `extract_source` handling for tabular documents; the store fields; `graph_status` values; the four settings.
4. **Version build (built in 1.0.394).** Alias and identifier merging, ambiguity recording, `joins_with` edges.
5. **Over-limit columns.** Locators for entities that documents already produced, matched at build from the value indexes.
6. **Use in answers.** Locators in graph search results and `graph_query`, filtered on document access; planner context for `tabular_analyze`; plugin file context.
7. **Viewer and settings.** Table and column nodes, coverage notes ("values not listed: 10,000"), the limits in admin settings.
8. **Measurement and tuning.** The run below; defaults adjusted from it.

## Measure through the deployed application

1. **Answer quality with and without the graph**, the done-when of #2244: a fixed set of cross-file questions over a workspace of tables and documents, run twice. The set must include an entity with several spellings, a document-to-rows question, a many-sheet workbook and a question whose entity is in an over-limit column.
2. **Classification with the admin-selected model**: agreement of roles over two builds of the same files with the cache cleared, and the share of tables that needed the correction round.
3. **Cost per file**: tokens for classification per table and per column, from the token usage the extraction activity logs.
4. **Job time and memory** for a 100,000-row and a 1,000,000-row CSV and workbook in the deployed plan, in the main app and in the worker.
5. **Request latency while a large workbook job runs** in the main app. This confirms or changes decision 6.
6. **Graph size per file** against the limits: nodes, edges, bytes in `graph_elements`, and how many columns and relationships went over a limit in a real workspace.
7. **Planner behaviour**: how often a `tabular_analyze` step used a locator's file, sheet and filter value, and how many inspection steps were saved.

## Testing and validation

`functional_tests/test_knowledge_graph_tabular_profile.py` covers the profile pass: complete columns and counts, encodings and delimiters against what a calculation reads, uneven rows, the value limit and its estimate, several tables in one workbook, XLS, the error codes, and memory at two file sizes.

`functional_tests/test_knowledge_graph_tabular_build.py` covers the rest: spreadsheets through the real jobs and version build, merging with documents, the limits, selectors read back by the calculation reader, access, and classification with a stand-in model.

What was tested for the design:

- Loader and streamed-read memory and time on generated CSV and XLSX files of 10,000, 100,000 and 1,000,000 rows (section 4).
- Distinct-value and pair counts on the same files (section 3).
- Column classification from two input levels on eleven tables, eight runs (section 2).

Limitations of this investigation:

- Classification was probed with stand-in models, not the deployment's extraction model.
- All timings are from one development machine. App Service figures will differ.
- XLS and XLSM were not measured.
- The worked examples in section 5 were not run. Only the ledger figures in the first were computed, from the fixture.
- The generated tables are clean. Workbooks with merged headers, several tables per sheet and formula cells without saved values were read in code but not exercised.
- The merge rules and the ontology's handling of a type the classifier proposes are owned by the extraction work and are stated here as proposals.
