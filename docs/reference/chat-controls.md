---
layout: page
title: "Chat interface controls"
description: "Reference for every documented control in the SimpleChat chat interface."
section: "Reference"
audience: user
version: "0.261.460"
---

## How to use this reference

Use this page when you can see a control in Chat but are not sure what it does or when to use it. The generated inventory lists 47 real controls plus 3 child sub-elements. The child elements `document-comparison-edit-btn-label`, `fork-conversation-button-label`, and `fork-conversation-button-spinner` are mentioned with their parent controls instead of receiving separate rows.

### Orchestration evidence, answer and delivery phases

Fixed/Implemented in version: **0.261.446**
(`application/single_app/config.py`).

| V2 control | Purpose | Availability |
| --- | --- | --- |
| Quiet activity phase | Names the current purpose: Gather evidence, Prepare answer, or Deliver file, without exposing a machine-role wall. | Running or waiting orchestration |
| Plan activity disclosure | Expands exact step names and settled/running/waiting states while keeping the current answer-first thread quiet. | Quiet activity row |
| Run details | Opens the existing collapsed plan inspector; it does not create a second failure or progress card. | Running or saved orchestration |
| Qualified calculation answer | States supported preparation facts and the unavailable determination without repeating a generic partial-work warning. | Complete preparation exists but the complete calculation bundle does not |

Actionable transport, sign-in, approval, cancellation and actual file-delivery
states remain visible. A qualified narrative answer is not a completed
calculation, downloadable dataset or delivered report.

### Native Word and workbook evidence

Fixed/Implemented in version: **0.261.417**, extended in **0.261.422**
(`application/single_app/config.py`).

| Control | Purpose | Availability |
| --- | --- | --- |
| Native note/comment citation | Opens exact retained reviewer text and its worksheet/cell, author, reply metadata, and saved cell value. | A citation with an unambiguous retained native-evidence reference |
| Native Word comment citation | Shows the retained comment and linked replies, available author/date/resolution, and anchored text with its completeness limit. | Authorized native Word evidence from `.docx`, `.docm`, or `.dotx` |
| Open workbook preview (separate from annotation evidence) | Opens worksheet data independently; the preview is not presented as the cited reviewer text. | Successfully authorized workbook evidence, not Word comments |

Source access and the inspected document version are rechecked when evidence
opens. An unavailable historical reference stays unavailable rather than choosing
a newer comment at the same cell. See
[Inspect Excel data, comments, and structure]({{ '/guides/inspect-excel-workbooks/' | relative_url }}).
Word comment evidence uses document anchors rather than invented page/cell
locations. An absent resolution flag remains unavailable, not automatically
unresolved. See [Review and edit orchestration plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }}).

## Conversation list

### Sidebar color mode

Implemented in version: **0.261.459** (`application/single_app/config.py`).

The button above your account cycles **Light -> Dark -> Custom -> Light** when
you have saved a custom palette and your administrator allows custom modes.
Its label identifies the next mode: **Custom mode** uses the palette icon from
Settings. Otherwise the button switches only between Light and Dark.
Switching away retains your custom colors, so you can return to them without
reopening Settings. The same action is available in collapsed and mobile
navigation. **Match system** remains available in Settings.

### Account-menu interface switch

Implemented in version: **0.261.449** (`application/single_app/config.py`).

**Switch to modern UI** or **Switch to classic UI** saves your account's preferred
interface and opens the corresponding page, preserving the active conversation
where supported. It is available only when administrators allow both interfaces.
If saving fails, the page stays open and the menu explains the error.

{% include media.html src="reference/chat-controls-conversation-list.png" alt="Conversation list showing selection actions and the new-chat button." title="Conversation list" capture="Capture the conversation list with selection actions and the new-chat button visible. Redact conversation titles and user names." %}

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| `pin-selected-btn` | Pins the selected conversations so they stay prominent in the conversation list. | Use it when a project, incident, or recurring workflow needs to stay easy to find. | Always available |
| `hide-selected-btn` | Hides selected conversations from the normal feed without deleting them. | Use it to reduce noise while keeping conversations recoverable from hidden/history views. | Always available |
| `delete-selected-btn` | Starts deletion for selected conversations. If archiving is enabled, deletion can archive instead of immediately removing records. | Use it when old conversations should no longer appear in your active workspace. | Always available |
| `export-selected-btn` | Opens the export flow for selected conversations. | Use it when you need an offline copy for handoff, records, review, or migration. | Always available |
| `new-conversation-btn` | Creates a fresh chat thread and resets the active conversation context. | Use it when a new task should not inherit previous context, documents, or agent state. | Always available |

### React V2 conversation references and queued handoffs

Implemented in version: **0.261.381** (`application/single_app/config.py`, Refs #1835).
In the V2 interface, your own private conversations can be referenced as bounded
evidence with `~` or delegated a follow-up AI turn with **Send To Conversation**.
Shared and group conversations are excluded so private thread content is not
implicitly widened across audiences.

The row menu layout was updated in **0.261.406**: management actions come first,
reuse actions follow **Export**, and **Delete** or **Leave** has its own separation.
All rows use the same text size and weight. Menus open above low rows when needed
and float outside the scrolling sidebar.

| V2 control | Purpose | Availability |
| --- | --- | --- |
| `~` conversation shortcut | Opens the private conversation picker in the V2 composer, plan editor Ask AI, and workflow Ask AI, inserting a `~[Title]` token backed by a conversation ID. | V2 chat composer and Ask AI editors |
| Use in this chat | Attaches the selected private conversation to the active composer as a reference. Disabled for the currently open source or a collaborative destination. | Eligible private conversation row menu in V2, below Export |
| Copy reference | Copies a portable reference token for pasting into another composer without changing the open draft. Clipboard failures display an error. | Eligible private conversation row menu in V2, below Export |
| Send to conversation | Opens a review dialog that sends an instruction and bounded source reference to another private conversation and starts AI work there, queueing in FIFO order when the destination is busy. | Private conversation row menu in V2, below Export |
| Cancel handoff | Stops a queued or in-flight handoff from its outgoing status card without removing existing destination history. | Outgoing handoff status card |

See [Reference and send between conversations]({{ '/guides/reference-and-send-conversations/' | relative_url }})
for source selection, handoff review, and the private-conversation boundary.

## Conversation header and status

### Workbook citation preview

Implemented in version: **0.261.408** (`application/single_app/config.py`).
Workbook citations show the selected worksheet and table/range independently
from their originally cited passage.

| V2 control | Purpose | Availability |
| --- | --- | --- |
| Workbook worksheet tabs | Select a worksheet with mouse or Arrow/Home/End keys; the selected identity remains visible even when two sheets have identical values. | Enhanced workbook citation with multiple sheets |
| Table | Chooses one independently detected/named table instead of applying one header to the whole sheet. | Selected sheet has multiple tables |
| Previous records / Next records | Loads a bounded page rather than rendering the entire dataset. | Spreadsheet/CSV citation preview |
| Go to record | Navigates to a one-based data-record position; worksheet row labels preserve physical source coordinates. | Spreadsheet/CSV citation preview |
| Retry preview | Retries a failed selection without relabelling previously loaded data as the failed sheet/table. | Preview load failure |
| Cited workbook evidence / Cited CSV evidence | Shows the original cited extraction passage, not a new passage inferred from preview navigation. | Cited passage is available |

See [Inspect Excel workbooks]({{ '/guides/inspect-excel-workbooks/' | relative_url }}).

### Conversation details

{% include media.html id="slide-conversation-details" %}

Open the conversation's **Details** to inspect its recorded scope and state,
associated documents, model or agent attribution, and any available summary.
These are conversation-level facts: a linked document does not establish that
every answer used it. Inspect the selected reply's sources for answer-specific
evidence. See [Conversation details]({{ '/features/conversation-details/' | relative_url }}).

### React V2 document-source picker

Implemented in version: **0.261.395** (`application/single_app/config.py`).
The main composer's **Documents** panel lists personal, group and eligible
public workspaces individually. Search narrows the workspace directory and
document results together by workspace name, document title/filename or tag.
It does not search document contents.

| V2 control | Purpose | Availability |
| --- | --- | --- |
| Search all documents | Searches every accessible workspace, including public collections, within the conversation's scope lock. | Main personal-chat composer |
| Choose sources | Combines selected workspaces, individual documents and workspace-specific tags as an additive union. | Main personal-chat composer |
| Workspace directory | Browses matching documents without changing selections; collapses above results on phones. | Documents panel |
| Search documents | Filters both columns; editing the query returns browsing to all matching workspaces. | Documents panel |
| Load more workspaces / Load more documents | Pages each list independently without losing existing selections. | When another page is available |
| Turn off / clear | Removes selected sources and disables document search for the draft. | Documents panel |

Fresh chats keep document search off. Old public-only launches become selected
public workspace chips rather than a separate aggregate-public mode.
See [Uploading and managing documents]({{ '/guides/upload-and-manage-documents/' | relative_url }}).

### React V2 workspace scope lock

Implemented in version: **0.261.448** (`application/single_app/config.py`).
A conversation locks itself to the workspaces behind its first grounded reply, and the
**Documents** picker then lists only those workspaces. V2 shows that lock and, where it is
allowed, lets you unlock it or lock it again, so a conversation that locked to the wrong
workspace does not have to be abandoned. A conversation that has not used a workspace
document yet has no lock to show.

| V2 control | Purpose | Availability |
| --- | --- | --- |
| Padlock beside the conversation title | Shows whether the workspace scope is locked or unlocked and opens the lock dialog. Its label states both, such as "Workspace scope is locked. Review or unlock it." | A conversation that has used workspace documents |
| Workspace scope row in **Details** | Lists the locked workspaces beside a **Locked** or **Unlocked** chip, with **Unlock scope…**, **Lock scope…** or **View details**. | Same |
| Locked-scope note in **Documents** | Says why only some workspaces are listed and offers **Manage** or **Details**. Selecting it closes the picker and opens the dialog. | A locked conversation |
| Unlock scope / Lock scope dialog | Says what the lock does and which workspaces it covers, then applies the change at once. If the server refuses, the change is undone and the reason appears in the dialog. Locking warns that sources already added from other workspaces must be removed before you send. | The owner of a personal conversation, or anyone who can post in a shared one. Unlocking also needs [`enforce_workspace_scope_lock`]({{ '/admin/chat/' | relative_url }}) to be off |
| Read-only scope dialog | Explains why nothing can be changed: the administrator enforces the lock, only the owner or people who can post may change it, or no workspace has been recorded to lock to. | Whenever the change is not allowed |

Unlocking keeps the list of workspaces, so locking again returns to the same set. See
[Lock workspace scope in chat]({{ '/guides/lock-workspace-scope/' | relative_url }}) for the
steps. The control's rules are written up in
`docs/explanation/features/V2_CONVERSATION_SCOPE_LOCK.md`.

### React V2 document-evidence status

Implemented in version: **0.261.388** (`application/single_app/config.py`).
When recorded document evidence is partial or missing, **View sources** below
the answer opens the answer's source outcomes and relevant next steps. Yellow
indicates partial evidence; red indicates that no supporting document evidence
was returned from the searched sources, not that the information cannot exist.
Unavailable and pending sources stay distinct from no matches.

| V2 control | Purpose | Availability |
| --- | --- | --- |
| Evidence status / View sources | Opens per-answer evidence outcomes without a generic warning paragraph dominating the answer. | Recorded degraded document-evidence outcome |
| Sources evidence details | Explains what evidence was returned, which sources could not be checked, and what the user can try next. | Message inspector Sources tab |
| Documents evidence indicators | Shows the inspected answer's source outcomes separately from documents actually cited in answers. | Conversation Documents pane |

Unknown historical metadata and ordinary non-grounded chat do not become
missing-evidence warnings. Suggested next steps do not automatically search
another workspace or grant broader access. Copying preserves a short material
limitation notice. See
[Message details and sources]({{ '/features/message-details/' | relative_url }}).

### React V2 sign-in recovery

Fixed/Implemented in version: **0.261.338** (`application/single_app/config.py`).
When a request confirms that your SimpleChat app session needs sign-in, one
notice appears above the current page. The chat and unsaved composer or
schedule-form draft stay open; nothing is sent or saved again automatically.
An ordinary connection failure or Microsoft 365 consent request does not by
itself trigger this notice.

| V2 control | Purpose | Availability |
| --- | --- | --- |
| Sign in again (opens a new tab) | Opens the existing SimpleChat sign-in flow without navigating away from unsaved work. | Confirmed app-session expiry |
| Check sign-in | Checks the signed-in account without repeating the failed operation. After successful same-account recovery, choose the original action again. | Session-recovery notice |
| Reload SimpleChat | Reopens the app after an account change instead of applying another account's settings to the existing chat. Copy unsaved text before reloading. | Recovery detects a different account |

Returning to the tab or coming back online also permits a bounded sign-in
check. If the check cannot confirm sign-in, the notice stays visible.
**Reconnect Microsoft 365** remains specific to a real Microsoft 365 action;
a failed background outgoing-action lookup does not add an M365 banner to
an unrelated conversation.

### Agent credential recovery

Fixed/Implemented in version: **0.261.429** (`application/single_app/config.py`).
Recovery button presentation updated in version: **0.261.430**.
Guided recovery implemented in version: **0.261.431**.
When an agent cannot use its embedded connection credentials, the chat error
explains that the agent needs updating. This is separate from entering your own
credentials for a shared action.

| Control or guidance | Purpose | Availability |
| --- | --- | --- |
| Guided recovery / Update agent credentials | Step 1 opens the affected agent's **Model & connection** settings in a new tab. Step 2 explains how to return and select **Retry** on your message, or start a new conversation. | A failed agent-credential request, and the server confirms current edit permission for that exact personal, group, or global agent |
| Contact a group owner | Explains who can repair a shared group agent when your current group role, governance policy, or group status does not permit editing. | Group-agent credential failure without edit permission |
| Contact a site administrator | Directs users to an authorized administrator instead of showing an unusable editor link. | Organization-wide agent failure without the Admin role, or unavailable personal authoring |

After an authorized editor saves the replacement, return to chat and deliberately
retry the message. Opening the editor or saving the agent never replays the failed
request automatically. Editor entry and saving still recheck permissions.
There is no in-chat agent-secret form or email notification.
The two steps sit side by side on larger screens and stack on phones. Users
without edit permission see **Request an update**, with the appropriate contact
guidance, instead of an editor button.

The comfortable chat layout uses the same 720-pixel maximum reading column for
messages and the composer at the default text size. **Wide** retains its
full-width layout; mobile message and composer margins remain aligned.

See [Update agent credentials]({{ '/guides/workspace-agents-and-actions/' | relative_url }}#update-agent-credentials-after-a-security-update).

### Personal action credential cards

Fixed/Implemented in version: **0.261.333** (`application/single_app/config.py`).
A shared Yamcs action can request the invoking user's personal identity for a
service or proxy slot. The card appears only when that authorized action needs
credentials; it is not an ordinary chat message or a generic follow-up question.

| Control | Purpose | Availability |
| --- | --- | --- |
| Personal identity | Selects a compatible identity you own, or exposes the dedicated inputs for saving a new one. | Pending credential request |
| Replace credentials in this personal identity | Updates the selected identity's authentication after checking its own revision, without editing the shared action. | Selected personal identity with a current revision |
| Save and continue | Saves the requested personal identity and resumes the blocked work without resending the question or replaying completed operations. | Pending credential request with required inputs |
| Continue | Resumes an already-saved request after its current status has been recovered. | Ready credential request |
| Cancel blocked work | Cancels the outstanding credential request rather than continuing with missing credentials. | Pending or ready credential request |
| Reload requests | Reads current request state after a save/continuation conflict or transport error. Unsaved secret inputs are not recovered. | Credential request load/recovery error |

Shared-conversation routing was fixed in **0.261.348**. These cards are private
to the invoking participant even when the eventual answer is shared. Each
participant can use their own authorized personal agents, not another person's
agents or identities. **Reload requests** becomes **Checking requests...**
and is disabled during its check. An empty list shows no credential notice;
session/access errors are distinguished from a failed request-state check.

Credential values go directly to the credential API, never the composer,
model, or shared transcript. See [Use your own credentials with a shared action]({{ '/guides/personal-action-credentials/' | relative_url }}).

The conversation details dialog includes a paginated **Microsoft 365 sharing
and analysis acknowledgements** section. It shows the recorded source, decision,
effective duration, and approval reference without exposing credentials or
private profile preferences.

### Unavailable assigned actions

Fixed/Implemented in version: **0.261.347** (`application/single_app/config.py`).
Classic and V2 chat identify actions that a selected local agent cannot load
before starting its response. The request remains unsent until you choose;
the dialog lists affected capabilities and explicitly discloses when none of
the assigned actions can be used.

| Control | Purpose | Availability |
| --- | --- | --- |
| Cancel / choose another agent | Keeps the current request unsent, so you can change the agent instead of accepting reduced capabilities. | Action-loading decision |
| Recheck | Tests loading again after configuration has been corrected. | Action-loading decision |
| Continue without these actions | Authorizes one request without the listed failed actions, not a saved change or permission bypass. | Action-loading decision |
| Open action in a new tab | Opens the existing editor for the action's actual owning scope without leaving chat. | Current action-management permission |
| Notify owner/admin | Sends a deduplicated, safe in-app failure report to the responsible owner/managers/administrators. | Currently authorized failed action |
| Preserved unsent message | Lets you inspect the private pending question before deciding to send it. | Recovery dialog or retained notice |
| Recheck and send preserved request | Starts a fresh availability check of the retained unsent request; healthy restoration alone never sends it. | Retained recovery notice |

Sign-in, personal credential, and Microsoft 365 approval controls remain
separate. These decisions do not replay earlier calendar/email operations.

### React V2 navigation on narrow screens

Fixed/Implemented in version: **0.261.323** (`application/single_app/config.py`).
On screens narrower than 768 pixels, **Open navigation** in the header opens
the existing navigation and conversation history as a drawer. No icon strip
occupies chat width while the drawer is closed. **Close navigation**, Escape,
or the shaded backdrop closes it and returns focus to the opener. Choosing a
destination or conversation also closes it without changing the desktop preference.

| V2 control | Purpose | Availability |
| --- | --- | --- |
| Open navigation | Reaches conversations, workspaces, account, support, and theme controls without permanently narrowing the page. | Mobile page header |
| Start a new chat | Resets the current draft/conversation using the same behavior as the rail's New chat. | Mobile chat header |
| Conversation actions | Opens an anchored overlay of people, details, documents, contents, and plan controls offered for this conversation, without expanding the header. | Mobile header with an active conversation |
| Chat tools | Opens the existing model, agent, capability, and reasoning controls; when orchestrating, the collapsed summary includes approval mode. | Mobile composer |

Attachment, voice when enabled, and Send/Stop remain beside **Chat tools**.
The tools disclosure does not clear selected options or change capability gates.

Since **0.261.325** (`application/single_app/config.py`), the mobile conversation
header stays one horizontal band. **Start a new chat** and **Conversation actions**
remain direct icons; the latter opens above the page content. Choosing an action
closes the overlay before opening its panel. Escape closes it and returns focus
to **Conversation actions**; tapping outside also dismisses it.

Conversation drawers overlay the chat below the wide-desktop breakpoint rather
than leaving the message pane too narrow to read. **Close panel** returns to the
chat; wide result tables keep their scrolling inside the table.

### React V2 conversation list scrolling

Since **0.261.236**, the V2 navigation rail on the chat page scrolls as one panel
between **New chat** and the theme and account controls. As you read down the
conversation list, the navigation and any **External Links** or **Custom Pages**
groups move up out of view. **Search chats** stays right under **New chat**, along
with the selection actions when conversations are selected. The list gets nearly
the whole rail, which matters most on shorter screens or with several links
configured. Scroll back up to reach the navigation again. The collapsed icon strip
and other pages don't scroll this way.

### React V2 notification bell

Since **0.261.195**, the V2 navigation rail has a notification bell beside the
application's name. It shows the unread count, or a dot when the rail is collapsed,
and opens a panel where you can follow, mark read, or dismiss notifications without
leaving the chat. Since **0.261.323**, narrow screens keep one bell in the page
header rather than duplicating it inside the drawer. Since
**0.261.236**, a workflow alert that needs attention pops up from the bell as well.
See [Manage notifications]({{ '/guides/manage-notifications/' | relative_url }}).

### React V2 reading new messages

Fixed/Implemented in version: **0.261.318** (`application/single_app/config.py`).
A completed incoming message opens at its beginning when you are caught up.
AI replies continue following the latest line while they stream, then return to
the beginning of the completed reply so you can read downward.

Scrolling up takes priority: your position stays unchanged as other people
write or an AI reply grows and finishes. **New messages**, with a down arrow,
appears above the composer when new content arrives while you are looking earlier.
Activate it to open the **newest message at its beginning**, not at its last line.
The indication clears, even if that message is too long to fit on screen.
Scrolling back to the bottom resumes live following.

| V2 control | Purpose | Availability |
| --- | --- | --- |
| New messages (down arrow) | Shows that new content arrived while you were reading earlier messages and takes you to the beginning of the newest rendered message or live reply. | Appears when there is new content to reach in the open conversation. |

This is separate from the classic `scroll-to-bottom-btn`, whose behavior is unchanged.
See [Reading incoming messages]({{ '/guides/collaborate-in-a-conversation/#reading-incoming-messages' | relative_url }}).

### Foundry sign-in requests

From version **0.261.093**, when a called Foundry agent needs delegated sign-in
or consent, the chat error notice offers **Sign in or grant Foundry access**.
The link opens an authenticated, same-app preparation request before redirecting
to Entra, so the OAuth callback receives the required scopes even when the error
arrived during streaming. After granting access, send the message again.

{% include media.html src="reference/chat-controls-conversation-header.png" alt="Conversation header with title actions, scope lock, workflow activity, contents, and document buttons visible." title="Conversation header" capture="Capture the conversation header with title actions, scope lock, workflow activity, contents, and document buttons visible. Redact conversation title." %}

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| `workflow-activity-btn` | Opens the workflow activity view associated with the current conversation when a workflow run is linked. | Use it to inspect workflow progress, failures, and generated activity without leaving the chat context. | Always available |
| `conversation-info-btn` | Opens conversation details for the active chat. | Use it when you need ownership, timestamps, participants, or other conversation-level facts. | Always available |
| `conversation-contents-toggle` | Opens the conversation contents drawer for navigating messages and artifacts. | Use it in long chats when jumping to a section is faster than scrolling. | Always available |
| `conversation-documents-toggle` | Opens the used-documents drawer for files and sources referenced by the conversation. | Use it to audit what grounded an answer or to get back to a cited source. | Always available |
| `header-scope-lock-btn` | Shows that the conversation search/document scope is locked and opens the scope-lock modal. | Use it to confirm why a chat is constrained before asking broader questions. | Always available |
| `confirm-scope-lock-toggle-btn` | Confirms a scope-lock change from the scope-lock modal. | Use it when you intentionally want to lock or unlock the conversation scope after reviewing the warning. | Always available |

The V2 interface draws the same workflow activity control as an icon in its conversation header. Its scope-lock control is described under [React V2 workspace scope lock](#react-v2-workspace-scope-lock). These controls exist only in V2, so they are not part of the generated inventory above, which is taken from the classic chat page.

| V2 control | What it does | Why you would use it | Available when |
| --- | --- | --- | --- |
| Open workflow activity (activity icon) | Opens the [Workflow activity page]({{ '/guides/view-workflow-activity/' | relative_url }}) in a new tab for the workflow that made this conversation, at `/v2/workflow-activity` with the conversation, workflow and scope carried in the address. | Follow a running workflow's timeline beside the chat, or see what a finished run did, without leaving the conversation. | The conversation was made by a workflow, and `allow_user_workflows` is on for a personal workflow or `enable_group_workspaces` is on for a group workflow |

## Chat tools and composer

### Guided follow-up questions (V2)

Implemented in version **0.261.411** (`application/single_app/config.py`).
Orchestration and interactive local agents can collect necessary facts as a
focused question set. Single-select suggestions, multi-select checkboxes, and
custom input avoid forcing an answer into an unsuitable empty field.

| Control | Behavior | Use it for |
| --- | --- | --- |
| Next / Back and question steps | Navigate the set without sending answers or calling a model. Required answers must be valid before advancing. | Work through related decisions while retaining your draft in this tab. |
| Write my own | Opens custom text only for open questions; it replaces a single suggestion or accompanies multiple selected answers. For a question that takes several answers, write one per line; the question states how many it needs (from 1.0.224). | Give an answer not represented by the suggestions. Closed enums remain constrained. |
| Add context or a file | Reveals the existing rich editor with authorized references, uploads, and saved prompts. | Explain an answer or identify a source without replacing a required closed choice. |
| Review answers / Edit | Shows the complete set and returns to a chosen question. | Correct assumptions before anything is sent. |
| Use these answers | Submits the full set once and continues the saved request. | Resume planning or local-agent work; not approve outgoing operations. |
| Continue without answers / Cancel | Declines without forwarding draft content, or abandons the request. Completed actions are not undone. | Make refusal explicit rather than hiding a pending decision. |
| Minimize / Show questions | Hides or restores a local-agent interview without answering it. | Keep conversation context visible while deciding. |
| Continue saved work / Refresh saved status | Continues already accepted answers, or checks an existing continuation rather than replaying it. Once an orchestrated run is working on your answers again, this card leaves the screen and the run's plan card shows the progress (from 1.0.314). | Recover after a connection loss. |
| Stop / Stop saved work | Targets the active saved standalone request, including while its provider is waiting. Orchestration keeps its run-level Stop control. | Stop remaining work without repeating or undoing completed operations. |

See [Answer an agent's follow-up questions]({{ '/guides/answer-agent-questions/' | relative_url }}).
Foundry-backed agents and classic chat retain their existing behavior. Unsent
drafts are not written to persistent browser storage and can be lost on refresh.

### React V2 model, agent, and prompt search

Implemented in version: **0.261.395** (`application/single_app/config.py`).
The **Model**, **Agent**, and **Prompt** pickers always include a search field,
even with one available item. Their fields use the same visual treatment as
**Documents** and stay visible while the results scroll. On phones, open
**Chat tools** first; in Orchestrate, open **Manual controls** when available.

| Picker | What search matches | Example |
| --- | --- | --- |
| Model / Orchestration model | Displayed and underlying model names, plus available publisher/provider labels. | Search `OpenAI` or `Anthropic` for a vendor, or `Grok` or `Llama` for a model family, even when the displayed name is customized. |
| Agent | Displayed name, description, and scope label. | Search `forecast` to find an agent whose description covers financial forecasting. |
| Prompt | Name, description, and scope label, not the full saved prompt body. | Search `triage` to find reusable wording described as an incident checklist. |

Matching ignores case and surrounding whitespace. Clearing the search restores
the original list; filtering never changes the active selection or saved model.
Reopening a picker starts with an empty search. The field receives focus, arrow
keys move into results, and Enter selects a focused result, not a chat send.
The existing `/` prompt shortcut remains available in the message editor.

Vendor matching uses configured public metadata, not guesses about custom
OpenAI-compatible APIs. Models without publisher information remain searchable
by their known names and meaningful provider labels. See
[Prompt, model, agent, and reasoning selectors](#prompt-model-agent-and-reasoning-selectors).

### Source lookup failures and retry

Fixed/Implemented in version: **0.261.347** (`application/single_app/config.py`).
**Documents** and `#` suggestions search filename and title without requiring
generated metadata. Public results are filtered before paging, so older
matching files are not hidden behind unrelated recent uploads.

If documents or tags cannot load for one source, the menu names that source.
Results from the other sources remain selectable. **Retry sources** repeats
lookup without changing selected references, saved directory visibility, or
the public search scope. A failed lookup is not shown as an ordinary empty match.
Cancelling or superseding a query does not replace a newer query's results.

### React V2 public document search scope

Implemented in version: **0.261.310** (`application/single_app/config.py`).
Public discovery corrected in version: **0.261.373**.
Source selection updated in version: **0.261.395**.

Open **Documents** in the main composer; in Orchestrate, use
**Manual controls → Documents** when available. **Choose sources** lists
eligible public workspaces individually alongside personal and group sources.
Select the intended public workspace, document, or tag chips to keep the request
focused there. Selections are additive: also selecting a whole workspace does
not narrow it to the separately selected document.

**Search all documents** can include accessible personal, group, and public
knowledge within the conversation's scope lock; it is not a public-only mode.
V2 does not use classic **Visible for chat** preferences to hide eligible sources.
Classic retains those independent preferences.

Legacy **Chat with all public** launches become selected public-workspace chips,
not a separate aggregate-public picker mode. Wait for the sources to load.
**Retry sources** retries a failed load; **Choose other sources** opens the
picker instead. An empty public selection is reported rather than silently
searching another scope. New ordinary chats start with document search off.
Source selection does not grant access or override the workspace lock. See
[Use public workspaces]({{ '/guides/use-public-workspaces/' | relative_url }}).

Microsoft 365 agents can pause for a source-sharing or deeper-analysis decision.
The local approval dialog offers only the durations permitted by the action.
The same request is available in **Approvals** and notifications; declining a
source keeps unrelated tools available. See [Microsoft 365 data and approvals]({{ '/guides/microsoft-365-conversation-data/' | relative_url }}).

**Connect Microsoft 365** appears on a paused request when the selected source
needs delegated sign-in or consent. It opens Microsoft's authorization flow
for that request's sources and returns to the same conversation to resume it.
It does not send you to Profile, approve data sharing, or create a workflow
Run as binding. Connection failures stay visible in the request instead of
being presented as a model answer that no documents exist.

{% include media.html src="reference/chat-controls-composer-tools.png" alt="Message composer with quick tools, upload controls, URL review, web search, and send button visible." title="Chat tools and composer" capture="Capture the message composer with quick tools, upload controls, URL review, web search, and send button visible." %}

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| `image-generate-btn` | Adds image-generation intent to the chat flow so the assistant can create images from the prompt. | Use it for visual concepts, mockups, illustrations, or generated imagery rather than text-only answers. | [`enable_image_generation`]({{ '/admin/ai-models/' | relative_url }}) |
| `search-documents-btn` | Opens the grounded search panel for searching workspace documents from chat. | Use it when the answer should come from personal or group workspace content instead of general model knowledge. | [`enable_group_workspaces`]({{ '/admin/workspaces/' | relative_url }})<br>[`enable_user_workspace`]({{ '/admin/workspaces/' | relative_url }}) |
| `choose-file-btn` | Lets you select a supported local file and starts chat upload processing for the conversation. | Use it when the file is the immediate subject of the conversation and you do not want to visit Workspace first. | [`enable_chat_file_uploads`]({{ '/admin/workspaces/' | relative_url }}) |
| `upload-btn` | Adds the selected upload to the chat after file selection. | Use it to confirm an upload before asking questions about that file. | [`enable_web_search`]({{ '/admin/knowledge/' | relative_url }}) |
| `search-web-btn` | Discovers public sources through Foundry Grounding with Bing Search or V2 Microsoft Web IQ. Web IQ can add relevant admin-approved news, image, and video discovery. | Use it for current events and external evidence. Only current-message-derived queries leave the search boundary. Text-only media keeps descriptions/source links without previews; With media permits selected answer cards. | [`enable_web_search`]({{ '/admin/knowledge/' | relative_url }}) |
| `create-chat-link-btn` | Creates a compact opaque link for the current agent or model, one whole workspace or explicit documents, and the model reasoning effort. | Use it to share a repeatable chat starting configuration through plain-text email. The URL does not grant access. | Available when one runner and one workspace-level or explicit-document source selection are available |
| `chat-link-create-btn` | Creates the configured launch link after a creator selects its lifetime. | Use it after reviewing the runner, workspace, document count, and expiry. | Available from the chat-link dialog |
| `chat-link-copy-btn` | Copies the created plain-text launch URL. | Use it for email or another message; selection fallback supports manual copy when clipboard access is denied. | Available after link creation |
| `chat-link-revoke-confirm-btn` | Confirms revocation of the selected creator-owned link. | Use it when a shared URL should stop launching for all recipients. Existing conversations remain. | Available from the active-links list |
| `chat-link-start-normal-btn` | Removes a failed one-shot link marker and starts an ordinary chat. | Use it when the linked setup is unavailable or not authorized and you want to continue without the link. | Available on a failed link launch |
| `url-access-btn` | Opens review for URLs pasted into the message so they can be inspected by the chat flow. | Use it when pasted links should be fetched or reasoned over instead of treated as plain text. | [`enable_url_access`]({{ '/admin/knowledge/' | relative_url }}) |
| `source-review-btn` | Starts Deep Research so SimpleChat can inspect search results and linked source pages within configured crawl limits. | Use it for research tasks where source review and evidence collection matter more than a quick answer. | [`enable_source_review`]({{ '/admin/knowledge/' | relative_url }}) |
| `send-btn` | Sends the current composer message to the selected model or agent. | Use it once the prompt, files, scope, and optional tools are ready. | Always available |
| `scroll-to-bottom-btn` | Jumps the message pane to the newest message when you are scrolled upward. | Use it to return to an in-progress response or the latest turn. | Always available |
| `chat-mobile-tools-toggle` | Opens the mobile tools panel containing quick actions, voice controls, and selectors. | Use it on smaller screens when desktop toolbar controls move into the offcanvas panel. | Always available |
| `chat-tutorial-btn` | Launches the guided chat walkthrough. | Use it when onboarding users or when you want a reminder of the main chat workflow. | Always available |

## Microsoft 365 outgoing action cards

Since **0.261.324**, newly prepared Orchestrate email cards appear beside the
originating request as soon as the draft is saved, then beneath its final reply.
**Ready to review — not sent** means preparation succeeded, not that delivery
occurred. A later reporting failure keeps the prepared card available and remains
a separate failed run result. Reload restores placement from saved action references;
the authorized conversation list remains a recovery fallback after interruption.
Older unlinked actions are not matched to messages by date or subject.
Opening, refreshing, or approving a plan does not send a manual draft; use the
existing owner-only Send/Cancel controls.

Implemented in version: **0.261.038** (`application/single_app/config.py`).
Manual and delayed email/invitation tools display a saved review card separately
from the agent's text and citations. Cards remain available after reload and
through **Approvals** and workflow activity.

| Control | Purpose and limits |
| --- | --- |
| Send | Sends a manually prepared message or invitation after checking the current owner, permissions, and reviewed revision. |
| Send now | Claims an eligible delayed action before its scheduled delivery. It is not a retry for an uncertain remote outcome. |
| Cancel | Stops an unclaimed delivery without mailbox authentication. It leaves Outlook drafts and does not recall sent messages. |
| Edit (V2, 0.261.325) | Opens the complete owner-only manual-review draft, with email recipients/subject/body or calendar attendees/time/timezone/location/body and the existing Teams option. It is unavailable for shared viewers, timed delivery, or claimed/terminal actions. |
| Show More / Show Less (V2) | Expands an overflowing body beyond its first five rendered lines; short bodies need no toggle. HTML prose and links pass through the locally vendored sanitizer. Full shortened bodies require an authorized server read. |
| Ask AI & history (V2) | Suggests changes to the current draft's editable fields and shows persistent saved revisions and AI turns. Nothing is sent; proposals need review and Save. Mobile exposes Draft and Ask AI & history panels. |
| Apply suggestion (V2) | Reuses an unsaved suggestion from persistent history in the working copy. Only changed fields still matching the suggestion's original values are applied; newer edits are kept. Applying does not save or send. |
| Save changes (V2) | Persists direct or AI-assisted edits against the displayed version and refreshes the card. Conflicts keep the working copy for review; reloading fetches the latest saved material. |
| Undo this change / Load older history (V2) | Undo reverts fields still holding that revision's values without overwriting later edits; Save is required. History loads in bounded server pages, remains across reopening, and ends on send/cancel. |
| Full review | Loads the complete owner-only body when the initial preview is truncated. Send stays unavailable until that detail is loaded. |
| Reconnect | Renews sign-in and returns to the same saved card. It does not resend the agent request or automatically confirm the action. |
| Refresh | Retrieves current server state after an interrupted request or a change in another tab. It never sends merely by refreshing. |

Only the data owner receives send/cancel controls and private body/recipient
details. Shared viewers get a read-only summary. The countdown is informational;
loading an overdue card never submits a send. Check Outlook before preparing a
replacement when delivery has an unknown outcome. Immediate operations keep
their existing tool-result receipts without a second Send button.

For new draft-send emails, Send submits the actual Outlook draft. Its link is
**Open draft in Outlook** before Send and **Open sent message in Outlook** only
when the sent copy is verified; propagation delay leaves the link pending.
Older retained-draft actions keep their compatibility behavior and explicitly
label the retained draft. **Accepted for sending** means Microsoft 365 accepted
the request; recipient delivery is not confirmed. **Do not send a retained draft
again.** A calendar link points to its created event. Review editing was
implemented in **0.261.325** (`application/single_app/config.py`). See
[Microsoft 365 Email]({{ '/reference/actions/m365-email/' | relative_url }}).

The React V2 chat draws the same card with the same controls, under the reply that
saved it, including while that reply is still streaming. A saved action whose reply
is not on screen appears in a **Microsoft 365 outgoing actions for this
conversation** section, which also offers **Load more
outgoing actions** and **Refresh outgoing actions**. A notification about a saved
action opens its conversation and scrolls to the card. See
[Review an email or meeting before delivery]({{ '/guides/microsoft-365-conversation-data/#review-an-email-or-meeting-before-delivery' | relative_url }}).

## Reply sources and tool outcomes (V2 interface)

Fixed/Implemented in version: **0.261.365** (`application/single_app/config.py`).

Open **Show sources** beneath an assistant reply to inspect the evidence recorded
for that reply, separately from what the assistant says in its answer. Tool and
web evidence is available as soon as the stream finishes, without reopening the
conversation. Ordinary and orchestrated answers use the same evidence handoff.

{% include media.html id="slide-message-details" %}

Message-level details describe the selected reply rather than the whole
conversation. Read recorded attribution, capability use, source references,
and limitations together. **Show reasoning** exposes recorded processing
activity, not the model's hidden chain of thought or a guarantee that its
conclusions are complete or correct.

| Existing control | What it shows | Why you would use it |
| --- | --- | --- |
| Show sources | The reply's recorded document, web, tool, and Microsoft 365 evidence; the accessible name includes a count when evidence exists. An empty panel says the response did not cite any sources. | Check whether an answer has supporting evidence rather than relying on plausible prose. |
| Tool-call disclosure in Sources | Recorded operation label, arguments, result when available, execution outcome, and error when recorded. A failure without a result still shows its arguments and error. | Distinguish an executed operation's result from a failed request or the assistant's description of what it intended to do. |
| Show reasoning | The reply's recorded reasoning activities, including failed tool activity when execution recorded a failure. | Understand the progression of work without treating reasoning text as proof of a tool result. |

The tool disclosure says **Tool call succeeded**, **Searched: nothing
returned**, **Tool call failed**, or **Outcome not recorded** according to the recorded execution outcome.
**Searched: nothing returned** means the call worked and the service answered that what was asked
for was not found: a search that matched nothing, or a file or record that isn't there.
A wrong address can get the same answer from a service, so check the arguments when
you expected a result.

{% include media.html src="reference/chat-controls-tool-call-outcomes.png" alt="The Tool calls list in Sources with three calls: one marked Tool call succeeded, one marked Searched: nothing returned with the line The call worked, and one marked Tool call failed with its error." title="Tool call outcomes" capture="Capture the Tool calls list in Sources with a call that succeeded, one that found nothing and one that failed. Use synthetic tool names and arguments." %}

An answer can end with **What was checked for this answer**, since **1.0.425**. The
application writes these lines from its own records, in chat and in a workflow's reply:

| Line | What it means |
| --- | --- |
| **Searched: nothing returned** | The search or read worked and the source had nothing for it. |
| **Not checked**, with a reason | The search was not made or did not finish, so the answer cannot say what is there. Ask again, or check that source yourself. |
| The source states the date | The date a page gives in its own published details. |
| The search service answered without naming a source | The answer was given the service's text, with no page to check it against. |
| The source did not say how current its data is | Nothing came back, and the source gave no date, so newer items may be missing. |

An error any action returns is recorded as a failed invocation, even when the
action returns an error object instead of raising an exception. A read that the
service answered with "not found" is not a failure and keeps its result. A
successful response can contain business fields named `error`, `status_code`,
or `success`; those field names alone do not classify the execution.

Opening Sources does not rerun a tool. Missing citations are not reconstructed
from model prose, and blocked/safety replies do not expose suppressed evidence.
Previously recorded incorrect success values are not rewritten by this fix, and a
"not found" call saved before 1.0.330 still says **Tool call succeeded**.

An exported conversation gives the same outcome for each tool call: the words in
Markdown and PDF, and an `outcome` value of `returned`, `not_found` or `failed` in
JSON. In the classic interface, select a tool under a reply to see its outcome.
See [Message details and sources]({{ '/features/message-details/' | relative_url }}).

## Microsoft 365 citations and Open online

Implemented in version: **0.261.303** (`application/single_app/config.py`).
Source cards and Outlook opening refined in version: **0.261.305**.

When an answer uses SharePoint or OneDrive files, emails or calendar events
through a Microsoft 365 action, in chat with an agent or in an orchestrated
answer, it cites each item like a workspace document. Email and event lists
always use one numbered line per item, with times in your browser's time zone.

| Control | What it does | Why you would use it | Availability |
| --- | --- | --- | --- |
| Microsoft 365 citation chip (V2 interface) | Shows the file name, or an email's or event's subject, with an icon for the kind of item, where the answer cites it. | See at a glance which file, message or meeting a statement came from. | Any Microsoft 365 Email, Calendar, SharePoint Online or OneDrive action |
| Source card (V2 interface) | Opens from a chip in a readable light/dark dialog with contained keyboard focus. A file shows its location, modified date and size; an email its sender, received time, read state, importance and preview; an event its time, place and organizer. An item no longer on the message says the source is no longer available. | Check the item before opening it, without leaving the conversation. | Same as the chip |
| Open in SharePoint, Open in OneDrive, Open in Outlook (V2 interface) | Opens the item where it lives, in a new tab, with your own sign-in. Shown only for an `https` link that Microsoft 365 supplied. | Read the whole file, message or meeting, which a citation only points to. | Same as the chip |
| SharePoint & OneDrive, Email and Calendar (Documents drawer, V2 interface) | List every cited item, and every file whose content was read for an answer, with a secondary line (location and modified date, sender and received time, or time and place). Only the conversation owner sees them. | Get back to a file, message or meeting the conversation used without scrolling to the answer that cited it. | Same as the chip |
| Open online (Documents drawer, V2 interface) | Opens a listed SharePoint or OneDrive file in a new tab. There is no download. | Return to a file from the conversation's source list. | Same as the chip |
| Open in Outlook (Documents drawer, V2 interface) | Opens the specific recalled email or calendar event in Outlook on the web, in a new tab. A missing or unsafe URL produces no link. | Read the complete message or meeting from the conversation's source list. | Same as the chip |
| Microsoft 365 in Sources (V2 interface) | Lists a reply's Microsoft 365 items in the message's **Sources** panel, with **Open online** for files and **Open in Outlook** for emails/events, and marks items the reply read but did not cite. | Audit everything a reply drew on, not only what it cited. | Same as the chip |
| Microsoft 365 citation link (classic interface) | Shows the cited item's title as a link that opens it in SharePoint, OneDrive or Outlook, or as text when no link was recorded. It never opens the workspace citation viewer. | Open a cited item from the classic chat. | Same as the chip |

An **Open in Outlook** link works only for the mailbox owner. File links follow
SharePoint and OneDrive permissions. A saved record without an online URL keeps
its details; the source card explains that its link is unavailable. Recall the
item again to capture current details and a Graph URL if available. History is
not rewritten. See
[Microsoft 365 data and approvals]({{ '/guides/microsoft-365-conversation-data/' | relative_url }}).

## Generated image editor

From version **0.261.107**, the image editor uses the selected global image model's
provider-qualified capabilities, not the text-chat model or the application's cloud.

| Control or state | What it does | Why you would use it |
| --- | --- | --- |
| Region selection | Sends a transparent PNG mask with the current image when the model/API supports uploaded masks | Guide a change to a particular area; masks are not pixel-exact preservation guarantees |
| Reference-image editing | Sends the current image and an instruction without a mask | Refine an image with supported MAI, FLUX, GPT Image, or direct OpenAI image-tool operations |
| Whole-image regeneration | Generates a replacement from the prompt instead of sending the current image as a reference | Start over or apply generation-only rendering options |
| Model-specific rendering controls | Offers only the selected profile's dimensions, quality, and background options | Avoid sending GPT-only parameters to another provider |
| Provider/cloud and capability information | Explains which service and image operations are selected and where availability is unknown | Distinguish an approved commercial endpoint from the cloud hosting SimpleChat |
| Unavailable model state | Disables new inference while retaining revision-history access | Review or restore an existing image without requiring a working generation service |

Unsupported or stale masks/options are rejected rather than silently changed into a
different operation. See [Generate images]({{ '/guides/generate-images/' | relative_url }}).

## Chat attachments (V2 interface)

Fixed/Implemented in version: **0.261.368**
(`application/single_app/config.py`).
File paste and drag-and-drop work in normal chat, not just in Image reference mode.
These gestures use the existing attachment controls and do not add another upload setting.

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Attach a file | Opens the picker for a supported local file and queues its upload. | Add a source you have not already stored in a workspace. | [`enable_chat_file_uploads`]({{ '/admin/workspaces/' | relative_url }}) and the existing upload role policy |
| Paste into Message | Attaches supported images or files exposed by the browser's clipboard event. Ordinary text still pastes at the cursor. | Ask about a screenshot or copied file without opening the picker. | Same as Attach a file |
| Drop onto Message | Uploads supported files dropped on the message box without replacing the text already written. Text-only drops remain text. | Bring a file into the question directly from another window. | Same as Attach a file |
| Attached files | Shows each file's upload, processing, ready, or failed state, with local thumbnails for browser-renderable images. | Check that the intended source is ready before sending. | Same as Attach a file |
| Retry / Remove attachment | Retries a failed attachment or removes it from the draft without clearing the question. Removal does not delete an already uploaded copy. | Recover from an upload failure or correct an accidental attachment. | Same as Attach a file |

Clipboard file availability depends on the browser and source application. Copied paths,
links, and HTML images are not automatically uploads; use **Attach a file** when the browser
does not expose a file. The same file-type and size limits apply to every attachment method.
Image mode retains its separate reference-image restrictions. See
[Upload documents in chat]({{ '/guides/upload-documents-in-chat/' | relative_url }}).

## Uploaded and reference images (V2 interface)

From version **0.261.192**, images you upload are shown in the conversation and can be sent to
the image model as visual references. These controls exist only in the V2 interface, so they are
not part of the generated inventory above. See
[Generate images]({{ '/guides/generate-images/' | relative_url }}) and
[Upload documents in chat]({{ '/guides/upload-documents-in-chat/' | relative_url }}).

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Uploaded image card | Draws an uploaded PNG, JPG, BMP, or TIFF image in the thread at the image's own size, the same way a generated image is drawn, shows **Processing image…** until the workspace is ready, and opens the full-size viewer when selected. HEIC is drawn only in Safari. Since **0.261.210**, its actions appear when you point at or tab to the image, as a generated image's do. | See what was asked about instead of a file name, and check that the right picture was attached. | [`enable_chat_file_uploads`]({{ '/admin/workspaces/' | relative_url }})<br>[`enable_user_workspace`]({{ '/admin/workspaces/' | relative_url }}) |
| Show sources (uploaded image) | Since **0.261.210**, opens a panel under the upload showing what ingestion extracted from it: the engine that read it and why, the AI vision analysis (description, objects, visible text, contextual analysis), the title and summary from metadata extraction, and the indexed text that search and chat read. It warns when nothing from the file was indexed. | Check what the assistant can actually know about a picture before relying on its answers, or find out why an image is not being cited. | Same as Uploaded image card |
| Message details (uploaded image) | Since **0.261.210**, shows the diagnostics recorded for the upload message in the same panel. | Confirm which conversation and workspace the upload belongs to. | Same as Uploaded image card |
| Open file preview | Opens **Uploaded file** with the same extraction results as **Show sources**. Before **0.261.210**, a workspace-backed upload showed **File content not found** here. | Read the extraction in a larger view. | Same as Uploaded image card |
| Cited image | Since **0.261.210**, a citation of an image opens the image with **What was extracted from this image** beneath it: the passage the assistant was given, including any recognized text and the image's description. | See why an image was cited, since a picture has no page to point to. | [`enable_enhanced_citations`]({{ '/admin/chat/' | relative_url }}) |
| Attach a reference image | With **Image** on, uploads, pastes, or drops a PNG, JPG, BMP, or TIFF picture that is sent to the image model with your prompt. HEIC is refused with a conversion hint. | Base a new image on a real picture: your house, your face, or a map. | [`enable_image_generation`]({{ '/admin/ai-models/' | relative_url }}) and an image model that can use references |
| Documents (in Image mode) | Lists only workspace images, most recent first, and adds the ones you pick as references. Search by name to reach an older image. | Reuse a picture already stored in a workspace without uploading it again. | Same as Attach a reference image, plus a workspace |
| Reference count | Shows how many references are attached and how many the image model accepts, for example **2 / 10 reference images**, or explains why references are unavailable. | Stay within the model's limit before sending. | Same as Attach a reference image |
| Use as reference | Adds an uploaded or generated image from the conversation to the next image request and turns **Image** on. Also offered in the full-size viewer. The reference is dropped if you open another conversation. | Iterate on an earlier result or reuse an upload without attaching it again. | Same as Attach a reference image |
| Edit on an uploaded image | Opens the image editor as **Create image from reference**. You describe a change, optionally select a region on masking-capable models, and select **Create new image**. The upload itself is never changed. | Make a new version of your own picture, such as a watercolor of a photo. | Same as Attach a reference image |
| Reference images on a sent message | Shows thumbnails of the references a message used, under **Reference images**. | Confirm which pictures shaped a generated image when you revisit the conversation. | Same as Attach a reference image |

Shared conversations don't offer reference images. In Orchestrate, attached and referenced images
are offered to planned image steps instead of being sent directly.

## Ask AI in editors (V2 interface)

From version **0.261.200**, the **Ask AI** tab of the diagram, chart and image editors and the
**Ask planner** tab of the plan editor share one conversation thread. Your message joins it the
moment you send it, so you can see the request running instead of waiting on a full input box.
These controls exist only in the V2 interface, so they are not part of the generated inventory
above. See [Generate images]({{ '/guides/generate-images/' | relative_url }}) and
[Review and edit orchestration plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }}).

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Send (Enter) | Moves your message into the thread and clears the input at once, then asks for the change. Ctrl+Enter and ⌘+Enter also send, and Shift+Enter adds a line. Only one request runs at a time. | Describe a change to the item in front of you without adding messages to the main conversation. | The editor itself: any diagram or chart, [`enable_image_generation`]({{ '/admin/ai-models/' | relative_url }}) for images, and [`enable_chat_orchestration`]({{ '/admin/orchestration/' | relative_url }}) for plans |
| Working… | Stands in for the reply while the request runs, with the seconds elapsed. | Tell a slow request from a stuck one. | Same as Send |
| Cancel | Stops waiting for the reply. In the plan editor it also discards the pending change on the server. In the other editors a change the server had already started may still be applied; if it is, the editor recognises it as yours and shows the latest version. | Drop a request you no longer want, or one taking too long. | Same as Send |
| Retry | Sends a failed or cancelled message again. A change that had already gone through isn't made twice. | Recover from a dropped connection or a temporary error without retyping. | Same as Send |
| Edit and resend | Takes a failed or cancelled message out of the thread and puts its text back in the input. | Reword a request before trying again. | Same as Send |
| Character counter | Shows the message's length against the 2,000-character limit. Past the limit it turns red, says how much to remove, and sending is blocked. | Shorten a long request yourself, instead of losing its end to a silent cut. | Same as Send |
| Earlier changes to this image | Lists the recent instructions stored for the image, above the thread. The thread itself keeps only this visit's exchanges and isn't saved. | Recall what was already asked of the image. | [`enable_image_generation`]({{ '/admin/ai-models/' | relative_url }}) |

These inputs don't offer uploads, `/` saved prompts or `@` mentions; the main composer still does.
Only **Ask planner** offers `#` documents and tags, described next. The diagram, chart and image
editors don't.

### Documents and tags in Ask planner

From version **0.261.201**, you can point the planner at the documents and tags a plan should use.
Picked documents and tags limit the plan's document searches to what you picked, the same way chips
in the main composer limit a message's search. The server checks every pick for you when the
request arrives, so a document you can no longer read is refused rather than quietly dropped.

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| `#` in Ask planner | Searches the documents and tags you can read in your personal, group and public workspaces, and inserts the one you choose as `#[Name]` with a chip. Whole workspaces aren't offered. The arrow keys move through the list, Enter or Tab picks, and Escape closes the list without closing the editor. | Name the exact file the plan should work from, such as last quarter's pricing sheet, instead of hoping a search finds it. | [`enable_chat_orchestration`]({{ '/admin/orchestration/' | relative_url }}). A pick is accepted only from a workspace type that's turned on: [`enable_user_workspace`]({{ '/admin/workspaces/' | relative_url }}), [`enable_group_workspaces`]({{ '/admin/workspaces/' | relative_url }}) or [`enable_public_workspaces`]({{ '/admin/workspaces/' | relative_url }}) |
| Add context | Opens a search panel of the same documents and tags. A pick becomes a chip without changing your text. Escape closes the panel first and returns you to the input. | Pick several documents, or browse for one whose name you don't remember. | Same as `#` in Ask planner |
| Chips in the input | Show what the next request will carry. Removing a chip before you send means it isn't sent. | Drop a document you picked by mistake without rewriting the request. | Same as `#` in Ask planner |
| Chips in your turn | Show, under your message in the thread, the documents and tags it was sent with, as the server named them. | Check afterwards what the planner was given. | Same as `#` in Ask planner |
| Search notice | Appears under the planner's reply when that revision first limited the plan's searches to what you attached. | Know that the plan no longer searches everything you can read. | Same as `#` in Ask planner |
| Refused document or tag | A document that was deleted, is still processing, or is no longer readable by you, or a tag that no longer exists, fails the request before the planner runs. The reply names it by the label you picked, and the plan stays as it was. **Edit and resend** brings back your text and chips so you can remove it. | Fix a stale pick without retyping the request. | Same as `#` in Ask planner |

If the planner replies without changing the plan, your chips go back into the input with a note,
so you can send them again or remove them. At most 20 documents and tags can go with one request.

## Prompt, model, agent, and reasoning selectors

{% include media.html src="reference/chat-controls-selectors.png" alt="Toolbar selectors showing saved prompts, model picker, agent picker, reasoning, and voice-response toggle." title="Prompt, model, agent, and reasoning selectors" capture="Capture toolbar selectors showing saved prompts, model picker, agent picker, reasoning, and voice-response toggle." %}

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| `search-prompts-btn` | Shows the saved-prompt picker button for finding prompts available from enabled workspaces and agents. | Use it when you want a reusable prompt instead of typing instructions from scratch. | [`enable_group_workspaces`]({{ '/admin/workspaces/' | relative_url }})<br>[`enable_public_workspaces`]({{ '/admin/workspaces/' | relative_url }})<br>[`enable_semantic_kernel`]({{ '/admin/agents-actions/' | relative_url }})<br>[`enable_user_workspace`]({{ '/admin/workspaces/' | relative_url }}) |
| `prompt-dropdown-button` | Opens the searchable saved-prompt dropdown. | Use it to insert a prepared prompt for a common workflow, team standard, or public workspace task. | [`enable_group_workspaces`]({{ '/admin/workspaces/' | relative_url }})<br>[`enable_public_workspaces`]({{ '/admin/workspaces/' | relative_url }})<br>[`enable_user_workspace`]({{ '/admin/workspaces/' | relative_url }}) |
| `model-dropdown-button` | Opens the searchable model picker for the active chat. | Use it when you need a different approved model for cost, quality, modality, or policy reasons. | Always available |
| `enable-agents-btn` | Switches the chat toolbar toward agent selection when agents are enabled. | Use it when the task needs configured tools, instructions, or actions rather than a plain model response. | [`enable_semantic_kernel`]({{ '/admin/agents-actions/' | relative_url }}) |
| `agent-dropdown-button` | Opens the searchable agent picker. | Use it to choose a specialized agent with approved instructions, actions, documents, or governance scope. | Always available |
| `reasoning-toggle-btn` | Opens reasoning-effort controls for models that support configurable reasoning. | Use it when a hard planning or analysis task needs more deliberate reasoning, or a simple task should be cheaper/faster. | Always available |
| `tts-autoplay-toggle-btn` | Toggles automatic spoken playback for AI responses. | Use it for hands-free review, accessibility, or listening while working in another window. | [`enable_text_to_speech`]({{ '/admin/knowledge/' | relative_url }}) |

Since **0.261.104**, both interfaces use the selected model's declared reasoning
levels rather than guessing from its configuration ID. Unsupported saved choices
are adjusted visibly to a supported application default. For GPT-5.6 Luna,
Minimal becomes Low; None and XHigh remain valid choices. When support is unknown
or the parameter is unsupported, the request uses **Model default** instead of
advertising invented options. Explicit **None** is distinct from omitting the
parameter. Plans and answer metadata retain compatibility adjustments.

Since **0.261.137**, the V2 interface restores the model you last chose when you
return to chat, rather than the model that was selected when the page first loaded.
Orchestrate keeps its own model choice; see
[Orchestration approval](#orchestration-approval-v2-interface).

## Grounded search and document scope

{% include media.html src="reference/chat-controls-grounded-search.png" alt="Grounded Search panel with action, scope, document, tags, filters, and comparison controls visible." title="Grounded search and document scope" capture="Capture the Grounded Search panel with action, scope, document, tags, filters, and comparison controls visible." %}

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| `scope-dropdown-button` | Chooses the workspace scope used by grounded search, such as all accessible content, personal, group, or public workspaces. | Use it when the same question should be limited to a team workspace, public workspace, or personal files. | Always available |
| `document-dropdown-button` | Chooses the specific documents used by grounded search, analysis, or comparison. | Use it when you know which file or small document set should ground the answer. | Always available |
| `tags-dropdown-button` | Filters grounded search by document tags. | Use it to narrow broad workspaces to a topic, project, lifecycle stage, or classification. | Always available |
| `clearFiltersBtn` | Clears selected grounded-search filters. | Use it when a search is too narrow or you want to return to the full chosen scope. | Always available |
| `document-comparison-edit-btn` | Reopens comparison setup for source/target document selections. The child label `document-comparison-edit-btn-label` supplies the visible text. | Use it when the wrong source or target document was selected for Compare. | Always available |

### Inspect a cited source

{% include media.html id="slide-citations" %}

A citation connects a claim to recorded source material; it is not proof that
the answer reviewed an entire file or found every relevant fact. Standard
citations expose indexed passages. Opening an original through
[Enhanced Citations]({{ '/features/enhanced-citations/' | relative_url }})
also depends on configured storage and current source access.

## Saved Analyze results (both interfaces)

Implemented in version **0.261.109**. These response-specific controls appear in
classic chat and React V2 when an assistant message has a saved Analyze result.
Since **0.261.424** (`application/single_app/config.py`), open the response's
**Sources** control to read them instead of finding a separate analysis card
under every answer. Sources remains available for saved analyses with no
ordinary citations, zero records, or an unavailable-result explanation.
See [Read and discuss saved Analyze results]({{ '/guides/analyze-results/' | relative_url }}).

The answer remains the readable overview, even after a supporting export finishes.
The overview and download previews are not the full findings set. Ordinary
narrative requests such as “Explain the risks in these documents” do not require
a report schema, scoring setup, or configuration interview.

Since **0.261.398**, new orchestration replies may show several saved reviews
even when a later step failed. Each section is labelled by its producing step
and keeps its own validation notice and pages. Those plural results require
explicit selection before a follow-up; inspecting them does not complete the
failed answer or promote partial findings to complete input.

| Control or notice | What it does | Why you would use it | Available when |
| --- | --- | --- | --- |
| **Saved analysis** | Identifies the result inside Sources, with total saved findings, displayed-versus-total counts when expanded, separate source counts, and validation details. | Distinguish a readable overview or one page from the full saved findings set. | Sources is open and the assistant message carries a saved result; an unavailable result shows an explanation instead of result controls |
| **Analysis limitation / View sources** | Keeps a compact warning below the answer for partial, pending, unvalidated, invalid, or unavailable saved analysis. | Notice a material qualification without displaying processing details under every successful answer. | A saved result has a limitation; ordinary structural success does not add a warning |
| **Findings and limitations** | Expands accepted findings and any **Limitations and validation issues**, loading up to 25 complete records at a time. | Inspect details without downloading a file or displaying the whole result at once. | The saved result is available |
| **Previous findings** / **Next findings** | Reads the preceding or following page of the same saved result. | Review records outside the currently displayed range. A page's source count may be smaller than the result's total source count. | A corresponding page exists and the current page has loaded |
| **Evidence for finding …** | Loads that finding's saved supporting passages and any saved filename, page, or chunk location. The label includes the finding's identifier. | Understand what supports a finding without treating it as independently verified. | The finding has saved evidence references |
| **Ask about this analysis** | Selects this saved result for the next message and focuses the composer. | Ask for an explanation of these findings instead of another original-source pass. | The saved result is available |
| **View diagnostics (JSON)** | Opens a separate, bounded diagnostic-data response in a new tab; `next_offset` identifies further byte pages. | Audit processing details without mixing them into findings, reports, or model input. | The saved result is available and access through its conversation is confirmed |
| **Saved analysis selected.** | Shows the composer notice: “Explaining the saved analysis — not running a new pass over the original sources.” A completed result can select this context automatically. | Confirm what the next ordinary follow-up will discuss. | Saved-analysis context is selected |
| **Remove saved analysis context** | The accessible label of the notice's close button; removes the saved-result selection without deleting the result or draft. | Leave explanation mode before choosing a different task or source pass. | The saved-analysis composer notice is present |
| **Downloads** | Expands the existing generated-file cards and their format-specific actions, such as **Download CSV**. | Obtain a supporting output after reviewing the answer and findings. | The available saved result has generated outputs; existing output readiness and approval rules still apply |
| **Retry findings** / **Retry evidence** | Repeats a failed read of saved data, not the original analysis. | Recover from a temporary loading failure without requesting another source pass. | A findings or evidence request has a retryable loading error |

With the saved-analysis notice present, an ordinary follow-up explains saved data;
it does not invoke document Analyze/Search or Orchestrate source retrieval.
Removing the notice, starting or changing conversations, or explicitly choosing a
new source action clears that selection. Refreshing the message feed does not
override an explicit removal or new source choice in the open conversation.

**Structural checks passed.** does not establish factual correctness or
exhaustiveness. **Partial analysis**, **Validation pending**, **Validation failed**,
and **Not validated** remain distinct notices; execution completion does not turn
them into successful validation. Saved evidence and explanations do not imply a
new independent check of the original sources.

A completed native comment inventory can return zero comments and still support
a cited absence claim. Since **0.261.424**, that is not classified as missing
document evidence merely because the annotation count is zero. Incomplete
inspection and missing body-text evidence remain separate limitations. A
saved-finding count is not a native comment count.

Since **0.261.232**, these results, their evidence, derived explanations, and
original exports take their access from the originating conversation. A
contributing document being deleted, replaced, held, or no longer shared does
not withdraw already retained findings. Losing conversation access, masking the
associated message, or failing an integrity check can still make a result
unavailable. That notice must not be interpreted as zero findings. Already
explicitly published workspace copies retain the destination workspace's
permissions and lifecycle; saving a result in chat is not publication.

## Search within a conversation

{% include media.html src="reference/chat-controls-conversation-search.png" alt="Search-in-conversation modal with Search, Previous, Next, Clear Filters, and Clear History controls." title="Search within a conversation" capture="Capture the search-in-conversation modal with Search, Previous, Next, Clear Filters, and Clear History controls visible." %}

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| `performSearchBtn` | Runs the current search query against conversation content. | Use it to find a prior answer, pasted detail, citation, or decision inside a long conversation. | Always available |
| `searchPrevBtn` | Moves to the previous match in the conversation search results. | Use it to step backward through matches without closing the search panel. | Always available |
| `searchNextBtn` | Moves to the next match in the conversation search results. | Use it to scan every occurrence of a term or phrase in order. | Always available |
| `clearHistoryBtn` | Clears stored conversation search history. | Use it when old searches are no longer useful or should not appear as suggestions. | Always available |

## Export, fork, and delete dialogs

{% include media.html src="reference/chat-controls-export-fork-delete.png" alt="Conversation export, fork, and delete confirmation dialogs with navigation and confirmation buttons visible." title="Export, fork, and delete dialogs" capture="Capture conversation export, fork, and delete confirmation dialogs with navigation and confirmation buttons visible. Redact content." %}

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| `export-prev-btn` | Moves back to the previous step in the conversation export flow. | Use it to revise export choices before creating the output. | Always available |
| `export-next-btn` | Moves forward to the next step in the conversation export flow. | Use it to continue after choosing conversations and export options. | Always available |
| `confirm-fork-conversation-btn` | Confirms forking the conversation; `fork-conversation-button-label` supplies text and `fork-conversation-button-spinner` appears while the fork runs. | Use it when you want a separate branch of the same chat context for a different direction or experiment. | Always available |
| `confirm-delete-conversation-btn` | Confirms deletion for the active conversation. | Use it after reviewing the delete dialog and deciding the conversation should be removed or archived. | Always available |

## Collaboration and replies

{% include media.html src="reference/chat-controls-collaboration.png" alt="Collaboration dialog showing participant confirmation and reply cancellation controls." title="Collaboration and replies" capture="Capture the collaboration dialog showing participant confirmation and reply cancellation controls. Redact names and email addresses." %}

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| `collaboration-confirm-add-btn` | Confirms adding a participant to a collaborative conversation. | Use it when the selected person should join the shared conversation. | Always available |
| `collaboration-reply-cancel-btn` | Cancels the current reply-to-message state. | Use it when you started replying to a specific message but want the next message to be a normal conversation turn. | Always available |

## Voice input

{% include media.html src="reference/chat-controls-voice.png" alt="Composer voice input recording state with microphone, send recording, and cancel recording controls visible." title="Voice input" capture="Capture the composer voice input recording state with microphone, send recording, and cancel recording controls visible." %}

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| `speech-input-btn` | Starts voice input capture for speech-to-text in chat. | Use it to dictate longer prompts, work hands-free, or reduce typing. | [`enable_speech_to_text_input`]({{ '/admin/knowledge/' | relative_url }}) |
| `send-recording-btn` | Submits the captured recording for transcription and chat input. | Use it after recording a prompt you want SimpleChat to process. | Always available |
| `cancel-recording-btn` | Stops and discards the current voice recording. | Use it when you misspoke, captured background noise, or no longer want to send the dictated prompt. | Always available |

When live dictation is available, the message box stays in view and your words appear in it as you speak; you can click into the box and edit while you talk. The microphone button turns into a stop button: click it to finish, which sends the turn after a short countdown, as a recording does. Press **Esc** in the box to stop without sending, or click the small **x** beside the button to remove the dictated words and keep anything you typed. Without live dictation, the recording controls above are used. In the V2 interface the same controls sit in the composer's recording pill, and words still being recognized show in a lighter color until they are final.

## Context references (V2 interface)

These controls exist only in the V2 interface, so they are not part of the generated inventory above, which is taken from the classic chat page. They replace the classic scope, tags, and documents dropdowns with one list of what the next message is pointed at. See the [document-source picker](#react-v2-document-source-picker) for current selection behavior.

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Documents button | Opens the document-source picker. **Search all documents** uses accessible knowledge within the scope lock; **Choose sources** selects workspaces, individual documents, and workspace-specific tags. Selections add context chips without changing your message text. | Use it to pick what should ground an answer while keeping your question free of inserted document names. | Enabled workspace scopes and current access |
| `#` in the message box | Searches documents, tags, and workspaces and inserts the chosen one as `#[Name]`. This is the way to intentionally add an inline reference; an existing chip is reused. | Use it to name a document within a sentence, for example when comparing two contracts. | [`enable_user_workspace`]({{ '/admin/workspaces/' | relative_url }}) |
| Context chips | Show the next message's context above the message box, grouped by workspace and individually removable. Independently selected chips survive message edits, including deletion of a later inline mention. More than five collapse to per-workspace counts. | Use them to confirm what an answer will be grounded in and remove context without rewriting your question. | [`enable_user_workspace`]({{ '/admin/workspaces/' | relative_url }}) |
| Chat action on a tag | Opens the composer with that tag as a context chip and search filter, without inserting text. The message searches whatever holds the tag when it is sent. | Use it to ask questions of a whole grouping rather than of documents chosen one at a time. | [`enable_user_workspace`]({{ '/admin/workspaces/' | relative_url }}) |

## Shared conversations (V2 interface)

These controls exist only in the V2 interface, so they are not part of the generated inventory above, which is taken from the classic chat page. They make a conversation with several people and agents readable at a glance: who a message is for and which agents are working. See [Collaborate in a conversation]({{ '/guides/collaborate-in-a-conversation/' | relative_url }}) for invitations, permissions, and shared-file approvals.

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| `@` in the message box | Opens the mention menu. Picking a person or an agent removes the `@query` you typed and adds a chip above the message box instead of inserting the name. | Use it to address the message to people and ask an agent, without the names crowding the sentence you are writing. | [`enable_collaborative_conversations`]({{ '/admin/chat/' | relative_url }}) |
| Mention chips | Show who the message is for: any number of people and at most one model or agent. Picking a second agent replaces the first, and each chip has a remove button. When you send, the names are placed in front of the message, which is how the server, the classic interface and the assistant read them. A message of chips alone is sent as a ping. | Use them to check who will be notified and which agent will answer before sending. | [`enable_collaborative_conversations`]({{ '/admin/chat/' | relative_url }}) |
| Mention pills on a message | Show the agent that was asked and the people who were named as pills above the message text, with your own name highlighted. The `@Name` text is removed from what is displayed, including where a reply quotes the message; the stored message keeps it. | Use them to see at a glance who a message was for, the same way a reply shows what it answers. | [`enable_collaborative_conversations`]({{ '/admin/chat/' | relative_url }}) |
| Agent activity line | Shows one slim line at the end of the thread for each running request: which agent, who asked, how long it has been running, and what it is doing in plain words, such as "Looking up order status", "Asking Data Analyst" or "Writing the answer". Everyone in the conversation sees it, several can run at once, and it replaces the large "Thinking" bubble in shared conversations. | Use it to know an agent is still working, and on what, without the thread filling with placeholders. | [`enable_collaborative_conversations`]({{ '/admin/chat/' | relative_url }}) |

## Documents drawer (V2 interface)

These controls exist only in the V2 interface, so they are not part of the generated inventory above, which is taken from the classic chat page. The drawer's **Documents** tab gathers what a conversation used and what it produced, in personal and shared conversations alike, so a file or source is not lost in a long thread. See [Generated deliverables]({{ '/features/generated-deliverables/' | relative_url }}) for the distinction between a planned output and an available file.

Since **0.261.327**, workspace document cards show the title, a separate filename
when it differs, and a file-type icon using the same visual vocabulary as the
workspace document explorer. The source line says **Personal workspace**, or the
group/public workspace name when available; it never substitutes a workspace ID
for a missing name. Citation indicators and page/sheet locations remain available.
New Orchestrate answers retain readable source metadata even when Analyze or
Compare supplies document references without individual chunk citations. Existing
conversations are not backfilled. See [Conversation details]({{ '/features/conversation-details/' | relative_url }})
for recorded context and associated documents.

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Documents button badge | Counts the documents answers used plus every file and document the conversation produced, each once. Media is not counted. | Use it to see at a glance that a reply produced a file, even with the drawer closed. | Always available |
| Generated (Documents drawer) | Lists every file the conversation produced, in conversation order. That covers the files an orchestration plan rendered (CSV, Excel, Word, PDF, PowerPoint, Markdown, text, JSON, XML and YAML), exports and Analyze or comparison files a reply wrote, and documents agents created with the SimpleChat upload actions. A file that is still rendering, failed, or waits for a shared conversation owner's approval is listed with its status. **Download** appears once the file is ready, and only where the workspace's download rules allow it for an agent's document. Markdown and files that carry a preview open in place, and **Show in conversation** scrolls to the reply that produced the file. | Use it to download or reopen a file a reply made, such as a CSV export, without scrolling back through the thread to find its card. | Always available; agent documents follow [`allow_personal_workspace_file_downloads`]({{ '/admin/workspaces/' | relative_url }}) and [`allow_group_workspace_file_downloads`]({{ '/admin/workspaces/' | relative_url }}) |
| Media (Documents drawer) | Gathers every image, video and audio clip shown in the conversation, including signed links an action fetched from a remote service, grouped as **Images**, **Videos** and **Audio** with a count for each. Images and clips open one viewer that steps through all of them, with **Show in conversation** to scroll to the message. Recordings play in place and can be downloaded. | Use it to find a photo, clip or recording again in a long thread. | Always available |

## Generated file actions (V2 interface)

These controls exist only in the V2 interface, so they are not part of the generated inventory above, which is taken from the classic chat page. They sit on a generated-file card in the thread, beside **Download** and **View**, and carry over the classic card's **Add to Workspace** and **Create PowerPoint** buttons. Implemented in version **0.261.448** (`application/single_app/config.py`). The rules behind each control are written up in `docs/explanation/features/V2_GENERATED_ARTIFACT_ACTIONS.md`.

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Add to workspace | Opens a dialog that names where the file will be saved, then saves it as a workspace document. A personal conversation saves to your personal workspace. A group or public conversation submits the file to that workspace for approval, and a conversation that does not name its workspace lets you choose from your own. It is not offered while a background export is still running or while the file waits for approval. | Use it to make a generated report searchable and reusable in a workspace instead of leaving it inside one conversation. | [`enable_user_workspace`]({{ '/admin/workspaces/' | relative_url }}), [`enable_group_workspaces`]({{ '/admin/workspaces/' | relative_url }}) or [`enable_public_workspaces`]({{ '/admin/workspaces/' | relative_url }}) for the destination; your role in the workspace and its approval rules are checked by the server |
| Added to workspace / Pending approval | Replaces the button once the file is in your personal workspace or has been submitted to a group or public workspace. It stays while the page is open. | Use it to see at a glance which files have already gone, without a second copy being created by pressing again. | Same as Add to workspace |
| Check again | Replaces **Add to workspace** when the server could not confirm that the publication finished, and the card says so. Choosing it sends the same request, and the server answers with the existing publication rather than creating a second copy. | Use it after a message that the publication could not be fully confirmed. | Same as Add to workspace |
| Create PowerPoint | Builds a PowerPoint deck from a generated Markdown file and downloads it, showing a pending message while the slides are planned. The deck comes from the stored file, not from the reply's text. It is not offered on spreadsheet exports or in a shared conversation. | Use it to turn a generated outline or report into slides without copying it anywhere first. | Markdown files in your own conversations |

## Media in replies (V2 interface)

These controls exist only in the V2 interface, so they are not part of the generated inventory above, which is taken from the classic chat page. They keep a reply that returns many images and clips readable: two or more in a row show as tiles, three to a row, instead of one full-width card each. The viewer controls below enlarge the retained media without rerunning its source action.

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Gallery image tile | Opens the media viewer on that image, with the rest of the gallery a step away. The tile shows **Unavailable** when its link has expired. | Use it to look at a still or scan at full size without losing your place in the thread. | Always available |
| Gallery clip tile | Shows the clip's first frame and length. Pressing it plays the clip where it is, at tile size, with the browser's own controls. | Use it to glance at a short clip next to the text about it. | Always available; another host's clips need `CSP_MEDIA_SRC_ORIGINS` |
| View larger | Opens a clip in the media viewer, continuing from where it had reached in its tile. | Use it when a clip needs more detail than the tile shows. | Same as the clip tile |
| Media viewer: Previous, Next and arrow keys | Move through the images and clips in the gallery, or through every image and clip when opened from the drawer. The header shows the position, such as "3 of 15". | Use them to review a set of stills and clips in order without closing and reopening each. | Always available |
| Media viewer: View at actual size | Shows an image at its natural size, scrolling to pan; selecting the image does the same. | Use it to read a plate, a document or other fine detail. | Always available |
| Media viewer and recording: Download | Saves the image, clip or recording under the file name in its link. When its host does not allow a direct download, it opens in a new tab instead, where the browser can save it. | Use it to keep a copy of evidence outside the conversation. | Always available |
| Show in conversation | Closes the viewer and scrolls to the message the item appears in, highlighting it briefly. Offered from the Documents drawer. | Use it to read what an agent said about an image, clip or recording you found in the drawer. | Always available |

## Attached prompts (V2 interface)

These controls exist only in the V2 interface, so they are not part of the generated inventory above, which is taken from the classic chat page. A saved prompt picked in V2 is attached to the message you are writing rather than pasted into the box, so the two stay separate until you send. See [Saved prompts]({{ '/features/saved-prompts/' | relative_url }}) for reusable instructions and their scope.

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Attached prompt card | Sits above the message box carrying the prompt you picked, showing its name, workspace, and how many of its variables are still unfilled. The message box below stays yours to type in. | Use it to see what instructions the assistant is being given while you write the request itself, instead of scrolling through pasted text to find your own words. | [`enable_user_workspace`]({{ '/admin/workspaces/' | relative_url }})<br>[`enable_group_workspaces`]({{ '/admin/workspaces/' | relative_url }})<br>[`enable_public_workspaces`]({{ '/admin/workspaces/' | relative_url }}) |
| Expand on the card | Opens the scrollable prompt preview independently of the visible variable fields. | Use it to inspect the resolved instructions without hiding the fields you are completing. | Same as the card |
| Edit on the card | Turns the prompt text into an editable box and marks the card **Edited**, with a Reset that restores the saved wording. | Use it to adjust wording for one message. The change never reaches the saved prompt, so a one-off tweak does not alter it for everyone else using it. | Same as the card |
| Remove on the card | Takes the prompt off the message. | Use it when you have changed your mind. Nothing you typed is disturbed, because the prompt was never in the message box. | Same as the card |
| `/` in the message box | Searches your saved prompts and attaches the one you pick, consuming the `/query` token you typed. | Use it to reach a prompt by name while writing, without leaving the sentence. | Same as the card |
| Prompt card on a sent message | Keeps the prompt snapshot above your own words, with the same expandable, scrollable presentation after a reload. | Use it to see which instructions produced a reply without burying the actual question. | Same as the card |
| Insert variable | Explains built-ins and adds a custom field with an optional default at the cursor in either V2 prompt editor. | Use it to make a reusable template without memorizing placeholder syntax. | Same as the card |
| Find in knowledge / Fill missing fields | Retrieves values for one or all unanswered custom fields from selected knowledge. AI-filled values include Sources and Undo. | Use it to complete a prompt from document evidence instead of copying values between screens. | Same as the card; requires configured search and model services |
| Search all accessible knowledge for AI fill | Explicitly widens the variable lookup without changing the chat message's document selection. | Use it when the selected sources do not contain the value you need. | Same as knowledge fill |
| Unanswered-variable warning | Offers Review fields, Fill missing fields, or an explicit Send anyway that retains literal placeholders. | Use it to catch omissions while retaining control over whether to send. | Same as the card |

The variable picker, knowledge fill, and persistent card enhancements were implemented
in **0.261.096**. See [Use prompts in chat]({{ '/guides/use-prompts-in-chat/' | relative_url }})
for the complete workflow.

## Orchestration approval (V2 interface)

Fixed/Implemented in version: **0.261.341**
(`application/single_app/config.py`).
The **Orchestrate** on/off choice is remembered separately for each conversation
and signed-in account in this browser. Navigating away, reopening the thread,
or reloading does not intentionally replace that choice with another
conversation's mode. This browser preference is not a cross-device account
setting. A remembered mode cannot enable orchestration when the administrator
has made it unavailable.

This execution-mode choice is separate from the account-level approval and
model preferences below. A newly created conversation does not inherit a
different conversation's saved on/off choice.

Since **0.261.126**, Orchestrate has an **Orchestration model** picker.
**Auto - choose per step** asks the server to choose an authorized connected model
for each model-backed step; a specific model remains pinned. Planned and completed
steps show model attribution and the selection reason. This picker is distinct
from the **Auto** approval choice below. Ordinary V2 chat and classic chat remain
manual-only, and switching modes retains the normal-chat model. See
[Choose models for orchestration]({{ '/guides/model-catalog-routing/' | relative_url }}).

Since **0.261.137**, the picker sits in the normal model picker's place under
**Manual controls** instead of above the message box, so the toolbar keeps its shape
when Orchestrate is switched on. **Auto - choose per step** is the default wherever a
connected model has a catalog profile rated for general answering; otherwise a specific
model is used and Auto is not offered. Your choice, Auto or a pinned model, is saved to your
account, so it stays in place when you leave the chat, open a new chat, reload, or
sign in elsewhere. A model pinned here does not change the model normal chat uses.
When an administrator hides Manual controls, the picker is unavailable and Orchestrate
uses Auto (or the default model when Auto cannot be used), ignoring any saved pin.
Sending an orchestrated message waits until your saved choice has loaded.

In Orchestrate, selected Document Search, Web Search, Deep Research, and eligible
URL Access controls are positive requirements, not the complete list of permitted
tools. Unchecked controls are neutral. The planner may choose other enabled,
authorized capabilities, while selected documents, agents, workspaces, and filters
retain their intended constraints. Deep Research can be selected without also
selecting Web Search. Since **0.261.132**, **Image** works differently in Orchestrate:
rather than sending your prompt to the image model, it combines with every other
control and shapes the plan. Since **0.261.138**, Image is treated as a request for
images, which the plan generates as its own tasks when it runs. Suggested images
remain approval cards that generate only when you approve them.

Every Orchestrate request now invokes the planner, even a short question or
acknowledgment. The planner may choose a direct answer; no topic rule forces
research. See [Review and edit orchestration plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }}).

Account-level approval persistence was fixed in **0.261.101**. These controls appear
while Orchestrate is active and the administrator allows users to change approval
modes. The saved choice applies across chats and future visits; it does not alter
plans that already exist. An administrator can enforce the deployment default
without deleting your saved preference.

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Approval mode | Saves **Auto**, **After Ns**, or **Review** to your account without requiring a message to be sent. Auto runs the plan when ready, After Ns allows the displayed countdown to expire, and Review waits for explicit approval. | Keep the amount of review you want instead of choosing it again each time you return to chat. | `enable_chat_orchestration` and `chat_orchestration_allow_user_approval_override` |
| Retry loading approval preference | Loads your account preferences again after a failure, retaining the draft. Orchestration submission waits until the preference is known. | Recover without accidentally running a plan under a different approval mode. Ordinary chat remains available with Orchestrate off. | Same as Approval mode; shown after a preference-loading failure |

The composer reports an unsuccessful save rather than claiming the new mode was
remembered. Choose the mode again to retry. If no choice has been saved, the current
deployment default applies. See [Orchestration settings]({{ '/admin/orchestration/' | relative_url }}).

Since **0.261.212**, a plan that starts one of your saved workflows always waits for
you to approve it, whichever mode you saved. See **Workflow runs** below.

## Visuals in orchestrated answers (V2 interface)

Since **0.261.132**, an orchestrated answer can include the same visuals as ordinary
chat. You do not need a control for most of them; the planner and answer decide from
the request.

| Control or output | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Image (in Orchestrate) | Asks the plan for images and shows "Orchestrate will plan the images you ask for and generate them when the plan runs." while it is on. Each requested image is generated as a planned task, shown in the answer, and embedded in DOCX, PDF, or PPTX files when the file source uses it. Since **0.261.192**, pictures you attach, select, or add with **Use as reference** can be used as reference images for those tasks when the image model supports references. Suggested images remain approval cards generated only when you approve them. | Make sure a request that would benefit from pictures gets them, even when the wording does not say "image". | `enable_image_generation` and `enable_chat_orchestration` |
| Inline charts | Charts numeric results. When data comes from an action, the chart is drawn from the exact retrieved rows; long series show up to 200 points and keep each segment's highest and lowest value. | Plot telemetry, metrics, or other series without copying values into a prompt. | `enable_chat_orchestration` |
| Mermaid diagrams | Draws flows, architectures, sequences, and relationships the gathered information describes. | Get an editable, accessible diagram instead of a picture of one. | `enable_chat_orchestration` |

Saved Instruction memories shape these visuals. For example, "I don't like charts"
stops charts you did not ask for, and "make my diagrams red" styles the diagrams you
get. An explicit request in your current message still wins. Preferences saved as
facts are background context and may not be applied.

The exclusion must be chosen again for a later message. URL Access eligibility
uses the full resolved message, including attached prompts. Removing its URL
clears only that selection; other requirements remain intact.

## Inline follow-up questions (V2 interface)

Fixed/Implemented in version: **0.261.416**
(`application/single_app/config.py`).
Answered forms collapse to a compact status while planning continues. The
recoverable answer draft remains available if submission or replanning fails;
finishing an answer is not approval to execute the resulting plan.

Implemented in **0.261.096**. These controls appear when chat orchestration needs more
information before it can plan the request. They use the composer's editing capabilities
without adding another model, agent, or execution toolbar. See
[Chat orchestration]({{ '/features/chat-orchestration/' | relative_url }}).

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Suggested choices | Uses radio buttons for one choice and checkboxes for several. File suggestions retain actual source identities rather than just filenames. | Choose the intended options quickly, while retaining the ability to supply a different file for a file question. | `enable_chat_orchestration` |
| Inline answer / Additional details | Accepts text, `#` references, and `/` saved prompts. An optional answer can accompany selected choices. | Explain a qualification or supply missing context without starting another chat message. | `enable_chat_orchestration`, with the existing workspace and prompt permissions |
| Attach a file | Uploads a supported file for this answer and shows its processing state. | Supply a source omitted from the original request, whether tabular or another supported file type. | `enable_chat_orchestration`, `enable_chat_file_uploads`, and the existing upload role policy |
| Upload Retry / Remove | Retries an unsuccessful attachment or removes it from the answer without discarding other selections. Removing a reference does not delete an already uploaded file. | Recover from upload failure or correct a mistaken selection before continuing. | Same as Attach a file |
| Clear suggested selections | Clears chosen file suggestions without clearing the answer editor. | Use your own referenced or uploaded file when none of the suggestions is right. | `enable_chat_orchestration` |
| Back / Next / Finish | Keeps each page's answer while navigating; Finish submits the answers for the same request and waits for required answers and ready uploads. | Complete a multi-question clarification without losing drafts or continuing with unfinished files. | `enable_chat_orchestration` |
| Decline / Cancel | Sends no answer text, selected references, or attached-prompt metadata. | Decline to provide the requested information or abandon the current answer. | `enable_chat_orchestration` |

## Plan editing (V2 interface)

Implemented in **0.261.102**. These controls refine an unexecuted orchestration
plan rather than editing the main chat message. See
[Review and edit orchestration plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }}).

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Review | Opens the plan drawer with step details, source narrowing, and optional semantic-review choices. | Inspect the proposed sources, checks, and work before approving. | `enable_chat_orchestration` |
| Edit | Opens the full-screen plan editor and holds the plan for manual approval, stopping its countdown. | Change the proposed approach before it runs. | Same as Review; the plan must not have started |
| Ask planner | Sends a change request to the planner for a validated revision, or answers its scoped clarification. Since **0.261.201**, the request can carry `#` documents and tags; see **Documents and tags in Ask planner** above. | Add a permitted step, remove work, or refine the task without duplicating the main conversation. | Same as Edit; existing capability and source permissions apply |
| History and restore | Shows previous plan versions and creates a newly validated current version when restoring one. | Return to an earlier approach without deleting later history. | Same as Edit |
| Run after editing | Executes the saved current revision only after explicit approval. Closing the editor does not approve it. | Start the work once its steps and sources match your intent. | Same as Edit; no revision or clarification may be pending |
| Run task switch (Gather / Reason / Render plans) | Skips or restores an eligible task without deleting its declared inputs or outputs. Required producers identify their consumers and cannot be silently disabled. | Remove independent work, or learn which consumers must change through Ask planner first. | A Gather / Reason / Render plan that has not started; the final-response step cannot be disabled |
| Prepared output schema | Expands the server-declared schema for a named structured result. | Check the intended shape before approving composition; this is a retained result, not a download. | A Gather / Reason / Render task with an output schema |
| Semantic review: Auto / On / Off | Auto attempts review against the request and supplied content. Since **0.261.418**, eligible context-only prose can recover from a checker error after required checks pass; genuine content findings are not bypassed. On remains strict when administration permits review. Off skips optional review, not output validation or access/safety checks. | Keep useful checking without making a broken optional checker block a simple draft, or require completed review with On. | Editable V2 content-preparation step, since **0.261.416** |
| Server file format reference | Shows only a supplied shared export catalog, including source kinds and profiles. Its option-rule and default-limit disclosures are read-only. | Check the server's format descriptions before requesting a validated planner revision. | A Gather / Reason / Render view with a server-provided catalog; absent otherwise |
| Load server file format reference | Retrieves the shared catalog using the selected plan's authorized run context. A failed read leaves formats unadvertised. | Inspect available format descriptions when they were not included with the current view. | A Gather / Reason / Render plan view without a loaded catalog |
| Reference image chips (Generate image tasks) | Since **0.261.192**, lists the pictures a planned image will be based on, each with a thumbnail and name. In Review, removes a reference from the task or restores it; with every reference removed, the image is generated from its prompt alone. | Check that the plan uses the right pictures, such as the photo of your house, before it runs. | `enable_chat_orchestration` and `enable_image_generation`, with an image model that can use references and **Image** on when you attached the pictures |

Fixed/Implemented in version: **0.261.418**
(`application/single_app/config.py`).
Completed plan checks name their basis: your supplied text, gathered information,
both, or the request itself. **Required output format validated** does not imply
completed semantic review. Optional checker-error recovery is recorded in plan
details without adding a skipped-review notice to the chat. Older reports do not
gain invented source attribution or checking history.

Version-aware inspection was implemented in **0.261.127** (Refs:
microsoft/simplechat#1509; `application/single_app/config.py`). Gather / Reason /
Render are roles, not global phase buckets: consecutive groups preserve the
server's actual dependency order, including repeated roles. Plans created by an earlier orchestration version show the stable message that they can't be opened or rerun. Named input descriptions identify the producer,
output, and whether partial data is allowed. The server remains authoritative
for binding compatibility, capability admission, source access, and limits.

## Message Retry and attempt history (V2 interface)

As of **0.261.470** (`application/single_app/config.py`), message action bars
stay visible in browsers that do not support hovering. Other browsers still
reveal the bar when you hover over a message or focus one of its actions with
the keyboard. Choose **More actions** to open its menu; it does not open on
its own.

Implemented in version: **0.261.317** (`application/single_app/config.py`).
Use **Retry** when you want another answer to the question you are viewing,
including an edited question. It reuses that attempt's saved model or agent,
prompt, sources, and options; changing the composer does not change the retry.
Unavailable selections are refused rather than silently replaced.

The previous answer disappears immediately while **Preparing retry**, then
**Thinking** or **Planning**, appears beside the same question. Earlier answers
stay in **Previous attempt** / **Next attempt** unless you deleted them. A refused
preparation restores the previous answer without adding an attempt. After
preparation succeeds, a failure belongs to the new attempt: returning to an older
successful answer hides that failure, and returning to the failed attempt shows
it again. **Stop** retains available partial text.

Updated in version: **0.261.430** (`application/single_app/config.py`).
For ordinary chat and Responses, Stop addresses the exact submitted attempt,
including before generation starts. An accepted stop prevents that attempt from
later publishing a successful completion; stopping upstream computation after
dispatch remains best effort. A completion committed first stays complete.
An unconfirmed stop preserves visible text and asks you to check saved work
instead of claiming success. Saved partial replies retain their interruption
status after reload. Provider or transport interruptions are not labelled
“Stopped by you.” Leaving a conversation still detaches the V2 reader rather
than canceling generation.

Retry still works from a surviving question after deleting its answer. Retrying
an earlier question does not delete or regenerate later messages, and those later
messages are not used to answer the earlier question.

For an orchestrated question, **Retry** creates a **fresh plan requiring review**,
even when normal approval is Auto. **Approve and run the plan** starts that new
plan only after your approval. It does not reuse execution approvals, restore
checkpoints, or undo actions that an earlier run completed. Finish or stop a live
or waiting execution before regenerating its plan.

Use **Retry from failed step** below when you want checkpoint recovery instead.
A prepared message retry that has not started offers a notice to select **Retry**
to continue the same saved preparation. Reloading does not start a new generation
or automatically execute an orchestration plan. Historical requests without
complete saved inputs explain how to review a new request in the composer.

## Orchestration failure recovery (V2 interface)

Fixed/Implemented in version: **0.261.416**
(`application/single_app/config.py`).
Quiet activity presents compact progress rather than operational diagnostics.
Expand it or inspect the plan to see preparation and checking separately.
An eligible checker-only retry uses the retained candidate and correction
allowance instead of regenerating the composition. Checking that remains
unavailable does not release an unchecked answer. **Stop** stays in the composer;
saved status and technical diagnoses remain in run inspection.

Implemented in **0.261.105**. A failed run keeps an explanation in the conversation
and Run view instead of silently cancelling the answering step. Recovery uses the
saved effective plan, not the current composer selections or a new planner call.

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| A finished step's card | Since **1.0.255**, listed under a reply that has no answer. Opens the saved result of a step that finished, such as an agent's reply or an analysis report. Nothing runs again. | Read the work that did finish without asking again. | A personal conversation, a request that ended with no answer, and current access to what the step read |
| Retry from failed step | Creates a linked attempt that restores valid completed-step results and executes the incomplete work. | Recover after a failure without repeating successful plan steps or duplicating the question. | `enable_chat_orchestration`, current access, and recoverable saved checkpoints. For an attempt with files, only when a failed file can't be retried on its own and no file is still being prepared (since **0.261.303**) |
| Use available information | Since **0.261.399**, creates a linked answer-and-narrative-file attempt from accepted saved findings, explaining unavailable information in the content. Source analysis and completed external operations are not repeated. | Get a useful answer from an older attempt that stopped at a complete-only narrative input, rather than retrying the same refusal. | The server has verified that only eligible narrative output work remains, with reusable checkpoints, current access, and no active or newer attempt |
| Confirm retry / Cancel | Confirms the possible external effects of retrying a failed agent/action, or dismisses the confirmation without executing it. Since **0.261.212** it also appears for a step that starts a saved workflow; its retry never starts the workflow twice, and links the run when the plan already started it. Since **0.261.304** it closes as soon as the retry starts, and it doesn't appear for a **Use an action** step that stopped for Microsoft 365 sign-in, approval or policy, which only reads data. It also doesn't appear for an action that only reads: Document Search, Yamcs and, from **1.0.249**, an OpenAPI action whose operations are all GET or HEAD. | Decide whether it is safe to repeat the failed step's internal tool activity. | A recoverable attempt that requires external-effect confirmation |
| Allow this time / Always allow for SharePoint (or OneDrive) / Quick read only | Since **0.261.304**, shown in the stopped message when a step needs the user's approval to read more of a SharePoint or OneDrive file than a quick read covers, with the amount it needs to read. Each choice saves the decision through the approvals API and continues the plan immediately. **Always allow** also saves the per-source preference; **Quick read only** answers from what fits and says what it left out. | Approve or decline deeper file analysis without leaving the conversation or retrying by hand. | A **Use an action** step stopped with `m365_approval_required` for extended analysis that the user can still decide; other approvals link to **Approvals** |
| Continue | Since **0.261.304**, continues a stopped plan whose Microsoft 365 approval was already decided, for example on the **Approvals** page. | Pick up the plan after deciding elsewhere, without a confirmation. | A recoverable attempt stopped for an approval that is no longer pending |
| Run prepared retry | Starts a recovery attempt that was already prepared but has not executed. | Continue after preparation was saved but execution was interrupted by navigation or connection loss. | An unstarted saved recovery attempt |
| Review saved attempt | Opens the selected attempt in the Plan/Run view. | Inspect the failure, completed steps, and remaining work without editing or rerunning history. | A saved orchestration attempt |
| View current attempt / View previous attempt | Opens a linked execution attempt rather than starting another one. Since **0.261.304**, a retried answer offers **View previous attempt** and **Review saved attempt** under **Message details** instead of an attempt notice below the answer. | Follow recovery history and avoid retrying an older attempt that already has a successor. | Linked recovery attempts |
| Check saved status | Reconciles the displayed state with the existing server execution, without running or retrying work. | Check a waiting computation, or find out whether work finished after connection loss. | A waiting attempt, execution-status error, or recovery-detail error |
| Stop execution | Requests server cancellation of the potentially active attempt. | Stop work even when it is waiting for retained computation or its stream was interrupted. | A waiting or interrupted connection with a tracked in-flight attempt |

Since **0.261.419**, restoring a durable waiting run does not replace the
composer's Send control with Stop when no reply is streaming. The run stays
tracked in the plan, where **Check saved status** and **Stop execution** remain
available. This does not approve or start another execution.

Steps restored from checkpoints show **Reused saved result**. Retry is always
manual, including when normal approval is Auto or timed. An older attempt cannot
create a competing retry after a newer attempt has been prepared.

New narrative answers and documents handle missing information normally: they
answer supported questions and explain the gaps without a partial-completion
error. **Results with limits** in Run details describes the underlying evidence,
not a failed answer or permission to treat a partial dataset as complete. Genuine
execution, verification, and file-publication failures still use their recovery
controls.

Since **0.261.304**, a retry's answer replaces the attempt it retried in the thread.
The earlier attempt stays saved for the record, but it is hidden, and it is left out
of what the model reads on later turns, out of conversation exports and out of the
**Documents** drawer. While a
prepared or running retry has no saved answer yet, the earlier attempt shows only
"A newer attempt of this plan exists." with **View current attempt**.

Since **0.261.127**, **Waiting for required results** keeps the same producing
attempt active. Reload and status checks do not execute it again, and waiting
does not expose a run-retry button or a completed-file link. File-specific
publication and retry controls require the server's separate output lifecycle.

Since **0.261.303**, an attempt that fails or is stopped as a whole while a step
is still pending, running or waiting shows that step as **Not finished** and the
deliverable it produces as **Not delivered**, instead of **Waiting for results**
or **In progress**. Nothing will finish that work in the ended attempt, so
**Retry from failed step** runs it again.

Stop requests cancellation on the server. A connection loss instead requires
checking the existing execution; it must not automatically start another one.
When a checkpoint or source is unavailable, the interface explains why recovery
is blocked rather than turning Retry into a full-plan replay. See
[Review, edit, and recover plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }}).

## Orchestration file outputs (V2 interface)

Implemented in **0.261.127** (Refs: microsoft/simplechat#1509;
`application/single_app/config.py`). These response and Run-view controls require
server-provided output lifecycle records; a planned filename or native waiting
state does not enable them.

| Control or state | What it does | Why you would use it | Available when |
| --- | --- | --- | --- |
| Check saved file status | Reads the same run's individual file states without starting work. | Recover current progress after navigation, reload, or a lost response, including when the run already reports partial completion or failure. | The server has advertised individual outputs |
| Retry file | Requests only the selected file from its retained source; producer tasks and sibling files are not replayed. | Recover an eligible file independently of files that already succeeded. | The server marks that failed file retryable under current access |
| Retry same request | Reuses the uncertain retry action's saved identifier instead of creating another action. | Confirm a file retry after a network or server error without duplicating it. | An unconfirmed action remains and the server still permits that file retry |
| Automatic retry scheduled | Shows the server's next retry time and automatic-attempt count/limit. | Distinguish backoff from a stalled browser; refreshing does not submit another attempt. | The file is awaiting a server-scheduled retry |
| Download | Uses the existing generated-artifact card and authorized chat download path. | Retrieve a committed file while other files are still pending or failed. | Matching committed artifact metadata is present and the file is available |
| Unavailable | Withholds that file's download and retry controls while retaining its recorded outcome and safe reason. | Understand a source-access, screening, or deletion restriction without losing unrelated ready files. | The server marks the output unavailable, or the run is no longer accessible |

Waiting, Rendering, Completed, Failed, and Cancelled remain distinct file states.
Automatic-attempt exhaustion alone never enables manual retry. Retry identities
survive reload in the same browser tab, but reloading never posts a retry or
reruns the original plan. An expired sign-in or a conflict requires checking
saved state before another request.

Since **0.261.303**, a failed file says why it could not be created, for example
that the results it uses can only be checked with your sign-in. File retries run
in the background, where that sign-in isn't available, so such a file offers
**Retry from failed step** instead of **Retry file**.

Generated-file history entries are informational, not uploaded-file previews or
download receipts. Unavailable history entries show a safe explanation and close
any cached preview. Empty TXT and MD files can still be downloaded; zero counts
do not make a completed file unavailable.

Restored access can return the original committed download on the next saved-status
check without rendering again. A network or server failure during a status check
keeps the last known progress and shows a refresh error, not a source-denial state.

## Workflow proposals (V2 interface)

Implemented in **0.261.207** (Refs: microsoft/simplechat#1547). When chat
orchestration proposes a personal workflow, a **Proposed workflow** card follows
the answer. The card is the only place a proposal appears: it isn't listed with
the answer's files, and nothing is created until you choose. See
[Create a workflow from chat]({{ '/guides/create-a-workflow/' | relative_url }}#create-a-workflow-from-chat).

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Instructions | Expands a task to show, as plain text, the full instructions it's given on every run. | Check exactly what the workflow will do before you let it run on its own. | `enable_chat_orchestration`, `allow_user_workflows` and `enable_chat_orchestration_workflows`, in a conversation that's private to you |
| Create & start | Creates the workflow and turns it on. | Start the recurring work when the card matches what you want. | Same as Instructions, while the proposal waits for a decision |
| Create paused | Creates the workflow turned off. | Review or adjust it in Workflows before it runs. | Same as Create & start |
| Create | Creates a manual workflow. It runs only when you start it from Workflows. | Keep a repeatable task ready without a schedule. | Same as Create & start, for a manual workflow |
| Edit | Opens the proposal in the workflow editor. Save creates the workflow as edited. | Change the name, schedule, tasks or runner before anything is created. | Same as Create & start |
| Deny | Declines the proposal after you confirm. Nothing is created. | Say you don't want this workflow. | Same as Instructions, until the proposal is decided or expires |
| Create again | Creates the workflow again, paused, after you deleted it. | Bring back a workflow you removed, from the same proposal. | Same as Instructions, until the proposal expires |
| Open workflow | Opens the created workflow in Workflows. | Run, edit or turn on the workflow the proposal created. | The workflow exists |
| Next run | Shows when the created workflow runs next, with the time zone's name, or **Due now** once that time has passed. | Know when the recurring work happens without opening Workflows. | The workflow exists and is turned on |
| Last run | Shows the newest run's status and when it ran, or **No runs yet**. A status V2 doesn't recognize reads **Status unavailable** rather than a guess. | See whether the workflow's latest run worked. | The workflow exists |
| Open latest results | Opens the newest completed or partly completed run in the workflow's run history. | Read what the workflow last produced. | The workflow has a completed or partly completed run |
| Follow up | Opens a new chat about the newest run chat can answer from, as **Ask in chat** does in Workflows. | Ask what the workflow found without copying its output into chat. | `enable_chat_workflow_results`, for a completed or partly completed run that isn't a structured run |
| Check again | Reads the proposal's status again after automatic checking stops. | Confirm the result when creating the workflow takes longer than expected. | The proposal is still being created |
| Try again | Reloads the proposals after a failed read. | Recover the card after a network or server error. | The proposals couldn't be loaded |

From **1.0.179**, a proposal that a later proposal in the same conversation
replaced reads **Replaced** and offers no actions.

From **1.0.326**, when you ask to change a workflow the same conversation created,
and nobody has edited it in the workflow editor since, a **Proposed changes** card
follows the answer instead:

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| New or changed | Marks each task that the change adds or alters. The card also says how many tasks are removed and whether the schedule changes. | See exactly what applying would change. | Same as Instructions |
| Apply changes | Saves the changes to the workflow. It stays on or paused as it was. The card then reads **Changes applied**. | Change the workflow without leaving chat. | Same as Instructions, while the changes wait for a decision and the workflow is unchanged since they were proposed |
| Edit in workflow editor | Opens the saved workflow in Workflows. | Make the change yourself instead. | The workflow exists |
| Deny | Declines the changes after you confirm. The workflow stays as it is. | Keep the workflow as it is. | Same as Apply changes |

If the workflow was edited or deleted after the changes were proposed, the card
says so and offers no Apply. Ask again in chat, or edit it in the workflow editor.
While the workflow is running, Apply asks you to wait for the run to finish. When chat needs the schedule,
it asks with a question card whose fields come from the workflow schedule:
choose how often, and the card then shows only the fields that choice needs, such
as a time picker for the time of day.

While a proposal is being created, the card checks its status every few seconds
for up to two minutes, and waits while the browser tab is hidden. When
Microsoft 365 isn't connected for workflows, the card links to the connection in
your profile, and while a run waits for Run as approval, it links to Approvals.

From **1.0.320**, each task lists what the agent or the default model can use,
for example "The default model can use: Web search" or "Reading linked pages"
for a task that reads links you gave. When web search or reading linked pages
isn't available to workflows, the card says the proposal can't be created.

Since **0.261.251**, a created card reads the workflow and its recent runs once
to show **Next run** and **Last run**. It doesn't keep checking, so open the
chat again to see a newer run. If that read fails, the card says "Run details
aren't available right now."

{% include media.html src="reference/chat-controls-workflow-proposal-run-summary.png" alt="A created workflow proposal card showing Next run and Last run, with Open latest results and Follow up." title="Created workflow card" capture="Capture a created workflow proposal card for a scheduled workflow that has run, showing Next run with its time zone, Last run with its status, and the Open latest results and Follow up buttons. Redact the workflow name." %}

## Workflow hand-offs (V2 interface)

Implemented in **0.261.295** (Refs: microsoft/simplechat#1549). Some requests are
too big for one chat plan, such as "review every contract in my Legal workspace
and list the renewal terms". When **Hand Off Large Work From Chat**
(`enable_chat_orchestration_workflow_handoff`) and the settings it requires are on,
the plan can prepare a one-time workflow that reviews each document and then writes
one report. Approving the plan only prepares it. A **Workflow hand-off** card follows
the answer, and nothing is created or run until you accept it there. Hand-offs are
offered only in a conversation that's private to you. See
[Hand large work off to a workflow]({{ '/guides/trigger-a-workflow/' | relative_url }}#hand-large-work-off-to-a-workflow).

{% include media.html src="reference/chat-controls-workflow-handoff-card.png" alt="Workflow hand-off card under a plan answer, showing what the workflow covers, its two tasks, when the offer expires, and the Accept, Edit and Decline buttons." title="Workflow hand-off card" capture="Capture a pending Workflow hand-off card under a plan answer, showing its Covers and Workspaces lines, the two tasks with what each runs on, the sentence saying when you can decide until, and the Accept, Edit and Decline buttons. Redact the conversation title, workflow name and workspace names." %}

| Control or state | What it does | Why you would use it | Available when |
| --- | --- | --- | --- |
| Hand-off notice | On the plan card, says the plan hands work off to a one-time workflow, so it always waits for your approval, and that approving it only prepares the workflow. | Know that approving the plan starts nothing. A countdown or Auto never approves a hand-off plan. | `enable_chat_orchestration_workflow_handoff` and the settings it requires, for a plan with a hand-off step |
| Hand off large work (Run view) | Puts the hand-off step in words: the workflow's name, what it reviews, for example "3 named documents" or "a search of 2 workspaces, the 50 best matches", and its task titles. The tasks' instructions and the document references aren't shown. | Check what the step prepares before you approve the plan. | Same as Hand-off notice |
| Workflow hand-off card | Shows the workflow's name and description, what it covers, for example "200 documents" or "up to 500 best-matching documents", the workspaces a search reads, that it runs once and isn't scheduled, the Info alert it sends, and each task with the model or agent it runs on. Since **1.0.210**, **This run will deliver** lists each file the run will make, with its format. While the hand-off waits, the card says when the offer expires. | See exactly what the workflow will review before anything is created. | Your own private conversation, under an answer whose plan prepared a hand-off |
| Status label | Reads **Awaiting your decision**, **Creating**, **Workflow created**, **Run queued**, **Declined**, **Expired**, **Unavailable**, **Can't be used** or **Workflow deleted**, with a sentence on what that means. For a hand-off that can't be used, the sentence gives the reason, for example that the request covers more documents than one hand-off can review. | Know whether the hand-off still needs you and, if it can't go ahead, why. | Always, on the card |
| Accept | Asks you to confirm, repeating what the workflow covers, then creates the workflow turned off, so it never runs on a schedule, and starts its one run. | Start the review when the card matches what you asked for. | The hand-off is waiting for your decision |
| Edit | Opens the prepared workflow in the workflow editor. **Save** asks you to confirm, then creates the workflow as edited and starts its one run. An edit must keep the manual trigger and the For each over documents or a workspace search, and its tasks can use only your own local agents. URL Access and Run as aren't available. If the edit is refused, the editor stays open with your draft and says why. | Change the name, a task's wording or what it runs on before anything is created. | Same as Accept |
| Decline | Asks you to confirm, then declines the hand-off. Nothing is created. | Say you don't want this work done. You can ask again in chat at any time. | The hand-off is waiting for your decision, or it can't be used and hasn't expired |
| Start its run | Asks you to confirm, then starts the one run of the workflow the hand-off already created. | Finish an accept that created the workflow but couldn't start its run. | The workflow exists but its run hasn't started |
| Open workflow | Opens the created workflow in Workflows. | Look at the workflow the hand-off created. | The workflow exists and the card isn't showing its run |
| Handed-off workflow | Shows the run like a run on the **Started workflows** card: its status, the step it's on and the time elapsed, with **Cancel run**, **Retry**, **Review and approve**, **Reconnect Microsoft 365**, **Open run** and **Results posted below** as they apply. Until the run is first checked, or when runs aren't tracked, it shows the run's status as of when the message loaded, with **Open run**. | Follow the review without leaving the chat. The run's outcome is posted in the chat when it ends, with a card for each file it made and a "Not delivered" line, with the reason, for each file it couldn't make. Since **1.0.211** a file that can't be made doesn't stop the run: it ends **Partly completed** with its report and the other files, and the card says how many files were made, for example "3 of 4 files made". | You accepted the hand-off and its run was queued. Runs are tracked while `allow_user_workflows` and `enable_chat_orchestration_workflow_runs` are both on |
| Check now | Reads this chat's runs again straight away. The card then shows when they were last checked. | Get the run's latest status without waiting for the next automatic check. | Runs are tracked and the hand-off's run was queued |
| Check again | Reads the hand-off's status again after automatic checking stops. | Confirm the result when creating the workflow takes longer than expected, for example after you accepted it in another tab. | The hand-off is still being created |
| Try again | Retries an accept that can still succeed, such as one that created the workflow but couldn't queue its run, which queues that same run. On a failed read, it loads the hand-offs again. | Recover from a busy or temporary failure without asking again in chat. | The accept was refused in a way that can succeed, or the hand-offs couldn't be loaded |

The card offers only what the hand-off allows at that moment. A hand-off that's
declined, expired or whose run was queued offers nothing, and an offer expires 14
days after the plan prepared it. Each hand-off workflow created in the last 24
hours counts toward a daily limit your administrator sets, until it's deleted; at
the limit, Accept says "You reached the daily limit for workflow hand-offs. Try
again later." If your administrator turns hand-offs off, an earlier answer keeps
its card, which then says the hand-off isn't available.

A search for every matching document pauses before it reviews any if, when the
run starts, more documents match than one hand-off can review. The run's row
shows **Needs you** and "Paused before reviewing any documents because more
matched than one hand-off can review. Cancel it, then ask again with a narrower
request." It offers **Cancel run** and **Open run**, because the workflow can't be
resumed.

An answer whose plan handed work off shows the hand-off card instead of the
**Proposed workflow** and **Started workflows** cards. A plan can't both hand work
off and propose or start a workflow, so nothing is hidden, and the run shows only
once.

## Saved chat plans (V2 interface)

Implemented in **0.261.308** (Refs: microsoft/simplechat#1550). A finished
orchestrated answer can be saved as a personal workflow that repeats the same
steps on a schedule. The steps are frozen when you save them, and each run
repeats them as you, in the workflow's own conversation. See
[Repeat a chat plan on a schedule]({{ '/guides/create-a-workflow/' | relative_url }}#repeat-a-chat-plan-on-a-schedule).

Starting in **0.261.338**, the entry point is a calendar icon beside Copy and
Retry in the answer's message action bar. If the bar is hidden, hover over
the answer or tab into its actions to reveal it. The scheduling card stays
out of the conversation until you choose the icon; it then expands below
the answer and remains visible until collapsed.

{% include media.html src="reference/chat-controls-saved-chat-plan-card.png" alt="Save this chat plan card under an orchestrated answer, showing the request, time handling, cadence, step cap, the numbered steps and the Save workflow button." title="Save this chat plan card" capture="Capture an expanded Save this chat plan card under a finished orchestrated answer, showing the Request, Time, Cadence, Step cap, Runs as and Alerts lines, the numbered steps with their kind of work, the schedule fields and the Save workflow button. Redact the conversation title, the request and the step titles." %}

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Repeat on a schedule (calendar icon) | Opens the **Save this chat plan** card from the message action bar and loads what would be saved: the request, how dates are handled, the shortest schedule allowed, the step cap, who the runs act as, the **Run failed** bell alert the workflow starts with, and every step with its title and kind of work. If a step can't be repeated, the card lists why under **This plan has replay notes** and offers no way to save. | See exactly what a saved workflow would repeat before anything is created, without a permanent button inside every completed answer. | `enable_workflow_plan_replay`, `enable_chat_orchestration` and `allow_user_workflows`, on a finished answer in a conversation that's private to you. Not shown on a masked answer, or on a plan that proposed, started or handed off a workflow |
| Collapse | Hides the card again and returns focus to the calendar icon. Choosing the calendar icon while the card is open also closes it. | Put the card away without saving. | The card is open |
| Reload plan | Loads the plan again after the server reports it changed since the card loaded. | Review the current plan instead of saving one you haven't seen. | Saving was refused because the plan changed |
| Workflow name and Description | Name and describe the workflow. Leave the name empty and SimpleChat picks one. | Find the workflow later in Workflows. | The plan can be saved |
| Run on a schedule | Shows the schedule fields. When it's off, the workflow runs only when you start it from Workflows. | Choose between a recurring and a manual workflow. | The plan can be saved |
| Turn on the schedule now | Saves the workflow turned on. It's off by default, so the workflow is saved paused. | Start the schedule straight away once the card matches what you want. | **Run on a schedule** is on |
| Save workflow | Creates the workflow with the frozen steps and the schedule shown. The card then says **Saved and scheduled.**, **Saved as a paused workflow.** or, when this plan was already saved, **This plan is already saved as a workflow.** | Create the workflow. Nothing is created until you choose it. | The plan can be saved |
| Open workflow | Opens the saved workflow in Workflows, where the **Saved chat plan** section lists its steps read-only. | Change its name, description, schedule or alerts, turn it on, or run it. | The workflow was saved |

## Workflow runs (V2 interface)

Implemented in **0.261.212** (Refs: microsoft/simplechat#1551). When you ask chat
orchestration to run one of your saved workflows now, such as "run my weekly digest",
the plan can start it. Only workflows with durable execution on can be started this way,
and only from a conversation that's private to you. See
[Run a workflow from chat]({{ '/guides/trigger-a-workflow/' | relative_url }}#run-a-workflow-from-chat).

{% include media.html src="reference/chat-controls-workflow-run-card.png" alt="Started workflows card under a plan answer, showing a running run's step and elapsed time with Cancel run, Open run and Check now, and a running spinner beside the chat in the chat list." title="Workflow run card" capture="Capture a plan answer's Started workflows card with one running run (step, elapsed time, Cancel run, Open run, Check now and its Checked time) and the running spinner beside that chat in the chat list. Redact conversation titles and workflow names." %}

| Control or state | What it does | Why you would use it | Available when |
| --- | --- | --- | --- |
| Saved workflows notice | Says the plan always waits for you to approve it, and lists each workflow it would start with its trigger. A workflow that's turned off shows **Paused**. A paused workflow still runs once when you start it here, and starting it doesn't turn it back on. | Check which workflows will start before you approve. A countdown or Auto never starts one. | `enable_chat_orchestration`, `allow_user_workflows` and `enable_chat_orchestration_workflow_runs`, in a conversation that's private to you |
| Workflow (Run view) | Shows the name of the workflow a step starts, with **Paused** when it's turned off. | Match each step to the workflow it starts. | A plan with a step that starts a saved workflow |
| Started workflows | Lists, under the answer, each workflow the plan started with its run's status. While runs are tracked, the status stays current: **Queued**, **Running**, **Needs you**, **Needs your decision**, **Completed**, **Partly completed**, **Failed**, **Timed out** or **Cancelled**, with the step the run is on, the time elapsed, why it's waiting and where its results went. Otherwise, and until a run is first checked, the status is as of when the message loaded: **Queued**, **Running**, **Waiting**, **Completed**, **Partly completed**, **Failed**, **Cancelled** or **Skipped**. A status V2 can't read with certainty shows **Status unavailable** and only **Open run**. | See at a glance whether the work you started is still going, without leaving the chat. | Your own private conversation, after a plan started a workflow. Runs are tracked while `allow_user_workflows` and `enable_chat_orchestration_workflow_runs` are both on |
| Open run | Opens the workflow in Workflows with its run history open at that run. | Follow the run's progress and read its results. | The workflow and its run still exist |
| Unavailable | Replaces **Open run** with the reason the run can't be opened, for example because the workflow was deleted or the run is no longer in its history. | Understand why a link is missing without losing the rest. | The run can't be opened, or starting workflows from chat was turned off |
| Try again | Reloads the started workflows after a failed read. | Recover the links after a network or server error. | The started workflows couldn't be loaded |
| Check now | Reads this chat's runs again straight away. The card shows when they were last checked, for example "Checked 9:07 AM". | Get the latest status without waiting for the next automatic check. | Runs are tracked and the answer started at least one |
| Cancel run | Asks you to confirm, then asks the run to stop. Anything it already did stays done, and a cancelled run can't be retried. | Stop a run you no longer need. | Runs are tracked, and the run is queued, running or waiting and can still be cancelled |
| Retry | Resumes the same failed run, reusing the steps that already finished. It never starts a new run. If the run can't be resumed, the card says why, for example because the workflow changed after the run started. | Recover from a failure without asking the plan again. | Runs are tracked, the run failed and can still be resumed, and starting workflows from chat is still on |
| Review and approve | Opens the run in Workflows, where the step's approval prompt and choices are shown. Nothing is approved from the chat. | Decide on the step the run is waiting for. | The run is waiting for your approval |
| Review and decide | Opens the run in Workflows, where the failed task and its **Retry** and **Cancel** choices are shown. Nothing is retried from the chat; **Cancel run** stays on the card. | Decide what happens to a run whose task failed. | A task failed and the run is waiting for your decision |
| Reconnect Microsoft 365 | Opens the Microsoft 365 connection in your profile. | Let a run that's waiting for you to sign in continue. | The run is waiting for a Microsoft 365 sign-in |
| Results posted below | Scrolls to the message the run posted in this chat. | Jump from the run to its results. | The run's results were posted to this chat and that message is loaded |
| Running tag | Shows a small spinner beside the chat in the chat list, labelled with the workflow's name, for example "Running Weekly digest", or "Running 2 workflows" when there are several. | See which chats are waiting on a workflow, from any page. | Runs are tracked, a run started from that chat is still going or its results are being posted, and the chat has no unread reply |

The answer itself lists what happened to each workflow: started, already started for
this request, or not started with the reason. Stopping the plan doesn't stop a
workflow it already started; use **Cancel run** or cancel the run in Workflows.

A run takes one action at a time. While its **Cancel run** or **Retry** is waiting
on the server, that run's **Cancel run**, **Retry** and **Review and approve** stay
in place but do nothing, on the card and on the run's note in the chat.

Runs are tracked since **0.261.251**. While a tracked run is in flight, V2
checks on it from any page, so the chat list and the bell stay current: first
after 15 seconds, then less often, up to every 5 minutes. It pauses while the
browser tab is hidden, unless desktop notifications are on, and stops checking
once nothing is in flight.

### Results posted to the chat

Implemented in **0.261.227**, with V2's controls in **0.261.251** (Refs:
microsoft/simplechat#1546). When **Use Workflow Results In Chat**
(`enable_chat_workflow_results`) is also on, a run started from chat posts its
result, or a short note when it failed, was cancelled or can't be shown, back
into the chat that started it. The chat is marked unread, the bell gets one
notification, and if you've turned on desktop notifications, one shows while
you aren't looking at the page. The message starts with a line such as
"Results from `Weekly digest` · you asked on Sun Jan 4, 2026, 9:30 PM EST". If
the chat was deleted or shared before the run finished, a workflow notification
opens the run instead. Without that setting, results arrive where the workflow
already sends them, such as its conversation or alerts.

The message also carries a card for each file the run made, with a "Not
delivered" line for each file it couldn't make: files a hand-off asked for from
**1.0.210**, and the file each **Merge files** task made from **1.0.213**. The
file stays in the run's own conversation; downloading it checks that you can
still use the workflow and its run.

{% include media.html src="reference/chat-controls-workflow-posted-result.png" alt="A workflow result posted into the chat that started it, with its Results from label and the Follow up and Open run buttons below it." title="Results posted to the chat" capture="Capture a workflow result posted into the chat that started it, showing its Results from label and the Follow up and Open run buttons. Redact the conversation title, workflow name and result content." %}

| Control | What it does | Why you would use it | Available when |
| --- | --- | --- | --- |
| Follow up | Makes the run's result the source of your next question in this chat, then puts the cursor in the message box. | Ask about what the run found without opening a new chat. | A posted result or saved analysis, with `enable_chat_workflow_results` on and the result still available |
| Retry workflow run | Resumes the same failed run, as the card's **Retry** does. It never starts a new run. | Recover from a failure from the note itself. | A note that the run failed, while runs are tracked and the run can still be resumed |
| Open run | Opens the run in Workflows. | See the run's details, steps and full output. | Any posted message, with `allow_user_workflows` on |

The chat's own **Retry** isn't offered on a posted message, and the server
refuses Retry and Edit for one: run the workflow again from Workflows, or ask a
new question instead.

## Workflow results in chat (V2 interface)

Implemented in **0.261.214** (Refs: microsoft/simplechat#1546). You can ask chat
about the stored result of a finished run of one of your personal workflows. The
answer uses only that run's saved output, the workflow isn't run again, and the
answer ends with a line that names the run. See
[Ask about workflow results]({{ '/guides/ask-about-workflow-results/' | relative_url }}).

| Control | What it does | Why you would use it | Enabled by |
| --- | --- | --- | --- |
| Ask in chat | On a run in a personal workflow's run history, opens a new chat with that run selected. | Ask what a run found without copying its output into chat or running the workflow again. | `allow_user_workflows` and `enable_chat_workflow_results`, plus the `WorkflowUser` role while `require_member_of_workflow_user` is on, for a completed or partially completed run that isn't a structured run |
| Ask about this | In the full workflow alert, under **Show more**, opens a new chat with the alert's run selected. The alert closes and stays unread. | Go straight from an alert to asking what the run found. | The same settings, for a personal workflow's alert about a completed or partially completed run |
| Workflow result notice | Names the run your next question is about, for example "Answering from the Weekly digest run of Mon, Jun 2, 9:02 AM — not re-running the workflow". While it's shown, every other source and **Orchestrate** are off, and the message box reads "Ask about the workflow results…". | Confirm which result the answer will use before you send. | A run selected with Ask in chat or Ask about this, or inherited from the chat's latest answer |
| Remove workflow result context | Removes the notice, so the next question is an ordinary chat question. | Go back to normal chat in the same conversation. | The notice is shown |
| Unavailable answer | Shows "This answer is unavailable because access to the workflow result it used could not be confirmed." in place of an answer that used a workflow result. Your question stays. | Know that an answer relied on a result you can no longer read, such as a deleted run's. | The result is no longer available to you, or the chat was shared or converted to a collaboration |

Choosing documents or another source, uploading a file, turning on
**Orchestrate** or opening another chat also removes the notice. When a run's
result can't be asked about as selected, for example because it changed or the
run was deleted, the notice is removed and a message says why. Retry and Edit
aren't available on a question about a workflow result or its answer, and the
server refuses them; ask the question again instead. Once a chat is shared or
converted to a collaboration, its Follow up answers are hidden for everyone, you
included. The original chat's stored messages are unchanged. The
collaboration's copies are stored with these answers withheld, and the chat's
saved summary is cleared on both chats.

### Saved workflow results in a plan

Implemented in **0.261.217** (Refs: microsoft/simplechat#1546). With
**Orchestrate** on, a plan can read the stored result of a finished run of one
of your personal workflows, for example when you ask "what did my weekly digest
find on Monday?". You don't select the run first: the plan finds the run you
describe, and the workflow isn't run again. See
[Ask Orchestrate about workflow results]({{ '/guides/ask-about-workflow-results/' | relative_url }}#ask-orchestrate-about-workflow-results).

| Control or state | What it does | Why you would use it | Available when |
| --- | --- | --- | --- |
| Workflow (Run view) | Shows the name of the saved workflow whose result a step reads, or **Workflow details unavailable** when the name can't be shown. | Match each step to the workflow it reads. | `enable_chat_orchestration`, `allow_user_workflows` and `enable_chat_workflow_results`, plus the `WorkflowUser` role while `require_member_of_workflow_user` is on, in a conversation that's private to you, for a plan with a step that reads a saved workflow's result |
| Run (Run view) | Shows which run the step reads, in words, such as **Latest run**, **Latest completed run** or **Run finished on 2025-06-02**. The day is your local day. | Check that the plan reads the run you meant before it runs. | Same as Workflow |

The answer ends with **Saved workflow results:**, a note the server writes. It
has a line for each run the answer used, such as "This answer uses the stored
result of the Weekly digest run of Mon Jun 2, 2025, 9:02 AM PDT. The workflow
was not re-run.", and a line for each result that wasn't read, with the reason.
The answer uses a result as notes, not as a cited source. It's withheld like a
Follow up answer once a result it used is no longer available to you, or the
chat is shared or converted to a collaboration.
