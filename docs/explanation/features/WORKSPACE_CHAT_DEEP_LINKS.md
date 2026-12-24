# Workspace chat deep links

**Current version: 0.261.523**

**Implemented in version: 0.261.473**

**Whole-workspace selection and reasoning persistence updated in version: 0.261.474**

**Owners, Links sections, links without documents and the admin switch: 0.261.523**

## Overview

Workspace chat deep links are compact, server-backed URLs that prepare a new
private chat with one exact agent or model and, optionally, one workspace with
either that whole workspace or explicit selected documents. The model's selected
reasoning effort is stored as part of the link. A link is an opaque reference,
not a capability. Recipients must already be authorized for every selected
resource.

Every link has an owner, and links are made where their owner lives rather than
from the chat:

| Owner | Created and revoked in | By | May use |
| --- | --- | --- | --- |
| Personal | V2 **My workspace → Links** | The creator | Any agent or model the creator can use; no documents or the creator's own workspace |
| Group | V2 group workspace **Links** | The group's Owner and Admins | That group's and global agents and models; no documents or that group's documents |
| Public | V2 public workspace **Links** | The workspace's Owner and Admins | Global agents and models; no documents or that workspace's documents |
| Global | **Control Center → Chat Links → Global links** | Control Center administrators | Global agents and models; no documents, a public workspace's documents, or a whole group |

A global link may name a whole group its administrator does not belong to:
Control Center already lists every group to them, and everyone who opens the
link is checked for membership. It may not name individual documents in that
group, which the administrator cannot see.

A selected document can also be a saved map, chart, diagram or image. See
[Workspace artifacts](WORKSPACE_ARTIFACTS.md).

Entry points open the builder already filled in: **Create link** on an agent in
a workspace's Agents list or in the Agents catalog's details, and **Create
link** in a workspace's document list. The chat itself no longer creates links
in either interface; both still open them.

## Dependencies

- Azure Cosmos DB `chat_links` container, partitioned by `/id`
- Existing agent and model catalog governance
- Existing workspace and document source authorization
- Existing Classic and V2 chat initialization paths
- Control Center full-admin capability

## Technical specifications

### Architecture

The application stores only identifiers, schema metadata, creator identity and
display name, owner, creation time, selected lifetime, the canonical scoped
selection (or none), the model reasoning effort, and the audience hint.

Schema version 2 adds `owner`, `audience` and `created_by_display_name`, and
allows `workspace` and `document_source_selection` to be `null` together.
Version 1 records stay readable and belong to their creator's personal links.
The audience is worked out at creation: `creator` when the link uses a personal
agent or model, `shared_documents` when it names personal documents, otherwise
`access`.
It does not store prompts, conversation history, agent instructions, document
contents, endpoint credentials, or service URLs.

References contain 128 random bits encoded as 22 URL-safe characters. Timed
items use an absolute `expires_at`, an item TTL, and an explicit read-time
expiry check. Never-expiring items omit `expires_at` and `ttl`.

Authorization is repeated:

1. When a creator requests the link.
2. When a recipient resolves it.
3. Before the first linked chat request starts model or agent work.

The exact request selection is compared with the stored configuration.
Missing, changed, revoked, expired, or inaccessible dependencies fail the whole
launch; SimpleChat never drops a document or substitutes a different runner.

### APIs

| Method | Route | Purpose |
| --- | --- | --- |
| `POST` | `/api/chat-links` | Create a personal, group or public link (`owner` in the body) after full creator authorization |
| `GET` | `/api/chat-links?owner_kind=&owner_id=` | List one owner's active links (personal by default) |
| `GET` | `/api/chat-links/options?owner_kind=&owner_id=` | The agents, models and workspaces a new link for that owner may use |
| `GET` | `/api/chat-links/<reference>` | Resolve and reauthorize a launch |
| `DELETE` | `/api/chat-links/<reference>` | Revoke a link whose owner the caller manages |
| `GET` | `/l/<reference>` | Preserve the compact reference through normal navigation and sign-in |
| `GET` | `/api/v2/control-center/chat-links[?owner_kind=global]` | List all active links, or only global ones, for a full Control Center administrator |
| `POST` | `/api/v2/control-center/chat-links` | Create a global link |
| `GET` | `/api/v2/control-center/chat-links/options` | The global agents, models and public workspaces a global link may use |
| `GET` | `/api/v2/control-center/chat-links/groups?query=` | Groups, found by name, that a global link can name as a whole |
| `DELETE` | `/api/v2/control-center/chat-links/<reference>` | Administratively revoke any active link |

The workspace contexts report a `links` section in a new `sharing` group: on in
the personal workspace while chat links are on, and in group and public
workspaces for their Owner and Admins in a status that lets them view the
workspace.

### Configuration and storage

`enable_chat_links` (Admin Settings → Chat → Chat Experience → Chat Links, on
by default) turns the feature on or off. Off, every user-facing chat-link route
refuses with `chat_links_disabled`, the Links sections close with that reason,
and no link opens; records are kept, and Control Center can still list and
revoke them.

Creators choose `7 days`, `30 days`, `90 days`, `1 year`, or `Never expires`.
The default is 90 days. Timed records use the Cosmos container's per-item TTL;
the container default is `-1`, allowing never-expiring records to omit TTL.

The application backup inventory deliberately excludes `chat_links`. Account
point-in-time restore requires an explicit invalidation/recovery decision
before restored links are trusted; backup exclusion alone does not invalidate
links in an account restore.

### File structure

- `application/single_app/chat_link_contract.py`
- `application/single_app/functions_chat_links.py`
- `application/single_app/route_chat_links.py`
- `application/single_app/functions_workspace_context.py` and `functions_workspace_sections.py` (the Links section)
- `application/single_app/static/js/chat/chat-links.js` (Classic launch only)
- `application/v2_ui/src/lib/chatLinks.ts`
- `application/v2_ui/src/components/chatLinks/ChatLinksManager.tsx` and `ChatLinkBuilder.tsx`
- `application/v2_ui/src/pages/workspace/LinksSection.tsx` and `sharingSections.ts`
- `application/v2_ui/src/components/controlCenter/ChatLinksSection.tsx`

## Usage

### Create and send a link

1. Open the workspace's **Links** section (or Control Center → Chat Links for a
   global link) and select **New link**, or use an agent's or the document
   list's **Create link**.
2. Choose an agent or a model and, for a model, its reasoning effort.
3. Choose **No documents**, **All documents in a workspace**, or **Choose
   documents**.
4. Select a lifetime. The default is 90 days; **Never expires** remains available.
5. Create and copy the plain-text URL.

Personal runner resources remain personal. Personal documents work only for
the creator or recipients with an existing approved share; the builder and the
link list say so.

### Open a link

Opening a link starts normal authentication, Terms of Use, access restriction,
and idle-session handling. SimpleChat then resolves the stored reference and
creates a local new-chat draft only after authorization succeeds. It does not
send a prompt or persist an empty conversation.

If a recipient lacks a dependency, SimpleChat displays:

> You don't have permission to use this linked configuration.

No inaccessible resource names, owners, or details are disclosed.

### Revoke a link

A personal link is revoked by its creator, and a group's or public workspace's
link by that workspace's Owner and Admins, from its Links section. Global links
are revoked in Control Center. Full Control Center administrators can review all
active records and revoke any reference from the Classic or V2 **Chat Links**
section. Existing conversations are unaffected.

## Testing and validation

Coverage includes:

- Opaque reference generation and collision handling
- 90-day default, fixed lifetimes, and never-expiring records
- Creator, recipient, group, public, and document authorization
- Whole personal, group, and public workspace selections
- Expiry, revocation, stale resources, and malformed records
- Exact agent/model, reasoning, and canonical source binding at first send
- Classic and V2 hydration without an empty conversation
- Control Center admin-only listing, revocation and global link creation
- Owner rules: who manages personal, group, public and global links, and which
  agents, models and workspaces each may use
- Links without documents, including agents with their own assigned knowledge
- The `enable_chat_links` switch and the builder options per owner
- Copy/manual-copy fallback, keyboard navigation, and mobile placement
- Cosmos response normalization and point-read storage boundaries
- Bicep, ARM, Terraform, and Azure CLI container parity

Performance uses point reads for navigation resolution and paginated creator or
administrator queries. Link records are small and exclude search content.

Known limitations:

- Links support no documents, one whole workspace, or explicit document
  references from one workspace. Tag-only, mixed-workspace, and global **Search
  all documents** presets are intentionally not encoded.
- Links are created in the modern interface; the Classic interface opens them
  and lists them in Control Center but has no Links sections.
- Personal agent and model references are useful only to their authorized owner.
- Restored account data still requires an explicit link invalidation decision.
