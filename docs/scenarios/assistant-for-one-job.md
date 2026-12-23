---
layout: page
title: "Build an assistant for one job"
description: "Make an agent that knows its job, reads only the documents it should, and uses the tools that job needs, then share it with your team."
permalink: /scenarios/assistant-for-one-job/
nav_section: scenarios
map:
  stages:
    - title: An admin turns on
      nodes:
        - { icon: bi-robot, title: "Agents", text: "Enable Agents, then personal or group agents", who: admin }
        - { icon: bi-plug, title: "Actions", text: "Personal or group actions", who: admin }
    - title: You build
      nodes:
        - { icon: bi-card-text, title: "The agent", text: "Its job, model, and instructions", who: user }
        - { icon: bi-folder2-open, title: "Its knowledge", text: "Workspaces, narrowed by tags or documents", who: user }
        - { icon: bi-tools, title: "Its actions", text: "Only the operations the job needs", who: user, optional: true }
    - title: People use it
      nodes:
        - { icon: bi-chat-dots, title: "Use in chat", text: "Or from the Agents catalogue", who: user }
        - { icon: bi-people, title: "Shared through a group", text: "Or a chat link", who: user, optional: true }
---

## What you end up with

An agent is an assistant with one job, such as checking contracts against your
procurement policy or answering questions about a product line. It follows
instructions you write, reads only the documents you give it, and uses only the
tools, called actions, that the job needs. You start a chat with it by name,
and a group agent is there for the whole team.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | Turn on **Enable Agents**, then **Allow User Agents** for personal agents or **Allow Group Agents** for group agents. All three are off by default. See [Agents and actions settings]({{ '/admin/agents-actions/' | relative_url }}). |
| Admin | For agents with tools, turn on **Allow Personal Actions** or **Allow Group Actions**. Admins can also provide global actions that people use without seeing their credentials. |
| Admin, optional | Use **Feature Governance** to decide who may use personal and group agents, actions, and model endpoints. See [Governance settings]({{ '/admin/governance/' | relative_url }}). |
| You | Know the job well enough to write it down: what the agent is for, what it should read, and what it must never do. |

Orchestrate, actions, and workflows are off by default, so each organization's
admins manage their own rollout.

## Steps

1. Look in **Agents** first. Someone may already have built what you need.
2. Choose **New agent**. Give it a name and a one-line description of its job,
   and choose its model. See [Build agents and actions in My Workspace]({{ '/guides/workspace-agents-and-actions/' | relative_url }}).
3. Write its instructions: the job, who it is for, how to answer, and when to
   use each action. See [Design agents that work]({{ '/guides/create-agents/' | relative_url }}).
4. Choose the workspaces it reads, then narrow them with tags or specific
   documents.
5. If the job needs a tool, such as a database, an API, or Microsoft 365, open
   **Actions** in the agent and attach an existing action or choose **New
   action**. Enable only the operations the job needs. See
   [Create an agent with actions]({{ '/guides/create-an-agent-with-actions/' | relative_url }})
   and the [actions reference]({{ '/reference/actions/' | relative_url }}).
6. Save, choose **Use in chat**, and test it with the questions people will
   really ask, including ones it should refuse.
7. To share it, build it in a group workspace instead, or give people a
   [chat link]({{ '/guides/create-workspace-chat-links/' | relative_url }}) that opens it.

## Prompts to try

> Here's the supplier's contract. Does anything in it go against our
> procurement policy? Quote the clause each time.

> A customer says the X200 keeps dropping its connection after the latest
> update. What should support check first?

> Draft a reply to this customer complaint. Keep it short, don't promise a
> refund, and point them to the warranty terms.

> What's the status of ticket INC0012345, and has anyone updated it this week?

## Related

- [Ask questions about a database in plain words]({{ '/scenarios/database-questions/' | relative_url }})
- [Work with your email, calendar, and files from chat]({{ '/scenarios/email-calendar-files/' | relative_url }})
- [Call another agent]({{ '/guides/call-another-agent/' | relative_url }})
- [Work with ServiceNow tickets from chat]({{ '/guides/servicenow/' | relative_url }})
