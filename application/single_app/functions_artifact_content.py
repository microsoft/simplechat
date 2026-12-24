# functions_artifact_content.py
"""Where a saved chart or diagram lives: its versions, and which conversations show it.

A saved item has a documents record (``functions_workspace_artifacts``) and its content here, in the
``workspace_artifact_content`` container, partitioned by the record's id. The content is one ``head``
item, holding the order of versions and which is current, and one item per version. Fifty versions
in a single item could pass the size Cosmos DB accepts, and the documents record is read on every list.

Every change is one transactional batch in the partition that replaces the head only if nobody else
has since. A writer names the ``version`` it started from. When the head has moved on, nothing is
written and ``ArtifactContentConflict`` carries what is there now, so two editors can't overwrite
each other and neither edit is lost without being told.

``version`` only rises, including when an older version is restored, so it orders what readers saw.
This module knows nothing about access, settings or messages.
"""

from copy import deepcopy
from datetime import datetime, timezone

from azure.cosmos.exceptions import CosmosBatchOperationError, CosmosResourceNotFoundError

import config


HEAD_ID = "head"
MAX_REFERENCES = 500
MAX_CHAT_TURNS = 20
_BATCH_LIMIT = 100
_ATTEMPTS = 6


class ArtifactContentMissing(LookupError):
    """The saved item has no content: it was deleted, or never finished being saved."""


class ArtifactContentConflict(RuntimeError):
    """Someone else changed the item after the caller read it. ``head`` is what is stored now."""

    def __init__(self, head):
        super().__init__("The saved item changed.")
        self.head = head


def _container():
    return config.cosmos_workspace_artifact_content_container


def _now():
    return datetime.now(timezone.utc).isoformat()


def _version_id(revision_id):
    return f"version-{revision_id}"


def _version_item(artifact_id, revision):
    return {
        "id": _version_id(revision["id"]), "artifact_id": artifact_id, "item_type": "version",
        "revision": deepcopy(revision),
    }


def _write(artifact_id, operations):
    """Run one batch. False when the head moved or an item already exists."""
    try:
        _container().execute_item_batch(batch_operations=operations, partition_key=artifact_id)
        return True
    except CosmosBatchOperationError as error:
        if error.status_code in (404, 409, 412):
            return False
        raise


def read_head(artifact_id):
    """The head item, or None when the item has no content."""
    try:
        return dict(_container().read_item(item=HEAD_ID, partition_key=artifact_id))
    except CosmosResourceNotFoundError:
        return None


def require_head(artifact_id):
    head = read_head(artifact_id)
    if head is None:
        raise ArtifactContentMissing("The saved item has no content.")
    return head


def read_revision(artifact_id, revision_id):
    try:
        item = _container().read_item(item=_version_id(revision_id), partition_key=artifact_id)
    except CosmosResourceNotFoundError:
        return None
    return deepcopy(item["revision"])


def read_history(artifact_id, head):
    """Every version in order. One trimmed while this read ran is left out."""
    rows = _container().query_items(
        query="SELECT c.revision FROM c WHERE c.item_type = 'version'", partition_key=artifact_id,
    )
    found = {row["revision"]["id"]: deepcopy(row["revision"]) for row in rows}
    return [found[revision_id] for revision_id in head["revision_ids"] if revision_id in found]


def create_content(artifact_id, *, artifact_type, block_kind, revisions, current_revision_id, chat=(), reference=None):
    """Store an item's whole history. Returns the head, the one already there if it exists."""
    revision_ids = [revision["id"] for revision in revisions]
    if not revisions or current_revision_id not in revision_ids or len(set(revision_ids)) != len(revision_ids):
        raise ValueError("A saved item needs its versions, each once, and a current one.")
    now = _now()
    head = {
        "id": HEAD_ID, "artifact_id": artifact_id, "item_type": "head",
        "artifact_type": artifact_type, "block_kind": block_kind,
        "version": len(revisions), "revision_ids": revision_ids,
        "original_revision_id": revision_ids[0], "current_revision_id": current_revision_id,
        "chat": list(chat)[-MAX_CHAT_TURNS:], "references": [reference] if reference else [],
        "created_at": now, "changed_at": now,
    }
    created = _write(artifact_id, [
        ("create", (head,)), *(("create", (_version_item(artifact_id, revision),)) for revision in revisions),
    ])
    stored = read_head(artifact_id)
    if stored is None:
        raise RuntimeError("The saved item could not be stored.")
    return stored, created


def annotate_revision(artifact_id, revision_id, fields):
    """Keep something worked out from a version with it. The version itself doesn't change."""
    for _ in range(_ATTEMPTS):
        try:
            item = dict(_container().read_item(item=_version_id(revision_id), partition_key=artifact_id))
        except CosmosResourceNotFoundError:
            return False
        item["revision"] = {**item["revision"], **fields}
        updated = {key: value for key, value in item.items() if not key.startswith("_")}
        if _write(artifact_id, [("replace", (item["id"], updated), {"if_match_etag": item["_etag"]})]):
            return True
    return False


def _trimmed(head, limit):
    """The versions to drop: the oldest, but never the original or the current one."""
    kept = {head["original_revision_id"], head["current_revision_id"]}
    excess = len(head["revision_ids"]) - limit
    return [revision_id for revision_id in head["revision_ids"] if revision_id not in kept][:max(0, excess)]


def _replace_head(head, operations=()):
    updated = {key: value for key, value in head.items() if not key.startswith("_")}
    return _write(head["artifact_id"], [
        ("replace", (HEAD_ID, updated), {"if_match_etag": head["_etag"]}), *operations,
    ])


def commit_change(head, *, expected_version, revisions=(), current_revision_id, chat=None, limit):
    """Add versions and choose the current one, if the item is still at ``expected_version``.

    ``head`` is the one the caller read. ``revisions`` are new, oldest first; restoring an older version
    passes none.
    """
    artifact_id = head["artifact_id"]
    if head["version"] != expected_version:
        raise ArtifactContentConflict(head)
    updated = deepcopy(head)
    updated["revision_ids"] = [*updated["revision_ids"], *(revision["id"] for revision in revisions)]
    if current_revision_id not in updated["revision_ids"]:
        raise ValueError("That version no longer exists.")
    updated.update({
        "current_revision_id": current_revision_id, "version": head["version"] + 1, "changed_at": _now(),
    })
    if chat is not None:
        updated["chat"] = list(chat)[-MAX_CHAT_TURNS:]
    dropped = _trimmed(updated, limit)
    updated["revision_ids"] = [revision_id for revision_id in updated["revision_ids"] if revision_id not in dropped]
    if not _replace_head(updated, [
        *(("create", (_version_item(artifact_id, revision),)) for revision in revisions),
        *(("delete", (_version_id(revision_id),)) for revision_id in dropped),
    ]):
        raise ArtifactContentConflict(require_head(artifact_id))
    return require_head(artifact_id)


def _reference_key(reference):
    return tuple(reference.get(name) for name in ("container", "conversation_id", "message_id", "block_kind", "block_index"))


def add_references(artifact_id, references):
    """Remember messages that show the item, so deleting it can leave each a copy."""
    for _ in range(_ATTEMPTS):
        head = require_head(artifact_id)
        known = {_reference_key(reference) for reference in head["references"]}
        new = [reference for reference in references if _reference_key(reference) not in known]
        if not new or len(head["references"]) + len(new) > MAX_REFERENCES:
            return
        head["references"] = [*head["references"], *new]
        if _replace_head(head):
            return
    raise RuntimeError("The saved item is busy.")


def replace_pending_content(artifact_id, *, revisions, current_revision_id, chat=()):
    """Make a request that still waits for approval show the item as it is now. Returns the new head."""
    for _ in range(_ATTEMPTS):
        head = require_head(artifact_id)
        stored = set(head["revision_ids"])
        revision_ids = [revision["id"] for revision in revisions]
        if revision_ids == head["revision_ids"] and current_revision_id == head["current_revision_id"]:
            return head
        updated = {
            **head, "revision_ids": revision_ids, "original_revision_id": revision_ids[0],
            "current_revision_id": current_revision_id, "version": head["version"] + 1,
            "chat": list(chat)[-MAX_CHAT_TURNS:], "changed_at": _now(),
        }
        if _replace_head(updated, [
            *(("create", (_version_item(artifact_id, item),)) for item in revisions if item["id"] not in stored),
            *(("delete", (_version_id(gone),)) for gone in stored - set(revision_ids)),
        ]):
            return require_head(artifact_id)
    raise RuntimeError("The saved item is busy.")


def delete_content(artifact_id):
    """Remove everything stored for the item. Safe to repeat."""
    ids = [row["id"] for row in _container().query_items(query="SELECT c.id FROM c", partition_key=artifact_id)]
    # The head goes last: while it exists a delete that stopped half way can be found and repeated.
    ids.sort(key=lambda item_id: item_id == HEAD_ID)
    for start in range(0, len(ids), _BATCH_LIMIT):
        for item_id in ids[start:start + _BATCH_LIMIT]:
            try:
                _container().delete_item(item=item_id, partition_key=artifact_id)
            except CosmosResourceNotFoundError:
                continue
