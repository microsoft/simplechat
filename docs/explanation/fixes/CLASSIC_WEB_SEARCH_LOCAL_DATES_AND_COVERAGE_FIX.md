# Classic Chat Web Search Dates And Coverage Fix

**Version:** 1.0.101

## Issue

Two problems in classic chat web search, both found in run 19 of the 100-case test (build 1.0.93).

1. **Dates were UTC only.** A user in Chicago asked for tomorrow's weather at 01:03 UTC on 8 December. In Chicago that was still the evening of 7 December, but the reply said "tomorrow, December 9". A user in Boise, also asking on the evening of 7 December, got a page dated "Tuesday, December 8" cited for "today".
2. **No check that the sources answer the question.** For "When is the next crewed launch planned?", the only schedule source listed an uncrewed mission as crewed. The reply rejected that source, called this a correction of an "earlier result" the user never saw, and gave no date. Only one search was made.

## Root Cause

1. `build_research_temporal_context` in `functions_source_review.py` built the date from UTC only, and every research prompt said "Current UTC date". This covered the web search request, the Source Review evidence, the Deep Research query planner, the link planner and the research ledger. The chat request carries the browser's `time_zone`, but nothing used it here. Orchestration already states each turn's local time (`request_local_time`, `functions_request_calendar.py`).
2. Classic chat passes its web search results straight to the model that writes the reply. Nothing checks them first. Orchestration checks an answer's claims against its sources (`functions_claim_check.py`) and can gather again. Classic chat has neither, so a result that does not answer the question goes straight into the reply.

## Technical Details

### Files Modified

- `application/single_app/functions_source_review.py`
  - `build_research_temporal_context(current_datetime, time_zone)` now builds the context in the request's IANA zone. It includes:
    - the local date, weekday and time;
    - the UTC offset;
    - the UTC date and time;
    - `time_zone` and `time_zone_known`.
  - The zone is loaded with `zoneinfo`. A missing zone, a folder name such as `America`, an unknown name or one that is too long gives UTC with `time_zone_known: false`.
  - `research_temporal_context_line` writes the one line every research prompt now uses, for example: `Current date and time for the user: Monday, December 7, 2026, 19:03 (America/Chicago, UTC-06:00). In UTC it is 2026-12-08T01:03:00+00:00.` Without a zone, it says the date is UTC and that the user's own date may differ.
  - A `time_zone` argument is now taken by:
    - `build_research_search_prompt`;
    - `build_deep_research_query_plan`;
    - `perform_source_review` and `perform_source_review_async`;
    - `build_deep_research_ledger`.
  - The link planner and the deterministic Deep Research queries are given the result's own context. Before, each built a new UTC one.
- `application/single_app/route_backend_chats.py`
  - `perform_web_search(..., time_zone=)`:
    - the Foundry search request names the user's date;
    - the Foundry and Web IQ result messages end with the same date line, so the model writing the reply has it too.
  - `perform_research_web_searches(..., time_zone=, coverage_client=, coverage_model=)` passes the zone to every search and plan, and runs the new coverage step (below).
  - Both classic chat routes pass `get_m365_display_time_zone()`, the request's validated browser zone, to:
    - the searches;
    - Source Review;
    - the research ledger.

    They also pass their chat model as the coverage client. A "Searched again for …" thought appears when a follow-up search runs.
- `application/single_app/functions_web_search_coverage.py` (new)
  - `check_web_search_coverage` makes one strict-schema model call with the question, the current time line and the search results. It returns `{answered, missing, follow_up_query}`.
  - `web_search_not_found_message` builds the typed fact given to the reply model: `{"type": "web_search_coverage", "question_answered_by_results": false, "not_found": ..., "searches_made": [...]}`.
- `application/single_app/functions_orchestration_adapters.py`
  - The web search, Deep Research and linked-page steps pass the turn's `time_zone`.
- `application/single_app/functions_workflow_runner.py`
  - A workflow's URL Access review passes the zone the run records, which is already set around the run.

### The Coverage Step

This step runs in classic chat only, for a normal web search: not Deep Research, and not an orchestration step, which has its own claim check.

1. After the searches, one check reads the question and the results.
2. If the results do not answer the question and the check names a follow-up query, that one search is made, and the check runs again over all the results.
3. If the question is still not answered, the reply model is given the typed fact. The fact names what was not found and the searches made, so the reply can say so plainly.

At most two checks and one extra search run per turn. Nothing reads or rewrites the reply's wording.

If a check cannot be made (model error or no results), it is logged, and the reply is written from the results as before.

### Testing

- New `functional_tests/test_web_search_local_dates_and_coverage.py` covers:
  - the Chicago and Kolkata contexts and invalid zones;
  - zone threading through the query plan, Source Review and the evidence message;
  - the verdict schema and the not-found fact;
  - follow-up then not-found, follow-up then answered, answered first time, and no step in Deep Research.
- Updated `functional_tests/test_deep_research_query_planning_and_ledger.py` for the new date line.

## Validation

- Before: at 01:03 UTC on 8 December, a Chicago user's search request said `Current UTC date: 2026-12-08 (December 8, 2026).`
- After: it says `Current date and time for the user: Monday, December 7, 2026, 19:03 (America/Chicago, UTC-06:00). In UTC it is 2026-12-08T01:03:00+00:00.`
- Before: a classic chat search whose only source did not answer the question went straight to the reply.
- After: one targeted follow-up search is made. If that also fails, the reply model is told, as a typed fact, that no source was found.
