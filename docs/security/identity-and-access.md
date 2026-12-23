---
layout: page
title: "Identity and access"
description: "How people sign in to SimpleChat with Microsoft Entra ID, how app roles decide what they can do, and how to manage those roles through groups."
permalink: /security/identity-and-access/
---

Everyone signs in to SimpleChat with Microsoft Entra ID. App roles on
SimpleChat's app registration then decide who may use it at all, who
administers it, and who gets the capabilities you restrict.

## Sign-in

SimpleChat signs people in through App Service Authentication and an Entra app
registration. The deployment scripts create the registration, or you use one
your identity team provides.

{% include flow.html id="sign-in" %}

- **Require assignment.** On the enterprise application, set **Assignment
  required** to **Yes**, so only people and groups you assign can sign in.
- **Keep the client secret.** The app registration's secret stays required even
  when every Azure service uses managed identity, because SimpleChat uses it to
  sign people in. Managed identity covers the app's calls to Azure services, not
  people's sign-in.
- **Grant admin consent.** The registration asks for delegated Microsoft Graph
  permissions: `openid`, `profile`, `email`, `offline_access`, `User.Read`,
  `User.ReadBasic.All`, `People.Read.All` and `Group.Read.All`. The last two
  need an administrator's consent. Until it's granted, people see "Need admin
  approval" when they sign in.
- **Azure Government** uses `login.microsoftonline.us` as the sign-in authority.

## App roles

App roles decide what each person can do. Assign them on the enterprise
application under **Users and groups**.

{% include diagrams/role-map.html %}

| Role value | What it grants |
| --- | --- |
| `User` | Use SimpleChat. |
| `Admin` | Open Admin Settings and manage the deployment. |
| `CreateGroups`, `CreatePublicWorkspaces` | Create group and public workspaces, when admins require these roles. |
| `FeedbackAdmin`, `SafetyViolationAdmin` | Review user feedback and safety violations. |
| `ControlCenterAdmin`, `ControlCenterDashboardReader` | Use the Control Center, or only read its dashboards. |
| `DeepResearchUser`, `UrlAccessUser`, `ChatFileUploadUser`, `WorkflowUser`, `OrchestrationUser`, `M365User` | Use Deep Research, URL Access, chat file uploads, personal workflows, Orchestrate and Microsoft 365 sources, when admins require these roles. |
| `PersonalFileSyncUser`, `GroupFileSyncUser`, `PublicWorkspaceFileSyncUser` | Use File Sync in each kind of workspace, when admins require these roles. |
| `ExternalApi` | Call SimpleChat's external API, as a person or an application. |

Several roles only take effect when an admin requires them. **Admin Settings >
Security > App Role Requirements** lists every one in one place. Assign a role
before you require it; requiring a role nobody holds removes that capability
from everyone. See [security settings]({{ '/admin/security/' | relative_url }}#app-role-requirements-section).

## Manage roles through groups

- **Assign roles to security groups, not people.** Then access follows your
  normal joiner and leaver process, including Entra ID Governance access
  packages.
- **Only direct members count.** An app role given to a group reaches the
  group's direct members, not the members of groups nested inside it. Add
  people, or the groups' members, directly.
- **Delegate membership with Administrative Units.** To let a team manage who
  has access without tenant-wide rights, put SimpleChat's role groups in an
  Entra Administrative Unit and make that team its administrators.
- **Be careful with broad dynamic groups.** A dynamic group that matches most
  of the organization grants SimpleChat to most of the organization. Use a group
  made for SimpleChat, especially for sensitive workspaces.

{% include diagrams/nested-groups.html %}

## Guests and external users

Any Entra account, including an allowed B2B guest, can be given a role. Guests
often lack the directory permissions that people search and group management
use, so test what a guest sees before you roll out to them.

## People without access

Someone who signs in but holds no required role sees the **Access Denied
Message** from **Admin Settings > Security**. Write it to say how to request
access: the team, form or access package to use.

## Who can create actions and agents

Admins create global actions that everyone can use. **Allow Personal Actions**
and **Allow Group Actions** in **Admin Settings > Agents and actions** let people
and groups create their own. Leave them off to keep every action under admin
control.

Related: [managed identity and roles]({{ '/security/managed-identity-and-roles/' | relative_url }}),
[security troubleshooting]({{ '/security/troubleshooting/' | relative_url }}).
