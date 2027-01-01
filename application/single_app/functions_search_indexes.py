# functions_search_indexes.py
"""The Azure AI Search indexes this application makes and uses. A new one is added here, and only here.

Startup makes a client for each, the embedding checks look at each before the model is changed, and the
admin routes check, create and repair each. The deployers can't import this, so
``functional_tests/test_search_index_registry.py`` compares what they have with this list.

This module is pure.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ManagedSearchIndex:
    """One index. ``type`` is how the admin routes name it, and part of the name of its definition file."""

    type: str
    name: str
    # Where ``config.CLIENTS`` keeps the client for it.
    client_key: str
    # The setting that has to be on for it to be used. The document indexes are always used.
    setting: str = ""

    @property
    def schema_file(self):
        return f"ai_search-index-{self.type}.json"

    @property
    def schema_path(self):
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "json", self.schema_file)


USER_INDEX = ManagedSearchIndex("user", "simplechat-user-index", "search_client_user")
GROUP_INDEX = ManagedSearchIndex("group", "simplechat-group-index", "search_client_group")
PUBLIC_INDEX = ManagedSearchIndex("public", "simplechat-public-index", "search_client_public")
CASE_CONVERSATIONS_INDEX = ManagedSearchIndex(
    "case-conversations", "simplechat-case-conversations-index", "search_client_case_conversations",
    "enable_case_conversation_search",
)
OWN_CONVERSATIONS_INDEX = ManagedSearchIndex(
    "own-conversations", "simplechat-own-conversations-index", "search_client_own_conversations",
    "enable_own_conversation_search",
)
MANAGED_SEARCH_INDEXES = (USER_INDEX, GROUP_INDEX, PUBLIC_INDEX, CASE_CONVERSATIONS_INDEX, OWN_CONVERSATIONS_INDEX)


def managed_search_index(index_type):
    """The index with this type, or ``None`` for anything that isn't on the list."""
    return next((index for index in MANAGED_SEARCH_INDEXES if index.type == index_type), None)
