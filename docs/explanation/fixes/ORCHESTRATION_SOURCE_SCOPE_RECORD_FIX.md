# Orchestration Source Scope Record Fix

Fixed in version: **1.0.193**

## Issue

In orchestration chat, a follow-up lost the sources the chat was working on. The person had
to pick the files again, or answer a form that offered no files:

- "More than one previous source selection matches this follow-up. Select the intended
  documents before continuing." It offered no candidates, although only one selection had
  ever been made (a 34-file, an 8-file and a 5-file chat in test run 23).
- "The referenced source set exceeds the available continuation context. Select the complete
  intended set again; no sources were silently omitted." (the 34-file chat at its fifth turn).
- The planner asked which sources to use and offered what a relevance search found: 3 of 8
  files in one chat, 1 of 19 in another.
- In one chat the second turn was planned without its selected tables, so the planner never
  saw their columns and named one that does not exist.

## Root cause

The chat's selection was not a fact the server held. Four defects sat in one mechanism:

1. **The page clears the chips after a send** (by design: a selection belongs to the turn it
   was sent with). So every follow-up was sent with the page default: search scope `all`, the
   active group and no selection. On reopening a chat, the composer restored chips only from
   the latest question's `workspace_search.document_source_selection`, which orchestrated
   questions never saved.
2. **The carry-forward declined silently on the page default.** `continue_requested_sources`
   returned the request unchanged when its group ids differed from the earlier selection's.
   The page default always differs from a personal selection. No log, no fact to the planner.
3. **What a plan read was recorded as a selection.** A run's "requested sources" were the
   request's ids plus the plan's own documents. An unscoped turn's plan (1 to 3 files) became a
   second "selection". The next follow-up matched both and raised the ambiguous form, whose
   candidates came only from form-made selections, so it offered none. When the resolver named
   only that unscoped turn, the plan's 1 to 3 files were restored as the person's selection,
   with the relevance search switched off.
4. **The selection was carried by content inside the planner's run ledger**, which has a
   16 KB budget. Over budget, old entries are compacted and their set marked `truncated`, which
   raised the "exceeds continuation context" form.

## Technical details

### The record

Each orchestrated question saves its turn's source scope in
`metadata.workspace_search.source_scope`:

| `state` | When | Saved with it |
|---|---|---|
| `stated` | The request carried a document-source selection (including **Search all documents**), public search, selected document ids or tags; or a form answer added sources (`origin: form`). | `request`: the request fields that read the same sources again, as the document-source selection the page sends. The same selection is written to `workspace_search.document_source_selection`, where the composer restores chips from. |
| `cleared` | The request carried `source_scope: "cleared"`: the person removed every source. | Nothing. |
| `none` | The request said nothing about sources (the page default). | `continued_from`: the question whose statement the turn read, when there was one. |

The state is read from typed request fields only. A request that both clears and selects
sources is refused.

### A turn that states nothing

`_prepare_source_scope` (in `route_backend_orchestration.py`) runs for a new turn before its
seeds are built. For a `none` turn it reads the conversation's visible questions newest first
(`_conversation_source_scopes`, after the conversation is authorized; masked, deleted and
inactive-thread questions supply nothing). It passes over `none` questions and stops at the
first stated one (used), or at a cleared one or one from before records (no scope). The stated
request fields replace the page default, exactly as the composer replaces them when chips are
on screen, and go through `admit_request_sources`: the admission the route decorator runs for
page-sent sources. A file the person can no longer read fails the turn the same way it fails a
page-sent selection. A shared conversation's turn inherits nothing (its composer cannot show
an inherited scope). The read happens before the plan stream opens, so a conversation or
message read that fails refuses the request with 503 Service Unavailable (logged as "The
chat's source scope could not be read."), where a failed history read used to arrive as an
error event inside the stream. Either way nothing falls back, nothing is recreated and no
model is called (`test_history_and_conversation_read_failures_do_not_fallback_or_recreate`).

```mermaid
flowchart TD
    A[New turn request] --> B{Request's source fields}
    B -- selection, public search, ids or tags --> S[stated: save request fields]
    B -- source_scope: cleared --> C[cleared]
    B -- nothing --> D{Latest question that said something}
    D -- stated --> E[Apply its request fields<br/>admit as page-sent sources<br/>none, continued_from]
    D -- cleared, none recorded or shared chat --> N[none, no sources]
    S --> P[Planner: source_scope state and origin]
    E --> P
    C --> P
    N --> P
```

A reply, a plan revision and a regeneration keep the scope their turn saved. An accepted form
answer, or a plan-editor answer, that adds sources restates the turn as `stated`, origin
`form`, with the added sources joined to the selection.

### What the planner and the resolver are told

- The planner context has `source_scope`: `state`, `origin` (`request`, `form`, `continued`
  or none), `scope_message_id`, `selection` (`selected`, `all`, `public`), `source_count` and
  `document_count`. The continued sources are the turn's `selected_sources`, with their
  inspections.
- Each earlier run in the ledger names its turn's scope the same way, by reference. The
  `requested_sources` entry with document ids is gone. No byte budget can cut a scope, and
  compaction keeps the reference.
- The resolver's `previous_source_requests` lists the same reference per earlier turn.
- The field descriptions in the planner and resolver instructions were rewritten to describe
  the new fields. No behavior instruction was added.

### When the person is asked

`check_referenced_source_scopes` replaces `continue_requested_sources` at both of the route's
call sites. A turn that stated its own sources is never asked. Otherwise, when the resolver
says the follow-up needs the original sources, it compares the sources each named turn read
(order does not matter). It asks only when those turns read different sources from each other
(`source_continuation_ambiguous`), or different sources from this turn, as after the person
cleared them (`source_continuation_changed`). The form offers the documents those turns read
as candidates, labeled and authorized by the shared reference authorizer. When the planner
itself asks for sources that a named turn had while this turn has none, the route asks the same
form instead of planning again.

Removed: `continue_requested_sources`, `_requested_source_context`, the
`source_continuation_limited` form, and the "original source selection has changed" form for
continued sources (a page-sent selection never had that check either).

### The page

- `restorableSourceSelection` (`documentSourceSelection.ts`) is the composer's restore walk:
  the latest question that stated or cleared sources, passing over `none` ones. A reopened
  chat shows its chips.
- The draft store keeps `sourcesCleared`. The editor reports when the person's own edit
  removes the last chip (`onContextEmptied`), and turning **Search all documents** off with no
  chips does the same. The next orchestrated request then carries `source_scope: "cleared"`.
  Adding a source resets it. Sending a turn still clears the chips; that is not a removal.

### Files modified

| File | Change |
|---|---|
| `functions_orchestration_context.py` | Scope record helpers, the restore walk, scope summaries, the scope check; the ledger carries `source_scope`; the planner context field. |
| `route_backend_orchestration.py` | Classify and inherit before seeds; write and restate the record; the scope check at both call sites; the ledger reads each question's scope. |
| `public_chat_scope.py` | `admit_request_sources` and `source_admission_error`, shared by the decorator and inheritance. |
| `functions_orchestration_planner.py` | Resolver payload and the two field descriptions. |
| `functions_orchestration_plan_editing.py` | A plan-editor answer that adds sources restates the scope. |
| `v2_ui/src/lib/documentSourceSelection.ts`, `composerAttachmentDrafts.ts`, `components/chat/Composer.tsx`, `ComposerEditor.tsx` | Restore walk, cleared flag and marker. |

### Authorization

Unchanged. Inherited fields go through the same admission as page-sent ones: every workspace
against the person's current catalog and the conversation's scope lock, every document with
`assert_document_available`. The record is read only from the person's own conversation and
only from questions the history would show. It grants nothing and is never trusted as a label.
Execution still binds the admitted sources in workers through `public_chat_execution_scope`.
The shared-conversation mirror copies no `workspace_search`.

## Testing

- `test_orchestration_source_scope_record.py` (new, 15 tests): state from typed fields; the
  walk; what is recorded; a silent follow-up reads the stated sources by reference, through the
  real HTTP route, with no relevance probe; a lost inherited file fails like a page-sent one;
  cleared sources are not continued and a reference back asks with candidates; one stated
  scope never asks whatever the resolver names; two different scopes ask with both sets; the
  same set stated twice is one scope; 100 sources over six turns keep their count with no
  compaction; shared conversations and hidden questions inherit nothing; a turn's own
  selection wins; a conversation-only follow-up after clearing is not asked.
- `test_v2_chat_source_scope_restore.mjs` (new): the restore walk and the cleared flag.
- Updated: `test_orchestration_selected_source_planning.py` (the continuation tests moved to
  the new file), `test_orchestration_run21_plan_refusals_returned.py`,
  `test_orchestration_turn_recovery_identifiers.py`, `test_v2_prompt_attachment_persistence.py`,
  the research harness, and the five planner goldens (recaptured through pytest).
- The Cosmos boundary inventory was refreshed; the new scope read has its own entry.

## Validation

The saved turn requests of the six affected turns (run 23, build 1.0.187) were replayed
through the continuation code on Development and through the new code. The resolver's
referenced message ids are not saved, so every set of earlier turns it could have named was
tried. Run records were rebuilt from the saved requests and plans.

| Turn | Run 23 showed | Development (1.0.187) | This fix |
|---|---|---|---|
| TRE-14, turn 4 | Form, no candidates | Ambiguous form with 0 candidates when the first and third turns are named; the third turn's 1 file restored as the selection when it alone is named; silent otherwise | Reads all 34 files, origin `continued`; no form for any of 7 reference sets |
| TRE-14, turn 5 | "Exceeds continuation context" | 5 of 6 ledger entries compacted; limited form for 14 of 15 reference sets | Reads all 34 files; ledger 7.9 KB, nothing compacted; no form for any of 15 |
| FAA-03, turn 3 | Form, no candidates | Ambiguous form (0 candidates) or the unscoped turn's 3 files | Reads all 8 files; no form |
| NASA-09, turn 3 | Form, no candidates | Ambiguous form (0 candidates) or 3 files | Reads all 5 files; no form |
| FAA-10, turn 2 | Planner asked; offered 3 of 8 | Unchanged request: no selection, no fact | Reads all 8 files |
| TRIB-10, turn 2 | Planner asked; offered 1 of 19 | Unchanged request: no selection, no fact | Reads all 19 files |

The same results hold when the forms answered in run 23 are replayed as stated (`form`)
scopes.

### Known limits

- In a live session the chips still clear after a send, so the continued scope is not shown
  on screen until the chat is reopened. The planner, the plan card and the answer name the
  sources the turn read. Removing sources mid-session that are not on screen is done by
  reopening the chat, or by choosing other sources (which states them).
- A stated scope that names documents only by bare ids (no V2 page sends this) is recorded as
  stated but cannot be continued.
- More than 100 candidate documents are not offered on the form; the person picks.
