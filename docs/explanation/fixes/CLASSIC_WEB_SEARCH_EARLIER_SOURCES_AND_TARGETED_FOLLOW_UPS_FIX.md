# Classic Chat Web Search Earlier Sources And Targeted Follow-Ups Fix

**Version:** 1.0.111

## Issue

The classic chat web search coverage check was added in 1.0.101. Two cases from run 20 of the 100-case test (build 1.0.105) showed problems with it.

1. **WEB-07, turn 2: earlier citations were invisible.** In turn 1, the reply cited the FAA's NOTAM and TFR page and the TFR map. In turn 2 the user asked: "Stick to the faa.gov source you used and tell me which regulation number it's based on." Classic chat ran a new search that returned two citations. The coverage check judged a drone-pilot certification page as answering the question (`first_answered True`, `follow_up_search False`), so the reply said 14 CFR Part 107. The expected answer, 14 CFR 91.137, was given in runs 18 and 19.
2. **WEB-06: one combined follow-up search.** The user asked whether FEMA's Individuals and Households Program (IHP) maximum changed between FY 2025 and FY 2026. The first search (3 citations) did not answer this. The single follow-up search (4 citations) did not either. The reply got the not-found fact and said it found no official source for the FY 2025 maximums. Runs 18 and 19 answered the question.

## Root Cause

- `check_web_search_coverage` was given only the question, the time line and the new search results. It never saw the web sources that earlier replies in the conversation had cited, so it could not tell that "the source you used" meant a different page.
- The verdict held one `missing` string and one `follow_up_query`, so `_follow_up_web_search_coverage` ran at most one search for everything that was missing. When a question needed two separate figures, a single combined query found neither.
- The not-found fact repeated the first verdict's `missing` text, not a list of what was still missing after the follow-ups.

## Technical Details

### Files Modified

- `application/single_app/functions_web_search_coverage.py`
  - `earlier_cited_web_sources(assistant_messages)` turns the web citations of earlier replies into typed items: `id` (`S1`, `S2`, …), `url`, `title` and `turn`.
    - A reply that a retry replaced (`active_thread` False) is left out.
    - A URL cited more than once keeps its latest turn.
    - Only http and https URLs are kept, at most 20 sources.
  - `check_web_search_coverage(..., earlier_sources, can_read_cited_sources)` sends the earlier sources to the check with the question and results.
    - The verdict is `{answered, missing_items}`. Each missing item has its own `follow_up`, which is one of three kinds:
      - `search`, with a query for that item alone;
      - `read_cited_source`, with the `source_id` of an earlier source;
      - `none`.
    - The strict JSON schema is built for each call. It includes the `read_cited_source` branch only when there are earlier sources and URL Access is open to the user, and that branch's `source_id` is an enum of the given ids. The model can only name a source it was given, and cannot ask for a read the user is not allowed.
  - `planned_follow_ups(verdict)` returns the follow-ups to make: one per missing item, at most `WEB_SEARCH_COVERAGE_MAX_FOLLOW_UPS` (2).
  - `web_search_not_found_message(verdict, queries, read_sources)` lists in `not_found` only the items that the final check still names as missing. It also lists the searches made and the earlier pages that were read.
- `application/single_app/route_backend_chats.py`
  - `_classic_chat_earlier_web_sources(conversation_id)` runs one partitioned query for the conversation's assistant rows. It reads `web_search_citations` and `thread_info.active_thread`, and leaves soft-deleted rows out in the query. If the query fails, the failure is logged and no earlier sources are given.
  - `_classic_chat_cited_source_reader(...)` returns a reader only when `is_url_access_enabled_for_user` allows it. The reader reads a page with `perform_source_review` in URL Access mode (`url_access_only=True`, `include_direct_user_urls=False`, the cited URL as the only seed). This is the same path as a URL the user pastes, with the same admin enablement, `UrlAccessUser` role, allowed and blocked domains, robots and page limits. No new fetcher was added.
  - `perform_research_web_searches` accepts `earlier_sources` and `read_cited_source` and passes them to `_follow_up_web_search_coverage`. Both classic chat paths (the JSON route and the stream) supply them for a normal web search. Deep Research does not, because it does not run the coverage check.
  - `_follow_up_web_search_coverage` runs each planned follow-up in order:
    - A **read** adds the Source Review evidence message and its citations.
    - A **search** is a normal `perform_web_search` labelled `follow-up search`.
  - After the follow-ups, the check runs one more time if any follow-up added evidence. If anything is still missing, the reply model is given the not-found fact.
  - The coverage result now has `first`, `follow_ups` and `final`. Each follow-up made is shown as a thought: "Read the earlier cited page …" or "Searched again for '…'".
  - Telemetry for `[WEB_SEARCH] Search results checked against the question.` now records the following counts:
    - `earlier_sources`;
    - `first_missing_items` and `final_missing_items`;
    - `follow_up_searches` and `cited_source_reads`.
- `functional_tests/cosmos_response_boundaries.json`
  - The new query owner is reviewed as `sdk-compatible` with owner-runtime evidence.
  - The three changed caller owners and the 28 module-only owners in the file have renewed digests and review notes.

### Limits

- Each turn makes at most two coverage checks and two follow-ups.
- At most 20 earlier sources and 6 missing items are kept.
- A read is limited by URL Access's own per-turn page limits.

### Testing

- `functional_tests/test_web_search_coverage_earlier_sources_and_targeted_follow_ups.py` (new) covers:
  - Earlier citations become typed items. A replaced reply and non-http URLs are left out.
  - The route's query reads partitioned assistant rows, oldest first. A failed query gives no sources.
  - The reader exists only when URL Access is open, and reads the page in URL Access mode only.
  - The read branch of the schema is offered only when reading is allowed, and only for the given ids.
  - **WEB-07 t2:** the follow-up re-reads turn 1's cited page `S1`, its evidence reaches the second check, and no not-found fact is added.
  - **WEB-06:** the two missing figures each get one targeted search. A third missing item is not searched.
  - A first search that answers the question runs no follow-up and no read.
  - The not-found fact lists only what the final check still names as missing.
  - **W-08:** a single-turn question with no earlier sources still gets one targeted search and then the not-found fact, and no read is offered.
  - A read that URL Access refuses adds no evidence, and no second check is made.
- `functional_tests/test_web_search_local_dates_and_coverage.py` is updated to the new verdict shape.

## Validation

- **Before:** WEB-07 t2 accepted a page from a different source and named 14 CFR Part 107. WEB-06 made one combined follow-up search, and the not-found fact covered both figures.
- **After:**
  - The check sees turn 1's cited sources by id and can ask to read one again through URL Access.
  - Each missing figure gets its own search, up to two.
  - The not-found fact names only what is still missing.
  - A first search that answers the question runs no follow-up, as before.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
