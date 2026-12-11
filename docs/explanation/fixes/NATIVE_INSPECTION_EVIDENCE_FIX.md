# Native inspection evidence kept as data, not dumped into the answer

Fixed/Implemented in version: **1.0.180**.
Application version: `application/single_app/config.py`.
Dependencies: the native audit contract, the orchestration results service (records-v1
outputs), compose and render_file. No setting, route, browser asset, dependency or storage
change is introduced.

## Issue

In the 22nd orchestration test run, answers to native document inspections (slide decks,
workbooks and PDFs inspected through `get_document_accessibility_report`) were mostly a raw
table. After the model's explanation, the server appended **every** inspected fact as a row,
and each value was its JSON encoding. A slide-deck inspection answer was 149,217 characters, of
which the model's own explanation was 2,945. Its 533 rows showed values such as
`{"alt_text":"","is_decorative":false,"native_fields":{...}}`, which a reader cannot use and
which pushed the explanation out of view. Workbook inspections were 43,000–48,000 characters
for a 3,700–6,000 character explanation.

## Root cause

The native audit contract had one way to show its evidence: `render_native_audit(contract)`
wrote all facts, each value through `json.dumps`, after the answer. The table was the only
place the evidence lived, so it could not be shortened without losing it. The plan had no
other place to keep the facts, and nothing let a user ask for them as a file.

## Design

The evidence is data the answer uses, not a file made for the user.

1. **The answer cites the facts it relies on.** The preparation shape is now
   `native-audit-answer-v6`: `{native_claims, cited_facts, answer}`. `cited_facts` is a list of
   at most 40 fact ids, each once, each a fact of the contract. A wrong list is refused back to
   the model with a typed code: `native_answer_cited_facts_invalid`,
   `native_answer_cited_fact_unknown` or `native_answer_cited_facts_too_many`.
2. **The server's evidence section is short and readable.** After the answer it writes:
   - the meaning of the states;
   - a summary per file: records reviewed and whether coverage is complete, then facts by state
     (for example `533 facts (267 present, 133 present but empty, 133 absent)`);
   - a table of only the cited facts, values written by type: text in quotation marks, so an
     empty value stays visible, yes/no for booleans, lists as their items, objects as
     `name: value` members, and `—` for a missing value;
   - one sentence saying how many records are kept and that they can be exported as a CSV on
     request;
   - the citations and limitations, as before.
3. **Every record is kept with the answer.** When a compose step reads a native inspection, it
   also stores the records-v1 output `native_evidence`, with columns the server fixes:
   `fact_id`, `file`, `location`, `field`, `state`, `reason`, `value` (exact text, or readable
   text for other types), `exact_value_json` and `value_sha256`. Coverage records are included
   with no fact id. `exact_value_json` hashes back to the fact's `value_sha256`. The output has
   the answer's completeness and coverage. It is not a file.
4. **A CSV only on request, through a normal render step.** A plan that must export the
   evidence declares `{"name":"native_evidence","kind":"records-v1"}` beside the answer (the
   server fills the columns) and binds a normal `render_file` step to it. A later turn finds the
   kept output among its retained results and does the same. No file rule changes: the render
   step passes every check any render step passes.

The claim check masks every row the section could show, because which rows appear depends on
`cited_facts`.

### Build-time checks

| Check | Result |
| --- | --- |
| Does a later planner see the kept output? | Yes. `discover_result_aliases` offers every output of a task result, with its name, item count and columns, so `native_evidence` is offered with no planner change. |
| What happens to a run saved mid-check under v5? | A saved completeness state from an earlier answer contract cannot be rendered again. It is restarted: the answer is written again from the same retained inputs, with no new source reads. The explicit retry path did this already; the in-flight path now does too (`native_audit_answer_contract_changed`). |
| Result store size limit | The budget is `max_generated_chat_artifact_size_mb` (500 MB by default). The largest saved run 22 evidence set is about 300 KB as records. |
| Declared but not kept | A plan that declares `native_evidence` on a compose step that read no native inspection fails with `result_output_missing`, rule `native_evidence_unavailable`, rather than an empty output. |

## Files modified

| File | Change |
| --- | --- |
| `functions_native_audit.py` | v6 answer shape and cited-fact checks; readable values; summary per file; cited-row table; `native_evidence_records`; `native_audit_server_texts`; fixed evidence columns. |
| `functions_orchestration_composition.py` | Keeps `native_evidence` beside the answer; refuses a declared output with no inspection; restarts a check saved under an earlier answer contract; masks every possible row. |
| `functions_orchestration_result_runtime.py` | A compose task result may carry `native_evidence`. |
| `functions_orchestration_executor.py` | Narrative readiness reads only the outputs the plan step declares. |
| `functions_orchestration_schema.py` | Fills the evidence columns; refuses any other shape (`native_evidence_output_invalid`) and an evidence output with no answer. |
| `functions_orchestration_registry.py` | The compose description says how to export the kept evidence. |

## Testing

- `functional_tests/test_native_audit_evidence_records.py` (new): values by type, coverage text,
  the answer bound for a 533-fact contract, rows the claim check masks, records hashing back to
  the facts, cited-fact refusals, a plan exporting the evidence through `render_file`, the
  evidence output's fixed shape, and compose results allowed to keep it.
- `test_native_audit_answer_delivery.py`: through HTTP, the answer step keeps every record as
  `native_evidence`; a check saved under `native-audit-answer-v5` is written again on retry.
- Updated for the v6 shape: `test_native_audit_reliability.py`,
  `test_native_inspection_request_contract.py`, `test_native_document_fidelity_http.py`,
  `test_native_document_fidelity_pipeline.py`, `test_orchestration_document_action_end_to_end.py`,
  `test_orchestration_document_loader_reliability.py`, `ui_tests/test_v2_chat_table_layout.py`.
- The five planner golden fixtures were recaptured: only the compose description and schema
  line numbers changed. The Cosmos boundary review reports 0 gaps.

## Validation: before and after

Measured on the saved run 22 answers. "Before" is the saved answer. "After" is the model's
saved explanation plus the new section, with 15 cited facts of median length, and with the
most the answer can show (the 40 longest facts).

| Saved turn | Facts | Before | After, 15 cited | After, 40 longest |
| --- | ---: | ---: | ---: | ---: |
| Slide deck inspection (NASA-16, turn 3) | 533 | 149,217 | about 5,000 | about 30,100 |
| Workbook inspection (FAA-11, turn 1) | 309 | 43,870 | about 5,900 | about 15,700 |
| Workbook inspection (FAA-11, turn 4) | 309 | 46,182 | about 8,200 | about 18,000 |

The slide-deck answer goes from 149,217 characters to about 5,000 (97% smaller), with every
record still kept, about 280 KB as a CSV.

## Limitations

- The model chooses which facts to cite. A fact it does not cite is still in the kept records
  and in the summary counts, and the review policy says so.
- An answer saved before 1.0.180 keeps its full table.
- Not verified on the deployed beta yet: one inspection turn, then a request to export the
  evidence as a CSV.
