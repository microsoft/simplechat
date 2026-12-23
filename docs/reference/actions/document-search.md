---
layout: page
title: "Document Search"
description: "Reference for the Document Search SimpleChat action."
section: "Reference"
audience: user
version: "1.0.160"
---

<!-- action-slug: document-search -->

{% include media.html src="reference/actions-document-search-configuration.png" alt="The Document Search configuration pane noting that the action uses internal search and the current user's access, with default scope, result limit, windowing, and summary settings." title="Document Search action configuration" capture="Capture the Document Search action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Searches accessible SimpleChat documents, retrieves chunks, and summarizes documents using current user access.

## When to use it

- **Choose it when** an agent should search workspace documents as one of its own tools, alongside its other actions.
- **Choose something else when** a person is asking a one-off question of their documents: ordinary chat search, or Orchestrate, already does that.

## Example request

> Find what our travel policy says about booking rental cars, and quote the section.

## What an admin sets up

- Agents turned on (**Enable Agents**). No credentials: it reads with the access of the person asking.
- The personal, group, or public workspaces the agent should search are turned on, and their documents have finished processing.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.

## When an agent with this action is asked in chat

Implemented in version: **1.0.160** (`application/single_app/config.py`).

When a chat turn is sent to an agent that has this action, and the chat's own
search gave the agent no documents, SimpleChat runs this action's
`search_documents` once for your request before the agent answers. That is the
case when you selected no documents and the agent has no assigned knowledge
results for the request.

- The search uses the action's own settings (allowed scopes, default scope and
  result limit), as if the agent had called it with your request as the query.
- Its results are the first thing the agent sees, and they are cited with the
  reply like any call the agent makes.
- The agent can still call the action again with its own query.
- A search that fails reaches the agent as the action's result, so the agent can
  say the documents could not be read.

The search does not run when you selected documents, when the agent's assigned
knowledge gave results, when the agent continues after you answer its questions,
for an agent another agent calls, or for an Orchestrate step.

Before 1.0.160 the agent was told that it had not searched yet, and it had to
search on its own. An agent whose instructions say to search only selected
documents did not, and asked you for the document instead.

## Before you start

- Accessible personal, group, or public workspace content; no external credentials.
- Users also need access to the action through workspace or governance policy where applicable.


## Configuration overview

Document Search can be narrowed without granting the agent any access the user does not already have. Choose the allowed scopes:

- **My workspace** for the signed-in user's personal documents.
- **Group workspaces** for groups the signed-in user can access. Choose all accessible groups or restrict the action to selected group IDs.
- **Public workspaces** for public workspaces the signed-in user can access. Choose all accessible public workspaces or restrict the action to selected public workspace IDs.

At runtime, SimpleChat intersects those action settings with the current user's group and public workspace access. A disabled scope is rejected even if the user asks for it explicitly.

Set the default result limit with the slider or number input. The UI slider covers 5–100 results for normal setup, and the number input accepts values up to the existing backend maximum of 500 for specialized actions.

## Summary and windowing controls

The window unit controls how much source material goes into each summarization pass. Use **Automatic** when SimpleChat should choose the amount, **Fixed size** when a predictable number of pages or chunks is needed, or **Percent of document** when long documents should be sampled proportionally. Only the selected sizing value is stored; unused values are cleared to avoid conflicting instructions.

Focus instructions tell the summarizer what to prioritize, such as contract dates, safety incidents, or implementation steps. Window summary and final summary target lengths are stored as page targets from the Modern interface sliders. Legacy free-text values, such as word counts, are preserved as custom values and can be reset to page-based targets.

The Modern interface editor no longer offers ad hoc custom fields. Use **Advanced → JSON** only to review preserved legacy values.

## Reading accessibility and formatting metadata

The action includes a `get_document_accessibility_report` function for agents that review documents for accessibility or house style. It returns supported native accessibility/structure data, the style inventory, and detected issues. Retained authorized active PDF/PPTX sources can be inspected locally on request; stored legacy reports do not certify unavailable native fields.

Fixed/Implemented in version: **0.261.437**
(`application/single_app/config.py`).

Document-bound Orchestrate actions now declare a typed reading purpose:
`document_read_mode="content"`, `"native"`, or `"mixed"`. Native inspection is
offered and admitted only for compatible source formats and purposes; task
wording is not the capability boundary. Older plans without this field retain
format-compatible access.

CSV content remains readable, but a CSV has no supported native accessibility
inventory. Row-exact calculations across files use the separate typed
calculation path, not a native-property report or indexed preview. Multi-file
requests retain each source's identity and current access checks, including when
content reading and native inspection are both requested.

See [Calculate across selected files]({{ '/guides/calculate-across-files/' | relative_url }}).

From **0.261.399**, workspace Excel files also expose native workbook properties, cell notes/threaded comments, object alternative text/decorative flags, formatting/layout and header/footer expressions. Modern `.xlsx`/`.xlsm` inspection has explicit saved-state coverage limits; legacy `.xls` is best effort. Use the report for the bounded workbook-wide inventory and document search for sheet/cell-addressed `Excel native inspection` evidence. Enhanced-citation workbooks still index a schema preview plus native evidence, not the complete worksheet data.

- Choose which stored parts to return with `sections` (`accessibility`, `style`, `issues`); all three are returned by default. Opt-in Word `comments` inspection is separate.
- Pass `page_number` to also get that page, slide or Excel indexed evidence segment's stored text. Excel segment numbers are not physical print-page numbers.
- The workspace report does not grant access to chat uploads. Retained authorized active Excel, PDF and PPTX sources can be inspected without re-uploading. Missing source bytes may require explicit re-upload/reprocessing; access holds and sanitized active representations are never bypassed.
- The issues list is heuristic. It is not a formal WCAG, Section 508, or PDF/UA conformance check. To apply your own rules, write them into the agent's instructions and have it compare them with the returned values.


### Format-compatible native requests

Fixed/Implemented in version: **0.261.439**
(`application/single_app/config.py`).

`sections` and `native_section` are different arguments. The report's
`sections="comments"` option supports modern Word review comments and Excel
notes/threaded comments; it is not the PDF/PPTX comment reader. Use
`accessibility`, `style`, or `issues` for their supported native report, and
content reading for presentation reviewer context.

Bound document actions receive each source's supported report sections. One
known incompatible comment-section request can be corrected before any source
read, within the existing function-call limit. Repeated incompatible requests,
failed source reads, stale cursors and access refusals do not gain automatic
replay. A rejected request does not establish that the source is missing.

### Source-backed PDF/PPTX inspection

Fixed/Implemented in version: **0.261.424**
(`application/single_app/config.py`).

Use `native_section` with `all`, `properties`, `structure`, `objects`, `artifacts`,
`content`, or `issues`. Its default `comments` value maps to `all` for PDF/PPTX;
it does not add a PDF/PPTX native-comment API. Follow
`native_inspection.page.next_cursor` in `native_cursor` while `has_more` is true.
Page size is 1-200 records with a separate response-byte limit; long records have
explicit fragments. Cursors are tied to the source bytes, document revision and
section. A complete returned page is not necessarily a whole-file inventory.

For PowerPoint object inspection, pass `native_slide_number` with
`native_section="objects"` to page only that exact slide's native objects. Native
object records retain XML ordinal and direct text/completeness. Focused cursors
use their own schema revision and cannot be reused for another slide, a different
section or an unfiltered inventory. `page_number` remains the separate option
for stored page/slide chunk text.

Omit `native_slide_number` for the normal unfiltered request. A supplied value
must be a positive integer; explicit zero, negative, Boolean or otherwise
invalid values are refused by the native owner rather than treated as omission.

From **0.261.439**, PDF native `content`/`all` inspection includes source-bound
page annotations, even when the PDF has no semantic tag tree. It preserves
decoded native annotation contents, author/subject/date fields, reply-object
references and available State/StateModel values with explicit field states.
Supported `/OBJR` annotation references also bind their actual contents to the
logical element. An absent resolution field is not an inferred done state.
Unresolved objects, malformed fields and inspection limits remain explicit.

Native pagination schema **1.1** includes these annotation records. Cursors from
the older schema are not silently reused. Continue using the cursor returned by
the current inspection with the same source and section.

`inventory_complete` describes extraction; `has_more` and the verified returned
page chain describe delivery. An earlier partial chain can be followed by a
complete chain for the same source without the source statements conflicting.

`native_properties` and object `native_fields` distinguish `absent`,
`present_empty`, `present_value` and `inaccessible`. PDF logical elements retain
supported content references and bound text; raster resources are not all
graphics. PPTX objects retain available object-linked styles and slide-local
placeholder origins. Unresolved data must not be inferred from appearance,
nearby text, or an empty compatibility field.

Source-only Orchestrate native-audit answers validate `native_audit` fact
references and render factual tables from the retained values. From **0.261.425**,
new composition also requires the requested customer explanation, not just a
fact-set reference. Checking and correction share the native contract and assess
the rendered answer. A missing property or unsupported check is disclosed
alongside useful findings, rather than treated as execution failure. Unsupported
claims still require correction; exact source values are not rewritten by the
model. This does not replace mixed research/computed answers or establish
standards compliance.

From **0.261.439**, native-answer preparation/checking uses
`native-audit-answer-v5`. Literal native values containing `|` are escaped when
serialized into customer-answer table cells, including inline code, while the
stored native value stays unchanged. Prose, fenced examples and table delimiters
are not globally rewritten. Older checked preparations are revalidated under the
new contract during an explicitly admitted retry; this does not authorize
repeating source acquisition or outgoing effects.

From **1.0.180**, preparation uses `native-audit-answer-v6`: the model returns
`cited_facts`, the ids of at most 40 facts its answer relies on. After the answer
the server writes a summary per file (records reviewed, coverage, and facts by
state) and a table of only the cited facts, with values written by type (text in
quotation marks, yes/no, lists, `name: value` members) rather than as JSON. Every
inspected record is kept with the answer as the step's `records-v1` output
`native_evidence` (fact id, file, location, field, state, reason, readable value,
exact value JSON and its SHA-256). It is not a file. When the user asks for the
evidence as a file, the plan binds a normal `render_file` step to
`native_evidence`, in the same plan or from a later turn's retained results. A
check saved under the earlier answer contract has its answer written again.

Fixed/Implemented in version: **0.261.426**
(`application/single_app/config.py`).

Native-audit composition uses canonical source field states, not normalized
display defaults or an action's paraphrase. An absent description/title must not
be called an exact native empty string. Supporting page-chunk citations from
the authorized inspected document/version can accompany native findings;
invented, unselected, or stale-source references remain invalid.

This tool does not return rendered page images or compare every visible item
with its tags. A complete native inventory is not a completed visual review.
The answer should deliver the supported findings and clearly disclose that
boundary. The Image control generates illustrations; it does not add PDF
visual inspection.

This read runs no new OCR/vision job and starts no bulk re-ingestion. Older
Search chunks remain unchanged until explicit processing refreshes them.

### Native Word review comments

Fixed/Implemented in version: **0.261.422**
(`application/single_app/config.py`).

For workspace `.docx`, `.docm`, or `.dotx` files, call
`get_document_accessibility_report(document_id=..., sections="comments")`.
This uses the existing authorized original-file reader and Word parser, returning
`word_inspection` with parsed comments, supported linked replies, inventory counts,
and limitations. Normal accessibility/style/issue calls do not add this original
file read.

This is useful for checking what a reviewer actually wrote, independently of
document prose or a search summary. Anchors are limited to 300 characters;
`anchor_complete` distinguishes a complete parsed range from bounded or
unavailable text. Resolution is known only when `resolution_available` is true.
Relationships come from supported Word metadata, not guesses about author names
or reply wording.

Excel cursors, worksheet/cell filters, and non-comment native sections do not apply
to Word. A comment-only request for an unsupported format, missing original, or
malformed package fails explicitly; it does not certify that there are no comments.
Stored Word style metadata can be absent while original comment inspection is
available. A combined comments/style/accessibility/issue request still requires
the stored sections; a successful comment read does not certify missing style or
issue data as empty. This does not grant native-report access to chat-only uploads.

### Selected sources in Orchestrate

Implemented in version: **0.261.419** (`application/single_app/config.py`).
When an orchestration plan uses this action for selected workspace files, it can
declare their exact IDs as `arguments.document_ids`. Inspect the Run view's source
chips before approval; its existing narrowing controls can remove individual
files from that step.

This declaration is enforced on the server, not just added to a model instruction.
Native metadata, chunk, summary and search reads stay within the bound files and
the action's configured workspace restrictions. Omitting an ID filter on a tool
search does not broaden it to the whole workspace.

No separate Search or Analyze step is required solely to make native inspection
count as selected-source work. Supported native facts and citations travel through
the retained action result to the answer, including explicit inspection limits.
A denied or unavailable report is not a successful inspection; a missing property
inside an available report must still be distinguished from an inaccessible one.
This does not add native-report access for chat-only attachments.

### Loading failures and recovery

From **0.261.421** (`application/single_app/config.py`), shared plugin discovery
reuses the registered Python module instead of creating another copy of the
document reader. This fixes selected-document actions being rejected before their
first read even when the plan and source permissions were valid.

Run details distinguish a tool initialization or reader identity failure from a
failed document read and an action that returned no function results. For a reader
identity failure, ask an administrator to repair/update the application before
retrying; changing the model, increasing timeouts, or re-uploading the same source
does not fix that loading defect.

The source checks and native-inspection limits are unchanged. A missing report or
unavailable native property does not become evidence of absence or compliance.

### Paged Excel inspection

Implemented in version: **0.261.408** (`application/single_app/config.py`).
Use `native_section` to request `comments`, `tables`, `objects`,
`property_records`, `custom_properties`, `extended_properties`, `defined_names`,
`hyperlinks`, `validations`, or available `image_analyses`. The default is
`comments`. `native_page_size` accepts 1–200 records, with a separate response
byte bound. Follow `excel_inspection.page.next_cursor` using `native_cursor`
while `has_more` is true. Explicit long JSON record fragments require their
continuation before the record is complete.

Fixed/Implemented in version: **0.261.425**
(`application/single_app/config.py`).

For a broad workbook audit, `native_section="all"` pages across every supported
inventory section in deterministic order. Each record identifies its
`inventory_section`; section counts include supported sections with zero records.
For a narrow question, keep using a focused section instead of reading the
entire supported inventory. `all` preserves the same page/byte limits and does
not enumerate every worksheet cell, run macros, calculate formulas or start
new image analysis.

Copy the opaque `next_cursor` unchanged, with the same document and native
section. A valid completed page chain removes stale continuation warnings; a
last page alone does not establish that earlier records were inspected. Native
field absence and unsupported checks remain answer content. Invalid request
parameters, changed/denied sources and parsing failures remain genuine errors,
not empty inventories.

`sheet_name` and `cell_range` read an A1 range of at most 2,000 saved cells,
including formula text/cache availability, without executing formulas.
Compatibility copies of threaded comments are not extra genuine notes.
Native evidence segment citations are not Excel print-page numbers.

See [Inspect Excel workbooks]({{ '/guides/inspect-excel-workbooks/' | relative_url }})
for table headers, saved values, and large-file workflows.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
