# Hand-off PowerPoint Deck Fix

**Version: 1.0.212**

Fixed in version: **1.0.212**, recorded in `application/single_app/config.py`.

## Issue

From 1.0.210 a request handed off to a one-time workflow gets the files it asked
for, in every export format except one: a PowerPoint deck. A hand-off output in
PPTX was refused when it was drafted ("A hand-off cannot make a pptx file
yet."). Chat turns already make decks: in test run 23, four cases made a .pptx
in chat. A person who asked for a deck in a request that was handed off got no
deck.

## Root cause

A hand-off decides what each file is made from by the source kinds its export
registry profile reads, never by its format, and its file task renders with the
same registry renderer chat uses. The renderer could already make a deck from a
structured value. The gap was in what writes that value.

A content task states the shape of its JSON output as an authored schema in its
output contract, and that schema is a bounded subset of JSON Schema: no `$ref`,
`$defs`, `oneOf`, `anyOf`, `if`/`then` or patterns. The prepared slide deck
schema uses all of them, so the task could not be given it. A workflow task's
check also returned only reason codes (`output_schema_mismatch`, a count), not
the differences, so the model could not correct a deck the file would refuse.
The draft service therefore refused every profile that reads a structured value
and has a schema of its own. Today that is only the deck, but a later format
with such a profile would have been refused the same way.

## Technical details

### The fix, as a class

A task output written for a registry file is held to that file by the file's
own schema and checks, wherever the task runs. Nothing in hand-off or workflow
code names a format.

- **One prepared-content check** (`functions_generated_file_exports.py`):
  `check_prepared_content(output_format, profile, value, available_images=None)`
  validates a value against the registry profile's schema
  (`prepared_content_schema`, the catalogue's `input_schema`) and, for a slide
  deck, runs `prepare_generated_slide_deck`, the deck preparation chat's
  compose step is held to: counts, limits, geometry and text fit. It raises the
  owners' typed errors with their differences.
- **A workflow output contract names its file** (`functions_workflow_definitions.py`):
  `{"kind": "json", "prepared_for": {"output_format", "profile"}}`. Only the
  names are stored; the pair must read a structured value and not read
  workspace documents, and it takes no authored `schema` or `expected_count`.
- **The task is told and checked** (`functions_workflow_validation.py`): its
  instruction carries the registry schema (and, for a rich-media format, that
  no images are supplied). `validate_workflow_task_output` maps a refusal to one
  of four closed codes, `output_profile_schema_mismatch`,
  `output_profile_count_mismatch`, `output_profile_layout_invalid` and
  `output_profile_limit_exceeded`, with at most eight differences under
  `prepared_content`: paths, rules and measurements, never content.
- **Corrections get the differences** (`functions_workflow_runner.py`): the task
  check's deterministic step returns `{"code", "issues"}` for that code, so the
  format correction sees what the file refused, as chat's compose correction
  does. The check reads the contract with the registry schema
  (`workflow_check_contract`), so the correction is held to the same shape.
- **The answer check reads content fields only** (`functions_claim_check.py`):
  `answer_content` reads a single-value answer whose schema marks content
  fields (`x-content`) by that schema (`WHOLE_ANSWER`), so a slide's
  measurements and counts are not checked as claims. Chat's deck schema already
  marks them.
- **The compiler refuses an unchecked deck** (`functions_workflow_flow.py`): a
  file task whose profile has a schema of its own needs every producer of its
  input to name that file in `prepared_for`.
- **The hand-off writes it** (`functions_workflow_handoff_builder.py`,
  `functions_workflow_drafts.py`): every structured-value content task now
  carries `prepared_for` for its output's format and profile (it carried an
  authored `{"type": ["object", "array"]}` schema), and the draft service's
  refusal clause for schema'd profiles is gone. Only the two document profiles
  (`assembled_document_v1`, `document_transform_v1`) stay refused.
- **The editor keeps it** (`functions_workflow_assist_editor.py`): the
  projection of an output contract keeps `prepared_for` as saved.
- **Planner text** (`functions_orchestration_planner.py`): a file whose profile
  reads a structured value, such as a slide deck, is written from the report
  and held to that profile's own schema.

### Two points settled during the build

- **An image shape in a hand-off deck.** A hand-off run has no generated images.
  Before this change such a deck would have passed the deck check (image
  references are opaque there) and then been refused at render
  (`unsupported_content`, rule `image_that_was_not_supplied`), losing the whole
  deck. Now the check is given the images the task was supplied (none), and an
  image shape is a schema difference with rule `image_unavailable` and its path,
  returned to the model for correction before the file is made. Chat passes no
  image set, because its composition places images itself (`place_deck_images`).
- **A refused deck with the answer check off.** The runner validates the task's
  output once, with no correction. A deck the file refuses leaves the task
  `invalid` with the closed code (error "Output requirements were not met:
  output_profile_...."). The content task is on the file branch, so with the
  partly-complete ending (1.0.211) the file task after it is skipped
  (`source_not_produced`), the deck is reported not delivered with its reason,
  and the run ends partly complete with its report and the other files.

### Limits

| Limit | Value | Owner |
| --- | --- | --- |
| Slides, shapes, images per deck | 200, 2,000, 60 | `OfficeRenderLimits` |
| File size | 32 MiB and the user's remaining quota | renderer |
| Differences returned per check | 8 | `check_prepared_content`, `_schema_issues` |
| Corrections | `workflow_completeness_max_corrections` (default 2) | task check |
| Tasks per deck | 2 (content and file), within the task limit and 12 outputs | 1.0.210 |
| Run time | the hand-off's 24-hour deadline | 1.0.210 |

A deck longer than a model reply can hold ends as invalid JSON; decks are not
split.

### Files modified

| File | Change |
| --- | --- |
| `functions_generated_export_registry.py` | `prepared_content_schema` |
| `functions_generated_file_exports.py` | `check_prepared_content` |
| `functions_generated_office_adapters.py` | `available_images` and `image_unavailable`; `slides_over_limit` detail |
| `functions_workflow_definitions.py` | `prepared_for` in output contracts, `normalize_workflow_prepared_for` |
| `functions_workflow_validation.py` | Closed codes and differences, instruction, `workflow_check_contract` |
| `functions_workflow_runner.py` | The task check returns differences and reads the check contract |
| `functions_claim_check.py` | `answer_content` reads a single value by its content-marking schema |
| `functions_workflow_flow.py` | The file task's `prepared_for` rule |
| `functions_workflow_handoff_builder.py`, `functions_workflow_drafts.py` | `prepared_for` on structured content tasks; schema'd profiles accepted |
| `functions_workflow_assist_editor.py` | Keeps `prepared_for` |
| `functions_orchestration_planner.py` | Hand-off outputs text |
| `config.py` | 1.0.212 |

### Tests

| Test | Covers |
| --- | --- |
| `test_workflow_handoff_format_parity.py` (new) | Every registry format and profile chat can make is made by a hand-off unless it reads workspace documents; every chat composition file profile can be written for its file; a format added to the registry later is made with no hand-off change |
| `test_workflow_output_contract_prepared_for.py` (new) | Contract accepts and refusals; the instruction's schema and image line; each closed code with its differences and no content; content-only claim reading; the answer-check-off outcome; the correction loop keeps the corrected deck |
| `test_workflow_deck_materialization.py` (new) | A real deck rendered by a file task into the run's conversation, opened with python-pptx, replayed without a second upload; the compiler's `prepared_for` rule |
| `test_workflow_handoff_file_outputs.py` (updated) | The deck is accepted; deck without instructions, with a title, and the transform profile are refused with typed codes; structured content carries `prepared_for` |

## Validation

Before: `{"deliverable": "deck", "output_format": "pptx", "profile": "prepared_slide_deck_v1", ...}`
in a hand-off blueprint was refused, `handoff_output_profile_unsupported`, "A
hand-off cannot make a pptx file yet."

After: the same output builds a content task with `prepared_for` and a file
task; the content task is held to the deck's checks and corrected from their
differences; the file task renders a .pptx into the run's conversation, and the
chat message carries its card.

## Not in this change

- Chat's Word and PDF pre-render content check (`check_prepared_file_content`,
  which renders text content and returns a refusal to its author before the file
  step) is not applied to a hand-off's Word or PDF content tasks. A refused Word
  or PDF render from a hand-off stays `render_refused:<code>` for that file.
  Follow-up.
- Only the hand-off builder writes `prepared_for`. The workflow editors keep it
  as saved but do not offer it.
- A hand-off deck places no generated images.
