# Agent Steps Bounded by the Plan Step Limit Fix

## Header

- **Title:** A plan could hold only one agent step, so a request that named two agents was refused
- **Version:** 1.0.172
- **Issue:** In test run 22 (build 1.0.170), case OAGT-04 asked: "Ask the Health Reviewer and the Logistics Reviewer to each review the training site plan, then show me where they agree and where they conflict." Both agents existed and no agent was selected for the turn. The accepted plan had one compose step. Its rationale said the agent capability "permits only one agent step per plan". Neither agent ran, and the answer then said it could not tell whether such a limit existed. It was the run's only failed case.
- **Root cause:** the `agent_invoke` capability carried its own limit, `max_per_plan: 1`, in `functions_orchestration_registry.py`. It was set because each agent step builds its agent's kernel from scratch. The plan validator's per-capability count rule (`functions_orchestration_schema.py`, "The plan exceeds a capability work limit.") enforced it. The capability list the planner reads showed it as `max_per_plan: 1`, so the planner did not try a second agent step and planned none at all.

## Technical details

### Decision

Agent steps are bounded only by the plan's own step limit: the admin setting **Maximum steps in a plan** (`chat_orchestration_max_steps`, default 8), never more than 30 (`PLAN_HARD_MAX_STEPS`). There is no separate agent number, no new rule and no planner prompt text.

### Where the limit was, and what changed

| Place | Before | After |
| --- | --- | --- |
| `functions_orchestration_registry.py`, `agent_invoke` descriptor | `max_per_plan: 1` | `max_per_plan: None`, the same as `compose`, `action_invoke` and `render_file` |
| `functions_orchestration_schema.py`, per-capability count rule | refused a second agent step (`result_step_limit`, "capability work limit") | unchanged code; it skips a capability whose limit is `None` |
| Planner capability list (`build_planner_capability_projection`) | showed `"max_per_plan": 1` | shows `"max_per_plan": null` |
| Step checkpoint fingerprint (`functions_orchestration_checkpoints.py`) | included `max_per_plan: 1` | includes `None`. An agent step checkpointed before the upgrade is not reused after it and runs again. This happens once, for runs paused across the deploy. |

Other bounds stay as they are. They limit time or agent-to-agent calls, not how many agent steps a plan holds:

- **Agent-to-agent calls:** `DelegationBudget.maximum` (10) is shared by all of a run's steps. A step's own agent does not count against it.
- **Delegation limits:** depth 3 (`MAX_DELEGATION_DEPTH`) and a 120-second call timeout (`DELEGATION_TIMEOUT_SECONDS`).
- **Step and run timeouts:** 180 seconds per step and 900 seconds per run (`functions_orchestration_timing.py`). Steps run one after another, so a plan with many long agent steps can reach the run timeout.

The agent step adapter (`run_agent_invoke`) already handled more than one agent step in a run. It keeps each step's own tool citations and usage records. Plan approval is per plan, so two agent steps need one approval. `external_effects` affects only the confirmation before a failed agent step is retried.

### The measurement record

`agent_delegation_runtime._build_local_agent` is the one place every local agent call builds its kernel. It is used by orchestration agent steps, delegated agents, agent chat, and the credential and user-input continuations. It now logs once per build, at INFO:

`[AGENT_DELEGATION] Agent kernel built.`

| Field | Meaning |
| --- | --- |
| `build_seconds` | The whole build: core plugins, the agent's configuration, Key Vault secrets, its plugins and schema reads |
| `core_plugin_seconds` | The shared core plugins, part of `build_seconds` |
| `construction_profile` | `agent-core`, `per-user` or `global` |
| `plugin_count` | Plugins on the built kernel |
| `delegation_depth` | 0 for a step's own agent, higher for an agent another agent called |

The record has no agent name, user id or conversation id. Foundry agents build no local kernel and do not log it.

### Files modified

- `application/single_app/functions_orchestration_registry.py`: `agent_invoke` `max_per_plan` is `None`. The comment gives the reason and names the measurement record.
- `application/single_app/agent_delegation_runtime.py`: `_build_local_agent` times the build and calls `_log_kernel_built`.
- `functional_tests/test_orchestration_agent_steps_bounded_by_plan_limit.py`: new.
- Planner golden fixtures `functional_tests/test_support/orchestration_workflow_{handoff,results,run_wait,runs,setting}_off_golden.json` were recaptured through pytest. Every difference is `agent_invoke`'s `max_per_plan`, from 1 to null (11, 4, 2, 2 and 1 occurrences). Each test's header records the recapture.
- `docs/admin/orchestration.md` and `docs/explanation/features/CHAT_ORCHESTRATION.md`: the one-agent limit is replaced by the step limit and the measured load.
- `application/single_app/config.py`: version 1.0.172.

## Measurement: what an added agent step costs

Source: the deployed test application's own telemetry and saved runs, read-only, for 2026-12-08 16:00 to 2026-12-11 01:05 UTC (builds up to 1.0.170).

**Kernel load, before this change.** The existing records `[SK_LOADER] load_single_agent_for_kernel starting` and `... completed` were paired by server instance, conversation and user. That gave 82 loads, with none left unpaired. These records cover the agent's own configuration, Key Vault secrets, plugins and schema reads. They do not cover the core plugins that come before them, which is why the new record exists.

| Loads | Min | Median | Mean | p90 | Max |
| --- | --- | --- | --- | --- | --- |
| All 82 (24 conversations, 3 days) | 0.38 s | 1.02 s | 1.14 s | 1.71 s | 3.25 s |
| Run 22 only (24 loads) | | 0.89 s | 1.02 s | | 3.25 s |

By size: 41 loads took under 1 s, 34 took 1–2 s, 7 took 2–5 s, and none took longer.

**The whole agent step, for scale:**

- **Orchestration:** one orchestration agent step ran in those three days. It took 50.3 s in a three-step run of 333 s, and its load took 1.21 s, 2.4 % of the step.
- **Agent chat:** run 22's 12 agent chat turns took 12.1 to 59.0 s from question to answer (median 33.8 s), with 5 to 14 tool calls each. Those 12 agent turns and one other reply in the same conversations made 24 loads, about two per turn.

**Before and after for OAGT-04:**

| | Build 1.0.170 (before) | 1.0.172 (after) |
| --- | --- | --- |
| Agent steps the validator accepts | 1; a second is refused, "The plan exceeds a capability work limit." | Up to the step limit minus the answer step: 7 at the default 8, 29 at 30 |
| What the planner is shown | `agent_invoke` `max_per_plan: 1` | `max_per_plan: null` |
| The run 22 turn | One compose step that explains a limit; no agent ran | The two-reviewer plan (one agent step per reviewer, both bound into the comparing compose step) validates |
| Added time per extra agent step | – (refused) | One more kernel load (about 1 s, up to 3.3 s) plus that agent's own model and tool time (tens of seconds). Steps run one after another, so two reviewers take about twice one reviewer. |

**What a cache of loaded agents could save (future item).** Assumptions, labeled:

- 1.0 s is the median load from the table above. It leaves out the core plugins, so the new record will raise it.
- Each user runs 10 agent steps a day, chat or orchestration.
- A cache would save the whole load on every step after the first.

| Users | Agent steps a day | Load time a day | Share of agent time (at about 30 s a step) |
| --- | --- | --- | --- |
| 1 | 10 | 10 s | about 3 % |
| 10 | 100 | 1.7 min | about 3 % |
| 100 | 1,000 | 17 min | about 3 % |
| 1,000 | 10,000 | 2.8 h | about 3 % |

The load is a small, fixed part of each agent step; the agent's own model and tool calls take most of it. Read `build_seconds` from the next test run before deciding on the cache.

## Validation

### Tests

`functional_tests/test_orchestration_agent_steps_bounded_by_plan_limit.py`:

- `test_the_oagt_04_plan_runs_both_reviewers`: the two-reviewer plan validates. Both agent steps are kept, and the compose step depends on both.
- `test_agent_steps_are_bounded_by_the_plan_step_limit_only[3, 8, 30]`: agent steps up to the step limit minus one, plus the answer step, validate. One more agent step is refused by the plan step rule, which reports the plan's size and limit (`plan_step_count`, `plan_step_limit`), not by the capability rule.
- `test_the_planner_is_shown_no_agent_limit`: `agent_invoke` has no limit in the registry or the planner's capability list; `document_inspect` (4) and `workflow_propose` (1) keep theirs.
- `test_each_agent_kernel_build_is_recorded_with_its_time`: two builds give two records, each with exactly the five typed fields, `build_seconds >= core_plugin_seconds >= 0`, and no agent name, user id or conversation id.

Before and after: the same file on unchanged Development (1.0.170) fails all 6 cases. The two-reviewer and step-limit cases are refused with "The plan exceeds a capability work limit.", the planner list shows 1, and no build record is written. On this branch all 6 pass.

Targeted run on this branch: every functional test file that references `agent_invoke`, `max_per_plan`, the capability registry, `agent_delegation_runtime` or `_build_local_agent`, plus the five planner goldens. That is 102 files, one pytest process each, and all pass. `test_orchestration_harness_execution.py` (729 passed) and `test_orchestration_workflow_handoff_imports.py` (31 passed) timed out with six files at once and passed when run alone. The docs checks (release notes integrity, link integrity, site quality, release catalog parity, published references, app surface coverage) pass. The Cosmos boundary review reports 0 gaps. CI runs the rest.

### Limitations

- Whether the planner now writes two agent steps for OAGT-04 is shown by the next test run, not by these tests. The planner is no longer told a limit, and the validator accepts the plan.
- An agent the user has selected for the turn narrows the agent list to that one agent. That is the user's choice, not a count. Such a plan can call that agent more than once but cannot name another. OAGT-04 had no agent selected.
- Caching a loaded agent is not part of this change.
