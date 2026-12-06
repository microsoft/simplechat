# A Step After a Run's Publish No Longer Reports Its Saved Answer as Failed

Version: 1.0.28
Fixed in: 1.0.28

Item 34 of section 5.1 of
[ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](../features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md): the
part that 1.0.9 ([ORCHESTRATION_FILES_AND_RUN_ENDINGS_FIX.md](ORCHESTRATION_FILES_AND_RUN_ENDINGS_FIX.md))
left open, an error between a run's publish and its close.

## Issue

`HarnessExecution._finalize` publishes a run's answer, reads it back and saves the run's record
as saved (`message_saved: true`, `finalization_status: saved`). Three steps then ran before it
built the client's final event and closed the run:

| Step | What it does | What could escape it |
| --- | --- | --- |
| `_touch_conversation` | Adds the answer's cited documents and Microsoft 365 items to the conversation and sets its last update, under the conversation's ETag | Its three imports, which were outside its `try` |
| `_mirror_to_shared_thread` | Posts the answer to a shared conversation's thread | Its import, which was outside its `try` |
| `log_plan_token_usage` | Writes one token usage row per model | Nothing in practice, since it catches its own errors, but nothing guarded the call |

### Root cause

An error that escaped one of these steps left `_finalize` and reached `_finish`. `_finish` then:

- saved the run as failed (`message_saved: false`, `finalization_status: failed`,
  `recovery_blocked_code: message_not_saved`);
- logged the outcome as failed;
- told the client that the run failed and its message was not saved.

The answer stayed published, so the conversation showed the answer when it was reloaded, while
the run's record said its message was not saved. The steps after the failing one did not run.

This was found by reading the code when item 34 was fixed in 1.0.9. It was not seen in a run.

## What changed

- `_finalize` calls each of the three steps inside its own `try`. An error is logged through
  `_log_failure` with its type, its code location (`error_site`) and a closed stage:

  | Stage | Record |
  | --- | --- |
  | `conversation_touch` | "The saved conversation index could not be refreshed." |
  | `shared_thread_mirror` | "A published answer could not be mirrored to its shared conversation." |
  | `usage_report` | "A saved run's token usage could not be reported." |

  The next step still runs. The client is told the outcome the saved record holds, as it has
  been for an error after the close since 1.0.9.
- `_touch_conversation` and `_mirror_to_shared_thread` no longer catch their own errors. The
  guard in `_finalize` is the one place each error is logged, so it is logged once, with the
  step's stage. Before this change:
  - an error inside the refresh was logged with the general stage `execution`;
  - an error inside the mirror was logged by the collaboration module ("A shared conversation
    message was not mirrored.", stage `answer`), without the run's hashed ids. A question's
    mirror, in the planning route, still logs that record.
- `log_plan_token_usage` is unchanged and still catches its own errors. The guard covers what
  escapes it.
- An application error that carries its own stage is logged with that stage, as every
  `_log_failure` record is. The record's text still names the step.
- No setting. A record carries the stage, the error's type and code location, and the run,
  conversation and turn ids as hashes. It carries no message text and no user identifier.

## Files modified

- `application/single_app/functions_orchestration_execution.py`: the three stages, the guards
  in `_finalize`, and the two steps without their own `try`.
- `application/single_app/config.py`: version 1.0.28.
- `functional_tests/cosmos_response_boundaries.json`: `_finalize` and `_touch_conversation`
  re-reviewed. Their bodies changed, but no Cosmos call, response consumer or ETag condition
  did. The module digest is refreshed for the module's other three owners.
- `docs/explanation/features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md`: item 34 and one paragraph
  in 5.1.1.
- `docs/explanation/release_notes.md` and the generated release notes pages.

## Testing

New `functional_tests/test_orchestration_run_endings_after_publish.py` (5 tests). The tests run
on the real harness: bootstrap, leases, message store and run record.

- For each step, the step raises. The test checks that:
  - the client is told that the run completed with its message saved;
  - the saved record says completed and saved, and the answer stays published;
  - every step still runs, once and in order;
  - exactly one record names the step's stage and `RuntimeError`, and the stage reaches the log
    as its value;
  - no error text reaches the client or the log.
- An error raised inside the real conversation refresh is logged once, by `_finalize`, with the
  stage `conversation_touch` and its location in `_touch_conversation`.
- The version.

Against the code before this change, the three step tests fail. The run's record is saved as
failed, and the client is told "The explanation could not be saved. Reload this run to check its
durable status." The refresh test also fails, because its record's stage is `execution`.

Run locally, one pytest process per file: 65 files, 2,587 tests passed, 4 expected failures
(xfail), none failed. The files are:

- the 57 files that use the harness test environment (`HarnessEnvironment` or its fixtures),
  the new file among them;
- the three files that read these functions' source;
- the Cosmos evidence files for the module's owners, and the shared conversation tests.

After Development (1.0.26) was merged in and the version moved to 1.0.28, the closest files
were run again and passed: the new file, the 1.0.9 file, the three source readers, the
inventory test and the release notes test.
`scripts/check_cosmos_response_boundaries.py` reports no review gaps. The full suite is left to
CI.

## Not changed

- After three lost ETag conditions in a row, the conversation refresh stops without saving and
  without a log record.
- The chat content incident record between the publish and the close was already guarded (its
  import is inside its `try`). It keeps the general stage `execution`.
- An error after the close is handled as in 1.0.9.
