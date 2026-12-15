# functions_web_iq_policy.py
"""Web search provider and Web IQ settings readers: pure checks of a settings mapping, below the platform."""

WEB_IQ_ENDPOINT = "https://api.microsoft.ai/v3"


MEDIA_MODES = ("off", "text_only", "with_media")


# The codes of a failure that is the provider's own: its HTTP answer, a timeout, a lost connection.
WEB_IQ_PROVIDER_FAILURE_CODES = frozenset({"provider_http_error", "provider_timeout", "connection_failed"})


class WebIQError(ValueError):
    """Stable, client-safe retrieval failure.

    ``provider_condition_facts`` states the failure for the provider-condition policy (from
    1.0.162): the typed facts of a failure that is the provider's own (its HTTP status, the
    wait it asked for, a timeout, a lost connection), or None for any other code, which a
    wait cannot change (a configuration, a query, a budget).
    """

    def __init__(self, code, *, provider_status=None, retry_after_seconds=None):
        self.code = code
        self.provider_status = provider_status
        self.retry_after_seconds = retry_after_seconds if type(retry_after_seconds) is int else None
        self.provider_condition_facts = {
            "status": provider_status, "retry_after_seconds": self.retry_after_seconds,
            "timeout": code == "provider_timeout", "connection": code == "connection_failed",
        } if code in WEB_IQ_PROVIDER_FAILURE_CODES else None
        super().__init__(f"Web IQ is unavailable ({code}).")


def get_web_search_provider(settings):
    provider = settings.get("web_search_provider", "foundry")
    if provider not in ("foundry", "web_iq"):
        raise WebIQError("invalid_provider")
    return provider


def _bounded_integer(value, minimum, maximum, name):
    if isinstance(value, bool):
        raise WebIQError(f"invalid_{name}")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise WebIQError(f"invalid_{name}") from None
    if str(number) != str(value) or not minimum <= number <= maximum:
        raise WebIQError(f"invalid_{name}")
    return number


def get_web_iq_config(settings):
    raw = settings.get("web_iq", {})
    if not isinstance(raw, dict):
        raise WebIQError("invalid_configuration")
    config = {
        "endpoint": raw.get("endpoint", WEB_IQ_ENDPOINT),
        "authentication_type": raw.get("authentication_type", "key"),
        "key": raw.get("key", ""),
        "tenant_id": raw.get("tenant_id", ""),
        "client_id": raw.get("client_id", ""),
        "client_secret": raw.get("client_secret", ""),
        "app_id": raw.get("app_id", ""),
        "language": raw.get("language", "en"),
        "region": raw.get("region", "US"),
        "max_results": _bounded_integer(raw.get("max_results", 10), 1, 50, "max_results"),
        "max_length": _bounded_integer(raw.get("max_length", 3000), 1, 3000, "max_length"),
    }
    # Credentials are never sent to an administrator-supplied host or redirect.
    if config["endpoint"] != WEB_IQ_ENDPOINT:
        raise WebIQError("invalid_endpoint")
    if config["authentication_type"] not in ("key", "service_principal"):
        raise WebIQError("invalid_authentication")
    for name in ("language", "region"):
        value = config[name]
        if not isinstance(value, str) or len(value) != 2 or not value.isascii() or not value.isalpha():
            raise WebIQError(f"invalid_{name}")
    for name in ("key", "tenant_id", "client_id", "client_secret", "app_id"):
        if not isinstance(config[name], str):
            raise WebIQError("invalid_configuration")
        config[name] = config[name].strip()
    return config


def web_iq_policy(settings):
    modes = {}
    for kind in ("image", "video"):
        mode = settings.get(f"web_iq_{kind}_mode", "off")
        if mode not in MEDIA_MODES:
            raise WebIQError("invalid_media_policy")
        modes[kind] = mode
    news = settings.get("web_iq_news_enabled", False)
    if not isinstance(news, bool):
        raise WebIQError("invalid_news_policy")
    return {"news": news, **modes}
