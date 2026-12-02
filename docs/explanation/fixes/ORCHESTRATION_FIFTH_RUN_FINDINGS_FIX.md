# Findings of the Fifth Test Run

Version: 0.261.523
Fixed in: 0.261.523

## Issue

The fifth test run of the same 40 cases (1 December 2026, build 0.261.514) recorded 121
orchestration turns in 38 conversations: 104 completed and 17 failed. It was read from
Application Insights and from the saved runs. What it showed:

| Group | Evidence | Cause |
| --- | --- | --- |
| A calculation's program | 88 authoring steps, 59 accepted. All 29 that failed ended on a finding the author had already been given | The most frequent finding (83 of 345) said a number could not be read and did not say which field, which column or how many rows |
| Two turns of one conversation give two figures for the same thing | Reported on several cases | Every calculation is authored from nothing. The author never saw the program accepted for the question before it |
| An analysis labelled partial | One analysis proposed 117 findings and kept 99; every source was read | A finding the evidence check left out counted as unfinished work |
| A deck written from a finished report failed | 1 turn (`result_tabular_sources_incomplete`), both attempts | The plan rule looked through the report to the tables behind it and required the deck to declare them; the deck holds only the report |
| A file step waited 49 minutes | 1 turn | The commit of the file took 95 seconds on a lease of 120 that is renewed only below half. The commit was refused as a conflict with the file already written, and the run waited on that output until its deadline |
| The approval card appears in the middle of a turn | Reported twice | The card hid its controls only while the server was planning, not once the server had marked the run running |
| The derived tabular requirement did not apply | 13 planner corrections for `tabular_requirement_sources_invalid` | Not established: the record did not say which case each was |
| Values of new log fields missing | `refusal_kind`, `review_outcome` and four others logged as a length only | The fields were not on the list of server codes the log keeps |

## Root cause and change

### What a calculation's author is told

| Before | Now |
| --- | --- |
| "A numeric value is empty or boolean", with the step | The field, its type, whether it may be empty, the columns it reads, which operand, and how many rows of how many the step refused |
| An empty cell in a number or date field was an error | An empty cell is no value. A field that may be empty takes it; a field declared non-nullable still refuses it and says so |
| Two faults in two fields of one step were one finding | The field is part of the finding, so the second is new and is returned |

The names are the author's own and go only to the author. The log keeps counts and positions.

### One conversation, one way to count

A calculation's author is given up to three programs accepted earlier in the conversation over
the same sources, each with the question it answered, and is told that a figure this question
shares with an earlier one must come out the same. The programs are read from the records
their own steps saved. If they cannot be read the calculation goes on without them.

This narrows the difference between turns of one conversation. It does nothing for two
separate conversations asked the same question.

### Findings the evidence check left out

A proposed finding whose quoted passage is not where it was cited, or that is not well formed,
is left out. That is the check's result. The analysis is `valid` when every source was read
and nothing else is open, and the left-out findings are not listed in the report. Their count
stays in the validation record and the log. A disagreement between source windows, a replayed
identity that conflicts and a source that was not read still make an analysis partial.

An analysis with no public-values projection now gives its findings as `records` where the plan
declared that output. Before, the step failed and everything after it was skipped.

### A step that reads only a composed result

The plan rule no longer looks through a compose step to the tables behind it, and a tabular
requirement on a step whose every input is a composed result is removed. A composer contract
failure that the same inputs cannot meet (`result_tabular_sources_incomplete`,
`result_tabular_records_incomplete`, `result_tabular_calculation_incomplete`) is marked as
repeating, so the server does not start the same attempt again.

### The file commit

The commit renews its lease before it starts, so it begins with a whole one.

### The approval card

The card hides its approval controls while the saved question says the server is planning or
running.

### Records added

- `tabular_requirement_sources_invalid` carries `named_document_count`,
  `upstream_document_count`, `named_and_read_count`, `upstream_producer_count` and
  `upstream_search_without_documents`.
- An evaluation finding carries `unreadable_value_count` and `value_count`.
- "Calculation author given earlier accepted programs." with `established_program_count`, and
  "Earlier accepted programs could not be read."
- The log keeps the values of `refusal_kind`, `filtered_categories`, `review_outcome`,
  `release_outcome`, `checkpoint_stage` and `message_role`.

### Files modified

`functions_tabular_transformations.py`, `functions_tabular_relational.py`,
`functions_orchestration_native_results.py`, `functions_document_analysis_results.py`,
`functions_orchestration_analysis_results.py`, `functions_orchestration_adapters.py`,
`functions_orchestration_schema.py`, `functions_orchestration_composition.py`,
`functions_orchestration_rendering.py`, `functions_appinsights.py`,
`OrchestrationPlanCard.tsx`, `config.py`.

### Tests

New: `functional_tests/test_orchestration_run9_findings.py` (8 tests). Expectations moved in
`test_document_analysis_final_results.py`, `test_document_analysis_evidence_matching.py`,
`test_document_analysis_observation_identity.py`, `test_orchestration_run6_findings.py` and
`test_tabular_relational_calculations.py`.

## Validation

The targeted test files pass. None of this is measured until the next run of the 40 cases on a
build that has it.

Not changed, and why:

- **Second attempts for a calculation.** 7 of 21 completed the turn, so they stay.
- **How long a run waits on an output it cannot get.** Only the lease that caused the conflict
  is changed. A run still waits to its deadline if a commit conflicts for another reason, and
  the log does not say what a waiting run waits on.
- **The derived tabular requirement.** One case is fixed (a step reading only composed
  results). Why it did not apply in the other turns is not known; the counts above are there to
  show it in the next run.
- **The web search model's rate limit** (1 turn). The deployment's quota.
- **The same question in two conversations giving two figures.** The author is a model and is
  not given another conversation's program.
