# Workflow Repeat Round Cost Fix

## Header

- **Title:** Each round of a Repeat until workflow costs more than the one before it
- **Version:** 1.0.238
- **Issue:** A Repeat until block slowed down as it ran. At round 900 of a 1,000-round batch, the app's own work per round took about seven times as long as at round 100, before any model call. Opening the history of a late round, or continuing a paused run, read 84 Cosmos rows for every earlier round.
- **How it was found:** Two functional tests that run 1,001 rounds took most of their time in one test each and reached the 900-second limit in CI.
- **Root cause:** `WorkflowLineageAuthorization` in `functions_workflow_node_results.py` proves that a saved result belongs to its run by walking everything the result depends on. In a Repeat, round N depends on round N-1, and so on back to the first round.
  - **In the worker:** about nine such walks start in every round. A cache kept the worker from reading earlier rounds again, but each walk still visited every earlier proof and computed its digest.
  - **Outside the worker:** there is no cache, so a walk reads every earlier round. Each journal read first read the run's control row again, and several steps read the same journal rows. 61% of the reads were the control row.

## Technical details

### What changed

- **Each proof is walked once per worker.** When the worker finishes a proof, it keeps what that proof and everything under it contribute: the sources and the publications. A later walk that reaches the proof reports those sources, checks those publications and does not descend again.
  - A proof that contributes nothing of its own shares the record of the proof below it, so a Repeat whose rounds add no sources or publications keeps nothing extra per round.
  - Each source is kept once, however many rounds read it.
- **Each row is read once per walk.** One walk reads the run's control row and each journal row once. The next walk starts with none of them and reads them again.

### What did not change

- **Publication access is checked every time.** What the worker keeps is the content of a lineage, never a decision about a reader. Each kept publication is checked against its live destination, for the current reader, whenever a new check is made. A reader who is denied a publication from round 1 is still denied at round 1,000, and a publication withdrawn during a run stops the next check.
- **Kept lineage belongs to one worker request for one run**, as before. Page views and continuations never use it.
- **Every identity, hash, receipt and admission check** runs as before, the first time a proof is walked.
- **Saved formats, the 1,000-round batch limit and the 5,000-admission limit** are the same.

### Behavior to know about

- One check sees one copy of the control row. A run deleted while a check is under way is noticed by the next check, not the same one.
- The bound of 100,000 proofs counts the proofs one check visits. In the worker, proofs under an already walked one are no longer visited, so they no longer count toward it. A first walk, including every page view, counts all of them as before.

### Files modified

- `application/single_app/functions_workflow_node_results.py`: the walk, the kept lineage and the per-walk reads.
- `application/single_app/functions_workflow_journal.py`: `journal_row`, the row read of `journal_read` for a caller that has already read the control row.
- `application/single_app/functions_workflow_structured_execution.py`: the shape of the worker's kept lineage.
- `application/single_app/config.py`: version 1.0.238.
- `functional_tests/cosmos_response_boundaries.json`: the review entries for the journal's storage functions.

### Testing

- `functional_tests/test_workflow_repeat_round_cost.py` (new) covers:
  - store reads, writes and walk steps per round do not grow between early and late rounds;
  - one walk reads the control row and each journal row once, and the next walk reads them again;
  - a reader denied an early publication is denied at a late round after another reader's walk was kept;
  - every early publication is checked again by every new check, and one withdrawn after it was kept stops the run;
  - a changed journal row and a deleted run are seen by the next walk;
  - the kept lineage reports the same sources as a first walk, and is not used for another run or outside the worker.
- `functional_tests/test_workflow_chat_delivery_control_pins.py`: classifies `journal_row` as read-only.
- The two 1,001-round tests are unchanged.

## Validation

The measurements use the real workflow runner, journal and result store over an in-memory stand-in for the Cosmos container. **The read counts are exact. Cosmos latency was not measured**, so the times below are the app's own work and the stand-in, not what a user would wait. No model was called.

<!-- measurements -->
Both versions ran side by side on one workstation that was also running other work, so compare the columns with each other rather than reading the times as absolute.

### Worker, per round (1,000-round batch)

| Rounds | Time before | Time after | Point reads before | Point reads after |
|---|---|---|---|---|
| 1–100 | 0.16 s | 0.06 s | 358 | 264 |
| 400–500 | 0.73 s | 0.08 s | 358 | 264 |
| 800–900 | 1.07 s | 0.09 s | 358 | 264 |

Writes are the same before and after: 31 replaces, 24 batches and 21 creates per round.

### Worker, whole batch

| Configuration | Time before | Time after | Point reads before | Point reads after |
|---|---|---|---|---|
| 25 rounds (the default limit) | 1.7 s | 1.2 s | 9,022 | 6,737 |
| 200 rounds | 41.6 s | 12.0 s | 71,676 | 52,938 |
| 200 rounds, each adding a source | 44.5 s | 16.2 s | 71,676 | 52,938 |
| 200 rounds, each adding a publication | 57.6 s | 13.8 s | 251,577 | 52,938 |
| 1,000 rounds | 701.9 s | 79.8 s | 358,141 | 264,144 |

The publication rows leave out the destination checks themselves, which were answered by a stand-in. Their number is the same before and after. The extra reads before were the control row, read again for every publication in every check.

### Outside the worker (a first walk)

| Action | Rounds | Time before | Time after | Point reads before | Point reads after |
|---|---|---|---|---|---|
| Open the last round's history | 25 | 0.18 s | 0.08 s | 2,179 | 280 |
| Open the last round's history | 200 | 1.56 s | 0.58 s | 16,879 | 2,030 |
| Open the last round's history | 1,000 | 8.07 s | 4.20 s | 84,079 | 10,030 |
| Open the last round's state | 25 | 0.18 s | 0.09 s | 2,239 | 299 |
| Open the last round's state | 200 | 1.55 s | 0.57 s | 16,939 | 2,049 |
| Open the last round's state | 1,000 | 6.44 s | 3.78 s | 84,139 | 10,049 |
| Continue a paused run | 25 | 0.18 s | 0.08 s | 2,118 | 276 |
| Continue a paused run | 200 | 1.75 s | 0.65 s | 16,818 | 2,026 |
| Continue a paused run | 1,000 | 8.89 s | 4.07 s | 84,018 | 10,026 |
| Resume and run one round | 25 | 0.27 s | 0.14 s | 2,590 | 656 |
| Resume and run one round | 200 | 1.94 s | 0.91 s | 17,290 | 2,406 |
| Resume and run one round | 1,000 | 9.39 s | 3.91 s | 84,490 | 10,406 |

### Totals for 1 to 1,000 users

Point reads when each user does the action once, from the counts above. Each user's reads are separate, so the totals are the count times the users.

| Action | Version | 1 user | 10 users | 100 users | 1,000 users |
|---|---|---|---|---|---|
| Run a 25-round Repeat | Before | 9,022 | 90,220 | 902,200 | 9,022,000 |
| Run a 25-round Repeat | After | 6,737 | 67,370 | 673,700 | 6,737,000 |
| Open the last round of a 25-round Repeat | Before | 2,179 | 21,790 | 217,900 | 2,179,000 |
| Open the last round of a 25-round Repeat | After | 280 | 2,800 | 28,000 | 280,000 |
| Open the last round of a 200-round Repeat | Before | 16,879 | 168,790 | 1,687,900 | 16,879,000 |
| Open the last round of a 200-round Repeat | After | 2,030 | 20,300 | 203,000 | 2,030,000 |

### Test files in CI

Each file runs alone in its own process, on a shared runner.

| File | Before | After |
|---|---|---|
| `test_workflow_flow_inspection.py` | 486 to 790 s | 74 s |
| `test_workflow_repeat_execution.py` | 849 s | 71 s |
<!-- /measurements -->

### What is still proportional to the rounds

- A first walk, which is what a page view or a continuation does, still reads every earlier round: about 10 point reads per round instead of 84. Making that constant would need a saved proof on each round's state record.
- A Repeat whose rounds each add a source or publication still reports every source and checks every publication in each check, so that part grows with their number.
- The lease and ownership checks before each write still read the control row. They are part of the 264 reads per round and do not grow.
- Reads, writes and walk steps per round are flat. The small rise left in the time per round was not traced further; part of it is the test's stand-in, which copies its whole record map before every batch write.
