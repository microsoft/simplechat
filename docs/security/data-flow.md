---
layout: page
title: "Data flow and privacy"
description: "Where SimpleChat keeps your data, what leaves your Azure environment and when, and the settings that control retention and what people may upload."
permalink: /security/data-flow/
---

SimpleChat keeps its data in the Azure services you deploy, in the regions you
choose. Documents are stored in your storage account, indexed in your AI Search
service, and recorded in your Cosmos DB account. Prompts and the content
retrieved for them go to the models you configure.

{% include diagrams/data-boundary.html %}

## What leaves your environment

Data leaves your Azure environment only through capabilities an admin turns on:

| Capability | What is sent | Where |
| --- | --- | --- |
| **Web search** | Only the message the person just typed, as the search query. Not workspace content, files, history, instructions or who they are. | Grounding with Bing Search through Foundry, or Microsoft Web IQ. Bing is outside the Azure compliance boundary. |
| **URL Access** | A request for the page the person pasted. | That web site. |
| **Actions and agents** | What each action is built to send, such as a query, a ticket or an email. | The system the action connects to. |
| **Microsoft 365 and Graph** | Requests on the signed-in person's behalf, with their permissions. | Microsoft Graph. |
| **Models outside your subscription** | The prompt and retrieved content. | The model endpoint you configured. |

[Use web search]({{ '/guides/use-web-search/' | relative_url }}) explains the web
search boundary in detail. If your organization limits what may be sent to
public search, limit web search to approved groups.

## Settings that protect data

- **Retention** deletes conversations and documents after the period your
  organization sets; see [data lifecycle]({{ '/admin/data-lifecycle/' | relative_url }}).
- **User agreement** must be accepted before upload, and every acceptance is
  logged; see [appearance]({{ '/admin/appearance/' | relative_url }}#notices).
- **Classification banners** show a document's or the site's classification.
  They inform people; they don't control access.
- **Content Safety** checks chat input and output; see
  [security settings]({{ '/admin/security/' | relative_url }}#content-safety).
- **Assignments** limit which models, agents, actions and knowledge each person
  or group can use.

## Logs and telemetry

Application Insights and Log Analytics record requests, errors and events, and
SimpleChat's activity logs record administrative and user actions. Treat these
stores as sensitive: limit who can query them, and set their retention to match
your policy.

Related: [security at a glance]({{ '/security/' | relative_url }}).
