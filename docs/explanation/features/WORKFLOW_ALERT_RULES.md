# Workflow Alert Rules

Conditional, severity-graded notifications for personal and group workflows.

- **Implemented in version:** `0.250.213`
- **Updated in version:** `1.0.412` (a rule can compare a task's calculated records); `1.0.307` (rules read whole outputs; not-checked rules are recorded and shown)
- **Applies to:** personal workflows and group workflows
- **Dependencies:** existing workflow runner, notification center, Semantic Kernel SimpleChat plugin

## Overview

Before this feature a workflow carried a single `alert_priority` field with the values
`none`, `low`, `medium` or `high`. If it was anything other than `none`, the runner created a
notification on **every** run, whether the run succeeded or failed and regardless of what it found.
The alert therefore only told the owner "the workflow ran," which made it easy to either drown in
notifications or turn them off entirely.

Workflow alert rules replace that single switch with a small rule engine. An owner declares **why**
a workflow should notify them and **how loudly**, and a run that matches nothing produces no
notification at all.

## Architecture

```
run finishes (completed / failed / cancelled)
        │
        ▼
build_workflow_alert_facts()  ──►  run status, the whole final output, each task's whole output
                                   (alert_task_outputs, this run only) with references to the
                                   records its calculation retained, File Sync result, agent
                                   raised signals, error text
        │
        ▼
evaluate_workflow_alert_rules()
        │   deterministic rules evaluated first (free); a record value rule opens the
        │   retained records through the workflow owner's own access
        │   model evaluated rules batched into one call, and skipped entirely when a
        │   deterministic rule already matched at or above their severity; the call is
        │   checked against the model's input budget and sent whole, or not at all
        ▼
decision { should_alert, severity, category, delivery, matched_rules[], reasons[],
           unevaluated_rules[], model_evaluation { state, input } }
        │
        ├── should_alert = False  ──►  no notification, decision recorded on the run
        └── should_alert = True   ──►  create_workflow_priority_notification()
```

### File structure

| File | Role |
|---|---|
| `application/single_app/functions_workflow_alerts.py` | Rule schema, validation, evaluators, batched model evaluation, legacy migration |
| `application/single_app/functions_workflow_alert_records.py` | The record sets a task's calculation retained, and which of their values can be compared |
| `application/single_app/functions_workflow_chat_execution.py` | Carries the record references out of a finished task; the authorized records reader |
| `application/single_app/functions_workflow_runner.py` | Builds the facts, calls the engine, records the decision, creates the notification, hosts the agent signal scope |
| `application/single_app/functions_personal_workflows.py` | Normalizes alert settings on personal workflow save |
| `application/single_app/functions_group_workflows.py` | Normalizes alert settings on group workflow save |
| `application/single_app/functions_notifications.py` | Severity and category presentation, notify-only filtering |
| `application/single_app/functions_workflow_activity.py` | Surfaces the configured rules and each run's alert decision |
| `application/single_app/semantic_kernel_plugins/simplechat_plugin.py` | `raise_workflow_alert` kernel function |
| `application/single_app/static/js/workspace/workspace_workflows.js` | Rules editor used by both the personal and group workflow modals |
| `application/single_app/static/js/notifications.js` | Badge styling, failure wording, delivery gating |

`functions_workflow_alerts.py` deliberately imports neither the workflow runner nor the workflow
CRUD modules, so it can be shared by every caller without an import cycle. The model client is
injected into the engine as a callable for the same reason.

## Configuration

Alert settings live on the workflow document:

```jsonc
{
  "alert_mode": "off | every_run | rules",
  "alert_priority": "none | low | medium | high",   // only used by every_run
  "alert_rules": [
    {
      "id": "uuid",
      "name": "Expiring certificates",
      "enabled": true,
      "severity": "info | low | medium | high | critical",
      "delivery": "default | notify_only | popup",
      "require_acknowledgment": true,           // stored only when true (0.261.235)
      "sound": "once | repeat",                 // stored only when not "off" (0.261.235)
      "size": "medium | large",                 // stored only when not "small" (0.261.235)
      "audience": "group",                      // group workflows only, stored only when not "owner" (0.261.235)
      "scope": { "type": "final | any_task | task", "task_id": "" },
      "condition": { "type": "...", /* type specific fields */ }
    }
  ],
  "alert_evaluation": { "on_error": "skip | alert" }
}
```

### Alert modes

| Mode | Behavior |
|---|---|
| `off` | The workflow never notifies. |
| `every_run` | The legacy behavior. Every completed or failed run notifies at `alert_priority`. Cancelled runs stay silent, as before. |
| `rules` | Only runs matching an enabled rule notify. |

Selecting `rules` with an empty rule list, or `every_run` with a priority of `none`, is rejected at
save time so the configuration cannot silently mean "never notify."

### Condition types

| Type | Fields | Matches when |
|---|---|---|
| `run_status` | `statuses[]` from `completed`, `failed`, `cancelled`, `completed_with_task_errors` | The run ended in one of the listed statuses |
| `task_status` | `statuses[]` from `succeeded`, `failed` | A task in scope ended in one of the listed statuses |
| `text_match` | `mode` (`contains_any`, `contains_all`, `not_contains`, `regex`), `values[]` or `pattern`, `case_sensitive` | The scoped output matches |
| `file_sync` | `outcome` (`changes_found`, `no_changes`, `sync_failed`) | The pre-run File Sync produced that outcome |
| `no_output` | — | The scoped output was empty |
| `model_evaluation` | `prompt` | A model judges the plain-English condition to be met |
| `record_value` | `field`, `operator` (`gt`, `gte`, `lt`, `lte`, `eq`, `ne`), `value` (a number, or true/false with `eq` and `ne`) | Any record the task's spreadsheet calculation retained has a field value that meets the comparison |
| `agent_signal` | `signal_name`, `min_severity` | The agent raised a matching signal during the run |

`run_status`, `file_sync` and `agent_signal` read run-level facts, so they ignore scope. Every other
condition honors the rule's scope. A `record_value` rule must be scoped to one task.

### Scope

| Scope | Reads |
|---|---|
| `final` | The final workflow reply |
| `any_task` | Each task's output, evaluated independently |
| `task` | One specific task's output, selected by `task_id` |

`contains_all` is evaluated per candidate, so `any_task` means "one task output contains all of the
values" rather than "the values appear somewhere across the run."

From 1.0.307 every scope reads whole text. The runner's merge keeps a run-time list,
`alert_task_outputs` (task id, name, status, error and the task's whole reply), on the execution
result and hands it to `build_workflow_alert_facts`. It is not saved: the run record's
`task_results` keep a 220-character `response_preview`, which is never read by a rule. Before
1.0.307 the facts read a nested `task` / `result` shape the runner never passed, so `task` and
`any_task` rules read no task text (see the fix document below).

### Severity, category and delivery

| Severity | Icon | Color | Default delivery |
|---|---|---|---|
| `info` | `bi-info-circle` | info | Notification bell only |
| `low` | `bi-bell` | info | Notification bell only |
| `medium` | `bi-exclamation-circle` | warning | Pop-up alert |
| `high` | `bi-exclamation-triangle` | danger | Pop-up alert |
| `critical` | `bi-exclamation-octagon` | danger, wider accent | Pop-up alert |

Each rule can override the delivery with `notify_only` or `popup`.

Separately from severity, every alert carries a **category**. When the winning rule was triggered by
a run error, a task failure, a File Sync failure, or an empty run, the category is `failure`, which
swaps the icon to `bi-x-octagon`, forces the danger accent, and changes the badge from
`HIGH PRIORITY` to `HIGH FAILURE`. This keeps "the workflow broke" visually distinct from "the
workflow found something," at whatever severity the owner chose.

### Resolving multiple matches

All enabled rules are evaluated. The **highest severity match wins** and sets the severity, category
and delivery; ties are broken by rule order. Every matched rule is still reported, and the alert
detail opens with a `Triggered by` section listing each matched rule, its severity and its reason.

One run produces at most one notification no matter how many rules match.

### Pop-up options and audience

From **0.261.235** a rule can also ask for acknowledgment, a sound, a size and, in a group
workflow, the whole group as its audience. See
[Workflow Alert Acknowledgment, Sounds, Sizes and Team Delivery](WORKFLOW_ALERT_ACKNOWLEDGMENT.md).

| Field | Values | Rule |
|---|---|---|
| `require_acknowledgment` | `false` (default), `true` | Needs a rule that pops up |
| `sound` | `off` (default), `once`, `repeat` | Needs a rule that pops up; `repeat` needs `require_acknowledgment` |
| `size` | `small` (default), `medium`, `large` | Needs a rule that pops up |
| `audience` | `owner` (default), `group` | Group workflows only; works with bell-only rules too |

Unlike severity, these options don't follow the winning rule. Each takes the **strongest value any
matched rule asked for**: any rule requiring acknowledgment makes the alert require it, and the
loudest sound, the largest size and the widest audience apply. A louder rule that didn't ask for an
option can't quieten it. An option that only makes sense as a pop-up also forces the delivery to
`popup`, even when the winning rule only notifies. `every_run` mode keeps the defaults.

## Record value conditions

A `record_value` rule (from 1.0.412) compares one field of the records a task calculated from its
spreadsheets with a number or a boolean, such as *"alert me if any shelter is over 90% full"*:

```json
{ "type": "record_value", "field": "occupancy_percentage", "operator": "gt", "value": 90 }
```

The server reads the values and compares them. No model is called, and the task's reply text is
never read, so a wrong sentence in a report cannot raise or hide the alert.

- **What is read.** A finished chat-execution task hands over references to the `records` its
  `tabular_analyze` steps retained, never the values. When a rule needs them, the records are opened
  through the result service as the workflow's owner, with the sources' access and the stored content
  checked again. A field several rules read is opened once.
- **How values compare.** Numbers compare exactly, as decimals. A text column compares when every
  value is a plainly written number (`83.33`), which is how the calculation writes sums; `95%` or
  `1,000` is not. A boolean compares only with a boolean. An empty value meets no comparison.
- **The field's name.** The calculation names its own columns while the task runs, so the task's
  request states each column its record value rules compare (`[Required record fields]`). Whether the
  records have it is then read from the retained result, never assumed.
- **Not checked is never "not matched".** Each case below lists the rule in `unevaluated_rules` with
  its reason, and `alert_evaluation.on_error` decides whether it alerts:

| `reason_code` | The rule was not checked because |
|---|---|
| `workflow_alert_records_none` | The task retained no calculated records |
| `workflow_alert_records_incomplete` | The records are marked partial |
| `workflow_alert_record_field_missing` | No record set has the field |
| `workflow_alert_record_field_ambiguous` | More than one record set has the field, as when the task repeats in a loop |
| `workflow_alert_record_value_not_comparable` | The field's values cannot be compared with the rule's value |
| `workflow_alert_records_unavailable` | The records could not be opened |

A match names the count and the comparison, for example "1 of 4 records has occupancy_percentage
greater than 90", and no value from the records.

## Model evaluated conditions

A `model_evaluation` rule holds a plain-English condition such as *"any certificate expires within
14 days."* Use one when the condition is a judgement about text. When it compares a calculated number,
use a [record value condition](#record-value-conditions). Model evaluated conditions are the only ones
that cost tokens, so they are tightly bounded:

- **One call per run at most.** Every pending model evaluated rule is batched into a single prompt
  and the model returns one JSON verdict per rule.
- **Skipped when moot.** If a deterministic rule already matched at or above a model rule's
  severity, that model rule cannot change the outcome and is not sent, unless it asks for a pop-up
  option the matches don't already give (acknowledgment, a louder sound, a larger size or the whole
  group; see [Pop-up options and audience](#pop-up-options-and-audience)). When no model rule
  remains, no model client is even resolved.
- **Whole input, or not judged.** Each rule's scoped output is sent whole, as numbered sections
  (`S1`, `S2`, ...); a text two rules share is sent once, and each condition lists only its own
  scope's sections and is judged on them alone. Nothing is cut. The runner builds and calls the
  evaluator inside `workflow_context_budget_scope`, so the request is checked by
  `calculate_workflow_context_budget` against the model's own input budget and the response length
  is reserved from it. A request that does not fit raises `WorkflowAlertInputExceedsModel`; the
  rules are recorded as not judged with `workflow_alert_input_exceeds_model`, and `on_error`
  decides whether that alerts. Before 1.0.307 the pooled text was cut at 12,000 characters
  without any record of the cut.
- **Typed state.** `decision.model_evaluation.state` is `judged`, `not_judged` or `not_needed`,
  with `error_code` (`workflow_alert_evaluation_failed`, `workflow_alert_evaluator_unavailable`,
  `workflow_alert_input_exceeds_model`) and `input` counts (`sections`, `characters`, and when the
  model was asked, `input_tokens`, `input_budget_tokens`, `limit_status`). Never content.
- **Strict output.** The response is parsed as JSON, tolerating markdown fences and surrounding
  chatter. `alert_evaluation.on_error` decides what happens when it cannot be parsed or the call
  fails, or when the output does not fit the model: `skip` raises nothing, `alert` raises the rule
  as a `failure` so the condition is not dropped. Either way the rule is listed in
  `unevaluated_rules` and shown on the run's activity page.

The evaluator uses the workflow's own runner model and falls back to the app default.

## Agent raised alerts

Agent-runner workflows can raise an alert mid-run through the SimpleChat plugin:

```text
raise_workflow_alert(severity, title, reason, signal_name)
```

The signal is written into a run-scoped `contextvar` that the runner opens around the whole run and
resets in a `finally` block, so signals never leak between runs. Outside an active workflow run the
function refuses with a `PermissionError`, so a normal chat cannot fabricate a workflow
notification.

An `agent_signal` rule then decides whether the signal notifies anyone. The rule's severity acts as
a **floor**: an agent can escalate above it but never quiet it below. Use `signal_name` to route
distinct signals to distinct rules.

`raise_workflow_alert` is **opt-in**. It is registered with `default_enabled: False`, so existing
agents do not silently gain the ability to create notifications; an admin enables it per action in
the agent or plugin capability toggles.

## Usage

### Configuring rules

1. Open a workflow in the personal or group workspace and go to the **Review** step.
2. Under **Alerts**, set **When to alert**:
   - *Never notify me* for silence.
   - *Only when a condition is met* to use rules.
   - *On every run* to keep the legacy behavior.
3. In rules mode, add rules with **Add rule**. For each rule choose a name, condition, severity and
   delivery, then fill in the condition fields and, where relevant, what the rule should look at.
4. Choose what should happen when a condition cannot be checked. The choice appears once a rule asks
   a model to judge or compares a record value.

### Example: alert only on something worth knowing

| Rule | Condition | Severity |
|---|---|---|
| Run failed | Run status is `failed` | `high` |
| Over capacity | Record value: `occupancy_percentage` is greater than 90, on the task that calculates it | `critical` |
| Expiring certificates | A model judges "any certificate expires within 14 days" | `critical` |
| Nightly ran | Run status is `completed` | `info` |

A clean nightly run produces a quiet bell entry. A run that finds an expiring certificate raises a
critical pop-up listing every matched rule. A broken run raises a high failure alert.

## Migration

Workflows saved before this feature only carry `alert_priority`. They are migrated **on read** by
`resolve_workflow_alert_config()`, so no data migration is required and behavior is preserved
exactly:

| Legacy value | Migrated rules |
|---|---|
| `none` | Mode `off`, no rules |
| `low` / `medium` / `high` | Mode `rules` with `Run failed → high` and `Run completed → <priority>` |

Because legacy alerts always opened the modal regardless of priority, the migrated rules pin
`delivery` to `popup` rather than inheriting the new severity default. The rules are ordinary
editable rules, so an owner can prune the noisy one. Cancelled runs did not alert before and still
do not.

Clients that predate alert rules, such as the `create_personal_workflow` plugin function, still send
only `alert_priority`; the save path materializes the same migrated rules for them.

## Observability

Each run records a compact `alert_decision` on its run record, including whether it alerted, the
winning severity and category, and every matched rule with its reason. This is surfaced through
`functions_workflow_activity.py` alongside the workflow's configured rules, so an owner can see why
a run did or did not alert. The decision is also written to App Insights through `log_event`.

From 1.0.307 the record also keeps `unevaluated_rules` (rule id, name, condition type and a reviewed
`reason_code`) and `model_evaluation` (`state`, rule ids, `error_code`, `input` counts). The public
projection (`sanitize_workflow_alert_record`) keeps only reviewed reason codes and adds the reviewed
sentence for each. The V2 Workflow activity page shows an **Alerts** line under the run's figures:
the decision's summary, for example "No alert rule matched this run; 1 rule was not checked.", and
each rule that was not checked with its reason.

## Limitations and safeguards

- **Regex safety.** Patterns are capped at 200 characters, compiled at save time, and rejected when
  they contain a quantified group that itself contains a quantifier, which is the classic
  catastrophic backtracking shape. A pattern searches each scoped text whole, up to
  `WORKFLOW_ALERT_REGEX_TEXT_LIMIT` (200,000 characters); a longer text is not searched at all and
  the rule is recorded as not checked (`workflow_alert_text_exceeds_regex_limit`). Contains and
  not-contains modes search the whole text (they were cut at 20,000 characters before 1.0.307).
- **Record values.** The records must come from a task that calculates from spreadsheets in chat
  execution. Any one record meeting the comparison matches; a rule cannot compare two fields, or a
  total across records unless the task calculates that total as a field.
- **Rule count.** A workflow supports up to 20 alert rules.
- **One notification per run.** Multiple matches raise the severity and add reasons, they do not
  multiply notifications.
- **No cooldown yet.** A condition that persists across a short schedule will alert on every cycle.
  Per-rule cooldown and digest rollups are planned follow-ups.
- **Model cost.** Model evaluated conditions add at most one model call per run, sized by the output the rules read (a rule scoped to one task reads only that task). Workflows
  using only deterministic conditions add no model calls.

## Related tests

| Test | Covers |
|---|---|
| `functional_tests/test_workflow_alert_rules.py` | Every condition type, scoping, severity resolution, failure category, validation, legacy migration |
| `functional_tests/test_workflow_alert_model_evaluation.py` | Batching, the skip optimization, response parsing, `on_error` handling, whole-output prompts |
| `functional_tests/test_workflow_alert_evaluation_input.py` | Whole task outputs from the runner's merge, task scopes, per-rule sections, output over the model budget, regex bound, the saved typed state |
| `functional_tests/test_workflow_alert_record_value.py` | Record value rules: exact comparison, every not-checked reason, the request text, and a shelter occupancy check through the real calculation, retained result and authorized reader |
| `functional_tests/test_v2_workflow_activity.py` | The activity page's **Alerts** line, read from a snapshot the server builds |
| `functional_tests/test_workflow_alert_agent_signal.py` | Signal normalization, severity floor, named routing, plugin gating and opt-in default |
| `functional_tests/test_workflow_priority_alerts.py` | Existing alert content and deep-link behavior |
| `ui_tests/test_workspace_workflow_alert_rules.py` | The rules editor and legacy rule loading |
| `ui_tests/test_workflow_priority_alert_modal.py` | Critical severity, failure styling, notify-only suppression |

## Related documentation

- `docs/explanation/features/WORKFLOW_PRIORITY_ALERTS.md` — the original alert modal and deep links
- `docs/explanation/fixes/WORKFLOW_ALERT_PARTIAL_OUTPUT_FIX.md` — whole-output rules, task scopes and the not-checked state (1.0.307)
- `docs/explanation/release_notes.md` — release entry for `0.250.213`
