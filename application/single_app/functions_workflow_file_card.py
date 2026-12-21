# functions_workflow_file_card.py
"""The public card of a file a workflow run published, shared by file tasks and Merge tasks."""


def workflow_file_card(artifact, conversation_id, *, capability, output_format, summary, row_count=None,
                       profile=None):
    """The public card of a file a workflow run published; file tasks and Merge tasks share it (from 1.0.213).

    ``artifact`` is the publisher's address (``artifact_message_id`` and ``file_name``). The card
    names the run's conversation, so the chat that asked can show it and authorize every read
    against the file's binding.
    """
    # The export module holds the public card shape; it loads only when a file was made.
    from functions_generated_file_exports import build_generated_file_artifact_metadata

    card = build_generated_file_artifact_metadata(
        {'file_name': artifact['file_name'], 'output_format': output_format, 'capability': capability,
         'summary': summary, **({'row_count': row_count} if isinstance(row_count, int) else {})},
        {'message': {'id': artifact['artifact_message_id'], 'file_name': artifact['file_name']}},
        conversation_id,
    )
    if not card:
        raise ValueError('The workflow file could not be attached to the run.')
    card.update(suppress_assistant_text=False, source_kind='workflow_saved_output')
    if profile:
        card['profile'] = profile
    return card
