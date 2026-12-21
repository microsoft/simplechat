# functions_chat_memory_blob.py
"""
The blob client that stores conversation memory.

``conversation_memory_runtime`` and the Microsoft 365 runtime both read conversation memory,
and the memory runtime checks Microsoft 365 workflow access, so the client sits below both.
"""

from config import CLIENTS, build_enhanced_citations_blob_service_client
from functions_settings import get_settings


def get_chat_memory_blob_client():
    """Use configured chat storage independently from citation display settings."""
    client = CLIENTS.get("storage_account_office_docs_client")
    if client is not None:
        return client
    return build_enhanced_citations_blob_service_client(get_settings())
