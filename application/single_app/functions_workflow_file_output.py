# functions_workflow_file_output.py
"""The ``file_output`` of a file task: its checked fields and the render request they make.

The workflow definition and its flow compiler check a file task with these rules.
``functions_workflow_deliverables`` reports what a run delivered, with chat's own delivered check,
which is above the definition; the rules therefore sit below both. Everything here is pure.
"""

import re

from functions_generated_export_contracts import GeneratedFileExportError, GeneratedFileExportRequest
from functions_generated_export_registry import (
    GENERATED_FILE_EXPORT_REGISTRY,
    WORKFLOW_FILE_DOCUMENT_PROFILES,
    resolve_generated_file_export_format,
)
from functions_workflow_definition_contract import WorkflowDefinitionError


WORKFLOW_FILE_OUTPUT_FIELDS = frozenset({'deliverable', 'output_format', 'profile', 'title', 'sheet_name', 'columns'})
# The node output kind a file task binds, and the registry source kinds it may be read as.
WORKFLOW_FILE_INPUT_KINDS = {
    'records': ('records',),
    'text': ('markdown', 'text'),
    'json': ('structured_value',),
}
WORKFLOW_DELIVERABLE_ID_PATTERN = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,63}\Z')
WORKFLOW_DELIVERABLE_DESCRIPTION_MAX_LENGTH = 300
WORKFLOW_FILE_TITLE_MAX_LENGTH = 200
WORKFLOW_FILE_MAX_COLUMNS = 200


def _registry_entry(output_format):
    return next((entry for entry in GENERATED_FILE_EXPORT_REGISTRY if output_format in entry.aliases), None)


def _text(value, label, *, maximum, required=True):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise WorkflowDefinitionError(f'{label} must be text of 1 to {maximum} characters.')
    return value.strip()


def normalize_workflow_file_output(value):
    """Return a checked ``file_output``, or raise ``WorkflowDefinitionError``.

    The format is stored as its canonical registry id. Whether the profile reads the task's input
    kind is checked by ``workflow_file_source_kind`` when the flow is compiled.
    """
    if not isinstance(value, dict) or value.keys() - WORKFLOW_FILE_OUTPUT_FIELDS:
        raise WorkflowDefinitionError(
            'A file output has deliverable, output_format and profile, and optionally title, sheet_name and columns.',
        )
    deliverable = value.get('deliverable')
    if not isinstance(deliverable, dict) or deliverable.keys() != {'id', 'description'}:
        raise WorkflowDefinitionError('A file output names its deliverable as {"id", "description"}.')
    if not isinstance(deliverable['id'], str) or not WORKFLOW_DELIVERABLE_ID_PATTERN.fullmatch(deliverable['id']):
        raise WorkflowDefinitionError('A deliverable id is a letter followed by up to 63 letters, digits, - or _.')
    description = _text(
        deliverable['description'], 'A deliverable description', maximum=WORKFLOW_DELIVERABLE_DESCRIPTION_MAX_LENGTH,
    )
    entry = _registry_entry(value.get('output_format')) if isinstance(value.get('output_format'), str) else None
    if entry is None:
        raise WorkflowDefinitionError('Choose a file format the generated-file registry supports.')
    profile = next((item for item in entry.profiles if item.profile == value.get('profile')), None)
    if profile is None:
        supported = [item.profile for item in entry.profiles if item.profile not in WORKFLOW_FILE_DOCUMENT_PROFILES]
        raise WorkflowDefinitionError(f'Choose a {entry.format_id} profile: {", ".join(supported)}.')
    if profile.profile in WORKFLOW_FILE_DOCUMENT_PROFILES:
        raise WorkflowDefinitionError(
            'A workflow file is made from the run\'s own results, so it cannot use a profile that reads '
            'workspace documents.',
        )
    normalized = {
        'deliverable': {'id': deliverable['id'], 'description': description},
        'output_format': entry.format_id,
        'profile': profile.profile,
    }
    if value.get('title') is not None:
        normalized['title'] = _text(value['title'], 'A file title', maximum=WORKFLOW_FILE_TITLE_MAX_LENGTH)
    if value.get('sheet_name') is not None:
        normalized['sheet_name'] = _text(value['sheet_name'], 'A sheet name', maximum=31)
    if value.get('columns') is not None:
        columns = value['columns']
        if (
            not isinstance(columns, list) or not 1 <= len(columns) <= WORKFLOW_FILE_MAX_COLUMNS
            or not all(isinstance(column, str) and column.strip() for column in columns)
            or len(set(columns)) != len(columns)
        ):
            raise WorkflowDefinitionError(
                f'File columns are 1 to {WORKFLOW_FILE_MAX_COLUMNS} distinct, nonempty column names.',
            )
        normalized['columns'] = list(columns)
    # Each profile takes its own options; one it does not take is refused here, not at render time.
    accepted = tuple(profile.required_options) + tuple(profile.optional_options)
    given = [name for name in ('title', 'sheet_name', 'columns') if name in normalized]
    refused = [name for name in given if name not in accepted]
    missing = [name for name in profile.required_options if name not in normalized]
    if refused or missing:
        raise WorkflowDefinitionError(
            f'A {entry.format_id} file with profile {profile.profile} takes '
            f'{", ".join(accepted) if accepted else "no options"}'
            f'{"; it requires " + ", ".join(profile.required_options) if profile.required_options else ""}.',
        )
    workflow_file_request(normalized)
    return normalized


def workflow_file_request(file_output):
    """The registry request a file task renders with."""
    return GeneratedFileExportRequest(
        file_output['output_format'], file_output['profile'],
        columns=tuple(file_output['columns']) if 'columns' in file_output else None,
        title=file_output.get('title'), sheet_name=file_output.get('sheet_name'),
    )


def workflow_file_source_kind(file_output, input_kind):
    """The registry source kind a file task reads its ``input_kind`` node output as.

    Raises ``WorkflowDefinitionError`` when the profile cannot read that kind or refuses the
    options. A text output is read as Markdown where the profile accepts it.
    """
    entry = _registry_entry(file_output['output_format'])
    profile = next(item for item in entry.profiles if item.profile == file_output['profile'])
    kind = next((kind for kind in WORKFLOW_FILE_INPUT_KINDS.get(input_kind, ()) if kind in profile.source_kinds), None)
    if kind is None:
        readable = [name for name, kinds in WORKFLOW_FILE_INPUT_KINDS.items() if set(kinds) & set(profile.source_kinds)]
        raise WorkflowDefinitionError(
            f'A {entry.format_id} file with profile {profile.profile} is made from a '
            f'{" or ".join(readable) or "different"} input, not {input_kind}.',
        )
    try:
        resolve_generated_file_export_format(workflow_file_request(file_output), kind)
    except GeneratedFileExportError as exc:
        raise WorkflowDefinitionError(f'The file options do not match profile {profile.profile}.') from exc
    return kind
