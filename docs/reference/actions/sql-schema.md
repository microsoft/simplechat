---
layout: page
title: "SQL Schema"
description: "Full guide for the SQL Schema SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: sql-schema -->

{% include media.html src="reference/actions-sql-schema-configuration.png" alt="SQL Schema action configuration UI." title="SQL Schema configuration" capture="Capture the SQL Database Configuration panel with Schema Plugin selected. Redact connection strings and credentials." %}

## What it does

SQL Schema inspects a configured relational database and returns database schema, table lists, table details, and foreign-key relationships. It is the discovery companion for SQL Query.

## When to use it

- **Choose it when** an agent must learn a database's structure before it writes queries.
- **Choose something else when** you want rows of data: use SQL Database, which now includes schema discovery.

Use SQL Schema when an agent must understand table names, column names, types, and relationships before creating SQL. It is safer than pasting schema into prompts and reduces invalid queries. Do not use it to retrieve business rows; use SQL Query for data retrieval. The create-action UI hides the separate `sql_schema` type, but the combined SQL configuration panel includes **Schema Plugin**.

## Example request

> What tables hold customer orders, and how do they join to the customers table?

## What an admin sets up

- Created through the SQL Database setup by choosing the schema option; it isn't offered as a separate type.
- An account that can read the database's metadata.

## Where it's used

- **Agents** that already have it attached, in chat and in workflows that run those agents.

## Before you start

- A supported SQL database reachable by the app.
- Credentials with permission to inspect metadata for the relevant schema.
- A decision about **Include System Tables**; the recommended default is **No**.
- Agents/actions enabled with [`enable_semantic_kernel`]({{ '/admin/agents-actions/' | relative_url }}).


## Configure the action

`sql_schema` is hidden from new-action creation because the SQL Database action now includes schema discovery for agents that need table context. Existing SQL Schema actions continue to load and can be edited for compatibility, but new actions should use [SQL Database]({{ '/reference/actions/sql-query/' | relative_url }}).

For existing actions:

1. Open the existing SQL Schema action.
2. Choose **Database Type** and **Connection Method**.
3. Fill **Connection String** or individual **Server**, **Database**, **Port**, and **ODBC Driver** fields.
4. Choose **Authentication Type** and provide credentials or a **Reusable Identity**.
5. Keep **Include System Tables** set to **No (Recommended)** unless system metadata is required.
6. Use **Table Filter** to narrow discovery, for example `user_*` or `*_log`.
7. Use the connection check in **Authentication** before saving.

The Modern interface editor no longer offers ad hoc custom fields; preserved legacy values remain available in **Advanced → JSON**.

### Managed identity compatibility

Since **0.261.372**, SQL Schema uses the same managed identity normalization and
client-ID selector as SQL Database. A blank selector uses the system-assigned
identity; an explicit user-assigned client ID selects that identity on Azure
App Service. This applies both to existing schema actions and to the automatic
schema companion of a SQL Database action.

Inactive SQL password fields cannot override managed identity. Complete
connection strings keep their own authentication settings. See
[SQL Database managed identity selection]({{ '/reference/actions/sql-query/' | relative_url }}#managed-identity-selection)
for reusable identity and inline configuration, identifier requirements, and
the separate database-access prerequisites.

## Example prompts

- "What tables are available for order history, and how are they related?"
- "Describe the schema for dbo.Customer and dbo.Invoice."
- "Find likely join paths between tickets and accounts before writing a query."

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Connection fails before metadata discovery | The app cannot establish the configured database connection. | Use the shared [SQL connection failure categories]({{ '/reference/actions/sql-query/' | relative_url }}#connection-failure-categories) and have an administrator inspect the correlated server diagnostic. |
| Schema output includes too much noise | System tables or broad schemas are included. | Turn off **Include System Tables** and add a **Table Filter**. |
| The agent cannot see relationships | Metadata permissions are missing or relationships are not defined as foreign keys. | Grant metadata visibility or document the relationship in agent instructions. |
| The action type is not visible as a separate card | `sql_schema` is hidden from the create-action UI. | Use SQL Database for new actions; existing records still open for compatibility. |

Since **0.261.351**, SQL Schema uses the same credential-safe connection diagnostics as SQL Database. A connection failure in `get_database_schema` includes an application-owned `error_code`; the table-list, table-detail, and relationship methods raise the same safe connection exception. This does not change metadata permissions or the handling of errors after a connection succeeds.

Since **0.261.356**, connection-check failures also show a diagnostic reference
in the Modern interface. An administrator can correlate it with the server's effective connection
context and failure stage using the
[SQL logging runbook]({{ '/reference/logging-tags/' | relative_url }}#connection-context-and-diagnostic-references).
SQL Schema runtime connection creation records the same safe context server-side.
Login rejection alone does not establish a missing principal or grant, and an
operator's successful login does not verify the application's managed identity.

## Related

- [SQL Query](../sql-query/)
- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
