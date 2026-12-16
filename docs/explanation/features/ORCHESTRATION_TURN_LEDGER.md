# Orchestration Turn Ledger

Version: 1.0.255
Implemented in: 0.261.501

## Overview

A **turn** is one message from a person and everything the server does to answer it: reading
the request, planning, every attempt at running the plan, and the answer.

Before this version each part of a turn kept its own count in its own place. The planner kept
a list in memory. The calculation step kept its findings in its checkpoint. The action step
and the question function kept counters. A step recovery was held in memory for one run.
Nothing could say what a whole turn had cost or what its models had been told.

The turn ledger is one ordered record per turn. Every part of the turn writes to it. It is
the first of three builds described in section 7 of
[ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md).

This version records. It does not change when any loop stops.

Dependencies: Chat Orchestration (`enable_chat_orchestration`), the orchestration runs
container in Cosmos DB, and the correction rule of 0.261.500
(`functions_orchestration_correction.py`).

## Technical Specifications

### The record

| Property | Value |
| --- | --- |
| Container | The orchestration runs container, in the conversation's partition |
| Record type | `turn_ledger` |
| Id | `oledger_` followed by a digest of the conversation, the person and the turn |
| Written | One entry at a time. The whole record is replaced under its ETag |
| Bound | 600 entries. A turn that reaches it stops recording and marks the record `truncated` |
| Removed | With its conversation, when the conversation is deleted |

Two requests of one turn can write at the same time, for example planning and a run. The
second writer reads the newer record, keeps its entries first, and writes again.

### An entry

An entry holds server codes, counts, identifiers and digests. It cannot hold any part of a
message, a file, a plan or an answer: a field that is not in this table is refused, and so is
a value that is not a code, a count, an identifier, a flag or a digest.

| Field | Meaning |
| --- | --- |
| `seq`, `at` | Order in the turn, and the time |
| `phase` | `resolve`, `plan`, `attempt`, `step` or `answer` |
| `author` | Who was called or told: `planner`, `resolver`, `program_author`, `action_model`, `agent`, `answer`, `checker` or `server` |
| `kind` | `call`, `finding`, `observation`, `recovery`, `started`, `ended` or `budget` |
| `run_id`, `step_id`, `capability_id` | Where it happened, when that applies |
| `follows_run_id` | For an attempt, the attempt it follows |
| `producer_step_id`, `producer_capability_id` | For a recovery, the step whose result it concerns. For `output_made_from`, the step that made a result the output was made from |
| `producer_run_id` | For `output_made_from`, the run of that step: this turn's, or an earlier turn's (from 1.0.230) |
| `code`, `rule` | The server's code for the finding, failure or outcome |
| `outcome` | How it ended. For a finding: `asked_again`, `repeated`, `ceiling` or `not_correctable` |
| `recovery` | The recovery the server applied |
| `identity`, `new` | A digest of what the author was told, and whether that was new to the author |
| `attempt`, `ceiling` | The call's number in its exchange, and the most calls the exchange may make |
| `calls`, `count`, `reply_budget`, `round`, `round_limit` | Counts |
| `reused` | For a step, whether its result came from a checkpoint |
| `detail`, `closer_look` | For a finding: whether it held more than the rule it broke, and whether it went back with a closer look at the place it names (from 1.0.161). For a failed step's finding to the planner, `detail` is true when the planner is given the step's observation or the finding's own detail (from 1.0.222; before, only the observation counted) |
| `artifact` | The kind, digest and store key of what was judged; on `output_made` and `output_made_from` entries, the kind (`map`, `shared_map`, `chart`, `operation`, `image`, `file`), digest and key of an output a step showed (from 1.0.230). Never its content |
| `unrecorded` | How many facts were left out of this entry because their values did not fit |

Recording never fails a turn:

- An entry outside the vocabulary is logged and left out.
- A fact whose value does not fit is left out, and the entry counts it in `unrecorded`.
- A ledger that cannot be read or saved is logged. The turn goes on, recording in memory.

### What writes to it

| Part of the turn | Entries |
| --- | --- |
| Request resolution | Each call, each refused reply, and how it ended |
| Planner | Each call with its output budget, each finding with what happened to it, and how planning ended |
| Attempt | Its start (run, attempt number, the attempt it follows) and its end (status, failure code), recorded before its lease is released |
| Step | Its end: status, failure code, model requests made, and whether it was reused |
| Step output (from 1.0.230) | One `output_made` observation per output a completed step showed, with `artifact`; one `output_made_from` observation per input the step read, naming that input's producer |
| Calculation program | Each call, each finding, and a finding carried from the previous attempt |
| Action step | A request returned for correction, and a reply that started no function call |
| Question function | A specification returned to the agent that wrote it |
| Answer check | How it ended, the checks made and the corrections |
| Step recovery | Each recovery applied, and how it settled |
| Next attempt | The server's decision to follow a failed attempt, or the code for why not |

An attempt's end is in the ledger before its lease is released (from 1.0.167). A reader that
sees a run finished, with no lease, reads that attempt's end in its turn's ledger. Before
1.0.167 the close released the lease first and recorded the end after it.

### The exchange

An **exchange** is one author's calls and corrections on one piece of work. It is the one
place the correction rule is applied: the author is asked again only while what it is told is
new to this exchange, and never past the exchange's ceiling of calls.

The planner, request resolution and the calculation program each use an exchange. The
exchange records every call and every finding in the ledger.

From 1.0.158 the planner's exchange treats every refusal of its own plan as correctable.
A finding is recorded `not_correctable` only for the closed list
`UNCORRECTABLE_PLAN_REFUSALS` in `functions_orchestration_planner.py`, each entry with its
reason: the workflow context could not be loaded, the server's document kind records are
missing, the plan contract version, and a referenced source set the route handles (from
1.0.193 the route asks the person, offering the files the named turns read).

A loop that resumes from a checkpoint keeps the exchange's state (its calls and the
identities of what its author was given) in that checkpoint. The checkpoint is the authority
a resumed step reads. The ledger is the record.

From 1.0.161 the calculation program's exchange gives a finding its author has been given
before, or one with no detail, once more with a closer look at the place it names. The
closer look is part of what the author is told, so the same rule applies unchanged: the
exchange ends when the same closer look comes back.

### One path

The same code runs whether or not the setting is on. With the setting off, the ledger is held
in memory for the request and nothing is written. With it on, the record is saved.

### The owner's export

`GET /api/v2/orchestration/turns/<turn_id>/ledger?conversation_id=<id>`

Returns, for the signed-in person whose turn it is:

- `turn_ledger`: the saved entries.
- `attempts`: that person's runs of the turn, oldest first. Each has its plan, its status, its
  failure, and how each step ended. A run that a later attempt replaced is included.

The plan comes from the person's own run record. The response is not cached. A turn that is
someone else's, and a turn with no saved record, return 404.

### Telemetry

One record, `[ORCHESTRATION_LEDGER] Turn recorded.`, is logged when planning ends without
starting a run, and when the last attempt a request drove has ended. It holds counts and
codes only:

| Field | Meaning |
| --- | --- |
| `call_count`, `<author>_call_count` | Calls recorded by the exchanges |
| `step_request_count` | Every model request made inside steps |
| `finding_count`, `new_finding_count`, `repeated_finding_count` | Findings, and how many were new |
| `asked_again_count`, `ceiling_count` | Findings sent back, and findings that met the ceiling |
| `closer_look_count` | Findings that went back with a closer look (from 1.0.161) |
| `output_count` | Outputs the turn's steps showed (from 1.0.230). Output entries are not counted as told: they are not in `observation_count` |
| `attempt_count`, `step_count`, `failed_step_count` | The turn's attempts and steps |
| `recovery_count`, `recovered_count` | Step and attempt recoveries applied, and step recoveries after which the step completed |
| `last_attempt_outcome`, `last_attempt_code` | How the last attempt ended |
| `ended_failed_results_shown_count`, `ended_failed_results_withheld_count`, `ended_failed_results_not_readable_count` | When the last attempt ended the turn with no answer: the finished results its reply listed, by state (from 1.0.255) |
| `turn_outcome` | The turn's status when the record was logged |

### Configuration

| Setting | Default | Meaning |
| --- | --- | --- |
| `enable_chat_orchestration_turn_ledger` | On (from 0.261.506) | Save the ledger, serve the export and log the summary |

Admin Settings, Chat Orchestration, "Keep a record of each turn".

### Files

| File | Purpose |
| --- | --- |
| `application/single_app/functions_orchestration_turn_ledger.py` | The record, its store, the exchange and the scope a step records in |
| `application/single_app/functions_orchestration_correction.py` | The correction rule the exchange applies |
| `application/single_app/functions_orchestration_planner.py` | Request resolution and the planner record through an exchange |
| `application/single_app/functions_orchestration_native_results.py` | The calculation program records through an exchange |
| `application/single_app/functions_orchestration_executor.py` | Step outcomes and the answer check |
| `application/single_app/functions_orchestration_execution.py` | Attempt start and end |
| `application/single_app/functions_orchestration_progress.py` | Step recoveries |
| `application/single_app/functions_orchestration_actions.py` | Action findings |
| `application/single_app/semantic_kernel_plugins/user_input_plugin.py` | Question specification findings |
| `application/single_app/route_backend_orchestration.py` | Opening the ledger, the next attempt, the summary and the export |
| `application/single_app/functions_orchestration_runs.py` | `list_turn_runs` |

## Usage Instructions

1. In Admin Settings, open Chat Orchestration and turn on "Keep a record of each turn".
2. Send a message in the V2 chat with orchestration on.
3. Read the turn's record as the person who sent it:
   `GET /api/v2/orchestration/turns/<turn_id>/ledger?conversation_id=<conversation id>`.
   The turn id is on the plan and on every run of the turn.
4. For many turns, query the summary record in Application Insights by its message,
   `[ORCHESTRATION_LEDGER] Turn recorded.`

Example: a turn whose planner was corrected once and whose calculation step failed.

```json
[
  {"seq": 1, "phase": "resolve", "author": "resolver", "kind": "call", "attempt": 1, "ceiling": 2},
  {"seq": 2, "phase": "resolve", "author": "resolver", "kind": "ended", "outcome": "new_topic"},
  {"seq": 3, "phase": "plan", "author": "planner", "kind": "call", "attempt": 1, "ceiling": 6},
  {"seq": 4, "phase": "plan", "author": "planner", "kind": "finding", "code": "selected_requirements_missing",
   "new": true, "outcome": "asked_again"},
  {"seq": 5, "phase": "plan", "author": "planner", "kind": "call", "attempt": 2, "ceiling": 6},
  {"seq": 6, "phase": "plan", "author": "planner", "kind": "ended", "outcome": "plan", "count": 1},
  {"seq": 7, "phase": "attempt", "author": "server", "kind": "started", "run_id": "...", "attempt": 1},
  {"seq": 8, "phase": "step", "author": "program_author", "kind": "call", "step_id": "compute", "attempt": 1},
  {"seq": 9, "phase": "step", "author": "program_author", "kind": "finding", "code": "relational_spec_invalid",
   "new": true, "outcome": "asked_again"},
  {"seq": 10, "phase": "step", "author": "program_author", "kind": "call", "step_id": "compute", "attempt": 2},
  {"seq": 11, "phase": "step", "author": "program_author", "kind": "finding", "new": false, "outcome": "repeated"},
  {"seq": 12, "phase": "step", "author": "server", "kind": "ended", "step_id": "compute", "outcome": "failed"},
  {"seq": 13, "phase": "attempt", "author": "server", "kind": "ended", "outcome": "failed"}
]
```

Each entry also has `at`, and the `identity` of each finding.

## Testing and Validation

| Test file | Covers |
| --- | --- |
| `functional_tests/test_orchestration_turn_ledger.py` | The entry vocabulary, the saved record, the exchange, two writers, storage failures, ownership, the bound, the summary, the setting and the step scope |
| `functional_tests/test_orchestration_turn_ledger_recording.py` | What the planner, a run, a recovery and the next attempt write, an attempt's end recorded before its lease is released, and the export route |
| `functional_tests/test_orchestration_correction_rule.py` | The correction rule |

Cost: one read when a request of the turn opens the ledger, and one write for each entry. A
turn with no correction writes about ten entries. The record is replaced whole, so a write
costs more as the record grows; the bound keeps one record under about 200 KB.

Limitations in this version:

- The ledger records. The planner, request resolution and the calculation program already
  stop by the one correction rule; the action step, the question function and the answer
  check keep their own limits and only report to the ledger.
- There is no budget for a whole turn yet. The ceilings of each loop still apply. The budget
  is to be chosen from what the ledger records in a run of the test set.
- The export holds the plans and step outcomes that are already stored. A reply the server
  did not accept, and the finding its author was given, are not stored, so the export names
  a finding by its code and its digest.
- A question function called by an agent records only when the agent runs inside a step whose
  context reaches it.
- A ledger that cannot be removed when its conversation is deleted is logged and left. It
  holds no content.
