# functions_group_agents.py

"""Group-level agent management helpers."""

import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional
from functions_debug import debug_print
from azure.cosmos import exceptions
from flask import current_app

from config import cosmos_group_agents_container
from functions_keyvault import (
    keyvault_agent_delete_helper,
    keyvault_agent_get_helper,
    keyvault_agent_save_helper,
    keyvault_agent_cleanup_helper,
    SecretReturnType,
)
from agent_credential_contracts import AGENT_CREDENTIAL_BINDINGS, AgentCredentialReentryRequired
from functions_agent_payload import sanitize_agent_payload
from functions_agent_delegation import validate_agent_delegation_bindings
from functions_governance import ensure_governance_access
from functions_chat_bootstrap_cache import bump_chat_bootstrap_global_cache_version


_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


def get_group_agents(group_id: str, return_type=SecretReturnType.TRIGGER) -> List[Dict[str, Any]]:
    """Return all agents scoped to the provided group."""
    try:
        query = "SELECT * FROM c WHERE c.group_id = @group_id"
        parameters = [
            {"name": "@group_id", "value": group_id},
        ]
        results = list(
            cosmos_group_agents_container.query_items(
                query=query,
                parameters=parameters,
                partition_key=group_id,
            )
        )
        return [_clean_agent(agent, group_id, return_type) for agent in results]
    except AgentCredentialReentryRequired:
        raise
    except exceptions.CosmosResourceNotFoundError:
        return []
    except Exception as exc:
        debug_print(
            "Error fetching group agents for %s: %s", group_id, exc
        )
        return []


def get_group_agent(group_id: str, agent_id: str, return_type=SecretReturnType.TRIGGER) -> Optional[Dict[str, Any]]:
    """Fetch a single group agent document."""
    try:
        agent = cosmos_group_agents_container.read_item(
            item=agent_id,
            partition_key=group_id,
        )
        return _clean_agent(agent, group_id, return_type)
    except AgentCredentialReentryRequired:
        raise
    except exceptions.CosmosResourceNotFoundError:
        return None
    except Exception as exc:
        debug_print(
            "Error fetching group agent %s for %s: %s", agent_id, group_id, exc
        )
        return None


def save_group_agent(group_id: str, agent_data: Dict[str, Any], user_id: Optional[str] = None) -> Dict[str, Any]:
    """Create or update a group agent entry."""
    if user_id:
        ensure_governance_access('governance_group_agents', user_id)

    payload = sanitize_agent_payload(agent_data)
    agent_id = payload.get("id") or str(uuid.uuid4())
    payload["id"] = agent_id
    payload["group_id"] = group_id
    now = datetime.utcnow().isoformat()
    payload["last_updated"] = now
    payload["is_global"] = False
    payload["is_group"] = True

    # Track who created/modified this agent
    existing_agent = None
    try:
        existing_agent = cosmos_group_agents_container.read_item(
            item=agent_id,
            partition_key=group_id,
        )
    except exceptions.CosmosResourceNotFoundError:
        pass  # No existing agent; this is a new one.
    except Exception:
        pass  # Treat an unreadable agent as new; validation below handles it.

    validate_agent_delegation_bindings(
        payload, user_id=user_id, scope_type="group", scope_id=group_id,
        existing_agent=existing_agent,
    )

    if existing_agent:
        payload["created_by"] = existing_agent.get("created_by", user_id)
        payload["created_at"] = existing_agent.get("created_at", now)
    else:
        payload["created_by"] = user_id
        payload["created_at"] = now
    payload["modified_by"] = user_id
    payload["modified_at"] = now

    # Required/defaulted fields
    payload.setdefault("name", "")
    payload.setdefault("display_name", payload.get("name", ""))
    payload.setdefault("description", "")
    payload.setdefault("instructions", "")
    payload.setdefault("actions_to_load", [])
    payload.setdefault("other_settings", {})
    payload.setdefault("tags", [])
    payload.setdefault("icon", {})
    payload.setdefault("max_completion_tokens", -1)
    payload.setdefault("enable_agent_gpt_apim", False)
    payload.setdefault("agent_type", "local")

    # Ensure optional Azure fields exist
    payload.setdefault("azure_openai_gpt_endpoint", "")
    payload.setdefault("azure_openai_gpt_key", "")
    payload.setdefault("azure_openai_gpt_deployment", "")
    payload.setdefault("azure_openai_gpt_api_version", "")
    payload.setdefault("reasoning_effort", "")
    payload.setdefault("azure_agent_apim_gpt_endpoint", "")
    payload.setdefault("azure_agent_apim_gpt_subscription_key", "")
    payload.setdefault("azure_agent_apim_gpt_deployment", "")
    payload.setdefault("azure_agent_apim_gpt_api_version", "")
    payload.setdefault("model_endpoint_id", "")
    payload.setdefault("model_id", "")
    payload.setdefault("model_provider", "")
    
    # Remove empty reasoning_effort to avoid schema validation errors
    if payload.get("reasoning_effort") == "":
        payload.pop("reasoning_effort", None)

    # Remove user-specific residue if present
    payload.pop("user_id", None)

    if payload.get("max_completion_tokens") is None:
        payload["max_completion_tokens"] = -1

    # Store sensitive values in Key Vault before persistence
    payload = keyvault_agent_save_helper(payload, payload["id"], scope="group", existing_agent=existing_agent, owner_id=group_id)

    try:
        stored = cosmos_group_agents_container.upsert_item(body=payload)
        keyvault_agent_cleanup_helper(existing_agent, stored, agent_id, scope="group", owner_id=group_id)
        bump_chat_bootstrap_global_cache_version(reason="group_agent_saved")
        return _clean_agent(stored, group_id)
    except Exception as exc:
        debug_print(
            "Error saving group agent %s for %s: %s", agent_id, group_id, exc
        )
        raise


def delete_group_agent(group_id: str, agent_id: str) -> bool:
    """Remove a group agent entry if it exists."""
    try:
        agent = cosmos_group_agents_container.read_item(
            item=agent_id,
            partition_key=group_id,
        )
    except exceptions.CosmosResourceNotFoundError:
        return False

    try:
        keyvault_agent_delete_helper(agent, agent.get("id", agent_id), scope="group", owner_id=group_id)
        cosmos_group_agents_container.delete_item(
            item=agent_id,
            partition_key=group_id,
        )
        bump_chat_bootstrap_global_cache_version(reason="group_agent_deleted")
        return True
    except Exception as exc:
        debug_print(
            "Error deleting group agent %s for %s: %s", agent_id, group_id, exc
        )
        raise


def validate_group_agent_payload(payload: Dict[str, Any], partial: bool = False) -> None:
    """Validate incoming payload data for group agents."""
    if not isinstance(payload, dict):
        raise ValueError("Agent payload must be an object")

    required_fields = (
        "name",
        "display_name",
        "description",
        "instructions",
        "actions_to_load",
        "other_settings",
        "max_completion_tokens",
    )

    if not partial:
        missing = [field for field in required_fields if field not in payload]
        if missing:
            raise ValueError(f"Missing required agent fields: {', '.join(missing)}")

    if "name" in payload:
        name = payload["name"]
        if not isinstance(name, str) or not name or not _NAME_PATTERN.fullmatch(name):
            raise ValueError("Agent name must be alphanumeric with optional underscores or hyphens")

    if "display_name" in payload and not isinstance(payload["display_name"], str):
        raise ValueError("display_name must be a string")

    if "description" in payload and not isinstance(payload["description"], str):
        raise ValueError("description must be a string")

    if "instructions" in payload and not isinstance(payload["instructions"], str):
        raise ValueError("instructions must be a string")

    if "actions_to_load" in payload:
        actions = payload["actions_to_load"]
        if not isinstance(actions, list) or not all(isinstance(a, str) for a in actions):
            raise ValueError("actions_to_load must be a list of strings")

    if "other_settings" in payload and not isinstance(payload["other_settings"], dict):
        raise ValueError("other_settings must be an object")

    if "max_completion_tokens" in payload:
        tokens = payload["max_completion_tokens"]
        if not isinstance(tokens, int):
            raise ValueError("max_completion_tokens must be an integer")


def _clean_agent(agent: Dict[str, Any], group_id=None, return_type=SecretReturnType.TRIGGER) -> Dict[str, Any]:
    cleaned = {k: v for k, v in agent.items() if not k.startswith("_") or k == AGENT_CREDENTIAL_BINDINGS}
    cleaned = keyvault_agent_get_helper(
        cleaned,
        cleaned.get("id", ""),
        scope="group",
        owner_id=group_id or agent.get("group_id"),
        return_type=return_type,
    )
    if cleaned.get("max_completion_tokens") is None:
        cleaned["max_completion_tokens"] = -1
    cleaned.setdefault("is_global", False)
    cleaned.setdefault("is_group", True)
    cleaned.setdefault("agent_type", "local")
    cleaned.setdefault("model_endpoint_id", "")
    cleaned.setdefault("model_id", "")
    cleaned.setdefault("model_provider", "")
    cleaned.setdefault("tags", [])
    cleaned.setdefault("icon", {})
    # Remove empty reasoning_effort to prevent validation errors
    if cleaned.get("reasoning_effort") == "":
        cleaned.pop("reasoning_effort", None)
    return cleaned
