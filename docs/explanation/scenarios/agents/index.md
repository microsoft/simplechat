---
layout: page
title: "Agent scenarios"
description: "Sample databases, agent instructions, and demo questions for trying agents with database and API actions before you connect your own data."
section: "Explanation"
---

Each scenario below is a set of sample material you can load to try an agent
that answers questions from a database, and sometimes a public API, without
using your own data. The files are in the SimpleChat repository on GitHub.

To build the agent, follow [Ask questions about a database in plain words]({{ '/scenarios/database-questions/' | relative_url }}):
create the database from the scenario's SQL, add a **SQL Database** action for
it, then create an agent with the scenario's instructions and try its demo
questions.

## Scenarios with instructions and demo questions

These are the quickest to try: they include the agent's instructions and a list
of questions to ask it.

| Scenario | What the agent answers | Files |
| --- | --- | --- |
| Enterprise software asset management | What was bought, how many licenses are in use or free, and whether a new request can be met from what you own. | [Schema and data, instructions, demo questions](https://github.com/microsoft/simplechat/tree/main/docs/explanation/scenarios/agents/Enterprise%20Software%20Asset%20Management) |
| Revenue variance analysis | Why an agency's revenue came in above or below forecast, using a SQL database and a public Treasury API through an OpenAPI action. | [Schema and data, instructions, API specification, demo questions](https://github.com/microsoft/simplechat/tree/main/docs/explanation/scenarios/agents/Revenue%20Variance%20Analysis) |

## More sample databases

These include the tables and sample rows. Write the agent's instructions
yourself, using the scenario's description of its tables.

| Scenario | What the data covers | Files |
| --- | --- | --- |
| Fraud analysis | A company's ledgers and statements with planted fictitious revenue, as Markdown and PDF, and which ledger to load into a table. | [Ledgers, statements, and setup](https://github.com/microsoft/simplechat/tree/main/docs/explanation/scenarios/agents/Fraud%20Analysis) |
| Financial mismanagement investigations | Departments, transactions, investigations, and findings, for tracing where money went. | [Schema and data](https://github.com/microsoft/simplechat/tree/main/docs/explanation/scenarios/agents/Financial%20Mismanagement%20Investigations) |
| Bridge health monitoring | A bridge registry with sensors, readings, alerts, and maintenance. | [Schema and data](https://github.com/microsoft/simplechat/tree/main/docs/explanation/scenarios/agents/Bridge%20Health%20Monitoring) |
| Situational awareness reporting | Stations, sensor feeds, pilot reports, hazards, and maintenance, for questions like "what hazards are active now?" | [Schema and data](https://github.com/microsoft/simplechat/tree/main/docs/explanation/scenarios/agents/Situational%20Awareness%20Reporting) |
| Nanomaterials and smart materials | Materials, their properties, and the experiments and measurements behind them. | [Schema and data](https://github.com/microsoft/simplechat/tree/main/docs/explanation/scenarios/agents/Nanomaterials%20and%20Smart%20Materials) |

## Web page actions

[Semantic Kernel questions](https://github.com/microsoft/simplechat/tree/main/docs/explanation/scenarios/agents/Semantic%20Kernel%20Agents)
has sample requests for an agent that reads web pages and PDFs through the HTTP
action.

## Related

- [Build an assistant for one job]({{ '/scenarios/assistant-for-one-job/' | relative_url }})
- [Actions reference]({{ '/reference/actions/' | relative_url }})
- [Workspace scenarios]({{ '/explanation/scenarios/workspaces/' | relative_url }})
