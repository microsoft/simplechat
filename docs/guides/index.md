---
layout: page
title: "Guides"
description: "Task-oriented guides for getting work done in SimpleChat."
section: "Guides"
audience: user
version: "0.261.398"
---

## Start with a task

These guides focus on what you are trying to accomplish, why the task is useful, and what to verify when you are done. They now include the former tutorial and how-to content so every task guide lives under one URL space.

Use this section when you want momentum first: each page is a practical path through one capability, with enough context to be useful and not so much detail that onboarding stalls. If you need conceptual background, switch to the explanation pages. If you need exact settings or route details, switch to the reference pages.

Saved **workflows** are repeatable automations that you create and run. The
application's internal upload, content-check, and grounded-request pipelines are
different: see [Application pipelines and concepts](#application-pipelines-and-concepts)
for those explanations.

## Getting started

| Guide | What you will do | Audience |
| --- | --- | --- |
| [Getting started with Simple Chat]({{ '/guides/getting-started/' | relative_url }}) | Deploy Simple Chat, configure the basics, upload a document, and run the first grounded conversation. | New users and admins |
| [What is Simple Chat]({{ '/start/about/' | relative_url }}) | Understand the platform, its major capabilities, and how teams use it. | Everyone |
| [Choose a deployment path]({{ '/start/deployment-options/' | relative_url }}) | Compare deployment options before you start installing or operating SimpleChat. | Admins |
| [FAQ]({{ '/start/faqs/' | relative_url }}) | Get quick answers to common setup, usage, and administration questions. | Everyone |

## Admin journeys

| Guide | What you will do | Audience |
| --- | --- | --- |
| [Deploy SimpleChat as an administrator]({{ '/guides/admin-deploy-simplechat/' | relative_url }}) | Choose a deployment path, prepare Azure resources, run the rollout, and verify first boot. | Admins |
| [Configure SimpleChat for the first time]({{ '/guides/admin-first-configuration/' | relative_url }}) | Walk Admin Settings in dependency order after a successful deployment. | Admins |
| [Configure AI Connections]({{ '/guides/configure-ai-connections/' | relative_url }}) | Configure a connection once, choose independent chat and image defaults, and understand automatic image-settings import. | Admins |
| [Set up imagery search]({{ '/guides/set-up-imagery-search/' | relative_url }}) | Let agents search satellite imagery from the public Planetary Computer catalog or your own GeoCatalog. | Admins |
| [Limit tokens per user with API Management]({{ '/guides/limit-tokens-per-user-with-apim/' | relative_url }}) | Send a hashed user key to APIM and use it to give each user a token rate limit and quota. | Admins |
| [Update an existing SimpleChat deployment]({{ '/guides/admin-update-simplechat/' | relative_url }}) | Back up, choose the right upgrade path, validate, and plan rollback. | Admins |
| [Operate SimpleChat day to day]({{ '/guides/admin-operate-simplechat/' | relative_url }}) | Monitor, scale, review safety and feedback, manage data, and troubleshoot. | Admins |
| [Enable a SimpleChat capability safely]({{ '/guides/admin-enable-a-capability/' | relative_url }}) | Turn on optional features with dependencies, role checks, validation, and rollback. | Admins |
| [Configure branding and support settings]({{ '/guides/configure-branding-and-support-settings/' | relative_url }}) | Change branding, home page text, health checks, API docs, classification banners, Support, external links, or global system settings. | Admins |

## Chat

| Guide | What you will do | Audience |
| --- | --- | --- |
| [Upload documents in chat]({{ '/guides/upload-documents-in-chat/' | relative_url }}) | Attach a local file directly to the current conversation for grounded chat. | Users |
| [Upload and manage documents]({{ '/guides/upload-and-manage-documents/' | relative_url }}) | Put the right files into the right workspace, recognize processing states, and keep retrieval clean as content grows. | Users |
| [Add documents]({{ '/guides/add-documents/' | relative_url }}) | Add documents to SimpleChat workspaces and validate that they are available for grounded answers. | Users |
| [Use tags in chat]({{ '/guides/use-tags-in-chat/' | relative_url }}) | Filter workspace documents by tag before asking grounded questions. | Users |
| [Use tags on conversations]({{ '/guides/use-tags-on-conversations/' | relative_url }}) | Organize conversation work by tagging the documents and document sets that drive the chat. | Users |
| [Use prompts in chat]({{ '/guides/use-prompts-in-chat/' | relative_url }}) | Reuse saved instructions while keeping the message, selected context, and model choice visible. | Users |
| [Read and discuss saved Analyze results]({{ '/guides/analyze-results/' | relative_url }}) | Review findings, evidence, coverage, and limitations, then discuss the saved result without claiming a fresh source pass. | Users |
| [Listen to replies]({{ '/guides/listen-to-replies/' | relative_url }}) | Have replies read aloud, follow along as each sentence is highlighted, and choose HD or SD voice quality. | Users |
| [Export a conversation]({{ '/guides/export-a-conversation/' | relative_url }}) | Download one or more conversations as JSON, Markdown, or PDF. | Users |
| [Fork a conversation]({{ '/guides/fork-a-conversation/' | relative_url }}) | Branch an existing chat so you can explore a different direction without changing the original thread. | Users |
| [Reference and send between conversations]({{ '/guides/reference-and-send-conversations/' | relative_url }}) | Reuse accessible conversation context or hand work to another conversation with the intended destination visible. | Users |
| [Create workspace chat links]({{ '/guides/create-workspace-chat-links/' | relative_url }}) | Make a short link from a workspace's Links section that opens a chat with an agent or model, and optionally documents, already chosen. | Users |
| [Collaborate in a conversation]({{ '/guides/collaborate-in-a-conversation/' | relative_url }}) | Invite others into a shared chat, use mentions, and approve participant-generated files. | Users |
| [Lock workspace scope in chat]({{ '/guides/lock-workspace-scope/' | relative_url }}) | Keep a conversation tied to the same selected workspaces after grounded answers. | Users |
| [Use deep research]({{ '/guides/use-deep-research/' | relative_url }}) | Ask chat to perform deeper evidence review for URLs and sources in a message. | Users |
| [Use web search]({{ '/guides/use-web-search/' | relative_url }}) | Ground an answer in current public web results, and see exactly what leaves SimpleChat when you do. | Users |
| [Review pasted URLs]({{ '/guides/review-pasted-urls/' | relative_url }}) | Use URL Access to review links included in the current chat message. | Users |
| [Generate images]({{ '/guides/generate-images/' | relative_url }}) | Use the chat Image control to request AI-generated images. | Users |
| [Review and edit orchestration plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }}) | Inspect proposed source and tool operations before approving a plan. | Users |
| [Create files with orchestration]({{ '/guides/create-files-with-orchestration/' | relative_url }}) | Ask for a deliverable, review the plan, and inspect the generated file rather than treating generation as verification. | Users |
| [Reuse a generated file]({{ '/guides/reuse-generated-files/' | relative_url }}) | Add a file a reply created to a workspace, or turn a generated Markdown file into a PowerPoint deck. | Users |
| [Microsoft 365 data and approvals]({{ '/guides/microsoft-365-conversation-data/' | relative_url }}) | Understand which identity accesses Microsoft 365 and when an operation needs approval. | Users |
| [Merge files in chat]({{ '/guides/merge-files/' | relative_url }}) | Combine several CSV or Excel files into one CSV or Excel file, even when their columns differ. | Users |

## Documents and workspaces

| Guide | What you will do | Audience |
| --- | --- | --- |
| [Create and manage tags]({{ '/guides/create-and-manage-tags/' | relative_url }}) | Create colored workspace tags and apply them to documents. | Workspace users |
| [Create a file sync]({{ '/guides/create-a-file-sync/' | relative_url }}) | Connect an external file source so SimpleChat can import workspace documents. | Workspace users |
| [Connect personal models in V2]({{ '/guides/personal-model-endpoints/' | relative_url }}) | Configure your own model resources and verify saved chat models without opening classic pages. | Workspace users |
| [Manage group workspaces]({{ '/guides/manage-group-workspaces/' | relative_url }}) | Use group workspaces for shared documents, prompts, agents, actions, and workflows. | Workspace users |
| [Use public workspaces]({{ '/guides/use-public-workspaces/' | relative_url }}) | Browse curated content shared with signed-in application users, with management rights kept separate. | Workspace users |
| [Review approval requests]({{ '/guides/review-approval-requests/' | relative_url }}) | Find, approve, or deny requests that need reviewer action. | Workspace users |
| [Classify documents]({{ '/guides/classify-documents/' | relative_url }}) | Set up document classification and use it to organize uploads, filter content, and improve team workflows. | Workspace users |

## Agents and actions

| Guide | What you will do | Audience |
| --- | --- | --- |
| [Create an action]({{ '/guides/create-an-action/' | relative_url }}) | Create a reusable tool that an agent can call when chat alone is not enough. | Agent builders |
| [Create an agent]({{ '/guides/create-an-agent/' | relative_url }}) | Build a reusable assistant with a clear role, model, knowledge, and instructions. | Agent builders |
| [Create agents]({{ '/guides/create-agents/' | relative_url }}) | Create reusable agents for common work and configure their instructions, model, and access. | Agent builders |
| [Create your first agent]({{ '/guides/create-your-first-agent/' | relative_url }}) | Define an agent role, tune instructions, connect knowledge sources, and test behavior. | Agent builders |
| [Create an agent with actions]({{ '/guides/create-an-agent-with-actions/' | relative_url }}) | Attach approved actions to an agent so it can use tools while answering. | Agent builders |
| [Use your own credentials with a shared action]({{ '/guides/personal-action-credentials/' | relative_url }}) | Sign in privately when an authorized shared Yamcs action needs your personal service or proxy identity. | Action users |

## ServiceNow agents

| Guide | What you will do | Audience |
| --- | --- | --- |
| [ServiceNow guides]({{ '/guides/servicenow/' | relative_url }}) | Start with the ServiceNow agent guide set and choose the right integration path. | Agent builders |
| [ServiceNow integration]({{ '/guides/servicenow/integration/' | relative_url }}) | Connect SimpleChat agents with ServiceNow capabilities. | Agent builders |
| [ServiceNow OAuth setup]({{ '/guides/servicenow/oauth-setup/' | relative_url }}) | Configure OAuth 2.0 for ServiceNow-backed agent actions. | Agent builders |
| [ServiceNow asset management setup]({{ '/guides/servicenow/asset-management-setup/' | relative_url }}) | Configure asset management workflows for ServiceNow integration. | Agent builders |
| [ServiceNow two-agent setup]({{ '/guides/servicenow/two-agent-setup/' | relative_url }}) | Split ServiceNow work across two coordinated agents. | Agent builders |

## Automation

Use these guides for saved, repeatable workflow definitions and their runs.
Reading a stored result explains a past run; it does not rerun its sources.

| Guide | What you will do | Audience |
| --- | --- | --- |
| [Create a workflow]({{ '/guides/create-a-workflow/' | relative_url }}) | Save a repeatable multi-step task that can run manually or on a schedule. | Workflow owners |
| [Trigger a workflow]({{ '/guides/trigger-a-workflow/' | relative_url }}) | Run a workflow now, schedule future runs, and inspect run activity. | Workflow owners |
| [View workflow activity]({{ '/guides/view-workflow-activity/' | relative_url }}) | Watch a run as a timeline, cancel it, and review the email or invitation it saved. | Workflow owners |
| [Ask about workflow results]({{ '/guides/ask-about-workflow-results/' | relative_url }}) | Ask chat about a finished workflow run's stored result without running it again. | Workflow owners |

## Application pipelines and concepts

These pages explain how the application works rather than how to author an
automation. Use them when diagnosing ingestion, understanding a grounded answer,
or deciding which services and controls a capability requires.

| Explanation | What it covers | Audience |
| --- | --- | --- |
| [Application workflows]({{ '/reference/application-workflows/' | relative_url }}) | Internal ingestion, configurable content checks, and the eight-stage grounded request with its separate data-use qualification. | Users, admins, and developers |
| [Architecture]({{ '/explanation/architecture/' | relative_url }}) | Application, identity, data, AI-service, and optional outbound-connection boundaries. | Admins and developers |
| [Feature guidance]({{ '/explanation/feature_guidance/' | relative_url }}) | Capability dependencies, rollout readiness, and operating responsibilities. | Admins |

## Deployment operations

| Guide | What you will do | Audience |
| --- | --- | --- |
| [Enterprise networking]({{ '/guides/enterprise-networking/' | relative_url }}) | Plan and configure networking for enterprise deployments. | Operators |
| [Scale SimpleChat on Azure]({{ '/guides/scale-simplechat-on-azure/' | relative_url }}) | Coordinate App Service, Cosmos DB, Search, and AI service scaling decisions. | Operators |
| [Upgrade paths]({{ '/guides/upgrade-paths/' | relative_url }}) | Choose a safe update path and validate the deployment after upgrade. | Operators |
| [Docker customization]({{ '/guides/docker-customization/' | relative_url }}) | Customize the container image or runtime when the default image is not enough. | Operators |
| [Model endpoint identity]({{ '/guides/model-endpoint-identity-setup/' | relative_url }}) | Configure managed identity access for model endpoints. | Operators |
| [Use managed identity]({{ '/guides/use-managed-identity/' | relative_url }}) | Replace stored secrets with managed identity where supported. | Operators |
| [Azure Speech managed identity setup]({{ '/guides/azure-speech-managed-identity-setup/' | relative_url }}) | Configure Azure Speech to use managed identity. | Operators |
| [Microsoft Teams app configuration]({{ '/guides/microsoft-teams-app/' | relative_url }}) | Run SimpleChat as a Microsoft Teams personal tab with Teams SSO. | Operators |
| [Special setup scenarios]({{ '/deploy/special-scenarios/' | relative_url }}) | Handle special deployment scenarios that do not fit the standard setup path. | Operators |

## Account and experience

| Guide | What you will do | Audience |
| --- | --- | --- |
| [Update profile preferences]({{ '/guides/update-profile-preferences/' | relative_url }}) | Adjust personal SimpleChat preferences such as appearance, tutorials, notifications, memory, and retention. | Users |
| [Manage notifications]({{ '/guides/manage-notifications/' | relative_url }}) | Review, filter, search, and mark SimpleChat notifications as read. | Users |
| [Browse latest features]({{ '/guides/browse-latest-features/' | relative_url }}) | Find out what changed in recent releases and jump to the page where each capability lives. | Users |
| [Send feedback]({{ '/guides/send-feedback/' | relative_url }}) | Prepare a bug report or feature request email for your SimpleChat administrators. | Users |
| [Create custom pages]({{ '/guides/create-custom-pages/' | relative_url }}) | Create custom pages for tailored app experiences. | Admins |
| [Solution demos]({{ '/guides/solution-demos/' | relative_url }}) | Explore demonstration scenarios and examples for SimpleChat solutions. | Everyone |
| [External applications]({{ '/reference/external-applications/' | relative_url }}) | Understand how external applications integrate with SimpleChat. | Developers |
