---
layout: page
title: "Snowflake"
description: "Full guide for the Snowflake SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: snowflake -->

{% include media.html src="reference/actions-snowflake-configuration.png" alt="Snowflake action configuration UI." title="Snowflake configuration" capture="Capture Account and Warehouse, Authentication, Execution Limits, and Test Connection. Redact secrets." %}

## What it does

Snowflake connects to one Snowflake account and warehouse for read-only data retrieval. It can run SQL and discover databases, schemas, tables, and table details.

## When to use it

- **Choose it when** analytics data lives in Snowflake and people need governed access to it through an agent.
- **Choose something else when** the data is in Databricks or a SQL database.

Use Snowflake when analytics data is stored in Snowflake and users need governed natural-language access through an agent. Do not use it for Databricks SQL Warehouses or traditional SQL Server/PostgreSQL/MySQL targets; use those dedicated actions.

## Example request

> What was our monthly active customer count for each of the last six months?

## What an admin sets up

- The Snowflake account identifier and warehouse, with an optional default database, schema, and role.
- A password, key-pair, or OAuth token for an account with read access.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.

## Before you start

- Snowflake **Account Identifier** without the `snowflakecomputing.com` suffix.
- **Warehouse** and optional default database, schema, role, and user.
- Password, key-pair private key, OAuth token, or compatible reusable identity.
- Agents/actions enabled with [`enable_semantic_kernel`]({{ '/admin/agents-actions/' | relative_url }}).

## Configure the action

1. Choose **Snowflake**.
2. Fill **Account Identifier** and **Warehouse**.
3. Optionally set **Default Database**, **Default Schema**, **Role**, and **Snowflake User**.
4. Choose **Authentication Method**: **Password**, **Key Pair**, or **OAuth Token**.
5. Fill **Password**, **Private Key** and optional **Private Key Passphrase**, or **OAuth Token**.
6. Set **Max Rows**, **Query Timeout (seconds)**, and **Login Timeout (seconds)**.
7. Use **Test Connection**.

## Example prompts

- "Which regions had the highest subscription growth last month?"
- "List schemas in the ANALYTICS database and describe CUSTOMER_HEALTH."
- "Query the top 50 accounts with declining usage over the last 30 days."

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| **Test Connection** says to correct settings first | A named setting is missing or not valid, so nothing connected. | Correct each named setting. `endpoint` must be `snowflake://query`; the account goes in **Account Identifier**. |
| Login fails | Account identifier, user, role, or credential is wrong. | Verify account identifier format and selected auth method. |
| Queries run in the wrong namespace | Default database/schema are blank or incorrect. | Set **Default Database** and **Default Schema**, or use fully qualified names. |
| Warehouse errors occur | The configured role cannot use the warehouse. | Grant warehouse usage to the role used by the action. |

## Related

- [Databricks](../databricks/)
- [SQL Query](../sql-query/)
- [Actions reference index]({{ '/reference/actions/' | relative_url }})

