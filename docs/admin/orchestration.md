---
layout: page
title: "Orchestration settings"
description: "Orchestration lets a user describe what they want and have SimpleChat work out which documents, searches and steps are needed to answer it."
section: "Administration"
audience: admin
admin_tab: orchestration
version: "0.261.418"
---


# Orchestration settings

## What this group controls

Ordinarily a user assembles their own request before asking it. They decide whether to
search documents and which ones, whether to search the web, whether to read URLs, which
saved prompt to apply, which agent to use and which model should answer. Each of those is
a separate control in the chat composer, and getting a good answer depends on the user
having chosen correctly before they had seen any results.

Orchestration replaces that with a plan. The user asks their question, SimpleChat works
out what the question needs, shows the plan it intends to follow, and runs it. Only the
capabilities this deployment already permits can appear in a plan, so turning orchestration
on does not give anyone access to anything they could not already reach by hand.

This group is available in the V2 interface. The classic interface is unaffected by every
setting on this page.

{% include media.html src="admin/orchestration-overview.png" alt="Screenshot placeholder for the Orchestration group in Admin Settings." title="Orchestration settings" capture="Capture the Orchestration group in Admin Settings showing the Chat Orchestration tab." %}

## Why it matters

Consider approval, cost and action access before rollout.

The first is **approval**. A plan can run the moment it is made, run after a countdown, or
wait for the user to read it. Reviewing every plan is the most transparent and the
slowest; running automatically is the fastest and gives the user no opportunity to
intervene before work begins. Deployments where a wrong answer is expensive should start
with review and relax later.

The second is **cost**. Planning is an extra model call on messages that need one, and a
plan that analyses several documents costs considerably more than one that searches them.
The limits below are what stop a vaguely worded request turning into an open-ended amount
of work, and they are enforced regardless of what a plan asks for.

**Action access** is a separate, default-off opt-in added in version **0.261.096**. It lets
a plan use an existing action without loading a configured agent. Its focused function
loop can still make model calls, and the action retains its existing behavior and
governance; this is not a read-only mode.

Since **0.261.321**, action and agent steps can declare explicit operation intent and
consume complete named results from research or content preparation. This uses the
existing action-access and integration policies, not a new admin toggle. M365 gather
steps remain read-only; operation steps use only configured writes. Manual, delayed,
and automatic delivery behavior is unchanged, and plan approval does not replace
outgoing-message review. See the [action access contract](https://github.com/microsoft/simplechat/blob/13db876626a043e2c7b30f054354f07c9a1633b9/docs/explanation/features/CHAT_ORCHESTRATION_ACTIONS.md).

## Answer completeness

Implemented in version **0.261.382**. Prepared content and the designated final
composition are assessed against their scoped instructions before publication or
file rendering. This catches requested information that a schema does not require.

Since **0.261.399**, ordinary chat answers and narrative documents use the
information that can be supported and explain what cannot be determined. Missing
facts or unresolved source disagreement do not by themselves make the answer a
failed request. Retained evidence can still have limited coverage; a successfully
prepared answer is not a claim that the source data is exhaustive. Exact datasets,
required calculations, and complete-only transformations keep their stricter rules.

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Check Answer Completeness | Assess requested content and attempt grounded corrections using authorized inputs. | On | `enable_chat_orchestration_completeness_check`; model-assisted, not a deterministic guarantee. |
| Maximum Answer Corrections | Bound the shared format, visual and completeness repair allowance per composition. | 2 | `chat_orchestration_completeness_max_corrections`; 0-5, zero means check-only. |

Since **1.0.201** the answer is always checked claim by claim
([the claim check](../explanation/features/ORCHESTRATION_CLAIM_CHECK.md)). The
**Check Answers Claim By Claim** switch was removed with the check its off position
chose, which checked the whole answer in one call; a saved value is dropped when the
settings load.

Every answer correction is checked again and uses the same bounded allowance.
Since **0.261.416**, one malformed assessment may be checked
again without changing the answer or consuming an answer correction. This protocol
repair is reserved durably and cannot loop or replay connector work.
Requirement descriptions need not be reproduced verbatim: the application keeps
the canonical scope and matches assessment identifiers. Corrections receive the
actual validation findings, and an unchanged replacement stops rather than
blindly consuming the remaining allowance.

In V2 plan details, **Semantic review: Auto / On / Off** controls optional review
for content preparation. Auto attempts review; On requires a completed review
when this admin setting permits it. Off does not disable required output/schema
validation, access, provenance, or safety checks.

Fixed/Implemented in version: **0.261.418**
(`application/single_app/config.py`).
For an explicitly classified, single-step prose transformation or draft based
only on supplied in-chat text, Auto can recover from a broken checker by retaining
the prepared answer after required checks pass. This does not bypass a completed
review's actual content findings. Gathered inputs, analysis, calculations,
effectful tools, structured datasets, unproven task intent, and explicit On keep
strict review. Source changes or masking, lost access, cancellation, refusals and
content filtering never become optional checker outages.

The complete original message is labeled as supplied source content for review
and correction; asking for an unknown fact does not establish that fact. Known
review obligations use an application-owned keyed schema instead of asking the
model to reproduce their identifiers in prose. Providers that reject strict
schemas use bounded JSON-mode/prompt compatibility, with the same local guards.

Plan details identify the actual completed checks and their source basis, or
record that optional review was skipped after an error. Eligible recovery adds
no skipped-review warning to the chat and does not claim the content was reviewed.
Preparation and checking remain separate from delivery and source coverage.
Disabling the administrative completeness setting restores the previous single
format/visual correction.
This adds model calls but never authorizes connector replay. See
[model-assisted completeness](https://github.com/microsoft/simplechat/blob/13db876626a043e2c7b30f054354f07c9a1633b9/docs/explanation/features/MODEL_ASSISTED_COMPLETENESS.md).

## Before you change anything

- Confirm which knowledge capabilities are already enabled. Orchestration can only plan
  around document search, document analysis, document comparison, spreadsheet analysis,
  web search, reading linked pages, deep research, agents and actions where those are
  separately enabled.
- Note that reading linked pages and deep research are additionally restricted by app role
  where your deployment requires it. A plan will not propose a capability the individual
  user could not reach by hand.
- Decide whether users should be able to change their own approval mode, or whether the
  deployment default should apply to everyone.
- Consider configuring a smaller planner model. Planning is a short structured task, so it
  does not need the model that writes the answer.

## Chat Orchestration {#chat-orchestration}

### Chat Orchestration {#chat-orchestration-section}

Adds an orchestration mode to the V2 chat composer. While it is on, capability
toggles and the model, agent, and reasoning pickers collapse behind a **Manual
controls** disclosure. The orchestration model picker offers **Auto - choose per
step**, which selects connected models using catalog suitability, administrator
priority, and favorites, or a specific model to pin. This is separate from automatic
plan approval. See [Model Catalog]({{ '/admin/model-catalog/' | relative_url }}).

Since **0.261.137**, the picker sits under **Manual controls** in the normal model
picker's place (from **0.261.126** it was shown above the message box). Auto is the
default wherever a connected model has a catalog profile that allows per-step
selection and is rated for general answering, and each user's choice is saved to their
account. When **Keep The Manual
Composer Controls Available** is off, users cannot reach the picker, so orchestration
uses Auto (or the default model when Auto cannot be used) regardless of a saved pin.

#### Settings

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Enable Chat Orchestration | Makes orchestration mode available in the V2 chat composer. New plans use Gather / Reason / Render whenever this is on. | Off | `enable_chat_orchestration` |
| Require OrchestrationUser App Role | Narrows orchestration to holders of the `OrchestrationUser` app role, so you can turn it on for the deployment and roll it out to a named audience. Users without the role keep the ordinary chat composer and never see Orchestrate mode; every orchestration request they send is refused. Conversations they already orchestrated stay readable. Assign the role in the Enterprise App before turning this on, or nobody will be able to use orchestration. | Off | `require_member_of_orchestration_user`; requires Chat Orchestration. Since **1.0.142** |

### Single Gather / Reason / Render contract

**Single-contract rollout implemented in version: 0.261.139**, tracked by
`application/single_app/config.py`. Refs
[microsoft/simplechat#1509](https://github.com/microsoft/simplechat/issues/1509).

Gather / Reason / Render is now the only plan architecture. New plans separate
acquiring inputs (**Gather**), preparing reusable results (**Reason**), and
producing requested files or images (**Render**) whenever **Enable Chat
Orchestration** is on. There is no separate preview, harness, admission, or
readiness setting. Stored `enable_chat_orchestration_harness` values are removed
when settings load or save.

Retained results let several representations use the same completed work rather
than repeat analysis for each file. Only explicit Render tasks create
downloadable files; retaining evidence, records or a prepared report is not
itself an export. The roles follow dependencies, not a mandatory three-stage
sequence.

Plans created by an earlier orchestration version no longer open or rerun. They
are omitted from the conversation run list and from the planner's earlier-run
context. Direct attempts to open, edit, retry, restore, continue, cancel, or read
catalog information for one return the standard message: "This plan was created
by an earlier orchestration version and can't be opened or rerun. Start a new
request." Their saved data is still removed when the conversation is deleted.

The [file creation guide]({{ '/guides/create-files-with-orchestration/' | relative_url }}) explains
how to review shared result bindings, choose compatible representations and
recover one file without repeating completed work.

### Retained external-source authorization

Web search, linked-page reading, deep research, agents, actions and explicit Fact
Memory results use the same authority as classic chat: the app roles in the user's
signed-in session. Since **0.261.209**, orchestration no longer looks up each user in
Microsoft Graph and needs no `Directory.Read.All` permission. Earlier versions
required that application permission, and without it every such step failed with
"A required retained result is unavailable or changed." If you granted
`Directory.Read.All` to the app registration only for orchestration, you can revoke it.

Each access still rechecks conversation ownership, Control Center access
restrictions, capability settings, and agent or action governance. A role change in
Entra ID takes effect when the user's session is refreshed, for example at their next
sign-in, as it does for classic chat.

Within a running plan, a check of the plan's own progress that only reads (its saved
step checkpoints, whether it was cancelled) accepts the plan's confirmation of the
conversation and its run from the last second, and every check before a write reads
them again (since **1.0.165**). So a deleted conversation, a cancelled plan or another
owner is seen within a second by those checks, and nothing is saved on a
confirmation. Each read of a saved result still checks the conversation and its run
at once. Since **1.0.166**, when a plan opens a saved result it has already verified
in the same attempt, it rereads only the result's lifecycle record (the one that
changes when the result is deleted, stopped or taken over), not the records that
never change once written. Every open still checks access at once. Since **1.0.168**,
one check of a saved result reads the plan's run and conversation once, not again for
each part of the result it reads, and a longer read of several results checks them once
more before it returns.

Since **0.261.270**, agent and action steps trust the signed-in session the way manual
chat does. When the step runs, orchestration checks the user's current access to the
conversation, the run and that exact agent or action, and then runs it as chat would.
It no longer captures and compares the agent's or action's configuration. Editing an
agent or action therefore doesn't invalidate a result it already produced, and a result
stays readable until the user loses access to that agent or action. Web search,
linked-page reading and deep research keep their configuration checks. Earlier versions
compared configuration for agents and actions too. Every Microsoft 365 action step then
failed with "A required retained result is unavailable or changed", and local agents
couldn't run as plan steps.

Work that continues in the background, such as a run recovered after a restart, has
no signed-in session. Its steps can't use web search, linked pages, deep research,
agents or actions, and they ask the user to send the request again. Document-backed
and source-free results are unaffected. Group, workspace, agent and action
governance, and content-screening checks still apply independently. See
[Retained external source access](https://github.com/microsoft/simplechat/blob/13db876626a043e2c7b30f054354f07c9a1633b9/docs/explanation/features/ORCHESTRATION_EXTERNAL_SOURCE_ACCESS.md)
for the server callback boundary.

### Plan Approval {#chat-orchestration-approval-section}

Governs how much say a user has between a plan being made and the work starting.

Countdown mode is a middle position worth understanding: the plan appears with a timer, and
doing nothing runs it. It suits users who mostly agree with the plan but want the chance to
stop an obviously wrong one, without a confirmation on every message.

From version **0.261.101**, a user's approval selection is saved to their account.
When overrides are allowed, that selection survives chat navigation, reloads, and
future visits from another device. The deployment default applies to users who have
not chosen a mode. Changing that default does not replace an existing user choice.

Disabling user overrides enforces the deployment default without erasing saved
preferences; those preferences apply again if overrides are re-enabled. When an
override is allowed but preferences cannot be loaded, orchestration waits for a retry
rather than risking a different approval mode. The draft remains editable, and
ordinary chat is still available by switching Orchestrate off.

From version **0.261.102**, opening **Edit** on a pending plan stops the countdown and
saves a manual-approval hold for that plan. It stays paused after the editor closes or
the conversation reloads; an explicit **Run** is required. This intervention does not
change the deployment default or the user's approval preference. Immediate Auto plans
still start without an editing window. See
[Review and edit orchestration plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }}).

From version **0.261.212**, a plan that starts a saved workflow always waits for the user
to approve it, whatever the deployment default or the user's own choice. Starting a
workflow begins work that carries on outside the conversation, so neither a countdown nor
Auto ever starts one. The plan card says why the plan is waiting and names each workflow
it would start. Plans that start no workflow follow the approval modes above. See **Run
Workflows From Chat** under [Capabilities](#chat-orchestration-capabilities-section).

#### Settings

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Default approval mode | Determines whether a plan waits for review, runs after a countdown, or runs immediately when the user has no saved choice or overrides are disabled. | Review before running | `chat_orchestration_default_approval_mode` |
| Countdown before running | How long the user has to intervene in countdown mode. Supported range is 3-120 seconds. | 10 | `chat_orchestration_timed_approval_seconds` |
| Let users change their own approval mode | When off, everyone stays on the deployment default and the control is hidden from the composer. | On | `chat_orchestration_allow_user_approval_override` |
| Keep the manual composer controls available | Keeps the document, web, model and agent pickers reachable behind a disclosure. Anything chosen there constrains the plan rather than being ignored. | On | `chat_orchestration_show_manual_controls` |

### Capabilities {#chat-orchestration-capabilities-section}

Narrows what a plan may contain, below whatever the rest of the deployment already allows.

Leaving every capability selected is the normal state and means "whatever is otherwise
enabled". Clearing one keeps it out of plans even where it remains available to users
working by hand, which is how a deployment can adopt orchestration for search while
continuing to require deliberate action for document analysis.

An empty selection also means all otherwise-enabled capabilities. **Use an action**
(`action_invoke`) still requires **Enable Action Access**, even with an empty list or
every capability selected. Selecting the capability alone never opts a deployment in.

**Prepare content** (`compose`) controls reusable drafting, structured content,
and the chat answer selected by `final_response`. **Create a file**
(`render_file`) controls explicit exports. If a stored nonempty capability list
still contains the removed `respond` capability, it is read as `compose`, so
narrowed deployments keep answering. The stored list is not rewritten, because
runs saved before the upgrade are bound to the settings they ran under; both
admin pages show **Prepare content** selected, and the next save of the list
stores `compose`. Nothing adds `render_file` or `generate_image`; include those
explicitly when restricted plans should create files or requested images.

Since **0.261.138**, **Generate images** (`generate_image`) lets a plan generate
the images a user asks for, one planned task per image and at most four per plan. The
images appear in the answer and are embedded in DOCX, PDF, and PowerPoint files. It also
requires **Enable Image Generation** and a configured image model; users gain no image
access they did not already have. Clearing it keeps requested images out of plans, and
the plan then lists them as not available with the reason "The capability that produces
this is not enabled for orchestration." Images a plan only suggests remain approval cards,
controlled by image generation alone.

Since **0.261.217**, **Read workflow results** (`workflow_results`) lets a plan
read the stored result of one of the user's own finished personal workflow runs
when the user asks about it, such as "what did my weekly digest find on
Monday?". The plan reads the workflow's latest finished run, or the newest run
that finished on a day the user names in their own time zone, and the answer
uses the run's saved output as notes rather than as a cited source. The workflow
isn't re-run, and a plan reads at most two results. There is no setting for it on
this page: it's offered only while **Use Workflow Results In Chat** is on in
[Workflow settings]({{ '/admin/workflow/' | relative_url }}), to users who may
use personal workflows, in their own private conversations. Reading a result
changes nothing, so it never makes a plan wait for approval. Clearing it keeps
saved results out of plans; **Ask in chat** on a run is not affected.

Since **0.261.239**, **Merge spreadsheets** (`tabular_merge`) combines the rows
of two or more CSV or Excel files into one table, which the plan then delivers as
a CSV or Excel file through **Create a file**. Code appends every row exactly, in
the order the files are listed, and adds a **Source File** column by default; no
model reads or rewrites the rows, so codes such as `007` keep their leading
zeros. Columns may appear in any order. Since **0.261.240**, a merge can also
reconcile files whose columns differ: keep every column, treat differently named
headers as one column, keep only listed columns, leave out files or sheets that
don't fit, read headers below a title row, merge every sheet of a workbook,
remove duplicate rows and sort. Without one of those choices, files whose
columns differ are not merged: the run says so and nothing is created. Merge
never matches rows on a key column the way a lookup or join would.

**Inspect spreadsheets** (`tabular_inspect`), since **0.261.240**, reads the
sheet names, headers, row counts and a few sample rows of CSV or Excel files and
reports how their columns line up, without changing anything. Plans use it to
answer questions about files' structure, and before a merge whose columns may
differ, so **Prepare content** can line up the columns as a column mapping that
the merge checks and applies with code.

**Merge documents** (`document_merge`), since **0.261.245**, joins two or more
PDFs into one PDF, Word documents into one Word document or PowerPoint decks into
one deck, or puts CSV and Excel files on separate sheets of one workbook, which
the plan then delivers through **Create a file**. Code copies the files in the
order listed; no model reads or rewrites them. The merge step checks the merged
file and keeps only a description of it, and **Create a file** assembles the same
files again and delivers the file only if it is identical, so a file that changed
in between is never delivered. Word documents whose fields start other programs
are refused, and PowerPoint actions that start programs or run macros are
removed.

Since **0.261.246**, while both **Merge spreadsheets** and **Merge documents** are
offered, a plan asks whether spreadsheets merged into one Excel file should share
one sheet or keep a sheet each, unless the request already says. Clearing **Merge
documents** keeps that question out of plans, and merged rows always share one
sheet.

All three are offered while **Enable Merge** is on under
[Document Action Capabilities]({{ '/admin/agents-actions/' | relative_url }}#document-action-capabilities-card),
which also sets how many files and rows one chat request may merge or inspect.
Clearing any of them here keeps it out of plans; a narrowed list needs **Inspect
spreadsheets** and **Prepare content** for merges that line up columns, and
**Create a file** to deliver any merged file. See
[Merge files in chat]({{ '/guides/merge-files/' | relative_url }}).

Selecting a capability does not grant source/model access or enable another
feature's prerequisite. Orchestration still publishes truthful delivery status
when composition is not requested, including file-only plans that consume already
retained results.

Since **0.261.321**, **Inspect reference document** (`document_inspect`),
**Create from reference** (`document_create_from_reference`) and **Refresh
document content** (`document_refresh`) support populated Word/PowerPoint files
and actual DOTX/POTX templates. Inspection supplies the available structures;
the create task prepares new content in that formatting, while refresh changes
selected content and preserves unrelated material. **Create a file** applies
the prepared edits and delivers a new DOCX or PPTX, leaving the reference alone.
These capabilities do not depend on **Enable Merge**.

A narrowed capability list needs inspection, the appropriate preparation task,
**Create a file** and any gathering tasks the request requires. Missing figures
or unsupported targets can leave a useful draft with disclosed omissions;
source access, screening and unsafe-package restrictions still apply. See
[Reuse a document or presentation]({{ '/guides/create-files-with-orchestration/' | relative_url }}#reuse-a-document-or-presentation).

#### How a plan is ordered

Gather, Reason and Render are roles, not mandatory phase buckets. Named result
bindings and explicit dependencies decide the order, so a plan may gather,
reason, gather again, and then reason from the combined results. The answer is
written by the `compose` step selected by `final_response`; that step cannot be
disabled in the plan editor. Invalid plans are refused rather than repaired by
silently reordering phases, dropping documents, or appending an answer step.

#### The more expensive capabilities

Three capabilities cost noticeably more than the rest:

- **Deep research** discovers sources through a bounded set of web queries, then reads
  and follows sources. It is useful when broader discovery, detailed reading, or
  reconciling independent evidence would materially improve the answer. Web search is
  still the cheaper choice for focused lookups, even when it returns several sources.
  A plan uses it at most once.
- **Agents** load the agent's tools, connections and instructions before running, and
  each agent step does that again. A plan may ask several agents, or one agent more than
  once (from 1.0.178); the plan's step limit (**Maximum steps in a plan**, default 8, at most 30) is the only bound.
  In the test deployment the load took about one second of an agent step that ran for
  tens of seconds; the server records each load's time as
  `[AGENT_DELEGATION] Agent kernel built.`
- **Reading linked pages** has no per-plan count from 1.0.209 (before, at most once per
  plan); the plan's step limit bounds it. It uses links the user pasted
  in the current request or an explicitly referenced recent user message, including links supplied in accepted
  clarification answers. A rewritten request, a clarification question, or an earlier
  assistant suggestion cannot authorize a new link.

Reading linked pages and deep research also honour the `UrlAccessUser` and
`DeepResearchUser` app roles where your deployment requires them. A user without the role
does not get the capability, whether they ask by hand or a plan proposes it.

#### How research depth is chosen

The planner compares the expected benefit of additional gathering with its cost. It sees
the request, available capabilities, selected context, and earlier-run summaries. There
is no separate deep-research score or keyword rule that turns a subject into a research
task. A long request, several preferences, or a need for current information does not by
itself require deep research.

A research step includes its own discovery, so a plan does not need a separate web-search
step merely to give research its first sources. Distinct searches can still serve distinct
parts of a request. The step's rationale explains why that depth of gathering is useful;
choosing ordinary search does not start an automatic research-upgrade loop afterward.

Discovery honours the existing Deep Research query limit and source-review limits in
[Knowledge settings]({{ '/admin/knowledge/' | relative_url }}), including its query
planning and linked-page planning options, as manual Deep Research does. It does not
enable web search if that capability is disabled globally; permitted supplied sources
can still be reviewed. Before **0.261.209**, those planners, which are on by default,
stopped every orchestrated research step before it started. A query-planning model
that is unavailable or fails leaves the existing backup query generation available. Recovery is recorded in logs, without a user-facing fallback
notice when useful evidence is obtained. If no usable evidence is found, the answer must
not claim that research verified the requested details.

#### Settings

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Enable Action Access | Lets the planner choose an existing action the user may already use, without loading a configured agent. | Off | `enable_chat_orchestration_actions`; requires Chat Orchestration and Semantic Kernel. |
| Propose Workflows From Chat | Lets a plan turn a request for recurring or automated work, such as "email me a summary of my week every Monday", into a personal workflow proposal. The proposal appears as a card in the conversation, and no workflow exists until the user approves it there. Proposals are offered only in the user's own private conversations, and only to users who may already create personal workflows. | Off | `enable_chat_orchestration_workflows`; requires Chat Orchestration and personal workflows (`allow_user_workflows`), and the **Propose workflows** capability when the Capabilities list is narrowed. Since **0.261.207** |
| Run Workflows From Chat | Lets a plan start one of the user's saved personal workflows when the user asks for it, such as "run my weekly digest now". A plan that starts a workflow always waits for the user to run it, even when the approval mode would run it automatically or after a countdown, and approving it starts each named workflow once. Runs are offered only in the user's own private conversations, only to users who may already create personal workflows, and only for workflows with durable execution on. It is independent of Propose Workflows From Chat, so either can be on without the other. | Off | `enable_chat_orchestration_workflow_runs`; requires Chat Orchestration and personal workflows (`allow_user_workflows`), and the **Run workflows** capability when the Capabilities list is narrowed. Since **0.261.212** |
| Wait For Quick Workflows In Chat | Lets a plan wait for a quick saved workflow it started and use the result in the same answer, such as "run my sales digest, then compare its totals with the Q3 report in my workspace". Without it, a plan can start a workflow but can't build on its result, which arrives later as a separate chat post. The server alone decides whether a plan waits, and never for long: only for a quick workflow, only when the steps that write the answer use the result, and only when nothing else in the plan needs the user's sign-in. If the run is still going when the wait ends, the answer says so and the result is posted to the chat when the run finishes, so each result reaches the chat once. Turn it on when people run short digests or lookups from chat and want to compare or combine them with other content in the same answer. | Off | `enable_chat_orchestration_workflow_run_wait`; requires Chat Orchestration, personal workflows (`allow_user_workflows`), Run Workflows From Chat and **Use Workflow Results In Chat**. No plan waits while **Require WorkflowUser App Role** is on. Capped by **Wait for a workflow from chat** under Limits. Since **0.261.309** |
| Hand Off Large Work From Chat | Lets a plan hand a request that is too big for one chat plan, such as reviewing hundreds of documents, to a one-time durable workflow. The workflow reviews each document with Analyze and writes one report, and since **1.0.210** makes the files the request asked for (every export format, PowerPoint decks since **1.0.212**); each file adds one or two workflow tasks, counted against the workflow task limit. The user approves the plan, then approves a hand-off card that names the documents, or says how many matching documents at most, the workflow will review. Accepting the card creates the workflow turned off, so it never runs on a schedule, and starts it once; when the run finishes, its report is posted back into the conversation. Hand-offs are offered only in the user's own private conversations. It is off by default because a hand-off starts background work that keeps running with the user's access after the chat turn ends. | Off | `enable_chat_orchestration_workflow_handoff`; requires Chat Orchestration, personal workflows (`allow_user_workflows`), Propose Workflows From Chat, Run Workflows From Chat and **Use Workflow Results In Chat**, and the **Hand off large work** capability when the Capabilities list is narrowed. Since **0.261.250**; since **0.261.295**, users accept, edit or decline a hand-off on the V2 hand-off card under the answer. |
| Repeat Chat Plans On A Schedule | Lets a user save a completed plan from their own private conversation as a personal workflow that repeats the same steps, such as every Monday. A **Repeat on a schedule** button under the answer opens a card that lists every saved step and the schedule, and nothing is saved until the user chooses **Save workflow**. The steps are frozen: each run repeats them exactly, as the user who saved them, in the workflow's own conversation, and checks this setting, the user's access and each step's capability again first. Only steps that search, analyze, compare or merge documents, inspect tabular files, write the answer or generate an image from a prompt can be repeated; web search, deep research, URL fetch, actions, agents, files to download and workflow steps can't. It is off by default because a saved plan keeps running with the user's access. Turning it off doesn't delete anything; those workflows stop at their next run with a fixed reason, which each creator sees through the workflow's default **Run failed** bell alert. | Off | `enable_workflow_plan_replay`; requires Chat Orchestration and personal workflows (`allow_user_workflows`). The schedule must meet **Minimum schedule interval for workflows created from chat** every time it is saved, including later edits, and the workflow counts toward **Workflows created from chat per user** under Limits. See [Repeat a chat plan on a schedule]({{ '/guides/create-a-workflow/' | relative_url }}#repeat-a-chat-plan-on-a-schedule). Since **0.261.308** |
| Capabilities | Restricts which capabilities a plan may use. An empty selection means every capability the other settings already permit. | All | `chat_orchestration_enabled_capabilities` |

When **Run Workflows From Chat** starts a durable personal workflow, the plan
still ends right away, unless **Wait For Quick Workflows In Chat** lets it wait
for that run. If **Use Workflow Results In Chat** is also on in
Workflow settings, the server records enough context to post the run's eventual
outcome back to the same private chat later, mark it unread and send one bell
notification. If the chat can no longer take the result, the server posts
nothing and sends one workflow notification instead.

#### Waiting for a quick workflow

Since **0.261.309**, **Wait For Quick Workflows In Chat** lets a plan wait for
the run it started and give the result to the steps that write the answer. The
user still approves the plan first, because a plan that starts a workflow never
runs without approval.

A plan waits only for a **quick** workflow. The server reads the saved workflow,
never the plan the model wrote, and checks it when the plan is made, when the
run starts and every time the plan checks on the run. A quick workflow:

- is the user's own personal workflow with **Durable execution** on, because
  only a durable run records progress the waiting plan can read;
- has one to five tasks, enough for a "gather, analyze, summarize" digest;
- isn't a one-time hand-off or a structured workflow, and has no For each or
  Repeat until loop, whose length depends on the data;
- has no task that needs approval, no Microsoft 365 run-as user, no File Sync,
  and no publication that finishes only after a review or indexing, since each
  of those can pause the run for a person or for outside work.

The plan itself must start just that one workflow, let only answer-writing
steps and files of the answer use its result, and use no web search, URL reads, Deep Research, agents,
actions, or other workflow proposals or hand-offs. A waiting plan resumes in
the background without the user's sign-in, and those steps need it. For the
same reason, no plan waits while **Require WorkflowUser App Role** is on.

A plan waits for at most **Wait for a workflow from chat** seconds, and never
so long that it couldn't write its answer before **Run timeout**: it keeps 90
seconds plus a **Step timeout** for each step that uses the result. If less
than a minute would be left, it doesn't wait. While it waits, the plan card
names the workflow and how long the plan waits for it.

- **The run finishes in time.** The answer uses its result, or is the
  workflow's own text when the plan only shows it. The run's chat
  post-back is marked as used in the answer, so it never posts and sends no
  bell notification.
- **The run fails or is cancelled.** The answer says so, and the steps that
  needed the result don't run.
- **The wait runs out.** The answer says the workflow was still running, and
  the post-back posts its result to the chat when it finishes.

The plan and the post-back decide who delivers the result with one
compare-and-set write on the run's delivery record, so a run that finishes just
as the wait runs out is delivered once, never twice. Each time the plan checks
on the run, it also confirms that the conversation is still the user's and
still private, that the setting is still on, and that the workflow is still the
user's and still quick. If any of those fails, the plan stops waiting and the
post-back's own rules decide whether the result is posted.

The plan checks on the run each time the orchestration scheduler picks it up:
the scheduler runs every 30 seconds, and a claimed plan is held for 45 seconds.
So a plan notices a finished run within about 75 seconds, or longer when many
plans are due at once. Plans waiting for someone's answer or sign-in are not
counted among them.

### Actions and agents

Use **Use an action** for a question that needs a particular integration, such as a ticket
status lookup. The step selects one existing personal, group or global action and may call
several of that action's functions. The planner receives descriptive metadata, not the
action's manifest, credentials or connection settings. The plan's Run view identifies the
selected action by its server-resolved display name and scope, alongside the step's task
and status. The answer's existing Sources panel lists tool calls separately from web
sources.

Use **Ask an agent** when the work depends on that agent's configured instructions,
knowledge or broader procedure. A user-selected agent is not silently replaced with direct
actions, and the planner should not send the same work through both paths. **Call agent**
actions remain on the existing agent path and are excluded from direct action selection.

Since **0.261.270**, tagging an agent with @ in an Orchestrate message chooses that agent
just as the agent picker does, and tagging a model with @ chooses that model. A chosen
agent is always offered to the planner, even when the user turned agents off in the
classic interface's settings. Local agents run as plan steps, including agents that use
Microsoft 365 actions.

Since **0.261.289**, a chosen agent's step also runs while that setting is off. The
setting is the agents button on the classic chat page (`/chats`). V2 has no control for
it, and before **0.261.378** it was saved as off for a user whose settings were saved
before they turned agents on, so many V2 users had it off. Since **0.261.378**, V2
orchestration plans and runs **Ask an agent** steps from the user's accessible agent
catalog regardless of that classic button state, including when the user names an agent
in the prompt or combines **Ask an agent** with **Use an action** without picking a
single agent in **Manual controls**.

Before **0.261.291**, every Ask an agent step was refused just before the agent ran, with
"This step's agent or action isn't available to you right now". The step's access check
accepted only a plain dictionary, and Cosmos DB returns a stored agent as an SDK subclass
of one. Chat without Orchestrate was unaffected.

The opt-in adds no second action allowlist or approval system. Existing scope,
ownership, group membership, enablement and governance rules still determine which actions
are available, and access is checked again when work runs. An action removed or revoked
after planning produces a visible failure rather than a substitute action or agent.

Existing scope settings still apply:

| Action scope | Required scope enablement |
| --- | --- |
| Personal | Personal actions (`allow_user_plugins`) and the personal workspace (`enable_user_workspace`) must be enabled. |
| Group | Group actions (`allow_group_plugins`) and group workspaces (`enable_group_workspaces`) must be enabled; the caller must still be a current member of the group. |
| Global | Global mode must be in use (`per_user_semantic_kernel` off), or **Add Global Agents and Actions to Workspaces** (`merge_global_semantic_kernel_with_workspace`) must include global actions in Workspace Mode. |

These are the existing [Agents and actions settings]({{ '/admin/agents-actions/' | relative_url }}),
not additional orchestration permissions. Global merging does not bypass action-type or
global-item governance.

Since **0.261.301**, a global **Control Center** action is offered to a plan only when the
person asking can view the Control Center dashboard, using the roles of their signed-in
session, and that is checked again when the step runs. The Control Center's **Chat with
this dashboard** button opens an orchestrated chat that uses it, after checking each
setting above. See [Control Center action]({{ '/reference/actions/control-center/' | relative_url }}).

Action steps gather findings before the normal answering step. This ordering describes
the plan's intent, not a guarantee that an action cannot change data. Existing operation
restrictions and confirmation behavior remain intact. The focused loop can make model
calls and is bounded by the existing `max_auto_invoke_attempts` setting, step/run timeouts
and cancellation. No composer action picker is added.

#### Microsoft 365 actions in plans

Since **0.261.238**, a **Use an action** step can run a Microsoft 365 Calendar, Email,
OneDrive, SharePoint Online or legacy Microsoft Graph action. Earlier versions refused every
Microsoft 365 call in a plan with `m365_context_required`, before reaching Microsoft Graph,
and still reported the step as completed. From 0.261.238 until **0.261.270**, these steps
failed with "A required retained result is unavailable or changed", because the step's
configuration check couldn't see the action's Microsoft 365 selection. See
[Retained external-source authorization](#retained-external-source-authorization).

Each such step gets its own Microsoft 365 request, the same kind chat creates, with these
limits:

- **The signed-in user's own access.** The step reads as the person who sent the request,
  never as an action owner, the app, or a workflow Run as account. Their delegated sign-in
  is checked before the step's model or any Microsoft Graph call. When it is missing or
  expired, the step stops with "Microsoft 365 needs you to sign in or grant access", and
  the V2 run details offer **Connect Microsoft 365** for the sources the step needs.
- **Only the selected action.** The request selects only the step's saved action, read
  again from storage on each call. Its own capabilities and current governance apply.
- **Gather steps only read.** Send mail, calendar invitations and mark-as-read are removed from a
  step that gathers information, even when the action enables them. An action that enables only
  those functions stops such a step with "This step only gathers Microsoft 365 information, but the
  action only sends or changes data". A step the plan marks as a requested operation can use them.
- **Requested operations ask for what is missing.** A step that the plan marks as a requested
  operation can prepare an email or invite, under the action's own delivery setting. Since
  **1.0.268**, when the request names no recipient, or no start and end, the V2 chat asks the user
  for all of them in one form before the step runs. Nothing is made if they choose **Continue
  without** or don't answer within 24 hours, or if the plan runs in a workflow, where there is nobody
  to ask. With manual delivery the item waits for approval on its card. With automatic or delayed
  delivery, only an address the user wrote is used: in the request, an earlier message, an answer, the
  plan editor, or a workflow task's saved instructions. Anyone else the plan would copy or invite is
  left out, and the reply says so. The form says that submitting it lets the item go out without a
  card. Since **1.0.325**, an invite that goes to other people this way has its start and end
  confirmed in the form, filled in with the time the plan read, and an invite to a group's members
  lists the members for the user to choose from. A group of more than 40 members can't be listed, so
  such an invite isn't made without a card. There is no setting to turn on.
- **Email and invites for approval need manual delivery.** Since **1.0.270**, when a user asks for an
  email or a meeting to be prepared for their approval, the plan lists it under **You asked for** and
  makes it only with an action whose delivery is manual. To offer this, keep the delivery mode at
  **Create a draft for manual review**, the default, on at least one Microsoft 365 email action and
  one calendar action that users can reach. Without
  one, the reply holds the full draft and says that no action available there holds it for approval.
  Actions set to automatic or delayed delivery still serve requests to send.
- **A running step can ask too.** Since **1.0.269**, a step that finds during its work that it needs
  something only the user can give stops and asks in the same form. If the directory returns several
  people for one name, the user is asked which one. Limits to plan for:
  - A step can't ask after it has made a call that can change something. What it then lacks isn't
    made, and the reply says so.
  - An action that doesn't state which of its functions only read counts as able to change things, so
    its steps can ask only before their first call. For an MCP server, set `readOnlyHint` on the
    tools that only read. For OpenAPI, `GET` and `HEAD` operations count as reads.
  - Since **1.0.325**, a local agent that works as a step is checked the same way as an action step:
    the plan states the emails and invites it makes, and any other one is asked for. With automatic
    or delayed delivery, an email that was made doesn't cover a second one to the same person.
  - Remote agents, such as Foundry agents, send outside SimpleChat, so nothing here can check what
    they send. Since **1.0.325**, the reply says so after each such step that could change things.
    Give a remote agent only connections you would let it use unchecked.
  - Actions used directly in chat, outside orchestration, aren't checked against what the user gave.
    Use manual delivery where users chat with Microsoft 365 actions directly.
- **In a shared conversation, asking is consent.** Since **0.261.270**, a step in a shared
  conversation reads for that conversation's participants. The user's own request counts
  as consent to share what the step reads with them, so no source-sharing approval waits.
  Each request and source is recorded as a `shared_by_request` audit event. Workflow Run
  as approvals, and approvals to share earlier answers' Microsoft 365 history, still ask.
  Earlier versions stopped the step before it read anything.
- **Approvals are decided in the conversation.** A step that needs an approval, such as
  deeper file analysis, stops. Since **0.261.304**, the stopped message in the V2 chat
  shows the approval itself: why the step stopped (for example, about 18,000 tokens of
  file content, more than a quick read covers) and **Allow this time**, **Always allow
  for SharePoint** (or OneDrive) or **Quick read only**. Choosing one saves the decision
  through the same approvals API as the Approvals page and continues the plan at once.
  An approval already decided in Approvals offers **Continue**. Earlier versions only
  linked to Approvals and asked the user to come back and select **Retry from failed
  step**, which still works. A retried step reuses its request, so the decision applies
  while the action is unchanged. Each user can preset deeper analysis per source under
  **Settings > Preferences > Connected accounts > Microsoft 365 sharing > Extended
  analysis**, which avoids the prompt entirely.
- **SharePoint and OneDrive use the step's own model.** File searches and reads limit
  the excerpts and content they return to what the model can take. Chat measures that
  against the selected agent's model. Since **0.261.300**, a plan step measures it
  against the model the step runs on, and deeper file analysis runs on that same model
  once the user approves it. The model needs published token limits, from the model
  catalog or Model Endpoints. Without them, the step stops with "This step's model has
  no verified token limits" before it reads anything. Earlier versions refused every
  file search and read in a plan with `model_context_unavailable`. The step still
  completed, so the answer said the documents couldn't be searched.

A refused Microsoft 365 call stops the step instead of becoming findings that the model
reports as data. Ordinary Microsoft Graph outcomes, such as nothing found or throttling,
are still findings. Since **1.0.316**, a read that any action's service answers with "not
found" is reported to the answer as nothing found, never as a failed call, in action and
agent steps, agent chats and saved workflows. That covers an HTTP 404 or 410 to a GET or HEAD
in an OpenAPI action, a missing blob or container, a missing Bitbucket item, and a Log
Analytics query with no rows. An error that any action returns, such as a
failed upload or query, is a failed call in the same places; a later call that answers the
same request, or a corrected one after a call refused for its arguments, makes it good. Since
**1.0.330**, an answer's sources show a "not found" call in a state of its own, labeled
**Searched: nothing returned** since **1.0.405**. Since **0.261.300**, file evidence that can't be saved or read for the
conversation also stops the step, with "SharePoint or OneDrive file evidence couldn't be
saved or read". An answer that used Microsoft 365 keeps the tool calls in its sources,
so sharing the conversation later asks the user to approve Microsoft 365 history, as it
does for a chat answer. Since **0.261.270**, an **Ask an agent** step whose agent uses
Microsoft 365 actions gets a step request for that agent's own Microsoft 365 actions, with
the same limits. An agent without Microsoft 365 actions gets none.

### Shared conversations

Since **0.261.270**, Orchestrate applies the same rule in a shared conversation that a
manual send does:

- A message that addresses only people, such as "@Ada can you check this?", is posted to
  them. It never reaches a model or a plan.
- A message that addresses the assistant is planned. It addresses the assistant when it
  tags an agent or model with @, or uses the agent picker, a saved prompt or a source
  toggle.
- Only the person who started the shared conversation plans in it. When another
  participant asks the assistant with Orchestrate on, they get a classic answer, the same
  as with Orchestrate off.
- The question and the run's final answer are posted to the shared thread, replying to
  each other, and every participant sees them arrive.

Plans run in a hidden conversation that has the shared conversation's ID and workspace
lock and belongs to the person who started it. Memory and source rules treat it as shared,
so plans there never propose, run or read personal workflows. Anything that looks up the
shared conversation by ID, such as reopening it, images, exports or uploads, still gets
the shared conversation. Deleting the shared conversation, by its owner or by retention,
deletes the plans too. A co-owner who didn't start the conversation removes it without
deleting its creator's plans.

The question and answer are posted only while the person who started the conversation is
still a participant, and while a group conversation still allows chat. When a run
finishes later than its first answer, for example after a waiting step, the shared copy
of the answer is updated in place.

Current limits:

- Other participants see the question and the answer, not the plan card or run details.
- Files, images and charts that a plan creates stay with the person who started the
  conversation. The shared copy of the answer carries its text and citations.
- The planner reads earlier planned turns of the conversation, not messages that
  participants exchanged or that the classic assistant answered.

Before 0.261.270, Orchestrate planned every message in a shared conversation, including
ones that addressed only people, and kept the question and answer in a private copy that
other participants never saw. Those private copies no longer appear in conversation lists.
The copy that belongs to the person who started the conversation becomes its hidden plan
conversation, and its earlier turns aren't posted to the shared thread.

### Charts, diagrams, and images in answers

Since **0.261.132**, orchestrated answers can include inline charts, Mermaid diagrams, and
image proposal cards, without an extra setting:

- A chart of data an action retrieves is drawn by a short chart step inside that action
  step, from the exact returned rows. The chart step can use only the built-in chart tools,
  so it cannot call the integration again, and it is not counted against
  `max_auto_invoke_attempts`. It adds one model call per charted step.
- Mermaid diagrams are written by the answer step.
- Image proposal cards appear only when **Image generation** (`enable_image_generation`) is
  on, and each image is generated only after the user approves its card. The composer's
  Image control is usable in Orchestrate and asks for at least one card.

Users' saved Instruction memories shape these visuals; for example, a saved "no charts"
instruction stops charts they did not ask for. Since **0.261.134**, Gather/Reason/Render
Gather / Reason / Render plans produce these visuals too: the planner names them on the task that
authors them, and a charted action step works under orchestration invocation capture
without calling the integration again.

Since **0.261.293**, what a plan gathers always reaches the user. Every gather step's
results must be read by a step that writes the answer or prepares a file or image, and a
chart or diagram must end up in the answer or a file. Starting a saved workflow is the one
exception. Since **0.261.422**, recognized plan errors share at most two planner
corrections without widening source permissions. A chart
an action drew is always shown, and one the action could not draw is listed in the delivery
notes and makes the run partially completed, so **Retry from failed step** can draw it
again. Retrying runs the action again, so the user confirms it first. Since **1.0.189**, a
chart or diagram the answer step was told it owed and still did not show, for example
because the results held no values to chart, is listed in the delivery notes and the answer
is delivered; nothing runs again for it.

### Limits {#chat-orchestration-limits-section}

Bounds on a single run.

The two ledger settings decide how much earlier orchestration activity the planner can
see. They help it recognize previous searches and answered questions, but the ledger is
not the conversation's actual text or a cache of verified source evidence. Setting the run
count to zero disables that activity summary, not recent conversational context.

Recent context uses **Conversation History Limit** from Chat settings. Orchestration
loads eligible user/assistant messages on the server, rounds the count up to an even
number, and applies hard ceilings of 50 messages and 16 KiB of serialized history.
Zero disables historical messages. Masked text and inactive attempts are excluded.
There are no orchestration rolling summaries or cross-chat memory.

The contextualized request and its history are retained with each plan, so all approval
modes interpret the same request. If a referenced message is edited or hidden before
execution or synthesis, the user must create a new plan rather than run against stale
context.

#### Settings

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Maximum steps in a plan | Caps how much work one plan may describe. Supported range is 1-30. | 8 | `chat_orchestration_max_steps` |
| Maximum retained runtime hints | Limits recovery hints collected in run-summary metadata. Zero disables summary hint collection; hints never revise or run a plan automatically. Supported range is 0-5. | 2 | `chat_orchestration_max_replans` |
| Step timeout | How long a single step may run before it is abandoned. Since **0.261.141** it also bounds file rendering: a render still producing its file at the limit is stopped before the file is saved, and the step's failure message points admins to this setting. A step whose work had already finished when the limit passed, such as a file already being saved, keeps its result. Raise it when large Word, PowerPoint, or PDF files routinely stop at the limit. Supported range is 30-1800 seconds. | 180 | `chat_orchestration_step_timeout_seconds` |
| Run timeout | How long a whole run may take before it is abandoned. Supported range is 60-7200 seconds. | 900 | `chat_orchestration_total_timeout_seconds` |
| Earlier runs shown to the planner | How many previous run summaries the planner can see. Zero disables the activity ledger, not recent message history. Supported range is 0-50. | 10 | `chat_orchestration_ledger_max_runs` |
| Earlier-run summary size | Caps the size of that summary. Older runs lose their detail first when the budget is reached. Supported range is 1024-131072 bytes. | 16384 | `chat_orchestration_ledger_max_bytes` |
| Workflows created from chat per user | Caps how many workflows a chat plan may create for one user, so a conversation cannot fill a workspace with workflows. Workflows a user builds in the workflow editor never count toward it, and deleting a workflow created from chat frees its place. At the limit a user can still change, run and read the results of the workflows they have; only creating another is refused, with the count and the limit. Supported range is 1-100. | 20 | `chat_orchestration_max_workflows_per_user`; since **0.261.202** |
| Hand-offs from chat per user per day | Caps how many hand-offs one user may accept from chat in any rolling 24 hours. Each hand-off creates a one-time workflow and starts a durable run, so this bounds how much background work one user can start from chat. It counts the hand-off workflows that still exist, so deleting one frees its place, and hand-off workflows never count toward **Workflows created from chat per user**. It applies only when **Hand Off Large Work From Chat** is on. Supported range is 1-100. | 5 | `chat_orchestration_max_workflow_handoffs_per_day`; since **0.261.250** |
| Wait for a workflow from chat | The longest a plan waits for a quick saved workflow before its answer moves on and the result is posted to the chat later instead. **Run timeout** also bounds every wait, so a plan always keeps time to write its answer. Five minutes covers the short digests people run from chat; raise it when their quick workflows routinely take longer, at the cost of holding answers open longer. It applies only when **Wait For Quick Workflows In Chat** is on. Supported range is 60-1800 seconds. | 300 | `chat_orchestration_workflow_run_wait_max_seconds`; since **0.261.309** |

**Workflows created from chat per user** is enforced by the workflow draft service;
workflows created in the editor do not count toward it. Since **0.261.317**, every
workflow uses **Workflow Minimum Schedule Interval** (`workflow_min_schedule_interval_seconds`)
on the [Workflow tab]({{ '/admin/workflow/' | relative_url }}). Chat proposals,
Ask AI edits, and saves share that policy. The former chat-only minimum is retired;
its stored value is discarded without changing the general minimum.

### Planner Model {#chat-orchestration-planner-model-section}

Selects the model that writes plans.

Planning is a short, structured task rather than a conversational one, so a smaller and
faster deployment usually does it well and costs less per message than the model that
writes the answer. Since **0.261.103**, leaving all planner fields blank uses the model
chosen in **Manual controls** first, then the administrator's default model connection,
rather than an unrelated legacy GPT deployment. Classic chat/APIM settings remain the
fallback when no model-connection selection or default applies.

A dedicated planner remains independent of the model that writes the answer. For a
configured model connection, supply its endpoint and model IDs; the deployment and
provider, when supplied, must agree with that selection. Model access is checked for
the requesting user. A deployment-only override uses the classic chat/APIM connection.

Since **0.261.137**, both admin pages set this with one **Planner model** dropdown
instead of four text boxes. The dropdown lists the same models the default chat model
picker offers: the chat models your AI Connections publish, or the classic
(single-endpoint or APIM) deployments when connections are off. **Use the answer
model (default)** leaves all four settings blank. Choosing a connection model saves its
endpoint, model ID, and provider and leaves the deployment blank, so the runtime reads
the request model from the connection. Choosing a classic deployment saves only its
name. The V2 page lists saved connections, so save a new connection there before choosing
it; the classic page lists connections as they are edited on the page and saves them
together with the planner choice.

A saved planner model that no longer appears in the list, for example after its
connection was removed, is shown as not in the current model list and kept until you
choose another. It is never replaced automatically; planning fails with a model
availability error instead. A V2 save that could never resolve is refused, such as a
model ID without its endpoint, or a classic deployment with a provider other than
Azure OpenAI.

The answer choice is saved with the plan and checked again when it runs. Changing the
admin default during approval does not switch that answer to a different model.
Plan edits and editor questions retain that saved choice, unless a separate planner
is configured; the separate planner never replaces the saved answer model.
If the saved model is no longer available to the user, execution stops with a model
availability error rather than silently falling back to GPT-4o.

The same deployment resolves substantive follow-ups before retrieval. This adds a small
completion when usable conversation history or clarification answers are present.
First turns without history and simple acknowledgments skip that call.

#### Settings

The **Planner model** dropdown writes these four stored settings together.

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Planner deployment name | Names a separate classic planning deployment without changing the answer model. When all planner fields are blank, planning uses the manual selection or admin default. | Empty | `chat_orchestration_planner_deployment`; blank for a connection model |
| Planner model id | Identifies the model when planning through a configured model connection. | Empty | `chat_orchestration_planner_model_id` |
| Planner model endpoint id | Identifies the connection when planning through a configured model connection rather than the classic deployment. | Empty | `chat_orchestration_planner_model_endpoint_id` |
| Planner model provider | Records the connection's provider for a connection model. | Empty | `chat_orchestration_planner_model_provider` |

## Run history and switching devices

Every plan, every step and every result is stored against the conversation, not against
the browser that produced it. There is nothing to configure here, but it changes what
users can expect, so it is worth knowing when you answer questions about it.

Opening a conversation on a second device rebuilds the orchestration panel from what the
server holds. A user who plans on a laptop and then opens the same conversation on a
phone sees the same list of runs, can expand any of them, and can read the steps and
results of a run they were not present for. Runs opened this way are shown as a record:
they cannot be edited or directly executed again. Since **0.261.105**, an incomplete
run with valid checkpoints can instead prepare a separate, user-approved recovery
attempt that reuses its completed results.

A plan that was still waiting for approval when the user moved is the one case that stays
actionable. It reappears as a plan the user can approve, edit or discard, so a plan is
never stranded on a device the user has walked away from. Two things are deliberately
adjusted when this happens. A plan that had a countdown is restored without one, so
nothing starts running on a device where nobody was watching. And if the plan was in fact
approved elsewhere in the meantime, approving it again is refused rather than run twice,
and the conversation reloads to show the answer that already exists.

A closed browser or dropped connection does not prove that server execution stopped.
The interface checks the saved attempt rather than treating transport loss as user
cancellation or automatically running the work again.

## Failure explanations and checkpoint recovery

Implemented in version **0.261.105**, tracked in `application/single_app/config.py`.
Execution failures and measured timeouts are reported in the conversation and Run
view. If the answering model also fails, an application-generated status explanation
still describes the incomplete work. Errors are not classified from integration
names or exception-message keywords.

Since **0.261.370**, an orchestrated Foundry web search uses the remaining
**Step timeout** and **Run timeout** budgets while waiting for its provider run.
It no longer stops solely because Semantic Kernel's default one-minute polling
window elapsed. Polling continues against the same run until completion, a real
provider failure, cancellation, or the applicable application deadline. This
does not increase either configured budget or add retries. A service that never
finishes can still time out; this change is not a guarantee of provider success.

Run checkpoints are saved in the existing Cosmos containers. Private result
payloads use the configured Enhanced Citations Blob storage when available,
including the `personal-chat` container; the presence of workspace source files
alone does not prove that result storage is ready.
No new storage connection or settings switch is required. **Retry from failed step**
uses these results with the same effective plan and current authorization, rather
than invoking the planner or repeating the whole request.

Since **0.261.398**, newly generated narrative Analyze steps explicitly retain
source observations instead of using a model's repeated subject key to merge
different statements into one record. Structured-record requests still refuse
conflicting values. A later complete-only step no longer stops merely because
two supported observations use different prose about the same subject.
The semantic mode is recorded in the operation and checkpoint inputs; no new
administrator setting is needed, and historical attempts are not reinterpreted.

New replies also expose committed native analyses when a downstream step fails.
Users can inspect each saved review, including its limitations and audit link,
without rerunning it. Inspection does not turn a partial result into complete
input, and plural results on failed replies require explicit selection before
being used as follow-up context. See
[saved Analyze results]({{ '/guides/analyze-results/' | relative_url }}).

Since **0.261.399**, new narrative plans accept eligible retained findings with
limitations instead of stopping answer preparation merely because other
conclusions remain unresolved. The answer and any requested narrative document
state the material gaps naturally. Run details show **Results with limits** for
the retained partial results, without a partially-completed error on an otherwise
successfully answered request.

An eligible older run blocked by complete-only narrative inputs offers **Use
available information**. It creates a linked output-only attempt: accepted source
results are reauthorized and reused, and only the answer and its narrative files
are prepared. It does not reanalyze the source or replay completed agents,
actions, or workflows. The original attempt and original analysis producer
identity remain intact. Missing or unverifiable checkpoints, changed context,
real operational failures, and exact-data requirements are not bypassed.

Since **0.261.396**, a missing result-storage container is repaired at the Blob
write boundary when permissions allow it, without rerunning the model. If repair
fails, the step explains that analysis progress/results could not be saved and
asks an administrator to check storage. In **Admin Settings > Chat > Citations**,
save the storage configuration and use **Create missing containers** before
deliberately retrying the failed step. The connection test remains read-only.

Retry is always deliberate, even under Auto approval. If a failed agent/action
may already have changed an external system, the user must acknowledge that the
step's internal effects could repeat. Checkpoints do not restore an agent's
individual tool calls, and cannot guarantee exactly-once remote execution.

From **0.261.212**, a failed, stopped or interrupted step that starts a saved workflow
also asks for that confirmation, because its workflow may already have started. Its
retry never starts the workflow a second time. Each run the plan starts gets an
identifier derived from the plan's first attempt and the step, so the retry finds the run
that attempt started and links it. Stopping a plan does not stop a workflow it already
started; the user cancels that run in Workflows.

From **0.261.304**, a **Use an action** step that stopped for Microsoft 365 sign-in,
approval or policy retries without that confirmation when the step only gathers
information, because such a step can't change Microsoft 365 data. Since **1.0.269**, a step
that carries out a requested operation asks first, because an email or invite may have gone
out before it stopped. An email or invite that was already made isn't made again when the
retry makes the same call.
The server decides this when it prepares the retry, so a browser can't skip a confirmation
another step still needs. **Ask an agent** steps keep the confirmation: an agent can load
actions that send or change data.

Also from **0.261.304**, the confirmation closes as soon as the retry starts instead of
staying open until the whole retry finishes. The retry's answer then replaces the stopped
attempt in the V2 thread. The stopped attempt stays saved for the record, but it is hidden,
it is left out of the history the model reads on later turns, out of conversation exports
and out of the Documents drawer, and a successful retry shows no attempt notice.
**Message details** on the retried answer offers **View previous attempt** and **Review
saved attempt**.

A live execution cannot be retried. Missing, incompatible, or unauthorized
checkpoints block recovery rather than causing completed actions to run again.
Older runs without full checkpoints remain readable but require a new plan.
Checkpoint payloads are removed on conversation deletion, including bulk
deletion and archive-and-remove; existing archived messages are unaffected.

## Common tasks

1. **Introduce orchestration to a pilot group.** Enable Chat Orchestration, leave the
   default approval mode on review, and leave the manual controls available. Outcome to
   verify: pilot users see an orchestration control in the V2 composer, and a plan appears
   for review before any work runs.

2. **Reduce planning cost.** Choose a smaller model in the **Planner model** dropdown. Outcome
   to verify: plans are still produced for document questions, and the planner model shows the traffic.

3. **Adopt orchestration for search only.** Clear document analysis and document comparison
   in Capabilities. Outcome to verify: plans use document search and answering, and never
   propose analysing a whole document.

4. **Allow direct use of an existing integration.** Confirm Semantic Kernel and the
   action's existing scope/governance permissions, then enable Action Access. Include
   **Use an action** if Capabilities is narrowed. Ask a question that needs the integration;
   review its action name, scope and task in the plan before running it. Verify the step's
   findings reach the answer without selecting a configured agent.

## Troubleshooting

Since **0.261.140**, planner rejection events identify the specific validation rule,
and execution failures include their preparation stage. Use the conversation or
run ID to correlate its hashed identifier in
[orchestration failure diagnostics]({{ '/reference/logging-tags/#orchestration-failure-diagnostics' | relative_url }}).
The HTTP status alone is insufficient: a planning stream can return HTTP 200 and
then report a rejected proposal.

Since **0.261.413**, invalid Analyze declarations and omitted selected documents
share the planner's one correction round. Selecting a file does not run Analyze:
upload extraction and bounded planning previews are separate from approved step
execution. For repeat failures, enable the existing debug logging setting and
compare the initial proposal, normalized source bindings, and specific rejection
rule in [selected-document planning diagnostics]({{ '/reference/logging-tags/#selected-document-planning-diagnostics' | relative_url }}).

Since **1.0.158**, any refusal of the planner's own plan gets a correction within the
planner's allowance. A turn that ends "The request could not be planned" after one
planner call is now one of a closed list of server-side refusals (recorded
`not_correctable` in the turn ledger), not a draft mistake the planner was never told about.
Do not treat a limited preview as proof that the file is missing or ask for a
blanket re-upload. Turn debug logging off after collecting the needed evidence.

Since **0.261.291**, when a web search, linked-page, deep research, agent, action or
memory step is refused, `[ORCHESTRATION_EXTERNAL_SOURCES] A step's source was refused.`
names the check that failed in `sc_reason`. It shares `sc_run_id_hash` and
`sc_step_id_hash` with the step's failure event.

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| No orchestration control appears in chat | The setting is off, or the user is in the classic interface. | Confirm Enable Chat Orchestration is on, and that the user is on a V2 chat page. |
| A saved run says it was created by an earlier orchestration version | The run predates the current plan architecture and is refused rather than interpreted. | Start a new request in the same conversation. Earlier-version runs are omitted from the run list and cannot be rerun. |
| Plans never mention documents | No workspace capability is enabled, or nothing in the user's documents matched the question. | Confirm at least one workspace type is enabled, and that the user has documents that have finished processing. |
| Picking a document ends with a planning error before any steps run | The proposed plan omitted a selected source or used incompatible internal Analyze options. Before 0.261.413 these errors could stop without correction. | Upgrade to 0.261.413 or later. A repeated failure logs `selected_requirements_missing` or `analysis_options_invalid` with a specific rule and proposal attempt. Debug diagnostics show whether the binding was absent in the model proposal or changed during normalization; the message is not an instruction to change an Analyze setting. |
| Every plan is a single answering step | Capabilities are narrowed to answering only, or the retrieval capabilities are disabled elsewhere. | Review Capabilities on this page, then confirm document search and web search are enabled in their own settings groups. |
| A plan is smaller than expected | The step cap trimmed it. | Raise Maximum steps in a plan, or ask a narrower question. |
| A follow-up loses its subject | The relevant message is outside the history window, masked, inactive, or truncated. | Check Conversation History Limit in Chat settings and whether the earlier turn is still eligible. Repeat the missing detail if it is outside the retained context. |
| A question is asked that was already answered | The earlier answer may be outside retained message history and the activity ledger. | Check the history window and ledger limits; the ledger alone does not contain the full earlier answer. |
| A pending plan reports changed conversation context | A referenced message or its visibility changed after planning. | Create a new plan using the current conversation. |
| A web or research step says it continued in the background, where the user's sign-in is not available | The run continued without the user's browser session, for example after a restart, so their app roles couldn't be confirmed. | Ask the user to send the request again from the chat. The new run uses their signed-in session. |
| Before 0.261.303, a run waiting on a long tabular analysis replied "The request could not be completed. Saved step inputs changed." while the plan panel still showed the step **Waiting for results** and the answer **In progress**, with no **Retry from failed step** | A saved run's binding hashed the whole settings document, including storage metadata and runtime state that background tasks save. Any settings save, such as the Cosmos DB throughput autoscale recording a scale action, made the run's continuation see changed inputs. `[ORCHESTRATION_RUNS] Headless execution did not complete.` logs `sc_execution_code=recovery_changed` a few seconds after `[ASC] App settings updated and published successfully.` | Upgrade to 0.261.303 or later. Background saves no longer affect saved runs, and a run that ended while a step was waiting shows **Not finished** and offers **Retry from failed step**. Runs saved before the upgrade can't be retried; ask again. See the [runs failing while their work was still running fix](https://github.com/microsoft/simplechat/blob/13db876626a043e2c7b30f054354f07c9a1633b9/docs/explanation/fixes/ORCHESTRATION_SETTINGS_WRITE_RECOVERY_FIX.md). |
| Before 0.261.303, a file built from web search, deep research, agent or action results always said "This file could not be created." and offered no retry | Publishing the file rechecked its sources through a new service built without the user's sign-in. `[ORCHESTRATION_EXTERNAL_SOURCES] A step's source was refused.` logs `sc_authority_reason=external_identity_session_unavailable`, then `[ORCHESTRATION_EXECUTOR] A file render attempt finished.` logs `sc_output_code=output_access_denied`. | Upgrade to 0.261.303 or later. See the [files from external results fix](https://github.com/microsoft/simplechat/blob/13db876626a043e2c7b30f054354f07c9a1633b9/docs/explanation/fixes/ORCHESTRATION_FILE_SIGN_IN_PUBLICATION_FIX.md). |
| A file says its results can only be checked with the user's sign-in | The file was prepared in the background, for example after the run waited for a long computation, where the user's sign-in isn't available to check web, deep research, agent or action results. | Ask the user to select **Retry from failed step** in the chat. The retry runs with their sign-in and reuses the completed steps. |
| Every web search, linked-page or deep research step says a required retained result is unavailable or changed | Before 0.261.209, orchestration checked each user's roles through Microsoft Graph, which needs `Directory.Read.All`, and refused research whenever query or linked-page planning was on. | Upgrade to 0.261.209 or later; no Graph permission or settings change is needed. If a step still fails, check `sc_authority_reason` on its failure event in [orchestration failure diagnostics]({{ '/reference/logging-tags/#orchestration-failure-diagnostics' | relative_url }}). |
| Every step completed, but the run is partially completed with "A required retained result is unavailable or changed" | Before 0.261.237, settings read from Cosmos DB instead of the shared Redis copy came back as an SDK type that the access recheck refused. That happens while any settings save is in progress, for example the Cosmos throughput autoscale saving its status, and on every read when Redis is off. The failure event logs `sc_authority_reason=result_external_context_unavailable`. | Upgrade to 0.261.237 or later. No setting change is needed. See the [settings document type fix](https://github.com/microsoft/simplechat/blob/13db876626a043e2c7b30f054354f07c9a1633b9/docs/explanation/fixes/ORCHESTRATION_SETTINGS_DOCUMENT_TYPE_FIX.md). |
| Plans never propose deep research or reading a link | The user does not hold the required app role, or the capability is disabled in its own settings group. | Confirm the user holds `DeepResearchUser` or `UrlAccessUser` where your deployment requires them, and that the capability is enabled outside this page. |
| Plans never propose an agent | Semantic Kernel is off, **Ask an agent** is excluded in Capabilities, or the user has no agent they can reach. Before 0.261.378, the classic `/chats` agents toolbar button (`enable_agents` in `user_settings`) also hid unpicked agents in V2 orchestration. | Confirm Semantic Kernel is enabled, **Ask an agent** is included in Capabilities, and at least one personal, group or global agent is enabled and accessible to the user. |
| The planner model shows "not in the current model list" | Its connection or model was removed or disabled, or connections were switched on or off since it was chosen. | Choose a listed model, or **Use the answer model (default)**. Until then planning keeps trying the saved model and fails rather than switching. |
| Plans never propose Use an action | Action Access is off, Semantic Kernel is off, the capability is excluded, or no eligible action is available to this user. | Check the opt-in and capability selection, then the existing action scope and governance. Call agent actions are not eligible for direct use. |
| An action step fails after plan approval | The action or its access changed, or its model/tool connection could not run. | Check current action access and configuration. Review the visible step failure; the run does not silently switch to an agent or another action. |
| Before 0.261.238, a Microsoft 365 action step showed completed, but the answer said it couldn't read mail, calendar or files | The plan step had no Microsoft 365 request, so every call was refused with `m365_context_required` before reaching Microsoft Graph. `[MS_GRAPH_PLUGIN]` failure events show it as `sc_error_code_length` 21. | Upgrade to 0.261.238 or later. See [Microsoft 365 actions in plans](#microsoft-365-actions-in-plans). |
| A Microsoft 365 step says Microsoft 365 needs the user to sign in or grant access | The user hasn't connected that source for chat, or their sign-in expired or Microsoft Graph rejected it. | The user selects **Connect Microsoft 365** in the run details, or connects in Profile, then **Retry from failed step**. `[ORCHESTRATION_M365] A Microsoft 365 step stopped.` logs the reason as `sc_authority_reason`. |
| A Microsoft 365 step says it only gathers information, but the action only sends or changes data | The plan marked the step as gathering information, and the action enables only send, invitation or mark-as-read functions. | Ask for the email, invitation or change explicitly, so the plan marks the step as a requested operation. To read data, enable a read function on the action. |
| Before 0.261.270, a Microsoft 365 step said plans can't use Microsoft 365 in a shared conversation | Earlier versions refused Microsoft 365 steps in shared conversations. | Upgrade to 0.261.270 or later. The user's own request now counts as consent to share what the step reads. See [Microsoft 365 actions in plans](#microsoft-365-actions-in-plans). |
| Before 0.261.270, every action or agent step failed with "A required retained result is unavailable or changed", while the same request worked with Orchestrate off | The step's configuration check refused it. For Microsoft 365 actions, the check couldn't see the action's Microsoft 365 selection. Local agents were refused outright. Failure events log `sc_authority_reason=external_configuration_unavailable` for `action_invoke` or `agent_invoke`. | Upgrade to 0.261.270 or later. Agent and action steps now trust the signed-in session, as manual chat does. See [Retained external-source authorization](#retained-external-source-authorization). |
| Before 0.261.289, an Ask an agent step for an agent the user picked, or tagged with @, failed with "This step's agent or action isn't available to you right now, so it didn't run" | The user's own agents setting was off. Planning offered the picked agent, but the step's access check didn't count the pick as permission. Failure events log `sc_authority_reason=result_external_capability_unavailable` for `agent_invoke`. It isn't specific to shared conversations: a request without a picked agent can still work because its plan uses an action instead. | Upgrade to 0.261.291 or later. 0.261.289 fixed this check, but the step still failed at a later one until 0.261.291, so turning agents on doesn't help before then; see the next row. See the [selected agent with agents turned off fix](https://github.com/microsoft/simplechat/blob/13db876626a043e2c7b30f054354f07c9a1633b9/docs/explanation/fixes/ORCHESTRATION_SELECTED_AGENT_DISABLED_PREFERENCE_FIX.md). |
| Before 0.261.291, every Ask an agent step failed with "This step's agent or action isn't available to you right now", while the same agent answered with Orchestrate off | Cosmos DB returns a stored agent as an SDK subclass of a dictionary, and the step's access check accepted only a plain dictionary, so it refused every agent. Failure events log `sc_authority_reason=result_external_source_unavailable` for `agent_invoke`. | Upgrade to 0.261.291 or later. No setting or data change is needed. Before upgrading, turn Orchestrate off to use the agent. See the [agent document type fix](https://github.com/microsoft/simplechat/blob/13db876626a043e2c7b30f054354f07c9a1633b9/docs/explanation/fixes/ORCHESTRATION_AGENT_DOCUMENT_TYPE_FIX.md). |
| Before 0.261.293, a request such as "Plot BatteryVoltage1 over the last 15 minutes" replied only "The requested content is prepared. No downloadable files were created.", showed no chart, and the plan panel listed the chart as delivered | The plan had a single Gather step that used an action and no Reason step to write the answer. The planner was told an action could deliver a chart on its own, so validation accepted the plan, and the chart the action drew was never shown. The step summary still says it created a chart. | Upgrade to 0.261.293 or later, then ask again. Planning now requires a Reason step that reads what was gathered, and a chart an action draws is always shown. See [Charts, diagrams, and images in answers](#charts-diagrams-and-images-in-answers). |
| A chart the user asked for is listed as not delivered: "The chart could not be created from the retrieved data." | The action retrieved the data, but its chart step couldn't draw a chart from the rows it returned. | The answer still uses the retrieved data. Select **Retry from failed step** and confirm to run the action again, or ask for a different chart. |
| Before 0.261.270, an @mention of a person in a shared conversation was sent to the model when Orchestrate was on | Orchestrate planned every message without applying the shared conversation's send rule. | Upgrade to 0.261.270 or later. See [Shared conversations](#shared-conversations). |
| A participant sees "Only the person who started this shared conversation can use Orchestrate here" | A request reached the planner from someone other than the person who started the shared conversation. The V2 composer normally answers their requests the classic way instead. | Turn off Orchestrate for that request, or ask the person who started the conversation to ask it. |
| The person who started a shared conversation sees "Orchestrate can't be used in this shared conversation because an earlier version kept another participant's private copy of it" | Before 0.261.270, Orchestrate saved a private copy for whoever used it first, under the shared conversation's ID. Only one record can have that ID. | Turn off Orchestrate to ask the assistant. To restore Orchestrate, remove that participant's record from the conversations container: its ID is the shared conversation's ID. The `[ORCHESTRATION]` warning logs `sc_reason=shared_conversation_stale_copy`. |
| A plan proposed reading a link but found nothing | The link was not available in the eligible user-authored context. | Paste the URL into the current request. Assistant-generated links and omitted historical text do not authorize page reads. |
| Earlier runs are missing after switching devices | The conversation list has loaded but its run history has not been fetched yet, or the fetch failed. | The orchestration panel shows its own loading and retry states. If retrying keeps failing, check that the user can reach `/api/v2/orchestration/runs` and is the owner of the conversation. |
| A restored plan will not run | It was already approved on the other device. | This is expected. The conversation reloads to show the answer that run produced. |
| A reply says the request couldn't be finished and lists steps that finished | The steps before the failed one saved their results (from 1.0.255). | Open each card under the reply to read its result. A result listed as withheld did not pass the content check; one that can no longer be read depends on a source the user can't reach now. Use Retry from failed step when it is offered. |
| A step reports a timeout or failure | Execution hit a recorded time limit or an operation failed. | Read the conversation/Run explanation. Address the reported dependency or limit, then use Retry from failed step when recovery is available. |
| A connection was interrupted | The browser cannot yet confirm the server's execution state. | Check the existing run. Do not resend the request while that attempt may still be active. |
| Execution returns 503, run detail repeatedly returns 404, and every step remains pending | In affected versions, Cosmos SDK response objects were rejected as invalid dictionaries at execution and status-read boundaries. | Upgrade to 0.261.140 or later, then inspect the existing attempt. Do not reset its deadline or assume that resubmitting is safe. |
| The plan could not account for everything requested | The proposal and its correction failed deliverables validation. Earlier guidance could lead the model to put file-only fields on an answer. | Upgrade to 0.261.140 for explicit kind-specific guidance. For a remaining rejection, inspect `sc_validation_rule` and `sc_attempt`; preserve selected sources and requested outputs rather than disabling validation. |
| A PDF/CSV comparison tries to analyze the CSV as a narrative document | Earlier planning relied on display labels rather than current source-kind metadata. | Version 0.261.140 supplies authorized file types and rejects incompatible steps before execution. Native tabular work still requires its existing capability; inspect `source_kind_invalid` or `source_binding_required` if a correction cannot produce a valid plan. |
| Plans never start a saved workflow | Run Workflows From Chat or personal workflows are off, the **Run workflows** capability is excluded, the user lacks the `WorkflowUser` role your deployment requires, the conversation is shared, the workflow does not have durable execution on, or the request did not ask to run a workflow now. | Check the setting and the capability selection, then the user's role. Ask from the user's own conversation, name the workflow and ask to run it now, and turn on **Durable execution** for the workflow in its editor. |
| A workflow step says the user's sign-in is not available | The plan's remaining work continued in the background after the user's browser request ended, so the user's signed-in session was not available to start a new workflow run. A run the plan had already started is still linked. | Ask the user to select **Retry from failed step** in the chat. The retry uses their signed-in session and never starts a workflow the plan already started. |
| A workflow step says saved workflows were temporarily unavailable | Workflow storage could not be read or written when the step ran, so the workflow may not have started. It is not retried automatically. | Once storage is reachable, the user can select **Retry from failed step**. A run the plan already started is linked rather than started again. |
| A step says an operation may already have run | The service did not confirm a requested create, update, delete or send, so its outcome is unknown. The step is not repeated. | Check the external service. If the operation was not done, send the request again. |
| Retry requires confirmation | An agent/action may have performed external effects before it failed, or a step may already have started a saved workflow. | Review those effects before confirming. Retry reexecutes that failed step, not its internal tool-call checkpoint. A workflow the plan already started is linked again, never started twice. |
| Plans never read a saved workflow's result | Use Workflow Results In Chat or personal workflows are off, the **Read workflow results** capability is excluded, the user lacks the `WorkflowUser` role your deployment requires, the conversation is shared, or the request did not name one of the user's saved workflows. | Check Use Workflow Results In Chat in [Workflow settings]({{ '/admin/workflow/' | relative_url }}) and the capability selection, then the user's role. Ask from the user's own conversation and name the workflow. |
| A step says "Your workflow results couldn't be read right now. Try again in a moment." | Workflow storage could not be read when the step ran. The step is retried once automatically. | Once storage is reachable, the user can select **Retry from failed step** or ask again. Reading a result changes nothing, so trying again is safe. |
| An answer says a workflow result it used changed or is no longer available, so it was not saved | A run the plan read was deleted or changed, or its owner lost access to a source it used, while the answer was being written. | Expected. Ask again in a new message to read the current result. |
| A saved run cannot be resumed | Checkpoints are absent or invalid, relevant context/access changed, or a newer/live attempt exists. | Follow the recovery explanation. Open the current attempt or create a new plan as appropriate; do not infer results from old summaries. |
| A chat-started workflow finishes but no result appears in the chat | The workflow settings gate for result post-back is off, the chat was deleted or shared after the run started, access to personal workflows was lost, the workflow was deleted, or the delivery worker deferred or closed the generation after retryable storage/notification failures. A plan that waited for the run and used its result in the answer never posts it again. | Check **Use Workflow Results In Chat** under Workflow settings, keep the request in the user's private chat, and open the run from Workflows or the workflow notification. Unless the plan waited for the run, it is already complete and does not wait for delivery; a waited run is posted once the plan stops waiting. |
| Plans start a workflow but never wait for it | Wait For Quick Workflows In Chat or one of the settings it requires is off, Require WorkflowUser App Role is on, the workflow isn't quick, the plan also uses a step that needs the user's sign-in, or less than a minute of the plan's time would be left for the wait. | Check the settings, then the workflow in its editor: durable execution on, one to five tasks, and no loop, approval, Microsoft 365 run-as user, File Sync or review publication. Ask for only that workflow and what to do with its result. |
| An answer says a waited workflow was still running | The run didn't finish within **Wait for a workflow from chat** or the time the plan had left. | Expected. Its result is posted to the chat when the run finishes. Raise the limit only if the workflow's runs routinely finish soon after. |
| A plan stops waiting before its limit | A check while waiting failed: the setting was turned off, the chat was shared or deleted, the workflow was deleted, changed so it's no longer quick, or the user lost access. | Expected. The post-back's own rules decide whether the run's result is posted. |
| Before 1.0.177, a follow-up such as "Export the summary and the underlying exceptions" ends with "The plan could not connect its steps or validate their inputs and outputs", error code `plan_arguments_invalid (tabular_requirement_sources_invalid)` | The plan read the table through a result an earlier turn kept, and the tabular requirement rules counted only the plan's own steps. The planner was told to read a table it had already bound, and returned the same plan. | Upgrade to 1.0.177 or later. Earlier kept results now count as sources in every plan rule, and a refusal lists the earlier results that hold each named document. See the [earlier results as sources fix](https://github.com/microsoft/simplechat/blob/main/docs/explanation/fixes/EARLIER_RESULTS_AS_SOURCES_FIX.md). |
| Before 1.0.248, a turn whose answer reads agent or action results made from a CSV or Excel file fails on every attempt with "The operation did not produce the complete named results declared by the plan", though every earlier step completed. Log events show `execution_code` `result_tabular_sources_incomplete` | The plan rule counted the table behind the agent's result and required the answer step to declare it. The run counted only each input's own sources and refused the step. | Upgrade to 1.0.248 or later. The run follows what each result was made from, as the plan rule does. See the [table reach fix](https://github.com/microsoft/simplechat/blob/main/docs/explanation/fixes/RUN25_TABLE_REACH_FIX.md). |
| Before 1.0.230, a follow-up that changes something an earlier turn showed, such as "label the whole plan" after a map, draws a new map with only part of the earlier content | The plan ran the map action with no input. The earlier map was kept, but nothing told the planner which earlier result held it or what it was drawn from. | Upgrade to 1.0.230 or later. The planner is told which action made each earlier output and what it was made from, and a plan that uses the same action without reading the earlier output is returned to the planner (`earlier_output_not_bound`). See the [earlier output fix](https://github.com/microsoft/simplechat/blob/main/docs/explanation/fixes/EARLIER_OUTPUT_NOT_BOUND_FIX.md). |
| Before 1.0.250, a follow-up such as "export that as a CSV" gives a file whose rows or values differ from what an earlier turn calculated | The planner was offered only the results of the turn the request named. When that turn's answer was written from records an earlier turn calculated, the records were missing, so the file was written again from the answer's text. | Upgrade to 1.0.250 or later. The records an earlier answer was written from are offered with it. See the [offered results fix](https://github.com/microsoft/simplechat/blob/main/docs/explanation/fixes/RUN25_OFFERED_RESULT_LINEAGE_FIX.md). |
| A reply says an email or invite was not made because a recipient or time was not given | The request didn't name it, and the user continued without answering the form, didn't answer within 24 hours, or the plan ran where there was nobody to ask. | Name the recipient, start and end in the request or the workflow's task, or answer the form. |
| Before 1.0.262, a follow-up that changes an earlier map, image or file, such as "label the whole plan", is answered with a sentence and the output stays as it was; or a chart asked for from an earlier answer is not made | Nothing typed said which earlier output the request was about, so a plan that only wrote text was accepted. A chart step could read an earlier answer without the records behind it. | Upgrade to 1.0.262 or later. Each follow-up states the earlier outputs it changes or reads, and a plan that does not act on them is returned to the planner (`changed_output_not_remade`, `acts_on_not_read`, `chart_values_not_bound`). If the action or agent that made the output is turned off, the reply's delivery notes say so. See the [follow-up fix](https://github.com/microsoft/simplechat/blob/main/docs/explanation/fixes/RUN25_FOLLOW_UP_ACTS_ON_FIX.md). |
| Before 1.0.189, a turn runs the same failing plan several times, for example a calculation preparation that fails four times with "The operation did not produce the complete named results declared by the plan", or an answer whose chart is missing repeated until the attempts run out | The failure did not say that the same inputs fail again, so the server ran the same plan again. The planner, when asked, was not given what the source holds, and a revision that renamed its steps was not recognized as the same failure. | Upgrade to 1.0.189 or later. A failure states where it is made whether the same inputs fail again; such a failure goes to the planner at once, with what the step asked for and what the source holds, and a revision that asks for the same missing columns is refused. A chart the answer step could not show is stated in the delivery notes. See the [failure kinds fix](https://github.com/microsoft/simplechat/blob/main/docs/explanation/fixes/RUN23_FAILURE_KINDS_FIX.md). |
| Plans never hand large work off to a workflow | Hand Off Large Work From Chat or one of the settings it requires is off, the **Hand off large work** capability is excluded, the user lacks the `WorkflowUser` role your deployment requires, or the conversation is shared. The capability is left out without a reason, so the planner can't say which. | Check Hand Off Large Work From Chat, personal workflows, Propose Workflows From Chat, Run Workflows From Chat and Use Workflow Results In Chat, then the capability selection and the user's role, and ask from the user's own conversation. If all of them pass, look for `workflow_context_unavailable` on `[ORCHESTRATION_WORKFLOWS]` log events. |
| Accepting a hand-off says "You reached the daily limit for workflow hand-offs. Try again later." | The user already has as many hand-off workflows from the last 24 hours as **Hand-offs from chat per user per day** allows. | Wait, or raise the limit. Deleting a hand-off workflow frees its place. |
| A hand-off run pauses before reviewing any document | A workspace query for all matching documents matched more than the hand-off may review. A best-matches query reviews only its best N, so more matches don't pause it. The run's deadline doesn't expire the pause. | Cancel the run with **Cancel run** on the hand-off card, which says why it paused, or from Workflows, and ask again with a narrower request. The hand-off workflow can't be resumed, and it still counts toward the daily limit. |

## Related

- [Administration settings overview]({{ '/admin/' | relative_url }})
- [Chat settings]({{ '/admin/chat/' | relative_url }})
- [Knowledge settings]({{ '/admin/knowledge/' | relative_url }})
- [Agents and actions settings]({{ '/admin/agents-actions/' | relative_url }})
- [Create an action]({{ '/guides/create-an-action/' | relative_url }})
- [Actions reference]({{ '/reference/actions/' | relative_url }})
- [Workflow settings]({{ '/admin/workflow/' | relative_url }})
- [Recover a failed run]({{ '/guides/review-and-edit-orchestration-plans/#recover-from-a-failed-run' | relative_url }})
