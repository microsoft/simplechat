# Findings of the Sixth Test Run

Version: 0.261.540
Fixed in: 0.261.540

## Issue

The sixth test run (2 December 2026, build 0.261.524) ran 86 cases: the 40 of the earlier
runs, 20 more catalog cases, 20 short tests and 6 plain requests. It recorded 169
orchestration turns: 146 completed, 18 failed, 3 asked a question, 1 could not be planned
and 1 ended after waiting. It was read from Application Insights and from the saved runs.

The 40 earlier cases scored lower than in the fifth run (17 pass against 21). The
calculation engine itself did better: 90 findings went back to calculation authors, against
345 in the fifth run, 18 calculation steps ended without a program, against 30, and the
empty-cell finding that ended 13 steps in the fifth run did not occur.

| Group | Evidence | Cause |
| --- | --- | --- |
| Earlier programs given with old dataset names | 6 steps ended on `relational_selection_invalid` on their first program, in 4 conversations. All 6 were steps whose author was given an earlier program; none of the 44 other steps ended this way | From 0.261.524 the author is given programs accepted earlier in the conversation. The planner names each source afresh every turn, and the earlier program was given as written, so its author copied a name this turn did not use. A name mismatch was not a finding that goes back to an author |
| A plan rule refused an earlier result | One turn could not be planned (`annotation_provenance_binding_invalid`, attempt 3 of 6). Its three rejected plans had no reader step | From 0.261.524 the planner is told what each earlier result is, and 60 of 100 follow-up plans read one. The rule for Word comment provenance accepted only a comments reader in the same plan, and its finding did not say which condition failed |
| One row at a time | 8 attempts of one case and 2 of another ended on a join's effective date, a running total's order or an allocation's key | Each named the first row whose cell was empty or not a date. The author corrected that row and was told the next |
| Dates read two ways | A running total refused an order column the preparation had called a date | Expressions read any ISO 8601 text that begins with a date. A join's effective dates and a running total's order accepted only the ten-character form |
| Two baselines in one conversation | 21 rows in one turn, 23 in the next, for the same definition | The second calculation read nine files and the first two, and an earlier program was given only when the file sets were equal |
| Document analysis lost every finding | 56 "required field missing" issues, 0 records, step failed twice | A finding that did not state a required field was excluded whole, while one that wrote the field as null was kept |
| Citations over a size limit | 4 attempts failed as `result_citations_too_large` | The list of an answer's citations had a size limit that refused the step. The next attempt met the same list |
| PDF layout | A report rendered as a Word file and failed as a PDF (`layout_overflow`) | The PDF renderer had one layout, a portrait page |
| Failures with no reason | A research step and an analysis step ended as `step_failed` with nothing else logged; a run waited 24 minutes on a file marked for retry with no record of the attempts | A step that returned failed, as against one that raised, logged nothing. A file attempt that ended without its file logged nothing. Six answer-check codes were dropped by the log's key list |
| Requests that took minutes in the browser | `create_conversation` took up to 178 seconds in the browser and 0.1 seconds on the server | The app was served over HTTP/1.1. A browser opens six connections to one site, and open plan streams used them |

## Root cause

Two of these came from the last change (0.261.524): what an author and the planner are told
about earlier work was added without restating it in the current turn's terms, and without
every rule that reads an input accepting an earlier result. The others were present before.

## What changed

### Earlier programs

- A program accepted earlier is restated in this turn's dataset names before its author
  sees it. A dataset is matched by its document, a table reference is one of the program's
  own table keys, and a column reference is renamed only when it is the old dataset name
  followed by one of that document's headers. The datasets are put in this turn's order.
  A program that then fails this turn's own checks is left out, and the log counts it.
- An earlier program is given when it read some of this step's sources, not only when it
  read all of them.
- A program whose dataset names differ from the preparation is told the prepared names and
  its own (`dataset_names_mismatch`), like any other finding.

### Plan rules and earlier results

- `input_producer_facts` says what produced a declared input: a step of the plan or a
  result an earlier turn kept. The Word comment provenance rule uses it, so a comments
  reader's result from an earlier turn is accepted.
- The finding names which condition failed (`problem`) and what the input must be.
- An earlier result's description carries the native section its reader read.

### Calculation engine

- A join's effective date, a running total's order and an expression read a date the same
  way: a date cell, or ISO 8601 text that begins with a date.
- An empty effective date on a left row is no value: the row matches no interval, and the
  coverage counts those rows.
- A column whose cells are not dates, or whose allocation keys are missing, is one finding
  for the column: its name, how many rows, how many are empty and the kinds of the rest.
- The log says which array of a program broke its schema.

### Document analysis, citations, files

- A finding that does not state a required field is kept with no value in that field, and
  an issue records each such field.
- An answer that cites more passages than its list holds keeps its step. The list is filled
  one citation per source in turn, and the log counts the citations left out.
- A report that does not fit a portrait page is laid out on a landscape page, then in
  smaller type. Every layout runs the same checks, so nothing is returned clipped.

### Logging

- A step that returns failed logs its failure code and the adapter's reason.
- A file attempt that ends without its file logs its code, whether it is retried and after
  how long.
- The log keeps the answer check's status codes and the schema path.

### Deployment

- Every deployer (Bicep, Terraform, Azure CLI) turns on HTTP/2 for the web app.

## Files modified

- `application/single_app/functions_orchestration_native_results.py`
- `application/single_app/functions_tabular_relational.py`
- `application/single_app/functions_orchestration_schema.py`
- `application/single_app/functions_orchestration_planner.py`
- `application/single_app/functions_orchestration_services.py`
- `application/single_app/functions_document_analysis_results.py`
- `application/single_app/functions_orchestration_result_runtime.py`
- `application/single_app/functions_office_file_renderers.py`
- `application/single_app/functions_orchestration_adapters.py`
- `application/single_app/functions_orchestration_executor.py`
- `application/single_app/functions_orchestration_rendering.py`
- `application/single_app/functions_appinsights.py`
- `deployers/bicep/modules/appService.bicep`, `appServiceNativePython.bicep`, `bicep/main.json`
- `deployers/terraform/main.tf`, `deployers/azurecli/deploy-simplechat.ps1`, `deployers/version.txt`

## Testing

- New `functional_tests/test_orchestration_run10_findings.py` (14 tests).
- Expectations that moved: the earlier-programs test in
  `test_orchestration_run9_findings.py` and the citation limit test in
  `test_orchestration_dependency_citations.py`.
- The five planner golden fixtures were recaptured. Every changed line is the calculation
  grammar's text or a line number in a planner log site.

## Not changed, and not established

- A plain request with Orchestrate on still plans a one-step run.
- Two content steps that composed a new file only from earlier results failed their answer
  check. The log now keeps the check's codes; the cause is not established.
- The research step's failure and the 24-minute wait are now logged, not fixed: their
  causes were not in the log.
- Two independent conversations can still author different programs for one question (one
  rounded before comparing and one did not).
- None of this is measured until the next run.
