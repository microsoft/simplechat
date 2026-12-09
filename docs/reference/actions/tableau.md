---
layout: page
title: "Tableau"
description: "Full guide for the Tableau SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: tableau -->

{% include media.html src="reference/actions-tableau-configuration.png" alt="Tableau action configuration UI." title="Tableau configuration" capture="Capture Server and Site, Authentication, Discovery Limits, and Test Connection. Redact credentials." %}

## What it does

Tableau is a read-only discovery action built on Tableau Server Client. It searches Tableau content and lists projects, workbooks, views, datasources, and workbook details.

## When to use it

- **Choose it when** people need to find a Tableau workbook or understand what's published without leaving chat.
- **Choose something else when** you need the numbers behind a dashboard: query the source with Snowflake, Databricks, or SQL Database.

Use Tableau when users need to find or reason about Tableau assets without switching contexts. It is for metadata and content discovery, not rendering Tableau dashboards or editing assets. For underlying data questions, use the source action such as Snowflake, Databricks, or SQL.

## Example request

> Which Tableau workbooks cover regional sales, and who owns them?

## What an admin sets up

- The Tableau Server or Tableau Cloud URL, and the site, if not the default.
- A personal access token, or a username and password, for an account that can read the content.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.

## Before you start

- Tableau Server or Tableau Cloud base **Server URL**.
- Optional **Site Content URL**; leave blank for the default Tableau Server site.
- Personal Access Token name/secret or username/password.
- Agents/actions enabled with [`enable_semantic_kernel`]({{ '/admin/agents-actions/' | relative_url }}).

## Configure the action

1. Choose **Tableau**.
2. Set **Server URL** without the site path.
3. Set **Site Content URL** if the site is not the default.
4. Choose **Authentication Method**: **Personal Access Token** or **Username and Password**.
5. Fill **PAT Name** and **PAT Secret**, or **Username** and **Password**.
6. Set **Page Size**, **Max Results**, **Timeout (seconds)**, and **Use Tableau server version negotiation**.
7. Use **Test Connection**.

## Example prompts

- "Find workbooks related to quarterly pipeline and list their views."
- "Which datasources are used by this workbook ID?"
- "Search Tableau projects for finance reporting assets."

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| No content is returned | The Tableau credential can sign in but lacks content access. | Grant Tableau permissions or use a PAT for a user with intended access. |
| Site sign-in fails | Site Content URL includes the full path or is wrong. | Use only the content URL segment, or leave blank for the default site. |
| Version errors appear | Server version negotiation does not match the environment. | Toggle **Use Tableau server version negotiation** and retest. |

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Databricks](../databricks/)
- [Snowflake](../snowflake/)

