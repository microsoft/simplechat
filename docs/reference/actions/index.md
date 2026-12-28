---
layout: page
title: "Actions catalog"
description: "Every action SimpleChat offers, grouped by what people use it for, with what each does and when to choose it."
section: "Reference"
audience: user
---

Actions are the tools an agent can call: a database query, a mailbox, an API, a
chart. An agent uses only the actions attached to it, and each action runs with
the access its setup allows, often the access of the person asking. Orchestrate,
actions, and workflows are off by default, so each organization's admins manage
their own rollout.

Every action page has the same parts: what it does, when to use it and when to
choose something else, an example request, what an admin sets up, and where
it's used.

There are three kinds of actions:

- **Configured actions** are created from an action type, at global scope by
  admins or in personal and group workspaces where admins allow it, then
  attached to agents. See [Create an action]({{ '/guides/create-an-action/' | relative_url }}).
- **Built-in actions** load for every local agent unless an admin turns them
  off under [Built-in Actions]({{ '/admin/agents-actions/' | relative_url }}#core-plugin-toggles).
- **Always-available tools** come with the runtime and have no setting.

Types marked **Not offered for new actions** keep existing records working but
can't be chosen for a new action.


## Answer from documents and files {#documents}

Ground answers in the documents, spreadsheets, and memories people already keep in SimpleChat.

| Action | What it does | Choose it when |
| --- | --- | --- |
| [Document Search](./document-search/) | Searches the documents a person can read, retrieves passages, and summarizes documents. | An agent should search workspace documents as one of its own tools, alongside its other actions. |
| [Tabular Processing](./tabular-processing/)<br>*Built in* | Computes over CSV and Excel files with code: lookups, filters, counts, group-bys, and joins between sheets. | A question needs exact numbers from a spreadsheet, such as a count, a total, or the rows that match a rule. |
| [Embedding Model](./embedding-model/)<br>*Not offered for new actions* | Turns text into a vector with the deployment's default embedding model. | A specialist agent needs vectors for similarity work outside ordinary document search. |

## Query business data {#data}

Ask exact questions of databases, warehouses, and analytics tools instead of pasting data into chat.

| Action | What it does | Choose it when |
| --- | --- | --- |
| [SQL Database](./sql-query/) | Runs SQL against SQL Server, Azure SQL, PostgreSQL, MySQL, or SQLite, with row and time limits. | An answer depends on exact relational data: joins, filters, counts, or the current value of a row. |
| [SQL Schema](./sql-schema/)<br>*Not offered for new actions* | Lists a database's tables, columns, and relationships so an agent can write correct SQL. | An agent must learn a database's structure before it writes queries. |
| [Cosmos Query](./cosmos-query/) | Runs read-only queries against one Azure Cosmos DB for NoSQL container. | Reference data or records live in a Cosmos DB container and an agent should look them up. |
| [Databricks](./databricks/) | Runs read-only SQL and browses catalogs, schemas, and tables through a Databricks SQL warehouse. | Governed analytics data lives in Azure Databricks and people should query it through an agent. |
| [Databricks Table](./databricks-table/)<br>*Not offered for new actions* | Keeps older Databricks table actions working. | You maintain an existing Databricks table action. |
| [Snowflake](./snowflake/) | Runs read-only SQL and browses databases, schemas, and tables in one Snowflake account. | Analytics data lives in Snowflake and people need governed access to it through an agent. |
| [Tableau](./tableau/) | Searches Tableau and lists its projects, workbooks, views, and data sources. | People need to find a Tableau workbook or understand what's published without leaving chat. |

## Watch operations and usage {#operations}

Read telemetry, logs, and SimpleChat's own usage numbers.

| Action | What it does | Choose it when |
| --- | --- | --- |
| [Log Analytics](./log-analytics/) | Reads a Log Analytics workspace's tables and runs read-only KQL queries. | You want to investigate operational telemetry, errors, or performance in plain language. |
| [Yamcs](./yamcs/) | Reads telemetry, the mission database, archives, events, packets, alarms, and links from a Yamcs server. | Mission-control staff want to ask about spacecraft or ground-system telemetry in plain language. |
| [Control Center](./control-center/) | Answers questions about SimpleChat usage from the Control Center dashboard's data. | Admins want to ask about sign-ins, active users, uploads, or token use instead of reading charts. |

## Work in Microsoft 365 {#m365}

Read mail, calendars, and files, and prepare messages and invitations, as the person asking.

| Action | What it does | Choose it when |
| --- | --- | --- |
| [Microsoft 365 Calendar](./m365-calendar/) | Reads the person's calendar and prepares meeting invitations, as the person asking. | People want to find meetings, check their schedule, or prepare an invitation in chat. |
| [Microsoft 365 Email](./m365-email/) | Reads and searches the person's mail, marks messages read, and prepares or sends messages. | People want to find a message, summarize a thread, or draft a reply in chat. |
| [Microsoft 365 OneDrive](./m365-onedrive/) | Searches the person's OneDrive and reads file content as evidence, without copying it into a workspace. | A file people keep in OneDrive should ground an answer, and syncing it into a workspace isn't wanted. |
| [Microsoft 365 SharePoint Online](./m365-sharepoint/) | Searches SharePoint document libraries the person can read and uses file content as evidence. | Answers should come from team documents kept in SharePoint Online, read with each person's own access. |
| [Microsoft Graph (legacy)](./msgraph/)<br>*Not offered for new actions* | Keeps existing combined Microsoft Graph actions working. | You maintain an existing combined Microsoft Graph action. |

## Connect other services and APIs {#integration}

Reach a service through its API, an MCP server, a web page, a code repository, or Azure Storage.

| Action | What it does | Choose it when |
| --- | --- | --- |
| [OpenAPI](./openapi/) | Turns an OpenAPI specification into operations an agent can call. | A service has a maintained OpenAPI specification and agents should call several of its operations. |
| [MCP](./mcp/) | Connects to a remote Model Context Protocol server and offers its tools to agents. | A provider already runs an MCP server and agents should use its tools. |
| [Smart HTTP](./smart-http/)<br>*Built in* | Fetches web pages, JSON, and PDFs, extracting text and sizing large content to fit. | A person gives a URL and the agent needs that page's or PDF's content. |
| [Bitbucket](./bitbucket/) | Reads repository files and branch changes from Bitbucket Data Center or Cloud for code review. | Developers want an agent to review a branch's changes or explain code in an allowed repository. |
| [Blob Storage](./blob-storage/) | Lists, reads, and uploads files in one Azure Blob Storage container, optionally under a prefix. | An agent should work with files in one controlled container path. |
| [Queue Storage](./queue-storage/)<br>*Not offered for new actions* | Sends a message to an Azure Queue Storage queue. | You maintain an existing action that hands work to another system through a queue. |
| [RocksDB](./rocksdb/) | Reads keys, and optionally writes them, through a RocksDB HTTP service, with prefix and range scans. | An agent needs low-level key-value lookups behind an approved service. |
| [Microsoft Decision-1](./microsoft-decision/) | Returns a yes or no, a choice from set options, or a score, each with a probability. | A workflow needs a consistent classification, routing, or scoring step with a confidence signal. |

## Show results visually {#visual}

Turn numbers and places into a chart or a map in the answer, measure distances and areas, and find imagery of a place.

| Action | What it does | Choose it when |
| --- | --- | --- |
| [Chart](./chart/) | Draws line, bar, pie, doughnut, scatter, area, bubble, radar, and stacked charts in the answer. | A visual answer is easier to read than prose, such as a trend over time. |
| [Azure Maps OpenLayers](./azure-maps-openlayers/) | Draws a map in chat from places, routes, and areas an agent knows about. | An answer is about locations: sites, a route, or a service area. |
| [Geospatial](./geospatial/) | Computes distances, areas, buffers, and overlaps with the unit and method of every number, and finds and counts the features of an uploaded map file. | An answer states a distance or an area over the ground. |
| [Planetary Computer](./planetary-computer/) | Searches satellite imagery, elevation, land cover, and other Earth-observation data by place and date. | People want to know which imagery exists for a place and time, or to put it on a map. |

## Automate SimpleChat and other agents {#simplechat}

Create conversations, groups, and workflows, or hand a task to a specialist agent.

| Action | What it does | Choose it when |
| --- | --- | --- |
| [SimpleChat](./simplechat/) | Creates groups, conversations, personal workflows, workflow alerts, messages, and Word, PowerPoint, or Markdown documents. | An agent should set things up in SimpleChat for the person, such as a group conversation or a weekly workflow. |
| [Call agent](./agent/) | Lets one agent hand a task to a specialist agent and use its result. | A task needs a specialist with its own instructions, model, knowledge, or tools. |

## Built-in helpers {#builtin}

Small tools agents get from the runtime: time, arithmetic, text, pauses, memory, and questions back to the person.

| Action | What it does | Choose it when |
| --- | --- | --- |
| [Time](./time/)<br>*Built in* | Gives agents today's date, the current time and time zone, and the date a number of days ago. | An answer depends on today's date, such as "what's due this week". |
| [Math](./math/)<br>*Built in* | Adds, subtracts, multiplies, divides, raises to powers, takes square roots, and finds remainders. | An answer needs exact arithmetic instead of the model's estimate. |
| [Text](./text/)<br>*Built in* | Trims and changes the case of text exactly. | An agent's workflow needs a deterministic text change. |
| [Wait](./wait/)<br>*Built in* | Pauses for a set number of seconds. | A workflow or tool chain must space out calls on purpose, such as between polls of a slow service. |
| [Fact Memory](./fact-memory/)<br>*Built in* | Saves, updates, removes, and reads facts and instructions an agent should remember for a person or group. | An agent should remember a preference or background fact across conversations, such as a person's region or report format. |
| [User input](./user-input/)<br>*Always available* | Lets a local agent stop and ask the person for a missing fact, then continue. | An agent can't finish without something only the person knows, such as a budget or a date. |
| [Built-in agent tools](./built-in-agent-tools/)<br>*Always available* | Let an agent decline a request outside its purpose or name the result a requested file is made from, and let an Orchestrate action step ask the person for a missing value. | Always on; you don't attach them. |

## Common action setup steps

1. Select an action type from **Select Type**.
2. Fill **Display Name**, review generated **Name**, and add a useful **Description**. Orchestrate chooses actions by their description, so say what the action is for.
3. Complete the action-specific **Configuration** fields described on each action page.
4. In **Advanced**, optionally add **Metadata (JSON)**, **Additional Fields (JSON)**, or Key Vault expiration reminder metadata when secret tracking is enabled.
5. Review **Action Summary**, use the connection check in **Authentication** where provided, then save the action.

If an action type doesn't appear, check Agents and actions settings, workspace action permissions, and Governance policy.

## Not in this catalog

The app also contains a test action type, `ui_test`, that is hidden from every
action editor and isn't meant for use.

## Related

- [Create an action]({{ '/guides/create-an-action/' | relative_url }})
- [Create an agent with actions]({{ '/guides/create-an-agent-with-actions/' | relative_url }})
- [How Orchestrate works]({{ '/guides/how-orchestrate-works/' | relative_url }})
- [Agents and actions settings]({{ '/admin/agents-actions/' | relative_url }})
