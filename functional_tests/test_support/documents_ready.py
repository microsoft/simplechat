# documents_ready.py
"""Settings that make workspace documents usable, for tests whose subject is not readiness.

Documents count as usable only when a workspace is on and Azure AI Search, an embedding
model and Document Intelligence are configured (functions_document_readiness.py). Tests of
planning, execution and capability gating that expect document search add these settings
instead of each inventing their own. The values are placeholders: nothing here reaches a
service.
"""

from copy import deepcopy

DOCUMENTS_READY_SETTINGS = {
    "enable_user_workspace": True,
    "azure_ai_search_endpoint": "https://search.example.invalid",
    "azure_ai_search_authentication_type": "managed_identity",
    "azure_document_intelligence_endpoint": "https://document-intelligence.example.invalid",
    "azure_document_intelligence_authentication_type": "managed_identity",
    "azure_openai_embedding_endpoint": "https://embedding.example.invalid",
    "azure_openai_embedding_authentication_type": "managed_identity",
    "embedding_model": {"selected": [{"deploymentName": "test-embedding"}]},
}


def documents_ready_settings(settings=None, **overrides):
    """Return a copy of ``settings`` with every documents prerequisite configured."""
    merged = deepcopy(dict(settings or {}))
    for key, value in DOCUMENTS_READY_SETTINGS.items():
        merged.setdefault(key, deepcopy(value))
    merged.update(overrides)
    return merged
