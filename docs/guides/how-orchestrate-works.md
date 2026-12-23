---
layout: page
title: "How Orchestrate works"
description: "Follow one Orchestrate turn from your request to a checked answer: the plan, your approval, the sources it reads, the steps, the files, and the answer check."
section: "Guides"
audience: user
---

With Orchestrate on, you describe the result you want instead of choosing
documents, web search, an agent, and a model before you ask. SimpleChat writes a
plan, shows it to you, runs it once it's approved, and checks the answer against
your request before you see it.

Orchestrate is part of the Modern interface. Orchestrate, actions, and workflows
are off by default, so each organization's admins manage their own rollout. If
you don't see **Orchestrate** in the chat composer, your admins haven't turned it
on yet, or have turned it on for a smaller group of people for now.

{% include orchestrate-turn-diagram.html %}

## One turn, step by step

1. **You ask.** Turn on **Orchestrate** in the composer and write your request
   as you'd say it, for example "Compare our two vendor contracts and give me a
   one-page summary of the differences as a Word document."
2. **SimpleChat plans.** A planner model reads your request, the documents and
   other sources you selected, and short summaries of earlier work in this
   conversation. It writes a plan of steps that use only what you're allowed to
   use. If something essential is missing, such as a date range or which
   contract is the newer one, it asks you first. A question can also come up
   later, while the plan runs, when a step finds something only you can
   decide.
3. **You review the plan.** Depending on the approval mode, the plan waits for
   you, runs after a countdown, or starts on its own. You can run it, open it to
   switch steps off, ask the planner to change it, or cancel it.
4. **Gather.** Steps collect what the answer needs: passages from your
   documents, rows from spreadsheets, web results, and what agents and actions
   return.
5. **Reason.** Steps analyse documents, compare them, calculate over
   spreadsheets with code, merge files, generate images you asked for, and
   prepare the content of the answer and of each file.
6. **Check.** Before anything is delivered, the prepared answer is checked
   against your request and the gathered evidence. Missing pieces are corrected
   from the evidence where possible.
7. **Render.** When you asked for files, they're made from the checked content.
8. **You read the answer.** The answer shows its sources, the plan's details
   record what ran and what was checked, and each file has its own card.

The three middle roles, Gather, Reason, and Render, describe what a step is for.
They aren't fixed stages: a plan can gather, reason, gather again, and reason
over both results. The order comes from what each step needs from the others.

## What the plan may contain

A plan is made from the capabilities your admins allow. Each step uses one of
them.

| Capability | Role | What it does |
| --- | --- | --- |
| Search documents | Gather | Finds relevant passages across the documents you can read. |
| Inspect spreadsheets | Gather | Reads sheet names, headers, row counts, and sample rows. |
| Inspect reference document | Gather | Reads the structure of a Word or PowerPoint file you want to reuse. |
| Search the web | Gather | Looks the question up on the public web. |
| Read linked pages | Gather | Reads pages you linked to in your message. |
| Research in depth | Gather | Discovers sources with a bounded set of web searches, then reads and follows them. |
| Use an action | Gather | Uses one action you can already use, and may call several of its functions. |
| Ask an agent | Gather | Hands a task to one of your agents. |
| Search conversations | Gather | Searches your private conversations by title or visible messages. |
| Read conversation references | Gather | Reads short excerpts from your own private conversations. |
| Run workflow | Gather | Starts one of your saved personal workflows. |
| Read workflow results | Gather | Reads the saved result of one of your finished workflow runs. |
| Analyse documents | Reason | Reads documents end to end to answer a question. |
| Compare documents | Reason | Compares one document against others. |
| Analyse spreadsheets | Reason | Computes over CSV or Excel data instead of reading it as prose. |
| Merge spreadsheets | Reason | Combines rows of several CSV or Excel files into one table. |
| Merge documents | Reason | Joins PDFs, Word documents, or slide decks into one file. |
| Create from reference | Reason | Prepares new content in the formatting of a Word or PowerPoint file. |
| Refresh document content | Reason | Updates chosen content in a document and keeps the rest. |
| Prepare content | Reason | Writes the answer, or the content of a file, from earlier results. |
| Generate image | Reason | Generates one image for the answer and for Word, PDF, or PowerPoint files. |
| Propose workflow | Reason | Proposes a personal workflow for recurring work, on a card you approve. |
| Hand off large work | Reason | Hands work too large for one plan to a one-time workflow. |
| Send to conversation | Reason | Queues a task for another of your private conversations. |
| Render prepared file | Render | Creates one downloadable file from prepared content. |

Most capabilities can appear as often as the plan needs. A plan can generate
at most 4 images and start at most 3 workflows, and it can propose a workflow,
hand off large work, or send to another conversation once. Your admins also set
the most steps a plan may have, 8 unless they change it.

{% include media.html src="guides/how-orchestrate-works-plan-card.png" alt="An Orchestrate plan card in a conversation listing Gather, Reason, and Render steps with their sources, and Run, Edit, and Cancel controls." title="A plan waiting for review" capture="In the Modern interface with Orchestrate on, ask for a comparison of two sample documents as a Word file, with the approval mode set to review. Capture the plan card before running it, showing its steps, their sources, and the Run, Edit, and Cancel controls. Use sample documents." %}

## Approve, change, or stop a plan

How a plan starts depends on the approval mode:

| Mode | What happens |
| --- | --- |
| Review before running | The plan waits until you choose **Run**. This is the default. |
| Run automatically after a countdown | The plan runs when a countdown ends, 10 seconds unless your admins change it. Opening **Edit** stops the countdown, and the plan then waits for **Run**. |
| Run automatically | The plan starts as soon as it's written. |

If your admins allow it, you choose your own mode, and SimpleChat saves your
choice to your account. Some plans always wait for you, whatever the mode: a
plan that starts a saved workflow, hands work off to a workflow, or sends a task
to another conversation.

Before a plan runs, you can:

- open **Review** to read each step and why it's there, switch off steps you
  don't need, and remove documents from a step;
- open **Edit** and use **Ask planner** to describe a change, such as "skip the
  web search and only use the two contracts." The planner writes a new version,
  and **History** keeps the earlier ones;
- cancel the plan.

While it runs, the composer's stop button stops it. A plan that has started can't
be edited. The step-by-step controls are in
[Review and edit orchestration plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }}).

## Which sources a plan may read

A plan never reaches more than you could by hand. Every step uses your own
access: the workspaces and documents you can read, the agents and actions you
can use, and the web features your admins turned on for you. Access is checked
again when each step runs, so a document or action you lose access to after the
plan is written isn't read.

- **Documents.** The documents and tags you selected narrow what's searched.
  Selected sources a plan doesn't read are named in the plan and the answer.
- **The web.** Unless your admins allow conversation context in web searches, a
  web search sends only your current message and your answers to the planner's
  questions, never your conversation history, files, or documents.
- **Agents and actions.** A plan uses an action directly only when your admins
  turned on action access. Microsoft 365 steps that gather information only
  read. A step that sends an email or invitation follows that action's own
  delivery setting, so approving the plan doesn't send a message that is set
  for manual review.
- **Your workflows and conversations.** Only your own personal workflows and
  private conversations, and only when your admins turned those capabilities
  on.

## What you see while it runs

The plan card shows each step's status, grouped as **Gather evidence**,
**Prepare answer**, and **Deliver file**. Expand it to see the exact step names.
You can leave the conversation or refresh the page: the run continues on the
server, and the card picks up its progress when you return.

If a step needs something only you can decide, the run waits and shows you a
question in the conversation. It carries on once you answer.

When a step fails for a reason SimpleChat knows how to recover from, it applies
that recovery and runs the step again, within the approved plan. If that isn't
enough, the planner can write a revised plan that keeps the completed steps and
uses only the sources of the original plan. You see one turn and one answer.

## How the answer is checked

The check runs on the prepared answer, and on the content of each file, before
you see it:

1. It lists what your request asks for and divides the answer into its claims.
2. It asks the gathered evidence about each claim.
3. Something you asked for that the answer doesn't provide is sent back to be
   added from the evidence, up to the number of corrections your admins allow,
   2 unless they change it. When the evidence doesn't have it, the planner may
   be asked once for a plan that gathers more.
4. A claim no evidence supports is delivered with a note that names it, and a
   claim a source states differently is delivered with both versions stated.

So an answer can say what it couldn't find. That isn't a failed turn: it tells
you where the gathered sources stop. The plan's details show which checks
completed, such as **Reviewed against gathered information**.

## Files

A plan makes a file only when you ask for one. It can deliver CSV, Excel, JSON,
Markdown, PDF, PowerPoint, text, Word, and XML files. Several files can share
the same prepared results, so asking for a Word report and a slide deck doesn't
repeat the analysis. Each file has its own card and status, and a failed file
can be retried on its own. See
[Create files with orchestration]({{ '/guides/create-files-with-orchestration/' | relative_url }}).

## Limits

Your admins set how long one step and one run may take, 3 minutes and 15
minutes unless they change them, and how many recoveries a run may apply. When
a limit is reached, the answer says what finished and what didn't.

## Related

- [Review and edit orchestration plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }})
- [Create files with orchestration]({{ '/guides/create-files-with-orchestration/' | relative_url }})
- [Microsoft 365 data and approvals]({{ '/guides/microsoft-365-conversation-data/' | relative_url }})
- [How workflows work]({{ '/guides/how-workflows-work/' | relative_url }})
- [Orchestration settings]({{ '/admin/orchestration/' | relative_url }}), for admins
