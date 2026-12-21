# Orchestration Earlier Turn Facts

Version: 1.0.262
Implemented in: 1.0.200 (earlier outputs, section 2a: 1.0.230; what a follow-up acts on, section 2c: 1.0.262)

## Overview

A follow-up in orchestration chat builds on what earlier turns did. Before this version the
planner learned that from two weak signals:

- **An earlier answer was rarely bound.** When the resolver named an earlier assistant message,
  the server gave an answer step with no inputs that message's kept answer, but only when no
  source was selected, and only when the answer's stored text equalled the message. Every reply
  that ends with an app note (a check note, a coverage note, a list of files) differs from its
  stored answer, so it was never bound. In test run 22, four follow-ups were planned as one
  answer step with no inputs. Each reply said "This answer did not read any of the N selected
  sources" (5, 16, 6 and 19 sources), and each turn spent one more planner call on being told so.
- **The run ledger listed attempts, not turns.** A turn that took four attempts took four of the
  ten ledger entries and read as three failures and a success. The `unresolved` field was
  never written. Nothing said whether an earlier turn's answer passed its check, what its files
  were, or why it failed.

This version gives the planner both as server facts:

1. **An earlier answer the resolver names is bound** to an answer step with no inputs, under
   either source policy, when the message equals the reply its run saved.
2. **Each earlier turn is one ledger entry with an `outcome`**: how it ended, in codes, counts
   and booleans.
3. **A turn that inherited the chat's sources is not asked about the ones it leaves unread**,
   and its reply does not list them. The plan still records them.

It is design proposal 5 of the orchestration holistic review (earlier turns' outcomes as typed
planner facts).

Dependencies: Chat Orchestration (`enable_chat_orchestration`), the source scope record of
1.0.193 ([ORCHESTRATION_SOURCE_SCOPE_RECORD_FIX.md](../fixes/ORCHESTRATION_SOURCE_SCOPE_RECORD_FIX.md)),
earlier results as plan inputs, and sources by name
([ORCHESTRATION_SOURCES_BY_NAME.md](ORCHESTRATION_SOURCES_BY_NAME.md)).

## Technical Specifications

### 1. Binding the earlier answer

```mermaid
flowchart TD
    R[Resolver names earlier assistant messages] --> A{For each named message:<br/>its run completed, kept a final result,<br/>and saved this exact reply?}
    A -- yes --> C[conversation_results: message and result alias]
    A -- no --> X[Not associated]
    C --> P{Plan has an answer step<br/>with no inputs?}
    P -- yes --> B[Server binds conversation_answer_N to it<br/>knowledge_basis: sources]
    P -- no --> L[Plan left as the planner wrote it]
    B --> V[Coverage credits the documents behind the bound answer]
```

- **Association** (`selected_conversation_results`, `functions_orchestration_services.py`).
  A selected assistant message is associated with its run's final result when the message's
  text, after masking and revisions, equals `run["message"]`: the reply the run saved, its
  notes included. The run must be `completed`, its final result must be among the results
  offered to this turn, and of kind `text-v1` or `markdown-v1`. The result is opened and
  rechecked against current source access; its text is no longer read. An edited, masked or
  retracted message no longer equals the saved reply, so a kept original never replaces a
  changed answer. A run with no saved reply is not associated.
- **Every named message is associated** (`route_backend_orchestration.py`), not only those of a
  turn the resolver said needs no retrieval. Which runs are offered to the turn is section 2b.
- **The binding** (`plan_request`, `functions_orchestration_planner.py`) runs after the
  selected-source wiring, so an answer step the server already wired to this plan's reading
  steps is left as it is. It sets `knowledge_basis` to `sources` unless the planner wrote
  `sources_and_general_knowledge`, as it did before for the no-retrieval policy.
- **Coverage is unchanged.** `effective_plan_document_ids` already credits every document
  behind an earlier result. The binding happens before the coverage rule, so a bound answer
  step is credited before the planner would be told about unread sources.

### 2. One ledger entry per turn, with its outcome

`build_run_ledger` (`functions_orchestration_context.py`) groups the run records it is given
by `turn_id` and writes one entry per turn from the turn's last attempt. The configured count
(`chat_orchestration_ledger_max_runs`) now counts turns among the runs read.

Each entry has `outcome`, from `turn_outcome(attempts)`. Every value is a code, a count or a
boolean: no message text, file names or document ids. A member is present only when its record
exists.

| Member | Meaning |
|---|---|
| `ended` | `completed`, `delivered_with_note` (completed with a gap, an incomplete check or a deliverable not completed), `failed`, `waiting`, `cancelled`, `running` or `not_run`. |
| `attempts` | How many attempts the turn took. |
| `answer` | Absent when the turn composed no answer. `result`: its answer is kept and is what `conversation_results` binds. `check`: `complete`, `incomplete` or `unavailable`. `delivered_with_gaps`. `gap`: the gap decision's `decision` and `reason` codes and the requirements' gap `kinds`. |
| `deliverables` | Files (`kind: file`, `format`, `state`, `error_code`) and visuals (`kind: visual`, `state`), at most 8. |
| `sources` | `selected` and `read`: how many of the turn's selected sources its plan read. |
| `failure` | When `ended` is `failed`. `stage: execution` with `code`, `capability`, `repeats_on_retry` and `execution_code`; or `stage: planning` with `code` and `rule`. |

A turn whose plan was refused has no run record. Its question saves the typed planning
failure; `_load_ledger` passes the conversation's visible questions (already read for the
source scope) as `planning_questions`, and such a turn gets an entry with
`failure.stage: planning`. No new read is made.

Every fact is already on the run record: `status`, `failure`, `attempt_index`, `outputs`,
`deliverable_states`, `final_response`, `seeds`, `plan.source_coverage`, and each step's saved
answer check in `execution_steps[].task_completeness`. Nothing new is stored. The `unresolved`
field, which had no writer, is no longer created on a run.

**Compaction** keeps `outcome.ended`, `outcome.attempts` and `outcome.answer.result`: it drops
detail, never a fact a binding depends on.

**What the planner is told.** One description was added next to the ledger's: each earlier run
is one turn, from its last attempt, and its `outcome` is the server's record of how that turn
ended. `sources.read` is what that turn's plan read, not evidence for this turn. No instruction
on what to plan was added. The sentence on selected answers bound to an answer step moved ahead
of the `conversation_only` passage, since it now holds under both policies.

### 2a. Earlier outputs a later turn changes (from 1.0.230)

```mermaid
flowchart TD
    S[A step completes] --> O{Its typed results show an output?<br/>map, shared map, chart, operation, image, file}
    O -- yes --> K[Step record: shown_outputs kind, digest, key<br/>Turn ledger: output_made and output_made_from]
    O -- no --> N[Nothing recorded]
    K --> F[Next turn: the offered result carries<br/>made_by, shown_outputs, made_from, rendered_as]
    F --> P{A plan step uses the same action or agent?}
    P -- no --> A[Plan admitted]
    P -- yes --> B{It reads the output, or a result it was made from,<br/>directly or through a plan step?}
    B -- yes --> A
    B -- no --> R[Refused: earlier_output_not_bound<br/>finding names each output and its sources]
    R --> C[Planner corrects the plan]
```

A map an action drew, a chart, an operation in an outside service, a generated image and a
rendered file are outputs the person was shown. `functions_orchestration_shown_outputs.py` holds
one table, `CAPABILITY_SHOWN_OUTPUTS`, with a row for every capability: how a completed step of
it yields outputs, which typed argument names its maker, and how a later turn is held to them.

- **Recorded:** a completed step's outputs are read from typed results only (a tool's
  `render_type`, a chart block, operation receipts, an image result, a committed file) and kept
  on the step record as `shown_outputs` (`kind`, `digest`, `key`). The turn ledger gets an
  `output_made` entry per output and an `output_made_from` entry per input the step read.
- **Told to the planner:** each offered result in `retained_results` may carry `made_by` (the
  `action_ref` or `agent_name`), `shown_outputs` (the kinds), `made_from` (the aliases of the
  results its step read) and `rendered_as` (the files rendered from it). The run ledger's
  `artifacts` list the turn's non-file outputs with the result that holds each and its sources.
- **The rule `earlier_output_not_bound`:** a step of an action or an agent that made an offered
  earlier output must read that output, or a result it was made from, directly or through a step
  of the plan. The finding names each such output, its kinds and its sources. It is a binding
  check, never a reading of the task. Image and file steps are not held to it: their inputs
  become the new output's content, so an unrelated earlier output would end up in the new one.
  Workflow hand-off files are never offered to a later plan, so nothing binds them.

Fix: [EARLIER_OUTPUT_NOT_BOUND_FIX.md](../fixes/EARLIER_OUTPUT_NOT_BOUND_FIX.md).

### 2b. Which earlier results a turn is offered (from 1.0.250)

```mermaid
flowchart TD
    Q[A follow-up] --> S{Needs no sources and<br/>names earlier answers?}
    S -- yes --> N[Selected: the runs of those answers]
    S -- no --> A[Selected: every run this turn may read]
    N --> K[The newest 10 selected runs offer all their results]
    A --> K
    K --> L[Follow each result's saved bindings<br/>to the results it was made from, to the end]
    L --> V{Its turn is still visible and inside<br/>any fresh content review?}
    V -- no --> X[Not offered: made_from_not_offered counts it]
    V -- yes --> R{Room within 10 runs?<br/>nearest first}
    R -- yes --> O[Offered: only the results that were reached]
    R -- no --> X
```

- **One function decides it:** `_offered_results` (`route_backend_orchestration.py`), with
  `offered_result_lineage` (`functions_orchestration_services.py`) for the walk. The walk reads
  bindings and aliases in saved plans, never text.
- **`made_from` is on every offered result**, an answer included, so a planner can tell the
  records from the answer written from them.
- **`made_from_not_offered`** counts the results it was made from that this turn does not hold,
  for any reason: the run or result limit, a result that is incomplete or no longer accessible,
  a hidden turn. `retained_results_lineage.runs_not_offered` counts the runs the limit left out.

Fix: [RUN25_OFFERED_RESULT_LINEAGE_FIX.md](../fixes/RUN25_OFFERED_RESULT_LINEAGE_FIX.md).

### 2c. What a follow-up acts on (from 1.0.262)

```mermaid
flowchart LR
    T[Earlier turns, each with its outputs:<br/>answer, map, chart, image, file, operation] --> R[Resolver: acts_on<br/>output id, change or read]
    R --> K[Server keeps the results<br/>and the maker of each]
    K --> O[Their runs are offered]
    O --> B[Read: a step binds the output<br/>or a result it was made from]
    O --> M[Change: a step also makes it again<br/>with the same maker]
    M --> U{Maker not available?}
    U -- yes --> N[Delivery note: not changed, and why]
```

- **Listed for the resolver:** `run_named_outputs` (`functions_orchestration_shown_outputs.py`) gives
  a turn's answer and every output its steps showed. The resolver sees an id, a kind and a name.
- **Stated by the resolver:** `acts_on`, required for a follow-up when outputs were listed. An
  empty list says the request is about none of them.
- **Told to the planner:** `request_resolution.acts_on`, with the results and the maker of each, and
  `acts_on_not_offered` for those no longer accessible, and for answers edited or masked since.
- **The rules** `acts_on_not_read` and `changed_output_not_remade` read aliases, bindings and makers,
  never the request. They hold first plans and revisions after a failed attempt, not a plan the
  person edited. None of them, nor `chart_values_not_bound`, ends a turn: a plan that still does not
  meet one after its planner was told stands, and the turn ledger records the rule as `stands`.
- **`chart_values_not_bound`:** a step that draws a chart from an answer also reads the records that
  answer was made from, when they are offered.

Fix: [RUN25_FOLLOW_UP_ACTS_ON_FIX.md](../fixes/RUN25_FOLLOW_UP_ACTS_ON_FIX.md).

### 3. An inherited scope is not asked about

Since 1.0.193 a turn that states no sources reads the chat's latest stated ones
(`source_scope.origin: continued`). Without this change, every such follow-up that does not
need those sources would be told "This answer did not read any of the N selected sources" and
cost one more planner call, though the person selected nothing that turn.

- `scope_continued(seeds)` (`functions_orchestration_source_names.py`) reads that origin.
- In `plan_request` the planner starts as already told (`coverage_told`), so the
  `selected_sources_unused` observation is not sent.
- `source_coverage` records `scope: continued` on the plan's coverage, with the unread sources.
  The plan review still lists them.
- `source_coverage_note` returns no note for such coverage.

A turn whose person stated its sources is unchanged: told once, and the reply lists the unread
sources.

### 4. What an earlier result holds, by column

From 1.0.229, each column of an earlier `records-v1` result in `retained_result_details` carries
`rows_with_a_value`: how many of its items hold a value in that column, read from the result's
own counts. A result written before 1.0.229 has no counts, and its columns are described as
before. In run 24, TRE-14 turn 2's planner was offered a 152-item result whose four requested
columns held nothing, and asked the person to name the items. See
[RUN24_EMPTY_RESULT_COLUMNS_FIX.md](../fixes/RUN24_EMPTY_RESULT_COLUMNS_FIX.md).

From 1.0.254, a column of records an answer step wrote also carries `expected_in_every_row: true`
when its plan declared it not nullable and some of its cells are empty.

### 5. What an earlier register listed

From 1.0.232, an earlier records output an answer step wrote carries `enumerates` in
`retained_result_details`: `rows` as declared, the `inputs` it named, for `selected` its
condition, and where those inputs' results can be read back from the run, their aliases
(`results`) and their items together (`items_in`). A register of 13 rows then reads as 13
selected from a stated number of items, or as written by the step with no input to count. See
[RUN24_RECORDS_ENUMERATION_FIX.md](../fixes/RUN24_RECORDS_ENUMERATION_FIX.md).

From 1.0.254, a register declared `authored` by a step that read records carries the names of
those inputs (`records_inputs`) and their items together (`items_in`). See
[RUN25_EMPTY_CELLS_AND_AUTHORED_RECORDS_FIX.md](../fixes/RUN25_EMPTY_CELLS_AND_AUTHORED_RECORDS_FIX.md).

### Log records and the turn ledger

| Record | Fields |
|---|---|
| `[ORCHESTRATION_PLANNER] Resolved request with saved memory context.` | Adds `requires_retrieval`, `source_requirement` and `message_count` (no ids). |
| `[ORCHESTRATION_PLANNER] Selected answers bound to an answer step.` | `stage: conversation_results`, `source_policy`, `associated_answer_count`, `bound_step_count`. |

The turn ledger records one `plan / server / observation` entry with code
`selected_answers_bound` and the count of associated answers.

### Files

| File | Change |
|---|---|
| `functions_orchestration_services.py` | Association by the saved reply. |
| `route_backend_orchestration.py` | Every named message associated; resolver log fields; planning questions passed to the ledger. |
| `functions_orchestration_planner.py` | Binding under either policy; inherited scope not asked; planner text. |
| `functions_orchestration_context.py` | `turn_outcome`, `planning_failure_outcome`, one entry per turn, compaction. |
| `functions_orchestration_source_names.py` | `scope_continued`, coverage `scope`, no note for continued scope. |
| `functions_orchestration_schema.py` | Coverage records a continued scope. |
| `functions_orchestration_runs.py`, `functions_orchestration_plan_revisions.py` | `unresolved` no longer created. |

## Usage Instructions

Nothing to configure. The binding, the outcome and the inherited-scope rule apply to every
orchestrated turn. The ledger's size settings (`chat_orchestration_ledger_max_runs`,
`chat_orchestration_ledger_max_bytes`) are unchanged.

To see what was bound on a deployed turn, read the two log records above with the turn's
`turn_id`, and the turn ledger's `selected_answers_bound` entry when the turn ledger is on.

## Testing and Validation

`functional_tests/test_orchestration_earlier_turn_facts.py`:

- a reply with an app note is associated by its saved reply, and the result text is not read;
- an edited reply, a run with no saved reply, a failed run and a run with no final result are
  not associated;
- an answer step with no inputs is bound while sources are selected; the documents behind the
  answer are credited, the planner is called once, and the turn ledger records the binding;
- the planner text states the binding for both source policies and describes the outcome;
- a continued scope is not asked about and its reply lists nothing, while the plan records the
  unread source; a stated scope is still asked about and listed;
- the ledger has one entry per turn with its outcome, including a turn with two attempts, a
  turn with no answer and a turn with a failed file; no reply text, file name or failure
  message reaches it;
- a failed turn and a refused plan have typed failures;
- compaction keeps `ended`, `attempts` and `answer.result`.

**Replay on saved data.** The saved run and step records of the four run 22 follow-ups were
projected to their typed fields and passed through the new ledger builder. The two-attempt
first turn became one entry (`attempts: 2`, `delivered_with_note`, gap `cannot_be_filled` /
`sources_read_in_full`). A turn that only proposed a workflow had no `answer`. Every other
earlier turn had `answer.result: true`. Each such run saved the reply as its message's content
(both are the same string in `_finalize`), so three of the four follow-ups would have their
earlier answer bound: 5 of 5, 19 of 19, and 1 or 2 of 6 sources credited. The fourth had no
earlier answer to bind and still says it read none of its 16 sources, which is correct.

**Limitations.**

- A files-only earlier turn has no answer to bind. Its kept results are offered to the planner
  by name, as before.
- The failed step's own observation (for example the columns a table holds) is not added to
  the outcome in this version.
- The binding holds only when the resolver names the earlier message. The resolver log record
  now says how many it named, so the next test run can show it.
