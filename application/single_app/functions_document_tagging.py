# functions_document_tagging.py
"""The one way tags are saved on a stored document, for personal, group and public workspaces.

A change from ``functions_document_tag_sources`` is applied to a fresh copy of the document and saved
only if the document is still that copy. When another write got in first, the document is read again
and the change is applied to the newer copy, so neither write loses the other's tags. The save goes
through ``update_document``, which also asks for the new tags to be copied to the search chunks.

Callers check who may change the document. ``read`` lets a caller do that on every attempt.
"""

import functions_documents
from content_screening.contracts import ScreeningConflictError
from functions_document_tag_sources import TAG_SOURCES_FIELD, add_tags, remove_tags, set_tags

TAG_WRITE_ATTEMPTS = 4
# The actions of the bulk tag routes.
TAG_ACTIONS = {"add_tags": add_tags, "remove_tags": remove_tags, "set_tags": set_tags}


def _lost_to_another_write(error):
    return isinstance(error, ScreeningConflictError) or getattr(error, "status_code", None) == 412


def save_document_tags(
    change, *, document_id, user_id, group_id=None, public_workspace_id=None, other_changes=None,
    read=None, guard_for=None, strict=False, define_tags=False, attempts=TAG_WRITE_ATTEMPTS,
):
    """Apply ``change`` and save it. Return ``{"document", "tags", "changed", "search_sync"}``.

    ``other_changes`` are saved in the same write. ``strict`` also fails when the document's access
    projection can't be updated, and asks for the search copy again when the tags are already right.
    ``define_tags`` creates the definition of a tag the document didn't have. Return None when the
    document doesn't exist in this workspace.
    """
    scope = {"group_id": group_id, "public_workspace_id": public_workspace_id}
    if read is None:
        def read():
            return functions_documents.get_document_metadata(document_id, user_id, **scope)
    for attempt in range(1, attempts + 1):
        document = read()
        if not document:
            return None
        changes = change(document)
        tags = changes.get("tags", document.get("tags") or [])
        if strict:
            changes = {**changes, "tags": tags}
        if not changes and not other_changes:
            return {
                "document": document, "tags": tags, "changed": False,
                "search_sync": {"status": functions_documents.DOCUMENT_SEARCH_SYNC_STATUS_NOT_REQUIRED},
            }
        if define_tags:
            for tag in tags:
                if tag not in (document.get("tags") or []):
                    functions_documents.get_or_create_tag_definition(
                        user_id, tag, **scope,
                        workspace_type="group" if group_id else "public" if public_workspace_id else "personal",
                    )
        try:
            saved = functions_documents.update_document(
                document_id=document_id, user_id=user_id, **scope, expected_etag=document.get("_etag"),
                **({"strict": True, "return_search_sync": True} if strict else {"conditional": True}),
                **({"operation_guard": guard_for(document)} if guard_for else {}),
                **(other_changes or {}), **changes,
            )
        except Exception as error:
            if attempt < attempts and _lost_to_another_write(error):
                continue
            raise
        document, search_sync = saved if strict else ({**document, **changes}, (saved or {}).get("search_sync"))
        return {
            "document": document, "tags": tags, "changed": TAG_SOURCES_FIELD in changes or "tags" in changes,
            "search_sync": search_sync,
        }
    return None
