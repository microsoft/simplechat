---
layout: latest-release-feature
title: Give Each User a Token Limit With API Management
description: A setup guide shows how to give every user their own token rate and quota, and users see your rate limit message when they reach it.
section: Latest Release
generated_from_catalog: true
---

Current release version for Give Each User a Token Limit With API Management: **1.0.0**

SimpleChat calls your models with one shared credential, so API Management sees every user as the same caller. Send an identity header with model requests adds a user key to each request, and a policy in API Management counts tokens against it. The value is always hashed, so the gateway never sees who the person is. Workflows and document processing count toward the same person's limit. The guide covers what to set in SimpleChat, which policies to add in API Management, how to test them together, and what people see when they reach a limit. The header alone limits nothing: you need both parts.

## Why It Matters

This matters because one heavy user or one large workflow can no longer use up the model capacity everyone shares.

## How to Try It

1. Read the guide and decide on a tokens-per-minute rate, a longer quota, or both.
2. Point the connection under AI Connections at your API Management gateway, not at the model resource behind it.
3. Turn on Send an identity header with model requests, and keep Object id and tenant id as the value unless you have a reason to change it.
4. Add the token limit policy from the guide in API Management.
5. Test with a low limit and one account, then set the limits you want.
6. Check the rate limit message people will see before you roll it out.

## Where to Find It

- **Read the Setup Guide** &mdash; Follow the steps for SimpleChat and API Management.
- **Open AI Connections** &mdash; Turn on the identity header and check the connection's gateway address.
