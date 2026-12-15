---
layout: page
title: "Connect Snowflake"
description: "Create a read-only Snowflake user, save its key in SimpleChat, and ask questions about Snowflake data in chat."
section: "Guides"
audience: user
version: "1.0.241"
---

## What this does

This guide connects SimpleChat to Snowflake with a user that can only read. You create a key pair, a Snowflake role and user, a SimpleChat identity that holds the key, and an action that uses it. The steps use Snowflake's sample data so you can check the answer, then show how to point the same setup at your own data.

## Why you would use this

Use it when people need answers from Snowflake tables without writing SQL or opening Snowflake. A separate service user keeps the connection apart from anyone's personal sign-in and limits it to the data you choose.

## Before you start

- A Snowflake account and a user that can use the `ACCOUNTADMIN` role. A [Snowflake trial](https://signup.snowflake.com) works.
- A Windows computer with [Git for Windows](https://git-scm.com/download/win), which includes OpenSSL. On another system, run the same `openssl` commands in your own terminal.
- Permission to create identities and actions in SimpleChat. If **My Workspace** doesn't show **Identities** or **Actions**, ask an administrator to check [Agents settings]({{ '/admin/agents-actions/' | relative_url }}).

## Step 1: Make a key pair

Run these commands in PowerShell.

1. Create the private key:

   ```powershell
   & "C:\Program Files\Git\usr\bin\openssl.exe" genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$HOME\snowflake_key.p8"
   ```

2. Create the matching public key:

   ```powershell
   & "C:\Program Files\Git\usr\bin\openssl.exe" pkey -in "$HOME\snowflake_key.p8" -pubout -out "$HOME\snowflake_key.pub"
   ```

3. Copy the public key as one line, without its first and last lines:

   ```powershell
   ((Get-Content "$HOME\snowflake_key.pub") -notmatch '-----') -join '' | Set-Clipboard
   ```

To protect the private key with a passphrase, add `-aes256` to the first command. OpenSSL asks for the passphrase, and you enter it again in step 4. Snowflake describes both options in [key-pair authentication](https://docs.snowflake.com/en/user-guide/key-pair-auth).

## Step 2: Make a read-only user in Snowflake

1. Sign in to Snowflake and open a new SQL file.
2. Paste these statements, and replace `PASTE_PUBLIC_KEY_HERE` with the public key you copied:

   ```sql
   USE ROLE ACCOUNTADMIN;
   CREATE ROLE SIMPLECHAT_READER;
   GRANT USAGE ON WAREHOUSE COMPUTE_WH TO ROLE SIMPLECHAT_READER;
   GRANT IMPORTED PRIVILEGES ON DATABASE SNOWFLAKE_SAMPLE_DATA TO ROLE SIMPLECHAT_READER;
   CREATE USER SIMPLECHAT_TEST TYPE = SERVICE DEFAULT_ROLE = SIMPLECHAT_READER
     DEFAULT_WAREHOUSE = COMPUTE_WH RSA_PUBLIC_KEY = 'PASTE_PUBLIC_KEY_HERE';
   GRANT ROLE SIMPLECHAT_READER TO USER SIMPLECHAT_TEST;
   ```

3. Run every statement, from top to bottom. The Run button runs only the statement your cursor is on, so click each one in turn and press **Ctrl+Enter**.
4. Check that each statement reports success before you run the next.

{% include media.html src="guides/connect-snowflake-step-2.png" alt="A Snowflake SQL file with the setup statements. The results pane reports that role SIMPLECHAT_READER was successfully created." title="Run each statement in Snowflake" caption="Each statement reports its own result. The public key is covered." width="1332" height="662" %}

If your account has no `COMPUTE_WH` warehouse, use the name of one you have, here and in step 4. If it has no `SNOWFLAKE_SAMPLE_DATA` database, [create it from Snowflake's share](https://docs.snowflake.com/en/user-guide/sample-data-using) first.

## Step 3: Save the private key in SimpleChat

1. Copy the private key, including its first and last lines:

   ```powershell
   Get-Content "$HOME\snowflake_key.p8" -Raw | Set-Clipboard
   ```

2. In SimpleChat, go to **My Workspace > Identities** and select **New identity**.
3. Enter a name, such as `Snowflake reader`.
4. Under **Used for**, check **Actions**.
5. Set **Authentication method** to **API key**.
6. Paste the private key into **Secret**, then select **Create identity**.

{% include media.html src="guides/connect-services-new-identity.png" alt="The New identity form with Actions checked and API key selected as the authentication method." title="New identity" caption="Check Actions so the identity can be used by an action." width="584" height="515" %}

## Step 4: Make the action

1. Go to **My Workspace > Actions** and select **New action**.
2. Set **Action type** to **Snowflake**.
3. Enter an action name and a description. Say what data it holds, because SimpleChat uses the description to decide when to use the action.
4. Under **Configuration**, fill in:

   | Setting | Value |
   | --- | --- |
   | Snowflake account | Your account identifier, such as `ORG-ACCOUNT`, without `.snowflakecomputing.com` |
   | Snowflake user | `SIMPLECHAT_TEST` |
   | Warehouse | `COMPUTE_WH` |
   | Default database | `SNOWFLAKE_SAMPLE_DATA` |
   | Default schema | `TPCH_SF1` |
   | Role | `SIMPLECHAT_READER` |

   To find the account identifier, look at your browser's address when you're signed in to Snowflake. In `app.snowflake.com/org/account/`, join the two parts with a hyphen. Snowflake also lists it under [account identifiers](https://docs.snowflake.com/en/user-guide/admin-account-identifier).

5. Under **Authentication**, choose the identity from step 3 in **Reusable identity**. An **API key** identity signs in to Snowflake with the key pair. If your key has a passphrase, enter it in **Private key passphrase**.
6. Select **Test connection** and wait for the message that it connected.
7. Select **Save action**. Saving doesn't run the test.

{% include media.html src="guides/connect-snowflake-step-4-settings.png" alt="The action editor with the Snowflake type selected and the name, description, user, warehouse and default database filled in." title="Snowflake action settings" caption="The account identifier is covered." width="1156" height="1012" %}

{% include media.html src="guides/connect-snowflake-step-4-sign-in.png" alt="The Authentication section with a reusable identity chosen and a connection check reporting that it connected to the COMPUTE_WH warehouse." title="Choose the identity and test the connection" caption="A passing test names the warehouse and the Snowflake version." width="925" height="608" %}

## Step 5: Ask a question

1. Open a chat and turn on **Orchestrate**, or chat with an agent that [has this action attached]({{ '/guides/create-an-agent-with-actions/' | relative_url }}).
2. Name Snowflake in your question:

   > Using the TPC-H sample in Snowflake, which market segment has the most customers, and how many is that?

3. Check the answer. It should be HOUSEHOLD, with 30,189 customers.

{% include media.html src="guides/connect-snowflake-step-5.png" alt="A chat answer saying HOUSEHOLD has the most customers, 30,189." title="The answer in chat" width="1352" height="133" %}

## Step 6: Remove the key files

SimpleChat now holds the private key. Keep a copy in your organization's secret store if you need one, then delete the files from your computer:

```powershell
Remove-Item "$HOME\snowflake_key.p8", "$HOME\snowflake_key.pub"
```

## Use your own data

Give the same role read access to your own tables. Replace the names with yours, and run these in Snowflake as a role that can grant access:

```sql
GRANT USAGE ON DATABASE MY_DATABASE TO ROLE SIMPLECHAT_READER;
GRANT USAGE ON SCHEMA MY_DATABASE.MY_SCHEMA TO ROLE SIMPLECHAT_READER;
GRANT SELECT ON ALL TABLES IN SCHEMA MY_DATABASE.MY_SCHEMA TO ROLE SIMPLECHAT_READER;
```

Then change **Default database**, **Default schema** and the description in the action, and test the connection again.

## If something doesn't connect

| If you see | Check |
| --- | --- |
| The role doesn't exist or isn't authorized | Every statement in step 2 ran, including the last one that gives the role to the user. |
| The sign-in is rejected | The user name matches, and the public key in Snowflake belongs to the private key in the identity. |
| The account can't be found | The account identifier has a hyphen between its two parts and no `.snowflakecomputing.com`. |

## Related

- [Snowflake action reference]({{ '/reference/actions/snowflake/' | relative_url }})
- [Connect Databricks]({{ '/guides/connect-databricks/' | relative_url }})
- [Create an action]({{ '/guides/create-an-action/' | relative_url }})
- [Snowflake: CREATE USER](https://docs.snowflake.com/en/sql-reference/sql/create-user)
