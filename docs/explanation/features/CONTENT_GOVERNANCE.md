# Content Governance: Screening, Revocation and AI Provenance

**Status:** Proposal for discussion. Nothing here is built.
**Version:** written against 1.0.337 (`application/single_app/config.py`)
**Date:** 2026-12-22
**Dependencies:** Azure Cosmos DB, Azure AI Search, Azure Blob Storage (Enhanced Citations account), Azure AI Content Safety (optional), C2PA Content Credentials (optional)

## Overview

Content Screening was withheld from the 1.0 release in 0.261.513. When it was on, it caused problems across the application. It slowed chat badly, and results already produced kept disappearing. We still need what it was for. This proposal starts from the requirements again and reuses what works from the old package. It covers three connected capabilities:

1. **Screening.** Admins decide what material may enter a workspace, what may be sent to the model, and what the model may return. Each item is checked once and then trusted, so screening does not slow chat.
2. **Revocation.** If a user loses access to a document partway through a conversation, they keep the answers they already got but can no longer see the source. Admins and workspace owners can pull a document out of the whole environment, including every conversation that used it. Every revocation needs a second person to approve it.
3. **AI provenance.** SimpleChat reads the provenance carried by uploaded files. Admins can also stamp industry-standard provenance (C2PA Content Credentials) on content SimpleChat creates.

## 1. Why the first attempt failed, and what we keep

The old feature lives in `application/single_app/content_screening/` and is switched off by `CONTENT_SCREENING_AVAILABLE = False` in `content_screening/contracts.py`. See [Content Screening Withheld From The 1.0 Release](../fixes/CONTENT_SCREENING_WITHHELD_FROM_RELEASE_FIX.md) and [Upload-Only Content Screening](UPLOAD_ONLY_CONTENT_SCREENING.md).

**Lessons the new design is built around:**

| What went wrong | Design rule in this proposal |
|---|---|
| Results built from a screened document were re-checked every time they were saved and read: chat replies, citations, history, Analyze results, workflow outputs, exports. One deleted or re-uploaded source could hide a finished answer. | **Check at the boundary, once.** A document is checked when it enters. A prompt is checked before it is sent and an answer after it is produced. Nothing already produced is re-checked when it is read. |
| Screening reached into uploads, reads, search, chat, approvals, workflows and admin pages. Any fault anywhere broke the app. | **Three checkpoints only:** upload, prompt to model, model answer. Reads and search use a stored state field and make no extra calls. |
| A hold could hide content even with screening off, and held documents stay held after it was withheld. | Every screening state has a defined effect when screening is off: none. A switch-off releases nothing silently but blocks nothing new either. |
| Added latency was measured in hundreds of percent. | A stated budget (Section 2.6), measured through the deployed app before the feature ships. |

**Old module triage** (to be confirmed during the build):

| Module | Proposal |
|---|---|
| `access.py` | **Keep.** It is the application's document authorization layer and runs on every read regardless of screening. Rename it in the build, for example to `document_access.py`. |
| `policies.py`, `deterministic.py` | **Rework.** The rule definitions and the Unicode-safe regex matcher are useful. Add the new per-policy actions (Section 2.4). |
| `engine.py`, `model.py` | **Rework.** Keep fail-closed orchestration. Change model inspection from sliding windows over all units to one bounded call per document at upload. |
| `reviews.py`, `storage.py`, `permissions.py` | **Rework.** The review queue and private artifact storage fit the quarantine and redaction flows. |
| `jobs.py` | **Rework** into the rescan job (Section 2.7). |
| `checkpoints.py`, `publication.py`, `exports.py`, `extraction.py`, `service.py`, `repository.py` | **Review, likely delete.** Their revision-bound release and derivative logic is what spread screening across the app. |

Chat input and output checks already exist outside that package, in `functions_chat_content_checks.py` and `functions_content_safety.py`. They use the Content Safety client from `config.py`, per-category thresholds, and `chat_content_output_mode`. The new chat checkpoints build on these.

## 2. Screening

### 2.1 Checkpoints

```mermaid
flowchart LR
    U[Upload] --> X[Extract text] --> S1{Upload screening<br/>regex + 1 AI pass}
    S1 -->|pass / flag / redact| I[Index chunks<br/>with screening_state]
    S1 -->|quarantine| Q[Review queue]
    S1 -->|block| R[Refused with reason]

    P[User prompt] --> S2{Prompt check<br/>regex + 1 AI call}
    I --> RET[Retrieval<br/>filter on screening_state<br/>no calls]
    S2 --> M[Model]
    RET --> M
    M --> S3{Answer check<br/>regex on stream<br/>+ 1 AI call at end}
    S3 --> A[Answer shown / retracted / annotated]
```

| Checkpoint | When it runs | What it checks | Cost |
|---|---|---|---|
| **Upload** | Once, after extraction, before the document is searchable | Regex rules, then an optional AI pass: Content Safety categories, custom categories, PII detection | Paid once per unique content and policy version |
| **Prompt to model** | Every turn, before the model call | The user's message | Regex runs locally. At most one AI call, in parallel with retrieval. |
| **Model answer** | Every turn | The generated answer | Regex runs incrementally on the stream. At most one AI call on the finished answer. |

Retrieved chunks are **never** re-scanned at chat time. They passed at upload.

**Fourth checkpoint: outbound web search** ([#992](https://github.com/microsoft/simplechat/issues/992), tracked in [#2177](https://github.com/microsoft/simplechat/issues/2177); community PR [#917](https://github.com/microsoft/simplechat/pull/917)). Chat web search sends only the current message, with no history or documents (`build_web_search_query_text` in `route_backend_chats.py`). Text pasted into that message still goes out as typed. For orchestrated web search and Deep Research, **Allow Conversation Context In Web Searches** (`enable_chat_orchestration_web_search_context`, added in 1.0.93, off by default) decides what is sent. When off, only the user's current message and their answers to the plan's questions go out. When on, the plan can write a query that includes details from earlier in the conversation. Full history, files and documents are never sent either way. Screen the final query string at the single point where it leaves (`perform_web_search`), so every path is covered. Use the same policies and actions: block, redact, flag. Run regex locally and make at most one AI call per query.

### 2.2 Scan once, trust the hash

Each screening result is keyed by **content hash + policy version**.

- The document record stores `content_hash`, `screening_policy_version`, `screening_state` and per-span findings.
- Each search chunk carries a filterable `screening_state` (`clear`, `flagged`, `redacted`, `withheld`). The search filter excludes anything that is not usable, so chat makes no extra calls.
- The same file uploaded again with the same hash under the same policy version reuses the stored result. No new AI call is made.
- A document is screened again only if its content changes (new hash) or an admin starts a rescan (Section 2.7). Metadata edits such as title, tags or classification never trigger a rescan.

### 2.3 Policies

Admins create **policies**. One policy engine serves every checkpoint, so a rule written once can apply to uploads and to chat.

**A policy has:**

| Part | Choices |
|---|---|
| **Rule type** | **Keyword or phrase** · **Regex** · **AI analysis** |
| **Applies to** | Document uploads (all workspaces, or personal / group / public, or chosen workspaces) · chat messages · outbound web search · model answers (later phase) |
| **Action** | See Section 2.4. The actions available depend on where the policy applies. |
| **Mode** | **Report only** (the default for a new policy) · **Enforce** |
| **Label and message** | The reason shown to users and reviewers |

**Report only is the default.** A new policy records what it would have caught and takes no action. Nothing is blocked, redacted or quarantined. The admin reviews the findings, then switches the policy to Enforce. This keeps a badly written rule from stopping uploads or chat across the environment.

**AI analysis rules.** Regex and keywords match patterns. An AI analysis rule judges content as a whole against logic the admin writes in plain language, for example "contains unreleased financial results" or "discusses a named customer's contract terms". The admin picks which configured model runs it. The model returns a constrained result: pass or fail, the reason, and the offending passages. An AI analysis rule can be applied to workspaces, document uploads or chat, like any other rule.

**Ask AI to write a policy.** In the policy editor, the admin describes what they want to catch, and Ask AI drafts the keyword list, the regex, or the AI analysis instructions. The admin tests the draft against sample text in the editor before saving. Nothing Ask AI writes takes effect until the admin saves it. Generated regex runs under the same time limit as hand-written regex, so a slow pattern cannot stall a scan.

### 2.4 Actions

**On a document upload**, a policy acts at the smallest scope the admin chooses:

| Action | Scope | Effect |
|---|---|---|
| **Block document** | Whole document | The upload is refused with the policy's reason. Nothing is stored. |
| **Quarantine document** | Whole document | Stored but not searchable until a reviewer decides. |
| **Block page or chunk** | The page or chunk with the finding | That page or chunk is withheld. Every chunk without a finding is indexed and usable. |
| **Redact** | The offending passage | The passage is removed for everyone. Only the redaction marker remains. |
| **Redact, original retained** | The offending passage | The passage is replaced by a redaction marker. The original is kept, tagged, for users who hold the unredact permission. |
| **Allow with flag** | None | Fully usable. The finding is recorded for reviewers. |

When more than one policy matches the same content, the strictest action wins.

**Redact, original retained.** The chunk in the index holds the redacted text: the passage is replaced with a marker such as `[redacted: <policy label>]`. The original passage is stored separately, tagged to that marker. When a chunk is read, the reader's permission decides what they get:

- **Everyone else, and the model on their turns:** the redacted chunk. They can still use the document in context, minus the passage.
- **Users or groups with the unredact permission:** the original passage is put back for that request only. It is shown in their citations and sent to the model on their turns. It is never written to the index.

Embeddings are built from the redacted text, so the original cannot be found by search or inferred from vectors. See Open questions for where originals are stored.

**The original file.** Enhanced citations show the original PDF page or image from blob storage, where a redacted or withheld passage would still be visible. For a page that holds a redacted or withheld passage, the original page view is withheld from users without the unredact permission. They see the redacted text only. A redacted copy of the file is not produced.

**Answers made from unredacted content.** When the original passage is put back for a user with the unredact permission, the answer built from it is marked as containing unredacted content. A marked answer cannot be saved to a group or public workspace. How a marked answer behaves when the conversation is shared or exported is still to be settled (Section 9).

**Release by approval.** A reviewer can release a withheld page, chunk or passage back into the document. A release needs an approval, which is recorded with the reviewer, the reason and the policy version. The released content then behaves like any clean chunk. A release holds until the content changes.

**On a chat message, web search query or model answer**, the actions are block, redact before sending, or allow with flag.

**A blocked chat message is stored redacted.** The conversation keeps the message with the offending passage replaced by the redaction marker, so the sensitive text is never written to Cosmos. The user sees that the message was blocked and why.

**When the check cannot run.** If the model or service is down or times out:

- **Upload:** the document waits. It is not searchable until the check completes, and the check is retried.
- **Chat message, web search query, model answer:** the existing `chat_content_scan_failure_action` setting decides whether the message goes through or is blocked. No new setting is added.

### 2.5 What is checked in chat, orchestration and workflows

**The rule: check content once, at the point it enters SimpleChat.** Documents were checked at upload, so nothing built from them is re-checked. That leaves what people type.

| Entry point | Checked | When |
|---|---|---|
| Chat message (the input box) | Yes | Before it goes anywhere: the model, web search, an agent or an action |
| Orchestrated turn | The user's message and their answers to the plan's questions | Once, before planning. The plan's steps are not checked again. |
| Workflow | Task instructions the author types | Once, when the workflow is saved or edited. Not on every run. |
| Workflow or orchestration step reading workspace documents | No | Those documents passed at upload |
| File attached in chat | Yes | It is an upload, so it takes the upload path |

**Content that enters by another door is not sent through content screening.** This covers web search results, pages read by URL, agent and action results, and live Microsoft 365 files. None of it passes through upload, so no policy runs on it, and the admin page says so. Screening covers what is uploaded to a workspace and what people type.

| Not screened | Why |
|---|---|
| Web search results | Fetched live from outside. Only the outbound query is screened. |
| Pages read by URL | Fetched live from outside |
| Agent and action results | Returned by a tool at run time. Not screened at the start. A later candidate, because an agent or action can reach into another system (Section 8). |
| Live Microsoft 365 files | Read in place under the user's own Microsoft 365 permissions, never uploaded |

### 2.6 Performance budget

- Regex: microseconds per message. No network calls.
- Prompt AI check: one call, started together with retrieval. It adds time only if it takes longer than retrieval.
- Answer AI check: one call on the finished answer. Streaming is not held back. Existing `chat_content_output_mode` decides whether a failed answer is retracted or annotated after it streams.
- Retrieval: no screening calls. The state is already a search filter.
- **Target: under 10% added turn time** at the 50th and 95th percentile, measured with runs through the deployed application and App Insights, not with a replay script.

### 2.7 Rule changes and rescans

Changing a rule does not rescan the environment automatically. On save, the admin is asked **"Rescan existing documents against this change?"**

- **No:** the new rules apply to new and changed documents from now on.
- **Yes:** the admin picks the scope:
  - personal workspaces: all users, or chosen users;
  - group workspaces: all, or chosen groups;
  - public workspaces: all, or chosen workspaces.

Before confirming, the admin sees the **number of documents, pages and chunks** selected, and an **estimated cost** that grows with the selection. Only the new or changed rules are re-run where possible. Regex is free to re-run, and AI rules are billed per page.

The rescan runs as a background job, never on the chat path. Each document records which policy version it passed, so the admin can see what has and has not been rescanned.

## 3. Revocation

### 3.1 Gaps in today's code

| Gap | Where |
|---|---|
| Retrieved chunk **text** is saved for good as a `role: system` message every turn. | `route_backend_chats.py` (around line 22401) |
| Stored citations are not re-checked when a conversation is reopened. Earlier citations are put back into model history unchecked. | `route_backend_conversations.py`, `build_assistant_history_content_with_citations` in `route_backend_chats.py` |
| Nothing records which conversations used a document. The only route is a cross-partition query on `used_documents`. | `functions_citation_tracking.py` |
| Deleting a document removes its chunks, blob and record, but nothing in conversations. | `delete_document_revision` in `functions_documents.py` |

What already works: search access is re-checked on every turn (`hybrid_search` in `functions_search.py`). Clicking a citation re-checks access (`/api/get_citation` in `route_backend_documents.py`).

### 3.2 A user loses access

This happens when a document is unshared, the user leaves a group, or a workspace is deleted.

- The user's earlier answers stay readable.
- Citations to that document show **"Source no longer available"** with no chunk text.
- New turns cannot retrieve the document. This works today.
- Earlier citations to that document are no longer put back into model history for that user.
- The saved chunk-text system messages are not shown and are not sent to the model for that user. Section 3.3 covers purging them on revoke.

Needs: an access check on citations when messages load. It must be a batched lookup per distinct document, not one per citation.

### 3.3 Environment-wide revocation

**Usage index (new).** On each turn, write one small record per cited document: `document_id → conversation_id, message_id, user_id, scope, timestamp`. Partition it by `document_id`, so "every conversation that used this document" is a single-partition query. Existing conversations are backfilled from `used_documents`.

**Revoke flow:**

```mermaid
sequenceDiagram
    participant A as Requester
    participant B as Approver
    participant S as SimpleChat
    A->>S: Request revoke (document, reason, conversation action)
    S->>S: Find impact: workspaces, hash matches, derived documents, conversations
    S-->>A: Impact summary
    S->>B: Approval request
    B->>S: Approve
    S->>S: Remove document from every workspace
    S->>S: Apply chosen action to each conversation
    S->>S: Audit record (reversible until purge)
```

**Impact found before approval:**

- every workspace holding the document;
- **identical copies elsewhere**, matched by content hash;
- **derived documents** created from chats or workflows that used it, found through the existing provenance `origin` records (`functions_document_provenance.py`);
- every conversation and message that cited it, from the usage index.

**Conversation action, chosen per case in the revoke dialog:**

| Option | Effect on each conversation |
|---|---|
| Remove sources only | Citations and saved chunk text are removed. The answer text stays. |
| Redact cited answers | Each assistant message that cited the document is replaced with a redaction notice for everyone. The rest of the conversation stays. |
| Lock conversation | The conversation becomes read-only or hidden for its owner and members. |

**Removal from workspaces:** chunks, blob, Cosmos record and access-index rows, using the existing delete path. The difference is that the request is recorded first, so the revoke can be undone until a purge window passes.

### 3.4 Who can revoke

Every revocation needs **two people**.

| Scope | Can request | Must approve |
|---|---|---|
| Whole environment | A SimpleChat admin | A second admin. When the Content Officer role is on, approval needs two content officers, or one content officer and one admin. |
| Group workspace | A group owner (only for documents in their group) | Another group admin, or a SimpleChat admin |
| Public workspace | A public workspace owner (only for their workspace) | Another workspace admin, or a SimpleChat admin |

The **Content Officer** role is optional and applies to the whole app only. Groups and public workspaces do not get it. If an admin turns the role on, there must be at least two people who can meet the approval rule.

## 4. AI provenance

### 4.1 Industry standard

C2PA (Coalition for Content Provenance and Authenticity) defines **Content Credentials**: a signed manifest attached to a file saying who or what made it, with what tool, and when. Anyone can verify one, for example at contentcredentials.org/verify.

What we checked:

- **Azure OpenAI** automatically adds C2PA Content Credentials to all images generated by its DALL·E and GPT-image models. The manifest names the generator, for example "Azure OpenAI ImageGen", and a timestamp. No setup is needed. Images SimpleChat generates through Azure OpenAI therefore already carry credentials, *as long as we do not strip them* by re-encoding or resizing. ([Microsoft Learn](https://learn.microsoft.com/en-us/azure/ai-foundry/openai/concepts/content-credentials))
- **Metadata can be lost.** Platforms, editing tools and file conversions can remove it. ([OpenAI help](https://help.openai.com/sr-rs/articles/8912793-provenance-signals-content-credentials-synthid-in-openai-generated-content)) Watermarks such as Digimarc's or Google's SynthID survive this, but they are vendor services.
- **Open-source SDK:** `c2pa-python` (Content Authenticity Initiative) reads and validates manifests (`Reader`) and signs new ones (`Builder`). It needs Python 3.10+ and a signing certificate. ([docs](https://opensource.contentauthenticity.org/docs/c2pa-python/))
- **Format support is uneven.** C2PA guidance says PDF and common Office formats are covered by the spec. Current SDK tooling lists **PDF as read-only**, and we could not confirm DOCX or PPTX signing support. ([C2PA deployment guidance](https://c2pa.org/wp-content/uploads/sites/33/2026/07/Content-Credentials-Deployment-Guidance.pdf), [supported formats](https://opensource.contentauthenticity.org/docs/c2pa-c/docs/supported-formats/)) Plan on C2PA for images now, and document metadata for Office and PDF until SDK support catches up.

**Third-party options to evaluate** (not yet assessed in depth):

| Service | What it offers | Note |
|---|---|---|
| Adobe Content Authenticity API (Firefly Services) | Add C2PA credentials in custom workflows | Enterprise, access by request ([Adobe](https://business.adobe.com/blog/content-authenticity-for-enterprise)) |
| Digimarc | Durable watermark + C2PA. An MCP server for agent workflows (May 2026). | Survives metadata stripping ([Help Net Security](https://www.helpnetsecurity.com/2026/05/28/digimarc-adds-provenance-audit-and-verification-controls-for-ai-agent-workflows/)) |
| Google SynthID Detector | Detects SynthID watermarks | Portal-based; no enterprise API found |
| Truepic | C2PA signing and verification | Not researched yet |
| Hive, Reality Defender | AI-content detection | Future, advisory only |

### 4.2 Inbound: files users upload

At upload, read any C2PA manifest and store it on the document record: issuer, generator, timestamp, and signature validity. Admins choose:

- **Record only**, or
- **Record and badge:** the document and its citations show *"AI-generated: Azure OpenAI ImageGen, 2026-11-02"*.

Blocking AI-generated uploads and AI-text detectors are not in v1. Detection accuracy is uneven, and SimpleChat is itself an AI product.

### 4.3 Outbound: what SimpleChat creates

Admins turn stamping on per kind of output:

| Output | How it is stamped |
|---|---|
| Generated images | Keep Azure OpenAI's credentials intact. Optionally add our own C2PA manifest as a second step. |
| Exported Word, PDF, PowerPoint | Document metadata (core and custom properties). A C2PA manifest where the SDK supports the format. Optional visible footer. |
| Documents saved to workspaces | Extend the existing provenance `origin` record. Show an "AI-generated" badge. |
| Copied chat answers | An attribution line added on copy. No standard exists for plain text. |

**Fields:**

| Field | Default | Why |
|---|---|---|
| Organization name + "SimpleChat" | **On** | Who issued it and with what tool. In C2PA terms, the issuer and claim generator. |
| Model + timestamp | **On** | For example `gpt-5.1 (Azure OpenAI), 2026-12-09T14:02Z` |
| Source documents | Off | Titles can leak when the file leaves the organization. |
| Creator name or ID | Off | A privacy cost once files are shared outside |

**What it looks like.** The default is invisible: metadata, plus a C2PA manifest where supported. Admins can add a visible footer:

> *Created with AI · Contoso SimpleChat · gpt-5.1 · 2026-12-09*

Sketch of the manifest content (the exact assertion labels follow the C2PA spec at build time):

```json
{
  "claim_generator": "Contoso SimpleChat/1.0",
  "assertions": [
    {
      "label": "c2pa.actions",
      "data": {
        "actions": [
          {
            "action": "c2pa.created",
            "digitalSourceType": "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia",
            "softwareAgent": "Azure OpenAI gpt-5.1",
            "when": "2026-12-09T14:02:00Z"
          }
        ]
      }
    }
  ]
}
```

Signing needs an organization certificate, which could be held in Key Vault. Who supplies it, and whether a test certificate is acceptable for pilots, is an open question.

## 5. Data model sketch

| Record | Container | Partition | Key fields |
|---|---|---|---|
| Screening result | `documents` / `group_documents` / `public_documents` (on the record) | `/id` | `content_hash`, `screening_policy_version`, `screening_state`, `findings[]` (rule, action, span offsets) |
| Chunk state | AI Search index | n/a | `screening_state` (filterable) |
| Policy | settings or `content_policies` (new) | n/a | rule type, pattern or AI instructions, model, applies-to, action, label, version |
| Redacted originals | Separate private store | `/document_id` | span id, encrypted original, policy |
| Release approval | on the document record | `/id` | page, chunk or span, reviewer, reason, policy version |
| Usage index | `document_usage` (new) | `/document_id` | `conversation_id`, `message_id`, `user_id`, `scope`, `timestamp` |
| Revoke request | `content_governance_requests` (new) | `/scope_key` | requester, approver, document, matches, conversation action, state, audit trail |
| Rescan job | reworked `jobs.py` storage | `/job_id` | scope selection, counts, estimated cost, progress |
| Inbound provenance | document record | `/id` | `c2pa.issuer`, `c2pa.generator`, `c2pa.when`, `c2pa.valid` |
| Outbound settings | settings | n/a | per-output toggles, field toggles, footer text |

## 6. Admin experience

- **Policies:** a list of policies, each with a rule type (keyword, regex, AI analysis), where it applies and its action. Ask AI drafts a policy from a description, and a test box runs the draft against sample text. Saving offers a rescan.
- **Rescan dialog:** scope pickers for users, groups and public workspaces, with live totals of documents, pages and chunks, and an estimated cost.
- **Review queue:** quarantined documents and flagged findings, with approve, redact, release or delete.
- **Revoke dialog:** pick a document, see its impact (workspaces, copies, derived documents, conversations), choose the conversation action and give a reason. It then goes to an approver.
- **Provenance settings:** inbound (record, or record and badge) and outbound (which outputs, which fields, footer on or off and its text).
- **Roles:** turn the Content Officer role on, and assign it.

## 7. Phased build

| Phase | Scope | Why this order |
|---|---|---|
| 1 | Usage index and its backfill. A user who loses access keeps answers but loses sources. Stop saving chunk text with no limit. | Closes the existing gaps. Everything else depends on it. |
| 2 | Revoke workflow with two-person approval, hash matches and derived documents | The headline admin need |
| 3 | Upload screening: hash and policy-version trust, keyword and regex policies, page and passage actions, redaction with retained originals, review queue and release approval | Mines the old package |
| 4 | Chat message and web search checkpoints within the budget. Workflow instructions checked on save. Model answers follow. | Builds on the existing Content Safety checks |
| 4b | AI analysis policies and Ask AI policy authoring | Needs the policy engine from phase 3 |
| 5 | Outbound provenance: metadata, footer, keeping image credentials intact | Low risk, visible value |
| 6 | Inbound C2PA read and badge | Needs `c2pa-python` |
| 7 | Rescan jobs with cost estimate | Needs phase 3 |

## 8. Future work (not in v1)

- Automatic revocation when screening finds a problem
- Microsoft Purview / MIP sensitivity labels that limit who can open a document
- User reports on a document or answer
- Blocking re-uploads of a revoked document's hash
- AI-text detection on uploads
- Screening agent and action results, which can bring in content from another system
- Durable watermarks (Digimarc, SynthID) for generated images

## 9. Open questions for review

1. Where do redacted originals live: an encrypted field, a separate container, or a blob? Who holds the key?
2. What is the purge window after a revoke before it can no longer be undone?
3. Does a revoke also purge text in App Insights traces and `activity_logs`?
4. What happens to a turn that is still streaming when a revoke lands?
5. Should "Remove sources only" also delete saved chunk text from older messages that predate the usage index?
6. How is the Content Officer role assigned: an Entra app role, or in-app?
7. Who supplies the C2PA signing certificate, and is a test certificate acceptable for pilots?
8. What goes into the rescan cost estimate: Content Safety per-record pricing, model token rates, or both?
9. Should a group-scoped revoke be able to reach copies of the same document in *other* workspaces, or only its own?
10. Are 50th/95th percentile turn times with a 10% overhead the right acceptance bar?

**Screening questions still open:**

11. **Marked answers in shared or exported conversations.** An answer built from unredacted content cannot be saved to a group or public workspace (Section 2.4). What happens when its conversation is shared or exported?
12. **Images and scans.** Policies run on extracted text. Do images, scanned pages (OCR text) and audio or video transcripts need their own handling?
13. **Who owns policies.** Admins only, or can group and public workspace owners add stricter policies for their own workspace? Can a policy exempt users or groups ([#1048](https://github.com/microsoft/simplechat/issues/1048))?
14. **What the uploader sees.** Are they told which policy matched and where? Can they ask for a review?
15. **Reviewers see the sensitive content.** Who may review, and is opening the evidence itself audited?
16. **AI analysis on large documents.** One call per document, per page or per chunk? This sets the cost and the accuracy.
17. **Existing saved text.** Saved memories, saved prompts, agent instructions and old conversations predate any policy. Are they in scope for a rescan?
18. **Documents held by the old feature.** Release them, rescan them under the new policies, or leave them held?

**Decided on 2026-12-22** (these were open questions 11 to 15 and 18):

| Question | Decision | Where |
|---|---|---|
| The original file | Withhold the original page view from users without the unredact permission. No redacted copy of the file. | 2.4 |
| Answers made from unredacted content | Mark the answer. A marked answer cannot be saved to a group or public workspace. | 2.4 |
| A blocked chat message | Stored redacted | 2.4 |
| When the check cannot run | Uploads wait and retry. Chat follows the existing `chat_content_scan_failure_action` setting. | 2.4 |
| Content from other doors | Not sent through content screening. Agent and action results may be added later. | 2.5, 8 |
| Report-only mode | The default for every new policy | 2.3 |

## 10. Testing and validation

- **Latency:** compare turn times with screening off and on through the deployed app. Check App Insights at the 50th and 95th percentile against the 10% budget before release.
- **Revoke end to end:** upload, cite in several conversations across scopes, copy by hash, create a derived document, revoke. Then check each conversation action and the removal from every workspace, and undo the revoke within the window.
- **Lost access:** share, chat, unshare. Earlier answers stay, the source is hidden, and new turns cannot retrieve it.
- **Scan-once:** re-upload the same file and confirm no second AI call. Change only metadata and confirm no rescan.
- **Redaction:** a user with the unredact permission and one without, on the same document. Check citations and the model's input.
- **Provenance:** a generated image keeps Azure OpenAI's credentials through download. Exports carry the configured fields. An uploaded C2PA file gets its badge.

**Known limitation:** an answer already shown, or text already sent to a model, cannot be recalled. Revocation controls what can be seen and used from now on.
