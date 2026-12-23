---
title: "Architecture"
description: "The Azure services SimpleChat runs on, which ones are optional, and how a question becomes an answer that cites your documents."
permalink: /explanation/architecture/
lead_figure: architecture-figure.html
---

SimpleChat is one web app in your Azure subscription. It signs people in with
Microsoft Entra ID, keeps conversations and settings in Cosmos DB, finds
passages in your documents with Azure AI Search, and sends questions to the
model endpoints your admins connect. When an admin allows it, agents, actions,
and workflows can also reach Microsoft 365, other APIs, MCP servers, and the web.

## How a question becomes a cited answer

A question that uses workspace documents moves through eight steps. The numbers
match the diagram.

<ol class="docs-flow">
    <li><b>Submit the question</b><span>A signed-in person sends a message with the workspaces and documents they chose.</span></li>
    <li><b>Retrieve workspace evidence</b><span>The app searches the selected workspaces in Azure AI Search and keeps only the excerpts the person is allowed to read.</span></li>
    <li><b>Assemble the model context</b><span>The message, the excerpts, and recent conversation history from Cosmos DB are combined within the model's context limit.</span></li>
    <li><b>Apply configured content checks</b><span>If an admin set up Content Safety or content screening, the request is checked at the checkpoints they chose.</span></li>
    <li><b>Provider monitoring and retention</b><span>The model service's own monitoring and retention terms apply. They depend on the service, the cloud, and your agreement.</span></li>
    <li><b>Execute the model request</b><span>The app sends the assembled context to the configured chat model.</span></li>
    <li><b>Return the model response</b><span>The answer comes back. Reply checks, if they're on, run before or after the text is shown, as configured.</span></li>
    <li><b>Present the answer with citations</b><span>The answer appears with links to the excerpts it used, and the turn is saved to Cosmos DB.</span></li>
</ol>

The [grounded request walkthrough]({{ '/reference/application-workflows/#grounded-chat-request-walkthrough' | relative_url }})
covers each step in detail, including the difference between a provider's
data-use terms and the app's own conversation storage.

## What each service does

| Service | What it does | Needed for | Configure it in |
| --- | --- | --- | --- |
| Microsoft Entra ID | Signs people in. App roles decide who can administer and who can use restricted features. | <span class="docs-need docs-need--req">Required</span> | [Security settings]({{ '/admin/security/#access-roles' | relative_url }}) |
| Azure App Service | Runs the SimpleChat web app: the interface and its API. | <span class="docs-need docs-need--req">Required</span> | [Deploy and operate]({{ '/deploy/' | relative_url }}) |
| Azure Cosmos DB | Conversations, document records and their processing status, users, groups, and settings. | <span class="docs-need docs-need--req">Required</span> | [Scale settings]({{ '/admin/scale/#cosmos' | relative_url }}) |
| Model endpoints | Chat, embeddings, and image generation, through Azure OpenAI or other connections. | <span class="docs-need docs-need--req">A chat model</span> | [AI models settings]({{ '/admin/ai-models/' | relative_url }}) |
| Azure AI Search | Indexes for personal, group, and public workspaces. | <span class="docs-need docs-need--opt">Workspaces</span> | [Knowledge settings]({{ '/admin/knowledge/#search-index' | relative_url }}) |
| Document Intelligence | Extracts text from PDFs and images. | <span class="docs-need docs-need--opt">Workspaces</span> | [Knowledge settings]({{ '/admin/knowledge/#extraction' | relative_url }}) |
| Azure Storage | Keeps source files for enhanced citations, and the files SimpleChat generates. | <span class="docs-need docs-need--opt">Enhanced citations</span> | [Chat settings]({{ '/admin/chat/#enhanced-citations-section' | relative_url }}) |
| Speech and Video Indexer | Transcripts from audio and video files. | <span class="docs-need docs-need--opt">Audio and video</span> | [Knowledge settings]({{ '/admin/knowledge/#audio-video' | relative_url }}) |
| Content Safety | Runs the content checks an admin configures. | <span class="docs-need docs-need--opt">Optional</span> | [Security settings]({{ '/admin/security/#content-safety' | relative_url }}) |
| Redis cache | Shares sessions across more than one app instance. | <span class="docs-need docs-need--opt">Scale-out</span> | [Scale settings]({{ '/admin/scale/#redis-caching' | relative_url }}) |
| Key Vault | Holds the secrets the app manages. | <span class="docs-need docs-need--opt">Optional</span> | [Security settings]({{ '/admin/security/#secrets' | relative_url }}) |
| Application Insights and Log Analytics | Application logs, traces, and metrics. | <span class="docs-need docs-need--opt">Optional</span> | [Operations settings]({{ '/admin/operations/#logging' | relative_url }}) |
| Container registry | Holds the app's container image. | <span class="docs-need docs-need--req">Container deployments</span> | [Deploy and operate]({{ '/deploy/' | relative_url }}) |
| Azure Front Door | An optional edge and web application firewall in front of the app. | <span class="docs-need docs-need--opt">Optional</span> | [Security settings]({{ '/admin/security/#network' | relative_url }}) |

The Bicep deployment, which the Azure Developer CLI also uses, creates App
Service, Cosmos DB, Azure OpenAI (unless you point it at an existing endpoint),
AI Search, Document Intelligence, Storage, Key Vault, Application Insights, Log
Analytics, and a container registry. It creates Content Safety, Redis, Speech,
and Video Indexer only when you choose them. Front Door is something you add.
[Choose a deployment path]({{ '/start/deployment-options/' | relative_url }})
compares the ways to deploy.

## How a document becomes searchable

Uploading a file starts a pipeline. The document is ready for chat only after
it's indexed.

<div class="docs-pipeline">
    <div class="docs-pipe"><i class="bi bi-upload" aria-hidden="true"></i><b>Upload</b><span>A person adds a file to a workspace.</span></div>
    <div class="docs-pipe"><i class="bi bi-file-earmark-text" aria-hidden="true"></i><b>Extract</b><span>Document Intelligence or a format parser reads the text.</span></div>
    <div class="docs-pipe"><i class="bi bi-scissors" aria-hidden="true"></i><b>Chunk</b><span>The app splits the text into passages.</span></div>
    <div class="docs-pipe"><i class="bi bi-cpu" aria-hidden="true"></i><b>Embed</b><span>The embeddings model turns each passage into a vector.</span></div>
    <div class="docs-pipe"><i class="bi bi-search" aria-hidden="true"></i><b>Index</b><span>Azure AI Search stores the passages for retrieval.</span></div>
</div>

Cosmos DB tracks the document's record and its processing status at each step,
and Storage keeps the original file when enhanced citations are on. Where an
admin set up document screening, it can hold a file before chat uses it.
Accepting an upload and indexing it are separate milestones, so check that a
file is ready before you expect answers to find it. See
[Upload and manage documents]({{ '/guides/upload-and-manage-documents/' | relative_url }})
and the [ingestion walkthrough]({{ '/reference/application-workflows/#add-your-data-workflow' | relative_url }}).

## Boundaries to keep in mind

- **Signing in isn't permission.** Sign-in identifies a person; app roles,
  governance policies, workspace membership, and source access decide what
  they can see and do.
- **Each capability has its own dependencies.** Connecting a model doesn't set
  up extraction, citations, media processing, or external tools.
- **More app instances don't add search or model capacity.** Scale App
  Service, Cosmos DB throughput, Search replicas, and model quota separately.

## Components in more detail

### Application tier

The Python/Flask backend handles conversation and document APIs, configuration,
authentication and authorization, and calls to configured services. The classic
web interface and React V2 expose those capabilities through their respective
controls. Chat, documents, and admin aren't separately deployed services: one
app handles them all.

For supported deployment choices, start with
[Choose a deployment path]({{ '/start/deployment-options/' | relative_url }}).

#### Module layering

The backend's Python modules sit in five bands, lowest first. A module imports
only from its own band or a lower one, and the imports form no cycle.

| Band (highest first) | What it holds | May import |
|---|---|---|
| app | `app.py`, `gunicorn.conf.py` | every band |
| routes | the `route_*` modules | routes, services, platform, base |
| services | documents, groups, search, agents, workflows, orchestration | services, platform, base |
| platform | `config`, settings, authentication, Key Vault, MCP server configuration | platform, base |
| base | contracts, policies, telemetry and pure helpers that never reach `config` | base |

Since version
1.0.214 a functional test reads every import from the source, including imports
inside functions, and fails a pull request whose imports point upward or close a
cycle. The imports that break the rule today are on an allow-list that may only
shrink. See the [import layering guard](https://github.com/microsoft/simplechat/blob/main/docs/explanation/features/IMPORT_LAYERING_GUARD.md).

### Data layer

| Component | Responsibility | Important boundary |
| --- | --- | --- |
| Azure Cosmos DB | Conversations, document records and processing status, users, groups, settings, and other application records. | A document record is not the searchable content or the original file. |
| Azure AI Search | Chunk text, vectors, and retrieval metadata in personal, group, and public workspace indexes. | Query scope and current source authorization still constrain retrieval. |
| Azure Storage | Source/preview files for Enhanced Citations and storage-backed outputs where configured. | Blob storage access, application access, and retention need their own configuration. |

Classification and tags describe or filter documents; they do not grant access.
Workspace permissions and authorized sharing remain the access controls.
See [Workspaces settings]({{ '/admin/workspaces/' | relative_url }}) and
[Knowledge settings]({{ '/admin/knowledge/' | relative_url }}).

### AI services

Chat, embeddings, and image generation use configured connections and compatible
models, with separate task defaults. Available models depend on the provider,
cloud, deployment, permissions, and published capabilities; this architecture
does not prescribe a fixed model generation or embedding model.

Document Intelligence processes PDF/image extraction paths. Enhanced extraction
can use Content Understanding where configured and available; other file types
have their own parsers. Speech and Video Indexer support enabled media paths.
Content Safety is a separate, configurable check rather than a universal
pre-processing step for every operation.

Use [AI Models settings]({{ '/admin/ai-models/' | relative_url }}) for
connections and [Knowledge settings]({{ '/admin/knowledge/' | relative_url }})
for extraction, search, and media dependencies.

## Data flow and processing

Keep the core data stores distinct from services that receive content during
processing. A request can send relevant text to a configured model, an extraction
service, or an approved integration without moving the whole application into
that service.

Before enabling an outbound path, review its destination, authentication,
permitted content, network reachability, and retained results:

- **Models and processing:** selected endpoints or gateways receive the content
  needed for the requested operation.
- **Web research:** Web Search, URL Access, and Deep Research introduce paths
  outside workspace retrieval and have separate consent or destination policy.
- **Microsoft 365, APIs, and MCP:** the connection's credentials, tool permissions,
  and applicable approvals determine what it can read or change.

Neither the application's region nor your subscription boundary means every
optional destination is in the same tenant, cloud, or geography.

## Security architecture

The application brings identity, knowledge, and configured AI services
together. It does not replace source permissions or the review of external
connections.

### Authentication & authorization

Microsoft Entra ID supplies application sign-in. App roles govern application
access and can narrow specific capabilities or administrative reports when
their requirements are enabled. Managed identity can authenticate supported
service connections; it does not replace the signed-in user's authorization.

Personal workspaces, group membership and roles, and public-workspace publishing
serve different audiences. **Public workspaces are visible to signed-in app
users, not anonymous visitors.** Management rights remain separate from
visibility.

[Workspace scope lock]({{ '/guides/lock-workspace-scope/' | relative_url }})
keeps workspace retrieval tied to the selected scope. It does not make stored
documents immutable or constrain every web or integration tool.
See [Security settings]({{ '/admin/security/' | relative_url }}) and
[Governance settings]({{ '/admin/governance/' | relative_url }}) for the
independent access and capability controls.

### Network security

Private endpoints, App Service VNet integration, private DNS, and routing can
provide a configured private path to supported services. They are not a default
assurance attached to every deployment or optional connection.

Plan inbound access, app-to-service access, and deployment-runner connectivity
separately. Validate name resolution and actual service calls before disabling
public paths. The [enterprise networking guide]({{ '/guides/enterprise-networking/' | relative_url }})
retains the detailed cloud-specific diagrams, subnet tables, and procedures.

### Encryption and secrets

Azure data-service encryption at rest and TLS-protected transport address
different parts of the data path. Verify the actual service and key
configuration, endpoint scheme, certificate trust, and any gateway between
components. An explicitly permitted plaintext Custom endpoint is not an
encrypted transport path.

Use [managed identity]({{ '/guides/use-managed-identity/' | relative_url }})
where supported and [Key Vault settings]({{ '/admin/security/#keyvault-section' | relative_url }})
for supported application-managed secrets. These choices do not certify the
whole deployment or remove the need to review access to stored outputs.

### Configured content checks

Azure model filtering, application Content Safety, and Content Screening are
distinct controls. Administrators select checkpoints, rules, reply-display
behavior, and what happens when a chat check cannot finish. Streaming before a
check completes can expose text that is subsequently removed.

Use [Security settings]({{ '/admin/security/#content-safety-section' | relative_url }})
and the [content-check walkthrough]({{ '/reference/application-workflows/#content-safety-workflow' | relative_url }})
to understand the configured coverage, document holds, and review paths.

### Optional Azure platform protection

Defender for Cloud is an **optional Azure platform control**, not a
SimpleChat feature that turns on with deployment. Operators
must choose applicable plans, verify supported resource coverage, and route
findings to an accountable response process. Its presence in this reference is
not proof that protection is enabled or that the environment has no risks.

## Scalability architecture

### Horizontal scaling

Configure shared Redis session storage before running multiple App Service
instances, then verify authentication and background-work coordination under
scale-out. Do not assume that all transient processing state is shared merely
because persistent records are in Cosmos DB.

App Service capacity, Cosmos DB RU/s, Search replicas and partitions, and AI
service quotas are separate bottlenecks. The
[scaling guide]({{ '/guides/scale-simplechat-on-azure/' | relative_url }}) explains
how to identify and expand the constrained component.

### Performance

Measure request latency, indexing backlog, throttling, and resource utilization
before changing sizes. Workspace search-result caching uses the Cosmos DB
`search_cache` container, not Redis; cached results still undergo access and
availability checks. See [Search result cache]({{ '/admin/knowledge/#search-result-cache' | relative_url }}).

Use [Scale settings]({{ '/admin/scale/' | relative_url }}) for the application's
coordination and caching controls rather than assuming a fixed capacity or
autoscale threshold from this overview.

## Integration architecture

### External services

Agents and actions can call approved tools, while saved workflows make supported
tasks repeatable. Model connections, File Sync sources, Microsoft 365 actions,
OpenAPI endpoints, and MCP servers each add their own identity and data-sharing
considerations. Enabling one does not authorize every destination.

Review [Governance settings]({{ '/admin/governance/' | relative_url }}) before
publishing integrations, then use the [agent and action guides]({{ '/guides/#agents-and-actions' | relative_url }})
or [workflow guides]({{ '/guides/#automation' | relative_url }}).

### Monitoring and observability

Configured application logging, Application Insights, and Azure Monitor help
operators correlate failures, latency, usage, and capacity. Diagnostic content,
retention, alerts, and SIEM routing are configuration decisions, not automatic
guarantees of complete auditing.

Use [Operations settings]({{ '/admin/operations/' | relative_url }}) and
[Operate SimpleChat day to day]({{ '/guides/admin-operate-simplechat/' | relative_url }}).

## Deployment architectures

Choose a supported [deployment path]({{ '/start/deployment-options/' | relative_url }})
and verify its actual resource, region, identity, and network configuration.
Service availability and optional endpoint locations can differ from the
application's hosting region. SimpleChat doesn't set up an automatically
replicated multi-region deployment or failover process.

Treat retention, archiving, backup, restore, and migration as separate lifecycle
decisions. Archiving is not legal hold, and a backup is not a tested recovery.
Use [Backup and Recovery]({{ '/admin/backup-recovery/' | relative_url }}) to plan
and rehearse recovery, including dependencies and access after restore.

## Design patterns and best practices

### Data consistency

An accepted upload, completed extraction, usable search index, and delivered
answer are different milestones. Follow processing status and source coverage
instead of interpreting an intermediate success as a completed operation.

### Source and result lifecycles

Saved analyses and workflow results describe a past run. Reading or discussing
them does not re-fetch the original sources. In particular,
[saved Analyze results]({{ '/guides/analyze-results/' | relative_url }}) take
access from their conversation and can remain readable after an original source
changes or is removed. Review retained outputs as well as live sources when
planning sharing and lifecycle policy.

## Technology choices

Flask coordinates the application APIs and service calls; Cosmos DB retains
application records; AI Search supplies hybrid retrieval; configured model
connections perform generation and embeddings. These responsibilities explain
where to investigate a problem without implying that one service's guarantees
apply to the whole system.

For capability-specific dependencies, use the
[features reference]({{ '/reference/features/' | relative_url }}) and
[feature guidance]({{ '/explanation/feature_guidance/' | relative_url }}).
