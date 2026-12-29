# functions_orchestration_services.py
"""Bind initialized application resources to the retained-result runtime.

Version: 0.261.245

The web and scheduler owners supply storage, current access callbacks and private
artifact transport. This module never discovers configuration, credentials or
Flask request state, and never initializes a client as an import side effect.
Each run attempt is its own approved work, so a retry's files never reuse the
superseded attempt's output identity. A merged document's original files are read
only through the owner-supplied document reader (0.261.245).
"""

import hashlib
import logging
from copy import deepcopy

from content_screening.contracts import DocumentHeldError
from functions_appinsights import log_event, workflow_log_context
from functions_document_analysis_checkpoints import AnalysisWorkUnitCheckpoints
from functions_generated_export_contracts import GeneratedFileExportError
from functions_generated_export_registry import (
    PREPARED_SLIDE_DECK_VERSION,
    get_generated_file_export_catalog,
    get_prepared_slide_deck_schema,
)
from functions_orchestration_output_store import OrchestrationOutputStore, OutputError
from functions_orchestration_capability_allowlist import (
    ANSWER_ONLY_CAPABILITIES,
    CAPABILITY_WORKFLOW_HANDOFF,
    CAPABILITY_WORKFLOW_PROPOSE,
    CAPABILITY_WORKFLOW_RUN,
)
from functions_orchestration_rendering import OrchestrationRenderingService, check_prepared_file_content
from functions_orchestration_result_contracts import (
    InputBinding, ResultContractError, ResultRef, TaskResult, canonical_bytes, canonical_digest,
    narrative_result_ready,
)
from functions_orchestration_results import OrchestrationResultAccess, OrchestrationResults, ResultUnavailableError
from functions_orchestration_shown_outputs import (
    answer_as_saved, earlier_output_facts, result_alias, step_made_from,
)
from functions_tabular_merge import (
    TABULAR_COLUMN_MAPPING_PROFILE, TabularMergeError, tabular_column_mapping_schema, tabular_mapping_from_profile,
)
from functions_workflow_result_store import _orchestration_identity


MAX_RESULT_ALIASES = 64
# The most runs whose results one turn is offered.
MAX_OFFERED_RUNS = 10


def composition_profiles():
    """Use each owner's exact prepared-content schema, not a second grammar.

    The slide deck schema is the renderer's; the column mapping schema is the merge engine's.
    """
    return {
        PREPARED_SLIDE_DECK_VERSION: get_prepared_slide_deck_schema(),
        TABULAR_COLUMN_MAPPING_PROFILE: tabular_column_mapping_schema(),
        "document_transform_v1": _document_transform_schema(),
    }


def _document_transform_schema():
    # Native Office inspection is needed only when the prepared-content catalog is built.
    from functions_document_transform import get_document_transform_schema

    return get_document_transform_schema()


def validate_composition_profile(profile, value):
    if profile == "document_transform_v1":
        from functions_document_transform import DocumentTransformError, validate_document_transform

        try:
            validate_document_transform(value)
        except DocumentTransformError as exc:
            raise ResultContractError("result_schema_invalid") from exc
        return True
    if profile == TABULAR_COLUMN_MAPPING_PROFILE:
        try:
            tabular_mapping_from_profile(value)
        except TabularMergeError as exc:
            # Asking once more names the broken rule; the reply itself is never logged.
            raise ResultContractError("result_schema_invalid") from exc
        return True
    if profile != PREPARED_SLIDE_DECK_VERSION:
        raise ResultContractError("result_profile_unavailable")
    # Office libraries are execution dependencies, not registry/bootstrap dependencies.
    from functions_generated_office_adapters import prepare_generated_slide_deck
    from functions_office_file_renderers import OfficeRenderError

    # What the slides broke goes back to their author with the refusal (from 0.261.549): the
    # schema paths and rules, the two counts, or the slide, shape, rule and measurements.
    try:
        prepare_generated_slide_deck(value)
    except GeneratedFileExportError as exc:
        if exc.code not in {"invalid_data", "count_mismatch"}:
            raise
        error = ResultContractError(
            "result_count_mismatch" if exc.code == "count_mismatch" else "result_schema_invalid",
        )
        if getattr(exc, "issues", None):
            error.validation_issues = exc.issues
        raise error from exc
    except OfficeRenderError as exc:
        if exc.code != "layout_overflow":
            raise
        error = ResultContractError("result_layout_invalid")
        if exc.detail:
            error.validation_issues = [exc.detail]
        raise error from exc
    return True


def admitted_result_aliases(record, results):
    """Reopen server-stored aliases; browser descriptors never enter this boundary."""
    values = record.get("result_aliases", {})
    if type(values) is not dict or len(values) > MAX_RESULT_ALIASES:
        raise ResultContractError("result_reference_untrusted")
    aliases = {}
    for alias, value in values.items():
        InputBinding(existing_result=alias)
        reference = ResultRef.from_dict(value)
        if reference.producer.capability_id in ANSWER_ONLY_CAPABILITIES:
            # Discovery never stores one; a stored alias naming a saved workflow result fails closed.
            raise ResultContractError("result_reference_untrusted")
        try:
            results.open_result(
                reference, require_current_sources=True, allow_partial=narrative_result_ready(reference),
            ).recheck()
        except (ResultUnavailableError, ResultContractError, PermissionError) as error:
            log_event(
                "[ORCHESTRATION_RUNS] A retained result alias could not be admitted.",
                level=logging.WARNING,
                extra={
                    **workflow_log_context(
                        conversation_id=results.access.conversation_id,
                        run_id=reference.producer.run_id, step_id=reference.producer.step_id,
                    ),
                    "consumer_run_id_hash": workflow_log_context(
                        run_id=record.get("id"),
                    ).get("run_id_hash"),
                    "result_alias_hash": hashlib.sha256(alias.encode("utf-8")).hexdigest(),
                    "stage": "result_alias_admission", "error_type": type(error).__name__,
                    "authority_reason": (
                        error.code if isinstance(error, (ResultUnavailableError, ResultContractError))
                        else "result_access_denied"
                    ),
                    "result_kind": reference.kind,
                },
            )
            raise
        aliases[alias] = reference
    return aliases


RESULT_DETAIL_QUESTION_MAX = 600
RESULT_DETAIL_COLUMNS_MAX = 40
RESULT_DETAIL_DOCUMENTS_MAX = 50
# The most of a declared selecting condition an earlier result's detail carries (from 1.0.232).
RESULT_DETAIL_CONDITION_MAX = 300
# As many inputs as a records output's declaration may name (from 1.0.254).
RESULT_DETAIL_ENUMERATED_INPUTS_MAX = 32
# What the planner is shown about earlier results, in all. The newest results are described
# in full first; one that does not fit keeps what produced it and says the rest is not listed.
RESULT_DETAILS_MAX_BYTES = 24 * 1024


def _result_source_documents(run, step_id, earlier):
    """The documents one step's result was made from: its own, and those of every step and
    earlier result it reads. ``earlier`` maps a result's digest to the documents of a
    result an earlier run of the conversation produced."""
    steps = {
        step.get("step_id"): step for step in (run.get("plan") or {}).get("steps") or ()
        if type(step) is dict
    }
    saved = run.get("result_aliases") if type(run.get("result_aliases")) is dict else {}
    selected = (run.get("seeds") or {}).get("document_ids") if type(run.get("seeds")) is dict else None
    found, seen, waiting = [], set(), [step_id]
    while waiting:
        current = waiting.pop()
        step = steps.get(current)
        if current in seen or step is None:
            continue
        seen.add(current)
        arguments = step.get("arguments") if type(step.get("arguments")) is dict else {}
        for name in ("document_ids", "right_document_ids", "left_document_id", "reference_document_ids"):
            value = arguments.get(name)
            found.extend(item for item in ([value] if type(value) is str else value or ()) if type(item) is str)
        if step.get("capability_id") == "document_search" and not arguments.get("document_ids"):
            # A search that names no document reads the sources selected for its turn.
            found.extend(item for item in (selected if type(selected) is list else ()) if type(item) is str)
        for named in (step.get("inputs") or {}).values() if type(step.get("inputs")) is dict else ():
            binding = named.get("binding") if type(named) is dict else None
            if type(binding) is not dict:
                continue
            if type(binding.get("step_id")) is str:
                waiting.append(binding["step_id"])
            reference = saved.get(binding.get("existing_result"))
            if type(reference) is dict:
                found.extend(earlier.get(canonical_digest(reference), ()))
    return list(dict.fromkeys(found))


RESULT_DETAIL_SHOWN_ANSWERS_MAX = 4


def shown_answer_inputs(runs):
    """The answer messages each result was read by, by the result's digest (from 1.0.224).

    A result is read by a shown answer when it is a direct input of the step that wrote a
    completed turn's answer. The answer read its items in stored order, the order any later step
    reads them in, so "the first five" of that answer are the first five items of this result
    (run 24, TRE-14). Message ids, newest last, at most ``RESULT_DETAIL_SHOWN_ANSWERS_MAX``. The
    rows themselves are not read here: a read that stops early cannot check the result's digest,
    and every offered result would be authorized a second time.
    """
    found = {}
    for run in sorted(
        (item for item in runs or () if type(item) is dict), key=lambda item: str(item.get("created_at") or ""),
    ):
        message_id = run.get("assistant_message_id")
        if run.get("status") != "completed" or not run.get("final_response") or type(message_id) is not str:
            continue
        try:
            final = ResultRef.from_dict(run["final_response"])
        except Exception:
            # A saved final response that cannot be read names no answer step.
            continue
        steps = {
            step.get("step_id"): step for step in (run.get("plan") or {}).get("steps") or ()
            if type(step) is dict
        }
        answer_step = steps.get(final.producer.step_id) or {}
        tasks = run.get("task_results") if type(run.get("task_results")) is dict else {}
        saved = run.get("result_aliases") if type(run.get("result_aliases")) is dict else {}
        inputs = answer_step.get("inputs") if type(answer_step.get("inputs")) is dict else {}
        for named in inputs.values():
            binding = named.get("binding") if type(named) is dict else None
            if type(binding) is not dict:
                continue
            digests = []
            if type(binding.get("step_id")) is str and binding["step_id"] in tasks:
                try:
                    task = TaskResult.from_dict(tasks[binding["step_id"]])
                except Exception:
                    # Refused, with its code, where the run's results are admitted.
                    continue
                digests.extend(
                    canonical_digest(reference.to_dict()) for reference in task.outputs
                    if reference.output_name == binding.get("output_name")
                )
            elif type(saved.get(binding.get("existing_result"))) is dict:
                digests.append(canonical_digest(saved[binding["existing_result"]]))
            for digest in digests:
                readers = found.setdefault(digest, [])
                if message_id not in readers:
                    readers.append(message_id)
                del readers[:-RESULT_DETAIL_SHOWN_ANSWERS_MAX]
    return found


def _result_detail(run, reference, documents, shown_in=None):
    """What an offered result is, for the planner that may read it (from 0.261.524).

    An alias, a kind and a completeness did not say what a result held, so a later turn
    that needed a figure an earlier turn had calculated could only calculate it again,
    and could get another number. Read from the run's own saved plan and reference.
    """
    step = next((
        item for item in (run.get("plan") or {}).get("steps") or ()
        if type(item) is dict and item.get("step_id") == reference.producer.step_id
    ), {})
    arguments = step.get("arguments") if type(step.get("arguments")) is dict else {}
    detail = {
        "produced_by": reference.producer.capability_id, "output_name": reference.output_name,
        "item_count": reference.item_count,
        "document_ids": list(documents[:RESULT_DETAIL_DOCUMENTS_MAX]),
    }
    if len(documents) > RESULT_DETAIL_DOCUMENTS_MAX:
        detail["document_ids_not_listed"] = len(documents) - RESULT_DETAIL_DOCUMENTS_MAX
    # Whether this result is the answer its turn showed the user (from 0.261.546): a plan
    # that returns it unchanged shows the same text again.
    try:
        shown = bool(run.get("final_response")) and ResultRef.from_dict(run["final_response"]) == reference
    except Exception:
        # A saved final response that cannot be read as a reference names no shown answer.
        shown = False
    if shown:
        detail["shown_to_the_user_as_an_answer"] = True
    # The answers that read it, in its stored order (from 1.0.224): what "the first five" of such
    # an answer points at.
    readers = shown_in.get(canonical_digest(reference.to_dict())) if shown_in else None
    if readers:
        detail["read_by_shown_answers"] = list(readers)
    # Which native part of a document a reader read: a plan rule asks it of an input.
    if type(arguments.get("native_section")) is str and arguments["native_section"]:
        detail["native_section"] = arguments["native_section"][:40]
    # Which native tabular operation made it (prepare or relate): the calculation rules ask it
    # of an earlier result as of a step of the plan (from 1.0.171).
    if type(arguments.get("native_operation")) is str and arguments["native_operation"]:
        detail["native_operation"] = arguments["native_operation"][:40]
    if type(step.get("title")) is str and step["title"]:
        detail["step_title"] = step["title"][:200]
    if type(arguments.get("question")) is str and arguments["question"]:
        detail["question"] = arguments["question"][:RESULT_DETAIL_QUESTION_MAX]
    if reference.columns:
        # How many of its items hold a value in each column (from 1.0.229), for a result written
        # since its counts were kept. A planner offered "records, 152 items" could not tell that
        # four of its columns held nothing (run 24, TRE-14 t2).
        counts = reference.column_value_counts or ()
        # A column its plan expected a value in every row of, where some cells are empty (from
        # 1.0.254): the count says how many, this says the plan asked for all of them.
        expected = {
            column.get("name") for item in step.get("outputs") or ()
            if type(item) is dict and item.get("name") == reference.output_name
            for column in item.get("columns") or () if type(column) is dict and not column.get("nullable")
        } if step.get("capability_id") == "compose" else set()
        detail["columns"] = [
            {
                "name": column.name, "type": column.value_type,
                **({"rows_with_a_value": counts[index]} if index < len(counts) else {}),
                **({"expected_in_every_row": True} if (
                    column.name in expected and index < len(counts) and counts[index] < reference.item_count
                ) else {}),
            }
            for index, column in enumerate(reference.columns[:RESULT_DETAIL_COLUMNS_MAX])
        ]
        if len(reference.columns) > RESULT_DETAIL_COLUMNS_MAX:
            detail["columns_not_listed"] = len(reference.columns) - RESULT_DETAIL_COLUMNS_MAX
    enumerates = _enumerates_fact(run, step, reference.output_name)
    if enumerates is not None:
        detail["enumerates"] = enumerates
    # What this result holds as an output a later turn may change, what made it and what it was
    # made from, and the files rendered from it (from 1.0.230). The plan rule
    # ``earlier_output_not_bound`` reads the maker and the lineage.
    try:
        detail.update(earlier_output_facts(run, reference))
    except Exception as error:
        # A saved run these facts cannot be read from leaves the result described as before.
        log_event(
            "[ORCHESTRATION_RUNS] An earlier result's output facts could not be read.",
            level=logging.WARNING,
            extra={"stage": "earlier_output_facts", "error_type": type(error).__name__},
        )
    return detail


def _enumerates_fact(run, step, output_name):
    """What a records output of a compose step declared it enumerates, as a fact (from 1.0.232).

    ``rows`` as declared; for ``all`` and ``selected`` the inputs it named, the aliases of the
    results they read and their item count together, and for ``selected`` the condition. A
    later plan can tell a register of 13 rows selected from 27 by a stated condition from one
    its step wrote with no input to count (run 24, OIG-10 t3 against run 23). For ``authored``,
    the records inputs its step read all the same, and their item count together (from 1.0.254).
    """
    output = next((
        item for item in step.get("outputs") or ()
        if type(item) is dict and item.get("name") == output_name
    ), {})
    declared = output.get("enumerates")
    if type(declared) is not dict or declared.get("rows") not in ("all", "selected", "authored"):
        return None
    fact = {"rows": declared["rows"]}
    if declared["rows"] == "authored":
        bound = step.get("inputs") if type(step.get("inputs")) is dict else {}
        rows_read = {
            str(name)[:64]: reference.item_count for name, reference in (
                (name, _input_reference(run, step, name)) for name in bound
            ) if reference is not None and reference.kind == "records-v1"
        }
        if rows_read:
            fact["records_inputs"] = list(rows_read)[:RESULT_DETAIL_ENUMERATED_INPUTS_MAX]
            fact["items_in"] = sum(rows_read.values())
        return fact
    named = [
        str(name)[:64] for name in declared.get("inputs") or () if type(name) is str
    ][:RESULT_DETAIL_ENUMERATED_INPUTS_MAX]
    fact["inputs"] = named
    if declared["rows"] == "selected" and type(declared.get("condition")) is str:
        fact["condition"] = declared["condition"][:RESULT_DETAIL_CONDITION_MAX]
    read = [_input_reference(run, step, name) for name in named]
    if named and all(reference is not None for reference in read):
        fact["results"] = [f"saved_{canonical_digest(reference.to_dict())[:48]}" for reference in read]
        fact["items_in"] = sum(reference.item_count for reference in read)
    return fact


def _input_reference(run, step, name):
    """The result a step's named input read in that run, or None when it cannot be read back."""
    named = (step.get("inputs") or {}).get(name) if type(step.get("inputs")) is dict else None
    binding = named.get("binding") if type(named) is dict else None
    if type(binding) is not dict:
        return None
    try:
        if type(binding.get("step_id")) is str:
            task = (run.get("task_results") or {}).get(binding["step_id"])
            return TaskResult.from_dict(task).output(binding.get("output_name")) if type(task) is dict else None
        saved = (run.get("result_aliases") or {}).get(binding.get("existing_result"))
        return ResultRef.from_dict(saved) if type(saved) is dict else None
    except Exception:
        # A saved result that cannot be read back names no result; the declaration still stands.
        return None


def _bounded_result_details(details):
    """Details within ``RESULT_DETAILS_MAX_BYTES``, the newest results described first."""
    remaining, bounded = RESULT_DETAILS_MAX_BYTES, {}
    for alias in reversed(list(details)):
        detail = details[alias]
        size = len(canonical_bytes(detail))
        if size > remaining:
            detail = {
                "produced_by": detail["produced_by"], "output_name": detail["output_name"],
                "item_count": detail["item_count"], "details_not_listed": True,
                **({"shown_to_the_user_as_an_answer": True} if detail.get("shown_to_the_user_as_an_answer") else {}),
                **({"read_by_shown_answers": detail["read_by_shown_answers"]}
                   if "read_by_shown_answers" in detail else {}),
                **({"native_section": detail["native_section"]} if "native_section" in detail else {}),
                **({"native_operation": detail["native_operation"]} if "native_operation" in detail else {}),
                **({"enumerates": detail["enumerates"]} if "enumerates" in detail else {}),
                # Kept whole: a plan rule reads them, and each is bounded (from 1.0.230).
                **{
                    name: detail[name]
                    for name in ("made_by", "shown_outputs", "made_from", "made_from_not_offered", "rendered_as")
                    if name in detail
                },
            }
        else:
            remaining -= size
        bounded[alias] = detail
    return {alias: bounded[alias] for alias in details}


def _with_made_from_not_offered(details, made_from):
    """Say on each detail how many of the results it was made from this turn does not hold.

    ``made_from`` maps an alias to every result its step read. Worked out once the offer is
    complete, so it counts each way a result is left out: the run limit, the alias limit, a
    result that is incomplete or no longer accessible, a hidden turn (from 1.0.250).
    """
    for alias, detail in details.items():
        missing = sum(item not in details for item in made_from.get(alias) or ())
        if missing:
            detail["made_from_not_offered"] = missing
    return details


def offered_result_lineage(selected, runs, *, visible=None):
    """The runs whose results a turn is offered: those it selected, and every run holding a
    result theirs were made from (from 1.0.250).

    A follow-up named one turn and was offered that turn's results alone. When that turn's
    answer was written from records an earlier turn calculated, the records were not offered,
    and an export was written again from the answer's text (run 25: FEMA-02, FDA-10, USFS-08).

    Followed by result, through the bindings of each run's saved plan, to its end: a selected
    run offers all its results, an earlier run only the results that were reached. ``runs`` are
    the runs this turn may read; nothing outside them is followed. ``visible(run)`` says
    whether an earlier run's own turn may be offered; it is asked only about a run the lineage
    reaches. Selected runs keep their places and the nearest earlier runs fill the rest of
    ``MAX_OFFERED_RUNS``.

    Returns ``runs`` (oldest first), ``offered`` ({run id: aliases} for the earlier runs) and
    ``runs_not_offered``, how many reached runs the limit left out.
    """
    selected = list(selected)[-MAX_OFFERED_RUNS:]
    chosen = {run.get("id") for run in selected}
    position = {run.get("id"): index for index, run in enumerate(runs)}
    # An alias is the result's own digest, so it names the same result in every run.
    holders = {}
    for run in [*(run for run in runs if run.get("id") not in chosen), *selected]:
        for step_id, value in _run_tasks(run):
            for reference in value.outputs:
                holders[result_alias(reference)] = (run, step_id)
    level = [alias for alias, (run, _step_id) in holders.items() if run.get("id") in chosen]
    seen, offered, left_out, shown = set(level), {}, set(), {}
    while level:
        reached = list(dict.fromkeys(
            source for alias in level for source in step_made_from(*holders[alias])
            if source in holders and source not in seen
        ))
        seen.update(reached)
        for alias in sorted(reached, key=lambda item: position.get(holders[item][0].get("id"), -1), reverse=True):
            run = holders[alias][0]
            run_id = run.get("id")
            if run_id in chosen:
                continue
            if run_id not in shown:
                shown[run_id] = visible is None or bool(visible(run))
            if not shown[run_id]:
                continue
            if run_id not in offered:
                if len(chosen) + len(offered) >= MAX_OFFERED_RUNS:
                    left_out.add(run_id)
                    continue
                offered[run_id] = set()
            offered[run_id].add(alias)
        level = reached
    return {
        "runs": [run for run in runs if run.get("id") in chosen or run.get("id") in offered],
        "offered": offered, "runs_not_offered": len(left_out),
    }


def _run_tasks(run):
    """A run's saved step results that can be read, as ``(step id, TaskResult)``."""
    tasks = run.get("task_results")
    for step_id, value in (tasks.items() if type(tasks) is dict else ()):
        try:
            yield step_id, TaskResult.from_dict(value)
        except Exception:
            # Refused, with its code, where the run's results are admitted.
            continue


def result_documents_by_digest(runs):
    """The documents every result of these runs was made from, by the result's digest.

    Worked out oldest run first, over every run given (from 0.261.549). A result made from
    an earlier result takes that result's documents, so the earlier run has to be read
    first and has to be among the runs: the caller passes the conversation's runs before
    it narrows them to the ones a turn may read. Before, the runs were read newest first
    and already narrowed, and a follow-up answer was told it had used none of the selected
    sources (36 answers in one test run).
    """
    found = {}
    for run in sorted(
        (item for item in runs or () if type(item) is dict), key=lambda item: str(item.get("created_at") or ""),
    ):
        for step_id, task in _run_tasks(run):
            for reference in task.outputs:
                found[canonical_digest(reference.to_dict())] = _result_source_documents(run, step_id, found)
    return found


def describe_result_aliases(aliases, runs):
    """What each already admitted result is and the documents it was made from.

    A first plan is given both by ``discover_result_aliases``. They are never saved with the
    turn, so a plan that was edited, or revised after a failed attempt, was planned with the
    aliases alone (found in the 0.261.552 test run). A rule that asks what produced an input
    then found nothing: a revision that read the same earlier comments result as the plan
    before it was refused twice with ``producer_not_found``. And the plan's source coverage
    counted no document behind any earlier result, so a reply listed the file its two
    exports were made from as not used. From 0.261.553 they are worked out again from the
    conversation's runs, for the aliases the turn already holds: nothing new is admitted.
    """
    by_id = {run.get("id"): run for run in runs or () if type(run) is dict}
    digests = result_documents_by_digest(list(by_id.values()))
    shown_in = shown_answer_inputs(list(by_id.values()))
    details, documents, sources = {}, {}, {}
    for alias, reference in (aliases or {}).items():
        try:
            run = by_id.get(reference.producer.run_id)
            if run is None:
                continue
            made_from = _result_source_documents(run, reference.producer.step_id, digests)
            details[alias] = _result_detail(run, reference, made_from, shown_in)
            documents[alias] = made_from
            sources[alias] = step_made_from(run, reference.producer.step_id)
        except Exception:
            # One result that cannot be described is left as it was before: an alias alone.
            continue
    return {
        "details": _bounded_result_details(_with_made_from_not_offered(details, sources)),
        "documents": documents,
    }


def discover_result_aliases(runs, results, *, documents_by_result=None, offered=None):
    """Return admitted refs, what each one is, the documents each was made from, and a
    count of inaccessible results.

    ``documents_by_result`` is ``result_documents_by_digest`` of the conversation's runs,
    when the caller has more of them than it offers here.

    ``offered`` is ``offered_result_lineage``'s: a run it names offers only those aliases, and
    is read after the others, so the alias limit never takes a place from a selected run.
    """
    if type(runs) is not list or len(runs) > MAX_OFFERED_RUNS:
        raise ResultContractError("result_reference_untrusted")
    offered = offered or {}
    aliases, unavailable_count = {}, 0
    details, documents, sources, position = {}, {}, {}, {}
    documents_by_result = {
        **result_documents_by_digest(runs),
        **(documents_by_result if type(documents_by_result) is dict else {}),
    }
    shown_in = shown_answer_inputs(runs)

    def found():
        # Oldest run first, whatever order they were read in: the newest is described first.
        order = sorted(aliases, key=position.get) if offered else list(aliases)
        _with_made_from_not_offered(details, sources)
        return {
            "aliases": {alias: aliases[alias] for alias in order}, "unavailable_count": unavailable_count,
            "details": _bounded_result_details({alias: details[alias] for alias in order}),
            "documents": {alias: documents[alias] for alias in order},
        }

    for index, run in sorted(
        enumerate(runs), key=lambda item: type(item[1]) is dict and item[1].get("id") in offered,
    ):
        if (
            type(run) is not dict or run.get("user_id") != results.access.user_id
            or run.get("conversation_id") != results.access.conversation_id
        ):
            raise ResultContractError("result_reference_untrusted")
        if (
            (run.get("plan") or {}).get("planner_contract_version") != 2
            or run.get("checkpoints_deleted")
        ):
            continue
        steps = (run.get("plan") or {}).get("steps")
        if (run.get("plan") or {}).get("workflow_run_waits"):
            # The same rule for a plan that waited for a saved workflow's run (from 1.0.331).
            continue
        if any(
            type(step) is dict and step.get("capability_id") in ANSWER_ONLY_CAPABILITIES
            for step in (steps if type(steps) is list else ())
        ):
            # A run that read a stored workflow result offers no result to a later plan, even one
            # its read left no result for: its answer is masked with that workflow result, and an
            # alias would carry text computed from it past that masking. What was said in a case
            # isn't kept for later plans either: they search again, under the checks of then.
            continue
        tasks = run.get("task_results") or {}
        if type(tasks) is not dict:
            raise ResultContractError("result_reference_untrusted")
        parsed = []
        for step_id, value in tasks.items():
            task = TaskResult.from_dict(value)
            if task.producer.step_id != step_id:
                raise ResultContractError("result_producer_mismatch")
            parsed.append(task)
        if any(task.producer.capability_id in ANSWER_ONLY_CAPABILITIES for task in parsed):
            continue
        for task in parsed:
            if task.producer.capability_id in (
                CAPABILITY_WORKFLOW_PROPOSE, CAPABILITY_WORKFLOW_RUN, CAPABILITY_WORKFLOW_HANDOFF,
            ):
                # A workflow proposal or hand-off is reviewed on its own card, and a started
                # workflow is followed through its run link; a later plan never reads any of them.
                continue
            for reference in task.outputs:
                alias = result_alias(reference)
                if alias not in offered.get(run.get("id"), (alias,)):
                    continue
                made_from = _result_source_documents(run, task.producer.step_id, documents_by_result)
                if reference.completeness.status != "complete" and not narrative_result_ready(reference):
                    continue
                try:
                    results.open_result(
                        reference, require_current_sources=True, allow_partial=narrative_result_ready(reference),
                    ).recheck()
                except (PermissionError, DocumentHeldError):
                    unavailable_count += 1
                    continue
                aliases[alias] = reference
                position[alias] = index
                sources[alias] = step_made_from(run, task.producer.step_id)
                details[alias] = _result_detail(run, reference, made_from, shown_in)
                documents[alias] = made_from
                if len(aliases) == MAX_RESULT_ALIASES:
                    return found()
    return found()


def selected_conversation_results(runs, aliases, results, messages):
    """Associate a selected answer with its run's admitted final result.

    The message is associated when its text, after masking/revisions by the history
    owner, equals the reply the run saved (``run["message"]``, its notes included;
    from 1.0.200). A retained original must never replace a subsequently edited or
    masked answer: such a message no longer equals the saved reply.
    """
    selected = {message["id"]: message for message in messages if message["role"] == "assistant"}
    references = {reference: alias for alias, reference in aliases.items()}
    associated = []
    for run in runs:
        message = selected.get(run.get("assistant_message_id"))
        if message is None or run.get("status") != "completed" or not run.get("final_response"):
            continue
        if not answer_as_saved(run, message):
            continue
        reference = ResultRef.from_dict(run["final_response"])
        alias = references.get(reference)
        if alias is None or reference.kind not in ("text-v1", "markdown-v1"):
            continue
        reader = results.open_result(
            reference, require_current_sources=True, allow_partial=narrative_result_ready(reference),
        )
        reader.recheck()
        associated.append({"message_id": message["id"], "alias": alias})
    return associated


class OrchestrationServices:
    """Actor/conversation-scoped result and file services over existing containers."""

    def __init__(
        self, *, user_id, conversation_id, result_store, run_container,
        read_conversation, read_run, source_resolver, source_metadata_reader,
        transport, authorize_execution, max_output_bytes,
        external_source_catalog=None, external_source_authorizer=None,
        external_source_admission=None, external_source_preflight=None, native_bridge_for_step=None,
        capture_external_source_configuration=None, image_asset_reader=None, document_bytes_reader=None,
        document_transform_source_reader=None, document_transform_source_resolver=None,
        document_transform_candidate_reader=None,
        selected_source_context_reader=None,
    ):
        if external_source_preflight is not None and not callable(external_source_preflight):
            raise ResultContractError("result_external_reader_required")
        if external_source_admission is not None and (
            not callable(external_source_admission) or not callable(external_source_authorizer)
        ):
            raise ResultContractError("result_external_reader_required")
        if native_bridge_for_step is not None and not callable(native_bridge_for_step):
            raise ResultContractError("result_native_reader_required")
        if capture_external_source_configuration is not None and (
            not callable(capture_external_source_configuration)
            or not callable(external_source_admission) or not callable(external_source_authorizer)
        ):
            raise ResultContractError("result_external_reader_required")
        self.external_source_admission = external_source_admission
        self.external_source_preflight = external_source_preflight
        self.native_bridge_for_step = native_bridge_for_step
        self.capture_external_source_configuration = capture_external_source_configuration
        transform_bindings = (
            document_transform_source_reader, document_transform_source_resolver,
        )
        if any(callback is not None for callback in transform_bindings) and not all(
            callable(callback) for callback in transform_bindings
        ):
            raise ResultContractError("result_native_reader_required")
        if document_transform_candidate_reader is not None and not callable(document_transform_candidate_reader):
            raise ResultContractError("result_native_reader_required")
        self.document_transform_source_reader = document_transform_source_reader
        self.document_transform_source_resolver = document_transform_source_resolver
        self.document_transform_candidate_reader = document_transform_candidate_reader
        if selected_source_context_reader is not None and not callable(selected_source_context_reader):
            raise ResultContractError("result_native_reader_required")
        self.selected_source_context_reader = selected_source_context_reader
        external = {}
        if external_source_catalog is not None or external_source_authorizer is not None:
            external = {
                "external_source_catalog": external_source_catalog,
                "external_source_authorizer": external_source_authorizer,
            }
        access = OrchestrationResultAccess(
            user_id=user_id, conversation_id=conversation_id,
            read_conversation=read_conversation, read_run=read_run,
            source_resolver=source_resolver, source_metadata_reader=source_metadata_reader,
            **external,
        )
        self.results = OrchestrationResults(result_store, access)
        self.outputs = OrchestrationOutputStore(
            run_container, user_id=user_id, conversation_id=conversation_id,
            read_conversation=read_conversation,
        )
        self.rendering = OrchestrationRenderingService(
            self.outputs, self.results, transport,
            authorize_execution=authorize_execution, max_output_bytes=max_output_bytes,
            image_asset_reader=image_asset_reader, document_bytes_reader=document_bytes_reader,
            document_transform_source_reader=document_transform_source_reader,
        )

    @property
    def user_id(self):
        return self.results.access.user_id

    @property
    def conversation_id(self):
        return self.results.access.conversation_id

    def export_catalog(self):
        return get_generated_file_export_catalog()

    def capability_request_bindings(self):
        """Expose initialized runtime dependencies only to server-side discovery."""
        bindings = {
            "native_bridge_for_step": self.native_bridge_for_step,
            "rendering_service": self.rendering,
        }
        if callable(self.document_transform_source_reader) and callable(self.document_transform_source_resolver):
            bindings.update(
                document_transform_source_reader=self.document_transform_source_reader,
                document_transform_source_resolver=self.document_transform_source_resolver,
            )
        external = {
            "external_source_preflight": self.external_source_preflight,
            "external_source_admission": self.external_source_admission,
            "external_source_authorizer": self.results.access.external_source_authorizer,
            "capture_external_source_configuration": self.capture_external_source_configuration,
        }
        if all(callable(callback) for callback in external.values()):
            bindings.update(external)
        return bindings

    def bind_context(
        self, context, record, *, checkpoint_factory, guard_token, execution_check,
    ):
        """Share the real owning attempt's store and guard with every producer."""
        if (
            getattr(context, "plan_contract_version", None) != 2
            or (record.get("plan") or {}).get("planner_contract_version") != 2
            or context.user_id != self.user_id or record.get("user_id") != self.user_id
            or context.conversation_id != self.conversation_id
            or record.get("conversation_id") != self.conversation_id
            or context.run_id != record.get("id")
            or context.attempt_index != record.get("attempt_index", 1)
            or not callable(checkpoint_factory) or not callable(execution_check)
            or type(guard_token) is not str or not guard_token
        ):
            raise ResultContractError("result_producer_mismatch")
        steps = {
            step["step_id"]: deepcopy(step) for step in record["plan"]["steps"]
            if step.get("enabled", True)
        }
        checkpoints = {}

        def checked_checkpoint(step_id):
            if step_id not in steps:
                raise ResultContractError("result_producer_mismatch")
            if execution_check() is False:
                raise ResultContractError("result_guard_required")
            producer = context.result_producer(steps[step_id])
            self.results.access.authorize_producer(producer, for_write=True)
            if step_id not in checkpoints:
                checkpoints[step_id] = checkpoint_factory(step_id)
            checkpoint = checkpoints[step_id]
            if (
                not isinstance(checkpoint, AnalysisWorkUnitCheckpoints)
                or checkpoint.store is not self.results.store
                or checkpoint.token != guard_token
                or checkpoint.binding != _orchestration_identity(
                    self.user_id, self.conversation_id, context.run_id, step_id,
                )
            ):
                raise ResultContractError("result_guard_required")
            return checkpoint

        aliases = admitted_result_aliases(record, self.results)
        context.result_service = self.results
        context.result_aliases = aliases
        context.external_source_admission = self.external_source_admission
        context.external_source_preflight = self.external_source_preflight
        context.native_bridge_for_step = self.native_bridge_for_step
        context.document_transform_source_reader = self.document_transform_source_reader
        context.document_transform_source_resolver = self.document_transform_source_resolver
        context.capture_external_source_configuration = self.capture_external_source_configuration
        context._result_guard_token_for_step = lambda step_id: checked_checkpoint(step_id).token
        context.analysis_checkpoint_factory = checked_checkpoint
        context.export_catalog = self.export_catalog()
        context.composition_profiles = composition_profiles()
        context.composition_profile_validator = validate_composition_profile
        # Prepared Word and PDF content is held to its file's rules before it is kept (from 1.0.9).
        context.prepared_file_check = check_prepared_file_content
        context.execution_deadline_at = record.get("execution_deadline_at")
        context.planning_source_revisions = deepcopy(
            (record.get("seeds") or {}).get("planning_source_revisions") or {},
        )
        context.credential_wait_seconds = record.get("credential_wait_seconds", 0)
        context.rendering_service = self.rendering
        # Each attempt is approved separately and owns its files, so a retry renders a new
        # output rather than presenting the superseded attempt's work identity.
        context.approved_work_id = record["id"]
        return context

    def rendering_for_context(self, context, *, settings, user_id):
        """Adapter callback; do not let an incidental context select another actor."""
        del settings
        if (
            user_id != self.user_id or context.user_id != self.user_id
            or context.conversation_id != self.conversation_id
            or context.result_service is not self.results
        ):
            raise OutputError("output_binding_invalid")
        return self.rendering
