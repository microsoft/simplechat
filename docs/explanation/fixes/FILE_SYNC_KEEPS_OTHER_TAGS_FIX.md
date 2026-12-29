# File Sync keeps tags it didn't add

Fixed in version: 1.0.492

Related issue: microsoft/simplechat#2040

## The problem

Three things could lose a document's tags:

1. **File Sync replaced them.** On every sync, a synced document's tags were set to exactly the tags of
   its source. Tags added by a person were removed. The same happened when a changed file became a
   new version of the document.
2. **Two changes at once.** In personal and public workspaces a tag change was saved over whatever the
   document had become in the meantime, so one of two changes made at the same moment was lost. In
   group workspaces the second one failed.
3. **Processing.** In personal and public workspaces, saving a document's processing status also put
   back the tags it had read a moment earlier.

## What changed

### One way to save tags

`save_document_tags` in `functions_document_tagging.py` is now the only way that people and File Sync
change the tags of a stored document, in all three kinds of workspace. It reads the document, applies
the change and saves only if nobody saved the document in between. If somebody did, it reads the
newer copy and applies the change to that, up to four times.

```mermaid
flowchart LR
    A[Read the document] --> B[Apply the tag change]
    B --> C{Still the same copy?}
    C -- Yes --> D[Save and queue the search update]
    C -- No --> A
```

A change that would leave the tags as they are writes nothing.

### Who added a tag

`tag_sources` on the document records who added each tag from now on, and which tags a person removed
from a synced document. It is server-only: document responses leave it out. The rules are in
`functions_document_tag_sources.py`.

| What happens | Result |
| --- | --- |
| File Sync finds a tag of its source missing | It adds the tag |
| A person removed a tag of the source | File Sync doesn't put it back, until a person adds it again |
| The source stops giving a tag that only it added | File Sync removes the tag |
| A person, or another source, also added that tag | The tag stays |
| A person saves the edit form with the tags as they were | Nothing changes about who added them |
| A person renames a tag of the source | The new name stays, and the old one doesn't come back |
| A changed file becomes a new version | The tags and the record are carried over, then the source's tags are merged |

### Documents tagged before this version

They have no record of who added their tags. File Sync treats each of those tags as somebody's own. The
first sync adds the source's missing tags and removes nothing, and later syncs remove only tags that
File Sync is recorded as having added. If a source's tags change later, a tag it gave before the
upgrade therefore stays until a person removes it.

A sync writes nothing to a document that already has its tags, so upgrading doesn't make synced
documents look recently updated.

## Files

- `functions_document_tag_sources.py`, `functions_document_tagging.py` (new)
- `functions_documents.py`, `functions_document_revisions.py`: the conditional save, and carrying the
  record to a new version
- `functions_file_sync.py`
- `functions_group_document_management.py`, `functions_public_document_management.py`
- `route_backend_documents.py`, `route_backend_group_documents.py`, `route_backend_public_documents.py`
- `content_screening/access.py`: leaves `tag_sources` out of responses

## Tests

`functional_tests/test_document_tag_write_path.py` runs the real save and search update in personal,
group and public workspaces: two writers at once, tags a person removed, changed source tags, tags that
both added, two sources, new versions, documents from before this version, and that every change
reaches the search chunks.

## Limits

- Saving the whole tag list from the edit form still removes a tag that was added after the form was
  opened and before it was saved.
- In personal and public workspaces, a processing update that is saved in the same few milliseconds as
  a tag change can still win.
