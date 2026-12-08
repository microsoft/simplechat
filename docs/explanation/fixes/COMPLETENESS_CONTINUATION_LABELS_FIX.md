# Completeness Check Continuation Labels Fix

## Header

- **Title:** The completeness check no longer ends on its own `continuation_invalid` refusal
- **Version:** 1.0.109
- **Issue:** In run 20 of the beta test, the claim-by-claim answer check refused its own labeling reply 21 times under `completeness_report_invalid` / `continuation_invalid`. Each refusal was asked again once (`report_repair_count` 0, then 1). The repair repeated the mistake, so the step ended in `completeness_unavailable`. TRIB-11 lost three runs, and the person saw "I couldn't finish checking the prepared answer. Your progress is saved." TRE-08 t3 lost one run. OAGT-07 t1 recovered inside its run after two step failures.
- **Root cause:** There were two causes, one on each side.
  - **Server:** the server's block split put a list item's later lines in a paragraph of their own. Markdown renders those lines as the rest of the item. A continuation the labeler correctly gave such a line was refused.
  - **Labeler:** the labels' response format offered `continuation` to every unit, including a unit that begins its own paragraph, list item, heading or table cell. The labeler was told the block rule only in words. It was never shown which units begin a block.
  - **Repair:** the repair call was told only the general rule, never which units broke it. So it repeated the same labels.

## Measurement

The check saves its record after each finished call. It saves no labeling reply that it refuses, and a step that fails saves no candidate answer. Telemetry carries only the closed rule. So the refused labels themselves cannot be read back.

The measurement therefore reads the answers the same requests delivered (read-only, through the run and message routes), numbers them with the server's `number_answer`, and compares each block boundary with how the Markdown renders. The cases are identified by the SHA-256 of their conversation, matched against the telemetry's conversation hash.

| Case | Refusals (telemetry) | Shape in the delivered answer | Which side is wrong |
|---|---|---|---|
| OAGT-07 t1 | 3 first attempts, 2 repairs; recovered in the run | A list item ends "calculated from the first and final valid retrieved SOC samples:" with a hard line break. The formula follows on the next, indented line. The server made the formula a paragraph of its own (a new block); Markdown renders it inside the item. | **Server.** The formula is the rest of the item's statement, so `continuation` was right and the server refused it. |
| TRIB-11 t1, t4 | 7 first attempts, 7 repairs; 3 runs failed | A table row holds code spans with pipes (`` `Internal discussion | not released` ``). GFM and the app's renderer both divide the row at those pipes into 6 cells under a 4-column header. Read as text, the labeler sees one cell and continues it into the next. The first check's findings in t1 also show the Priority cells "1", "2", "3" and "6" read as statements of their own, so each table cell was its own unit. | **Labeler.** The server's cells match the rendered table. A cell begins a block, and nothing in the format said so. |
| TRE-08 t3 | 1 first attempt, 1 repair; the turn was then lost to a provider throttle (group B) | The failing candidate is not saved, and the delivered a2 answer has no list-item line break or spilled table row. | **Not determinable** from saved data. The format fix applies either way. |

These three cases account for the 21 records. Over the same 48 hours of telemetry, 22 other conversations logged 88 more refusals under the same rule, so the failure is common and not specific to these cases.

## Technical Details

### Files modified

- `application/single_app/functions_claim_check.py`
- `application/single_app/functions_task_completeness.py` (one closed diagnostic key)
- `application/single_app/config.py` (`VERSION = "1.0.109"`)
- `functional_tests/test_orchestration_continuation_labels.py` (new)

### Code changes

1. **Block split (`_blocks`, `_spans`, `_markdown_empties`).** A line right after a list item's line, with no blank line between, that starts no block of its own (a heading, fence, table, thematic break, quote or another item) is the rest of that item. The item keeps those lines in `more`, and their units share the item's block. The empty-structure check reads them as the item's content.
2. **Typed label format (`labels_response_format`, `continues`).** `continues(unit, before)` is the one rule for whether a unit may continue the unit before it: the same block, and neither unit is a chart or image the server places. The format now takes `previous`. A unit that begins its block refers to a new `opening` definition, whose roles leave out `continuation`. With strict structured output, the labeler cannot produce the label the server refuses.
3. **Typed finding (`normalize_labels`, `reply_problem`).** `normalize_labels` reads the whole reply and collects every unit labeled `continuation` that `continues` rejects. It then raises once, with these details:
   - `continuation_unit_count`;
   - `units`, a list of `{unit, block, before, before_block, before_placed}`, where `before` is `""` and `before_block` is `0` for the answer's first unit.

   `reply_problem` passes `units` to the labeling call that is made again. `REPLY_PROBLEMS["continuation_invalid"]` says what each field is. The repair can then relabel exactly those units.
4. **Version.** `CLAIM_CHECK_VERSION` is 7. Answers are numbered in different blocks, so a record saved under version 6 is not resumed.
5. **Diagnostic.** `continuation_unit_count` is logged with the check's other closed fields. The units are not logged.

There are no word lists, no keyword matching and no expressions over model text. The rule is one typed predicate over the server's own numbering, used by both the format and the refusal.

### Impact

- An answer whose list items wrap or break lines keeps each item's statement together.
- A labeling reply can no longer call a unit that begins a block a continuation where the provider enforces the format. Where it still does, the repair is told exactly which units to change.
- Existing saved claim-check records are re-run once under version 7.

## Validation

### Tests

- `functional_tests/test_orchestration_continuation_labels.py` (new):
  - rebuilds the OAGT-07 list shape and the TRIB-11 table shape;
  - checks each unit's `$ref` in the format;
  - checks that the refusal names every offending unit with the unit before it and both blocks;
  - checks that one repair given those units finishes the check.
- Existing files, one pytest process each, all passing:
  - `test_orchestration_claim_check.py` (14)
  - `test_task_completeness_engine.py` (57)
  - `test_orchestration_answer_check_caveats.py` (8)
  - `test_orchestration_answer_redesign.py` (20)
  - `test_orchestration_contradictions_delivered.py` (10)
  - `test_orchestration_existing_workflow_answer.py` (14)
  - `test_orchestration_gather_again_new_gather.py` (7)
  - `test_orchestration_prepared_file_content_check.py` (20)
  - `test_orchestration_stated_gaps_gather_again.py` (6)
  - `test_orchestration_workflow_proposal_answer_outcome.py` (26)
  - `test_orchestration_failure_telemetry.py` (61)

### Before and after

| | Before | After |
|---|---|---|
| Formula on the line after a list item | Its own block; `continuation` refused | The item's block; `continuation` used |
| Cell of a row that code-span pipes divided | `continuation` offered, then refused | `continuation` not offered |
| Repair told | The general rule | The rule, plus each offending unit, the unit before it and both blocks |
| Refusal | Raised at the first offending unit | Raised once, naming every offending unit |

### Limitations

- The refused labeling replies of run 20 are not stored, so the TRIB-11 cause is inferred from the delivered answers and the first check's findings, not read from the refused reply.
- A table cell holding a code span with a pipe is still divided as GFM and the renderer divide it, so the person sees the row's extra cells dropped. The answer step writes that row, and this fix does not change it.
