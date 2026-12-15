# functions_model_endpoint_inference.py
"""The inference API a model endpoint uses, and the error an invalid endpoint raises.

Endpoint routing and endpoint validation both need these rules, and validation is built on
routing, so the rules live below both.
"""

import re
from urllib.parse import urlparse

from functions_model_capabilities import get_model_foundry_chat_api
from functions_model_endpoint_providers import (
    MODEL_ENDPOINT_INFERENCE_API_CHAT_COMPLETIONS,
    MODEL_ENDPOINT_INFERENCE_API_MESSAGES,
    MODEL_ENDPOINT_INFERENCE_API_RESPONSES,
)


class ModelEndpointValidationError(ValueError):
    """A stable, user-safe configuration or outbound-policy error."""

    def __init__(self, public_message, *, missing_capability=None, request_stage=None):
        super().__init__(public_message)
        self.public_message = public_message
        self.missing_capability = missing_capability
        self.request_stage = request_stage


def is_native_foundry_endpoint(provider, endpoint):
    """Automatic model routing is limited to the public Foundry resource authority."""
    if str(provider or "").strip().lower() not in {"aifoundry", "new_foundry"}:
        return False
    try:
        parsed = urlparse(str(endpoint or "").strip())
        hostname = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError as exc:
        raise ModelEndpointValidationError("The model inference endpoint URL is invalid.") from exc
    if not hostname.endswith(".services.ai.azure.com"):
        return False
    if (
        parsed.scheme != "https" or port not in (None, 443) or parsed.username is not None or parsed.password is not None
        or parsed.query or parsed.fragment or parsed.params
    ):
        raise ModelEndpointValidationError(
            "Use a native Foundry HTTPS resource or project endpoint without credentials, query parameters, or a fragment."
        )
    return True


def resolve_native_foundry_chat_api(provider, endpoint, model=None):
    """Prefer selected model identity, retaining explicit native paths for unknown aliases."""
    if model is None or not is_native_foundry_endpoint(provider, endpoint):
        return None
    api = get_model_foundry_chat_api(model)
    if api is not None:
        return api
    path = urlparse(str(endpoint or "")).path.lower()
    if re.search(r"/mai/v1(?:/|$)", path):
        return "mai"
    return "anthropic" if "/anthropic/" in path else "openai"


def model_endpoint_inference_api(endpoint, use_responses_api=None, *, provider="", model=None):
    """Prefer the saved API choice, retaining operation URLs for older records."""
    if use_responses_api is not None:
        if not isinstance(use_responses_api, bool):
            raise ModelEndpointValidationError("Use Responses API must be true or false.")
    native_api = resolve_native_foundry_chat_api(provider, endpoint, model)
    explicit = model.get("inference_api") if isinstance(model, dict) else ""
    if explicit:
        if explicit == MODEL_ENDPOINT_INFERENCE_API_RESPONSES:
            if native_api in {"mai", "anthropic"}:
                raise ModelEndpointValidationError(
                    "The selected native model API supports Chat Completions, not Responses."
                )
            return MODEL_ENDPOINT_INFERENCE_API_RESPONSES
        if explicit in {
            MODEL_ENDPOINT_INFERENCE_API_CHAT_COMPLETIONS,
            MODEL_ENDPOINT_INFERENCE_API_MESSAGES,
        }:
            return MODEL_ENDPOINT_INFERENCE_API_CHAT_COMPLETIONS
        raise ModelEndpointValidationError(
            "The model inference API must be Chat Completions, Responses, or Messages."
        )
    if native_api in {"mai", "anthropic"}:
        return "chat_completions"
    if use_responses_api is not None:
        if use_responses_api:
            return "responses"
    try:
        path = urlparse(str(endpoint or "")).path.rstrip("/").lower()
    except ValueError as exc:
        raise ModelEndpointValidationError("The model inference endpoint URL is invalid.") from exc
    return (
        MODEL_ENDPOINT_INFERENCE_API_RESPONSES
        if path.endswith("/responses")
        else MODEL_ENDPOINT_INFERENCE_API_CHAT_COMPLETIONS
    )
