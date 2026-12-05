import ast
import json
from pathlib import Path

from jsonschema import Draft7Validator


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
LOADER_PATH = REPOSITORY_ROOT / "application" / "single_app" / "semantic_kernel_loader.py"


def _load_action_context_builder():
    source = LOADER_PATH.read_text(encoding="utf-8")
    module = ast.parse(source, filename=str(LOADER_PATH))
    helper_names = {
        "_agent_context_text",
        "_agent_context_schema_summary",
        "_agent_context_tool_lines",
        "_agent_context_openapi_lines",
        "_build_loaded_action_context",
    }
    helpers = [
        node for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name in helper_names
    ]
    assert {node.name for node in helpers} == helper_names
    namespace = {}
    exec(
        compile(
            ast.Module(body=helpers, type_ignores=[]),
            str(LOADER_PATH),
            "exec",
        ),
        namespace,
    )
    return namespace["_build_loaded_action_context"]


def test_loaded_action_context_uses_manifest_names_and_descriptions():
    build_context = _load_action_context_builder()

    context = build_context([
        {
            "name": "calendar",
            "description": "Create and manage calendar events.",
        },
        {
            "name": "documents",
            "description": "Search indexed documents.",
        },
    ])

    assert context == (
        "- **calendar**: Create and manage calendar events.\n"
        "- **documents**: Search indexed documents."
    )


def test_loaded_action_context_omits_incomplete_manifests():
    build_context = _load_action_context_builder()

    context = build_context([
        {"name": "calendar", "description": ""},
        {"name": "", "description": "Search indexed documents."},
        {},
    ])

    assert context == ""


def test_loaded_action_context_includes_safe_structured_and_mcp_metadata():
    build_context = _load_action_context_builder()

    context = build_context([{
        "name": "contact_lookup",
        "description": "Find a contact record.",
        "agent_context": {
            "purpose": "Find existing contacts.",
            "when_to_use": "The user asks for contact details.",
            "when_to_avoid": "The user wants to change a contact.",
            "prerequisites": ["A name or email is available."],
            "side_effects": "Read-only.",
            "example": "Find Ada Lovelace's work email.",
        },
        "additionalFields": {
            "secret__Secret": "must-not-appear",
            "allowed_tool_names": ["get_contact"],
            "mcp_tools": [
                {
                    "original_name": "get_contact",
                    "function_name": "get_contact",
                    "description": "Retrieve one contact.",
                    "input_schema": {
                        "type": "object",
                        "properties": {"email": {"type": "string"}},
                        "required": ["email"],
                    },
                    "output_schema": {
                        "type": "object",
                        "properties": {"display_name": {"type": "string"}},
                    },
                },
                {
                    "original_name": "update_contact",
                    "function_name": "update_contact",
                    "description": "Change a contact.",
                },
            ],
        },
    }])

    assert "Purpose: Find existing contacts." in context
    assert "Use when: The user asks for contact details." in context
    assert "Avoid when: The user wants to change a contact." in context
    assert "Prerequisites: A name or email is available." in context
    assert "Side effects: Read-only." in context
    assert "Example: Find Ada Lovelace's work email." in context
    assert "Tool **get_contact**: Retrieve one contact." in context
    assert "Inputs: email (required): string" in context
    assert "Output: display_name: string" in context
    assert "update_contact" not in context
    assert "must-not-appear" not in context


def test_loaded_action_context_supports_selection_evaluation_fixtures():
    build_context = _load_action_context_builder()

    context = build_context([
        {
            "name": "contact_lookup",
            "description": "Find contact details.",
            "agent_context": {
                "when_to_use": "Use only to retrieve an existing contact.",
                "when_to_avoid": "Do not use to create or edit contacts.",
                "side_effects": "Read-only.",
            },
        },
        {
            "name": "contact_update",
            "description": "Update a contact record.",
            "agent_context": {
                "when_to_use": "Use only when the user explicitly asks to change a contact.",
                "when_to_avoid": "Do not use for lookup-only requests.",
                "side_effects": "Writes a contact record.",
            },
        },
    ])

    # These fixtures cover similar action names, a request where only lookup is appropriate,
    # and a request where neither action is appropriate without duplicating either rule in an
    # agent's authored instructions.
    assert "contact_lookup" in context and "contact_update" in context
    assert "retrieve an existing contact" in context
    assert "explicitly asks to change a contact" in context
    assert "Do not use to create or edit contacts" in context
    assert "Do not use for lookup-only requests" in context


def test_loaded_action_context_includes_only_enabled_openapi_operation_metadata():
    build_context = _load_action_context_builder()

    context = build_context([{
        "name": "contacts_api",
        "description": "Use the Contacts API.",
        "additionalFields": {
            "allowed_operations": ["getContact"],
            "openapi_spec_content": {
                "paths": {
                    "/contacts/{contact_id}": {
                        "get": {
                            "operationId": "getContact",
                            "summary": "Retrieve one contact.",
                            "parameters": [{
                                "name": "contact_id", "in": "path", "required": True,
                                "schema": {"type": "string"},
                            }],
                            "responses": {"200": {"description": "Contact"}},
                        },
                        "delete": {
                            "operationId": "deleteContact",
                            "summary": "Delete one contact.",
                            "responses": {"204": {"description": "Deleted"}},
                        },
                    },
                },
            },
        },
    }])

    assert "Operation **getContact**: Retrieve one contact." in context
    assert "Inputs: contact_id (required, path, string)" in context
    assert "Output: HTTP 200" in context
    assert "deleteContact" not in context


def test_agent_instruction_context_tells_the_model_when_no_action_applies():
    source = LOADER_PATH.read_text(encoding="utf-8")

    assert "action_context = _build_loaded_action_context(prepared_plugins)" in source
    assert "Do not call an action merely because it is available" in source
    assert source.index("action_context = _build_loaded_action_context(prepared_plugins)") < source.index(
        "sql_schema_summary = _extract_sql_schema_for_instructions(kernel)"
    )


def test_plugin_schema_keeps_agent_context_optional_and_structured():
    schema_path = REPOSITORY_ROOT / "application" / "single_app" / "static" / "json" / "schemas" / "plugin.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    plugin_properties = schema["definitions"]["Plugin"]["properties"]
    context_schema = schema["definitions"]["AgentContext"]

    assert plugin_properties["agent_context"] == {"$ref": "#/definitions/AgentContext"}
    assert "agent_context" not in schema["definitions"]["Plugin"]["required"]
    assert set(context_schema["properties"]) == {
        "purpose", "when_to_use", "when_to_avoid", "prerequisites", "side_effects", "example",
    }


def test_plugin_schema_accepts_existing_and_context_enriched_actions():
    schema_path = REPOSITORY_ROOT / "application" / "single_app" / "static" / "json" / "schemas" / "plugin.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validator = Draft7Validator(schema)
    existing_action = {
        "name": "contact_lookup",
        "type": "openapi",
        "description": "Find contacts.",
        "endpoint": "https://example.invalid",
        "auth": {"type": "NoAuth"},
        "metadata": {},
        "additionalFields": {},
    }
    enriched_action = {
        **existing_action,
        "agent_context": {
            "purpose": "Find existing contacts.",
            "when_to_use": "A user requests contact details.",
            "when_to_avoid": "A user requests a contact update.",
            "prerequisites": ["A contact identifier is available."],
            "side_effects": "Read-only.",
            "example": "Find Ada Lovelace's contact record.",
        },
    }

    assert not list(validator.iter_errors(existing_action))
    assert not list(validator.iter_errors(enriched_action))
