# Mixed-Source Conversation Continuity

Implemented in version: **0.250.068**

GitHub issue: [#1060](https://github.com/microsoft/simplechat/issues/1060)

Parent initiative: [#1055](https://github.com/microsoft/simplechat/issues/1055)

Prerequisites: [#1056](https://github.com/microsoft/simplechat/issues/1056), [#1057](https://github.com/microsoft/simplechat/issues/1057), [#1058](https://github.com/microsoft/simplechat/issues/1058), and [#1059](https://github.com/microsoft/simplechat/issues/1059)

## Overview

Phase 5 persists a compact continuity reference for the most recent mixed-source Chat grounding. It is a reauthorization hint, never an authorization decision or evidence cache. A follow-up with no current explicit selection retains the established history fallback, which resolves a new Phase 1 authorized manifest before native narrative retrieval or tabular execution.

## Precedence And Authorization

1. Current explicit selection is authoritative and suppresses previous continuity context.
2. A no-selection follow-up first uses existing history when it is sufficient.
3. When fresh grounding is needed, only the immediately relevant compact references are considered and every source is resolved through `resolve_authorized_source_manifest(...)`.
4. Chat/Search relevance candidates remain available only under their existing bounded Phase 2 rules.

The fresh resolver rechecks personal ownership or exact approved shares, group membership, public visibility, and chat-upload conversation ownership. Missing, revoked, unsupported, or unresolved sources do not become evidence. Changed source versions and partial or failed prior coverage remain terminal state and require native execution rather than treating old evidence as current.

## Metadata Contract

The continuity record contains document ID, canonical scope identity, source role, requested order, source kind, native engine, source version, terminal status, bounded coverage flags, selection origin, action mode, and citation/artifact counts. It never includes document content, filenames, prompts, evidence summaries, blob paths, storage locators, credentials, raw configuration, or authorization snapshots.

## Rollout And Limitations

`enable_mixed_source_conversation_continuity` is default-off and is effective only with `enable_mixed_source_chat_search`. Disabling it preserves existing Phase 2 history grounding and explicit-selection behavior. This phase does not add cross-conversation sharing, many-to-many Compare, target discovery, or persisted raw-evidence reuse.

## Validation

- `functional_tests/test_mixed_source_conversation_continuity.py`
- `functional_tests/test_chat_history_grounded_follow_up_fix.py`
- Python compilation and editor diagnostics for changed modules

Related version update: `application/single_app/config.py` moved from **0.250.067** to **0.250.068**.

## Phase 6 Hardening

Version **0.250.070** preserves source version, terminal status, bounded coverage, role, and order through continuity normalization. A fresh manifest decision is now evaluated before history-only reuse, so revoked, changed, partial, failed, or truncated prior grounding forces native execution even when the history assessor would otherwise reuse an earlier answer. Chat-upload hints are filtered through fresh conversation ownership.

## Follow-Up Re-Read Decision (1.0.323)

A follow-up re-reads an earlier source when the earlier read itself was not usable: not completed, partial, failed, no longer authorized, or changed since. A size-bounded evidence hand-off packet (`coverage.evidence_envelope_truncated`) is no longer one of those reasons. The packet is a bounded copy made for the answer of that turn and is never kept, so its bounds say nothing about whether a follow-up needs the source again; nearly every narrative source has a search excerpt longer than the packet's 1,024-byte string bound, so the old rule re-read every source on every follow-up.

When no typed fact forces a re-read, the history check decides. It now receives one typed block, `<Prior source read facts>`: for each earlier source its kind, what the read was (`search_excerpts`, `computed_tool_results`, `schema_summary_excerpts`), status, result and tool call counts, and the packet's `envelope_bounds` counts; and what the conversation history kept (earlier answers, no document text, a limited number of citation labels and tool results per turn, and per-turn counts of what was kept and whether the citation context was clipped). The continuity decision records `envelope_bounded_source_count` beside `incomplete_prior_source_count`. See `docs/explanation/fixes/FOLLOW_UP_SOURCE_REREAD_FIX.md`.

## Settings Update (0.261.266)

`enable_mixed_source_conversation_continuity` now follows `enable_enhanced_citations` on every settings load and save, together with `enable_mixed_source_chat_search`, instead of being a default-off stored switch. `SIMPLECHAT_DISABLE_MIXED_SOURCE` turns both off at read time. See `docs/explanation/fixes/MIXED_SOURCE_ADMIN_SETTINGS_FIX.md`.
## The Table Step Reads The Conversation (1.0.319)

The chat's table step (`run_tabular_sk_analysis`), run before the agent or model answers, now
receives the earlier messages of the conversation as well as the current question. A follow-up
such as "put the exceptions in a CSV" is analyzed with what "the exceptions" referred to.

- Every route call of the table step passes `earlier_turns`: the user and assistant messages the
  turn's history segments hold, without the current message. When the turn did not build segments
  before the table step, they are read once, without summarization.
- `bounded_earlier_turns` keeps the last 8 messages, each cut to 6,000 characters.
- The mixed-source evidence envelope's coverage records `computed_for`: the question it answered
  (`current_message`) and how many earlier messages were included.

In run 26 (NASA-02 turn 3) the table step read only "Put the exceptions in a CSV so the engineer
can review them." and filtered the contact register for its one unusual row, while the
exceptions the conversation meant were battery telemetry warnings from the first turn.
