# Chat Orchestration App Role

## Overview

Chat orchestration has been one switch for the whole deployment: on for everyone or off for
everyone. **Require OrchestrationUser App Role** lets an administrator turn orchestration on and
still choose who uses it, the same way URL Access, Deep Research, personal workflows and chat
file uploads can be narrowed to an app role. Holders of the `OrchestrationUser` app role get
Orchestrate mode; everyone else keeps the ordinary chat composer.

- **Version:** 1.0.142
- **Deployer version:** 1.0.45 (adds the role to `appRegistrationRoles.json`)
- **Dependencies:** Chat Orchestration (`enable_chat_orchestration`), the V2 interface, Entra ID
  app roles on the SimpleChat app registration

## Technical Specifications

### Setting

| Key | Default | Depends on |
| --- | --- | --- |
| `require_member_of_orchestration_user` | `False` | `enable_chat_orchestration` |

It appears in Admin Settings under **Chat Orchestration**, in the classic pane and in the V2
admin field catalog (Access group), and in the app role registry, so the Access & Roles page
lists it with the other role requirements.

### Enforcement

- `functions_settings.is_chat_orchestration_enabled_for_user(settings, user_roles)` is the one
  answer: the deployment switch, then the role when it is required. Role names compare without
  regard to case.
- `route_backend_orchestration._orchestration_enabled` asks it with the caller's session roles.
  Every route that already refused work while orchestration was off now also refuses a user
  without the role: plan, run, retry, continue a paused run, edit or revise a plan, regenerate,
  the export catalog for a new turn, and the turn ledger. The pending-questions read returns
  none. Outside a request there is no caller, so a required role is not met.
- The V2 bootstrap sets `features.enable_chat_orchestration` and `orchestration.enabled` from the
  same answer, so the composer, the conversation drawer, the message list and the Orchestrate
  preference in Settings are hidden for a user without the role.

### What is not gated

- Reading runs and turns a user already orchestrated, so their past conversations still render.
- Workflows. A workflow runs under the personal workflow gate (`WorkflowUser`), not this one.
- The Control Center dashboard chat, which is an administrator surface.

### Files

- `application/single_app/functions_settings.py`: default, `has_orchestration_user_app_role`,
  `is_chat_orchestration_enabled_for_user`
- `application/single_app/route_backend_orchestration.py`: `_orchestration_enabled`
- `application/single_app/route_backend_v2.py`: bootstrap flag and orchestration block
- `application/single_app/admin_app_roles.py`, `admin_settings_fields.py`,
  `route_frontend_admin_settings.py`, `templates/admin/_panes/chat-orchestration.html`
- `deployers/azurecli/appRegistrationRoles.json`, `deployers/version.txt`

## Usage

1. In the Entra app registration for SimpleChat, make sure the **Orchestration User** role
   (value `OrchestrationUser`) exists. New deployments get it from `appRegistrationRoles.json`;
   an existing deployment adds it to the registration's app roles.
2. In the Enterprise App, assign the role to the users or groups who should have orchestration.
3. In Admin Settings > Chat Orchestration, turn on **Enable Chat Orchestration** and
   **Require OrchestrationUser App Role**, then save.
4. Assigned users sign in again (roles arrive in the sign-in token) and see Orchestrate mode.

Assign the role before turning the requirement on, or nobody can use orchestration. To open it
to everyone again, turn the requirement off; the role assignments can stay.

## Testing and Validation

- `functional_tests/test_orchestration_app_role.py`: the per-user check's truth table, the
  session-role gate in a request and outside one, that every acting route asks it, the bootstrap
  hiding Orchestrate mode, and that the setting is registered, saved, shown and defined for the
  app registration.
- `functional_tests/test_admin_app_role_settings_consistency.py`: the admin copy and the role in
  the app registration manifest.

A user whose role changes keeps their current token until they sign in again. A run that is
paused when the role is removed is not continued by that user.
