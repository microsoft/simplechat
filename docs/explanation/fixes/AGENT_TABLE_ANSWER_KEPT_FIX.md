# Agent Table Answer Kept Fix

Fixed/Implemented in version: **1.0.371**

The application version is recorded in `application/single_app/config.py`.

## Issue

In agent mode, a question about a whole table could be answered with one line about a background
job, even when the table had 3 rows and the agent had already read it and written an answer. The
next question could then fail as well: the agent said it had no document and asked for one to be
selected.

Three saved turns from the run 27 test conversations show it:

| Turn | Tables given to a job | Saved reply before | Now |
|---|---|---|---|
| NASA-02 turn 1 | One, 3 rows | A line saying a job had started | No job starts; the agent's answer is the reply |
| NASA-03 turn 2 | Two, 4 and 8 rows | The same line, after seven tool calls and 32 seconds of writing. It named only the 4 rows | No job starts; the agent's answer is the reply |
| NASA-03 turn 3 | None: nothing was read | The agent asked for a document to be selected | Turn 2's tables were read, so its answer is in the history. Had they been left to a job, they would be read again |

## Root cause

Three separate faults met in these turns.

1. **The size of the table was never looked at.** The request read says that a question wants an
   analysis covering every row. That alone started a background run. The job system and
   orchestration's table step both use measured limits (500 rows or 75 batches by default), and
   this path did not.
2. **The job's status replaced the reply.** The two chat routes and a resumed agent turn each set
   the reply to the status text. With several runs only the first was named.
3. **A queued run was saved as a completed read.** The conversation keeps how each source was
   read, so a later turn knows whether to read it again. With "completed" saved, the check that
   forces a new read did not apply, and a turn could go ahead with no source at all.

## Technical details

### The rule

An analysis with no file asked for is the reply itself. Up to the inline limits the table is read
in the turn and the reply is written from it. A background run starts only past those limits, and
its status follows the reply.

`_tabular_analysis_answered_in_turn` decides it once, from the run's task type, the measured rows
and the batches those rows need. Two places use it: the preflight that queues a run from the
source, and the step after the tools have run, which could queue one from a partial read.

What it does not decide:

- **A requested file.** A CSV of every row, or one written result per row, is made by a run at any
  table size, as before. The run's rows are generated and checked batch by batch, which the reply
  cannot do. The reply is now kept beside the file.
- **An Analyze document action or a workflow task.** Each follows its run to the end.

### Files modified

| File | Change |
|---|---|
| `functions_tabular_generated_outputs.py` | `_tabular_analysis_answered_in_turn`, used by `maybe_queue_direct_tabular_generated_output` and `maybe_create_tabular_generated_output`; the batch estimate counts wide rows by size, as the queue does; a source left to a run returns `pending`, and one whose run could not start returns `failed`; the reply model is told the application adds the status. |
| `functions_mixed_source_orchestration.py` | `execute_tabular_evidence_sources` keeps the status a source returns, marks a pending one as not terminal and logs `tabular_pending_count`. |
| `route_backend_chats.py` | `note_tabular_background_work` adds the status after the reply in both chat routes and in a resumed turn. Every run is named. |

### Readers of what changed

| Changed | Readers |
|---|---|
| A source's `status` | The coverage ledger and its telemetry, the evidence hand-off's instruction, the message's evidence status, and the conversation's saved source references, which decide whether the next turn reads the source again. |
| The saved reply | Citation tracking, the web search and owed-file notes (added after the status), content screening, the chat notification's preview, and later turns' history. |
| The run's metadata | Unchanged. The background card, **Answer in chat instead** and the owed-file outcome read it as before. |

## Limits

- A table past the limits still gets its full analysis only as a file when the run ends. The reply
  has what the agent read itself.
- The evidence label on a reply that left a source to a run reads **Evidence is still pending**, or
  **Partial document evidence** beside other sources. It describes that reply and does not change
  when the run ends.
- No setting was added. `tabular_generated_output_inline_max_rows` and
  `tabular_generated_output_inline_max_batches` decide, as they do elsewhere.

## Validation

`functional_tests/test_agent_table_answer_kept.py` covers:

- the saved turns: the request record, the row counts of the three jobs and the history check's
  answer, with names, ids and wording replaced;
- the limits at 500 and 501 rows, an administrator's own limit, and wide rows;
- requested files and Analyze actions, which still queue;
- the reply with no, one and several runs, and with file content a run makes instead;
- a pending source read again on the next turn, beside the same turn as it was saved before.

Updated: `test_agent_resume_turn_outputs.py`, `test_agent_paths_run17.py` and
`test_tabular_row_orchestration_scale.py`.
