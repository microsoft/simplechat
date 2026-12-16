# functions_generated_artifact_sources.py
"""Shared source dispatch for generated files, independent of their renderer."""

from copy import deepcopy
import uuid

from functions_analysis_access import AnalysisResultUnavailable
from functions_orchestration_artifacts import (
    ORCHESTRATION_ARTIFACT_KEY_PREFIX,
    ORCHESTRATION_ARTIFACT_KIND,
    authorize_orchestration_output_artifact,
    is_orchestration_artifact_source,
    load_orchestration_artifact_binding,
    validate_orchestration_artifact_binding,
)


def has_generated_artifact_source(metadata):
    return (
        "generated_artifact_source" in metadata
        or "generated_artifact_origin" in metadata
        or bool(metadata.get("generated_artifact_source_required"))
        or str(metadata.get("generated_artifact_idempotency_key") or "").startswith((
            "generated-export:v1:", ORCHESTRATION_ARTIFACT_KEY_PREFIX,
        ))
    )


def generated_chat_artifact_address(owner_id, conversation_id, file_name, idempotency_key, blob_container):
    suffix = uuid.uuid5(
        uuid.NAMESPACE_URL, f"simplechat-generated-artifact:{conversation_id}:{idempotency_key}",
    ).hex if idempotency_key else uuid.uuid4().hex
    message_id = f"{conversation_id}_generated_file_{suffix}"
    return {
        "conversation_id": conversation_id, "artifact_message_id": message_id,
        "file_name": file_name, "blob_container": blob_container,
        "blob_path": f"{owner_id}/{conversation_id}/generated/{message_id}/{file_name}",
    }


def generated_artifact_source_metadata(source):
    if is_orchestration_artifact_source(source):
        binding = validate_orchestration_artifact_binding(source)
        return {
            "generated_artifact_source_required": True, "generated_artifact_source": binding,
            "generated_artifact_origin": ORCHESTRATION_ARTIFACT_KIND,
        }
    # Workflow stores are loaded only for an explicit workflow-source adapter.
    from functions_workflow_artifacts import validate_workflow_artifact_binding

    binding = validate_workflow_artifact_binding(source)
    return {"generated_artifact_source_required": True, "generated_artifact_source": deepcopy(binding)}


def authorize_generated_artifact_preparation(user_id, metadata):
    if metadata.get("analysis_result_required") or metadata.get("analysis_producer"):
        raise AnalysisResultUnavailable("generated_artifact_source_conflict")
    if is_orchestration_artifact_source(metadata.get("generated_artifact_source")):
        if metadata.get("generated_artifact_source_required") is not True:
            raise AnalysisResultUnavailable("generated_artifact_source_unbound")
        return load_orchestration_artifact_binding(
            user_id, metadata["generated_artifact_source"], require_ready=False, for_publication=True,
        )
    # The legacy workflow owner remains deferred until its source kind is selected.
    from functions_workflow_artifacts import load_workflow_artifact_binding

    return load_workflow_artifact_binding(
        user_id, metadata.get("generated_artifact_source"), require_ready=False, for_publication=True,
    )


def authorize_generated_artifact_source(user_id, artifact, *, for_publication=False, native_authorizer=None):
    metadata = artifact.get("metadata") or {}
    if has_generated_artifact_source(metadata):
        if metadata.get("analysis_result_required") or metadata.get("analysis_producer"):
            raise AnalysisResultUnavailable("generated_artifact_source_conflict")
        if metadata.get("generated_artifact_source_required") is not True:
            raise AnalysisResultUnavailable("generated_artifact_source_unbound")
        origin = metadata.get("generated_artifact_origin")
        binding = metadata.get("generated_artifact_source")
        if origin is not None and (
            not isinstance(binding, dict) or origin != binding.get("kind")
        ):
            raise AnalysisResultUnavailable("generated_artifact_source_conflict")
        if is_orchestration_artifact_source(metadata.get("generated_artifact_source")):
            return authorize_orchestration_output_artifact(user_id, artifact, for_publication=for_publication)
        # Workflow authorization is unchanged and rejects unknown source kinds.
        from functions_workflow_artifacts import authorize_workflow_saved_output_artifact

        return authorize_workflow_saved_output_artifact(user_id, artifact, for_publication=for_publication)
    if native_authorizer is None:
        # Native sources retain their existing authorization and eligibility contract.
        from functions_saved_analysis import authorize_analysis_artifact

        native_authorizer = authorize_analysis_artifact
    return native_authorizer(user_id, artifact, **({"for_publication": True} if for_publication else {}))


