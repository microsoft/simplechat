---
layout: page
title: "Turn a request into a finished file"
description: "Describe the report, table, or deck you need, check the plan SimpleChat proposes, and download the file it makes."
permalink: /scenarios/finished-file/
nav_section: scenarios
map:
  stages:
    - title: An admin turns on
      nodes:
        - { icon: bi-diagram-3, title: "Chat Orchestration", text: "And sets the approval mode", who: admin }
    - title: You ask, with Orchestrate on
      nodes:
        - { icon: bi-chat-dots, title: "The result you need", text: "Sources, content, and file formats", who: user }
    - title: You review the plan
      nodes:
        - { icon: bi-search, title: "Gather", text: "Documents, web, data, actions" }
        - { icon: bi-lightbulb, title: "Reason", text: "Findings and prepared content" }
        - { icon: bi-file-earmark-arrow-down, title: "Render", text: "One step for each file" }
    - title: You get
      nodes:
        - { icon: bi-download, title: "Files to download", text: "And an answer in chat", who: user }
        - { icon: bi-calendar-week, title: "Repeat on a schedule", text: "Save the plan as a workflow", who: user, optional: true }
---

## What you end up with

You describe a result, "a findings table as Excel and a two-page summary as
Word", and SimpleChat proposes a plan: what it will read, what it will work
out, and which files it will make. You check the plan, change it if you need
to, and run it. The answer arrives in chat with the files ready to download.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | Turn on **Enable Chat Orchestration**. It is off by default. Choose the **Default approval mode**: plans wait for review unless you change it. See [Orchestration settings]({{ '/admin/orchestration/' | relative_url }}). |
| Admin, optional | Turn on what plans may use: web search, image generation, agents and actions, and Microsoft 365. A plan can only use what is turned on for you. |
| You | Put the source documents in a workspace, or attach them in chat. |

Orchestrate, actions, and workflows are off by default, so each organization's
admins manage their own rollout.

## Steps

1. Select your source documents under **Documents**, if the work uses them.
2. Turn on **Orchestrate** and describe the result: what to work out, from
   which sources, and each file you want with its format.
3. Read the plan. **You asked for** lists each thing you requested and the step
   that produces it. A file is made only by a **Render** step; anything marked
   **Not available** won't be produced, and the plan says why. See
   [Create files with orchestration]({{ '/guides/create-files-with-orchestration/' | relative_url }}).
4. To change the plan, choose **Edit** and say what to change in plain words.
   Then run it. See [Review and edit orchestration plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }}).
5. Download the files from the answer. To make another format from the same
   work, ask for it; the plan reuses what it already worked out.
6. If you'll want the same thing again next week, use **Repeat on a schedule**
   on the answer. See [Get the same briefing every week]({{ '/scenarios/weekly-briefing/' | relative_url }}).

{% include media.html src="scenarios/finished-file-plan.png"
                      alt="An orchestration plan waiting for review, with You asked for listing an Excel table and a Word summary, each beside the Render step that makes it."
                      capture="With Orchestrate on, ask for an Excel table and a Word summary from three selected sample contracts, and capture the plan before running it." %}

## Prompts to try

> Go through the three supplier contracts I've selected and pull out the
> renewal dates, notice periods, and price increase clauses. I want that as an
> Excel table, plus a one-page Word summary of anything risky.

> Turn the selected project update into a short PowerPoint for the steering
> group: five slides at most, with decisions needed on the last one.

> Compare our travel policy with the new per diem rates on the GSA site and
> give me a PDF memo listing what needs to change.

> Take the incident notes from this week and write them up as a Word report
> with a timeline table. Don't use the web.

## Related

- [Create files with orchestration]({{ '/guides/create-files-with-orchestration/' | relative_url }})
- [Review and edit orchestration plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }})
- [Reuse a generated file]({{ '/guides/reuse-generated-files/' | relative_url }})
- [Get numbers out of spreadsheets]({{ '/scenarios/numbers-from-spreadsheets/' | relative_url }})
