# functions_generated_artifact_sources.py
"""Shared source dispatch for generated files, independent of their renderer.

The orchestration, workflow and saved analysis owners it dispatches to are reached through
platform hooks registered at startup, so this module imports none of them.
"""

from copy import deepcopy

from functions_analysis_access import AnalysisResultUnavailable
from functions_orchestration_artifact_binding import (
    ORCHESTRATION_ARTIFACT_KEY_PREFIX,
    ORCHESTRATION_ARTIFACT_KIND,
    is_orchestration_artifact_source,
    validate_orchestration_artifact_binding,
)
from platform_hooks import platform_hook


def has_generated_artifact_source(metadata):
    return (
        "generated_artifact_source" in metadata
        or "generated_artifact_origin" in metadata
        or bool(metadata.get("generated_artifact_source_required"))
        or str(metadata.get("generated_artifact_idempotency_key") or "").startswith((
            "generated-export:v1:", ORCHESTRATION_ARTIFACT_KEY_PREFIX,
        ))
    )


def generated_artifact_source_metadata(source):
    if is_orchestration_artifact_source(source):
        binding = validate_orchestration_artifact_binding(source)
        return {
            "generated_artifact_source_required": True, "generated_artifact_source": binding,
            "generated_artifact_origin": ORCHESTRATION_ARTIFACT_KIND,
        }
    binding = platform_hook("validate_workflow_artifact_binding")(source)
    return {"generated_artifact_source_required": True, "generated_artifact_source": deepcopy(binding)}


def authorize_generated_artifact_preparation(user_id, metadata):
    if metadata.get("analysis_result_required") or metadata.get("analysis_producer"):
        raise AnalysisResultUnavailable("generated_artifact_source_conflict")
    if is_orchestration_artifact_source(metadata.get("generated_artifact_source")):
        if metadata.get("generated_artifact_source_required") is not True:
            raise AnalysisResultUnavailable("generated_artifact_source_unbound")
        return platform_hook("load_orchestration_artifact_binding")(
            user_id, metadata["generated_artifact_source"], require_ready=False, for_publication=True,
        )
    return platform_hook("load_workflow_artifact_binding")(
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
            return platform_hook("authorize_orchestration_output_artifact")(
                user_id, artifact, for_publication=for_publication,
            )
        # Workflow authorization is unchanged and rejects unknown source kinds.
        return platform_hook("authorize_workflow_saved_output_artifact")(
            user_id, artifact, for_publication=for_publication,
        )
    if native_authorizer is None:
        # Native sources retain their existing authorization and eligibility contract.
        native_authorizer = platform_hook("authorize_analysis_artifact")
    return native_authorizer(user_id, artifact, **({"for_publication": True} if for_publication else {}))


