# Cosmos Contract Check Shards Fix

## Header

- **Title:** Run the Cosmos response contract tests in parallel shards
- **Version:** 1.0.218
- **Fixed in:** 1.0.218
- **Issue:** The Cosmos Response Contracts check (`cosmos-contracts`) took 30 to 50 minutes on every pull request that touched Python. Pull requests waited on it more than on any other check.
- **Root cause:** All 161 contract test files ran in one pytest process, on one of the runner's four cores. Collection alone (importing every file and the application modules they pull in) took 5 to 6 minutes, and about a dozen files that start fresh interpreters per case took 2 to 5 minutes each, one after another. A separate step ran three plugin runtime files in another single process for 5 to 9 minutes.

## Technical details

### Files modified

| File | Change |
|---|---|
| `.github/workflows/cosmos-response-contract-check.yml` | One job becomes `review`, a four-shard `contracts` matrix and the `cosmos-contracts` roll-up; superseded runs of the same pull request are cancelled |
| `scripts/check_cosmos_response_boundaries.py` | `--run-contracts` runs one pytest process per file, several at once; new `--shard K/N` and `--jobs`; the three plugin runtime files join the core contract list |
| `functional_tests/test_cosmos_contract_shards.py` | New: shard coverage, runner failure handling, workflow shape |
| `functional_tests/test_cosmos_contract_runner.py` | Updated for one child process per file |
| `functional_tests/test_staging_ui_cicd_workflow.py` | The old single-job assertion moves to the new test file |
| `.github/instructions/cosmos-response-boundaries.instructions.md`, `docs/contributing/testing.md`, `docs/explanation/features/PYTHON_BACKEND_TEST_REVAMP_PLAN.md` | Describe the jobs, the roll-up and the local shard command |

### Jobs

| Job | Check name | What it runs |
|---|---|---|
| `review` | `review` | Install; the dependency and publishing safeguards and the shard test; the inventory review (`check_cosmos_response_boundaries.py`) |
| `contracts` (matrix 1 to 4, `fail-fast: false`) | `contracts (shard K of 4)` | Install; warm the tokenizer data; `check_cosmos_response_boundaries.py --run-contracts --shard K/N`, which reviews the inventory again and runs its slice |
| `cosmos-contracts` | `cosmos-contracts` (unchanged) | `if: always()`, needs every other job, fails unless each finished with `success` (a skipped or cancelled job fails it too) |

The shard count is written once, in the matrix; the command reads N from `strategy.job-total`, so the two cannot disagree.

### How the selection is split

`--run-contracts` builds the same selection as before (the core list plus every test an owner or double names as runtime evidence), groups it by file, sorts the files by name and, with `--shard K/N`, takes every Nth file starting with the Kth. This is the rule `scripts/run_tests.py` uses for the functional suite, and its `K/N` parser is reused. No list of files is kept by hand: a new evidence file lands in a shard by its name. All selectors of a file go to the same shard; a whole-file selector already covers that file's test ids.

Each file runs in its own pytest process (`os.cpu_count()` at once), so a shard uses all four cores without sharing state between files, as in the functional suite. The selectors go in an argument file per process, so long test ids still fit the Windows command-length limit.

Each file reports `ok`, `FAILED`, `TIMEOUT` (stopped after 20 minutes) or `EMPTY` (pytest collected no tests) with its time and pytest summary; anything but `ok` fails the shard and prints the end of the file's output. The run ends with the number of files and tests passed and the failed files. CI logs now carry a time for every contract file.

### What stays guaranteed

- **Every test still runs on every pull request.** The three plugin runtime files (`test_plugin_discovery_identity.py`, `test_orchestration_document_action_end_to_end.py`, `test_orchestration_document_loader_reliability.py`) move from their own step into the contract selection as whole files. The end-to-end file was in both before; it now runs once.
- **The network is blocked before collection in every process.** Every child is started with `-p test_support.cosmos_network_guard`, which patches socket and DNS calls in `pytest_sessionstart`, before any test module is imported.
- **The tokenizer data is fetched before the block** in every shard, into the same workspace cache, so token counting stays real.
- **The owner/double review gates the result**, as its own job and again at the start of every shard.
- **One required check with the existing name.** No branch protection or ruleset names `cosmos-contracts` today (the only required check is `enforce-branch-flow`), so no repository setting changes.

### Tests

`functional_tests/test_cosmos_contract_shards.py` (also run by the `review` job, so a pull request that only edits the workflow still runs it):

- On the real inventory, for every shard count from 1 to 8: every contract file is in exactly one shard, every selector exactly once, and every selected test runs on its own or inside its whole file. A contract test in no shard or in two fails this test.
- Every selected file exists; the plugin runtime files are selected whole.
- `--shard` uses `run_tests.py`'s rule, refuses `5/4`, and is refused without `--run-contracts`.
- A shard runs only its files; a failed, stopped or empty file fails the run, is named, and does not stop the other files.
- The workflow: `review`, `contracts` and `cosmos-contracts` only; the matrix is 1..N without gaps; the shard command uses `matrix.shard` and `strategy.job-total`; the tokenizer step precedes it; the roll-up needs every other job and accepts only `success`; superseded runs are cancelled; no `-k`, `--maxfail`, `--deselect`, `--ignore` or `continue-on-error`; every action is pinned to a commit SHA.

`functional_tests/test_cosmos_contract_runner.py` checks the child command (guard before the selectors, argument file per file, environment, timeout), argument-file clean-up, and a real child process that sees the guard active before collection.

### Impact

Wall-clock time of the check falls from 30 to 50 minutes to the time of the slowest shard. Runner-minutes stay about the same: total test CPU rises (each file imports the application itself) but is spread over four cores in each of four runners. If a shard grows well past the others, raising the matrix to 6 shards is a one-line change.

## Validation

### Before the change

- One run in detail (2026-12-13): install about 1 minute, review 51 seconds, plugin step 6 minutes 54 seconds (50 tests), contracts 31 minutes 12 seconds (3,146 tests and 787 subtests). Ten recent runs: plugin step 5 to 9 minutes, contracts 22 to 40 minutes.
- Every one of the 163 files, run alone with its contract selectors and the network guard: all passed, 3,187 tests in total, which is the single process's 3,146 plus the 41 plugin tests not already in the selection.

### Benchmarks

Times are job start to job end as GitHub reports them; wall-clock is from the first job's start to the roll-up's end. Queueing was under 10 seconds in every run.

**Before:** the old single job, ten successful pull request runs on 2026-12-14 (00:31 to 06:33 UTC), the last of them PR 2221's final run before it merged into Development:

| | Wall-clock | Runner-minutes |
|---|---|---|
| Fastest | 29.5 min | 29.5 |
| Median | 38.6 min | 38.6 |
| Slowest | 51.1 min | 51.1 |
| PR 2221's last run (run 49227978312) | 50.3 min | 50.3 |

**After:** this pull request's first run (run 49277891030):

| Job | Time | Files | Tests passed |
|---|---|---|---|
| `review` | 2.5 min | | |
| `contracts (shard 1 of 4)` | 9.1 min | 41 | 974 |
| `contracts (shard 2 of 4)` | 12.4 min | 41 | 700 |
| `contracts (shard 3 of 4)` | 6.0 min | 41 | 793 |
| `contracts (shard 4 of 4)` | 9.0 min | 40 | 720 |
| `cosmos-contracts` roll-up | 0.1 min | | |
| **Whole check, wall-clock** | **12.6 min** | **163** | **3,187** |
| **Runner-minutes, all jobs** | **39.1** | | |

- **Result:** 12.6 minutes against a median of 38.6 (about 3x faster), and against 29.5 to 51.1 minutes before. The 11 to 13 minute estimate held. Runner-minutes are about the same: 39.1 against a median of 38.6.
- **Same tests:** 3,187 passed, which is the old job's 3,146 plus the 41 plugin tests that only the separate plugin step used to run.
- **Shard balance:** shard 2 sets the wall-clock. By the sort-by-name rule, it holds the two slowest files: `test_orchestration_document_loader_reliability.py` (474 s with three other files running beside it; 278 s alone) and `test_plugin_discovery_identity.py` (287 s). The shard ended when the loader file did. Every other shard finished in 9 minutes or less.
- **If the check needs to be faster:** six shards (a one-line matrix change) would move one of those two files into another shard. The floor is then that single file, about 8 to 10 minutes with setup. It would add two more runners' setup, about 5 runner-minutes.
