---
layout: page
title: "Ask questions about a database in plain words"
description: "Give an agent read-only access to a database so people can ask about current records without writing SQL, and see the query behind each answer."
permalink: /scenarios/database-questions/
nav_section: scenarios
map:
  stages:
    - title: An admin turns on
      nodes:
        - { icon: bi-robot, title: "Agents and actions", text: "Enable Agents, plus personal, group, or global actions", who: admin }
    - title: Whoever owns the data
      nodes:
        - { icon: bi-database, title: "A SQL Database action", text: "Read-only, with row and time limits", who: user }
        - { icon: bi-diagram-2, title: "A SQL Schema action", text: "A separate action just for table lookups", who: user, optional: true }
    - title: Whoever owns the job
      nodes:
        - { icon: bi-robot, title: "An agent", text: "Instructions that explain the data", who: user }
    - title: People ask
      nodes:
        - { icon: bi-chat-dots, title: "Questions in plain words", text: "Answered from current rows", who: user }
---

## What you end up with

An agent that answers questions about a database, such as license counts,
revenue by region, or open requests, from the current rows. People ask in plain
words; the agent looks up the tables, writes the SQL, runs it read-only, and
explains the result.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | Turn on **Enable Agents** and the actions scope you'll use: **Allow Personal Actions**, **Allow Group Actions**, or a global action the admin creates. See [Agents and actions settings]({{ '/admin/agents-actions/' | relative_url }}). |
| Database owner | A SQL Server, Azure SQL, PostgreSQL, MySQL, or SQLite database the app can reach, and a sign-in for it with read access only. Managed identity avoids storing a password. |
| You | The agent's instructions: what the tables mean and which questions it should answer. |

Orchestrate, actions, and workflows are off by default, so each organization's
admins manage their own rollout.

## Steps

1. Create a **SQL Database** action with **Query Plugin** selected. Choose the
   database type and connection, leave **Read Only Mode** at **Yes
   (Recommended)**, and set **Max Rows** and **Timeout (seconds)**. Test the
   connection before saving. See [SQL Database]({{ '/reference/actions/sql-query/' | relative_url }}).
2. The agent can look up tables and columns before it writes a query. To give
   that its own action, choose **Schema Plugin** in the same panel. See
   [SQL Schema]({{ '/reference/actions/sql-schema/' | relative_url }}).
3. Create an agent, attach the action, and write instructions that explain
   the data in business terms: what each table holds, how they join, and what
   words people use for things. See [Create an agent with actions]({{ '/guides/create-an-agent-with-actions/' | relative_url }}).
4. Test with real questions, including ones the data can't answer, and check
   that the agent says so rather than guessing.
5. Share the agent through a group workspace, or a [chat link]({{ '/guides/create-workspace-chat-links/' | relative_url }}).

To try it without your own data, the [agent scenarios]({{ '/explanation/scenarios/agents/' | relative_url }})
include sample databases, agent instructions, and demo questions for software
license management and revenue variance analysis.

For Snowflake, Databricks, or Azure Cosmos DB, use their own actions; see the
[actions reference]({{ '/reference/actions/' | relative_url }}). For spreadsheets, see
[Get numbers out of spreadsheets]({{ '/scenarios/numbers-from-spreadsheets/' | relative_url }}).

## Prompts to try

> How many Office 365 licenses are we using, and how many are left?

> Can we cover the Photoshop request from Finance with what we already own, or
> do we need to buy more?

> Which of the open license requests can't we cover with what we already have?

> Customs came in under forecast in April. Was that part of a national jump in
> refunds, or something on our side?

## Related

- [Build an assistant for one job]({{ '/scenarios/assistant-for-one-job/' | relative_url }})
- [Agent scenarios]({{ '/explanation/scenarios/agents/' | relative_url }})
- [Actions reference]({{ '/reference/actions/' | relative_url }})
