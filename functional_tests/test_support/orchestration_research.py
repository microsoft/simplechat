# orchestration_research.py
"""
Offline source loading and synthetic inputs for research-planner evaluation.

Version: 1.0.181
Implemented in: 0.261.099
Single orchestration contract updated in: 0.261.139
Workflow run wait rules seeded in: 0.261.309
Harness-boundary AST dependencies aligned in: 0.261.445
Planner refusal-site helper seeded in: 0.261.495
Section-built planner prompt and source matches seeded in: 0.261.497
Accepted-plan record seeded (as disabled telemetry) in: 1.0.19
Approval modes and states seeded from the approval module in: 1.0.50
Provider wait around the planner's call seeded (as a single call) in: 1.0.89
Native evidence output constants seeded in: 1.0.180
Failure vocabulary module seeded for the schema in: 1.0.181
Earlier-output notes seeded for the planner in: 1.0.262
Planner base error seeded from the planner client module in: 1.0.307
Workflow limit finding seeded for the planner in: 1.0.377

Only production definitions are executed, never their application imports. In particular,
config.py, the source-review browser stack, and Azure clients must not be imported here.
This is an evaluation seam, not a second implementation of planning or authorization.
"""

import ast
import copy
import functools
import hashlib
import json
import logging
import math
import os
import re
import sys
import types
import unicodedata
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, Iterable, List, Mapping, Optional
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from jsonschema import Draft202012Validator

from test_support.documents_ready import documents_ready_settings


REPO_ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = REPO_ROOT / "application" / "single_app"
CASE_FILE = Path(__file__).with_name("orchestration_research_cases.json")
PLANNER_FILE = "functions_orchestration_planner.py"
REGISTRY_FILE = "functions_orchestration_registry.py"
RESULT_CONTRACTS_FILE = "functions_orchestration_result_contracts.py"
OFFLINE_CAPABILITY_IDS = {
    "document_search", "document_analyze", "document_compare", "web_search",
    "url_fetch", "deep_research", "action_invoke", "agent_invoke", "compose",
}


class _OfflineDraftValidator:
    """Offline JSON Schema validation for the synthetic planner cases."""

    def __init__(self, schema):
        self._validator = Draft202012Validator(schema if isinstance(schema, dict) else {})

    def is_valid(self, value):
        return self._validator.is_valid(value)

    def iter_errors(self, value):
        return self._validator.iter_errors(value)


def _deliverable_availability(
    settings, *, capabilities, unavailable=None, export_catalog=None, actions=None, workflow_create_finding=None,
):
    available = {capability["id"] for capability in capabilities or ()}
    return {
        "answer": {"status": "available"} if "compose" in available else {
            "status": "unavailable", "reason": "capability_not_enabled_for_orchestration",
        },
        "files": {},
        "images": {},
        "charts": {},
        "diagrams": {},
        "facts": [],
        "recipes": [],
    }


def _compile_deliverables(
    deliverables, steps, *, final_response=None, availability=None, image_selected=False,
):
    values = [copy.deepcopy(item) for item in deliverables or [] if isinstance(item, dict)]
    if not values and final_response:
        values = [{
            "id": "answer", "kind": "answer", "requested": "explicit",
            "description": "The answer", "status": "planned", "implicit": True,
        }]
    return values


def _offline_registry_capabilities(registry, candidate_ids=None):
    selected = set(candidate_ids) if candidate_ids is not None else OFFLINE_CAPABILITY_IDS
    return [
        registry["_resolve_descriptor"](descriptor)
        for descriptor in registry["CAPABILITY_REGISTRY"]
        if selected is None or descriptor["id"] in selected
    ]


class OfflineAPIError(RuntimeError):
    """SDK-shaped error seam; importing the real SDK is unnecessary offline."""


class OfflineBadRequestError(OfflineAPIError):
    def __init__(self, message, *, body=None):
        super().__init__(message)
        self.body = body or {}
        self.status_code = 400


class OfflineAzureError(RuntimeError):
    pass


def _assignment(tree, name):
    return next(
        node for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
    )


def _person_field_definitions():
    return _definitions("functions_orchestration_person_fields.py", seed={
        "unicodedata": unicodedata, "datetime": datetime,
        "ZoneInfo": ZoneInfo, "ZoneInfoNotFoundError": ZoneInfoNotFoundError,
    })


def _capability_allowlist_definitions():
    """The workflow capability ids, settings keys and allowlist, below the registry (from 1.0.295)."""
    return _definitions("functions_orchestration_capability_allowlist.py")


def _workflow_availability_definitions():
    """The workflow availability checks, with the names they import from the allowlist module."""
    allowlist = _capability_allowlist_definitions()
    return _definitions("functions_orchestration_workflow_availability.py", seed={
        **allowlist,
        "WORKFLOW_HANDOFF_CAPABILITY_ID": allowlist["CAPABILITY_WORKFLOW_HANDOFF"],
        "WORKFLOW_PROPOSE_CAPABILITY_ID": allowlist["CAPABILITY_WORKFLOW_PROPOSE"],
        "WORKFLOW_RESULTS_CAPABILITY_ID": allowlist["CAPABILITY_WORKFLOW_RESULTS"],
        "WORKFLOW_RUN_CAPABILITY_ID": allowlist["CAPABILITY_WORKFLOW_RUN"],
    })


@functools.lru_cache(maxsize=None)
def _workflow_step_preparer_definitions():
    """The plan validator's workflow step preparers object and its builder, loaded real.

    Loaded once, so the planner's builder and the schema's type check share one class.
    """
    preparers = _definitions("functions_orchestration_step_preparers.py", seed={"Callable": Callable})
    builder = _definitions("functions_orchestration_workflow_step_preparers.py", seed={
        "WorkflowStepPreparers": preparers["WorkflowStepPreparers"],
    })
    return {
        "require_workflow_step_preparers": preparers["require_workflow_step_preparers"],
        "build_workflow_step_preparers": builder["build_workflow_step_preparers"],
    }


def _definitions(filename, seed=None, names=None):
    """Load real functions/constants with only explicitly supplied, offline dependencies."""
    if filename == REGISTRY_FILE:
        # The registry's table reads constants from the pure result-contract and merge modules.
        contracts = _definitions(
            RESULT_CONTRACTS_FILE, names={"IMAGE_ASSET_KIND", "RESULT_KINDS"},
        )
        merge = _definitions("functions_tabular_merge.py", names={"TABULAR_COLUMN_MAPPING_PROFILE"})
        web_iq = _definitions("functions_web_iq.py", seed=_definitions("functions_web_iq_policy.py"))
        seed = {
            "IMAGE_ASSET_KIND": contracts["IMAGE_ASSET_KIND"], "RESULT_KINDS": contracts["RESULT_KINDS"],
            "TABULAR_COLUMN_MAPPING_PROFILE": merge["TABULAR_COLUMN_MAPPING_PROFILE"],
            "deepcopy": copy.deepcopy, **web_iq,
            # The workflow capability ids and the allowlist sit below the registry (from 1.0.295).
            **_capability_allowlist_definitions(),
            # Document search follows the real readiness answer, a pure function of the settings.
            **_definitions(
                "functions_document_readiness.py",
                seed={"functools": functools, "Mapping": Mapping},
            ),
            **(seed or {}),
        }
    elif filename == "functions_orchestration_schema.py":
        contracts = _definitions(RESULT_CONTRACTS_FILE)
        storage = _definitions(
            "blob_container_readiness.py",
            names={"STORAGE_FAILURE_CODE", "STORAGE_FAILURE_MESSAGE"},
        )
        web_iq = _definitions("functions_web_iq.py", seed=_definitions("functions_web_iq_policy.py"))
        analysis = _definitions(
            "functions_document_analysis_results.py",
            seed=_definitions(
                "functions_tabular_transformations.py",
                names={"normalize_tabular_transformation_spec"},
            ),
        )
        # Every plan validation asks the real, import-light wait rules whether a workflow run waits.
        availability = _workflow_availability_definitions()
        run_wait = _definitions(
            "functions_orchestration_workflow_run_wait.py", seed={
                "datetime": datetime, "timedelta": timedelta,
                "workflow_results_configured": availability["workflow_results_configured"],
                "workflow_runs_configured": availability["workflow_runs_configured"],
            },
        )
        # The failure vocabulary is its own module (from 1.0.181); the schema binds its names
        # from it. Loaded from source with the storage code it reads, like the schema itself.
        failures = _definitions("functions_orchestration_failures.py", seed=storage)
        failures_module = types.ModuleType("functions_orchestration_failures")
        failures_module.__dict__.update(failures)
        seed = {
            **contracts, **storage, **web_iq, **analysis, **failures,
            "orchestration_failures": failures_module,
            # The saved workflow catalog lookup is its own module (from 1.0.306).
            **_definitions("functions_orchestration_workflow_run_catalog.py"),
            # The plan's check states which selected sources a plan does not read. Pure
            # functions of the standard library, so the real ones are loaded.
            **{
                name: value for name, value in _definitions("functions_orchestration_source_names.py").items()
                if name in ("source_coverage", "source_coverage_review")
            },
            # The approval modes and states are constants of the approval module (from 1.0.50).
            **_definitions(
                "functions_orchestration_approval.py",
                names={
                    "APPROVAL_MODE_AUTO", "APPROVAL_MODE_MANUAL", "APPROVAL_MODE_TIMED", "APPROVAL_MODES",
                    "APPROVAL_STATE_APPROVED", "APPROVAL_STATE_PENDING",
                },
            ),
            # The native evidence output's name, kind and columns are constants (from 1.0.180).
            **_definitions(
                "functions_native_audit.py",
                names={"NATIVE_EVIDENCE_COLUMNS", "NATIVE_EVIDENCE_KIND", "NATIVE_EVIDENCE_OUTPUT"},
            ),
            # The question shapes the page collects, and the typed question reasons (from 1.0.224).
            # Both are pure, so the real ones are loaded.
            **_definitions("elicitation_shapes.py"),
            **_definitions(
                "functions_orchestration_source_context.py",
                seed=_definitions("elicitation_choices.py"), names={"CLARIFICATION_REASONS"},
            ),
            # Where each field only a person gives comes from (from 1.0.268). Pure, so loaded real.
            **_person_field_definitions(),
            "compute_workflow_run_waits": run_wait["compute_workflow_run_waits"],
            # The validator requires the workflow step preparers its caller passes (from 1.0.295).
            "require_workflow_step_preparers": _workflow_step_preparer_definitions()[
                "require_workflow_step_preparers"],
            "stored_workflow_run_waits": run_wait["stored_workflow_run_waits"],
            "Draft202012Validator": _OfflineDraftValidator,
            "SchemaError": ValueError,
            "ServiceRequestError": RuntimeError,
            "APIConnectionError": RuntimeError,
            "APITimeoutError": RuntimeError,
            "AgentDelegationTimeout": RuntimeError,
            "ModelCatalogError": RuntimeError,
            "DeliverableError": type("DeliverableError", (ValueError,), {"code": "deliverables_invalid"}),
            "compile_deliverables": _compile_deliverables,
            **(seed or {}),
        }
    elif filename == PLANNER_FILE:
        seed = {
            # The planner's base error moved below the planner and its model resolver (from 1.0.307).
            **_definitions("functions_orchestration_planner_client.py", names={"PlannerError"}),
            "build_deliverable_availability": _deliverable_availability,
            # The per-user workflow limit the planner states to its reply's checks (from 1.0.377).
            **{
                name: _workflow_availability_definitions()[name]
                for name in ("WORKFLOW_REASON_QUOTA_REACHED", "workflow_create_finding")
            },
            "TASKS": {},
            "ROUTING_INSTRUCTIONS": "",
            "assign_step_models": lambda *_args, **_kwargs: None,
            "authorized_routing_candidates": lambda *_args, **_kwargs: [],
            "ModelCatalogError": RuntimeError,
            # The source context reads the question-choice limits (from 1.0.100).
            **_definitions(
                "functions_orchestration_source_context.py",
                seed=_definitions("elicitation_choices.py"),
            ),
            **_definitions(
                "functions_document_analysis_results.py",
                seed=_definitions(
                    "functions_tabular_transformations.py",
                    names={"normalize_tabular_transformation_spec"},
                ),
            ),
            "workflow_log_context": _definitions(
                "functions_appinsights.py", names={"workflow_log_context"},
            )["workflow_log_context"],
            # A refused plan records where the refusal was raised. The real helper reads only
            # the exception's class and its application frames, so it is loaded, not doubled.
            "exception_log_fields": _definitions(
                "functions_appinsights.py",
                seed={"os": os, "__file__": str(APP_ROOT / "functions_appinsights.py")},
                names={
                    "exception_log_fields", "format_error_site", "ERROR_SITE_SEPARATOR",
                    "EXCEPTION_SITE_MAX_FRAMES", "_APPLICATION_ROOT",
                },
            )["exception_log_fields"],
            "is_debug_enabled": lambda: False,
            # The record of an accepted plan is telemetry only, which this evaluation disables
            # (see ``log_event`` below); it never changes the plan. Its own behaviour is
            # checked in test_orchestration_plan_shape_logging.py.
            "log_accepted_plan": lambda *_args, **_kwargs: None,
            # The planner builds the workflow step preparers it passes the validator (from 1.0.295).
            "build_workflow_step_preparers": _workflow_step_preparer_definitions()[
                "build_workflow_step_preparers"],
            # The wait after a provider's rate limit or outage. No evaluation call meets one,
            # so the call is made once. Its own behaviour is checked in
            # test_orchestration_run18_transient_waits.py.
            "call_after_provider_wait": lambda call, **_kwargs: call(),
            # The rule that decides whether the planner is asked again. It depends on nothing
            # but the standard library, so the real functions are loaded, not doubled.
            **_definitions("functions_orchestration_correction.py"),
            # Sources by name: the label mapping at the planner's boundary, loaded real.
            **{
                name: value for name, value in _definitions("functions_orchestration_source_names.py").items()
                if name in (
                    "SOURCE_COVERAGE_OBSERVATION", "ActionNames", "BoundaryNames", "SourceNames",
                    "sources_by_name_enabled", "scope_continued",
                )
            },
            # The reply the planner may give about a gap an answer states (from 1.0.145). The
            # gap loop reads nothing but the standard library, so its names are loaded real.
            **{
                name: value for name, value in _definitions("functions_gap_loop.py").items()
                if name in ("CANNOT_BE_FILLED_REASONS", "GAP_REPLY_CANNOT_BE_FILLED")
            },
            # What an earlier output the request acts on was made by (from 1.0.262). No evaluation
            # request acts on one; the module is pure, so the real one is loaded.
            **_definitions("functions_orchestration_acts_on.py"),
            # The rules for fields only a person gives (from 1.0.268), loaded real as well.
            **_person_field_definitions(),
            # The planner's calls and findings go through an exchange of the turn's ledger.
            # With no store it records in memory, so the real class is loaded, not doubled.
            "Exchange": _definitions(
                "functions_orchestration_turn_ledger.py",
                seed={
                    **_definitions("functions_orchestration_correction.py"),
                    "threading": __import__("threading"), "datetime": datetime, "timezone": timezone,
                    "contextmanager": contextmanager, "ContextVar": ContextVar,
                    "workflow_log_context": lambda **_kwargs: {},
                    "MatchConditions": None, "AzureError": RuntimeError, "exceptions": None,
                },
            )["Exchange"],
            **(seed or {}),
        }
    path = APP_ROOT / filename
    tree = ast.parse(path.read_text(encoding="utf-8"))
    body = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            if names is None or node.name in names:
                body.append(node)
        elif isinstance(node, ast.Assign):
            targets = [target.id for target in node.targets if isinstance(target, ast.Name)]
            if any(name.isupper() and (names is None or name in names) for name in targets):
                body.append(node)
    namespace = {
        "json": json, "logging": logging, "math": math, "re": re, "uuid": uuid,
        "hashlib": hashlib, "copy": copy, "deepcopy": copy.deepcopy,
        "dataclass": dataclass, "fields": fields,
        "Any": Any, "Dict": Dict, "Iterable": Iterable, "List": List, "Optional": Optional,
        "ClassVar": ClassVar,
        # Production telemetry is intentionally disabled for this isolated evaluation.
        "log_event": lambda *args, **kwargs: None,
        **(seed or {}),
        "__name__": f"_research_evaluation_{path.stem}",
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"), namespace)
    if names is not None and set(names) - set(namespace):
        raise ValueError(f"Missing evaluation definitions in {filename}.")
    return namespace


def document_action_policy_module():
    """Load the actual pure settings policy without importing its execution engines."""
    # The defaults, limits and action types live in their own leaf module (1.0.228);
    # functions_document_actions imports them back, so the stand-in exposes both.
    defaults = _definitions("functions_document_action_defaults.py")
    module = types.ModuleType("functions_document_actions")
    module.__dict__.update({name: value for name, value in defaults.items() if not name.startswith("__")})
    module.__dict__.update(_definitions(
        "functions_document_actions.py", seed={**defaults, "copy": copy},
    ))
    return module


@contextmanager
def stubbed_orchestration_imports():
    """Use real document capability defaults, not an import failure as a disabled gate."""
    # Keep this opt-in so tests of the document action engine can import their real subject.
    from .app_stubs import stubbed_app_imports

    with stubbed_app_imports(), patch.dict(sys.modules, {
        "functions_document_actions": document_action_policy_module(),
    }):
        yield


def _visual_output_seed():
    """The planner's pure visual-output helpers, loaded like every other definition here."""
    proposals = _definitions("functions_image_proposals.py", names={"image_generation_is_enabled"})
    return _definitions("functions_orchestration_visuals.py", seed=proposals, names={
        "image_proposals_available", "image_requested_by_user", "planner_visual_outputs",
    })


@contextmanager
def planner_runtime():
    """Expose actual planner, context, registry and schema functions without Azure imports."""
    review = types.ModuleType("functions_source_review")
    review.__dict__.update(_definitions("functions_source_review.py", names={
        "SOURCE_REVIEW_DEFAULTS", "SOURCE_REVIEW_HARD_LIMITS", "DEEP_RESEARCH_APP_ROLE",
        "_coerce_bool", "parse_source_review_list", "get_source_review_config",
        "normalize_user_roles", "has_deep_research_app_role", "is_source_review_enabled_for_user",
    }))
    registry = _definitions(REGISTRY_FILE)
    registry["_build_capabilities"] = lambda candidate_ids=None: _offline_registry_capabilities(
        registry, candidate_ids,
    )
    # Typed choice questions and the plan rule that holds a plan to their answers (from 1.0.231),
    # loaded real: they need only the choice and shape tables and the registry's capability ids.
    typed_choices = _definitions("elicitation_typed_choices.py", seed={
        **registry, **_definitions("elicitation_choices.py"), **_definitions("elicitation_shapes.py"),
    })
    schema = _definitions("functions_orchestration_schema.py", seed={**registry, **typed_choices})
    events = _definitions("functions_orchestration_events.py")
    delegation = _definitions("functions_agent_delegation.py", names={"AGENT_PLUGIN_TYPE"})
    catalog = _definitions("functions_action_catalog.py", seed=delegation)
    context = _definitions("functions_orchestration_context.py", seed={
        **registry, **typed_choices,
        "build_action_planner_projection": catalog["build_action_planner_projection"],
        "deepcopy": copy.deepcopy, "datetime": datetime, "timezone": timezone,
        # The planner's calendar facts, loaded real: they need only the standard library.
        **_definitions("functions_request_calendar.py", seed={
            "timedelta": timedelta, "ZoneInfo": ZoneInfo, "ZoneInfoNotFoundError": ZoneInfoNotFoundError,
        }),
        **_definitions(
            "public_source_policy.py",
            seed={
                "ContextVar": ContextVar, "contextmanager": contextmanager,
                "has_request_context": lambda: False,
            },
        ),
        **_definitions(
            "public_chat_scope_state.py",
            seed={
                "ContextVar": ContextVar, "contextmanager": contextmanager,
                "has_request_context": lambda: False,
            },
        ),
    }, names={
        "SELECTED_PROMPT_LENGTH", "_text", "_string_list", "_history_text",
        "_extract_urls", "_selected_prompt", "build_conversation_signals", "resolve_seeds",
        "build_planner_context", "conversation_reference_messages",
        "_elicitation_answer_text", "build_elicitation_user_request", "referenced_source_scopes",
        "source_scope_summary", "_scope_counts",
    })
    planner = _definitions(PLANNER_FILE, seed={
        **registry, **schema, **typed_choices,
        **_visual_output_seed(),
        "build_model_reasoning_metadata": events["build_model_reasoning_metadata"],
        "conversation_reference_messages": context["conversation_reference_messages"],
        "referenced_source_scopes": context["referenced_source_scopes"],
        "APIError": getattr(sys.modules.get("openai"), "APIError", OfflineAPIError),
        "BadRequestError": getattr(sys.modules.get("openai"), "BadRequestError", OfflineBadRequestError),
        "AzureError": OfflineAzureError,
    })

    def no_configured_client(settings):
        raise planner["PlannerError"]("No explicit evaluation client was supplied.")

    planner["resolve_planner_client"] = no_configured_client
    with patch.dict(sys.modules, {
        "functions_source_review": review,
        "functions_document_actions": document_action_policy_module(),
    }):
        yield types.SimpleNamespace(
            planner=planner, registry=registry, schema=schema, context=context,
        )


def capture_baseline():
    """Capture current guidance and real synthetic context, without resource access."""
    planner_source = (APP_ROOT / PLANNER_FILE).read_text(encoding="utf-8")
    registry_source = (APP_ROOT / REGISTRY_FILE).read_text(encoding="utf-8")
    context_source = (APP_ROOT / "functions_orchestration_context.py").read_text(encoding="utf-8")
    planner_tree = ast.parse(planner_source)
    registry_tree = ast.parse(registry_source)
    context_tree = ast.parse(context_source)
    config_tree = ast.parse((APP_ROOT / "config.py").read_text(encoding="utf-8"))
    registry = _definitions(REGISTRY_FILE)
    definitions = {}
    for name, tree, source in (
        ("PLANNER_SYSTEM_PROMPT", planner_tree, planner_source),
        ("build_planner_messages", planner_tree, planner_source),
        ("capabilities_for_contract", registry_tree, registry_source),
        ("build_planner_capability_projection", registry_tree, registry_source),
        ("build_planner_context", context_tree, context_source),
        ("resolve_seeds", context_tree, context_source),
    ):
        node = next(
            (item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == name),
            None,
        )
        definitions[name] = ast.get_source_segment(source, node or _assignment(tree, name))
    suite = load_case_suite()
    with planner_runtime() as runtime:
        # Built from its sections at import, so read the executed value, not the source text.
        planner_system_prompt = runtime.planner["PLANNER_SYSTEM_PROMPT"]
        contexts = {}
        for case in suite["cases"]:
            settings, caller, context = case_inputs(runtime, suite, case)

            def capture_call(_client, _deployment, messages, **_kwargs):
                contexts[case["id"]] = json.loads(messages[1]["content"])
                # A renderable question ends planning without invoking any execution path.
                return json.dumps({
                    "kind": "elicitation", "message": "Synthetic capture only.",
                    # Every question states its typed reason (from 1.0.224).
                    "clarification_context": {"reason": "user_intent", "document_ids": []},
                    "requested_schema": {
                        "type": "object", "properties": {"detail": {"type": "string"}},
                    },
                }), None

            with patch.dict(runtime.planner, {
                "resolve_planner_client": lambda _settings: (None, "synthetic-capture"),
                "_call_planner": capture_call,
            }):
                runtime.planner["plan_request"](
                    case["message"], context, "synthetic-capture", caller["user_id"],
                    settings=settings, request_context=caller,
                    seeds=runtime.context["resolve_seeds"](case.get("request") or {}),
                )
    return {
        "schema_version": 2,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "app_version": ast.literal_eval(_assignment(config_tree, "VERSION").value),
        "capture_method": (
            "Offline production context/planner/registry definitions with synthetic inputs "
            "and controlled completions; no application bootstrap or service access"
        ),
        "planner_system_prompt": planner_system_prompt,
        "contexts": contexts,
        "case_inputs_sha256": {
            case["id"]: hashlib.sha256(
                json.dumps(
                    {"settings": suite["settings"], "roles": suite["user_roles"], "case": case},
                    sort_keys=True, separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            for case in suite["cases"]
        },
        "capabilities": registry["build_planner_capability_projection"](
            _offline_registry_capabilities(registry)
        ),
        "parameters": {
            "max_tokens": ast.literal_eval(_assignment(planner_tree, "PLANNER_MAX_TOKENS").value),
            "temperature": ast.literal_eval(
                _assignment(planner_tree, "PLANNER_TEMPERATURE").value
            ),
        },
        "source_sha256": {
            PLANNER_FILE: hashlib.sha256(planner_source.encode("utf-8")).hexdigest(),
            REGISTRY_FILE: hashlib.sha256(registry_source.encode("utf-8")).hexdigest(),
            "functions_orchestration_context.py": hashlib.sha256(context_source.encode("utf-8")).hexdigest(),
        },
        "source_definitions": definitions,
    }


def load_case_suite():
    """Return fresh copies of the committed public scenarios and their manual rubric."""
    return json.loads(CASE_FILE.read_text(encoding="utf-8"))


def case_inputs(runtime, suite, case):
    """Adapt synthetic data through the production context builder; no resources are read."""
    settings = documents_ready_settings(suite["settings"])
    settings.update(case.get("settings", {}))
    request_context = {
        "user_id": "synthetic-evaluation-user",
        "user_roles": copy.deepcopy(case.get("user_roles", suite["user_roles"])),
        "message_urls": [],
        "agent_catalog": copy.deepcopy(case.get("agents", [])),
        "external_source_admission": lambda **_kwargs: None,
        "external_source_preflight": lambda **_kwargs: None,
        "capture_external_source_configuration": lambda *_args, **_kwargs: None,
        "external_source_authorizer": lambda **_kwargs: None,
    }
    signals = runtime.context["build_conversation_signals"](
        case.get("prior_messages", []), case["message"],
    )
    context = runtime.context["build_planner_context"](
        case["message"], ledger=copy.deepcopy(case.get("earlier_runs")), signals=signals,
        seeds=runtime.context["resolve_seeds"](case.get("request") or {}),
        candidates=copy.deepcopy(case.get("candidate_documents", [])),
        agents=request_context["agent_catalog"],
        memory_context=copy.deepcopy(case.get("memory_context")),
    )
    if "request_calendar" in context:
        # A fixed moment, so a captured context does not change with the day it is captured on.
        context["request_calendar"] = runtime.context["request_calendar"](
            None, datetime(2026, 9, 7, 12, tzinfo=timezone.utc),
        )
    return settings, request_context, context
