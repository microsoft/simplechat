# Workspace Monitoring

## Overview

Monitoring is a scheduled run in a group workspace. It compares the documents added since the last run with the group's open [follow-ups](WORKSPACE_FOLLOW_UPS.md) and with its earlier documents, and saves what it finds for a person to review. A run only adds findings. It changes no document and no follow-up.

**Version implemented: 1.0.472** for the service and the API, **1.0.473** for the screens. The screens are in the React interface only.

**Dependencies:** group workspaces, Follow-ups, group workflows with their durable runs, Azure AI Search, Azure Cosmos DB, the default model.

## Technical specifications

### Who can do what

| Action | Who |
| --- | --- |
| See the setup, the runs and the findings | Every member |
| Set it up, turn it on or off, pause it, run it now | The Owner |
| Accept, dismiss or reopen a finding | The Owner and Admins |
| Delete a finding | Nobody. Only deleting the group removes it |

Changes need an active group. In a group that asks for its [workspace agreement](WORKSPACE_AGREEMENTS.md), a member accepts it first.

### What a run does

The steps are fixed. No agent plans them.

1. Choose the group's own documents added since the last run, oldest first, up to the run's limit. Documents another group shared with this one are left out here and in step 3, because a finding keeps its quotes after a share is withdrawn.
2. For each open follow-up, search only those documents. A model judges the passages, ten follow-ups at a time.
3. If **compare with earlier documents** is on, search the group's own documents for passages that match each new document, and compare them. Two new documents are compared once, from the later one.
4. Save the findings, and tell the Owner and Admins if there are any.

With no new documents, the run ends as `skipped` and asks no model.

| Relation | Meaning |
| --- | --- |
| `answers_follow_up` | A new document settles a follow-up |
| `adds_to_follow_up` | It gives information for a follow-up without settling it |
| `conflicts_with_earlier` | It contradicts an earlier document on a fact, date, amount or commitment |
| `connects_to_earlier` | The two together say something neither says alone |

Every finding quotes the passages it rests on. The code checks that each quote is in the passage it names. Only spacing and typography, such as curly quotes, may differ. A finding that fails goes back to the model once. If it fails again it is left out, and the run's `refused` number counts it.

### The screens

A group has a **Monitoring** section under **Automation** while the setting is on. Every member can open it.

- **Findings:** a list beside the finding that is open, under **To review**, **Accepted** and **Dismissed**. Filters choose the source (a new document compared with a follow-up, or with earlier material) or one follow-up. The Owner and Admins accept or dismiss one, or several together. After a decision the next finding opens.
- **Runs:** what each run read, found and used, what it left out, and why it stopped if it did not finish.
- **Setup:** for the Owner. One sentence at the top says what the current choices mean. Looking back shows about how many documents that is, and over how many runs.
- **Elsewhere:** each follow-up shows how many findings wait for a review, and the group's Overview has one line with the total.

The status line says **On** only when a run would start. Otherwise the page names the reason:

| What happened | What the page says |
| --- | --- |
| A run reached its token or time limit | The limit it reached, and that the next run goes on from there |
| The Owner left or can't run workflows, the agreement isn't accepted, workflows were taken away, or the group is read-only | **On, but it can't run**, with the reason |
| The last run failed | When it failed, and that the next run looks at the same documents again |
| The group is being archived or is archived | **Stopped: archived**, or that it is being archived |

If two people change the setup, the second is told. Their page then shows the saved setup with what they typed still in it.

### Whose authority a run has

A run acts as the group's current Owner, looked up when it starts. When the Owner changes, monitoring goes on as the new one. It can read what that person can read in this group, and nothing outside it.

Behind it is one group workflow with a fixed ID, which only monitoring can change. The workflow pages can't edit or delete it, and only the Owner can start it.

### Where a run starts reading

Turning monitoring on starts from that moment, or from up to 365 days back if the Owner chooses. Nothing older is read as new. The place moves only after a run finished all of its documents:

- A failed run is followed by one that reads the same documents again.
- Pausing keeps the place. Documents added meanwhile are read after it is resumed.
- Turning it off and on again starts from the new moment.

### Limits

The Owner may set each limit up to the administrator's. The administrator's always holds, also when it is lowered later.

| Limit | When it is reached |
| --- | --- |
| Tokens per run, minutes per run | The run stops before the next piece of work and ends as `completed_partial`. The next run goes on from there with the same documents. A run always does at least one piece, so one piece can go over a low limit |
| Documents per run | The oldest are read, and the rest wait for the next run |

If a model provider doesn't report tokens, they are estimated from the length of the text.

### When it can't run

The setup answers with two fields. `blocked` is why a run could not start right now, checked on each read. `attention` is what happened at the last scheduled time, and stays until a run ends well. The Owner and Admins get one notification for each `attention` reason, and monitoring goes on by itself when the reason is gone.

| Code | Reason |
| --- | --- |
| `workspace_read_only` | The group is locked or has uploads turned off |
| `owner_unavailable` | The group has no Owner, or the Owner can't run group workflows here |
| `workspace_agreement` | The Owner has to accept the workspace agreement |
| `workflows_unavailable` | The group can't use workflows. Only in `blocked` |
| `workspace_archiving`, `workspace_archived` | The group is being archived, or is archived. Only in `blocked` |
| `run_failed` | The last run failed. Only in `attention` |

### Reviewing findings

A finding is new, accepted or dismissed. Dismissing asks for a reason: `not_relevant`, `already_known`, `wrong` or `other`. Accepting a finding about a follow-up adds an entry to that follow-up's history and leaves it open. Every decision stays on the finding, with who made it and when.

The same document and subject make one finding, so a dismissed one doesn't come back. A new version of the document is a new document. If it leads to a finding about the same subject, `follows` names the dismissed one.

### Storage

One container, `group_monitoring_records`, partitioned by `/group_id`. It holds the group's setup (type `monitor`) and its findings (type `finding`). The Bicep and Terraform deployments create it, the application creates it on start if it is missing, and backups include it with the other workspace data. Runs are stored with the other group workflow runs.

### API

All paths start with `/api/groups/<group_id>/monitoring`. Every route answers 404 while `enable_workspace_monitoring` is off.

| Route | Action |
| --- | --- |
| `GET` | The setup, its state, the next run, the run under way (`run_is_waiting` when it stopped part-way), `blocked` and `attention` |
| `PUT` | Save settings. Takes `schedule`, `compare_earlier`, `what_matters`, `limits` and `revision`. The first save needs a schedule and leaves monitoring off |
| `POST /turn-on` | Start. Takes `look_back_days`, from 0 to 365 |
| `GET /look-back?days=<n>` | For the Owner: how many documents were added in the last `n` days, counted up to 10,000 |
| `POST /pause`, `/resume`, `/turn-off` | Change the state |
| `POST /run` | Start a run now |
| `GET /runs`, `/runs/<run_id>` | The latest 50 runs, or one, with the numbers under `monitoring` |
| `GET /findings` | List. Takes `state`, `about` (`follow_up` or `document`), `follow_up_id`, `run_id`, `relation`, `page` and `page_size`. `total` follows the filters, and `counts` has every finding in each state |
| `GET /findings/summary?state=<state>` | How many findings are in a state, in all and for each follow-up |
| `GET /findings/<id>` | One finding with its quotes and reviews |
| `POST /findings/<id>/review` | Takes `decision` (`accept` or `dismiss`), `reason`, `note` and `revision` |
| `POST /findings/review` | The same decision for up to 50 findings, in `ids`. The answer names any that were left |
| `POST /findings/<id>/reopen` | Takes `revision` |

A schedule is a workflow calendar schedule: `{"kind": "calendar", "frequency": "weekdays", "time_of_day": "06:00", "timezone": "America/New_York"}`.

### Activity log

Changes to monitoring, runs that read documents, and each decision about a finding are recorded with types that start with `workspace_monitoring_`. A run's record has its numbers, not what it found.

### Legal hold, archives and group deletion

- **Legal hold:** a group on hold can't be deleted, so it keeps its setup and findings. Monitoring still runs, because it only adds.
- **Archives:** no run starts in a group that is being archived or is archived, and a run that is under way stops before its next piece of work. Members can still read the findings.
- **Archive packages:** a package holds the setup and every finding in `monitoring/`, even while the setting is off. See [Workspace Archive Package](WORKSPACE_ARCHIVE_PACKAGE.md).
- **Group deletion:** the setup, the findings and the managed workflow with its runs are deleted after the group. If some can't be, the reason is in the application log, and Control Center reports it to the administrator.

### Configuration

| Setting | Default | Range |
| --- | --- | --- |
| `enable_workspace_monitoring` | Off | Needs `enable_group_workspaces`, `enable_workspace_follow_ups` and `allow_group_workflows` |
| `workspace_monitoring_most_frequent` | `daily` | `daily` or `weekly` |
| `workspace_monitoring_max_tokens_per_run` | 1,000,000 | 50,000 to 10,000,000 |
| `workspace_monitoring_max_documents_per_run` | 25 | 1 to 500 |
| `workspace_monitoring_max_run_minutes` | 30 | 5 to 240 |

Follow-ups and group workflows can't be turned off while monitoring is on. Turning monitoring off keeps its records.

### Files

- `functions_workspace_monitoring_policy.py`: the names, the limits and when a group can be monitored
- `functions_workspace_monitoring.py`: the setup, its states, and starting runs
- `functions_workspace_monitoring_run.py`: one run
- `functions_workspace_monitoring_findings.py`: saving and reviewing findings
- `route_backend_workspace_monitoring.py`: the API
- `application/v2_ui/src/pages/workspace/MonitoringSection.tsx`, `MonitoringFindings.tsx`, `MonitoringSetup.tsx`: the section
- `application/v2_ui/src/lib/workspaceMonitoring.ts`: its requests and wording
- `functions_workflow_runner.py`, `functions_workflow_execution_access.py`, `background_tasks.py`: carrying out the run, who may start one, and the schedule

## Usage

1. In Admin Settings, open **Workspaces**. Turn on **Follow-ups** and **Workspace Monitoring**, and set the limits.
2. As the group's Owner, open **Monitoring** in the group and choose **Set up monitoring**. Choose a schedule, say what matters to the team, and set lower limits if you want them.
3. Choose where to start from, then **Save and turn on**.
4. The Owner and Admins open **Monitoring** and accept or dismiss each finding under **To review**.

## Testing and validation

- `functional_tests/test_workspace_monitoring_setup.py`: access, settings, states, the managed workflow, scheduling, archive, legal hold and group deletion
- `functional_tests/test_workspace_monitoring_run.py`: what a run reads, quotes, limits, going on after a stop, failures and notices
- `functional_tests/test_workspace_monitoring_findings.py`: reviewing findings

- `functional_tests/test_v2_workspace_monitoring_logic.mjs`: the wording of each state, and what the forms send
- `ui_tests/test_v2_workspace_monitoring.py`: the screens in a browser, for the Owner, an Admin and a member

The first three run the real services, routes, scheduler and workflow engine. Storage, search and the model are stand-ins, so they don't measure how good the findings are.

### Limitations

- The screens are in the React interface only.
- Group workspaces only.
- A follow-up is compared with documents added after monitoring last read. Adding a follow-up doesn't search older documents.
- Step 3 compares the opening of a new document, about 12,000 characters, not all of it.
- It reads the group's documents only, not the web or connected sources.
