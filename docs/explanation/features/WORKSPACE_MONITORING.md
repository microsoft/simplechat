# Workspace Monitoring

## Overview

Monitoring is a scheduled run in a group workspace. It compares the documents added since the last run with the group's open [follow-ups](WORKSPACE_FOLLOW_UPS.md) and with its earlier documents, and saves what it finds for a person to review. A run only adds findings. It changes no document and no follow-up.

**Version implemented: 1.0.472** for the service and the API, **1.0.473** for the screens, **1.0.482** for the web search, **1.0.490** for the agents. The screens are in the React interface only.

**Dependencies:** group workspaces, Follow-ups, group workflows with their durable runs, Azure AI Search, Azure Cosmos DB, the default model. Asking agents also needs group agents.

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

The steps are fixed. No agent plans them, and an agent that is asked decides only what to look up for one follow-up.

1. Choose the group's own documents added since the last run, oldest first, up to the run's limit. Documents another group shared with this one are left out here and in step 3, because a finding keeps its quotes after a share is withdrawn.
2. For each open follow-up, search only those documents. A model judges the passages, ten follow-ups at a time.
3. If **compare with earlier documents** is on, search the group's own documents for passages that match each new document, and compare them. Two new documents are compared once, from the later one.
4. Save the findings, and tell the Owner and Admins if there are any.

After the documents it [searches the web](#searching-the-web) and [asks the group's agents](#asking-the-groups-agents), if those are on.

With no new documents and no check outside due, the run ends as `skipped` and asks no model.

| Relation | Meaning |
| --- | --- |
| `answers_follow_up` | A new document settles a follow-up |
| `adds_to_follow_up` | It gives information for a follow-up without settling it |
| `conflicts_with_earlier` | It contradicts an earlier document on a fact, date, amount or commitment |
| `connects_to_earlier` | The two together say something neither says alone |

Every finding quotes the passages it rests on. The code checks that each quote is in the passage it names. Only spacing and typography, such as curly quotes, may differ. A finding that fails goes back to the model once. If it fails again it is left out, and the run's `refused` number counts it.

### Searching the web

Off by default. The administrator allows it with **Monitoring May Search the Web**, and the Owner then turns it on for the group in the setup, under **Outside sources**. The API calls the choice `web_search`:

| Field | Values |
| --- | --- |
| `on` | `true` or `false` |
| `how_often` | How often each follow-up is looked up: `every_run`, `weekly` or `monthly` |
| `follow_ups` | `chosen`: only those with `look_outside` on. `all`: every open one except those with `look_outside` off. The setup shows how many each choice covers |

**What is sent.** Only the follow-up's search terms, or its title when it has none. The search adds the date, and a fixed instruction for the search agent. The detail, the group's name, its documents and its criteria are never sent to the web search. The search uses the provider and the identity the administrator set up under Search. Each search is recorded before it is sent, and `GET /runs/<run_id>` lists them all under `searches`.

**What becomes a finding.** The group's model reads the pages that were not judged for that follow-up before, up to ten at a time. It sees the follow-up's title and detail, and what matters to the team. A finding is `answers_follow_up` or `adds_to_follow_up`, and quotes text the search returned for one page. A page that a search names without saying anything from it can't support a finding.

**When a page is judged again.** A dismissed finding stays dismissed, and a page that was not relevant is not judged again, except when:

- the search gives a newer date for the page than before. Only Web IQ gives dates; or
- a person changes the follow-up's title, details or search terms and ticks **Review previous results** (`check_outside_again`). A finding that still waits for a review, or was accepted, is left alone.

A new finding then names the dismissed one in `follows`.

**When a follow-up is checked.** The first time, when its interval has passed, when its search terms changed, and when the last check failed. Over the limit for each run, those waiting longest come first. The run reads its documents before it searches, and web checks that are left never make the next run read documents again.

**When a search fails.** The run goes on, ends as `completed_partial`, and the next run tries that follow-up again. After three failures in a row it stops searching. `attention` is then `web_search_failed`, told once.

The run's numbers are under `monitoring.web`: `due`, `checked`, `searches`, `results`, `new_results`, `failed`, `failed_searches` and `waiting`. `failed` counts follow-ups, also those whose pages were found but could not be judged. Its tokens are in `tokens.web`. They count what the search agent and the model report.

### Asking the group's agents

Off by default. The administrator allows it with **Monitoring May Ask the Group's Agents**, and the Owner then chooses up to five of the group's own agents. The API calls the choice `agents`:

| Field | Values |
| --- | --- |
| `agent_ids` | The agents to ask. Empty means off |
| `how_often` | `every_run`, `weekly` or `monthly`, for each follow-up and agent |
| `follow_ups` | `chosen` or `all`, with the same meaning as for the web search. A follow-up's `look_outside` covers both |

**Which agents.** Only agents that belong to this group and run in the application. An agent that runs in Foundry decides there what it does, so it can't be chosen. Personal and shared agents can't be chosen either. A run finds an agent by its ID, and never uses another one in its place.

**Which actions.** A run has nobody to sign in, so each of the agent's actions is checked when the Owner opens the setup and again in every run. One that can't be used is left out, and the agent works without it:

| `left_out` | Reason |
| --- | --- |
| `action_needs_sign_in` | It uses a person's own account, such as Microsoft 365 or any action with delegated sign-in, or a credential each person saves |
| `action_not_supported` | Its type or its sign-in is not on the list monitoring knows. A new type is left out until it is added |
| `action_has_no_reads` | None of its functions is known to only read |
| `action_not_available` | It was removed, turned off or could not be loaded |

Actions that can be used sign in with a key, a connection string, a service principal, a managed identity or a stored identity of the group, or need no sign-in. Nothing personal of the Owner's is loaded.

**Only lookups.** The agent is given only the functions their plugin states to be read-only. The others are taken out before its model sees them. Each call is checked again with its arguments before it runs, and a call that is not known to only read is refused and counted in `refused_calls`. For an MCP tool the statement comes from the tool's own `readOnlyHint`. The application can't check it, so only use MCP servers you trust.

**What is sent.** The follow-up's title, detail and search terms, with the agent's own instructions. Unlike the web search, the agent gets the detail. The group's documents, its name and what matters to the team are not sent. Each request is recorded before it is sent, and `GET /runs/<run_id>` lists it under `searches` with the agent, the number of lookups and what was left out.

**What becomes a finding.** The agent answers with records, each with a reference such as an ID, a number or an address. A record without one can't be used. When the agent has lookups, the reference must also be in something a lookup returned, whole and not as part of a longer number or word. The group's model then judges the records in the same way as web pages, and a finding quotes what the agent said about one record. `trigger.looked_up` is `false` when the agent had no lookups. Its answer then came from its model alone, and its reference was not checked.

**How often, and again.** A record is judged once for each follow-up and agent, and again under the same conditions as a web page. The limit on outside checks counts requests to agents separately from web checks. Agents take turns, so one with many follow-ups waiting doesn't hold up the others. An agent that made the most lookups allowed for one request has to answer with what it found.

**When an agent fails.** The run goes on and ends as `completed_partial`, and the next run asks again. After three failures in a row that agent is not asked again in the run. `attention` is then `agents_failed`, told once. It is also set when a chosen agent was removed or can't be asked any more.

The run's numbers are under `monitoring.agents`: `checked`, `failed`, `waiting` and `follow_ups`, and in `each` the same for every agent with its `results`, `new_results`, `without_reference`, `tool_calls`, `refused_calls` and `left_out`. The tokens are in `tokens.agents`.

### The screens

A group has a **Monitoring** section under **Automation** while the setting is on. Every member can open it.

- **Findings:** a list beside the finding that is open, under **To review**, **Accepted** and **Dismissed**. Filters choose the source (a new document that matches a follow-up, earlier material, the web, or agents) or one follow-up. A finding from the web shows the page's title, site and date, what the search said about it, and a link that opens the page. One from an agent has the agent's name on it, and shows what the agent said with the record's title, reference and date. It says so when the agent gave the reference without looking it up. The Owner and Admins accept or dismiss one, or several together. After a decision the next finding opens.
- **Runs:** what each run read, found and used, what it left out, and why it stopped if it did not finish. A run that searched the web lists each search, the follow-up it was for and what came back. A run that asked agents has a part for each one, with the actions that were left out, and for each request the follow-up, the number of lookups and what came back.
- **Setup:** for the Owner. One sentence at the top says what the current choices mean. Looking back shows about how many documents that is, and over how many runs. **Outside sources** appears while the administrator allows the web search or agents. The web search is turned on or off there. **Add an agent** opens a list of the group's agents, with what would be left out of each one. Opening a chosen agent shows how many lookups each of its actions has. The web search and the agents each have their own choice of follow-ups and how often to look, and they share the limit on outside checks.
- **Elsewhere:** each follow-up shows how many findings wait for a review and whether the web is searched or agents are asked for it, and the group's Overview has one line with the total.

The status line says **On** only when a run would start. Otherwise the page names the reason:

| What happened | What the page says |
| --- | --- |
| A run reached its token or time limit | The limit it reached, and that the next run will continue from there |
| The Owner left or can't run workflows, the agreement isn't accepted, workflows were taken away, or the group is read-only | **On, but it can't run**, with the reason |
| The last run failed | When it failed, and that the next run will check the same documents again |
| The web search failed | Which run it failed in, and that the next run will try again |
| An agent could not answer | Which run it was, and that the next run will ask it again |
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

If a model provider doesn't report tokens, they are estimated from the length of the text. An agent's request is one piece of work, so its tokens count once it has answered.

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
| `web_search_failed` | The web could not be searched. The rest of the run is not affected. Only in `attention` |
| `agents_failed` | An agent could not be asked or did not answer. The rest of the run is not affected. Only in `attention` |

### Reviewing findings

A finding is new, accepted or dismissed. Dismissing asks for a reason: `not_relevant`, `already_known`, `wrong` or `other`. Accepting a finding about a follow-up adds an entry to that follow-up's history and leaves it open. Every decision stays on the finding, with who made it and when.

The same document and subject make one finding, so a dismissed one doesn't come back. A new version of the document is a new document. If it leads to a finding about the same subject, `follows` names the dismissed one.

### Storage

One container, `group_monitoring_records`, partitioned by `/group_id`. It holds the group's setup (type `monitor`) and its findings (type `finding`). With web search or agents it also holds each search or request that was sent (`outside_search`), each page or record that was judged for a follow-up (`seen_result`) and when each follow-up was last checked (`outside_check`). Their `source` is `web` or `agent:<agent ID>`. The Bicep and Terraform deployments create it, the application creates it on start if it is missing, and backups include it with the other workspace data. Runs are stored with the other group workflow runs.

### API

All paths start with `/api/groups/<group_id>/monitoring`. Every route answers 404 while `enable_workspace_monitoring` is off.

| Route | Action |
| --- | --- |
| `GET` | The setup, its state, the next run, the run under way (`run_is_waiting` when it stopped part-way), `blocked` and `attention` |
| `PUT` | Save settings. Takes `schedule`, `compare_earlier`, `what_matters`, `limits`, `web_search`, `agents` and `revision`. The first save needs a schedule and leaves monitoring off |
| `POST /turn-on` | Start. Takes `look_back_days`, from 0 to 365 |
| `GET /look-back?days=<n>` | For the Owner: how many documents were added in the last `n` days, counted up to 10,000 |
| `POST /pause`, `/resume`, `/turn-off` | Change the state |
| `POST /run` | Start a run now |
| `GET /agents` | For the Owner: the group's agents, whether each can be asked, and which of its actions would be left out |
| `GET /agents/<agent_id>` | For the Owner: one agent, with how many lookups each action offers and how many functions are held back. It loads the actions to count them, and calls none |
| `GET /runs`, `/runs/<run_id>` | The latest 50 runs, or one, with the numbers under `monitoring`. One run also has its `searches`: each web search and each request to an agent |
| `GET /findings` | List. Takes `state`, `about` (`follow_up` or `document`), `source` (`document`, `web` or `agent`), `follow_up_id`, `run_id`, `relation`, `page` and `page_size`. `total` follows the filters, and `counts` has every finding in each state |
| `GET /findings/summary?state=<state>` | How many findings are in a state: in all, from the web, from agents, and for each follow-up |
| `GET /findings/<id>` | One finding with its quotes and reviews |
| `POST /findings/<id>/review` | Takes `decision` (`accept` or `dismiss`), `reason`, `note` and `revision` |
| `POST /findings/review` | The same decision for up to 50 findings, in `ids`. The answer names any that were left |
| `POST /findings/<id>/reopen` | Takes `revision` |

A schedule is a workflow calendar schedule: `{"kind": "calendar", "frequency": "weekdays", "time_of_day": "06:00", "timezone": "America/New_York"}`.

### Activity log

Changes to monitoring, runs that read documents or checked outside the workspace, and each decision about a finding are recorded with types that start with `workspace_monitoring_`. A run's record has its numbers, not what it found.

### Legal hold, archives and group deletion

- **Legal hold:** a group on hold can't be deleted, so it keeps its setup, its findings and the record of its web searches and requests to agents. Monitoring still runs, because it only adds.
- **Archives:** no run starts in a group that is being archived or is archived, and a run that is under way stops before its next piece of work. Members can still read the findings.
- **Archive packages:** a package holds the setup, every finding, every web search and every request to an agent in `monitoring/`, even while the setting is off. See [Workspace Archive Package](WORKSPACE_ARCHIVE_PACKAGE.md).
- **Group deletion:** the setup, the findings and the managed workflow with its runs are deleted after the group. If some can't be, the reason is in the application log, and Control Center reports it to the administrator.

### Configuration

| Setting | Default | Range |
| --- | --- | --- |
| `enable_workspace_monitoring` | Off | Needs `enable_group_workspaces`, `enable_workspace_follow_ups` and `allow_group_workflows` |
| `workspace_monitoring_most_frequent` | `daily` | `daily` or `weekly` |
| `workspace_monitoring_max_tokens_per_run` | 1,000,000 | 50,000 to 10,000,000 |
| `workspace_monitoring_max_documents_per_run` | 25 | 1 to 500 |
| `workspace_monitoring_max_run_minutes` | 30 | 5 to 240 |
| `enable_workspace_monitoring_outside_sources` | Off | Needs `enable_web_search` |
| `workspace_monitoring_max_outside_checks_per_run` | 25 | 1 to 200, for the web and for agents each |
| `enable_workspace_monitoring_agents` | Off | Needs `allow_group_agents`, `enable_semantic_kernel` and `per_user_semantic_kernel` |
| `workspace_monitoring_max_tool_calls_per_request` | 8 | 1 to 60 |

Follow-ups and group workflows can't be turned off while monitoring is on. Turning monitoring off keeps its records.

### Files

- `functions_workspace_monitoring_policy.py`: the names, the limits and when a group can be monitored
- `functions_workspace_monitoring.py`: the setup, its states, and starting runs
- `functions_workspace_monitoring_run.py`: one run
- `functions_workspace_monitoring_findings.py`: saving and reviewing findings
- `functions_workspace_monitoring_outside.py`: what is sent to a web search or an agent, what came back and what was judged before
- `functions_workspace_monitoring_agent_policy.py`: which agents and actions can be used without a person
- `functions_workspace_monitoring_agents.py`: building one of the group's agents with only its lookups, and asking it
- `route_backend_workspace_monitoring.py`: the API
- `application/v2_ui/src/pages/workspace/MonitoringSection.tsx`, `MonitoringFindings.tsx`, `MonitoringSetup.tsx`: the section
- `application/v2_ui/src/pages/workspace/MonitoringAgents.tsx`, `MonitoringRunOutside.tsx`, `MonitoringSetupFields.tsx`: choosing agents, what a run sent, and the fields the web search and agents share
- `application/v2_ui/src/lib/workspaceMonitoring.ts`: its requests and wording
- `functions_workflow_runner.py`, `functions_workflow_execution_access.py`, `background_tasks.py`: carrying out the run, who may start one, and the schedule

## Usage

1. In Admin Settings, open **Workspaces**. Turn on **Follow-ups** and **Workspace Monitoring**, and set the limits.
2. As the group's Owner, open **Monitoring** in the group and choose **Set up monitoring**. Choose a schedule, say what matters to the team, and set lower limits if you want them. To search the web or ask the group's agents as well, turn on the search or add agents under **Outside sources**.
3. Choose where to start from, then **Save and turn on**.
4. To choose which follow-ups are looked for on the web and with agents, open a follow-up, select **Edit** and use **Look for this outside the workspace**.
5. The Owner and Admins open **Monitoring** and accept or dismiss each finding under **To review**.

## Testing and validation

- `functional_tests/test_workspace_monitoring_setup.py`: access, settings, states, the managed workflow, scheduling, archive, legal hold and group deletion
- `functional_tests/test_workspace_monitoring_run.py`: what a run reads, quotes, limits, going on after a stop, failures and notices
- `functional_tests/test_workspace_monitoring_findings.py`: reviewing findings
- `functional_tests/test_workspace_monitoring_web_search.py`: who turns the web search on, what is sent, quotes, pages judged before, limits and failures
- `functional_tests/test_workspace_monitoring_agents.py`: which agents and actions can be used, that only lookups are loaded and writes are refused, what is sent, references, limits and failures
- `functional_tests/test_v2_workspace_monitoring_logic.mjs`: the wording of each state, and what the forms send
- `ui_tests/test_v2_workspace_monitoring.py`: the screens in a browser, for the Owner, an Admin and a member, with the web search and the agents

The first five run the real services, routes, scheduler and workflow engine, and the agents test also the real agent loader, plugins and Semantic Kernel. Storage, the document and web search providers, the actions' web services and the models are stand-ins, so they don't measure how good the findings are.

### Limitations

- The screens are in the React interface only.
- Group workspaces only.
- A follow-up is compared with documents added after monitoring last read. Adding a follow-up doesn't search older documents.
- Step 3 compares the opening of a new document, about 12,000 characters, not all of it.
- It reaches connected systems only through the group's agents.
- An agent's finding quotes what the agent said about a record, not the record itself. The check on its reference shows that a lookup returned the reference, not that the rest of the text is right.
- A web finding quotes what the search returned, not the page itself. With the Foundry provider that is the search agent's own wording about the page, so open the page before relying on it.
