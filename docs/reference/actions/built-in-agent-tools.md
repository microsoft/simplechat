---
layout: page
title: "Built-in agent tools"
description: "Two tools local agents get from SimpleChat without any setup: decline a request outside the agent's purpose, and name the result a requested file is made from."
section: "Reference"
audience: user
---

## What it does

Besides the actions you attach, a local agent gets a few tools from SimpleChat
itself. [User input](../user-input/) lets it ask the person a question. Two more
work the same way:

| Tool | What it does |
| --- | --- |
| Decline a request | Lets the agent say a request is outside what it's for, as its description and instructions define it, with a sentence or two explaining why. The agent then writes its reply. |
| Use an action result | When the person asked for a CSV, JSON, XML, Word, or PDF file, lets the agent name which of its own action results from this turn holds the rows for that file. |

Both are recorded with the answer's tool calls, so the answer's sources show
that the agent declined, or which result a file was made from.

## When to use it

- **You don't choose these tools.** A local agent gets them when a turn needs
  them.
- **If an agent declines too often or too rarely**, change its description and
  instructions, which define what it's for.

Decline a request keeps a focused agent, such as a travel-policy assistant, from
answering questions it wasn't built for. When the person turned on web search for
the turn and the agent received web results, its first decline is sent back to
it with the number of results, so it doesn't decline a question those results
answer. Declining again stands.

Use an action result means a file the person asked for is built from the data
the agent actually retrieved, not from rows it retyped. A name that doesn't
match one of this turn's action results goes back to the agent to correct;
nothing is selected.

## Example request

> Find the invoices more than 60 days overdue and give me a CSV of them.

The agent runs its finance action, then names that result as the rows of the
CSV.

## What an admin sets up

- Nothing to set: there's no switch and nothing to attach. Agents and actions
  must be turned on, as for any agent.

## Where it's used

- **Local agents** in Modern interface chat, and in Orchestrate steps that ask
  an agent. Foundry-backed agents don't receive them.

## Related

- [User input](../user-input/)
- [Actions catalog]({{ '/reference/actions/' | relative_url }})
- [Design agents that work]({{ '/guides/create-agents/' | relative_url }})
