# Lineage-verified workflow result readers

Implemented in version: **0.261.107**, recorded in
`application/single_app/config.py`.

Workflow authoring/runtime integration was added in **0.261.108**.

Reader-policy alignment updated in version: **0.261.110**. An explicit empty
nested access policy is rejected rather than replaced by a different policy,
and `allow_partial` must be a boolean. Source lineage alone does not label a
raw-model result as an original Analyze run.

Updated in version: **0.261.117** with execution-scoped complete-record handles
and incremental collection indexes.

Updated in version: **0.261.120** for exact Repeat state receipts and mixed
iteration paths.

Updated in version: **0.261.231**. Readers no longer re-check the documents a
saved result came from. A saved or generated result takes its access from its
workflow and run; its contributing sources are kept as provenance. See
[Workflow Saved Result Source Re-check Fix](../fixes/WORKFLOW_SAVED_RESULT_SOURCE_RECHECK_FIX.md).

## Purpose and dependencies

This incremental foundation extends the existing `workflow-result-v1` store.
Tasks can select a named final output without receiving a display summary or
diagnostic notes in its place. Contributing sources stay attached to derived
results as provenance, so a later reader can see which documents a result came
from. They are not looked up again when the result is read or reused.

It uses `functions_workflow_results.py`, `functions_workflow_result_sections.py`,
`functions_analysis_access.py`, the
existing source resolver, and `functions_workflow_result_store.py`. No new
database container or execution engine is required.

## Authorized input interface

`load_workflow_task_input(workflow, run_id, task_id, reference, *,
output_name="authoritative", allow_partial=False, reader_user_id=None,
load_result=..., source_resolver=None)` returns `(prompt, receipt)`.

The workflow, run, task, and reference must come from an authorized server-side
lookup. The reader additionally verifies producer identity, immutable section
identity, and the receipts of every direct or transitively consumed result.
`reader_user_id` identifies the actual reader when it differs from the workflow
owner. The `source_resolver` parameter is kept for compatibility and is not
called.

`output_name` may select `authoritative`, `text`, `records`, `json`, or
`documents`. Only an existing named final section is readable as task input.
Presentation, evidence-only sections, diagnostics, and unknown names cannot
be bound as final output.

The receipt records the producer, output name, manifest reference, and exact
output reference. Consumers must retain it on their resulting manifest.

Workflow task-result HTTP reads, run history, and activity use this lineage
boundary after their own workflow, run and group checks.
`authorize_workflow_run_read` verifies all stored task references without
applying a UI history-page limit. Generic
`workflow_validation` requirements are enforced independently of the producer's
Analyze validation; neither an invalid requirement report nor a pending producer
can be bypassed by requesting partial output.

## Partial and invalid results

By default, partial results are not eligible as complete downstream input.
`allow_partial=True` permits accepted findings from a completed result marked
partial and retains its coverage and limitations.

Pending, invalid, failed, or canceled results remain blocked regardless of
`allow_partial`. This permission does not authorize publication, imply complete
source coverage, or claim independent factual validation. Ordinary legacy
results retain their explicit unvalidated status.

## Contributor metadata

Use `build_analysis_access(sources=(), *, inherited=())` to normalize trusted,
already resolved contributors and merge existing source-access policies.

Source fields are `document_id`, `scope` (or `scope_type`), `scope_id`,
`source_version`, and optional `source_revision` and `content_sha256`.
The returned policy is
`{"version": "analysis-source-access-v1", "sources": [...]}`, or `None`
when there are no contributors.

Attach the policy as `execution_result["analysis_access"]` before building the
workflow task result. This also applies to a raw-model task that consumes
shared reference documents without running Analyze.

The builder normalizes metadata; it does not authorize a read. Reference
loaders, which read uploaded documents as run inputs, must still check current
source permissions and validate any reused content snapshot. A retained content
hash is not proof that current content was fetched or verified.

## Storage and large outputs

Existing workflow reference shapes and namespaces remain compatible. The
same store also supports genuine chat and orchestration identities; those
adapters must prove their owning context rather than fabricate workflow IDs.

Modern record/evidence collections can use immutable complete-record pages.
`read_result_records` and `iter_result_records` reconstruct those pages with
identity and integrity checks. Byte-range transport remains distinct from
semantic record pages.

Whole-result materialization is bounded and fails explicitly if the result
needs batching. This first foundation does not include automatic model-facing
report batching or a general workflow binding/execution engine.

Version **0.261.117** adds `open_workflow_record_input` for exact V3 producer
identities, frozen item membership, and bounded complete-record reads. The new
`record_tree` representation keeps its index bounded as well as its payload
pages; existing inline and `record_pages` outputs remain readable. Manifest
caches are bounded, and lineage checks remain independent of storage identity.

[For each and Collect](WORKFLOW_FOR_EACH_COLLECT.md) reuse these readers for
iteration and aggregate consumption. Explicit saved-record reporting can
process supported large inputs in batches while retaining originals.
Inspection-only readers do not grant engine eligibility to invalid results.

## Repeat state and exact historical reads

[Repeat until](WORKFLOW_REPEAT_UNTIL.md) reuses the same typed result store for
`text`, `json`, `records`, and `document_results`. `repeat_state` is a binding
source, not a new public result kind or a request to convert typed data into
a downloaded file. Each slot selects an exact saved producer receipt; earlier
state versions and original values remain retained.

A read must prove every frame of a mixed iteration path: frozen item membership
for For each and sealed round admission with its before-state receipt for
Repeat. `{loop_id, iteration}` uses a zero-based lifetime index, which does not
reset on manual continuation. A current Repeat head or a well-formed path is
not permission to invent a historical round.

State and producer lineage use shared bounded, cycle-detecting authorization
traversal. Reusing an exact receipt does not cache authority indefinitely:
current workflow/group, producer attempt, and lifecycle checks still apply at
their existing boundaries. Repeat state is generated output, so a change to a
document an earlier task read doesn't block a grant, a later round or history.

Before/after inspection is paged. Uncommitted after-state is unavailable, not
an eligible empty value. Partial state requires explicit acceptance and
retains coverage and limitations through later state and final exports.
Invalid, failed, pending, missing-required, or unauthorized state cannot become
usable through manual continuation.

Only a satisfied Repeat boundary exposes its declared final outputs through
ordinary `node_output` readers. This preserves the selected body producer,
attempt, and representation for later tasks and exact saved-record publication
without a latest-task lookup or a fabricated native Analyze producer.

## Validation and integration boundary

The foundation's functional coverage includes named sections and receipts,
explicit partial eligibility, pending/invalid rejection, results that stay
readable after their sources change, record-page reconstruction, and
Blob/Cosmos identity and integrity. Tests use the real result implementations
with isolated SDK doubles.

The broader Analyze UI, native-engine adapters, and live work-unit retry
integration are separate changes. An authenticated live deployment was not
configured for this foundation; no live deployment or latency claim is made.
