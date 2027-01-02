# Workspace agent setup reads

Version 1.0.431 · [Issue #2466](https://github.com/microsoft/simplechat/issues/2466)

## Cause and impact

In Workspace Mode, `load_user_semantic_kernel` selected an agent, checked its scope,
then fetched the user's settings a second time to select it again. It also fetched
personal action manifests and, when enabled, global manifests. The merged list
never reached the agent builder.

The loader now uses the selection it checked, including any request override and
resolved conversation group. Action migration still runs before the core plugins
load. Agent construction still resolves governed actions for the selected scope.
No settings, permissions, kernels or credentials are cached across builds.

## Validation

Run `python -m pytest functional_tests/test_workspace_agent_setup_reads.py`. The
tests exercise the loader and scope helpers inside Flask request contexts with
the store and downstream builder replaced by test doubles. They check selection
when names collide, group validation, request overrides, the no-agent path and
a changed selection on a second build.

The table counts calls to user settings, governed personal actions and governed
global actions, respectively, before handing off to the agent builder. Timings
are local medians in milliseconds on Python 3.12, with a synthetic 3 ms delay per
counted call. Each row alternated 15 builds per version against `b5f4122`. These
measurements exclude model initialization, downstream action loading and chat.

| Selection | Merge global | Calls before | Calls after | ms before | ms after |
|---|---|---|---|---:|---:|
| Personal | Off | 2 / 1 / 0 | 1 / 0 / 0 | 10.40 | 3.54 |
| Personal | On | 2 / 1 / 1 | 1 / 0 / 0 | 13.74 | 3.68 |
| Global | On | 2 / 1 / 1 | 1 / 0 / 0 | 13.45 | 3.46 |
| Group | Off | 2 / 1 / 0 | 1 / 0 / 0 | 10.50 | 3.66 |
| Group | On | 2 / 1 / 1 | 1 / 0 / 0 | 13.65 | 3.69 |
| None | Off | 1 / 0 / 0 | 1 / 0 / 0 | 3.37 | 3.43 |

Actual latency depends on the store, network and other agent setup stages.
No deployed Azure services were used.
