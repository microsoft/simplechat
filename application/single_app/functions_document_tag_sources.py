# functions_document_tag_sources.py
"""Who put each tag on a document, and what a change to its tags leaves behind.

A document keeps its tags in ``tags``. ``tag_sources`` is a server-only record beside them::

    {
        "tags": {"<tag>": {"file_sync": ["<source id>"], "person": {"user_id": "...", "at": "..."}}},
        "removed": {"<tag>": {"user_id": "...", "at": "..."}},
    }

- A workflow that added a tag is recorded as ``"workflow": {"workflow_id", "task_id", "run_id", "at",
  "why"}``.
- ``tags`` says who added a tag. Documents tagged before this record existed have no entries, and
  neither do tags added by code that doesn't record one. A tag with no entry belongs to someone
  unknown, so nothing automatic may remove it.
- ``removed`` lists the tags a person took off a document that File Sync or a workflow tags. Neither puts
  them back. A person who adds the tag again clears the entry.

File Sync removes a tag only when the record says that this source added it and nobody else did.

Every change here is a function of a stored document. It returns the fields to save, or nothing when
the document already is as asked, so ``functions_document_tagging`` can apply it again to a newer copy
when another write got in first.
"""

from collections.abc import Mapping
from datetime import datetime, timezone

from functions_document_tag_filters import normalize_tag

TAG_SOURCES_FIELD = "tag_sources"
SOURCE_FILE_SYNC = "file_sync"
SOURCE_PERSON = "person"
SOURCE_WORKFLOW = "workflow"


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _tags(document):
    tags = document.get("tags")
    return [tag for tag in tags if isinstance(tag, str)] if isinstance(tags, list) else []


def _records(document):
    """The document's entries and removed tags, as copies that are safe to change."""
    stored = _mapping(document.get(TAG_SOURCES_FIELD))
    entries = {tag: dict(entry) for tag, entry in _mapping(stored.get("tags")).items() if isinstance(entry, Mapping)}
    return entries, dict(_mapping(stored.get("removed")))


def _tagged_automatically(document, entries):
    return bool(document.get("file_sync")) or any(
        SOURCE_FILE_SYNC in entry or SOURCE_WORKFLOW in entry for entry in entries.values()
    )


def _changes(document, tags, entries, removed):
    """The fields that differ from what is stored. An entry never outlives its tag."""
    present = {normalize_tag(tag) for tag in tags}
    entries = {tag: entry for tag, entry in entries.items() if tag in present and entry}
    sources = {name: value for name, value in (("tags", entries), ("removed", removed)) if value}
    changes = {}
    if tags != (document.get("tags") or []):
        changes["tags"] = tags
    if sources != _mapping(document.get(TAG_SOURCES_FIELD)):
        changes[TAG_SOURCES_FIELD] = sources
    return changes


def _person_change(document, tags, *, added, removed_tags, user_id):
    entries, removed = _records(document)
    automatic = _tagged_automatically(document, entries)
    stamp = {"user_id": user_id, "at": datetime.now(timezone.utc).isoformat()}
    before = {normalize_tag(tag) for tag in _tags(document)}
    for tag in added:
        removed.pop(tag, None)
        # A tag already there with no entry is nobody's to remove, so it needs none now either.
        if tag not in before or (tag in entries and SOURCE_PERSON not in entries[tag]):
            entries.setdefault(tag, {})[SOURCE_PERSON] = stamp
    for tag in removed_tags:
        entries.pop(tag, None)
        if automatic and tag in before:
            removed[tag] = stamp
    return _changes(document, tags, entries, removed)


def add_tags(tags, *, user_id):
    """A person adds tags. The document's other tags and their order stay as they are."""
    def change(document):
        current = _tags(document)
        present = {normalize_tag(tag) for tag in current}
        return _person_change(
            document, [*current, *(tag for tag in tags if tag not in present)],
            added=tags, removed_tags=(), user_id=user_id,
        )
    return change


def remove_tags(tags, *, user_id):
    """A person removes tags."""
    names = {normalize_tag(tag) for tag in tags}

    def change(document):
        return _person_change(
            document, [tag for tag in _tags(document) if normalize_tag(tag) not in names],
            added=(), removed_tags=names, user_id=user_id,
        )
    return change


def rename_tag(old_name, new_name, *, user_id):
    """A person renames a tag. The new name takes the old one's place."""
    def change(document):
        current = _tags(document)
        if old_name not in {normalize_tag(tag) for tag in current}:
            return {}
        renamed = list(dict.fromkeys(new_name if normalize_tag(tag) == old_name else tag for tag in current))
        return _person_change(
            document, renamed, added=[new_name], removed_tags=[old_name], user_id=user_id,
        )
    return change


def set_tags(tags, *, user_id):
    """A person saves a whole list of tags.

    The list is compared with the tags the document had when this change was first applied. If another
    write gets in before it is saved, only what the person added and removed is applied to the newer
    copy, so a tag somebody else added in between stays.
    """
    first = {}

    def change(document):
        current = _tags(document)
        names = {normalize_tag(tag) for tag in current}
        if not first:
            wanted = {normalize_tag(tag) for tag in tags}
            first.update(added=[tag for tag in tags if tag not in names], removed=names - wanted)
            result = list(tags)
        else:
            result = [tag for tag in current if normalize_tag(tag) not in first["removed"]]
            result.extend(tag for tag in first["added"] if tag not in names)
        return _person_change(
            document, result, added=first["added"], removed_tags=first["removed"], user_id=user_id,
        )
    return change


def file_sync_tags(source_id, tags):
    """File Sync gives a document the tags of its source.

    It adds the tags that are missing, except those a person removed. It removes a tag its source no
    longer gives only when this source is the only one recorded as having added it.
    """
    def change(document):
        entries, removed = _records(document)
        current = _tags(document)
        present = {normalize_tag(tag) for tag in current}
        for tag in tags:
            if tag in removed:
                continue
            if tag not in present:
                entries[tag] = {SOURCE_FILE_SYNC: [source_id]}
            elif set(entries.get(tag, {})) == {SOURCE_FILE_SYNC} and source_id not in entries[tag][SOURCE_FILE_SYNC]:
                # Two sources give the same tag, so it stays until neither does.
                entries[tag] = {SOURCE_FILE_SYNC: [*entries[tag][SOURCE_FILE_SYNC], source_id]}
        dropped = set()
        for tag in present - set(tags):
            entry = entries.get(tag, {})
            sources = entry.get(SOURCE_FILE_SYNC)
            if not sources or source_id not in sources:
                continue
            remaining = [source for source in sources if source != source_id]
            entry = {name: value for name, value in entry.items() if name != SOURCE_FILE_SYNC}
            if remaining:
                entry[SOURCE_FILE_SYNC] = remaining
            if entry:
                entries[tag] = entry
            else:
                dropped.add(tag)
        result = [tag for tag in current if normalize_tag(tag) not in dropped]
        result.extend(tag for tag in tags if tag not in present and tag not in removed)
        return _changes(document, result, entries, removed)
    return change


def workflow_tags(tags, *, workflow_id, task_id, run_id, why):
    """A workflow adds the tags it chose for a document.

    It only adds. A tag a person removed isn't put back. A tag that is there because File Sync gave it is
    also recorded as the workflow's, so it stays when the source stops giving it.
    """
    def change(document):
        entries, removed = _records(document)
        current = _tags(document)
        present = {normalize_tag(tag) for tag in current}
        added = [tag for tag in dict.fromkeys(tags) if tag not in present and tag not in removed]
        stamp = {
            "workflow_id": workflow_id, "task_id": task_id, "run_id": run_id, "why": why,
            "at": datetime.now(timezone.utc).isoformat(),
        }
        for tag in tags:
            if tag in added or set(entries.get(tag, {})) == {SOURCE_FILE_SYNC}:
                entries.setdefault(tag, {})[SOURCE_WORKFLOW] = stamp
        return _changes(document, [*current, *added], entries, removed)
    return change


def workflow_added_tags(document):
    """The document's tags that a workflow added, in their order. This much is safe to show in a list."""
    entries, _removed = _records(document)
    return [tag for tag in _tags(document) if SOURCE_WORKFLOW in entries.get(normalize_tag(tag), {})]


def carried_tag_sources(document):
    """The record a new version of the document starts with, or an empty dict."""
    return dict(_mapping(document.get(TAG_SOURCES_FIELD)))
