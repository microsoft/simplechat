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

The action runner keeps every native report page it returns, by document, section and source
bytes. When the model's reply ends, the server reads each of those inventories from its first
record. If one stops before its last record and has a cursor to resume from, the model is handed a
typed finding instead of the step ending:

```json
{"finding": {
  "error_code": "native_inventory_continuation_pending",
  "validation_rule": "native_inventory_read_complete",
  "unfinished_inventories": [{
    "document_id": "<selected document>", "native_section": "all",
    "total_records": 94, "returned_records_from_start": 30, "pages_read": 1,
    "native_cursor": "<the resume cursor>"
  }],
  "function_calls_remaining": 58,
  "previous_reply_superseded": true
}}
```

The model then reads the rest and replies again. Its final reply is the step's findings, so
`previous_reply_superseded` tells it that the earlier reply is not kept.

The model is asked again while each reply continues at least one inventory (a new page joins it)
and function calls remain. It stops being asked when:

- every inventory it began is read through its last record; or
- a reply reads nothing more after being told (a second read of the same page is not progress);
  or
- no function call is left under the step's call limit.

In the last two cases the step completes with what was returned. The finding is recorded in the
turn ledger with outcome `ceiling`, and the answer's native coverage states how many records were
read, as before. Nothing is read by the server on the model's behalf, so every page the action
saw is a page its model read.

This is one procedure for any number of selected documents and any inventory size: each
unfinished inventory is listed with its own cursor, and a single-page inventory is the case where
the list is empty.

`functions_native_audit.native_page_chain_state` is the one reading of a page chain. It returns
whether the chain is complete, how many whole records it holds from the start, its total, the
cursor to resume from and how many pages continued it. The answer step's existing coverage check
(`_native_page_chain_progress`) now reads through it, with the same results.

### Logging

- `[ORCHESTRATION_ADAPTERS] Unfinished native inventory returned to the action.` (WARNING) for
  each finding handed to the model: `validation_code`, `unfinished_inventory_count`,
  `returned_records_from_start` and `total_records` (sums over the unfinished inventories),
  `bound_document_count`, `function_calls_started`, `function_call_limit`, and the hashed
  conversation, turn, run and step ids.
- `[ORCHESTRATION_ADAPTERS] Native inventory left unfinished by the action.` (WARNING) when the
  model is not asked again, with the same fields and `outcome` `no_progress` or
  `function_call_limit`.

Neither record carries a document id, a cursor or any record content.

## Files changed

- `application/single_app/functions_orchestration_actions.py`: native report pages are kept per
  inventory; the reply loop hands back `native_inventory_continuation_pending`.
- `application/single_app/functions_native_audit.py`: `native_page_chain_state`, with the resume
  cursor; `_native_page_chain_progress` reads through it.
- `functional_tests/test_orchestration_native_inventory_continuation.py`: new.

## Testing

`functional_tests/test_orchestration_native_inventory_continuation.py` runs the real action runner,
Semantic Kernel filters and Document Search plugin, with the model and the source doubled. The
source returns a 94-record inventory in pages of 30.

- The FAA-11 turn: checklist chunks, the first native page, then a reply. The model is handed one
  finding naming the PDF, 30 of 94 records and the cursor for record 30. It reads pages 30, 60
  and 90, and its final reply is the step's findings. The log records hold no document id, cursor
  or record text.
- A model that replies again without reading is asked once; the step keeps the 30 records and logs
  `no_progress`.
- A model that reads the first page again is not making progress.
- With no function call left, no finding is handed; `function_call_limit` is logged.
- An inventory that fits one page is not returned.
- The chain reading: the resume cursor comes from the last page that continued the chain, a gap
  stops it, the same page twice counts once, and record fragments join across pages.

## Limitations

- The model still decides how to follow the cursor. A model that reads nothing more after the
  finding ends the step with part of the document, now recorded as a ledger finding and stated in
  the answer's coverage.
- An inventory larger than the step's function-call limit allows (60 calls by default, about 14 KB
  of records per call) cannot be read whole in one step. The step's call limit is unchanged: a
  call past it ends the step as before.
- Not yet measured by a test run in the deployed app.
