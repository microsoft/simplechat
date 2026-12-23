---
layout: page
title: "Get the same briefing every week without asking"
description: "Save work you'd otherwise ask for again and again as a workflow, run it on a schedule, and get told when the result is ready or something needs you."
permalink: /scenarios/weekly-briefing/
nav_section: scenarios
map:
  stages:
    - title: An admin turns on
      nodes:
        - { icon: bi-toggles, title: "Personal or group workflows", text: "Off by default", who: admin }
        - { icon: bi-diagram-3, title: "Workflows from chat", text: "Propose, or repeat a chat plan", who: admin, optional: true }
    - title: You save it once
      nodes:
        - { icon: bi-chat-dots, title: "From a chat", text: "Accept a proposal or repeat a plan", who: user }
        - { icon: bi-pencil-square, title: "Or in the editor", text: "Tasks, sources, model or agent", who: user }
    - title: It runs
      nodes:
        - { icon: bi-calendar-week, title: "On a schedule", text: "Or when File Sync finds changes" }
    - title: You read
      nodes:
        - { icon: bi-bell, title: "An alert", text: "Every run, or only when it matters", who: user }
        - { icon: bi-journal-check, title: "The result", text: "Ask about it in chat", who: user, optional: true }
---

## What you end up with

Work you keep asking for, such as a Monday summary of what needs your
attention, a weekly check of new documents, or a monthly roll-up of a
spreadsheet, runs by itself on a schedule. Each run's result is saved, an alert
tells you it's ready or that something needs you, and you can ask about the
result in chat without running it again.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | Turn on **Enable Personal Workflows**, **Enable Group Workflows**, or both. Both are off by default. **Require WorkflowUser App Role** starts with a pilot group. See [Workflow settings]({{ '/admin/workflow/' | relative_url }}). |
| Admin, optional | So people can create workflows from chat, turn on **Enable Chat Orchestration**, then **Propose Workflows From Chat** and **Repeat Chat Plans On A Schedule**. See [Orchestration settings]({{ '/admin/orchestration/' | relative_url }}). |
| Admin, optional | Turn on **Use Workflow Results In Chat** so people can ask about a finished run. |
| You | For a workflow that reads your mail or calendar, connect Microsoft 365 for workflows in Profile; a workflow runs as the account you choose. |

Orchestrate, actions, and workflows are off by default, so each organization's
admins manage their own rollout.

## Steps

There are three ways to create the workflow. Pick the one that fits.

- **Ask for it in chat.** Say what you want and when, such as "every Monday at
  8". Chat answers once as a preview and shows a **Proposed workflow** card.
  Check the schedule, alerts, and each task, then choose **Create & start**.
- **Repeat a plan that worked.** After an orchestrated answer you'd like again,
  choose **Repeat on a schedule** in its actions. The workflow repeats the exact
  steps you approved.
- **Build it in the editor.** In **Workflows**, choose **Create workflow**, add
  the tasks, choose the model or agent for each, and set **Trigger** to
  **Schedule**.

{% include media.html src="scenarios/weekly-briefing-proposal.png"
                      alt="A Proposed workflow card under a chat answer, showing a Monday 8:00 schedule, the alert choice, its task, and the Create & start and Create paused buttons."
                      capture="In a private chat, ask for a Monday-morning email summary every week and capture the Proposed workflow card. Use a test mailbox." %}

All three are in [Create a workflow]({{ '/guides/create-a-workflow/' | relative_url }}).
Then:

1. Under **Alerts**, choose whether to be told after every run or only when a
   condition is met, such as a failed run or a word in the result.
2. Wait for the first run, or choose **Run** to try it now.
3. Open the run to read its result, or [ask about it in chat]({{ '/guides/ask-about-workflow-results/' | relative_url }}).
4. Check [workflow activity]({{ '/guides/view-workflow-activity/' | relative_url }}) if a
   run fails or finishes with errors.

## Prompts to try

> Every Monday at 8, go through my email from the last week and tell me what I
> should focus on, with anything overdue at the top.

> Each Friday afternoon, look at what's been added to the team's policy
> library this week and summarize what changed.

> On the first of every month, total last month's expenses from the finance
> folder by cost center and save the table as an Excel file.

> Last week's report looked off. What did Monday's run say about the Contoso
> renewal?

## Related

- [Create a workflow]({{ '/guides/create-a-workflow/' | relative_url }})
- [Trigger a workflow]({{ '/guides/trigger-a-workflow/' | relative_url }})
- [Turn a request into a finished file]({{ '/scenarios/finished-file/' | relative_url }})
- [Work with your email, calendar, and files from chat]({{ '/scenarios/email-calendar-files/' | relative_url }})
