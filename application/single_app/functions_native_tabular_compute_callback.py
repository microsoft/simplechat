# functions_native_tabular_compute_callback.py
"""
Build the callback that runs a native tabular computation.

The callback reads and writes through the tabular export engine and opens its result with the
native analysis results reader. Both of those import ``functions_native_tabular_compute``, the
import-safe contract this callback was built from, so the builder sits above all three.
"""

from copy import deepcopy

from azure.cosmos.exceptions import CosmosResourceNotFoundError

from functions_analysis_access import AnalysisResultUnavailable, analysis_source_snapshot
from functions_native_tabular_compute import (
    NATIVE_TABULAR_COMPUTE_VERSION,
    NATIVE_TABULAR_DATA_ONLY,
    NativeTabularComputeError,
    _compute_request,
    _pin_native_source,
    native_compute_digest,
    native_compute_handle,
    native_compute_job_id,
    normalize_native_compute_producer,
)


def _prepare_native_source(engine, source, request, user_id):
    """``_pin_native_source``, with an expression that names no column reported as such.

    The query engine raises a ``NameError`` for a name in the expression that is not a column
    of the table. It reached the step as an unexpected error, and the same plan was run
    again and failed the same way (0.261.552 test run, two attempts of one turn). It is a
    fault of the request, so it is given its own code (from 0.261.553).
    """
    try:
        return _pin_native_source(engine, source, request, user_id)
    except NameError as exc:
        raise NativeTabularComputeError("native_compute_query_name_unknown") from exc


def build_native_tabular_compute_callback(
    *, user_id, conversation_id, producer, source_manifest, gpt_model, settings,
    model_context=None, cancel_requested=None,
):
    """Bind a production callback to one authorized producer, not browser identity.

    The returned callback handles both planner foreground and durable contracts.
    It returns ``status``, ``handle`` and an optional complete ``reader``. The
    callback itself and its reader are runtime-only; persist only the handle.
    """
    producer = normalize_native_compute_producer(producer)
    if producer["user_id"] != user_id or producer["conversation_id"] != conversation_id:
        raise AnalysisResultUnavailable("native_compute_owner_unavailable")
    if cancel_requested is not None and not callable(cancel_requested):
        raise TypeError("The native cancellation callback must be callable.")
    if (
        not isinstance(source_manifest, list) or len(source_manifest) != 1
        or not isinstance(source_manifest[0], dict)
        or source_manifest[0].get("source_kind") != "tabular"
    ):
        raise NativeTabularComputeError("native_compute_multi_source_unsupported")
    source = deepcopy(source_manifest[0])
    sources = analysis_source_snapshot([source])
    settings = dict(settings or {})
    model_context = deepcopy(model_context)

    def execute(*, plan, user_question, file_contexts=None, **execution_context):
        del execution_context
        if cancel_requested is not None and cancel_requested():
            return {"status": "cancelled", "handle": None, "reader": None, "readers": {}}
        request = _compute_request(plan, user_question)
        coverage = plan.get("source_coverage")
        if (
            plan.get("source_count") != 1 or not isinstance(coverage, list) or len(coverage) != 1
            or not isinstance(coverage[0], dict)
            or coverage[0].get("file_name") != source.get("file_name")
            or coverage[0].get("document_id") not in (None, "", source["document_id"])
            or (
                coverage[0].get("source_version") not in (None, "")
                and str(coverage[0]["source_version"]) != str(source.get("source_version"))
            )
            or (file_contexts is not None and (
                not isinstance(file_contexts, list) or len(file_contexts) != 1
                or not isinstance(file_contexts[0], dict)
                or file_contexts[0].get("file_name") != source.get("file_name")
                or file_contexts[0].get("document_id") not in (None, "", source["document_id"])
            ))
        ):
            raise NativeTabularComputeError("native_compute_source_selection_changed")
        context = {
            "version": NATIVE_TABULAR_COMPUTE_VERSION, "producer": producer,
            "sources": sources, "operation": request["operation"],
            "request_fingerprint": native_compute_digest({"request": request, "sources": sources}),
        }
        # Runtime storage/model ownership belongs to the initialized native
        # engine, not this import-safe contract module or a Flask route.
        from functions_native_analysis_results import open_native_tabular_result
        import functions_tabular_generated_exports as engine

        identity = {
            "id": native_compute_job_id(producer), "user_id": user_id,
            "conversation_id": conversation_id, "execution_policy": NATIVE_TABULAR_DATA_ONLY,
            "compute_context": context, "status": "queued",
        }
        engine._authorize_tabular_export_run_execution(identity)
        try:
            existing = engine._read_run(user_id, identity["id"])
        except CosmosResourceNotFoundError:
            existing = None
        if existing is not None:
            if (
                existing.get("execution_policy") != NATIVE_TABULAR_DATA_ONLY
                or existing.get("compute_context") != context
            ):
                raise NativeTabularComputeError("native_compute_request_changed")
            engine._revalidate_tabular_source_version_for_publication(existing)
            return open_native_tabular_result(
                user_id=user_id, conversation_id=conversation_id,
                handle=native_compute_handle(existing), producer=producer, require_current_sources=True,
            )

        candidate, descriptor = _prepare_native_source(engine, source, request, user_id)
        engine._authorize_tabular_export_run_execution({**identity, "source_descriptor": descriptor})
        if cancel_requested is not None and cancel_requested():
            return {"status": "cancelled", "handle": None, "reader": None, "readers": {}}
        run = engine.queue_tabular_generated_output_run(
            user_id=user_id, conversation_id=conversation_id, user_question=user_question,
            source_candidate=candidate, output_format="json", row_batches=None, gpt_model=gpt_model,
            settings=settings, model_context=model_context, source_descriptor=descriptor,
            passthrough_input_rows=request["operation"] == "query",
            task_type=request["task_type"],
            analysis_objective=user_question if request["task_type"] in {"combined", "hierarchical_analysis"} else None,
            planner_metadata=plan, execution_policy=NATIVE_TABULAR_DATA_ONLY,
            compute_context=context, submit=False,
        )
        foreground = (
            plan.get("execution_contract") == "foreground_aggregate"
            and not engine.should_queue_tabular_generated_output_background(
                run["row_count"], run["batch_count"], settings,
            )
        )
        if foreground:
            engine.process_tabular_generated_output_run(run["id"], user_id)
        else:
            engine.submit_tabular_generated_output_run(run["id"], user_id)
        return open_native_tabular_result(
            user_id=user_id, conversation_id=conversation_id,
            handle=native_compute_handle(run), producer=producer, require_current_sources=True,
        )

    return execute
