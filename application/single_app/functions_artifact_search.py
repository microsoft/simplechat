# functions_artifact_search.py
"""Which kinds of saved item workspace search can find.

An administrator chooses the kinds. A kind left out has no search chunk at all, so no search has to
filter for it. The background jobs that keep the chunks current also follow this setting: they remove the
chunks of a kind that was left out, and write them again when it is included. The items themselves stay in
Documents and in the conversations that show them.
"""

from collections.abc import Mapping

from public_errors import PublicValueError
from functions_workspace_artifacts import (
    ARTIFACT_TYPE_CHART,
    ARTIFACT_TYPE_DIAGRAM,
    ARTIFACT_TYPE_IMAGE,
    ARTIFACT_TYPE_MAP,
)


ARTIFACT_SEARCH_TYPES = (ARTIFACT_TYPE_MAP, ARTIFACT_TYPE_CHART, ARTIFACT_TYPE_DIAGRAM, ARTIFACT_TYPE_IMAGE)
# On a record: true while the item has no chunk because its kind is left out.
SEARCH_EXCLUDED_FIELD = "artifact_search_excluded"
# A record is due when it changed, or when what it says about search no longer matches the setting. The
# caller supplies @now and @searchable_types.
SUMMARY_DUE_CONDITION = (
    "c.artifact_refresh_after <= @now AND (c.artifact_version > c.artifact_indexed_version "
    "OR ARRAY_CONTAINS(@searchable_types, c.artifact_type) = "
    f"(IS_DEFINED(c.{SEARCH_EXCLUDED_FIELD}) AND c.{SEARCH_EXCLUDED_FIELD} = true))"
)
# A record of a left-out kind that still has its chunk.
STILL_SEARCHABLE_CONDITION = f"(NOT IS_DEFINED(c.{SEARCH_EXCLUDED_FIELD}) OR c.{SEARCH_EXCLUDED_FIELD} = false)"


def validate_artifact_search_types(value):
    """The kinds in their fixed order, refusing anything that isn't a list of known kinds."""
    if not isinstance(value, (list, tuple)) or any(kind not in ARTIFACT_SEARCH_TYPES for kind in value):
        raise PublicValueError("Saved Items Found by Search must be a list of maps, charts, diagrams and images.")
    return [kind for kind in ARTIFACT_SEARCH_TYPES if kind in value]


def get_artifact_search_types(settings):
    """The kinds search can find. A missing or damaged value reads as all of them."""
    value = settings.get("artifact_search_types") if isinstance(settings, Mapping) else None
    try:
        return validate_artifact_search_types(value)
    except PublicValueError:
        return list(ARTIFACT_SEARCH_TYPES)
