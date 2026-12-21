# functions_service_health_defaults.py
"""Default service-health structure persisted in app settings, below the platform."""

SEMANTIC_SEARCH_HEALTH_KEY = "semantic_search"
SEMANTIC_SEARCH_OK_STATUS = "ok"


def get_default_service_health():
    """Return the default service-health structure persisted in app settings."""
    return {
        SEMANTIC_SEARCH_HEALTH_KEY: {
            "status": SEMANTIC_SEARCH_OK_STATUS,
            "severity": "info",
            "last_seen_at": None,
            "message": "",
            "user_message": "",
            "admin_resolution": "",
            "source": "",
            "occurrence_count": 0,
        }
    }
