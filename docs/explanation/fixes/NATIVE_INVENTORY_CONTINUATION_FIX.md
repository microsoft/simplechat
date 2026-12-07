# A Document Action Reads the Whole Native Inventory of Each Selected Document

Version: 1.0.57
Fixed in: 1.0.57

## Issue

Run 17 tested build 1.0.51. Case FAA-11 selected a five-page airport-operations PDF and an
authoring checklist. On turns 1, 3 and 4, the answer said that only 30 of the PDF's 94 native
records were returned, and that the assessment was limited to those 30. Turn 2 named only the
PDF, and its answer covered all 94. Runs 14 and 16 had covered all 94 as well.

Each of those turns planned one `action_invoke` step with `document_read_mode: "mixed"`. The step
summary said "Used document_search (2 function calls)". `document_search` is the name of the
document action's plugin, not a search for records.

## Root cause

The PDF's native inventory (properties, structure tags, annotations, content and issues) is
returned in pages. Each `get_document_accessibility_report` response holds up to 14 KB of
records, plus a `next_cursor` the caller passes back as `native_cursor` to read the next page.
For this PDF a page held 30 records, so the whole inventory took four calls.

Whether the rest was read was up to the action's model. The plugin's description told it to
follow `next_cursor` while `has_more` is true, and nothing checked that it did. The saved runs and
telemetry (the debug read checkpoints, which hash each cursor) show what happened:

| Turn | Documents | Calls | Native reports | Cursor followed |
|---|---|---|---|---|
| 1 | PDF and checklist | 2 | 1 (records 0 to 29) | No: the page's next cursor was never passed back |
| 2 | PDF | 4 | 4 (records 0 to 93) | Yes: each call passed the previous call's cursor |
| 3 | PDF and checklist | 2 | 1 (records 0 to 29) | No |
| 4 | PDF and checklist | 2 | 1 (records 0 to 29) | No |

On turns 1, 3 and 4 the model read the checklist's chunks and the PDF's first page, then ended
its reply. The cursor it was given went unused. The cause is not a search cap and not the
`mixed` mode itself (turn 2 was `mixed` too). It is that a paged native read was complete only if
the model chose to finish it. With two documents to cover, it stopped after one page of each.

The answer step already reported the gap correctly. Its native coverage
(`inventory_coverage.returned_records_from_start`, `returned_chain_complete: false`) produced the
"30 of 94" statement, so no answer presented the partial read as complete.

## Fix

The server, not the model, finishes each native inventory the step began.

The action runner keeps every native report page the step returns, by document, section and
source bytes, with the function and arguments that read it. When the model's reply ends, the
server reads each of those inventories from its first record. If one stops before its last record
and has a cursor to resume from, the server reads on from that cursor until the inventory ends:

- Each read is the same `get_document_accessibility_report` request the model made, with the
  resume cursor, made through the same kernel function. It passes the same checks as the model's
  calls: the selected-document binding, the action and source authorization, the request
  contract, the read trace and the step's operation journal. Its page is captured as one of the
  step's invocations, so it reaches the answer step as the model's pages do, with its citation.
- The model's function-call limit does not bound these reads. That limit bounds the model's own
  calls. Each server read must continue the inventory (more records, or more of a record split
  across pages), which bounds the reads by the inventory itself. A read that does not continue it
  stops the reads for that inventory.
- A read the reader refuses, or a source that can no longer be read, ends the step as the same
  failure on a model read would (`document_action_read_failed` or
  `document_action_read_unsupported`). The refusal is not handed to the model to correct, because
  the model did not make the request.
- The model is not asked again. Its reply was written before the server's pages were read, so a
  sentence is added after it in the step's findings, for each inventory read on, for example:
  `After this reply, the server read the native inventory of "selected.pdf" (section all) on from
  record 31: all 94 records are in this step's results.` The records themselves are in the step's
  results, where the answer step reads them. The answer step reads native evidence from the
  records, not from the action's paraphrase.

This is one procedure for any number of selected documents and any inventory size. An inventory
the model read through, or one that fits in one page, is the case where nothing is left to read.

### One extraction per step

Every page of a native inventory is cut from one extraction of the source: the whole PDF or
PowerPoint file is parsed, then a byte-bounded page is taken from the record list. Reading an
inventory page by page used to parse the whole document once per page.
`functions_native_document_inspection.native_extraction_reuse()` holds the extraction for the
length of a document action step, keyed by the source bytes' SHA-256 digest and the file type.
Pages of other bytes are never served from it, each read gets its own copy, and access to the
source is still checked on every read. The source bytes are still read from storage for each
page.

### Why not a conversation file

A second copy of the inventory, written to a conversation-scoped file in storage for the model to
read, was considered. It is not needed:

- The inventory is derived from the retained source document, which is already in storage. A
  cursor names the source by document, version and the bytes' digest, so any page can be cut
  from it again exactly.
- The step's results, with every page, are already saved by the orchestration result store,
  which keeps a value of up to 8 MB in conversation-scoped records.

A further copy would be a third store of the same data, with its own retention and deletion.

`functions_native_audit.native_page_chain_state` is the one reading of a page chain. It returns
whether the chain is complete, how many whole records it holds from the start, its total, the
cursor to resume from and how many pages continued it. The answer step's existing coverage check
(`_native_page_chain_progress`) now reads through it, with the same results.

### Logging

- `[ORCHESTRATION_ADAPTERS] Native inventory read to its end by the server.` (INFO) after the
  server reads on: `unfinished_inventory_count`, `server_read_count`,
  `model_returned_records_from_start` (where the model's pages ended),
  `returned_records_from_start` and `total_records` (sums over those inventories),
  `bound_document_count`, `function_calls_started`, `function_call_limit`, and the hashed
  conversation, turn, run and step ids.
- `[ORCHESTRATION_ADAPTERS] Native inventory read stopped before its end.` (WARNING) when a read
  did not continue an inventory, with the same fields, `outcome` `no_progress` and
  `validation_code` `native_inventory_continuation_stalled`.
- The turn ledger records one `server` `call` entry with code `native_inventory_read_on`, rule
  `native_inventory_read_complete`, the number of reads and outcome `complete` or `no_progress`.

Neither log record carries a document id, a cursor or any record content.

## Files changed

- `application/single_app/functions_orchestration_actions.py`: native report pages are kept per
  inventory with the request that read them; after the model's reply the server reads each
  unfinished inventory to its end through the step's own guard, outside the model's call limit.
- `application/single_app/functions_native_document_inspection.py`: `native_extraction_reuse`,
  one extraction of the source per step.
- `application/single_app/functions_native_audit.py`: `native_page_chain_state`, with the resume
  cursor; `_native_page_chain_progress` reads through it.
- `functional_tests/test_orchestration_native_inventory_continuation.py`: new.

## Testing

`functional_tests/test_orchestration_native_inventory_continuation.py` runs the real action runner,
Semantic Kernel filters and Document Search plugin, with the model and the source doubled. The
source returns a 94-record inventory in pages of 30.

- The FAA-11 turn: checklist chunks, the first native page, then a reply. The server reads pages
  30, 60 and 90 with the model's request and the page cursors. The model made 2 calls and was
  asked once. The step's captured pages form a complete chain of 94 records, the findings end with
  the server's sentence, and the log record holds no document id, cursor or record text.
- With a function-call limit of 2, which the model used up, the server still reads the rest.
- An inventory the model read through is not read again; a one-page inventory is not read on.
- A reader that serves the first page for any cursor: the server stops after one read, logs
  `no_progress` and the findings say 30 of 94 records were read.
- A server read the reader refuses ends the step with `document_action_read_failed`, and the model
  is not asked to correct it.
- Two pages of the same source bytes in one scope are cut from one extraction; each read has its
  own copy; outside the scope each read extracts.
- The chain reading: the resume cursor comes from the last page that continued the chain, a gap
  stops it, the same page twice counts once, and record fragments join across pages.

## Limitations

- The source bytes are read from storage for each page, the model's and the server's.
- A step's saved results are bounded by the orchestration result store (8 MB for one value). An
  inventory larger than that cannot be kept whole in one step's results.
- The action model's own reply covers only the pages it read. The answer step reads every page.
- Not yet measured by a test run in the deployed app.
