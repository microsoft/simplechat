---
layout: page
title: "Limit tokens per user with API Management"
description: "Use the SimpleChat identity header and an Azure API Management policy to give each user their own token rate limit and quota."
section: "Guides"
audience: admin
version: "1.0.277"
---

## What this does

SimpleChat calls your models with one shared credential, so API Management (APIM) normally sees every user as the same caller. The identity header fixes that. SimpleChat adds a hashed user key to each model request, and an APIM policy counts tokens against that key.

| Part | Where you set it | What it does |
| --- | --- | --- |
| Identity header | SimpleChat | Tells APIM which user a request belongs to, without revealing who they are. |
| Token limit policy | APIM | Counts tokens for each user and refuses requests over the limit. |

You need both. The header alone limits nothing, and SimpleChat has no token limit setting of its own for this.

Use version **1.0.277** or later.

## Before you start

- **SimpleChat:** you need the **Admin** role.
- **APIM:** you need permission to edit policies on the API that serves your models. Microsoft lists the `llm-token-limit` policy for the Developer, Basic, Standard, and Premium tiers, including v2. Consumption is not listed.
- **Model API:** the policy supports OpenAI Chat Completions, OpenAI Responses, and Google Vertex AI. Anthropic Messages is supported only in the APIM v2 tiers. Embedding and image operations are not on that list, so do not assume this policy limits them.
- **Limits:** decide on a tokens-per-minute rate, a longer quota, or both.

## Part 1: Set up SimpleChat

### Connect to your models through APIM

1. Open **Admin Settings > AI Models > AI Connections** and add or edit the connection.
2. Enter your APIM gateway URL as the endpoint, not the URL of the model resource behind it. A connection that points straight at the model bypasses your limits.
3. Choose **API key** authentication and enter the APIM subscription key.
4. If APIM expects the key in a different header, choose the **Custom** provider, open **Gateway API key header**, and enter that name, such as `Ocp-Apim-Subscription-Key`. Leave the prefix empty.
5. Add your models by hand, because an API key cannot discover them. Save the connection.

See [Configure AI Connections]({{ '/guides/configure-ai-connections/' | relative_url }}) for gateway paths and API types.

### Turn on the identity header

1. In **Admin Settings > AI Models**, turn on **Send an identity header with model requests**. The classic interface calls this **Model Endpoint Identity Header > Enable header**.
2. Keep the header name `x-simplechat-identity-key`, or enter your own. The APIM policy must use the same name.
3. Keep **Identity sent in the header** on **Object id and tenant id**, or choose another value from the next section.
4. Save your settings.

To send the header only to APIM, leave the global setting off. Then edit the APIM connection and set **Identity header > Mode** to **Always send**. You can also choose the identity for that connection there.

### Choose the identity value

Some work, such as workflows and document processing, can run without a signed-in browser session. Those calls supply only the user's object ID. SimpleChat fills in the tenant from the deployment's `TENANT_ID`, but it cannot fill in a user principal name (UPN).

| Identity value | Signed-in requests | Calls that supply only a user ID |
| --- | --- | --- |
| Object id and tenant id (default) | Header sent | Header sent, with the same value |
| Object id | Header sent | Header sent, with the same value |
| User principal name | Header sent | No header |
| User principal name and tenant id | Header sent | No header |

If `TENANT_ID` is not a single tenant's ID, for example `organizations` or a domain name, the default value sends no header on those calls. Use **Object id** instead.

Some calls have no user at all, so they never carry the header. The APIM policy below gives those requests a shared limit.

Choose the value before you go live. Changing it changes every user's key, which starts new counters in APIM.

## Part 2: Set up APIM

### Add the token limit policy

Open your model API in the Azure portal, go to the policy editor, and add the lines below `<base />` to the `<inbound>` section. Keep any policies you already have.

```xml
<inbound>
    <base />

    <!-- Read the SimpleChat user key. Requests without one share a counter. -->
    <set-variable name="simplechatIdentity"
        value="@(context.Request.Headers.GetValueOrDefault("x-simplechat-identity-key", "no-identity"))" />

    <!-- Limit tokens for each user. -->
    <llm-token-limit
        counter-key="@("simplechat-" + (string)context.Variables["simplechatIdentity"])"
        tokens-per-minute="10000"
        token-quota="1000000"
        token-quota-period="Monthly"
        estimate-prompt-tokens="false"
        remaining-tokens-header-name="x-remaining-tokens"
        remaining-quota-tokens-header-name="x-remaining-quota-tokens" />

    <!-- Optional: do not pass the user key on to the model. -->
    <set-header name="x-simplechat-identity-key" exists-action="delete" />
</inbound>
```

The numbers are examples. Replace them with your own:

| Attribute | What to set |
| --- | --- |
| `counter-key` | What APIM counts against. Here it is the user key. |
| `tokens-per-minute` | The short-term rate. Remove it if you only want a quota. |
| `token-quota` and `token-quota-period` | The longer allowance: `Hourly`, `Daily`, `Weekly`, `Monthly`, or `Yearly`. Periods follow UTC. Remove both if you only want a rate. |
| `estimate-prompt-tokens` | `false` uses the token counts the model reports. `true` can stop an oversized prompt before it reaches the model, but may be slower. Streamed responses are always estimated. |

Prompt and completion tokens both count toward the limit.

### Mark quota errors for SimpleChat

When a quota runs out, APIM returns HTTP 403, the same status as a denied permission. Add this to the `<on-error>` section so that SimpleChat can tell them apart:

```xml
<on-error>
    <base />

    <!-- Tell SimpleChat that this 403 is a used-up token quota. -->
    <choose>
        <when condition="@(context.Response != null &amp;&amp; context.Response.StatusCode == 403 &amp;&amp; context.LastError != null &amp;&amp; (context.LastError.Source ?? "").Contains("token-limit"))">
            <set-header name="x-simplechat-limit" exists-action="override">
                <value>token-quota</value>
            </set-header>
        </when>
    </choose>
</on-error>
```

Keep the header name and value exactly as shown. SimpleChat then shows your rate limit message and does not retry the request. If APIM sends a `Retry-After` header with the 403, SimpleChat also tells the user when to try again. You can skip this step if you set only a tokens-per-minute rate.

### Decide what happens without a header

In the example, all requests without a header share the `no-identity` counter. That keeps them limited, but one busy background job can use up the allowance for the rest. If you need a different allowance for them, put two `llm-token-limit` policies inside a `<choose>` block and test for `no-identity`.

Avoid rejecting requests that have no header. That would break SimpleChat features that call a model without a user.

### Give some users a higher limit

The header does not include a role or group, so APIM cannot tell which users should get more. Instead:

1. Publish two APIM APIs or products, each with its own limit.
2. Create a SimpleChat connection for each one.
3. Use [Governance]({{ '/admin/governance/' | relative_url }}) to control who can use each connection.

Add the tier name to each `counter-key`, such as `"simplechat-high-"`. APIM shares one counter wherever the same key is used.

### Protect the limit

APIM trusts whatever value arrives in the header. Anyone else with the subscription key could send a made-up value and get a fresh limit. Give SimpleChat its own APIM subscription, and do not share the key with other applications.

## Part 3: Test it

1. In a test environment, set `tokens-per-minute` to a low number, such as `500`.
2. In SimpleChat, send a few chat messages with a model from the APIM connection.
3. In an APIM request trace, confirm that `x-simplechat-identity-key` arrives with a 64-character value.
4. Keep sending messages until APIM returns HTTP 429.
5. Sign in as a second user and send a message. It should succeed, which shows that each user has their own counter.
6. Run a workflow that uses the same connection and check whether its requests carry the header.
7. Set a low `token-quota`, use it up, and confirm that chat shows your rate limit message.
8. With the quota still used up, start an orchestrated request and a workflow that uses the same connection. Confirm that each one names the quota and shows your message.
9. Restore your real limits.

## What users see

| Limit reached | APIM returns | In SimpleChat |
| --- | --- | --- |
| Tokens per minute | 429 | SimpleChat retries. If the limit still applies, chat shows your rate limit message. |
| Quota | 403 with `x-simplechat-limit: token-quota` | Chat shows your rate limit message without retrying. |
| Quota, without the `<on-error>` policy | 403 | The user sees an error instead of your rate limit message. |

The same limits stop other work too. Each place shows your message and says what stopped:

| Where | What the user sees |
| --- | --- |
| Planning an orchestrated request | Your message, then "Your request was not planned because the token quota is used up." Editing a plan keeps the previous plan. |
| An orchestrated run | The reply shows your message and names the step that met the limit. |
| A workflow | The run shows your message, the task it stopped at, and the results it already saved. A run that can be resumed says so: resume it after the quota resets. It is not tried again sooner. |
| A workflow that posts back to chat | The chat note says the run stopped because the token quota is used up, followed by your message. |
| The **Context** tab of a chat (new interface) | A **Token allowance** section says that the quota is used up and shows your message, and the context ring gets a red dot. It says when to try again if APIM sent `Retry-After`. It clears after the next reply that works on that connection. |

The classic interface shows the messages but has no Token allowance section. SimpleChat does not yet show how many tokens are left.

Write the message under **Admin Settings > Security > [Rate Limiting]({{ '/admin/security/#rate-limiting' | relative_url }})**. The same message covers both limits, so say that a user may need to wait a minute or until the quota resets, and who to contact for more capacity.

## Know the limits of this approach

- **Limits are approximate.** Requests sent at the same time can go over before APIM finishes counting.
- **Each gateway counts separately.** In a multi-region APIM deployment, a user gets a separate allowance in each region.
- **Each SimpleChat deployment creates its own keys.** The hash uses a secret stored in that deployment's settings, so the same person has different keys in test and production.
- **Keys are not names.** SimpleChat has no screen that matches a key to a person.
- **Metrics have a ceiling.** The related `llm-emit-token-metric` policy tracks at most 100 unique values for each dimension and silently drops the rest. Do not rely on it for per-user reporting if you have more users than that.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| All users share one limit | The header is missing, or its name differs between SimpleChat and APIM | Check the name in both places, then look for the header in an APIM trace. |
| Chat is limited per user, but workflows use the shared limit | The identity value needs a UPN, or `TENANT_ID` is not a single tenant's ID | Change the identity value to **Object id**. |
| A used-up quota shows a general error | The 403 does not carry the `x-simplechat-limit` header | Add the `<on-error>` policy, and check that a later policy does not replace the response. |
| Nothing is limited | The connection points at the model directly, or the policy is on a different API | Check the connection's endpoint and the policy's scope. |
| A user's count started over | The identity value changed, or the request went through another region | Keep one identity value, and allow for each region counting separately. |
| SimpleChat rejects the header name | The name is reserved, such as `authorization` or `api-key` | Use a custom name that starts with `x-`. |

## Related

- [AI Models settings]({{ '/admin/ai-models/#identity-header' | relative_url }})
- [Configure AI Connections]({{ '/guides/configure-ai-connections/' | relative_url }})
- [Microsoft: llm-token-limit policy](https://learn.microsoft.com/azure/api-management/llm-token-limit-policy)
- [Microsoft: llm-emit-token-metric policy](https://learn.microsoft.com/azure/api-management/llm-emit-token-metric-policy)
