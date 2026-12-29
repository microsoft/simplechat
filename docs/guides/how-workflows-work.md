---
layout: page
title: "How workflows work"
description: "What starts a workflow run, how its tasks use sources, when it waits for a person, and where its results go."
section: "Guides"
audience: user
---

A workflow saves work you'd otherwise ask for again and again, such as a Monday
summary of new contracts or a daily check of a shared folder, as a list of
tasks. Each run carries out those tasks in the background, under the access of
the person the workflow runs for, and puts the results where the workflow says.

Workflows live in your personal workspace or in a group workspace. Orchestrate,
actions, and workflows are off by default, so each organization's admins manage
their own rollout. If you don't see **Workflows** in a workspace, your admins
haven't turned on workflows for it.

{% include workflow-run-diagram.html %}

## One run, step by step

1. **Something starts the run.** You choose **Run**, a schedule comes due, File
   Sync finds changed files, or a chat plan starts it.
2. **The run is queued.** The workflow's definition is frozen for this run, so
   editing the workflow later doesn't change a run in progress. Progress is
   saved after each step, so a restart doesn't lose finished work.
3. **Tasks run in order.** Each task gives its instructions to a model or an
   agent, with the sources the task names and any results earlier tasks passed
   to it.
4. **It waits for a person when needed.** A task that needs approval, a
   Microsoft 365 account that has to approve a change, or a recovery check after
   an interruption pauses the run until someone acts. A paused run doesn't hold
   up others.
5. **Results are saved.** Each task's answer is checked against its
   instructions and the evidence before later tasks use it, and the run's
   results are kept in its history.
6. **The results go where you chose.** A results conversation, alerts, saved
   documents, or nothing beyond the run history. You can also ask chat about a
   run's saved result.

## What starts a run

| Start | How it works |
| --- | --- |
| **Run** | Starts one run now. In the Modern interface, select the workflow and choose **Run** beside its name. |
| An interval schedule | Repeats at a fixed interval, as long as the workflow is turned on. Your admins can set the shortest interval allowed. |
| A calendar schedule | Runs daily, on weekdays, on chosen days of the week, or on a day of the month, at a local time in the time zone you choose. |
| File Sync changes | Syncs the sources you chose on a schedule and runs only when files changed. A task can work on just the files that changed. |
| A chat plan | With Orchestrate, a plan can start one of your saved personal workflows, hand large work to a one-time workflow, or save a finished plan to repeat on a schedule. Each of these is a separate admin setting. |

A scheduled run doesn't need anyone to have SimpleChat open. If a run is still
waiting for a person when the next scheduled time comes, another run doesn't
start on top of it.

## What a task can use

Each task has instructions and a runner: a model, or one of the agents you can
use. A task can also name:

- **Documents.** Chosen documents, a filter that picks the matching documents
  each time it runs, such as those added since the last run, or the files a File Sync changed. Document tasks can analyze,
  compare, search, or merge them, or add tags to them.
- **Shared references.** Reference documents, and in personal workflows your
  own private conversations, read fresh on each run.
- **Results of earlier tasks.** A task names which earlier task's output it
  reads, so reordering tasks never silently changes what it reads.
- **Chat tools.** With **Orchestration (automatic)**, each run plans the task
  with the chat tools available to you, such as web search. With **Selected
  capabilities**, a tool you check is required: the task fails rather than
  answer without it.
- **An agent's actions.** An agent runner brings its own actions. Your admins
  set how many action calls an agent may make in one run.

A workflow never reaches more than the person it runs for could reach by hand.
Workspace access, agent and action access, and governance rules still apply on
every run.

A workflow with more than one task is built in the **task builder**, which
shows the tasks as boxes joined by lines. Besides tasks, it can hold:

- **Decision**, which takes a **Yes** or a **No** path depending on an earlier
  task's result.
- **For each**, which runs the steps inside once for every item or document,
  with **Gather results** to bring their results together.
- **Repeat until**, which runs the steps inside again until something is true.
- **Skip ahead**, which jumps to a later step when its condition is true.

A task's **Run when** setting skips that one task when its condition is false,
and **Finish** declares what the workflow must return, so a run that took a
path without that result doesn't report completion. Your admins set how many
items and rounds one run may use.

## When a run waits for a person

- **Task approval.** A task can require approval before it runs. The run pauses
  at that task, and an authorized person approves or rejects it from the
  workflow's **Runs**.
- **Microsoft 365 Run as.** A workflow that uses someone's Microsoft 365 account
  runs as them only after they approve the revision. A revision they saved
  themselves counts as their approval.
- **A recovery check.** If a run was interrupted while an outside action may have
  happened, the run asks you to check the destination before it retries, so an
  email or update isn't repeated by mistake.

## Where results go

| Choice | What happens |
| --- | --- |
| Run history only | The run's tasks and outputs are kept, with no extra conversation. |
| Create a results conversation | Each run publishes its outcome to a new, dated conversation, private or shared with the people you name. |
| Delivered by a task or agent | A task or agent delivers the result itself, for example by email through an action. |

**Alerts** add a bell notification or a pop-up on every run, or only when a
condition you set is met, such as a failed run or output that mentions a word.
A task can also save a document it produced to a workspace.

If your admins turned on workflow results in chat, **Ask in chat** on a
completed run of one of your personal workflows lets you ask about that run's
saved result in a private conversation. The answer uses only that result: the
workflow doesn't run again, and nothing else is searched.

## Create a workflow with help

In the Modern interface, the workflow editor's **Ask AI** tab can draft a
personal or group workflow from a goal you describe, or change one, for example
"run this at 7 AM on weekdays and only alert me when something is urgent." It
can also add decisions and loops. Its changes are highlighted for you to
review, and nothing is saved or run until you save the workflow.

## Related

- [Create a workflow]({{ '/guides/create-a-workflow/' | relative_url }})
- [Trigger a workflow]({{ '/guides/trigger-a-workflow/' | relative_url }})
- [View workflow activity]({{ '/guides/view-workflow-activity/' | relative_url }})
- [Ask about workflow results]({{ '/guides/ask-about-workflow-results/' | relative_url }})
- [How Orchestrate works]({{ '/guides/how-orchestrate-works/' | relative_url }})
- [Workflow settings]({{ '/admin/workflow/' | relative_url }}), for admins
