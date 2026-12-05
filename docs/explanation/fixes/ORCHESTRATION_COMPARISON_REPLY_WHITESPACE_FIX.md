# A Document Comparison Whose Reply Ends With a Line Break

Version: 1.0.16
Fixed in: 1.0.16

## Issue

In Orchestrate, a `document_compare` step failed when a pairwise comparison reply started or
ended with a space or a line break. The step ended as `step_failed` ("The internal comparison
result could not be completed.") before any comparison or report was saved. The log record
"Internal document comparison failed." named `ResultContractError`, and the executor's record
of the failed step carried the execution code `result_identity_invalid`.

It was found while building 1.0.13 (the rules for analysis and comparison reports and their
Word and PDF files): with that change's harness fixtures, a compare step whose pairwise reply
ended with a line break failed this way. A model reply may end with a line break at any time,
so any comparison could fail on it.

## Root cause

- The answer model call (`invoke_prompt`, built in `functions_orchestration_execution.py`)
  returns a reply's text as the model wrote it. `extract_chat_completion_response_text`
  (`model_endpoint_clients.py`) does not trim it; only a reply with no text is refused.
- The comparison that orchestration runs (`run_document_comparison(...,
  result_version='comparison-v1')`, `_run_internal_document_comparison` in
  `functions_document_comparison.py`, called by `run_document_compare` in
  `functions_orchestration_adapters.py`) kept each pairwise reply as written, as the `text` of
  one item of its `comparison` value. With one target the report was that text. With several,
  the report was the reply that reduced them, also as written.
- The saved `comparison-v1` value's contract (`_validate_value` in
  `functions_orchestration_results.py`) checks each item's text with `identifier`
  (`functions_orchestration_result_contracts.py`), which refuses a text with a space at either
  end. So `persist_comparison_result` could not save the result, and the step failed.
- The other comparison paths in the same file, and document analysis, already keep each reply
  without the space around it (`str(invoke_prompt(...) or '').strip()`). The comparison-v1
  path was the one that did not.

## What changed

### The reply is trimmed where it becomes the comparison's text

- New `_comparison_text(reply)` in `functions_document_comparison.py`: a reply's text without
  the spaces and line breaks around it, or `None` when the reply has no text.
- The comparison-v1 path takes each pairwise reply, and the reduction reply, through it where
  the reply becomes its text. A reply with no text fails its target
  (`pairwise_comparison_unavailable`) or the reduction (`comparison_reduction_unavailable`),
  as before.
- The report stays consistent with the items. With one target it is that target's item text.
  With several it is the reduction's text, trimmed the same way. The reduction's prompt reads
  each target's kept text. The note a partial result adds still follows the report after one
  blank line.

### The contract is unchanged

The other way to fix this was to stop checking an item's text as an identifier. It was not
taken, because the contract is checked twice: when a result is saved, and every time it is
read (`read_value` and `iter_value_bytes` in `functions_orchestration_results.py`), including
when a run is recovered or continued and its saved results are read again.

- Every comparison saved so far passed the contract, so every saved item text already has no
  space at its ends. Saved runs, and their recovery, read exactly as before.
- A result saved by this version also passes the earlier contract, so a worker still on an
  earlier version, or a run recovered there, reads it too. A looser contract would have let
  new results hold texts that an earlier reader refuses.

No log record, setting, prompt or result contract changed.

### Files

- `application/single_app/functions_document_comparison.py`
- `application/single_app/config.py`
- `functional_tests/test_orchestration_comparison_reply_whitespace.py` (new)
- `docs/explanation/release_notes.md` and the release notes pages

## Testing

New `functional_tests/test_orchestration_comparison_reply_whitespace.py` (8 tests). Every
run goes through the real harness (claim, executor and adapters), the production model call
with a doubled model client, the real comparison producer, the real result store read again
through a second service, and the real renderer and download. Only source, model and storage
I/O are doubled.

- One target, whose pairwise reply ends with a line break, has a space and line breaks at
  both ends, or ends with a carriage return and a line break (3 cases). The comparison step
  and the run complete. The item and the report are the reply's text without the space around
  it, the report's Markdown file holds that text, and the pairwise call was made once.
- Two targets, with spaces and line breaks around both pairwise replies and around the
  reduction reply. Both items and the report are trimmed, and the reduction read each
  target's kept text.
- A target whose stored file name has a space at its start, or a tab, a space and a line break
  at its ends (2 cases). The comparison completes, and the item names the target
  `target-1.txt`.
- The contract is unchanged. The saved comparison passes it, and the same value with a line
  break or a space at the end of an item's text is refused with `result_identity_invalid`.
- The version check.

Against the code before the fix, the 6 tests of replies, the contract and the version fail. In
the five harness cases the compare step fails with `step_failed` and the execution code
`result_identity_invalid`, raised by `identifier` from `_validate_value` while
`persist_comparison_result` saves the result. The 2 target-name cases pass there as well,
because the analysis already trims a target's name. They pin that, since the comparison
relies on it.

The 30 existing test files that name the comparison producer, its adapter, its saved results
or the `comparison-v1` contract pass unchanged, one pytest process per file. They include:

- `test_orchestration_reason_render_pipeline.py`
- `test_orchestration_internal_analysis.py`
- `test_orchestration_analysis_compare_citations.py`
- `test_document_comparison_source_citations.py`
- `test_document_actions_and_comparison_feature.py`
- `test_document_action_token_usage_aggregation.py`
- `test_document_action_debug_logging.py`
- `test_document_action_phase_progress_status.py`
- `test_document_source_scope_identity.py`
- `test_mixed_source_hardening.py`
- `test_cross_format_compare_workflow.py`
- `test_chat_thoughts_completed_progress_summary.py`
- `test_orchestration_invoke_prompt_contract.py`
- `test_orchestration_run8_findings.py`
- `test_orchestration_open_items_76_87.py`
- `test_orchestration_result_contracts.py` and `test_orchestration_results.py`
- `test_workflow_chat_execution.py` and `test_workflow_plan_replay_freeze.py`

After Development 1.0.9 was merged in, the new file and the comparison pipeline,
internal analysis and comparison citation tests pass again.

The changed module has no owner in the Cosmos response boundary inventory, and the checker
reports no review gaps.

## Validation

| | Before | After |
| --- | --- | --- |
| One target, pairwise reply ending with a line break | Step failed (`result_identity_invalid`), no report | Step completed; the item and the report are the reply's text without the line break |
| Several targets, replies with spaces or line breaks around them | Step failed | Step completed; each item and the report trimmed |
| A reply with no text | That target, or the reduction, fails | Unchanged |
| Saved comparisons, and runs recovered with them | Read under the contract | Read under the same contract |

## Not changed

- The older comparison paths (the chat document actions and the evidence comparison) already
  trimmed their replies and are unchanged.
- A comparison item's target name (`right_document_name`) is still checked as an identifier.
  It needs no change. Uploads keep a file's name as sent, but the comparison takes the name
  from the target's analysis, which trims it (`_resolve_document_file_name` and
  `_resolve_document_name` in `functions_document_analysis.py`). So a stored name with a space
  at its ends is compared under its trimmed name, as the new test shows.
