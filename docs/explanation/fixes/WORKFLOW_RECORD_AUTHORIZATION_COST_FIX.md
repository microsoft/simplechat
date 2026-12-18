# Workflow Record Authorization Cost Fix

## Header

- **Title:** A workflow that loops over many documents slows down with the square of their number
- **Version:** 1.0.282
- **Issue:** Twice as many documents in a For each took nearly four times as long, before any model time. The end-to-end test for 200 documents had to be skipped.
- **Root cause:** Two faults in `functions_workflow_node_results.py`.
  - **Each record read proved everything again.** Before every read, `AuthorizedWorkflowRecordInput.recheck` walked all the saved results the collection was built from. Collect's result has four such proofs for each document, and a report reads its records one at a time, so reading N records cost N walks of about 4N proofs.
  - **The worker's kept lineage was not used.** Since 1.0.238 a worker keeps the proofs it has finished. It used them only when its copy of the workflow and the caller's were equal in every field. The runner's copy also carries run-time fields, such as the run's start time, so the two were never equal and only Collect benefited.

## Technical details

### What changed

- **A reader proves its lineage once, when it is opened.** Before each read it now checks only what can change: the run still exists, this reader can still see every publication in the lineage, and the result being read is still stored unchanged.
- **The worker's kept lineage is matched by definition.** Two copies of a workflow share it when the fields that identities are derived from are the same: the workflow, its owner or group, and the definition fields. Run-time fields no longer count. These are every workflow field an identity or a proof is derived from: `_execution_digest` hashes the scope, the workflow id and the definition revision, and the walk reads only `id`, `user_id`, `group_id`, `flow`, `limits` and `definition_version`. Two definitions that differ in any one of them never share proofs.
- **A worker hashes the definition it runs once.** Every execution and node identity includes a hash of the whole workflow definition, and a worker derives tens of thousands of them. `workflow_definition_scope` in `functions_workflow_identity.py` computes that hash once when the worker starts. A copy of the workflow reuses it only when each of its definition fields is the very same object as the worker's, as in the runner's shallow copy with its run-time fields, and still holds what it held when the worker started, compared with a private copy taken then. A copy with a field of its own, such as a prompt the runner extended with the run's time, a field changed in place during the run (an item appended, a key set), and a copy that lacks a field the worker's definition holds, even as `None`, are hashed as before. The comparison takes about 4 µs where hashing a 20-task definition takes about 100 µs. Outside a worker nothing is reused.

```mermaid
flowchart TD
    A[A step opens a saved collection] --> B[Prove the lineage once:<br/>identity, content hashes, references, receipts]
    B --> C{Read the next record}
    C --> D[Run still exists]
    D --> E[Reader can still see every publication]
    E --> F[Collection still stored unchanged]
    F --> G[Return the record]
    G --> C
    D -- no --> X[Refuse the read]
    E -- no --> X
    F -- no --> X
```

### Which checks run when

| Check | When | Why |
|---|---|---|
| Node identity, contract version, receipts, selected producers, output references | once per reader | Computed from the workflow definition and from content already verified |
| Size and SHA-256 of the saved results underneath | once per reader | Rows are written once and addressed by their content |
| Frozen loop membership, Repeat admissions and states | once per reader | Journal rows committed as immutable |
| The run's control row | every read | A run can be deleted |
| Publication destinations | every read | A reader can lose a group role or a workspace |
| The result being read | every read | Refuses a read if that result is changed or removed |
| Cancellation, lease, deadline, workflow access | beside every read, by the callers | Unchanged |
| A frozen document item's access, hold and version | every time a body reads the item | Unchanged |

### Behavior to know about

- **A change to a saved row underneath is noticed later.** If a row that the collection was built from is altered in storage while a step is reading, the next step or worker request that opens the collection refuses it. Before, the next read refused it. The application never rewrites these rows, and deleting a run marks its control row first, which every read checks. All three callers of `delete_workflow_run_results` (run deletion in `functions_workflow_runtime.py`, and workflow deletion in `functions_personal_workflows.py` and `functions_group_workflows.py`) tombstone the control row before they delete any result.
- **A deleted run now stops every record reader.** Before, a reader whose lineage had no loop, Repeat or publication did not read the control row, and stopped only once its stored results were gone.
- **The answer check's log records carry a hashed run id.** Four records in the workflow runner logged the raw id. They now log `run_id_hash`, as the runtime's records do. Queries that filter these records on `run_id` need to use `run_id_hash`.

### Files modified

- `application/single_app/functions_workflow_node_results.py`: the reader's recheck and how the kept lineage is matched.
- `application/single_app/functions_workflow_identity.py`: the worker's definition hash, computed once.
- `application/single_app/functions_workflow_runtime.py`: opens that scope beside the worker's own.
- `application/single_app/functions_workflow_runner.py`: the hashed run id in the answer check's log records.
- `application/single_app/config.py`: version 1.0.282.
- `scripts/benchmark_workflow_record_authorization.py` and `scripts/benchmark_workflow_record_authorization_driver.py` (new).
- `functional_tests/cosmos_response_boundaries.json`: refreshed digests. No storage call changed.

### Testing

- `functional_tests/test_workflow_record_authorization_cost.py` (new) counts calls and never times them. It covers:
  - reading records one at a time expands no proof after the open, and a read costs the same for 10 records as for 40;
  - the worker's kept lineage reaches a reader opened with the runner's copy, and never another definition, owner or run;
  - a deleted run, a missing control row, a lost publication destination, and a changed or removed result each stop the next read;
  - a cancelled run stops the worker's check beside its next read, and a withdrawn document item is refused when it is read;
  - an altered row underneath is refused when the lineage is next opened;
  - a worker hashes its definition once for every identity it derives, each identity is the one derived without the memo, a copy with a field of its own is hashed as before, a field changed in place during the run is hashed again, and the memo ends with its worker.
- `functional_tests/test_workflow_handoff_end_to_end.py`: the 200-document case runs again and limits the proofs the whole run may expand. The fixture model now answers the workflow answer check, so the 3-document case passes and is off the known-failures list.
- `functional_tests/test_workflow_loop_reporting.py`: its readers now find the fixture's own run store.

## Validation

The figures come from `scripts/benchmark_workflow_record_authorization.py`. It runs the same accepted hand-off on the code before this change (`e5284954e`) and on this change: For each document Analyze, then Collect, then one report over the collected records.

Assumptions:

- **Storage is in memory, not Azure.** Every figure comes from in-memory stand-ins for the Cosmos containers; nothing ran against Azure Cosmos DB or Blob storage, so their latency is not in the measured times. The "with network" estimate adds 6 ms for every container call, the median Cosmos call seen on a lightly loaded instance.
- **Model replies are scripted**, so no model time is included.
- **Times are processor time on one workstation** that was also running other work. Compare the columns with each other rather than reading the times as absolute. The call and proof counts are exact.
- **Request units are estimates** from the bytes each call returns: a point read is 1 RU per KB (at least 1), a query 2.5 RU plus 1 RU per KB, a write 5 RU plus 1 RU per KB. Measure your own account before relying on them.
- **Blob storage was not run.** With Blob storage each result chunk read below is one Blob download instead of a Cosmos read. Every other count is the same.
- **The code before this change was not run at 200 documents.** At 100 documents it took 477 s with the answer check on and grew about 3.6 times for each doubling of the documents, so 200 documents would take about 30 minutes (extrapolated, not measured).

### Answer check on (the default)

| Documents | Time before | Time after | Proofs before | Proofs after | Container calls before | Container calls after | Estimated RU before | Estimated RU after |
|---|---|---|---|---|---|---|---|---|
| 10 | 7.0 s | 3.1 s | 2,204 | 44 | 20,084 | 9,984 | 67,390 | 40,663 |
| 20 | 17.2 s | 4.1 s | 5,944 | 84 | 46,094 | 18,504 | 178,331 | 76,257 |
| 40 | 65.9 s | 13.0 s | 18,224 | 164 | 121,136 | 35,546 | 644,878 | 149,435 |
| 100 | 476.9 s | 23.3 s | 93,464 | 404 | 528,236 | 86,666 | 5,716,314 | 385,087 |
| 200 | not run | 63.9 s | not run | 804 | not run | 172,818 | not run | 768,080 |

### Answer check off

| Documents | Time before | Time after | Proofs before | Proofs after | Container calls before | Container calls after | Estimated RU before | Estimated RU after |
|---|---|---|---|---|---|---|---|---|
| 10 | 2.6 s | 1.4 s | 986 | 44 | 9,524 | 5,137 | 32,093 | 20,742 |
| 20 | 7.2 s | 2.9 s | 2,746 | 84 | 21,734 | 9,237 | 83,462 | 37,945 |
| 40 | 31.4 s | 5.6 s | 8,666 | 164 | 57,658 | 17,439 | 304,896 | 74,343 |
| 100 | 237.0 s | 14.3 s | 45,626 | 404 | 256,438 | 42,039 | 2,776,186 | 199,534 |
| 200 | not run | 37.3 s | not run | 804 | not run | 83,985 | not run | 398,152 |

At 100 documents with the check on, result chunk reads went from 212,070 to 2,950, and the run returned 5,677 MB from storage before and 266 MB after. Writes are the same before and after. With 6 ms a container call the run would take about 61 minutes before and 9 minutes after (estimate).

### The definition hash, once per worker

The same harness, run later on the same machine while it was less busy. It compares the first commit of this change, which has no memo, with the final code. Times in this table are lower than in the tables above for that reason, so compare its columns only with each other. Proofs and container calls are identical with and without the memo; only the hashing is saved.

| Configuration | Without the memo | With the memo | Proofs | Container calls |
|---|---|---|---|---|
| 10 documents, answer check on | 2.0 s | 1.3 s | 44 both | 9,984 both |
| 20 documents, answer check on | 4.0 s | 2.7 s | 84 both | 18,504 both |
| 40 documents, answer check on | 7.6 s | 4.9 s | 164 both | 35,546 both |
| 100 documents, answer check on | 13.5 s | 12.2 s | 404 both | 86,666 both |
| 200 documents, answer check on | 30.6 s | 27.8 s | 804 both | 172,818 both |
| 10 documents, answer check off | 0.7 s | 0.7 s | 44 both | 5,137 both |
| 20 documents, answer check off | 1.4 s | 1.2 s | 84 both | 9,237 both |
| 40 documents, answer check off | 2.6 s | 2.5 s | 164 both | 17,439 both |
| 100 documents, answer check off | 7.1 s | 6.4 s | 404 both | 42,039 both |
| 200 documents, answer check off | 18.8 s | 16.0 s | 804 both | 83,985 both |

### Many users

Each user runs one 100-document workflow (answer check on) a day. "Busiest hour" assumes every user's run falls in the same hour, the worst case. All figures follow from the counts above and the RU assumption.

| Users | Container calls a day, before | after | Estimated RU a day, before | after | Average RU/s in the busiest hour, before | after |
|---|---|---|---|---|---|---|
| 1 | 528,236 | 86,666 | 5,716,314 | 385,087 | 1,588 | 107 |
| 10 | 5,282,360 | 866,660 | 57,163,141 | 3,850,875 | 15,879 | 1,070 |
| 100 | 52,823,600 | 8,666,600 | 571,631,412 | 38,508,749 | 158,787 | 10,697 |
| 1,000 | 528,236,000 | 86,666,000 | 5,716,314,117 | 385,087,488 | 1,587,865 | 106,969 |

### Before and after

- **Before:** proofs, result reads and time grew with the square of the documents. 100 documents took 477 s of the app's own work with the answer check on, and the 200-document test was skipped.
- **After:** each count grows in step with the documents: 4 proofs for each document, plus a constant. 200 documents take about a minute on the same machine, and the 200-document test runs in CI again.
- **Test runs:** the new test file passes (69 tests), and six of its cost tests fail on the code before the change. The end-to-end hand-off file passes all three cases. All 120 workflow, saved-result and route test files that reach these readers, the runtime or the identity module pass, each run in its own process.
