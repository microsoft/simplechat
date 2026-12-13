# Answer Written After the Turn's Files Fix

Version: 1.0.87
Fixed in: 1.0.87

## Issue

In test run 18A, on 1.0.64, an answer that confirms an export said the files were not ready
while the same turn made them.

- **FAA-02, turn 3, attempt 3.** The answer said "the export operation has not run, so the CSV
  files are not ready". The same message then listed both CSV files as ready (12 and 113 rows),
  and the run's generated files held both.
- **FAA-02, turn 3, attempts 1 and 2.** The confirmation step, `prepare_export_confirmation`,
  failed its answer check with `completeness_incomplete`: the check found the files not made.
- **TRIB-04, turn 4, attempts 1 and 2.** The same pattern.

## Root cause

Two causes, both in how an answer step learned about the turn's files.

1. **Order.** A compiled plan runs its steps in a stable dependency order: a step runs as soon
   as what it reads is ready, in the order the planner listed the steps. A confirmation answer
   that does not read the export steps' results was listed before them, so it ran first. When it
   was written, no file existed yet, and the run's record showed the export steps as not run.
2. **What the answer step was given.** Each step runs on its own copy of the run's context, in
   which `artifacts` collects only that step's own files and starts empty. The answer step and
   its answer check read `artifacts` for the run's files, so they were never given any file,
   even one an earlier step had made. The writing model was told nothing about the files, and
   the check's list of files the run had made was always empty.

## Technical details

### Files modified

- `application/single_app/functions_orchestration_schema.py`: `answer_after_independent_files`
  runs the answer step (the step `final_response` selects) after every `render_file` step that
  neither reads the answer nor reads a step computed from it. The answer moves to just after the
  last such render step; the steps computed from it move with it, in their order, and every other
  step keeps its place, so every declared dependency is kept. A render step that reads the answer
  (the answer saved as a file) still runs after it. `validate_dependency_plan` applies it after the
  dependency order, before workflow proposals are moved first. The executor validates the saved
  plan again before it runs, so a plan saved before 1.0.87 runs in the new order as well.
- `application/single_app/functions_orchestration_executor.py`: a step's own context
  (`_dependency_adapter_context`) carries `run_files`, a copy of the files earlier steps of the run
  made. Its `artifacts` list still collects only the step's own files.
- `application/single_app/functions_orchestration_composition.py`: `_run_files` returns the run's
  files from a step's context (`run_files`) or from the run's context (`artifacts`, which the check
  of a retained final answer reads). The answer step's guidance, the files the answer check is
  told the run delivers, and the run's record all read it.
- `application/single_app/functions_orchestration_deliverables.py`: `compose_deliverable_guidance`
  takes `files`, the render steps' committed file cards. An answer step is told which files the
  run has already made, with each file's name, format and row count, and that each is listed with
  its download link after the answer. The guidance is built from the typed results only.
- `application/single_app/config.py`: version 1.0.87.

### Tests

- `functional_tests/test_orchestration_answer_after_files_order.py`: the ordering on the FAA-02
  shape, a render step that reads the answer, steps computed from the answer, plans whose order
  stays as it was, proposals still first; the guidance for made files; and a step's context
  carrying the run's files without sharing the run's list.
- `functional_tests/test_orchestration_answer_after_files.py`: through the headless harness, a plan
  that lists its confirmation before its CSV export compiles with the export first, makes the CSV,
  and writes the confirmation with the made file in its guidance.

- `functional_tests/test_orchestration_v2_plan_backend.py` and
  `functional_tests/test_orchestration_workflow_results_answer.py`: two existing tests assumed the
  answer ran before a file step that does not read it. One now finds the file step by its id; the
  other gives its offline model replies in the new run order (the draft the file is saved from,
  then the answer). What each test checks is unchanged.

### Impact

- An answer step listed before independent export steps now runs after them. A turn takes no
  longer: the same steps run, in a different order.
- The answer check now sees the files the run made before the answer, so an answer that refers to
  them is not held incomplete for a file that exists.
- A file rendered from the answer itself is still made after the answer. Its step is listed in the
  run's record, and the answer step's own guidance says a later step saves it.

## Validation

- Before: the confirmation ran before the export steps and was given no files; it said the files
  were not ready, or its check failed because they were not made yet.
- After: the export steps run first, and the confirmation is written with the made files named in
  its guidance and in its check's evidence.
- The new tests pass, and the orchestration tests for deliverables, the dependency runtime, the
  harness execution path, the answer check and workflow proposals were run against the change.
