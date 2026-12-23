---
layout: latest-release-feature
title: App Role Requirements Read as a Policy
description: App Role Requirements now names the Entra role to assign for each feature, says what enforcing it restricts and who keeps access when it is off, and flags requirements that are doing nothing.
section: Latest Release
generated_from_catalog: true
---

Current release version for App Role Requirements Read as a Policy: **1.0.0**

Each row names the exact app role value, copyable so it is not retyped wrong in Entra, and states both halves of the decision. A count at the top reads the posture at a glance, the list can be filtered, and a requirement for a feature that is switched off is marked, because it looks like protection and is not. The list is built from a declared registry, so no requirement is left out. It now includes OrchestrationUser, which narrows Orchestrate, and M365User, which narrows Microsoft 365. Access & Roles, Secrets, Session, Network and Rate Limiting are now complete in the modern interface, section headers say Off, Needs configuration or On, and the Front Door section shows the redirect URIs to register.

## Why It Matters

This matters because who can use what reads as one policy, and a gap in it is visible before a user finds it.

## How to Try It

1. Open Admin Settings > Access & Roles and read the count at the top of App Role Requirements.
2. Filter the list to requirements marked as doing nothing, and decide whether to turn on the feature or turn off the requirement.
3. Copy each enforced role value into the Entra app registration and assign it to the right people.
4. Check the Session and Network sections, and register the Front Door redirect URIs if you use Front Door.

## Where to Find It

- **Open App Role Requirements** &mdash; Read the access policy and copy the role values to assign.
