# Document Version Hashes

## Overview

Each new version of a workspace document keeps a receipt: the SHA-256 hash of the file as it arrived, its size, who brought it in, when, and how. The documents list shows every version of a document, not only the current one. It works in personal, group and public workspaces.

**Version implemented: 1.0.384**

**Dependencies:** Azure Cosmos DB, the React interface.

## Technical specifications

### The receipt

`create_document` stores `version_receipt` in the same write that creates the version.

| Field | Meaning |
| --- | --- |
| `schema` | `1` |
| `sha256` | Hash of the exact bytes received. Absent when they could not be read |
| `size_bytes` | Size of those bytes. Absent when it is not known |
| `received_at` | When the version was created, in UTC |
| `received_by_user_id` | The person who brought it in. For file sync, the person the source belongs to |
| `received_by_display_name` | Their name at that time, when it is known |
| `arrival` | `upload`, `file_sync`, `chat`, `generated` or `workflow` |

The file is read once, in 1 MB blocks. An XML schema, or a generated file being published, already has a checked hash, so that one is used.

A receipt never changes. `update_document` refuses the field, and hashes are not calculated again from stored files.

### Versions without a hash

Versions added while the setting is off show **Not recorded**. They are not hashed later: a hash calculated from the stored file says what is stored now, not what arrived.

### API

The version routes return `version_receipt` for each version:

- `GET /api/documents/<document_id>/versions`
- `GET /api/group_documents/<document_id>/versions`
- `GET /api/public-workspaces/<workspace_id>/documents/<document_id>/versions`

Access is unchanged. Anyone who can see a version can see its receipt, including the name of the person who added it. A version that is held, or waiting for approval, returns no receipt.

### Configuration

`enable_document_version_hashes`, off by default: **Hash each document version and show every version**, in Admin Settings under Data Lifecycle.

### Files

- `functions_document_version_receipt.py`: hashing and the receipt
- `functions_documents.py`: `create_document`, `update_document`, `get_document_versions`
- `application/v2_ui/src/components/documents/DocumentVersionList.tsx`: the version list
- `application/v2_ui/src/lib/documentVersionReceipt.ts`: reading a receipt

## Usage

1. Turn on **Hash each document version and show every version**.
2. In a workspace's documents list, select the arrow beside a document to see its versions. **Version history** in the details pane shows the same list.
3. Use the copy button beside a hash to compare it with the original file. In PowerShell, `Get-FileHash <file>` gives the same value in capital letters.

## Testing and validation

- `functional_tests/test_document_version_receipt.py`: the receipt in all three workspace types, the setting, failures, and a list of every caller of `create_document`
- `functional_tests/test_v2_document_version_receipt_logic.mjs`: how the interface reads a receipt
- `ui_tests/test_v2_document_versions.py`: the version list in the browser

### Limitations

- An older version can't be opened or downloaded from the list.
- Deleting a version deletes its receipt.
- A file generated in SimpleChat is hashed as it was saved to the workspace.
