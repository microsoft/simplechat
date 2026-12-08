# Selected Sources Described by Their Stored Titles, and Offered as Choices Fix

Version: 1.0.100
Fixed in: 1.0.100

## Issue

In test run 19, on 1.0.93, a request that named a selected file by what it is could not be
matched to that file.

- **FEMA-08, turn 2.** The user wrote "Use the structure from the reference briefing." All 16
  files were selected, one of them `fc1-ics-201.pdf`, an ICS 201 incident briefing.
- The request resolver asked a clarification. The planner then asked a `conversation_target`
  question ("which item do you mean") that took "the reference briefing" to be the earlier
  situation report, and offered no file as a choice.

## Root cause

- The resolver was given each selected source as `document_id`, `file_name`, `source_kind` and
  `availability` only (`resolver_source_context`). The planner's `selected_sources` had the same
  identity plus table structure. Neither was told what a document is, so a file whose name does
  not say "briefing" could not be recognised as one.
- The document record already holds what it is: its stored `title` and `abstract`, from metadata
  extraction or the file's own properties. The source manifest read the title only to build a
  display name, and never read the abstract.
- A "which item" question could only offer what its author wrote as choices. Nothing put the
  selected sources beside the conversation items, so the planner's question offered the earlier
  report alone.

## Technical details

### Files modified

- `application/single_app/functions_mixed_source_orchestration.py`: each authorized manifest
  entry carries the document's stored `title` (at most 160 characters) and `abstract` (at most
  400), whitespace collapsed, or `None` when the record holds none. No model call is made.
- `application/single_app/functions_orchestration_source_context.py`:
  - `build_selected_source_context` adds `title` and `description` (the stored abstract) to each
    selected source's planning entry, only when the record holds them. They are not part of the
    planning revision fence.
  - The 32 KB planning context budget leaves out descriptions first and then titles, the last
    sources first, after table samples and before any table structure or identity. The
    instructions tell the model that a large selection can leave them out, so an entry without
    one does not mean the document has none.
  - `resolver_source_context` gives the resolver `title` and `description` too.
  - `offer_selected_sources` (new): for a `conversation_target` question whose
    `clarification_context.document_ids` names selected sources, the server adds each named
    source to the choices of the field `clarification_context.field` names, beside the
    conversation items the author wrote there. A choice's value is the document ID, its label
    the stored title (or the file name), and its description the file name and stored abstract.
    A closed (enum) field has the IDs added to its enum; a plain string field becomes an open
    choice field.
  - Typed refusals the planner can correct: `which_item_field_required` (no field, or one the
    question does not have), `which_item_field_not_choices` (not a string field, or a files
    field) and `which_item_choices_over_limit` (more than 40 choices). `WHICH_ITEM_CORRECTIONS`
    holds the one sentence each adds to the correction.
  - `SOURCE_PLANNING_INSTRUCTIONS` describe `title` and `description`, and tell the author of a
    `conversation_target` question to name in `document_ids` every selected source that could be
    the item, and the field that asks it, without writing those sources as choices itself.
- `application/single_app/functions_orchestration_planner.py`: the planner's question path calls
  `offer_selected_sources` after `validate_source_clarification`, and a refusal goes back to the
  planner with its typed reason, like the other selected-source refusals.
- `application/single_app/functions_orchestration_context.py`: `enrich_planner_candidates` gives a
  selected document's candidate entry its stored title in place of the composer's label.

### Design

- Typed facts only: the stored title and abstract come from the document record, and which
  sources could be the item is the model's judgment from those facts. Nothing matches words in
  the request to file names or titles.
- The planner remains the one author of questions to the person; the resolver's question still
  reaches it as an open question with its `clarification_context`.
- The server writes the source choices, so every offered source is a real, available selected
  source, labelled from its record.

### Testing

- `functional_tests/test_orchestration_selected_source_titles.py`: stored title and abstract in
  the manifest, the candidate, the planning entry and the resolver's payload; descriptions and
  then titles left out last-first under the budget, identities kept; choices added to open,
  closed and plain fields; each typed refusal; and the full planner correcting a missing field,
  then publishing the question with the briefing as a choice.

## Validation

- Before: the resolver and the planner saw `fc1-ics-201.pdf` by file name only, and the "which
  item" question offered the earlier report alone.
- After: both see "ICS 201 Incident Briefing" and its abstract, and a `conversation_target`
  question that names the briefing offers it, labelled by its title, beside the earlier report.
- A document with no stored title or abstract is shown as before, by its file name.
