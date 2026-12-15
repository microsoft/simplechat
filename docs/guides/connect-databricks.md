---
layout: page
title: "Connect Databricks"
description: "Give SimpleChat's managed identity access to an Azure Databricks SQL warehouse and ask questions about Databricks data in chat."
section: "Guides"
audience: user
version: "1.0.241"
---

## What this does

This guide connects SimpleChat to an Azure Databricks SQL warehouse. SimpleChat signs in with its own managed identity, so there is no token to create, store or renew. The steps use the `samples` catalog so you can check the answer, then show how to use your own data.

## Why you would use this

Use it when people need answers from Databricks tables without opening a notebook or writing SQL. Access stays in Databricks: SimpleChat can read only what you give its service principal.

## Before you start

- An Azure subscription where you can create resources.
- The workspace admin role in Databricks. Whoever creates the workspace can set this up.
- SimpleChat running in Azure with its managed identity turned on. See [Use managed identity]({{ '/guides/use-managed-identity/' | relative_url }}).
- The managed identity's **application (client) ID**. An Azure administrator can look it up by the App Service name:

  ```powershell
  az ad sp list --display-name "YOUR-APP-SERVICE-NAME" --query "[].{name:displayName, clientId:appId}" --output table
  ```

  This is not the **Object (principal) ID** shown on the App Service's **Identity** page. If SimpleChat runs as a user-assigned identity, copy the **Client ID** from that identity's overview page instead.
- Permission to create identities and actions in SimpleChat. If **My Workspace** doesn't show **Identities** or **Actions**, ask an administrator to check [Agents settings]({{ '/admin/agents-actions/' | relative_url }}).

## Step 1: Create and open the workspace

Skip to step 2 if you already have a workspace on the Premium tier.

1. In the [Azure portal](https://portal.azure.com), create an **Azure Databricks** resource.
2. Set **Pricing Tier** to **Premium**. The access settings in step 2 need it.
3. When the workspace is ready, open the resource and select **Launch Workspace**. Sign in with Microsoft Entra ID.

If your organization is new to Databricks, this first sign-in takes you through account setup. Finish it before you go on, because SimpleChat can't reach the workspace until then.

Microsoft's steps: [Create a workspace](https://learn.microsoft.com/en-us/azure/databricks/admin/workspace/create-workspace).

## Step 2: Add SimpleChat as a service principal

Databricks treats a managed identity as a service principal.

1. In the Databricks workspace, select your username in the top bar, then **Settings**.
2. Open the **Identity and access** tab.
3. Next to **Service principals**, select **Manage**.
4. Select **Add service principal**, then **Add new**.
5. Choose **Microsoft Entra ID managed** and paste the managed identity's application (client) ID.
6. Enter a name people will recognize, such as `SimpleChat`, and select **Add**.
7. Open the service principal from the list and turn on the **Databricks SQL access** entitlement.

Microsoft's steps: [Manage service principals](https://learn.microsoft.com/en-us/azure/databricks/admin/users-groups/manage-service-principals), [Manage entitlements](https://learn.microsoft.com/en-us/azure/databricks/security/auth/entitlements) and [Azure managed identities](https://learn.microsoft.com/en-us/azure/databricks/dev-tools/auth/azure-mi-auth).

## Step 3: Create a SQL warehouse

1. In the sidebar, select **SQL Warehouses**, then **Create SQL warehouse**.
2. Enter a name.
3. Choose the size and stop time. For light use, a **2X-Small** serverless warehouse that stops after 10 idle minutes is enough.
4. Select **Create**.

Microsoft's steps: [Create a SQL warehouse](https://learn.microsoft.com/en-us/azure/databricks/compute/sql-warehouse/create).

## Step 4: Let SimpleChat use the warehouse

1. In the **SQL Warehouses** list, open the three-dot menu on the warehouse's row and select **Permissions**.
2. Add the service principal from step 2 and give it **Can use**.

**Can use** lets SimpleChat start the warehouse and run queries, but not change it. Microsoft lists each level in [Access control lists](https://learn.microsoft.com/en-us/azure/databricks/security/auth/access-control/).

## Step 5: Copy the connection details

1. Select the warehouse's name, then the **Connection details** tab.
2. Find **HTTP path**. The warehouse ID is the part after `/sql/1.0/warehouses/`. Copy it.
3. Copy the workspace URL from your browser's address, up to and including `.azuredatabricks.net`. It looks like `https://adb-1234567890123456.7.azuredatabricks.net`.

Microsoft's steps: [Get connection details](https://learn.microsoft.com/en-us/azure/databricks/integrations/compute-details) and [Workspace URLs](https://learn.microsoft.com/en-us/azure/databricks/workspace/workspace-details).

## Step 6: Make the identity and the action

1. In SimpleChat, go to **My Workspace > Identities** and select **New identity**.
2. Enter a name, check **Actions**, set **Authentication method** to **Managed identity**, and select **Create identity**. There is no secret to enter.
3. Go to **My Workspace > Actions** and select **New action**.
4. Set **Action type** to **Databricks**, then enter an action name and a description. Say what data it holds, because SimpleChat uses the description to decide when to use the action.
5. Under **Configuration**, fill in:

   | Setting | Value |
   | --- | --- |
   | Databricks workspace URL | The address from step 5, with nothing after `.azuredatabricks.net` |
   | Databricks cloud | **Azure Commercial** |
   | SQL Warehouse ID | The ID from step 5 |
   | Default catalog | `samples` |
   | Default schema | `nyctaxi` |

6. Under **Authentication**, choose your new identity in **Reusable identity**.
7. Select **Test connection** and wait for the message that it connected. A stopped warehouse needs time to start.
8. Select **Save action**. Saving doesn't run the test.

{% include media.html src="guides/connect-databricks-step-6-settings.png" alt="The action editor with the Databricks type selected, a name and description, and samples and nyctaxi as the default catalog and schema." title="Databricks action settings" caption="The workspace URL and warehouse ID are covered." width="1156" height="1012" %}

{% include media.html src="guides/connect-databricks-step-6-sign-in.png" alt="The Authentication section with a managed identity chosen under Reusable identity and the Test connection button below it." title="Choose the managed identity and test the connection" caption="Identity details are covered." width="925" height="430" %}

## Step 7: Ask a question

1. Open a chat and turn on **Orchestrate**, or chat with an agent that [has this action attached]({{ '/guides/create-an-agent-with-actions/' | relative_url }}).
2. Name Databricks in your question:

   > Using the taxi trip samples in Databricks, what hour of the day has the most pickups, and what's the average fare for that hour?

3. Check the answer. It should be 6 PM, with 1,455 pickups and an average fare of $11.77.

{% include media.html src="guides/connect-databricks-step-7.png" alt="A chat answer giving 6 to 7 PM as the peak pickup hour, with 1,455 pickups and an average fare of $11.77." title="The answer in chat" width="1352" height="148" %}

## Use your own data

**Can use** covers the warehouse, not the tables. Give the service principal read access to your own data, with its application ID in backticks:

```sql
GRANT USE CATALOG ON CATALOG my_catalog TO `APPLICATION-ID`;
GRANT USE SCHEMA ON SCHEMA my_catalog.my_schema TO `APPLICATION-ID`;
GRANT SELECT ON SCHEMA my_catalog.my_schema TO `APPLICATION-ID`;
```

Then change **Default catalog**, **Default schema** and the description in the action, and test the connection again.

## If something doesn't connect

| If you see | Check |
| --- | --- |
| The sign-in is rejected | The service principal was added with the application (client) ID, not the object ID, and has **Databricks SQL access**. |
| The warehouse is refused or not found | The service principal has **Can use** on this warehouse, and the ID is only the last part of the HTTP path. |
| The workspace can't be reached | The URL stops at `.azuredatabricks.net`, and the first sign-in in step 1 is finished. |
| A table can't be read | The service principal has read access to that catalog and schema. |

## Related

- [Databricks action reference]({{ '/reference/actions/databricks/' | relative_url }})
- [Connect Snowflake]({{ '/guides/connect-snowflake/' | relative_url }})
- [Create an action]({{ '/guides/create-an-action/' | relative_url }})
- [Use managed identity]({{ '/guides/use-managed-identity/' | relative_url }})
