# Chat Orchestration

**Version: 0.261.522** (tracked in `application/single_app/config.py`)

**Implemented in version: 0.261.086**
**Knowledge phase added in version: 0.261.089**
**Inline composer answers implemented in version: 0.261.096**
**Research selection and multi-query execution updated in version: 0.261.099**
**Direct action access implemented in version: 0.261.098**
**Conversation continuity implemented in version: 0.261.096**
**Follow-up resolver compatibility fixed in version: 0.261.103**
**Selected/default model routing fixed in version: 0.261.103**
**Approval preference persistence fixed in version: 0.261.101**
**Conversational plan editing implemented in version: 0.261.102**
**Capability-aware planning and reasoning compatibility fixed in version: 0.261.104**
**Failure communication and checkpoint recovery implemented in version: 0.261.105**
**Opt-in dependency runtime and composition implemented in version: 0.261.127**
**Selected composition profile definitions supplied in version: 0.261.127**
**Same-attempt waiting continuation and external Gather retention implemented in version: 0.261.127**
**Runtime boundary hardening implemented in version: 0.261.129**
**Charts, Mermaid diagrams, and image proposals implemented in version: 0.261.132**
**Gather / Reason / Render answer parity implemented in version: 0.261.134**
**Orchestrate model picker placement and remembered choice fixed in version: 0.261.137**
**Deliverables contract and generated images in files implemented in version: 0.261.138**
**Gather / Reason / Render made the only orchestration contract in version: 0.261.139**
**Photorealistic planned images and reference images implemented in version: 0.261.192**
**One progress indicator per phase (Planning label, run progress on the plan card only) fixed in version: 0.261.256**
**Conversation-first source retention, conversation-mode persistence, and semantic diagnostics fixed in version: 0.261.341**
**Current-message source interpretation and memory-aware request resolution fixed in version: 0.261.349**
**Private conversation references (`~`), `conversation_search` / `conversation_read`, and queued `conversation_send` handoffs added in version: 0.261.381**
**Search evidence citation harness expectations aligned in version: 0.261.399**
**Selected-document planning recovery and debug diagnostics fixed/implemented in version: 0.261.413**
**Initial-turn persistence and browser-independent Auto planning implemented in version: 0.261.415**
**Confirmed progress, exact native workbook citations, and saved-analysis cleanup fixed in version: 0.261.417**
**Conservative source wiring, two shared planning corrections, native Word comments, and evidence-label checking fixed in version: 0.261.422**
**Effective plan limits, model protocol repair, and complete-generation boundaries fixed in version: 0.261.445**
**Starting mode preference (Orchestrate, normal chat, or the last choice) for new conversations added in version: 0.261.522**

## Overview

Chat orchestration lets a user describe what they want and have SimpleChat work out how to
answer it. Instead of choosing documents, search scope, web search, a saved prompt, an
agent and a model before asking, the user asks. SimpleChat plans the work, shows the plan,
and runs it once approved.

The plan is built by a model, but that model never performs any work. It is shown a short
list of described capabilities and returns a plan as JSON. A deterministic executor then
runs the plan's steps through adapters over the retrieval and analysis functions that
already exist. The top-level planner is deliberately not handed the entire plugin
catalogue. A configured agent still sees its own configured actions, while an optional
**Use an action** step can reach one existing integration directly, without loading an
agent. That step uses a bounded function-calling loop limited to the selected action and
its required companions.

This is a V2 interface feature. The classic interface is unchanged.

### Leave and reopen an accepted request

Fixed/Implemented in version: **0.261.415**
(`application/single_app/config.py`).

An accepted question is saved before planning completes. Switching conversations
or refreshing does not discard it: reopening restores its planning, follow-up,
review, or failure state. Auto work authorized by the original submission
continues server-side; manual/review plans still wait for approval. A restored
countdown is not a new authorization to run.

If planning fails, use the saved question's **Retry** action to reuse its original
selections and review a new plan. This initial-planning retry is different from
resuming completed execution checkpoints. A status outage does not silently start
another attempt, and an interrupted worker leaves a recoverable state rather
than permanent Planning. **Stop**, not navigation, requests cancellation.

See the [initial-turn persistence fix](../fixes/ORCHESTRATION_INITIAL_TURN_PERSISTENCE_FIX.md)
for the storage, worker, cancellation, and recovery boundaries.

Version **0.261.125** added the internal
[Gather / Reason / Render result foundation](ORCHESTRATION_GATHER_REASON_RENDER.md)
(Refs #1509). In **0.261.139**, Gather / Reason / Render became the only
orchestration plan contract: new plans use it whenever **Enable Chat
Orchestration** is on, and the separate preview/admission toggle was removed.
Plans created by an earlier orchestration version fail closed with the standard
message telling the user to start a new request. [Runtime boundary hardening](../fixes/ORCHESTRATION_RUNTIME_BOUNDARY_HARDENING_FIX.md)
in **0.261.129** preserves pending results and strengthens invocation, catalog,
and delivery checks.

## Dependencies

- `enable_chat_orchestration` must be on.
- Each capability a plan can use must be separately enabled. Orchestration reaches only
  what a user could already reach by hand, and grants no new access.
- A chat model must be configured. A dedicated planner deployment is optional.
- Direct action access additionally requires Semantic Kernel and the default-off
  `enable_chat_orchestration_actions` switch. Existing action scope settings and
  governance continue to determine which actions the caller can use.

## Selected documents, planning, and Analyze

Picking a document supplies a source requirement; it does not automatically run
Analyze. A new upload can undergo extraction/OCR and indexing before a chat plan
exists. Planning can also inspect bounded spreadsheet headers and samples to
choose compatible work. Neither is execution of an orchestration Analyze step.
Only a validated, approved plan reaches the execution adapters. Automatic approval
does not bypass validation.

Since **0.261.413**, a proposal that omits a selected file or declares incompatible
Analyze options receives targeted correction feedback. Since **0.261.422**, eligible
failures share two model corrections: at most three proposals, not a new budget
for each error. When exactly one selected source has verified authorization and
availability, the server can fill an absent document binding on an existing,
enabled independent reader without another model call. It does not invent steps,
replace explicit IDs or dynamic inputs, narrow multiple selections, or restore
disabled work. Plan editing keeps its explicit source choices.

The planner receives the effective step, run-time, and document-action limits
for every request, not only requests that may use workflow hand-off. Hand-off
is described as a remedy only when it is actually available. Malformed JSON
envelopes, missing or invalid step arrays, and an oversized but otherwise valid
draft use the same two-correction allowance as other eligible model-authored
draft errors. The compiler still enforces the limits and never clips steps or
drops required work.
The server keeps source access,
source-kind checks, every required selection, and the selected planner model.
An explicit later plan edit can still narrow the selection, with a review warning.

Analyze's internal options describe independent source observations versus
reconciled records, not an administrator toggle. Ordinary new narrative steps
receive observation defaults when the model omits these options. Explicit
version/mode combinations are checked together; saved legacy meanings remain
unchanged. An uncorrectable proposal fails clearly rather than becoming an
ungrounded answer or silently excluding a file.

Native annotation requests distinguish Word from Excel. Word `.docx`, `.docm`,
and `.dotx` comments use the existing Word parser over authorized original bytes,
not the workbook reader or a search preview. Parsed reviewer text, anchored text,
available authors/dates/resolution, and linked replies travel through the retained
result and its citations. Missing metadata is unknown; missing originals and
malformed or over-limit packages are not successful empty inventories.

Prepared-answer checking advertises only the evidence labels supplied to that
check. An invalid checker reference receives one report repair with usable labels;
it does not by itself prove the answer is factually wrong. A genuinely unsupported
answer still needs correction, and required review still blocks when it cannot
finish. This report repair is separate from the planner's two corrections.

The existing debug logging switch enables content-free proposal and source-binding
diagnostics in console and Application Insights. These distinguish a model omission
from a normalization change using hashes, counts, and rejection rules, without
recording document contents or the model reply. See the
[document planning recovery fix](../fixes/ORCHESTRATION_DOCUMENT_PLANNING_RECOVERY_FIX.md)
and [logging reference](../../reference/logging-tags.md#selected-document-planning-diagnostics).
See the [pipeline reliability fix](../fixes/ORCHESTRATION_RELIABILITY_PIPELINE_FIX.md)
for native Word evidence, checker boundaries, and validation limitations.

## Internal dependency contract (M4)

Gather / Reason / Render treats **Gather**, **Reason**, and **Render** as server-owned
purposes, not globally ordered phases. A reviewed finite plan can Gather, Reason,
Gather again, then Reason. Named result bindings infer dependencies; stable
topological execution preserves their order without adding an autonomous
graph-mutation loop or another parallel-agent engine.

The persisted marker remains `planner_contract_version: 2` for saved-data
compatibility, but the UI never displays it and models cannot select another
contract. Plans without the marker, or with the earlier marker, are treated as
plans created by an earlier orchestration version and are refused rather than
interpreted. Existing capability gates, source access, step/document limits,
model budgets, and approval/revision ownership remain authoritative.

### Named inputs and prepared outputs

For example, this raw plan asks for an answer from returned document excerpts:

```json
{
  "planner_contract_version": 2,
  "steps": [
    {
      "step_id": "search",
      "capability_id": "document_search",
      "arguments": {"query": "Which release requirements are still open?"}
    },
    {
      "step_id": "draft",
      "capability_id": "compose",
      "arguments": {"instruction": "Explain the open requirements using the named excerpts."},
      "inputs": {
        "excerpts": {
          "binding": {
            "version": "orchestration-input-binding-v1",
            "step_id": "search",
            "output_name": "evidence",
            "existing_result": null
          },
          "allow_partial": false
        }
      },
      "outputs": [{"name": "answer", "kind": "markdown-v1"}]
    }
  ],
  "final_response": {
    "version": "orchestration-input-binding-v1",
    "step_id": "draft",
    "output_name": "answer",
    "existing_result": null
  }
}
```

The compiler adds the `search` dependency to `draft`; it does not rely on
incidental sibling notes or artifacts. An admitted existing result instead uses
`step_id: null`, `output_name: null`, and an exact server-owned `existing_result`
alias. Raw result descriptors, storage locators, producer identities and file
permissions cannot be supplied as bindings.

| Capability | Retained outputs |
| --- | --- |
| `document_search` | `evidence: evidence-set-v1`, `sources: source-set-v1`, and `prepared: structured-v1`; these describe returned excerpts, not complete source coverage. |
| `graph_query` | The same three outputs, with the entities, relationships, paths, themes and findings under `prepared.graph`. Offered only while the knowledge graph is on and a workspace of the person has a published graph. See `KNOWLEDGE_GRAPH.md`. |
| `document_analyze` | Narrative `findings: records-v1` and `coverage: structured-v1`; public `records` and a Markdown `report` are optional outputs only when genuinely produced. |
| `document_compare` | Narrative `comparison: comparison-v1` and `coverage: structured-v1`; a Markdown `report` is optional when available. |
| `tabular_analyze` | Server-bound native query/transform returns `records` and `coverage`; analysis-only returns `analysis` and `coverage`; combined transformation/analysis returns all three. |
| `tabular_merge` | Since **0.261.239**: `records: records-v1` holding every row of two or more CSV or Excel sources, appended by code in source order, and `report: structured-v1` (`tabular-merge-report-v1`) with the policy, columns, per-source rows and limitations. Coverage counts sources. Since **0.261.240** columns may be reconciled (union, mapped, aliases, or a bound `mapping` from a compose step using profile `tabular_column_mapping_v1`), and columns some sources lack are nullable. See [V2 file merge](V2_FILE_MERGE.md). |
| `tabular_inspect` | Since **0.261.240** (Gather): `inspection: structured-v1` (`tabular-inspection-v1`) with each source's sheets, headers, row counts, samples and problems, and how the sources' columns line up. Coverage counts sources. See [Phase 2](V2_FILE_MERGE_PHASE_2_RECONCILIATION.md). |
| `document_merge` | Since **0.261.245**: `assembly: structured-v1` (`document_assembly_v1`) naming the kind (`pdf`, `docx`, `pptx` or `workbook`), every option, the files in order and the checked file's size and SHA-256, never its bytes; and `report: structured-v1` (`document-merge-report-v1`). Coverage counts sources. Only `render_file` with profile `assembled_document_v1`, in the merge's format, renders it, by assembling the same lineage files again and delivering the file only if it is identical. See [Phase 7](V2_FILE_MERGE_PHASE_7_CHAT_DOCUMENTS.md). |
| `compose` | Explicitly named text, Markdown, records or structured values. There is no default output declaration. From **1.0.232** a `records-v1` output also declares `enumerates`: `{"inputs": [...], "rows": "all"}`, `{"inputs": [...], "rows": "selected", "condition": "..."}` or `{"rows": "authored"}`, and the server counts its rows against those inputs ([fix](../fixes/RUN24_RECORDS_ENUMERATION_FIX.md)). |
| Server-bound external Gather | `prepared: structured-v1` with exact returned content and separately authorized external-source lineage. |

Unknown or disabled producers, nonexistent output names, incompatible kinds,
cycles, excess work and unavailable sources fail validation. Validation never repairs a
plan by deleting edges, dropping documents, removing requested outputs,
trimming steps, reordering phases, or appending an answer step. Requesting an optional Analyze/Compare output makes its actual
presence necessary for that step; the executor does not substitute a preview.

### Capability allowlists and existing settings

Gather / Reason / Render plans enforce the saved
`chat_orchestration_enabled_capabilities` selection even when a caller omits
its own narrowing. A caller's selection can only narrow that saved selection,
never broaden it. Missing, `null` or empty selections retain the existing
meaning of allowing everything that the other feature, authorization and
initialized-service checks permit. Invalid selection types or blank/non-string
entries fail explicitly instead of becoming unrestricted access.

A nonempty saved list is an exact allowlist. If a stored list still contains the
removed `respond` identifier, settings migration changes it to **Prepare
content** (`compose`) so narrowed deployments keep producing answers. That
migration never adds **Create a file** (`render_file`) or **Generate images**
(`generate_image`) to a narrowed list; administrators must include those when
restricted plans should produce files or requested images. If file rendering is
excluded, a requested file must be rejected rather than silently replaced by
prepared text.

The admin capability projection identifies operations with server-owned purpose
labels and no mandatory terminal operation. Metadata alone grants no permission
and does not enable rollout. New plans use Gather / Reason / Render whenever
`enable_chat_orchestration` is on; the old preview/admission switch has been
removed.

`test_orchestration_dependency_allowlist.py` and the single-contract coverage
exercise saved allowlists, a stored `respond` read as `compose` without rewriting
the saved list, intersecting
restrictions, malformed configuration, and actual rendering-service readiness.

### Explicit composition

`functions_orchestration_composition.adapter_compose` makes one content-generation
model call for all declared outputs. One text/Markdown output uses the returned
text directly; multiple outputs require an exact JSON object keyed by the
declared names. Records require an ordered `columns` schema. Structured values
may use a self-contained JSON schema or a server-admitted profile with an
injected validator. The generation prompt receives the selected profiles'
exact server-supplied JSON definitions, and those definitions count toward its
input budget; unrelated profiles are not included.

The server can inject the Office catalog's `prepared_slide_deck_v1` profile
using `get_prepared_slide_deck_schema()` and validate the output value with
`prepare_generated_slide_deck(value, limits=None, office_limits=None, check=None)`.
This uses the catalog's exact `schema_version`, `slide_count`, `slides`,
shape and inch-coordinate contracts; composition does not define another
slide schema. The helper checks structure, counts and geometry without
rendering, uploading or making a model call. The original JSON is retained as
`structured-v1`, not replaced with an Office object. A later authorized export
source bridge maps it to `structured_value` for the PPTX
`prepared_slide_deck_v1` profile. Physical text fit and image resolution remain
the later model-free renderer's responsibility.

`test_orchestration_dependency_runtime.py` covers this exact catalog/helper
handoff, one-call preparation, retained-value equality and rejection of invalid
versions, counts, overlapping geometry, ragged tables and non-asset images.

Source-free drafting is allowed and retained with generated origin. Grounded
drafting reads only named authorized inputs, exhausting collection readers and
their integrity checks rather than using previews. Inputs must fit the shared
model budget and the 8 MiB materialization boundary. An unrepresentable input
fails before generation instead of being clipped or summarized by a hidden
extra call. Explicitly accepted partial inputs keep their limitations and
produce partial output.

The current Analyze source-set input requires complete input. Its native
document coverage cannot certify completeness of an already partial discovery
set. Only composition advertises `partial_inputs_supported`; requesting partial
Analyze input is rejected rather than promoting an incomplete set to a complete
analysis.

Composition performs no retrieval, tool calls, uploads, format inference or
publication. Report/deck preparation is Reason work whose retained output can
be passed to a later renderer; it is not an implicit file request.

### Server-bound native computation

Implemented in version: **0.261.127**. Gather / Reason / Render native work uses the existing
`NativeOrchestrationBridge` and persisted native `data_only` policy, not the
legacy spreadsheet publication adapter. The owner must supply a callable
`RunContext.native_bridge_for_step(step, context)` returning that bridge for
the exact approved operation and attempt. Capability discovery and planning
must receive the same server callback in
`request_context["native_bridge_for_step"]`. Without this binding, native
work remains unavailable; a Boolean readiness claim does not admit it.

Arguments use the bridge's existing schema and validators. Query needs
`native_operation: "query"`, a row-local `query_expression`, explicit `columns`
and exactly one authorized document ID. Transformation needs explicit columns
and an executable transformation specification or model-supported schema.
Analysis-only uses `native_operation: "analysis"` and does not imply source-row
output. Combined work uses transformation with `task_type: "combined"`.
The compiler derives the exact required outputs from the selected operation;
unsupported reductions, missing schema, multiple or mixed sources are not
silently replaced with a row export.

The bridge receives the full authorized tabular manifest, including its storage
locator. It constructs the bound native callback from trusted runtime identity,
model and settings. The runtime requires current-source policy, exhausts full
native readers through the existing bridge, and binds result receipts to the
same declaration-scoped fingerprint used by checkpoints. No reader, callback
or client is persisted. Native execution never falls back to the legacy mixed
workflow, which can queue publication-default work.

Pending native work remains waiting until an explicit continuation reopens its
original handle. `resume_native_dependency_step(...)` is a one-shot read/retain
entrypoint, not a scheduler or polling loop; its exact contract is documented
under [checkpoint recovery](ORCHESTRATION_CHECKPOINT_RECOVERY.md).

### Server-bound external Gather

Implemented in version: **0.261.127**. External discovery is admitted only when
all four server callbacks are present in capability request context:
`external_source_admission`, `external_source_preflight`,
`capture_external_source_configuration`, and
`external_source_authorizer`. The runtime obtains the last callback from its
initialized result service. Booleans or capability settings alone do not admit
external work; ordinary catalog, audience, role and capability checks still
apply.

The production factory must bind independently refreshed account and application
role authority. Request-session roles, persisted run roles and cached account
state are not substitutes. Until that factory and the actual invocation capture
are initialized, it must leave these capabilities unavailable. Missing directory
consent or an identity-service failure is not permission to fall back to saved
roles. This runtime boundary does not grant directory permissions or change
application scopes.

The adapter calls `context.external_source_preflight(producer=..., selector=...)`
after validating the original server selection and before provider, model, HTTP,
or action effects. The initialized root binds the real synchronous
`provider.preflight_gather_invocation` operation; success must return exactly
`None`. A missing or noncallable hook withholds every external capability. The
hook is authorization-only: it does not attest configuration or replace the
separate acquisition-support check.

The adapter also invokes its capture preparation/event boundary before
acquisition effects.
Inside `capture_external_source_configuration`, the root must first call
`provider.preflight_gather_acquisition(source_type, producer=producer,
settings=settings, source=source, selector=selector)`, configured with
`acquisition_validator=attestor.validate_acquisition`. This single shared
operation performs fresh authorization and current/actual support checks
described in [external source access](ORCHESTRATION_EXTERNAL_SOURCE_ACCESS.md#pre-invocation-authorization-and-support).
Agent/action selectors remain the original server `catalog_key`/`action_ref`;
other Gather operations use `None`. Unverifiable support withholds acquisition.
The separate invocation preflight cannot replace the combined check.
Neither operation grants a URL, creates a retained
alias, or replaces conversation, transport, budget and publication guards.
Retention-time admission remains mandatory but is too late to authorize acquisition.

The four callbacks are ephemeral and never enter checkpoint state or
fingerprints. Factories must clear inherited preflight/capture/admission bindings when
the current service has none, and discovery reads the authorizer from that
current result service. Missing or noncallable bindings withhold external
capabilities; merely supplying four callables is not proof of supported
acquisition. Saved descriptors from the removed earlier contract are not reinterpreted.
`test_orchestration_external_gather_runtime.py` covers the four-callback gate,
separate authorization/capture requirements, and unchanged checkpoint fingerprints.

Bind `capture_external_source_configuration` to the
[verified root wrapper](ORCHESTRATION_EXTERNAL_SOURCE_ACCESS.md#verified-root-injection-boundary),
**not directly to `attestor.capture`**. The wrapper refreshes provider authority
and the separate support checks before processing each engine event. For
`source=None` with exactly `("agent", "agent_invoke")` or
`("action", "action_invoke")` as `(source_type, producer.capability_id)`, it
returns without calling `attestor.capture`. This preparation runs before
manifest hydration and downstream credential/model construction; it is not
configuration evidence and must not satisfy the capture-completeness check.
Actual engine events repeat the provider checks before reaching
`attestor.capture` with their original producer, settings, source and selector.
Do not skip every `source=None` event: other acquisition types have their own
capture requirements. The linked wrapper is the authoritative composition;
do not replace it with a direct attestor binding or a readiness-only callback.

`context.external_source_admission(producer=..., prepared=...)` receives the
exact complete structured value that Gather retention will store. It returns
server-admitted aliases to typed `ExternalSourceRef` values. The runtime checks
alias identity and catalog limits, installs those bindings in the result access
catalog, and persists their aliases with grounded origin. Integration selectors
must come from the original server configuration capture, not model-authored
agent names or display labels. The parent factory supplies that closure.

Retention accepts an untyped adapter envelope only after a `completed` or
`partial` invocation. A `pending` or `waiting` Gather must supply its typed
pending `TaskResult` and wait identity; a preview cannot become a completed
result or reach a downstream content-generation step. This distinction is
covered by `test_orchestration_dependency_runtime.py`.

A genuinely successful external invocation with empty notes, citations and
evidence still retains its authorized external binding and grounded origin.
Empty content does not bypass capture or become source-free success, and its
container completeness does not claim whole-source coverage. Complete and
partial empty-result lineage survives restart in
`test_orchestration_external_gather_runtime.py`.

The existing `OrchestrationExternalConfigurationAttestor.selector_for(producer)`
returns the original selector only after a complete, non-poisoned invocation
capture. The parent can bind the two-keyword runtime hook without adding a
selector to the plan or changing the retained content:

```python
def admit_external_result(*, producer, prepared):
    return provider.admit_gather_result(
        producer=producer,
        prepared=prepared,
        selector=attestor.selector_for(producer),
    )
```

The provider also needs `read_configuration=attestor.current` and
`configuration_admitter=attestor.for_admission`: current metadata alone is not
proof of the configuration that actually ran. The acquisition engine supplies
its actual resolved client, agent or action configuration before invocation;
the attestor retains only private opaque identity/revision proof. If current
configuration differs before retention, admission rejects the result rather
than attributing it to the newer configuration. Model-returned names and a fresh
post-execution catalog lookup cannot establish that proof.
`OrchestrationServices.bind_context`
already carries the admission and capture callbacks onto the context. Directly
binding `provider.admit_gather_result` does not supply agent/action selectors;
use the original-capture closure for those operations. This bridge is exercised
with real acquisition, attestation, retention and restart reads in
`test_orchestration_external_capture_integration.py`.
Retained reads after restart use `provider.authorize` and independently refreshed
`attestor.current` metadata, never `selector_for` or a live capture map as authority.

Returned notes, evidence and display citations are retained without truncation.
External URLs and citation identifiers are not converted into document IDs or
implicitly fetched. `reported_external_content` describes what the integration
returned; it does not claim complete coverage of a remote source. A partial
Gather result remains partial. Composition retains the upstream result
references, so later reads reauthorize the original external producer even
after restart with an empty admission catalog. Revoking source access also
revokes dependent prepared content; it is not relabeled as source-free content.

### Render admission boundary

The current contract defines `render_file` as an explicit Render capability.
It remains unavailable unless the owner injects the actual
actor/conversation-bound `context.rendering_service`. The central
adapter supplies the `execute_render_file` service-factory callback and returns
that exact initialized service; it does not create a client or require another
factory field. It verifies the current actor/conversation and the exact
`context.result_service` instance. Discovery receives the service through
`request_context["rendering_service"]`; a Boolean, dictionary or callable
readiness claim is not a service.
This is not an activation of the route, scheduler, retry UI or output service.

A Render step binds exactly one complete named `source`, declares `outputs:[]`,
and supplies `file_name`, `output_format`, `profile`, and supported `options`.
The shared export catalog supplies the real format/profile option schemas;
the compiler also verifies compatibility with the bound result kind. Unsupported
representations are rejected before producer execution. Render does not create
a fake `TaskResult` or a consumable named file-data output.

Since **0.261.127**, server callers can further narrow those representations with
`export_catalog`. `None` retains the shared catalog for compatibility; an explicit
`[]` admits no Render format/profile pairs. Nonempty selections use the complete
descriptors returned by `get_generated_file_export_catalog()`, filtering formats
and their `profiles` without rewriting definitions. Identifiers are `format_id`
and `profile`. Unknown or duplicate entries, invented source kinds, and changed
schemas/options are configuration errors, not permission to extend an exporter.
`resolve_admitted_export_catalog()` returns fresh canonical definitions in shared
order. This metadata never replaces capability allowlists, service readiness or
source authorization.

Pass the live server catalog through capability resolution, `plan_request`,
`normalize_plan`, `validate_plan`, `apply_plan_edits`, and
`RunContext(export_catalog=...)`. Planning, including an elicitation repair,
shows only admitted pairs; compilation and execution reject an excluded required
file rather than removing it or substituting another format. Edits preserve
named bindings, prepared-output declarations and `final_response`, and a failed
edit leaves the original plan unchanged. `validate_plan` and `apply_plan_edits`
also accept an optional `contract_version` matching the saved marker; this is
a version assertion, not an upgrade/downgrade operation. Composition profile
schemas remain a separate `composition_profiles` input. Plans created by an earlier orchestration version are refused before using
the additive export catalog.

`test_orchestration_export_catalog_admission.py` covers these boundaries with the
real compiler, planner and output services, including current-catalog rejection
before generation and same-attempt waiting continuation without producer replay.

A Render `StepResult` instead carries the output service's public `outputs` descriptors
and, only after a verified commit, actual artifact cards. An
`orchestration_output` wait contains no completed artifact. Restoring a saved
output uses the central read-only bridge over the service's `read`,
`store.get` and `committed_artifacts` APIs, not its renderer or retry claim.
The canonical output ID, original producer, retained source, approved work,
normalized filename, explicit render request and unchanged deadline must all
match. Cached preview states cannot declare a pending file complete.
Automatic and manual output retry scheduling remains output-service
and scheduler work; it never means composing the content again.

### Execution and finalization

Every admitted Gather/Reason adapter executes inside
`orchestration_file_policy(allow_generated_files=False)`. Private retained
storage is permitted; downloadable files are not. Only a server-declared Render
operation can receive publication permission. Read-only output resumption runs
with publication disabled as well.

`StepResult.task_result` carries a typed `TaskResult`. Complete outputs are
reusable; partial required work prevents aggregate success. A pending task has
no completed outputs and must provide a bounded JSON `StepResult.wait` handle.
Its step and blocked dependents become `waiting`, with no request-thread wait or
polling loop. A waiting run has `completed_at: null`. The runtime does not
resubmit an already retained pending producer.

There is no universal terminal `respond` step. `final_response` selects an
authorized retained text/Markdown value without another model call. Without
prepared answer text, the runtime returns a deterministic work/delivery-status
message rather than synthesizing prose. Required failed or pending
work cannot become successful merely because another step produced text.
`outputs` and `delivery_facts.files` contain only file outcomes from the actual
rendering service's `list_public_outputs(run_id)` projection. They are empty
when there are no file outcomes. `artifacts` comes from
`committed_artifacts(run_id)`, never incidental context cards or stale step
summaries. A denied file remains an unavailable outcome without hiding an
authorized sibling. Model-authored links or delivery claims are not
authoritative file publication.

Since **0.261.127**, the final answer's `citations` are reconstructed from its
exact retained result lineage through the initialized result service.
`read_result_document_citations(context, reference)` rechecks current access
and follows immutable upstream references; it never selects the most recent
result or reads incidental sibling notes/citations. Reopening a saved answer
or an admitted old-attempt reference preserves the same authorized provenance
without another model call.

Since **0.261.365**, explicitly consumed Search `prepared` and `evidence` results
retain their actual citation IDs, filenames and page locations. An `evidence`
binding matches each excerpt to the citation sidecar from the same producer and
committed manifest, retaining its verified excerpt association. Sources-only
bindings and historical evidence without a usable sidecar retain document-level
provenance without inventing chunk IDs or page numbers.
Workspace/conversation scope comes from the authorized source snapshots,
not citation display metadata. The projection excludes private manifests and
storage fields and fails rather than truncates if citation metadata exceeds
the shared 128 KiB descriptor bound. Source-free answers have no document
citations, and external providers' document-like identifiers are not promoted
into workspace documents. The finalization owner can use these citations with
the existing message citation channels and cited-document cache.

Step events keep `type: "step"` and `phase: <status>`, adding the server role and
typed task state. Run results preserve the familiar legacy keys and add
`planner_contract_version`, `task_results`, internal `result_outputs` availability,
`pending_results`, `execution_deadline_at`, `final_response` and
`delivery_facts`. Private descriptors and handles need an explicit authorized
browser projection; this change does not wire a new UI or persist the final
assistant message.

`result_outputs` describes named retained data availability and may contain
authorized private result references. It is distinct from file-only `outputs`;
the run SSE event emits only the latter. Routes must apply their authorized
projection and refresh current file states through the real service rather
than expose private references or rely on a persisted delivery snapshot.

For durable execution, each saved step updates the run's descriptor-only
`task_results`, `pending_results` and unchanged `execution_deadline_at` under
the owning execution lease. This makes current retained references available
to continuation and catalog readers before finalization. Updating one step
preserves untouched retained entries; failed tasks are removed from the
reusable map rather than left looking pending. Content remains in the private
result store, not these run fields.

### Runtime injection and remaining boundaries

The runtime owner supplies initialized `OrchestrationResults`, the current
actor/conversation/run/attempt, admitted aliases, a model invoker, and
`result_guard_token_for_step(step_id)`. That callback must return the actual
owning lifecycle token; adapters cannot invent one.
`RunContext.result_producer(step)` creates the trusted producer identity.
Since **0.261.127**, its `ProducerIdentity.contract_version` comes from the
capability's server-owned `result_contract_version` string: for example,
`analyze-final-v1`, `comparison-v1` or `compose-v1`. This is a result-contract
identifier, not the integer `plan_contract_version` used for runtime dispatch.
Plan arguments cannot override it.
Clients, callbacks, credentials and model handles are never checkpoint data.
The model invoker remains responsible for rejecting provider refusals and
incomplete completions before returning prepared text.

Since **0.261.127**, the executor also binds
`result_input_fingerprint_for_step(step_id)` on the adapter's scoped context.
It returns the original declaration-scoped checkpoint fingerprint, before
named source sets are expanded into native document IDs. Producers pass this
unchanged to `persist_task_result(input_fingerprint=...)` for complete or
partial results; failed diagnostic outputs do not create completion receipts.
The native bridge retains its existing
`input_fingerprint_for_step(step, context)` callback interface, bound to the
same value. Missing or invalid fingerprints fail closed rather than being
invented from output data.

Before durable producer work, `ExecutionCheckpoints.begin_step` saves a
guarded, reference-only input checkpoint containing the original producer and
fingerprint. Recovery can combine that checkpoint with an authenticated
`recover_task_result` receipt to reuse content committed before a completion
checkpoint was saved. This does not rerun composition or another producer,
retag an earlier attempt, or prove that a file was published.

Production result-access callbacks must check current memory audiences and
integration/agent/action access where relevant, not just document ACLs.
External Gather is withheld unless the real admission, configuration-capture
and current-access callbacks are injected. Merely having an `ExternalSourceRef`
schema does not prove integration access or a Fact Memory audience. URLs, agent
output and Fact Memory must not be disguised as Analyze documents or relabeled
as ungrounded generated content. This runtime does not add implicit memory recall.

`tabular_analyze` stays unavailable unless its server bridge factory is
injected. Its metadata, argument/output compilation and runtime path are
directly usable with initialized services, but this does not enable route
admission, durable scheduling or production rollout. Ordinary catalog
availability is unchanged.

Runtime factories, explicit continuation dispatch, output
resumption and Render/retry publication, scheduling and UI projection require
the parent integration. See
[checkpoint recovery](ORCHESTRATION_CHECKPOINT_RECOVERY.md) for reference-only
snapshots, reuse authorization and uncertain-commit handling.

## Architecture

The current plan framework has dependency-driven stages.

### Inputs

`functions_orchestration_registry.py` holds the capability registry: one declarative
descriptor per capability, carrying its identifier, label, role, a one-line summary,
guidance on when it applies, its settings gates, a JSON Schema for its arguments, what it
produces, a cost class and a per-plan cap. The registry is the only capability information
the planner ever sees, and it is also what the validator checks a plan against, so a
capability cannot be executable without also being describable and gated.

Three gate forms are supported because the real conditions are of three shapes: every named
setting must be true (`settings_gates`), at least one must be (`settings_gates_any`), or a
callable decides (`gate`). Document analysis and comparison use the third, because their
enablement lives in a nested capability record rather than a flag.

`functions_orchestration_context.py` resolves what a request could act on:

- **Candidate documents by relevance, not a catalogue.** Listing a user's workspace does
  not survive contact with a real deployment; a user with several hundred documents would
  spend the planner's whole context on file names. A cheap search probe using the user's
  contextualized request is aggregated to distinct documents instead. When the user has
  already selected documents, no probe runs.
- **Positive requirements and resource filters.** Supported selected tools, documents,
  and agents must be used by the initial plan. Unchecked controls are neutral, not
  permission denials. Other enabled, authorized capabilities remain available.
  Workspace, tag, and document filters still bound source access.
- **Accessible actions by description.** Where action access is enabled, the planner
  receives safe metadata for governed actions, not credentials, connection settings or
  every action's function schemas. Scoped references distinguish actions with the same
  name. A manually selected agent keeps direct action access out of that request.
- **Conversation history.** Eligible recent user and assistant messages are loaded from
  the owned conversation on the server, not from whichever messages the browser has loaded.
  This gives a follow-up its subject and preserves relevant earlier constraints.
- **The run ledger.** A compact, byte-bounded activity summary covering earlier searches,
  produced artifacts, and answered questions. It helps avoid unnecessary repeated work,
  but does not replace message history or prove that source evidence is available.
  Each earlier run names its turn's source scope by reference (state, origin and counts,
  never document ids), so the byte budget never cuts a selection. Since **1.0.200** the
  ledger has one entry per turn, from its last attempt, with an `outcome` of codes, counts
  and booleans: how the turn ended, its attempts, whether its answer is kept and passed its
  check, its files, how many selected sources it read and its typed failure. An earlier
  answer the resolver names is bound to an answer step with no inputs under either source
  policy. See [Orchestration Earlier Turn Facts](ORCHESTRATION_EARLIER_TURN_FACTS.md).
- **The source scope.** Since **1.0.193** every question saves whether it stated its
  sources, cleared them or said nothing. A turn that says nothing reads the chat's latest
  stated sources, admitted again exactly as page-sent sources are, and the planner is told
  the scope and its origin (`continued`). A follow-up that names turns which read different
  sources asks the person, offering those turns' files. See
  [Orchestration Source Scope Record Fix](../fixes/ORCHESTRATION_SOURCE_SCOPE_RECORD_FIX.md).
- **Saved memory.** Since **0.261.104**, enabled Fact Memory supplies up to eight instruction
  memories and four relevant embedded facts for planning, planner edits, and answering.
  Current instructions take precedence. Private conversations use the caller's memory, or
  the first active group's authorized memory in group/all source mode. Shared conversations,
  including owner-held hidden source records, do not receive saved memory.
  Since **0.261.349**, this context also reaches the early request resolver, before it can
  ask a clarification. A relevant saved name, role, or preference can therefore resolve
  the question at that stage, not only after planning has begun.

#### Conversational follow-ups

Before candidate retrieval, a small completion interprets substantive requests against
the recent conversation. "Which are open on Wednesdays" can therefore refer to the
wineries just discussed near Grants Pass rather than become a generic opening-hours
query. The original user message is preserved, and the resolved request is used for
retrieval, planning, and delegated tasks.

From **1.0.262**, the same completion also states which earlier outputs a follow-up is about (an
answer, a map, a chart, an image or a file) and whether it changes or reads each, and the plan is
held to that. The answer step and the answer check receive the original message beside the resolved
one. See [Orchestration Earlier Turn Facts](ORCHESTRATION_EARLIER_TURN_FACTS.md).

Explicit changes take precedence over earlier constraints. A new topic does not inherit
the old topic's location or subject. Reformatting an available answer can use a
one-step `compose` plan, while new factual questions still need evidence. An earlier
recommendation is not proof that a business is open.

The history window uses **Conversation History Limit** from Chat settings, rounded up
to an even count and capped at 50 messages and 16 KiB of serialized snapshot data.
The normal setting default is 10; a missing setting falls back to six. Zero disables
history. Older content is trimmed first, and truncation is identified explicitly rather
than silently clipping every message to 300 characters.

Since **0.261.341**, the bounded snapshot is a planning preview, not the
authoritative source text for a requested transformation. Turn-aware references
preserve the identity of eligible user material even when a long answer or
pasted message cannot fit that preview. Execution reopens selected saved
messages, verifies their current access and content revision, and checks the
full input against the selected model's budget. It does not silently substitute
the clipped preview or reopen masked/hidden content. Count and reference-metadata
limits can still exclude older whole turns; this is not an unlimited transcript.
If the intended conversation source is absent or ambiguous,
the resolver raises a question instead of assuming a search across all
workspaces. Existing explicit source selections retain their precedence.
That question goes to the planner, which knows the documents, agents and actions
available, and either asks it or plans the work. Since **1.0.247**, such a request is not
limited to the conversation: what the resolver said about retrieval applies only to a
request it resolved. See the
[unresolved question sources fix](../fixes/ORCHESTRATION_UNRESOLVED_QUESTION_SOURCES_FIX.md).
Since **0.261.349**, a current request can supply that source in ordinary prose.
Words such as "this", "above", or the noun "review" are a reason to check the
meaning, not proof that historical text is missing. The bounded resolver decides
whether the request already supplies the source; the no-unrelated-retrieval
restriction remains in force.

Masked text, inactive attempts, hidden generated artifacts, system/tool records, and
binary payloads are excluded. Current block revisions are respected. The snapshot and
its source fingerprints are saved with the plan, so a reload or a delayed approval uses
the same context. Changes to the referenced messages or their visibility require a new
plan; newly appended turns do not enter an older run.

The V2 Orchestrate on/off choice is also remembered per account and conversation
in the browser, separately from account-level approval/model settings.
`[CHAT_EXECUTION]` records safe semantic outcomes for direct and orchestrated
requests, not just transport success. See the
[chat reliability fix](../fixes/ORCHESTRATION_CHAT_RELIABILITY_FIX.md) for
source-completeness boundaries, scheduler containment, diagnostic queries, and
production verification limits.

These rules apply to Auto, countdown, and manual approval. They do not introduce rolling
summaries or cross-conversation transcript lookup. Existing scoped saved memories are
separate from this history window. First turns without history retain the
inexpensive path unless a potentially ambiguous source transformation needs
interpretation. Simple acknowledgments still need no resolution completion.

Saved memory recall is read-only: it does not autosave facts or fill missing embeddings.
Unavailable fact search is identified explicitly; query embeddings may still require a
model call. Only audience and scope markers are retained with the plan or cached
clarification, not the raw memory prompt. Current settings, membership, and audience are
checked again before final synthesis; the recalled scope is reauthorized after the model
call before publication. Questions and replays also enforce those boundaries.
An unchanged effective request reuses the authorized recall for planning after
rechecking access; a changed request refreshes its fact query. An accepted
clarification and final composition read current memory again. A memory saved, changed
or removed while a run waits doesn't end the run (from 1.0.423). Memory is never
treated as an accepted clarification answer, missing source text, or permission.
Answers preserve memory citations. See the
[capability-context fix](../fixes/ORCHESTRATION_CAPABILITY_CONTEXT_FIX.md#read-only-saved-memory)
for scope and availability details, and the
[request-memory resolution fix](../fixes/ORCHESTRATION_REQUEST_MEMORY_RESOLUTION_FIX.md)
for diagnostics and the separate live-UI harness repair contract.

Since **0.261.103**, an unused `clarification: null` in the resolver's JSON is
accepted as "no clarification needed", just like an empty string. It does not
discard the rest of a valid follow-up or require another model call. A request
whose relationship is `clarification` still needs a nonempty question.

Other malformed resolver output gets at most one corrective completion using
the same bounded history, original request, and clarification answers. Both
completions count toward the successful turn's token usage. Unknown message IDs,
invalid required field types, and inconsistent relationships remain invalid:
the application never drops history or starts a new topic merely to make a
response pass validation. Persistent failure produces an interpretation error,
distinct from an inaccessible or changed conversation.

Refused, filtered, absent, or incomplete completions are not retried as malformed
JSON. The resolver does not mistake provider failures for unsupported JSON formatting; only
an explicit unsupported-response-format error uses the existing no-format
compatibility fallback. The plan generator uses the same narrow format-error rule.
Model failures are surfaced, not converted into an answer-only plan. No new
model setting or API version is required.

#### Model selection

With **Auto - choose per step**, the default wherever a connected model has a catalog
profile rated for general answering, the server binds a model to each model-backed step, and the
answer is attributed to the step that writes it, the task that `final_response` names. When
no step in the run writes the reply, for example when it reuses an earlier turn's result
or the plan only delivers files, the reply keeps the default model. See
[Model catalog profiles and per-step Auto routing](MODEL_CATALOG_PROFILES_AND_AUTO_ROUTING.md).

With a pinned model, the answer model comes from **Manual controls** when one is
selected, otherwise from the administrator's default model connection. Classic
single-endpoint or APIM settings remain the fallback only when no connection-based
selection or default applies.
The selected deployment, provider, endpoint ID and model ID are resolved together:
changing only the deployment on a legacy client could send it to the wrong endpoint.

The authorized answer choice is saved with the plan, including a resolved admin default.
Changing the default while approval is pending does not retarget that run. The model is
authorized again at execution, so a disabled, removed or inaccessible selection produces
an error instead of silently switching to another model.

Without a dedicated planner override, the same selection handles conversational
resolution, plan generation and research review as well as the answer. A configured
planner deployment or endpoint remains separate and does not override the answer model.
Planner endpoint selections use the existing planner model/endpoint/provider settings and
the caller's normal model access checks. A deployment-only planner override retains the
classic single-endpoint/APIM connection. Since **0.261.137**, administrators choose the
planner from a **Planner model** dropdown on both admin pages, which writes those settings
from a listed model instead of typed identifiers; see
[Orchestration settings](../../admin/orchestration.md#chat-orchestration-planner-model-section).

Planning resolves its client on the request thread after restoring canonical turn state,
with authenticated streaming context retained for endpoint authorization. Execution
captures bindings before starting its worker, and direct actions receive the actual
answer model identity.
GPT-5-family completions use `max_completion_tokens`, omit unsupported temperature,
and retain compatible manual reasoning effort. A positive configured model response
length governs answer calls; otherwise reasoning completions have an 8192-token budget
floor so reasoning does not consume the entire smaller visible-output allowance.
Anthropic completion flags are normalized at the protocol boundary, so successful
Claude follow-ups pass the same strict checks while truncation and refusal remain failures.

Both chat interfaces consume a canonical, per-model reasoning policy. A configured
model ID is a preference identity, not a model family. An unsupported stored effort
uses the policy's supported application default with a visible notice; Luna Minimal
becomes Low. Explicit supported None is sent unchanged. Unknown support or a narrowly
classified provider rejection uses the model-managed default and reports that honestly,
without switching deployments. See the
[reasoning compatibility fix]({{ '/explanation/fixes/ORCHESTRATION_REASONING_LEVEL_COMPATIBILITY_FIX/' | relative_url }}).

The saved assistant message and terminal stream identify the model that actually answered.
The existing V2 renderer displays that name. Empty, refused, filtered or failed answer
completions produce an error rather than a success-shaped empty turn.

#### What the context picker contributes

The composer's context picker lets a user name documents, tags and whole workspaces before
asking. Each reaches the plan differently, and the difference is the point.

| Picked | Seed | Effect on planning |
|---|---|---|
| A document | `document_ids` | Replaces the candidate probe. The user answered "which documents", so probing would only offer alternatives to a decision already made. |
| A tag | `tags` | **Scopes** the probe. A tag answers "which shelf", not "which document" — the probe still decides which documents on that shelf are worth naming. |
| A workspace | `doc_scope`, `active_group_ids`, `active_public_workspace_ids` | Bounds where the probe and every search step may look. |

Treating a tag as an explicit choice would hand the planner every document carrying it,
which is the opposite of narrowing. `seeds_are_explicit` therefore tests documents alone.

Tags are carried on `RunContext` for the whole run rather than per step, because a tag is a
standing narrowing of what the turn is about: a step is free to choose its own query, but
not to widen the shelf the user narrowed to. `document_filter_mode` travels with them —
without it a picked document beside an unrelated tag intersects to nothing.

#### Document names

`resolve_candidate_documents` used to return seeded documents with an empty `file_name`,
so a picked document reached the planner as a bare uuid. That breaks two things: the
planner cannot write "compare the Q3 and Q4 contracts" if it was never told which document
is which, and the approval card — whose entire purpose is letting someone confirm the
planner picked the right document — showed a row of identifiers.

The composer had those names on screen when the user clicked them, so it sends them as
`context_documents` rather than making the server resolve across three containers to
recover what was just discarded.

**Names are display; authorization is by id.** `_authorized_document_ids` reads
`document_ids` and nothing else, so a client that renamed a document mislabels its own plan
card and reaches nothing new. `test_orchestration_context_picker.py` asserts this directly.

#### Binding what an earlier step found

A step that needs material found by another step now consumes it through named
outputs. For example, a document search exposes a `sources` output, and a later
`document_analyze` step can bind its `sources` input to that output. The binding
adds the dependency and preserves the producer/output identity; no separate
`documents_from_step` field is available.

This keeps the same safety properties the older deferred-document behavior was
trying to protect: gathered documents came from authorized search results, and
the consumer rechecks source access and configured limits before reading them.
When documents are already known -- selected by the user or listed in the
candidate documents -- the planner should name them directly so the user can
review them before the run.

### Plan

Every Orchestrate request reaches `functions_orchestration_planner.py`, including short
questions and acknowledgments. The planner returns a plan or an elicitation. There is
no keyword/length shortcut that decides retrieval is unnecessary before the model sees
the available capabilities. This deliberately adds a planning call to requests that
previously bypassed it; ordinary chat is unchanged by that orchestration policy.

The context separates available capabilities, their actual unavailability reasons,
positive user requirements, and authorized resources. Descriptors include outputs and
per-plan limits, and the context carries the current UTC time. A model's claim that a
feature is unavailable is not an authorization decision. Discovery failures surface as
failures instead of silently replacing a catalog with an empty list.

Initial plans cannot silently drop selected operations or documents. A subsequent
reviewed edit can narrow them, with a visible warning. Planned Web use is kept separate
from original Web selection during restoration. Current access and feature gates are
checked again before execution.

`functions_orchestration_schema.py` holds the plan contract and validator. **Planner
output is treated as untrusted input.** A plan naming a capability that does not exist,
using one an administrator disabled, referencing an unreadable document, or containing a
dependency cycle is within the normal range of a generative system. Each is caught before
an adapter is reached. Invalid plans are refused rather than repaired by dropping sources, trimming work,
reordering steps, or adding an answer step.

#### Choosing research depth

The planner weighs the expected benefit of additional discovery and evidence against
its cost. Ordinary web search is appropriate for focused lookups; deep research becomes
useful when exploring different perspectives, reading detailed sources, or reconciling
evidence would materially improve the requested result. It is not necessary to prove
that a shallow search could produce no answer at all.

The choice remains model-led. There is no keyword router, fixed research-selection rate,
or automatic preference for deeper work. Prompt length, multiple preferences, and
freshness alone do not determine the choice. A short rationale in the existing plan
step explains why the selected depth fits the request.

The planner makes this choice before execution. Ordinary search results are not graded
by a new model call or automatically escalated into research.

### Dependency ordering

Every capability declares a server-owned role: Gather, Reason, or Render. These
roles explain purpose, not a mandatory global order. Named input bindings and
explicit `depends_on` edges determine execution order, so a valid plan can
gather, reason, gather more context, and then reason again. Cycles, missing
producers, disabled producers, and incompatible bindings are validation errors.

This keeps the important safety property from the old phase model: a step cannot
consume evidence that has not run yet, and the chat answer selected by
`final_response` is written from declared inputs rather than from incidental
sibling notes.

### Knowledge capabilities that produce text rather than evidence

`build_evidence_envelope` requires a non-empty `document_id`, a `source_kind` of `tabular`
or `narrative`, and an `engine` from three values. An agent returns free text plus tool-call
citations tied to no document, and source review returns a JSON blob plus citations.
Neither can honestly produce evidence.

So `agent_invoke`, `action_invoke`, `url_fetch` and `deep_research` produce `notes` and `citations` instead.
This is not a workaround: `RunContext.merge_step_result` already accumulates notes, and the
`compose` step consumes them through named inputs. A Gather step that returns *text*
rather than *document evidence* reaches the answer through explicit retained results.

#### Self-contained deep research

Since version **0.261.099** (`application/single_app/config.py`), the research adapter
calls the same `perform_research_web_searches` helper as manual Deep Research before
calling `perform_source_review`. It can discover sources without a preceding web-search
step or a URL in the request. A separate search is only useful when it serves a distinct
objective rather than duplicating research's discovery.

The shared query generator retains model-planned queries and its existing supplemental
and backup variants. Queries stay within the configured limit, and source review retains
its URL, page, depth, domain, and robots policy. The capability remains high-cost; from
1.0.209 it has no per-plan count (one step before), and the plan's step budget and run time
bound it. Feature and role permission is rechecked before discovery
starts, not only when the planner sees the capability.

Outbound query planning uses only the current user message. The orchestration objective
can reflect earlier context, but private document content, previous conversation text,
and internal search rewrites are not forwarded into this new discovery path. Current-run
web citations and the user's own URLs can still seed source review.

Query progress uses existing orchestration events. Cancellation and deadlines are checked
between internal searches and before source review; this does not add hard interruption
of an in-flight provider call.

If the optional query planner fails, research continues using the existing backup plan.
Recovery details stay in logs when useful evidence is obtained. Per-query outcomes keep
failed-query control messages out of successful evidence notes, while usable search
results and reviewed sources remain available to the answer. A run that finds nothing
usable explicitly tells synthesis not to claim research verification.

#### Direct action execution

Direct actions retain their existing function restrictions and behavior; this capability
does not classify operations as read-only or introduce another approval system. **Call
agent** actions stay on the existing **Ask an agent** path. See
[Chat Orchestration Action Access](CHAT_ORCHESTRATION_ACTIONS.md) for configuration,
scope rules and execution details.

### Two levels of gate

A capability is gated twice, and the two answer different questions.

| Gate | Question | Read by |
|---|---|---|
| `gate(settings)` | Does this deployment have the capability at all? | The admin page, the bootstrap payload, and planning |
| `request_gate(settings, context)` | May *this caller, asking this question* use it? | Planning, plus direct action execution checks |

`resolve_available_capabilities` applies request gates **only when a request context is
given**. That is deliberate: the admin page and the bootstrap payload describe a
deployment, not a caller, and would be wrong to hide a capability because the administrator
viewing the page happens to have no agents.

But it means a caller that forgets to pass a context silently gets the deployment answer.
`plan_request` takes `request_context` and forwards it, so one resolution narrows three
things at once: what the planner is offered, what the validator accepts, and therefore what
can reach an adapter. `test_orchestration_adapter_contract.py` asserts that the parameter
exists, that it is forwarded, and that the route supplies one.

Every request gate **fails closed** — a gate that raises withholds the capability. These
read app roles, and an error resolving a role is not a reason to assume the caller holds it.

### Execute

`functions_orchestration_executor.py` orders steps topologically over `depends_on` and runs
them through `functions_orchestration_adapters.py`. The shared run context is built on the
existing mixed-source evidence envelope contract rather than a new one, so byte bounds,
cancellation and telemetry come with it.

Authorization is checked twice: when the plan is validated, and again before the answer is
composed. Those are not the same moment, and access can be revoked between them.

An action is also resolved and authorized at execution and before subsequent function
calls. Revocation, definition changes, cancellation or a failed operation stop further
action calls instead of silently substituting an agent or another integration.

#### Failures and resumable attempts

Since **0.261.105**, measured timeouts are distinct from explicit Stop. Safe
failure facts reach the final response, and an application-generated status
message reports incomplete work if the answering model cannot finish. The
conversation does not depend on a successful model call to explain an execution
failure.

Since **1.0.255**, the reply of a turn that ends with no answer also names the steps
that finished and the steps that failed, and each finished result opens from a card under
it. `functions_orchestration_completed_results.py` holds the one table of which results
are shown and why the others are not. An attempt the server follows with another lists
nothing. The page reads one result at a time from
`GET /api/v2/orchestration/runs/<run_id>/results/<step_id>`, which confirms access and the
content check again. See the
[completed results fix](../fixes/RUN25_COMPLETED_RESULTS_DELIVERED_FIX.md).

Completed steps save full reusable results in private, versioned checkpoints.
**Retry from failed step** creates a linked attempt of the same effective plan
and restores valid completed results without calling their adapters again.
Current source, context, agent/action, and model access are rechecked. Invalid
checkpoints block recovery instead of causing a silent full-plan replay.

An agent/action may have performed external effects inside its failed step.
Retrying that step requires confirmation when effects could repeat. Recovery
does not restore the agent's internal tool loop and never runs automatically.
See [Checkpoint recovery](ORCHESTRATION_CHECKPOINT_RECOVERY.md).

#### The worker-thread boundary

`execute_plan` runs in a `threading.Thread` so progress can stream while work happens. That
thread has no Flask request context: no `g`, no `session`, no `current_app`. **An adapter
must never read Flask state.** Every request-scoped value an adapter needs is captured on
the request thread by `_request_identity()` in `route_backend_orchestration.py` and carried
explicitly on `RunContext`.

This matters most for `user_roles`, which gates the `UrlAccessUser` and `DeepResearchUser`
app roles. Guessing it would either deny a permitted user or, far worse, admit one who
holds no role. Absent roles normalise to "no roles" and the gate denies — the failure mode
is a feature that does not appear, never one that appears when it should not.

The capture happens outside the streamed generator, because a generator body runs *after*
the view returns, when the session is already gone. `test_orchestration_adapter_contract.py`
asserts all of this statically.

### Outputs

The answer is an ordinary assistant message, so the existing renderer, citation and export
pipeline all apply unchanged. Alongside it, a run record is written to the
`orchestration_runs` and `orchestration_run_steps` containers, and a plan summary is
recorded on the assistant message so reopening a conversation shows what produced the
answer.

Gather / Reason / Render uses explicit Render capabilities for user-visible
files and images. `render_file` uses the same
[Generated File Export Framework](GENERATED_FILE_EXPORT_FRAMEWORK.md) as chat
and workflows: an authorized source adapter, an explicit renderer, the existing
private artifact transport and optional existing workspace publication.
Gather and Reason steps supply durable data or approved content; rendering does
not repeat that work or turn prose into engine state.

Exact JSON for saved workflow records remains one source mapping. CSV,
Markdown, Word/DOCX, PDF and PowerPoint/PPTX mappings are available only through
the shared export catalog and current render capability checks; existing
XML/native formats keep their own behavior.

### Charts, diagrams, and image proposals

Since **0.261.132**, an orchestrated answer can show the same visuals as ordinary chat:
inline charts, Mermaid diagrams, and image proposal cards. These are part of presenting
gathered knowledge or prepared content, and are represented in the plan by explicit visuals or deliverables.

- **Charts** are drawn where the raw data is. When the user's current message asks for a
  chart, or the planner asks for one in an action task, the action step runs a chart
  sub-step after its own loop. The sub-step's kernel holds only the built-in chart tools, and
  `chart_retrieved_rows` charts the exact rows an earlier call returned. Series longer than
  the 200 points a chart renders keep each segment's highest and lowest value, and the chart
  subtitle states the sampling. The answer places each chart at its `[[chart:<id>]]` token;
  any it does not place is appended once. Since **0.261.293**, a plan that charts an
  action's rows must also have the compose step that reads the action's output and writes
  the answer, and the answer step receives each chart as its token instead of its data. A
  chart an action drew is shown even when no answer step placed it, and one the answer
  doesn't show is reported as not delivered. See the
  [action chart not delivered fix](../fixes/ORCHESTRATION_ACTION_CHART_NOT_DELIVERED_FIX.md).
- **Diagrams** are written by the answer step in Mermaid, using ordinary chat's diagram
  guidance on a `compose` step. Gathering steps keep the entities and relationships the diagram needs.
- **Image proposals** are `simpleimage` cards the user approves one at a time, through the
  existing approval route. They are offered only when `enable_image_generation` is on. The
  answer decides from the request type whether images help, including when the user did not
  ask. Since **0.261.138**, a Gather / Reason / Render plan generates the images the user asks
  for as planned steps, and keeps proposal cards for images it only suggests (see
  [Deliverables and generated images](#deliverables-and-generated-images)).

Saved memory keeps its existing precedence: an explicit ask in the current message wins,
otherwise a saved Instruction memory about visuals overrides proactive or suggested visuals,
and style preferences apply to whichever step authors the visual. The chart sub-step
receives saved instructions only, never recalled facts, and never the action's own
functions. See the [visual outputs fix](../fixes/ORCHESTRATION_VISUAL_OUTPUTS_FIX.md).

### Gather / Reason / Render answer parity

Since **0.261.134**, a Gather / Reason / Render plan answers with the same memory, conversation, and source inputs
the earlier answer path had, and the planner states what the answer may rely on. See the
[deliverable planning fix](../fixes/ORCHESTRATION_DELIVERABLE_PLANNING_FIX.md).

- **Auto model routing.** Each model-backed step, including `compose`, is bound to an
  authorized connected model at planning time. The binding is checked again before
  execution, and the step runs on that model. The answer model is the one bound to the
  step that produces `final_response`; a reply that reuses an earlier turn's result keeps
  the default selection. When no connected model is rated for a step's task, the step uses
  the capable model best rated for general answering instead of failing the plan.
- **Saved memory and follow-ups.** `compose` reads saved instruction and fact memory with
  the same precedence as before, plus the conversation messages the resolver selected. A
  follow-up can transform an earlier answer, but that answer is not treated as evidence.
- **Knowledge basis.** Each compose step declares one of three bases:
  - `general_knowledge`: stable, widely known facts that need no retrieval.
  - `sources`: every claim must come from the named inputs. This is for private
    documents, integration data, and current or local facts.
  - `sources_and_general_knowledge`: inputs lead, and stable general knowledge may
    fill gaps.

  The plan panel shows the basis for each step.
- **Optional inputs.**
  - Only a compose step whose basis includes general knowledge can mark a named input
    `optional`.
  - A producer that feeds only optional inputs does not decide whether the plan
    succeeds. If it fails, the answer is still written, says once what could not be
    gathered, and does not present that content as sourced.
  - A retry is offered when the run did not complete, for example when a required step
    failed or a requested image was not delivered. It is not offered when it could only
    send again a request a service declined, such as an image prompt refused under a
    content policy; asking again plans a new request instead. A retry runs the failed
    producer again, and also runs again the steps that completed without it and every
    step computed from them, so the retried work can use what the first attempt missed.
    Other completed steps are still reused.
  - Required inputs still fail closed.
- **Retrying a run with files.** Each attempt owns its files, and preparing a retry
  supersedes the previous attempt's files. So a whole-run retry never reuses a render
  step: it renders the files again, from reused content where possible, without calling
  a model, and the previous attempt's files are shown as superseded. React V2 offers that
  retry only for an attempt without files; an attempt with files is recovered per file.
- **Visuals.** The planner names the visuals a Markdown answer should author, and a chart
  over an action's rows, as structured `visuals` arguments. Keyword detection is not
  used. Charts drawn during gathering are placed at their tokens.
- **Web search.**
  - Foundry citation placeholders become numbered links, and the answer receives the
    source list.
  - A failed search reports a specific reason, such as a timeout, an HTTP status, or a
    service that is not configured.
  - Read-only gathering retries once after a transient provider failure.
- **Who planned it.** The plan records its planning model and how that model was
  chosen, and the plan panel shows "Planned by ...".

### Deliverables and generated images

Since **0.261.138**, a Gather / Reason / Render plan lists what the user asked to receive
before its steps, and the server checks that list. See
[Orchestration deliverables](ORCHESTRATION_DELIVERABLES.md) for the full contract.

- **Deliverables.** Each one is an answer, file, image, chart, diagram, or from **1.0.270** an
  [email or invite for approval](ORCHESTRATION_DELIVERABLES.md#items-for-approval), marked
  `explicit` (the user asked for it) or `suggested` (the planner added it). Steps name the
  deliverables they produce in `delivers`.
- **Server truth.** The planner receives `capability_availability.deliverables`: which
  kinds and file formats this caller's plan can produce, closed reason codes for those it
  cannot, short recipes, and facts such as "web search returns only text and links".
- **Validation.** A planned deliverable must come from a step that can produce it; a file
  only from a `render_file` step in the same format. A deliverable that cannot be produced
  is kept as `unavailable` with the server's own reason. It is never promised by a step
  title or mentioned only in the plan's assumptions. A plan that fails these checks gets
  one repair call, then fails with a clear message.
- **Generated images.** An image the user asked for is generated by a `generate_image`
  step when the plan runs. It is saved as a conversation image message tied to the
  orchestrated answer and retained as an `image-asset-v1` result. The answer places it
  with an `[[image:<step_id>]]` token, the chat shows it inline, and DOCX, PDF, and PPTX
  files embed it. Images follow the requested visual style, including photorealistic, and
  are captioned as AI-generated images.
- **Reference images.** Since **0.261.192**, a `generate_image` step can bind the user's own
  pictures with `reference_document_ids` and `reference_message_ids`, for example to make
  a cartoon of an attached photo of a house. Only images the user attached, selected, or
  referenced with **Image** on are offered, as server-computed seed candidates constrained
  to the image model's reference limit. The executor re-validates them against the run's
  seeds, reads them through the same authorization and screening boundary as direct Image
  mode, and records referenced documents as the step's result sources. The plan card shows
  them as removable chips. See
  [Chat image uploads and reference images](CHAT_IMAGE_UPLOADS_AND_REFERENCE_IMAGES.md#orchestrate).
- **Images in files.** A file embeds a rendition of each image that the Office renderers
  accept: an image over 4 MB or in WEBP is re-encoded and, only if needed, scaled down.
  The chat keeps the image exactly as generated, so an image never fails its file for its
  size or format.
- **Answers own their images.** The answer lists the image messages it shows in
  `metadata.orchestration.generated_images`, and the run's terminal frame repeats that
  list so the chat loads them with the answer. Images are never moved between answers: a
  retry lists the images it reused, and the earlier answer keeps showing them. A card for
  a planned image never offers approval, and approving one through the API returns the
  saved image instead of generating another.
- **Honest delivery.** A run in which an explicit image or file was not delivered is
  reported as incomplete, and a deterministic **Delivery notes** list names each
  undelivered or unavailable deliverable after the answer. A retry generates a missing
  image again, unless it could only resend a prompt the image service declined.
- **You asked for.** The plan panel and the approval card list each deliverable, its state,
  the step that produces it, and the reason when it is unavailable.

## API

Planning and execution are deliberately separate requests. The plan is durable between
them, so a dropped connection cannot lose it. Editor operations revise that saved plan
without starting its steps or adding messages to the main conversation.

| Endpoint | Method | Purpose |
| --- | --- | --- |
| `/api/v2/orchestration/plan` | POST | Streams planning progress, then terminates with either a plan or a question set. |
| `/api/v2/orchestration/run` | POST | Executes an approved plan, streaming step progress and the answer. |
| `/api/v2/orchestration/cancel/<run_id>` | POST | Asks a running plan to stop. |
| `/api/v2/orchestration/runs` | GET | Every run in a conversation, oldest first, for the drawer's map view. |
| `/api/v2/orchestration/runs/<run_id>` | GET | One saved plan with its outcome and safe recovery eligibility. |
| `/api/v2/orchestration/runs/<run_id>/retry` | POST | Idempotently prepares a linked recovery attempt, with confirmation for uncertain external effects. |
| `/api/v2/orchestration/runs/<run_id>/editor` | GET | Current editor state and paged revision history. |
| `/api/v2/orchestration/runs/<run_id>/edit` | POST | Hold an unexecuted plan for manual approval before editing. |
| `/api/v2/orchestration/runs/<run_id>/revisions` | POST | Ask the planner for a change, answer its question, restore a version, or discard a pending change. |
| `/api/v2/orchestration/runs/<run_id>/steps` | GET | One run's steps, for expanding a row in the map view. |

Cancellation is recorded on the run rather than signalled in process memory. The run is a
blocking POST held by one worker while the cancel request lands wherever the load balancer
sends it, so the record is the only place both can see. The executor polls it between
steps. This is the same approach the workflow runner takes.

Progress on the run endpoint is produced by a worker thread feeding a queue that the
response drains. The executor is synchronous and calls its progress callback from inside
its own loop, and a generator cannot yield from a callback — collecting frames and flushing
them at the end would have delivered every step event at once, after the answer, which is
precisely the "looks hung" experience the progress exists to prevent.

### Stream events

Progress rides the existing `thought` event, byte-for-byte the shape the chat stream already
emits, so `ThoughtTracker` persistence and the client's activity-lane rendering work
unchanged and a live run draws identically to a reloaded one. Orchestration adds the
`step_type` values `orchestration_triage`, `orchestration_planning`, `orchestration_step`
and `orchestration_synthesis`, each carrying `activity.lane_key = "orchestration"`.

The client's orchestration lane claims these steps, so they are never counted as agent or
tabular work, but it draws no progress card. The planner's steps sit under the reasoning
toggle next to **Planning**. A run's progress is on the plan card, which counts completed
steps, and in the drawer. A card on top repeated both, and during planning it stayed at 45%
until the plan replaced it. See the
[duplicate progress card fix](../fixes/ORCHESTRATION_DUPLICATE_PROGRESS_CARD_FIX.md).

An orchestrated turn shows one progress indicator at a time. The chat store records which
part of the turn holds the streaming surface: `planning` while the planner works and
`running` while an approved plan executes. While planning, the streaming bubble says
**Planning**. While a plan runs, the bubble draws nothing until the answer arrives, and the
plan card's status line is the only indicator. It names the work in progress: "Starting", the
running step's kind of work and title (for example "Gathering: Read quarterly reports"),
"Waiting for results", and "Preparing the answer" once every step has settled. The server sends
the answer in one piece after the last step, so the run's notices are kept with the finished
answer's reasoning steps rather than in a live toggle. Those notices last until the page is
reloaded. The answer's **Reasoning** tab reads its steps from the saved run instead: how the turn
was planned, then each step with its outcome, with a button that opens the full plan. See the
[empty reasoning fix](../fixes/ORCHESTRATION_EMPTY_REASONING_TAB_FIX.md). Any other stream, such as a chat reply
sent while a run waits, still shows **Thinking**. See the
[duplicate Thinking indicator fix](../fixes/ORCHESTRATION_RUN_DUPLICATE_THINKING_INDICATOR_FIX.md).

Execution terminal events also retain the actual outcome, safe failure
information, and attempt/recovery identifiers. A final explanatory message does
not imply that every step succeeded. The same information is saved with the
assistant message and restored from history. A dropped stream is reconciled
against the saved run rather than treated as proof that the server cancelled it.

Three event types are genuinely new, because nothing existing meant the same thing:
`orchestration_plan`, `orchestration_elicitation` and `orchestration_step`.

## Editing before execution

**Review** remains the plan drawer with narrowing-only step and document controls.
**Edit** opens a full-screen preview, scoped planner conversation, and revision history.
The planner can add, remove, or revise steps, but only within current capability and
source permissions. The browser never constructs an executable plan.

Opening Edit stops a countdown and saves a manual-approval hold. Closing or reloading
does not restart the timer: the current version needs an explicit **Run**. Conditional
version checks prevent an old tab from approving a superseded plan or editing one that
has already started.

The revised task guides the actual execution and final answer, while the original user
message remains unchanged. Failed changes preserve the last valid version. See
[V2 Orchestration Plan Editing](V2_ORCHESTRATION_PLAN_EDITING.md) and the
[user guide]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }}).

## Clarifying questions

When the orchestrator cannot plan without more information it asks in an inline card rather
than asking you to start a new chat message. The card can ask for a single choice, several
choices, text, or files. It uses the same reference and saved-prompt editing layer as the
main composer, without duplicating the model, agent, web, or voice toolbar.

### Answer with context

Type `#` to choose an accessible file, tag, or workspace. Choose an actual suggestion from
the menu: typing a filename alone does not establish a file reference. Use `/` to attach a
saved prompt, fill its variables, or edit its wording for this answer only. The main
composer's draft and attached prompt are not changed.

Choice questions keep their radio buttons or checkboxes and provide an **Additional
details** editor beside that choice. You can select the intended options and add a
qualification, a reference, or a prepared prompt without having to choose between the two.

File questions offer suggested sources when the planner has suitable candidates. These
are suggestions, not the only permitted files. If they are wrong, use `#` or **Attach a
file** to supply a different source; no suggested option has to be selected. A single-file
question accepts one file across the selected suggestions, references, and uploads.
Multiple-file questions accept a set of files. A tag or workspace can narrow the task but
does not substitute for a file when the question explicitly requires one.

Uploads use the existing chat upload and processing services, including their file-type,
size, role, and workspace restrictions. Each upload shows its progress, and **Finish**
stays unavailable until selected uploads are ready. A failed upload must be retried or
removed rather than being silently omitted. Removing a reference or declining an answer
does not delete a file that has already been uploaded; its normal retention rules apply.

**Back** and **Next** retain each answer's text, choices, prompt variables, and references.
A failed submission leaves the card editable with the draft intact. Finish continues the
original request, using the supplied sources and instructions during both planning and
execution.

### Contract and persistence

That schema is deliberately shaped to the MCP elicitation specification: a flat object whose
properties are primitives or arrays of primitives, so any client can render it without a
general JSON Schema implementation. Our own paging lives in a sibling `ui_hints` field so
the schema itself stays MCP-clean. Resource hints and non-exhaustive candidate references
live in `ui_hints.fields`, not in a closed `enum`. Genuine fixed-choice fields continue to
enforce their enums.

The primitive `elicitation_response` retains `{action, content}`, with `action` one of
`accept`, `decline`, or `cancel`. Answer-local text, scoped reference identities, and
resolved prompt metadata travel in the separate `elicitation_context`, keyed by question
field. Files are identified by workspace document or conversation attachment identity,
never authorized by a display label or a browser-supplied storage URL.

The server stores the normalized pending question and binds answers to its owner,
conversation, turn, elicitation ID, and revision. Pending questions are separate from
runnable plan records and do not appear as empty runs in the map. Submission identities
protect retries from applying the same answer twice.

This also corrects the earlier client/server handoff: the route previously expected the
browser to send the original schema while the controller sent only the answer. Replies
are now validated against the stored question, rather than being ignored when that
browser-supplied schema is missing. Accepted answers are accumulated for later questions
and persisted with the eventual run.

Declining or cancelling carries neither primitive content nor draft text, reference
selections, or prompt metadata. Primitive-only questions and clients remain supported;
the added context is optional.

The controller also sends the matching elicitation as legacy metadata with an accepted or
declined response; the stored schema remains authoritative. The question and draft are
cleared only after a successful continuation. Revisions reuse the original user-message
ID, and cancelling abandons the request without starting another plan.

If another question is necessary before a runnable plan exists, the private pending-turn
state also retains the original authorized history snapshot. Version-conditional writes
prevent a delayed response from replacing newer clarification state.

The pending chain is capped at 12 answers and 32 KiB of answer data, with a 64 KiB
ceiling on the full pending record. Limits fail explicitly rather than dropping an
earlier answer. Links supplied in accepted answers can be used as user-provided URLs;
the wording of the question itself cannot authorize a link.

## Configuration

Orchestration-specific settings live under the Orchestration group in Admin Settings. The keys are prefixed
`chat_orchestration_` rather than `orchestration_`, because `orchestration_type` and
`enable_multi_agent_orchestration` already exist and mean something entirely different —
which Semantic Kernel multi-agent pattern runs a selected agent.

Recent message history also uses `conversation_history_limit` from Chat settings.
The classic chat summarization switches do not enable rolling summaries in orchestration.
The two orchestration ledger settings bound activity summaries independently of message
history; setting the ledger run count to zero does not erase conversational context.

See [the Orchestration settings page](../../admin/orchestration.md) for the full table.

## File structure

| File | Responsibility |
| --- | --- |
| `functions_orchestration_registry.py` | Capability descriptors, gating, planner and client projections |
| `functions_orchestration_schema.py` | Plan and elicitation contracts, validator, final-response binding, step results |
| `functions_orchestration_context.py` | Candidate documents, accessible agent/action metadata, seeds, bounded history snapshots, signals, run ledger |
| `functions_action_catalog.py` | Metadata-only action discovery, scoped references and fresh authorization |
| `functions_orchestration_actions.py` | Isolated, bounded execution of one selected action |
| `functions_orchestration_planner.py` | Follow-up resolution, capability-aware plan synthesis, elicitation, re-planning |
| `functions_orchestration_plan_editing.py` | Scoped plan changes, current source checks, and revised execution requests |
| `functions_orchestration_plan_revisions.py` | Durable edit holds, conditional revision publication, history, and execution claims |
| `functions_orchestration_adapters.py` | Capability adapters over existing functions |
| `functions_orchestration_executor.py` | Step engine, budgets, cancellation, re-authorization |
| `functions_orchestration_runs.py` | Run and step persistence |
| `functions_orchestration_checkpoints.py` | Private reusable result payloads, committed manifests, and integrity checks |
| `functions_orchestration_recovery.py` | Linked retry attempts, execution ownership, and guarded recovery |
| `functions_orchestration_events.py` | Stream event builders |
| `functions_orchestration_models.py` | Authorized model selection, endpoint clients, completion parameters and safe model metadata |
| `route_backend_orchestration.py` | The V2 endpoints, conversation and message persistence |
| `application/v2_ui/src/components/chat/ComposerEditor.tsx` | Shared context-aware editing for messages and inline answers |
| `application/v2_ui/src/lib/elicitationAnswers.ts` | Primitive answer construction, required-field validation, and answer-local context |
| `application/v2_ui/src/components/chat/ElicitationCard.tsx` | Paged questions, suggestions, and recoverable answer submission |
| `functions_chat_web_search.py` | Shared ordinary and multi-query web-search helpers (in `route_backend_chats.py` until 1.0.256) |
| `functions_source_review.py` | Shared bounded query generation, backup planning, and source review |

## Usage

1. Enable Chat Orchestration in Admin Settings, under Orchestration.
2. Choose an approval mode. Review is the default and the safest starting point.
3. Open a V2 chat. Where orchestration is enabled the composer opens in it, with the
   capability toggles and the model, agent and reasoning pickers folded behind **Manual
   controls**; file upload and voice input stay where they are. The **Orchestrate** toggle
   turns it off again for anyone who wants the classic composer. The model picker under
   **Manual controls** starts on **Auto - choose per step** wherever Auto can be used.
   Whether a new conversation starts with Orchestrate on is the user's choice; see
   [Starting mode](#starting-mode) below.
4. Ask a question. If an inline clarification appears, answer it using choices, text, references, or uploads, then select **Finish**.
5. Review the resulting plan. Use **Edit** to discuss changes with the planner, then
   explicitly run the accepted version or cancel the plan.
6. Watch progress in the Plan panel of the right-hand drawer.

Anything selected inside the manual controls is passed as a seed and constrains the plan,
so a power user can still pin the work to a particular document or agent and let
orchestration decide the rest.

### Starting mode

**Settings > Preferences > Chat > Starting mode** decides whether a new conversation starts
with Orchestrate on. The card appears only where the deployment offers orchestration.

| Choice | New conversations start |
| --- | --- |
| **Remember my last choice** (default) | The way the **Orchestrate** toggle was last set, in any conversation. With no last choice yet, in Orchestrate. |
| **Orchestrate** | Always with Orchestrate on. |
| **Normal chat** | Always with Orchestrate off. Turn it on in the composer when it is wanted. |

The choice is saved to the account as `orchestrationStartMode`. Each click of the toggle also
saves `orchestrationLastMode` (`orchestrate` or `chat`), which **Remember my last choice**
follows; it is written whatever the starting mode, so switching to that choice later starts
from what the user actually did last. Both are validated by `/api/user/settings` and follow
the user to other browsers.

The toggle still changes the mode for one conversation, and that conversation keeps it. A new
chat that becomes a conversation keeps the mode it started in, even when the user never
touched the toggle, so changing the starting mode or the last choice later does not switch a
conversation that is already under way. A conversation with no mode saved in this browser
(one started elsewhere or before this version) follows the starting mode. A page that hands
a draft to a new chat for Orchestrate, such as the Control Center dashboard chat, starts that
chat in Orchestrate without changing the last choice. Until preferences load, a chat with no
mode of its own waits to send rather than guess.

When the administrator allows approval overrides, choosing **Auto**, **After Ns**,
or **Review** saves `orchestrationApprovalMode` to your account immediately, without
sending a message. The choice follows you across chats and is restored from the
server after a reload or a later sign-in on another device. The countdown duration
still comes from administrator settings.

Users without a saved choice receive the deployment default. An enforced deployment
mode takes precedence without deleting a saved choice. If preferences cannot be
loaded, the composer keeps the draft and offers **Retry loading approval preference**
before orchestration can start. An unsuccessful save shows an error and rolls back
to the last confirmed selection unless a newer choice is still pending. Choose the
mode again to retry saving. Existing plans retain their own approval state.

The Orchestrate model choice is saved the same way, since **0.261.137**:
`orchestrationModelRouting` records Auto or a pinned model, and
`orchestrationPreferredModelId` records the pinned model's catalog selection key.
Both are separate from the normal chat model. A pin whose model is no longer in the
catalog falls back to the default, and a pin is ignored while an administrator hides
Manual controls. Sending waits until the saved choice has loaded; a failed load
does not block sending, because the picker shows what will be used.

See [the approval persistence fix](../fixes/V2_ORCHESTRATION_APPROVAL_PERSISTENCE_FIX.md)
for the persistence contract and failure handling.

Administrators changing these settings from the classic Admin Settings page do not need to
reload an open chat tab: the interface re-reads its configuration when the tab comes back
to the front.

## Testing and validation

| Test | Covers |
| --- | --- |
| `functional_tests/test_orchestration_registry_contract.py` | Descriptor shape, gating, administrator narrowing, and that internal fields never reach the planner |
| `functional_tests/test_orchestration_plan_schema.py` | Unknown and disabled capabilities, document authorization, argument coercion and bounds, cycles, step caps, narrowing-only edits, approval states |
| `functional_tests/test_v2_orchestration_approval_persistence.py` | Current-user approval preference round-trips, enum validation, and runtime preference resolution and save ordering |
| `ui_tests/test_v2_orchestration_approval_persistence.py` | Approval selection across navigation and fresh browser contexts, administrator precedence, loading/retry, save failures, and pending writes |
| `functional_tests/test_orchestration_plan_revision_store.py` | Durable edit holds, atomic publication, stale approvals, idempotent submissions, and revision history |
| `functional_tests/test_orchestration_plan_revision_routes.py` | Conversational add/remove/restore, clarification, error recovery, preserved original messages, and revised-task execution |
| `functional_tests/test_orchestration_elicitation_schema.py` | The MCP flat-object restriction, paging staying outside the schema, response validation |
| `functional_tests/test_orchestration_elicitation_context.py` | Authoritative pending questions, accepted context, and the real plan/answer/run handoff |
| `functional_tests/test_v2_elicitation_answers.py` | Primitive answers, single/multiple files, alternate sources, readiness, and answer-local prompt resolution |
| `ui_tests/test_v2_elicitation_composer.py` | Real editor interactions, choices with context, uploads, retries, draft isolation, and responsive rendering |
| `functional_tests/test_orchestration_run_ledger.py` | Run and byte bounds, oldest-first compaction, honest truncation, answered questions carrying forward |
| `functional_tests/test_orchestration_invoke_prompt_contract.py` | The model-call convention: the route's closure must accept what the adapters and the document functions actually pass, and must count token usage |
| `functional_tests/test_orchestration_model_selection.py` | Manual/default precedence, independent planner connections, authorization, unavailable models, legacy/APIM compatibility, protocol parameters and client ownership |
| `functional_tests/test_orchestration_executor.py` | Step ordering, dependency skipping, cancellation, budget caps, re-authorization |
| `functional_tests/test_orchestration_dependency_runtime.py` | Real Gather / Reason / Render compilation, named-result execution, full retained readers, one-call composition, policy, budgets and truthful result states |
| `functional_tests/test_orchestration_dependency_planner.py` | Exact declarations, strict failures, and planner compatibility for named results |
| `functional_tests/test_orchestration_dependency_recovery.py` | Actual leases, non-prefix DAG reuse, cross-attempt aliases, current access and uncertain commits |
| `functional_tests/test_orchestration_dependency_imports.py` | Real cold runtime/composition imports, initialized web/scheduler bootstrap and optimized Python with external network access blocked |
| `functional_tests/test_orchestration_adapter_contract.py` | Every capability resolves to an adapter, every adapter matches the executor's call signature, no adapter touches Flask state, and identity is captured on the request thread |
| `functional_tests/test_orchestration_citation_persistence.py` | Cited documents reach the conversation's used-document list; document, web and tool citations use their respective message channels |
| `functional_tests/test_orchestration_dependency_citations.py` | Actual authorized final-answer citations, source-free/sibling isolation, exact chunk metadata, immutable lineage after restart/retry, workspace scope, revoked sources and bounded citation metadata |
| `functional_tests/test_orchestration_research_selection.py` | Balanced planning cases, preserved model choices, initial/replan guidance, and capability gates |
| `functional_tests/test_orchestration_deep_research.py` | Multi-query discovery and review, query bounds, logs-only backup recovery, cancellation, partial/empty results, resolved follow-ups, and user-URL provenance |
| `functional_tests/test_orchestration_action_catalog.py` | Scoped discovery, existing governance, exact references, secret-free projections and revocation |
| `functional_tests/test_orchestration_action_planning.py` | Default-off action gating, short requests, validated action inputs, and retained agent selections |
| `functional_tests/test_orchestration_action_runtime.py` | One-action loading, bounded function calls, model authorization, cancellation, usage and resource cleanup; the chart sub-step charts exact rows, cannot reach the action, and receives only saved instructions |
| `functional_tests/test_orchestration_visual_outputs.py` | Visual intent, answer guidance and saved-memory precedence, exact-row downsampling, chart placement, untruncated chart citations, planner visual context, and the Image seed |
| `functional_tests/test_orchestration_single_contract_parity.py` | Gather / Reason / Render parity in the real headless runner: Auto planning and bound execution, knowledge-basis policies, memory and conversation references, optional inputs with one transient retry and disclosure, retries that run again what completed without a retried producer, planner-named visuals and chart placement, the planner descriptor, web search failure classification, and citation links |
| `functional_tests/test_v2_orchestration_planner_display.mjs` | Browser normalization of the planner descriptor, Auto routing, optional inputs, and answer-basis and visual labels |
| `functional_tests/test_orchestration_deliverables.py` | Deliverables validation and the single repair call, server truth, `generate_image` gating, budget and persistence, images embedded in DOCX, PDF and PPTX only from the file's own source lineage and as renditions the renderers accept (a 4.7 MB PNG and WEBP), answers that own their images, a retry that generates a missing image and delivers it in the answer and the Word file, no retry when it could only resend a refused prompt, an approval route that never pays twice, export of reused images, and end-to-end scenarios for a CSV, a Word report with images, a report without a file, and failing search, image, and render steps |
| `functional_tests/test_v2_orchestration_deliverables.mjs` | Browser normalization of deliverables and `delivers`, deliverable states that follow their steps, labels, generated-image helpers, a terminal frame read through the real run stream client, and a retry's image grouped under every answer that lists it, in React V2 and the classic client |
| `ui_tests/test_v2_orchestration_generated_images.py` | The live chat loading an answer's generated images after the run, planned image cards that never offer Approve or Approve all while their image loads, and a reused image shown under both the earlier and the retried answer |
| `functional_tests/test_orchestration_context_picker.py` | Picked tags reach the seeds and both search paths under the parameter `hybrid_search` really takes; a tag scopes the probe rather than replacing it; a picked document reaches the planner and the approval card by name; a browser-supplied name cannot widen access; search citations carry the workspace a document came from; a step can read what an earlier step found, an unusable binding is refused, and a run-time document still respects the configured ceiling |
| `functional_tests/test_orchestration_document_planning_recovery.py` | Picked-document HTTP planning across five file formats, preserved previews and Analyze availability, strict option semantics, source/operation retention, conservative local wiring, two shared corrections including malformed questions, editor compatibility, Auto routing, no execution during planning, and private-content-free debug diagnostics in both sinks |
| `functional_tests/test_orchestration_conversation_context.py` | Message eligibility, bounds, snapshot validation, nullable unused clarifications, strict response validation, bounded repair, token accounting, provider/refusal handling, contextualized adapters, synthesis roles, and URL provenance |
| `functional_tests/test_orchestration_conversation_context_routes.py` | New and existing conversations across HTTP/SSE planning and execution, all approval modes, null clarifications, bounded recovery, model selection and attribution, revocation, completion failures, stream cleanup, stale sources and legacy cutoffs |
| `ui_tests/test_v2_orchestration_conversation_context.py` | Matching clarification/model transport, cancellation, original-turn continuity, all approval modes, visible answer model names and navigation |
| `functional_tests/test_v2_orchestration_progress_lane.mjs` | Planner, plan-ready, saved-memory and reasoning-adjustment steps stay in the orchestration lane, which draws no progress card; an agent hand-off inside an orchestrated turn stays there; tabular and agent lanes keep their cards |
| `ui_tests/test_v2_orchestration_streaming_bubble.py` | While planning, the streaming bubble shows only the reasoning toggle and **Planning**; while a plan runs, manually or auto-approved, only the plan card shows, its status line naming each step and then "Preparing the answer", and **Thinking** never appears; the run's notice stays with the finished answer's reasoning; a stream that is not the run's still shows **Thinking**; no orchestration progress card appears; a tabular turn still draws its card |
| `functional_tests/test_v2_orchestration_run_progress_status.mjs` | The running plan card's status line: starting, a running step's kind of work and title with fallbacks, the gap between steps, every step settled including failed and skipped ones, disabled steps, and waiting runs and steps |
| `functional_tests/test_v2_orchestration_streaming_surface.mjs` | The real controller and stores: the planner holds the streaming surface as `planning` and an approved run as `running`; an auto-approved plan hands it straight to the run; a chat reply sent while a run waits is not mistaken for the run; the phase survives leaving, returning and server re-keying; every write that takes the streaming flag names its owner |

Research-selection evaluation distinguishes contract coverage from model behaviour. A
mocked plan proves that the application preserves an allowed choice; it does not prove
that a real planner chooses the right depth. Compare baseline and revised guidance on
the same approved deployment and synthetic cases, considering both underuse and overuse.
Ambiguous requests may legitimately use ordinary search or deep research. A higher
research-selection rate is not itself a quality improvement.

## Known limitations

- **A full page reload does not automatically restore the inline interview.** Drafts survive
  paging and navigation within the current browser session; reload recovery is a separate
  capability.
- **Recent transcript context only.** There is no orchestration rolling summary or
  cross-chat transcript lookup. A reference outside the retained window may need
  clarification. Enabled scoped fact memories are a separate, bounded source of context.
- **Auto routing binds steps to connected models by task.** Planning uses the selected or
  default model unless a dedicated planner override is configured. With **Auto**, each
  model-backed step is bound to an authorized connected model chosen by task suitability,
  then priority. This applies to every orchestration plan.
  Configured agents retain their own model behavior.
- **No action output workflow.** Existing MCP, OpenAPI and other action types can
  gather knowledge directly, but actions are not file-rendering or delivery
  steps. Actions retain their existing operations, so Gather placement is not a
  read-only guarantee.
- **An agent step produces no file artifacts.** Generated files are written through the
  Flask-bound message-artifact pipeline, which the worker thread cannot reach. The adapter
  surfaces the agent's tool activity as citations instead. Since **0.261.132**, a chart an
  agent creates with its chart tool travels in those citations and is placed in the answer,
  and images are offered as proposal cards by the answer step. Agent steps do not receive
  saved memories.
- **Generated images are AI-generated, and proposal images stay out of files.** Since
  **0.261.138**, a Gather / Reason / Render plan generates each image the user asks for
  and embeds it in DOCX, PDF, and PPTX files. Web search cannot retrieve existing pictures,
  so a report links authentic sources and uses captioned AI-generated images instead of
  presenting them as real photographs or web-sourced pictures. A plan generates at most
  four images, one after another. Proposal images the planner only suggests are generated
  after the user approves each card, so a file rendered during the run cannot contain them.
  A chart renders at most 200 points per series; longer series are reduced to each segment's
  highest and lowest values.
- **Each agent step loads its agent.** Loading an agent resolves Key Vault secrets, hydrates
  every plugin it declares, and introspects SQL and Cosmos schemas. There is no kernel cache,
  so each agent step pays that cost in full. Since **1.0.178** a plan may hold several agent
  steps, bounded only by the plan's step limit; each load is recorded as
  `[AGENT_DELEGATION] Agent kernel built.` with its time (see
  [Agent Steps Bounded by the Plan Step Limit](../fixes/AGENT_STEPS_BOUNDED_BY_PLAN_LIMIT_FIX.md)).
- **Steps run sequentially.** The executor orders steps by dependency but does not run
  independent steps in parallel.
- **Recovery is step-level.** It reuses valid completed checkpoints, not an agent's
  internal tool-loop state. An uncertain failed agent/action requires confirmation
  before retry. Older runs without checkpoints cannot be retroactively resumed.
- **Workflows do not yet execute against this engine.** The run record was shaped with that
  in mind, but the two remain separate.

## Related

- [Orchestration deliverables](ORCHESTRATION_DELIVERABLES.md)
- [Orchestration settings](../../admin/orchestration.md)
- [Chat Orchestration Action Access](CHAT_ORCHESTRATION_ACTIONS.md)
- [Checkpoint recovery](ORCHESTRATION_CHECKPOINT_RECOVERY.md)
- [Error communication fix](../fixes/ORCHESTRATION_ERROR_COMMUNICATION_FIX.md)
- [Conversation context fix](../fixes/ORCHESTRATION_CONVERSATION_CONTEXT_FIX.md)
- [Model selection fix](../fixes/ORCHESTRATION_MODEL_SELECTION_FIX.md)
- `docs/explanation/release_notes.md`
- [Deep research selection and execution fix](../fixes/ORCHESTRATION_DEEP_RESEARCH_SELECTION_FIX.md)
- [Duplicate progress card fix](../fixes/ORCHESTRATION_DUPLICATE_PROGRESS_CARD_FIX.md)
