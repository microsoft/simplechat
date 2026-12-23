---
layout: page
title: "SQL Database"
description: "Full guide for the SQL Database SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: sql-query -->

{% include media.html src="reference/actions-sql-query-configuration.png" alt="SQL Query action configuration UI." title="SQL Query configuration" capture="Capture the SQL Database Configuration panel with Query Plugin selected. Redact connection strings and credentials." %}

## What it does

SQL Database executes SQL against configured SQL Server, Azure SQL, PostgreSQL, MySQL, or SQLite databases. It can validate a query, run row-returning queries, run scalar queries, and answer database questions with supplied SQL. **Max Rows** and **Timeout (seconds)** limit result size and execution time.

## When to use it

- **Choose it when** an answer depends on exact relational data: joins, filters, counts, or the current value of a row.
- **Choose something else when** the data is in Snowflake or Databricks, which have their own actions, or in a spreadsheet.

Use SQL Database when the answer depends on exact relational data: joins, filters, counts, current rows, or scalar values. Schema discovery is included automatically for agents that need table context before writing SQL. Do not use it for Snowflake or Databricks warehouses; those have dedicated actions. Do not use it for spreadsheets; use Tabular Processing. Keep **Read Only Mode** set to **Yes (Recommended)** unless writes have been separately reviewed.

## Example request

> How many open support tickets does each customer tier have right now?

## What an admin sets up

- A database the app can reach over the network, and an account with read access. Keep **Read Only Mode** on.
- Sign-in with a username and password, the app's managed identity, a service principal, or a connection string.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.

## Before you start

- A reachable SQL Server, Azure SQL, PostgreSQL, MySQL, or SQLite database.
- A connection string or individual **Server**, **Database**, optional **Port**, and SQL Server **ODBC Driver** values.
- Credentials through **Username & Password**, **Integrated Authentication**, **Managed Identity (Azure)**, **Service Principal (Azure)**, **Connection String Only**, or a compatible **Reusable Identity**.
- Agents/actions enabled with [`enable_semantic_kernel`]({{ '/admin/agents-actions/' | relative_url }}).

## Configure the action

1. Choose **SQL Database**. Existing manifests still use the `sql_query` type internally, and the combined SQL panel selects **Query Plugin** for row-returning queries.
2. Choose **Database Type**: **SQL Server**, **Azure SQL**, **PostgreSQL**, **MySQL**, or **SQLite**.
3. Choose **Connection Method**: **Connection String** or **Individual Parameters**.
4. Fill **Connection String**, or fill **Server**, **Database**, optional **Port**, and **ODBC Driver** when shown.
5. Choose **Authentication Type** and fill the shown credential fields, or choose **Reusable Identity** when available.
6. Under **Query Plugin Settings**, leave **Read Only Mode** at **Yes (Recommended)** unless writes are approved.
7. Set **Max Rows** and **Timeout (seconds)**.
8. Use the connection check in **Authentication**, then save.

### Managed identity selection

Since **0.261.372**, parameter-based SQL Server and Azure SQL connections use
the same managed identity selection for connection checks, queries, and their
schema-discovery companion.

For a reusable identity, `credentials.auth_type` must be `managed_identity`.
Leave `credentials.managed_identity_client_id` blank for the host's
system-assigned identity, or configure the attached user-assigned identity's
**application/client ID** through the existing identity API. The Modern interface identity
editor preserves an existing API-configured client ID but does not expose a new
field for it.

Inline SQL actions use `auth.type` of `identity` and `auth.identity` of
`managed_identity`. An optional
`additionalFields.managed_identity_client_id` selects a user-assigned identity
on Azure App Service; leave it blank for system-assigned identity. Do not use
the reusable identity record ID or the identity's principal/object ID in that
client-ID field.

Inactive SQL username/password fields cannot override an explicit managed
identity selection. A complete connection string remains authoritative and
must contain its own intended authentication settings. A malformed nonblank
client-ID selector fails before connecting rather than silently selecting the
system-assigned identity.

The host identity must already exist and have database access. SimpleChat does
not create SQL users or grant permissions. For raw `CREATE USER ... WITH SID`
setup, applications and managed identities use the application/client ID;
`FROM EXTERNAL PROVIDER WITH OBJECT_ID` uses the object ID for directory
resolution instead. These identifiers are not interchangeable. See the
[Microsoft CREATE USER reference](https://learn.microsoft.com/en-us/sql/t-sql/statements/create-user-transact-sql)
and [ODBC managed identity guidance](https://learn.microsoft.com/en-us/sql/connect/odbc/using-azure-active-directory).

## Example prompts

- "How many open support tickets were created last week by product area?"
- "List the top 20 customers by renewal risk score and include account owner."
- "Validate this query before running it: SELECT COUNT(*) FROM dbo.Events."

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Connection test fails | The app could not complete the database connection check. The message alone may not identify the cause. | Use the failure categories below and ask an administrator to inspect the correlated SQL connection event. |
| The agent writes invalid SQL | It does not know the schema. | Pair the agent with SQL Schema or provide table and column names in instructions. |
| Results are truncated | **Max Rows** is lower than the result size. | Ask for a grouped or filtered result, or raise **Max Rows** within governance limits. |

### Connection failure categories

Since **0.261.351**, connection testing and SQL action runtime share safe error messages. The API and supported plugin result objects include an application-owned `error_code` for connection failures; provider details remain in server telemetry.

| Error code | Meaning and next step |
| --- | --- |
| `sql_driver_unavailable` | A driver import or driver-manager lookup failed. Ask the administrator to check the deployed database driver and its dependencies. |
| `sql_connection_timeout` | A timeout was reported. Check database availability and the app's network path; this does not establish a particular firewall problem. |
| `sql_authentication_failed` | Structured provider evidence reports authentication rejection. Verify the selected authentication configuration and database access for that identity. |
| `sql_configuration_rejected` | The parameter-based managed identity client-ID selector is not a valid, non-zero GUID. Correct the selector or leave it blank intentionally for system-assigned identity. |
| `sql_connection_failed` | The available evidence does not support a more specific category. Inspect the server diagnostic before changing authentication, TLS, or permissions. |

Administrators can find `[SQL_CONNECTION]` warnings with validated SQLSTATE and native error numbers when the provider supplies them. See [SQL connection logging]({{ '/reference/logging-tags/' | relative_url }}#sql-connection-diagnostics). A successful login using an operator's own account does not verify the App Service identity, its network path, or its selected authentication mode.

Since **0.261.356**, the connection-check failure includes a **diagnostic
reference**, shown in the Modern interface beneath the safe error. Give that reference to an
administrator rather than copying a connection string or credential into a
support message. The matching server event distinguishes identity/configuration
resolution, driver loading, connection, and the test query. It also records
safe driver/authentication categories and environment-presence booleans, not
provider messages or secrets. These diagnostics do not change authentication,
permissions, or the existing bounded missing-driver fallback.

## Modern interface naming and schema discovery

The Modern interface action picker labels this action **SQL Database** so owners can distinguish it from warehouse-specific actions. The stored type remains `sql_query` for compatibility. Schema discovery is included automatically for agents that need table context, so the separate `sql_schema` creation card is hidden while existing `sql_schema` actions remain editable.

Connection testing appears in **Authentication**, after credentials. The Modern interface editor no longer offers ad hoc custom fields; preserved legacy values remain available in **Advanced → JSON**.

## Related

- [SQL Schema](../sql-schema/)
- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
