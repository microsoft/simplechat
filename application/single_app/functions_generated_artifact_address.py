# functions_generated_artifact_address.py
"""
The address of a generated chat artifact.

``functions_workflow_artifacts`` names a chat artifact by this address, and
``functions_generated_artifact_sources`` authorizes a saved workflow output through
``functions_workflow_artifacts``, so the address sits below both.
"""

import uuid


def generated_chat_artifact_address(owner_id, conversation_id, file_name, idempotency_key, blob_container):
    suffix = uuid.uuid5(
        uuid.NAMESPACE_URL, f"simplechat-generated-artifact:{conversation_id}:{idempotency_key}",
    ).hex if idempotency_key else uuid.uuid4().hex
    message_id = f"{conversation_id}_generated_file_{suffix}"
    return {
        "conversation_id": conversation_id, "artifact_message_id": message_id,
        "file_name": file_name, "blob_container": blob_container,
        "blob_path": f"{owner_id}/{conversation_id}/generated/{message_id}/{file_name}",
    }
