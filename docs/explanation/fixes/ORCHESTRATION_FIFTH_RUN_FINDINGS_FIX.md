# Findings of the Fifth Test Run

Version: 0.261.524
Fixed in: 0.261.524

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

This narrows the difference between turns of one conversation.

### One reading of a table for every program

Each program stated for itself how to read a column: which columns write numbers with a
decimal comma, and what to do with an empty cell. Each restatement could differ. Both are
now decided once, by the calculation engine, from the table alone.

| | Before | Now |
| --- | --- | --- |
| Decimal mark | A point unless the program declared the column in `comma_decimal_columns` | Read from the whole column: where some cell can only be read with a decimal comma and none only with a point, the column is read with a comma, declared or not. A column that holds both is `mixed` and is read under neither. A column whose cells can all be read both ways is still read with a point unless declared |
| Empty cell in arithmetic, `round`, `date_diff`, `date_add` | An error the program had to guard against | No value in, no value out |
| Empty cell in a comparison with a declared number or date type | An error | False |
| Empty cell in `sum`, `min`, `max` | An error | Left out. Over cells that are all empty the result is no value, not zero |

What was left out is counted: each step's coverage lists the fields and measures that met
an empty cell and in how many rows (`empty_values`), the output does the same
(`output_empty_values`), and the author reads those counts when it reviews its result. A
field declared non-nullable still refuses no value, and the finding names the field.
`coalesce` supplies a value where the question wants one.

The author is shown each column's reading in the preparation (`column_values[].reads_as`
and `decimal_mark`), computed by the same function the engine applies when it loads the
table. The empty-value rule belongs to the calculation engine; a saved tabular
transformation, which has no coverage to report it in, keeps its error.

### A later turn reads an accepted result

The planner was offered earlier results as an alias, a kind and a completeness. Nothing
said what a result held, so a turn that needed a figure an earlier turn had calculated
could only calculate it again. Each offered result now says which capability produced it,
the question its step answered, the documents it was made from, its columns and its item
count. A step that binds to it reads exactly the data the earlier answer was written from.

Two plan rules stood in the way and are changed:

- The documents an earlier result was made from count as read by a step that reads it, so
  the plan is not told it left its selected sources unread.
- A compose step whose only inputs are earlier results reads no table itself, so a tabular
  requirement on it is removed instead of refused.

Whether to read the earlier result or calculate again is the planner's decision. Nothing
forces it.

What the planner is shown about earlier results is held to 24 KB in all. The newest results
are described in full first; one that does not fit keeps what produced it and says its
details are not listed. The documents behind each result are kept whole on the server for
the first rule above, whatever is shown.

### Findings the evidence check left out

A proposed finding that cites no passage, whose quoted passage is not where it was cited, or
whose cited passage is not available, is left out. That is the evidence check's result. The
analysis is `valid` when every source was read and nothing else is open, and the left-out
findings are not listed in the report. Their count stays in the validation record and the log.

Still partial, as before: a finding that is not well formed (its identity, values, status,
issues or caveats), because a partial result is what sends that window back to be repaired;
a disagreement between source windows; a replayed identity that conflicts; and a source that
was not read.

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
- A calculation's coverage carries `empty_values` for a step, `output_empty_values`, and
  `comma_decimal_columns_read_from_the_table` for a source.
- The log keeps the values of `refusal_kind`, `filtered_categories`, `review_outcome`,
  `release_outcome`, `checkpoint_stage` and `message_role`.

### Files modified

`functions_tabular_transformations.py`, `functions_tabular_relational.py`,
`functions_tabular_merge.py`, `functions_orchestration_services.py`,
`functions_orchestration_planner.py`, `route_backend_orchestration.py`,
`functional_tests/cosmos_response_boundaries.json`,
`functions_orchestration_native_results.py`, `functions_document_analysis_results.py`,
`functions_orchestration_analysis_results.py`, `functions_orchestration_adapters.py`,
`functions_orchestration_schema.py`, `functions_orchestration_composition.py`,
`functions_orchestration_rendering.py`, `functions_appinsights.py`,
`OrchestrationPlanCard.tsx`, `config.py`.

### Tests

New: `functional_tests/test_orchestration_run9_findings.py` (11 tests). Expectations moved in
`test_document_analysis_final_results.py`, `test_document_analysis_evidence_matching.py`,
`test_document_analysis_observation_identity.py`, `test_orchestration_run6_findings.py`,
`test_orchestration_available_information.py`, `test_orchestration_services.py`,
`test_orchestration_retained_analysis_publication.py`,
`test_orchestration_workflow_results_aliases.py`,
`test_tabular_formatted_numbers_and_column_profile.py` and
`test_tabular_relational_calculations.py`.

Tests that need a partial analysis now get one from a malformed finding, or from two findings
with one identity that disagree, because a finding the evidence check leaves out no longer
makes one.

The five planner golden fixtures (`orchestration_workflow_*_off_golden.json`) were recaptured.
Every changed line is one of three deliberate changes: the sentence that describes
`retained_results` in the planner prompt, the calculation grammar in the capability contract,
and line numbers of `functions_orchestration_schema.py` in planner log sites. Each test
records this in its header.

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
- **The same question in two conversations giving two figures.** The table reading and the
  empty-value rule are now the same everywhere. Which rows a program counts is still the
  author's choice, and it is not given another conversation's program.
- **Column types.** A column's reading (`number`, `date`, `text`, `boolean`, `mixed`) is
  shown to the author and is not enforced: a measure still declares what it reads a column
  as, and a field its type.
- **Sources behind an earlier result** count as read at planning. The note under an answer
  that lists selected sources it did not use is not changed.
