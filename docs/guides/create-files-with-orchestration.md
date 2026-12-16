---
layout: page
title: "Create files with orchestration"
description: "Plan several files from the same retained results and recover an individual output."
section: "Guides"
audience: user
version: "0.261.369"
---

## Availability

This guide describes Gather / Reason / Render orchestration plans, which are
the only plans created when Chat Orchestration is enabled. Retained-result
foundations arrived in **0.261.125**, the shared renderer in **0.261.126**, and
the single-contract rollout in **0.261.139**, recorded in
`application/single_app/config.py`.

An administrator must enable Chat Orchestration and the capabilities needed for
the requested output. Ordinary chat exports, standalone Analyze/Compare and
workflow output settings are separate and keep their existing behavior. Plans
created by an earlier orchestration version cannot be reopened or rerun; start a
new request to create files with the current contract.

See [orchestration settings]({{ '/admin/orchestration/' | relative_url }}) for rollout and permissions.

## Ask for the result and its representations

{% include media.html id="slide-generated-deliverables" %}

Use the slide to choose the representations you need, then verify the plan
has an actual file-producing task for each one. The supported formats and
delivery limits below take precedence over a requested or pictured output.

Describe the work once, then name the files you need. For example:

> Analyze the selected contracts. Prepare a table of findings and one report.
> Give me the findings as CSV, and the same report as Word and PDF.
> Do not browse the web.

The intended plan retains the findings and prepared report so each file can use
the same completed work. It should not analyze the contracts again merely to
produce the second document format.

You can also request source-free content:

> Prepare a sample configuration with the fields I specify, then save the same
> structured configuration as JSON and YAML.

Such a plan does not need a search task or invented document sources. Likewise,
selected documents do not require a redundant search when the requested analysis
can use them directly.

## Use selected spreadsheets without pasting their rows

Since **0.261.355**, planning checks explicitly selected sources before resolving
the request. For supported spreadsheets, it can read ordered column names,
visible worksheet names and a few sample rows while preparing the plan. This is
read-only discovery: in Review mode, computation and file creation still wait
for approval. The version is recorded in `application/single_app/config.py`.

For example:

> Calculate totals and category subtotals from the selected ledger. Show a bar
> chart with its data table, and export every original row as XLSX in the
> original column order.

The plan should use the complete uploaded source for calculations and retain
the original native records for the export. Samples are not the complete
dataset and must not supply totals or replace the original rows with generated
text. Only a Render task produces the downloadable CSV or XLSX.

A register or summary table that a writing step prepares states what its rows are: one for
each item of a table the plan read, the items a stated condition selects, or rows it writes
itself. The app counts the rows against that statement. If they differ, the file is still
delivered, and the reply's **Record notes** say what was declared and what was written. A file
of every row of a table, in columns that table holds, is made from the table itself.

When the step has no value for a cell, the cell is left blank in the file. If the plan expected
a value in every row of that column, the **Record notes** say how many rows have one, such as
`3 of 4 rows have a value in "gross_beds"`. A blank cell means the value was not found, not zero.

The planner may still ask which worksheet, source or reporting rule you intend.
It should not ask you to paste an available selected file merely because its
contents are not embedded in the planning prompt. Large files, unusual headers
or complex workbooks can exceed discovery limits; a limited preview does not
mean the upload is missing. If a source changes after planning, create and
review a fresh plan rather than applying an old schema to the replacement.

Version **0.261.369** fixes a source-preparation error that could prevent selected
spreadsheets from reaching plan review. Future requests use a bounded,
ETag-checked source download. No re-upload or historical conversation repair is
required by this code change; it does not automatically retry failed requests.

## Check that the plan delivers what you asked for

Since **0.261.138**, a plan lists what you asked to receive before its steps. The
approval card and the plan panel show it under **You asked for**, with the step that
produces each item. Use it to confirm the plan will create a real file: a file is
created only by a Render task, and text or a table in the chat answer is not a file.

If something you asked for cannot be produced here, it stays on the list marked
**Not available**, with the reason the server reports, for example "This file format
is not available for this plan." The rest of the plan still runs, and the answer says
once, in its **Delivery notes**, what was not delivered. A plan is never approved on
the promise of a file that no task creates.

## Ask for images in a report or deck

Ask for the images in the same request, for example:

> Create a Word file for my report on the first three presidents, with an image of
> each president.

When image generation is enabled, the plan generates each image you asked for as its
own task, writes the report with each image where it belongs, and renders the Word
document with the images embedded. Approving the plan is your consent to generate them;
in Run automatically mode, your request is. The images also appear inline in the chat
answer, where you can view and edit them as usual. DOCX, PDF, and PowerPoint files embed
images; CSV, XLSX, JSON, YAML, XML, Markdown, and text files do not. A file embeds a copy
of each image in a format and size the document accepts, so a large or WEBP image is
converted for the file while the chat keeps the original.

Generated images follow the visual style you ask for, including photorealistic images,
and are captioned as AI-generated. Web search returns text and links only, so a report
links authentic sources rather than copying their pictures or presenting generated images
as web-sourced photographs. A plan generates at most four images; when you ask for more,
the rest are listed as not available. Images the planner only suggests stay approval
cards, which never appear in a file. An image the plan generated never shows an
**Approve** button, so it is never paid for twice.

If an image cannot be generated, the report and file are still produced without it, the
run is reported as incomplete, and the delivery notes say how many images were created.
Because the attempt already has its file, the conversation recovers it file by file; ask
again to generate the missing image. If the image service declined the image prompt, ask
again with a different description.

## Review the file tasks before running

Use the [plan review and editor]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }}) to check
what will be computed and what will be exported.

**Gather** acquires inputs. **Reason** produces reusable findings, records, text
or other prepared content. **Render** creates the requested files. These labels
describe purpose rather than three compulsory consecutive stages.

Check each **Planned file** against your request: its name, format and source
result should be clear. Several file tasks may use the same named result.
Retained results and planned files are not download links or proof of completion.
Analysis or composition without an explicit Render task does not automatically
attach a file.

For a table, specify the columns and their order when that matters. Nested data
cannot be silently flattened into CSV. If the available findings do not already
have the required table shape, ask for a Reason task that prepares it explicitly.

To change a format, filename, column selection or prepared content, request a
validated plan revision. A file retry repeats the approved representation;
it is not an editor for the file's contents.

## Choose a compatible format

The server's shared file-format reference is authoritative. Not every retained
result can be rendered directly into every format.

| Requested format | Appropriate prepared input |
| --- | --- |
| CSV | Complete records with an explicit ordered selection of scalar columns, or, for a table whose columns are only known at run time such as a merge, every retained column in order. Spreadsheet-like formulas are protected as data. |
| XLSX | Complete typed records with explicit columns and a sheet name, or every retained column in order with an optional sheet name. Strings are not treated as executable formulas. |
| JSON | Complete records or a structured value, including nested objects and arrays. |
| YAML or YML | Complete records or a structured value using the declared safe serialization profile. YML is an extension alias. |
| XML | Complete records or a structured value using the typed XML representation. This is not automatic generation of an arbitrary requested XML schema. |
| Markdown | Prepared Markdown, without a second writing pass during export. |
| TXT | Prepared plain text rather than an implicit conversion of another document format. |
| Word (DOCX) or PDF | Prepared text or Markdown report content. Both formats can reuse the same report result. |
| PowerPoint (PPTX) | A prepared slide deck with explicit slide content and layout. Writing the slides belongs in Reason, not in the binary renderer or retry. |
| Word or PowerPoint from a reference | An inspected DOCX/DOTX or PPTX/POTX reference and complete prepared edits using `document_transform_v1`. Output stays DOCX or PPTX; this is not automatic PDF conversion. |

Rich document and slide features are limited to the supported profiles and
authorized assets. A request that needs another data shape or exceeds an output
limit should be revised, not silently truncated or changed to a different format.
The renderer cannot turn a preview, incomplete source coverage or pending
computation into a complete exported dataset.

### Reports with unavailable information

Since **0.261.399**, a narrative report can use the accepted findings even when
some requested conclusions cannot be established. The report states those gaps
in its actual content, just as the chat answer does; missing information alone
does not become a failed plan or a partially-completed error.

The prepared report is still checked and read in full before publication.
Its underlying evidence keeps its real coverage and limitations. This does not
permit a partial spreadsheet or record collection to masquerade as an exhaustive
dataset, invent values for required fields, or claim a file was created when its
renderer or publication failed.

For an eligible older attempt stopped at a complete-only narrative input,
**Use available information** prepares the answer and narrative files from the
saved accepted results without repeating source analysis or completed external
operations.

## Reuse a document or presentation

Since **0.261.321**, select or upload a populated Word/PowerPoint file or an
actual `.dotx`/`.potx` template and ask for either new content in its formatting
or selected changes to the existing content. For example:

> Use this presentation's formatting to create a new community-call deck from
> these release notes. Keep the title and closing-slide styles.

> Update the executive summary and dates in this Word report. Leave the other
> sections unchanged and disclose any missing figures.

The plan inspects the reference, gathers any new information, prepares the
changes, then renders a new file. It should not rebuild the reference as a
generic report or treat a content update as a file merge. The original remains
unchanged.

Delivery reports what was applied, left unchanged, skipped or unresolved.
Missing information can leave a useful draft rather than block every change.
In a refreshed document, an unfilled target keeps its old content. In a newly
created document, remaining example material is disclosed as reference
content, not verified new information. Review layout warnings when
replacement text is longer than the reference.

Refer to the generated file in this conversation to refine it next turn.
That creates another version; **Retry file** repeats the prepared edits rather
than collecting new facts. Forms, formatted workbook editing and supplied
JSON/XML instance editing are not included in this release.

See [Generated deliverables]({{ '/features/generated-deliverables/' | relative_url }})
for the distinction between prepared content, supported representations, and actual delivery.

## Follow each file independently

A run can finish one file while another waits for computation or a retry. Use
the current per-file state rather than a sentence in the answer to decide
whether a file exists.

Only a committed, currently authorized output has an available artifact link.
Successful siblings are independent: a PDF failure does not discard a completed
CSV or Word file.

If the browser loses the live stream, reopen the existing conversation or run.
The saved output state is the authority; sending the same request again is not
necessary merely to check progress. Since **0.261.141**, the live stream sends a
periodic keep-alive signal while a long render or a series of generated images
produces no visible progress, which helps keep a quiet connection from being
closed as idle.

## Recover a failed file

Retryable file failures allow **three automatic attempts in total**: the initial
attempt and two retries. Scheduled retry timing is recorded by the server;
refreshing the browser does not restart the budget.

After automatic attempts are exhausted, **Retry file** is available only when
the server permits a separate manual attempt. It targets that one output and
reuses its retained inputs. Completed reasoning and successful sibling files
should not run again.

If retry admission cannot be confirmed, retry the same action rather than
creating a new orchestration request. The interface retains the submission
identity needed to reconcile an uncertain response.

Files are recovered one at a time. When an attempt has files, the conversation
offers **Retry file** for each failed file rather than **Retry from failed step**,
so recovering one file never withdraws another that is already available. If
other work in that attempt failed, ask again to create a new plan.

Since **0.261.303**, a failed file says why it could not be created. A file built
from web search, linked pages, deep research, an agent or an action is checked
with your sign-in before it's published. If it was prepared where your sign-in
wasn't available, for example after a run waited for a long computation, it says
so. File retries run in the background without your sign-in, so the conversation
offers **Retry from failed step** for such a file instead of **Retry file**. That
retry runs from the chat, reuses the completed steps and creates the plan's files
again.

Retrying cannot repair an unsupported format, invalid data or revoked source
access. Restore the required access or revise the plan when its requirements
have changed. An authorization or storage outage is not proof that a previously
committed file has disappeared; current access must be verified before it is
offered again.

Rendering a file counts against its step's time limit. Since **0.261.141**, a
render still producing its file when that limit is reached is stopped before the
file is saved. The file shows **Failed** with the explanation that its step
reached the time limit, and the step's explanation says an admin can raise the
step timeout under **Admin Settings > Orchestration > Chat Orchestration >
Limits**. Because the same file would stop again under the same limit, this
failure does not offer **Retry file**. A file that was already being saved when
the limit passed is kept and stays available.

## Understand retained results and access

Retained task results carry data between steps and permit explicit reuse in the
same owner's conversation. They are not a new cross-conversation memory library,
and their reuse does not require saving every result into Fact Memory.

The saved material consists of task outputs such as evidence, findings, tables
and drafts, not a transcript of private model reasoning. A small displayed
preview is separate from the complete retained data used by a renderer.

Current source access and content-screening restrictions still apply when a
result is reused, rendered or downloaded. Keeping a snapshot does not preserve
permission after access is revoked. Deleting a conversation also invalidates
its retained results and private output access.

Files are private conversation artifacts by default, not automatically indexed
workspace documents. Workspace publication, external delivery, workflow
integration and audio generation remain separate capabilities.
