# functions_document_actions.py
"""Shared helpers for backend document actions."""

import copy

from functions_document_action_defaults import (
    CHAT_DOCUMENT_ANALYSIS_MAX_DOCUMENTS,
    DEFAULT_DOCUMENT_ACTION_CAPABILITIES,
    DOCUMENT_ACTION_TYPE_ANALYZE,
    DOCUMENT_ACTION_TYPE_COMPARISON,
    DOCUMENT_ACTION_TYPE_MERGE,
    MERGE_CHAT_DEFAULT_MAX_DOCUMENTS,
    MERGE_CHAT_DEFAULT_MAX_ROWS,
    MERGE_KIND_DOCX,
    MERGE_KIND_EXTENSIONS,
    MERGE_KIND_PDF,
    MERGE_KIND_PPTX,
    MERGE_KIND_TABULAR,
    MERGE_KIND_WORKBOOK,
    MERGE_WORKFLOW_DEFAULT_MAX_DOCUMENTS,
    MERGE_WORKFLOW_DEFAULT_MAX_ROWS,
    WORKFLOW_DOCUMENT_ANALYSIS_MAX_DOCUMENTS,
    get_default_document_action_capabilities,
)
from functions_document_analysis import normalize_document_analysis_targets
from functions_document_analysis_results import normalize_analysis_options
from search_scope_utils import normalize_search_id_list
from functions_workflow_tagging_policy import (
    TaggingContractError, documents_per_run, normalize_tagging, tagging_enabled,
)
from functions_workflow_document_selection import (
    MAX_RECENT_WINDOW_MINUTES, WINDOW_ROLLING, normalize_document_selection, selection_window_minutes,
)

# The names other modules import from here, including those defined in functions_document_action_defaults.
__all__ = [
    "CHAT_DOCUMENT_ANALYSIS_MAX_DOCUMENTS",
    "DEFAULT_DOCUMENT_ACTION_CAPABILITIES",
    "DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES",
    "DOCUMENT_ACTION_ANALYSIS_MODE_COMBINED",
    "DOCUMENT_ACTION_ANALYSIS_MODE_PER_DOCUMENT",
    "DOCUMENT_ACTION_CONTEXT_CHAT",
    "DOCUMENT_ACTION_CONTEXT_WORKFLOW",
    "DOCUMENT_ACTION_LIMIT_BOUNDS",
    "DOCUMENT_ACTION_TARGET_MODE_ALL",
    "DOCUMENT_ACTION_TARGET_MODE_RECENT",
    "DOCUMENT_ACTION_TARGET_MODE_SELECTED",
    "DOCUMENT_ACTION_TYPES_WITH_PAYLOAD_SUPPORT",
    "DOCUMENT_ACTION_TYPE_ANALYZE",
    "DOCUMENT_ACTION_TYPE_CHOOSE",
    "DOCUMENT_ACTION_TYPE_COMPARISON",
    "DOCUMENT_ACTION_TYPE_MERGE",
    "DOCUMENT_ACTION_TYPE_NONE",
    "DOCUMENT_ACTION_TYPE_SEARCH",
    "DOCUMENT_ACTION_TYPE_TAG",
    "MERGE_CHAT_DEFAULT_MAX_DOCUMENTS",
    "MERGE_CHAT_DEFAULT_MAX_ROWS",
    "MERGE_DEFAULT_RECENT_WINDOW_MINUTES",
    "MERGE_KINDS",
    "MERGE_KINDS_AVAILABLE",
    "MERGE_KIND_DOCX",
    "MERGE_KIND_EXTENSIONS",
    "MERGE_KIND_LABELS",
    "MERGE_KIND_OPTION_KEYS",
    "MERGE_KIND_OUTPUT_FORMATS",
    "MERGE_KIND_PDF",
    "MERGE_KIND_PPTX",
    "MERGE_KIND_TABULAR",
    "MERGE_KIND_WORKBOOK",
    "MERGE_OUTPUT_FILE_NAME_MAX_CHARS",
    "MERGE_ROW_LIMIT_BOUNDS",
    "MERGE_TARGET_MODES",
    "MERGE_TARGET_MODE_CHANGED",
    "MERGE_WORKFLOW_DEFAULT_MAX_DOCUMENTS",
    "MERGE_WORKFLOW_DEFAULT_MAX_ROWS",
    "MergeActionError",
    "VALID_DOCUMENT_ACTION_ANALYSIS_MODES",
    "VALID_DOCUMENT_ACTION_TARGET_MODES",
    "VALID_DOCUMENT_ACTION_TYPES",
    "WORKFLOW_DOCUMENT_ANALYSIS_MAX_DOCUMENTS",
    "build_analyze_config",
    "get_default_document_action_capabilities",
    "get_document_action_capability",
    "get_document_action_config",
    "get_document_action_max_documents",
    "get_document_action_max_documents_by_type",
    "get_document_action_max_rows",
    "get_enabled_document_action_types",
    "get_workflow_document_selection_limit",
    "is_document_action_enabled",
    "normalize_document_action_analysis_mode",
    "normalize_document_action_capabilities",
    "normalize_document_action_config",
    "normalize_document_action_target_mode",
    "normalize_document_action_type",
    "normalize_merge_output_file_name",
    "normalize_recent_document_window_minutes",
]


DOCUMENT_ACTION_TYPE_NONE = 'none'
DOCUMENT_ACTION_TYPE_SEARCH = 'search'
DOCUMENT_ACTION_TYPE_CHOOSE = 'choose'
DOCUMENT_ACTION_TYPE_TAG = 'tag'
DOCUMENT_ACTION_ANALYSIS_MODE_COMBINED = 'combined'
DOCUMENT_ACTION_ANALYSIS_MODE_PER_DOCUMENT = 'per_document'
DOCUMENT_ACTION_TARGET_MODE_ALL = 'all'
DOCUMENT_ACTION_TARGET_MODE_SELECTED = 'selected'
DOCUMENT_ACTION_TARGET_MODE_RECENT = 'recent'
DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES = 10
VALID_DOCUMENT_ACTION_ANALYSIS_MODES = {
    DOCUMENT_ACTION_ANALYSIS_MODE_COMBINED,
    DOCUMENT_ACTION_ANALYSIS_MODE_PER_DOCUMENT,
}
VALID_DOCUMENT_ACTION_TARGET_MODES = {
    DOCUMENT_ACTION_TARGET_MODE_ALL,
    DOCUMENT_ACTION_TARGET_MODE_SELECTED,
    DOCUMENT_ACTION_TARGET_MODE_RECENT,
}
DOCUMENT_ACTION_CONTEXT_CHAT = 'chat'
DOCUMENT_ACTION_CONTEXT_WORKFLOW = 'workflow'
VALID_DOCUMENT_ACTION_TYPES = {
    DOCUMENT_ACTION_TYPE_NONE,
    DOCUMENT_ACTION_TYPE_SEARCH,
    DOCUMENT_ACTION_TYPE_ANALYZE,
    DOCUMENT_ACTION_TYPE_COMPARISON,
    DOCUMENT_ACTION_TYPE_MERGE,
    DOCUMENT_ACTION_TYPE_CHOOSE,
    DOCUMENT_ACTION_TYPE_TAG,
}
DOCUMENT_ACTION_LIMIT_BOUNDS = {
    DOCUMENT_ACTION_CONTEXT_CHAT: {
        'min': 2,
        'max': 300,
    },
    DOCUMENT_ACTION_CONTEXT_WORKFLOW: {
        'min': 2,
        'max': 1000,
    },
}
# Merging is bounded by rows as well as files: a few very large files can cost more than
# many small ones. CSV exports allow at most 1,000,000 records.
MERGE_ROW_LIMIT_BOUNDS = {'min': 1000, 'max': 1_000_000}
# Classic chat and its document-action payloads only know Analyze and Comparison. Merge is
# reached through V2 orchestration and workflow tasks, so it is never offered to a caller
# that does not ask for it explicitly.
DOCUMENT_ACTION_TYPES_WITH_PAYLOAD_SUPPORT = (
    DOCUMENT_ACTION_TYPE_ANALYZE,
    DOCUMENT_ACTION_TYPE_COMPARISON,
)

MERGE_KINDS = (MERGE_KIND_TABULAR, MERGE_KIND_WORKBOOK, MERGE_KIND_PDF, MERGE_KIND_DOCX, MERGE_KIND_PPTX)
MERGE_KINDS_AVAILABLE = MERGE_KINDS
MERGE_KIND_LABELS = {
    MERGE_KIND_TABULAR: 'spreadsheet',
    MERGE_KIND_WORKBOOK: 'workbook',
    MERGE_KIND_PDF: 'PDF',
    MERGE_KIND_DOCX: 'Word',
    MERGE_KIND_PPTX: 'PowerPoint',
}
MERGE_KIND_OUTPUT_FORMATS = {
    MERGE_KIND_TABULAR: ('csv', 'xlsx'),
    MERGE_KIND_WORKBOOK: ('xlsx',),
    MERGE_KIND_PDF: ('pdf',),
    MERGE_KIND_DOCX: ('docx',),
    MERGE_KIND_PPTX: ('pptx',),
}
MERGE_KIND_OPTION_KEYS = {
    MERGE_KIND_TABULAR: (
        'schema_policy', 'columns', 'column_aliases', 'sheet', 'sheets', 'header_row',
        'include_source_column', 'source_column_name', 'on_incompatible', 'dedupe',
        'dedupe_columns', 'dedupe_keep', 'sort_by',
    ),
    MERGE_KIND_WORKBOOK: ('sheets', 'sheet'),
    MERGE_KIND_PDF: ('bookmarks',),
    MERGE_KIND_DOCX: ('formatting', 'page_breaks', 'source_headings'),
    MERGE_KIND_PPTX: ('formatting', 'sections'),
}
# Files are named by the user ("Changed", "All"...) or chosen from the workspace at run time.
MERGE_TARGET_MODE_CHANGED = 'changed'
MERGE_TARGET_MODES = (
    DOCUMENT_ACTION_TARGET_MODE_SELECTED,
    DOCUMENT_ACTION_TARGET_MODE_ALL,
    DOCUMENT_ACTION_TARGET_MODE_RECENT,
    MERGE_TARGET_MODE_CHANGED,
)
MERGE_DEFAULT_RECENT_WINDOW_MINUTES = 60
MERGE_OUTPUT_FILE_NAME_MAX_CHARS = 100
_MERGE_FILE_NAME_FORBIDDEN = frozenset('/\\:*?"<>|')
_MERGE_DOCUMENT_FORMATTING = ('keep_source', 'use_first')
_MERGE_SHEET_MODES = ('first', 'all')


class MergeActionError(ValueError):
    """A reviewed reason a Merge action is invalid; its text never repeats the caller's input.

    Workflow saves show it as written. Spreadsheet option errors from the merge engine stay plain
    ``ValueError``s, because they can quote column names.
    """


def normalize_document_action_type(action_type):
    normalized_type = str(action_type or DOCUMENT_ACTION_TYPE_NONE).strip().lower()
    if normalized_type not in VALID_DOCUMENT_ACTION_TYPES:
        return DOCUMENT_ACTION_TYPE_NONE
    return normalized_type


def normalize_document_action_analysis_mode(analysis_mode):
    normalized_mode = str(analysis_mode or DOCUMENT_ACTION_ANALYSIS_MODE_COMBINED).strip().lower()
    normalized_mode = normalized_mode.replace('-', '_').replace(' ', '_')
    if normalized_mode in {'each', 'for_each', 'per_file', 'per_doc', 'individual'}:
        return DOCUMENT_ACTION_ANALYSIS_MODE_PER_DOCUMENT
    if normalized_mode not in VALID_DOCUMENT_ACTION_ANALYSIS_MODES:
        return DOCUMENT_ACTION_ANALYSIS_MODE_COMBINED
    return normalized_mode


def normalize_document_action_target_mode(target_mode):
    normalized_mode = str(target_mode or DOCUMENT_ACTION_TARGET_MODE_SELECTED).strip().lower()
    normalized_mode = normalized_mode.replace('-', '_').replace(' ', '_')
    if normalized_mode in {'latest', 'new', 'new_documents', 'recent_documents'}:
        return DOCUMENT_ACTION_TARGET_MODE_RECENT
    if normalized_mode not in VALID_DOCUMENT_ACTION_TARGET_MODES:
        return DOCUMENT_ACTION_TARGET_MODE_SELECTED
    return normalized_mode


def normalize_recent_document_window_minutes(value):
    try:
        normalized_value = int(value)
    except (TypeError, ValueError):
        normalized_value = DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES
    return max(1, min(MAX_RECENT_WINDOW_MINUTES, normalized_value))


def _coerce_document_action_limit(value, default_value, execution_context):
    bounds = DOCUMENT_ACTION_LIMIT_BOUNDS.get(execution_context, DOCUMENT_ACTION_LIMIT_BOUNDS[DOCUMENT_ACTION_CONTEXT_CHAT])
    try:
        normalized_value = int(value)
    except (TypeError, ValueError):
        normalized_value = int(default_value)

    return max(bounds['min'], min(bounds['max'], normalized_value))


def _coerce_merge_row_limit(value, default_value):
    try:
        normalized_value = int(value)
    except (TypeError, ValueError):
        normalized_value = int(default_value)
    return max(MERGE_ROW_LIMIT_BOUNDS['min'], min(MERGE_ROW_LIMIT_BOUNDS['max'], normalized_value))


def normalize_document_action_capabilities(settings_or_capabilities=None):
    raw_capabilities = settings_or_capabilities
    if isinstance(settings_or_capabilities, dict) and 'document_action_capabilities' in settings_or_capabilities:
        raw_capabilities = settings_or_capabilities.get('document_action_capabilities')

    raw_capabilities = raw_capabilities if isinstance(raw_capabilities, dict) else {}
    normalized_capabilities = get_default_document_action_capabilities()

    for action_type, default_capability in normalized_capabilities.items():
        raw_capability = raw_capabilities.get(action_type)
        if not isinstance(raw_capability, dict):
            continue

        normalized_capabilities[action_type] = {
            'enabled': bool(raw_capability.get('enabled', default_capability.get('enabled', True))),
            'chat_max_documents': _coerce_document_action_limit(
                raw_capability.get('chat_max_documents'),
                default_capability.get('chat_max_documents', CHAT_DOCUMENT_ANALYSIS_MAX_DOCUMENTS),
                DOCUMENT_ACTION_CONTEXT_CHAT,
            ),
            'workflow_max_documents': _coerce_document_action_limit(
                raw_capability.get('workflow_max_documents'),
                default_capability.get('workflow_max_documents', WORKFLOW_DOCUMENT_ANALYSIS_MAX_DOCUMENTS),
                DOCUMENT_ACTION_CONTEXT_WORKFLOW,
            ),
        }
        if action_type == DOCUMENT_ACTION_TYPE_MERGE:
            normalized_capabilities[action_type].update({
                'chat_max_rows': _coerce_merge_row_limit(
                    raw_capability.get('chat_max_rows'), default_capability['chat_max_rows'],
                ),
                'workflow_max_rows': _coerce_merge_row_limit(
                    raw_capability.get('workflow_max_rows'), default_capability['workflow_max_rows'],
                ),
            })

    return normalized_capabilities


def get_document_action_capability(action_type, settings=None):
    normalized_action_type = normalize_document_action_type(action_type)
    capabilities = normalize_document_action_capabilities(settings)
    default_capabilities = get_default_document_action_capabilities()
    return capabilities.get(normalized_action_type, default_capabilities.get(normalized_action_type, {}))


def is_document_action_enabled(action_type, settings=None):
    normalized_action_type = normalize_document_action_type(action_type)
    if normalized_action_type in {DOCUMENT_ACTION_TYPE_NONE, DOCUMENT_ACTION_TYPE_SEARCH}:
        return True

    capability = get_document_action_capability(normalized_action_type, settings=settings)
    return bool(capability.get('enabled', False))


def get_enabled_document_action_types(settings=None, *, include_merge=False, include_tag=False):
    """Enabled action types for a payload owner.

    ``include_merge`` is opt-in so callers whose payloads cannot carry a merge action
    (classic chat) never accept one. ``include_tag`` is for a workflow task's own action: a runtime
    choice never tags.
    """
    enabled_action_types = {DOCUMENT_ACTION_TYPE_NONE, DOCUMENT_ACTION_TYPE_SEARCH}
    action_types = DOCUMENT_ACTION_TYPES_WITH_PAYLOAD_SUPPORT + (
        (DOCUMENT_ACTION_TYPE_MERGE,) if include_merge else ()
    )
    for action_type in action_types:
        if is_document_action_enabled(action_type, settings=settings):
            enabled_action_types.add(action_type)
    if include_tag and tagging_enabled(settings):
        enabled_action_types.add(DOCUMENT_ACTION_TYPE_TAG)
    return enabled_action_types


def get_document_action_max_rows(action_type, execution_context, settings=None):
    """The merged-row ceiling for Merge in chat or workflows; None for other actions."""
    if normalize_document_action_type(action_type) != DOCUMENT_ACTION_TYPE_MERGE:
        return None
    capability = get_document_action_capability(DOCUMENT_ACTION_TYPE_MERGE, settings=settings)
    field_name = 'workflow_max_rows' if execution_context == DOCUMENT_ACTION_CONTEXT_WORKFLOW else 'chat_max_rows'
    default_value = DEFAULT_DOCUMENT_ACTION_CAPABILITIES[DOCUMENT_ACTION_TYPE_MERGE][field_name]
    return _coerce_merge_row_limit(capability.get(field_name, default_value), default_value)


def get_document_action_max_documents(action_type, execution_context, settings=None):
    normalized_action_type = normalize_document_action_type(action_type)
    capability_action_type = DOCUMENT_ACTION_TYPE_ANALYZE if normalized_action_type == DOCUMENT_ACTION_TYPE_SEARCH else normalized_action_type
    capability = get_document_action_capability(capability_action_type, settings=settings)
    field_name = 'workflow_max_documents' if execution_context == DOCUMENT_ACTION_CONTEXT_WORKFLOW else 'chat_max_documents'
    default_capability = get_default_document_action_capabilities().get(capability_action_type, {})
    default_value = default_capability.get(field_name, CHAT_DOCUMENT_ANALYSIS_MAX_DOCUMENTS)
    return _coerce_document_action_limit(capability.get(field_name, default_value), default_value, execution_context)


def get_document_action_max_documents_by_type(execution_context, settings=None):
    return {
        DOCUMENT_ACTION_TYPE_SEARCH: get_document_action_max_documents(
            DOCUMENT_ACTION_TYPE_SEARCH,
            execution_context,
            settings=settings,
        ),
        DOCUMENT_ACTION_TYPE_ANALYZE: get_document_action_max_documents(
            DOCUMENT_ACTION_TYPE_ANALYZE,
            execution_context,
            settings=settings,
        ),
        DOCUMENT_ACTION_TYPE_COMPARISON: get_document_action_max_documents(
            DOCUMENT_ACTION_TYPE_COMPARISON,
            execution_context,
            settings=settings,
        ),
        DOCUMENT_ACTION_TYPE_MERGE: get_document_action_max_documents(
            DOCUMENT_ACTION_TYPE_MERGE,
            execution_context,
            settings=settings,
        ),
    }


def get_workflow_document_selection_limit(action_type, settings=None):
    """The same conservative input bound for preview and runtime choice."""
    if action_type == DOCUMENT_ACTION_TYPE_TAG:
        return documents_per_run(settings)
    if action_type == DOCUMENT_ACTION_TYPE_CHOOSE:
        enabled = get_enabled_document_action_types(settings=settings, include_merge=True) - {DOCUMENT_ACTION_TYPE_NONE}
        return min(get_document_action_max_documents(kind, DOCUMENT_ACTION_CONTEXT_WORKFLOW, settings=settings)
                   for kind in enabled)
    return get_document_action_max_documents(action_type, DOCUMENT_ACTION_CONTEXT_WORKFLOW, settings=settings)


def _resolve_max_documents(action_type, max_documents=None, max_documents_by_type=None):
    if isinstance(max_documents_by_type, dict):
        resolved_value = max_documents_by_type.get(action_type)
        if resolved_value is not None:
            return resolved_value
    return max_documents


def _build_document_action_disabled_message(action_type):
    if action_type == DOCUMENT_ACTION_TYPE_ANALYZE:
        return 'Document analysis is currently disabled in admin settings.'
    if action_type == DOCUMENT_ACTION_TYPE_COMPARISON:
        return 'Document comparison is currently disabled in admin settings.'
    if action_type == DOCUMENT_ACTION_TYPE_MERGE:
        return 'File merging is turned off in admin settings, or is not available here.'
    if action_type == DOCUMENT_ACTION_TYPE_TAG:
        return 'Your administrator doesn\'t currently allow workflows to tag documents.'
    return 'The selected document action is currently disabled in admin settings.'


def normalize_merge_output_file_name(value, output_format):
    """A safe base name for a merged file without its extension, or '' when none is set."""
    if value is None or value == '':
        return ''
    if not isinstance(value, str):
        raise MergeActionError('The merged file name must be text.')
    name = ' '.join(value.split())
    suffix = f'.{output_format}'
    if name.lower().endswith(suffix):
        name = name[:-len(suffix)].rstrip()
    if (
        len(name) > MERGE_OUTPUT_FILE_NAME_MAX_CHARS or name.startswith('.')
        or any(character in _MERGE_FILE_NAME_FORBIDDEN or ord(character) < 32 for character in name)
    ):
        raise MergeActionError(
            f'The merged file name must be at most {MERGE_OUTPUT_FILE_NAME_MAX_CHARS} characters, '
            'must not start with a dot, and must not contain / \\ : * ? " < > |.'
        )
    return name


def _normalize_merge_options(kind, options):
    """Kind-specific merge options with unset values dropped; rules match chat merges."""
    if options is None:
        return {}
    if not isinstance(options, dict):
        raise MergeActionError('Merge options must be an object.')
    if set(options) - set(MERGE_KIND_OPTION_KEYS[kind]):
        raise MergeActionError(
            f"Some merge options don't apply to {MERGE_KIND_LABELS[kind]} merges. Remove them."
        )
    cleaned = {key: copy.deepcopy(value) for key, value in options.items() if value is not None}
    if kind == MERGE_KIND_TABULAR:
        # The merge engine imports only the standard library and owns the spreadsheet rules.
        from functions_tabular_merge import TabularMergeError, tabular_merge_options_from_arguments

        try:
            tabular_merge_options_from_arguments(cleaned)
        except TabularMergeError as exc:
            raise ValueError(exc.message) from exc
        return cleaned
    for key in ('bookmarks', 'sections', 'page_breaks', 'source_headings'):
        if key in cleaned and type(cleaned[key]) is not bool:
            raise MergeActionError(f'The {key} merge option must be true or false.')
    if 'formatting' in cleaned and cleaned['formatting'] not in _MERGE_DOCUMENT_FORMATTING:
        raise MergeActionError('Formatting must be keep_source or use_first.')
    if 'sheets' in cleaned and cleaned['sheets'] not in _MERGE_SHEET_MODES:
        raise MergeActionError('Sheets must be first or all.')
    if 'sheet' in cleaned:
        if not isinstance(cleaned['sheet'], str) or not cleaned['sheet'].strip() or len(cleaned['sheet']) > 31:
            raise MergeActionError('A sheet name must be 1 to 31 characters.')
        if cleaned.get('sheets') == 'all':
            raise MergeActionError('Name one sheet, or read all sheets, but not both.')
    return cleaned


def _normalize_merge_action(source_action, normalized_action, max_documents=None):
    """A workflow Merge task: which files, in which order, into which kind of file."""
    kind = str(source_action.get('merge_kind') or MERGE_KIND_TABULAR).strip().lower()
    if kind not in MERGE_KINDS:
        raise MergeActionError(f"Merge kind must be one of: {', '.join(MERGE_KINDS)}.")
    if kind not in MERGE_KINDS_AVAILABLE:
        raise MergeActionError(f'Merging {MERGE_KIND_LABELS[kind]} files is not available yet.')
    target_mode = str(source_action.get('target_mode') or DOCUMENT_ACTION_TARGET_MODE_SELECTED).strip().lower()
    if target_mode not in MERGE_TARGET_MODES:
        raise MergeActionError(f"Merge files must be one of: {', '.join(MERGE_TARGET_MODES)}.")
    doc_scope = str(source_action.get('doc_scope') or 'all').strip().lower()
    if doc_scope not in {'all', 'personal', 'group', 'public'}:
        raise MergeActionError('The merge workspace scope must be all, personal, group or public.')
    resolved = bool(source_action.get('merge_targets_resolved'))
    document_ids = normalize_search_id_list(source_action.get('document_ids'))
    if target_mode == DOCUMENT_ACTION_TARGET_MODE_SELECTED:
        if len(document_ids) < 2:
            raise MergeActionError('Select at least two files to merge.')
        if max_documents is not None and len(document_ids) > max_documents:
            raise MergeActionError(f'A merge supports up to {max_documents} files at a time.')
    elif not resolved:
        # Files found at run time are never stored with the task.
        document_ids = []
    # Files a run found are counted by the merge itself, which names the count and the limit.
    output_formats = MERGE_KIND_OUTPUT_FORMATS[kind]
    output_format = str(source_action.get('output_format') or output_formats[0]).strip().lower()
    if output_format not in output_formats:
        raise MergeActionError(
            f"A {MERGE_KIND_LABELS[kind]} merge creates "
            f"{' or '.join(value.upper() for value in output_formats)} files."
        )
    normalized_action.update({
        'merge_kind': kind,
        'target_mode': target_mode,
        'doc_scope': doc_scope,
        'active_group_ids': normalize_search_id_list(source_action.get('active_group_ids')),
        'active_public_workspace_id': normalize_search_id_list(source_action.get('active_public_workspace_id')),
        'document_ids': document_ids,
        'output_format': output_format,
        'merge_options': _normalize_merge_options(kind, source_action.get('merge_options')),
    })
    if target_mode == DOCUMENT_ACTION_TARGET_MODE_RECENT:
        window = source_action.get('recent_window_minutes')
        normalized_action['recent_window_minutes'] = normalize_recent_document_window_minutes(
            MERGE_DEFAULT_RECENT_WINDOW_MINUTES if window is None else window,
        )
    file_name = normalize_merge_output_file_name(source_action.get('output_file_name'), output_format)
    if file_name:
        normalized_action['output_file_name'] = file_name
    if resolved:
        normalized_action['merge_targets_resolved'] = True
    return normalized_action


def _build_analyze_action(legacy_analyze=None):
    legacy_analyze = legacy_analyze if isinstance(legacy_analyze, dict) else {}
    if not legacy_analyze.get('enabled'):
        return {}

    return {
        'type': DOCUMENT_ACTION_TYPE_ANALYZE,
        'doc_scope': legacy_analyze.get('doc_scope', 'all'),
        'active_group_ids': legacy_analyze.get('active_group_ids'),
        'active_public_workspace_id': legacy_analyze.get('active_public_workspace_id'),
        'window_unit': legacy_analyze.get('window_unit'),
        'window_size': legacy_analyze.get('window_size'),
        'window_percent': legacy_analyze.get('window_percent'),
        'max_retries_per_window': legacy_analyze.get('max_retries_per_window'),
        'document_ids': legacy_analyze.get('document_ids'),
        'analysis_mode': legacy_analyze.get('analysis_mode'),
        'target_mode': legacy_analyze.get('target_mode'),
        'recent_window_minutes': legacy_analyze.get('recent_window_minutes'),
        **({
            'analysis_options': legacy_analyze.get('analysis_options'),
            'transformation_spec': legacy_analyze.get('transformation_spec'),
        } if 'analysis_options' in legacy_analyze or 'transformation_spec' in legacy_analyze else {}),
    }


def _normalize_tag_action(source_action, normalized_action):
    """A task that tags the documents it selects. It always reads them by the date they were added."""
    selection = normalized_action.get('document_selection')
    if selection is None:
        raise TaggingContractError('tagging_selection_missing', 'Choose which documents this task should tag.')
    if selection.get('time_basis', 'added') != 'added':
        # Tagging updates a document, so reading by update date would bring the task's own work back.
        raise TaggingContractError(
            'tagging_time_basis_not_allowed', 'A task that tags documents reads them by the date they were added.',
        )
    selection['time_basis'] = 'added'
    normalized_action.update({
        'target_mode': DOCUMENT_ACTION_TARGET_MODE_RECENT,
        'recent_window_minutes': source_action['recent_window_minutes'],
        'doc_scope': source_action['doc_scope'],
        'active_group_ids': normalize_search_id_list(source_action['active_group_ids']),
        'active_public_workspace_id': normalize_search_id_list(source_action['active_public_workspace_id']),
        'tagging': normalize_tagging(source_action.get('tagging')),
    })
    return normalized_action


def normalize_document_action_config(
    action_payload=None,
    existing_action=None,
    legacy_analyze=None,
    max_documents=None,
    max_documents_by_type=None,
    allowed_action_types=None,
    allow_runtime_choice=False,
):
    action_payload = action_payload if isinstance(action_payload, dict) else {}
    existing_action = existing_action if isinstance(existing_action, dict) else {}
    source_action = action_payload or existing_action or _build_analyze_action(legacy_analyze)
    action_type = normalize_document_action_type(source_action.get('type'))

    normalized_action = {
        'type': action_type,
        'doc_scope': 'all',
        'active_group_ids': [],
        'active_public_workspace_id': [],
        'window_unit': 'pages',
        'window_size': None,
        'window_percent': None,
        'max_retries_per_window': 1,
        'document_ids': [],
        'left_document_id': '',
        'right_document_ids': [],
        'analysis_mode': DOCUMENT_ACTION_ANALYSIS_MODE_COMBINED,
        'target_mode': DOCUMENT_ACTION_TARGET_MODE_SELECTED,
        'recent_window_minutes': DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES,
    }
    if 'document_selection' in source_action:
        if source_action.get('target_mode') != DOCUMENT_ACTION_TARGET_MODE_RECENT or action_type == DOCUMENT_ACTION_TYPE_NONE:
            raise ValueError('Document selection requires the Recent documents target mode.')
        selection = normalize_document_selection(source_action['document_selection'])
        window_minutes = selection_window_minutes(selection, source_action.get('recent_window_minutes'))
        if (selection.get('window') or {}).get('kind') == WINDOW_ROLLING:
            # A rolling window is stored in the one form every reader and editor already knows.
            del selection['window']
        normalized_action['document_selection'] = selection
        source_action = dict(source_action)
        scopes = selection['scopes']
        kinds = {scope['scope_type'] for scope in scopes}
        source_action.update({
            'recent_window_minutes': window_minutes,
            'doc_scope': next(iter(kinds)) if len(kinds) == 1 else 'all',
            'active_group_ids': [scope['scope_id'] for scope in scopes if scope['scope_type'] == 'group'],
            'active_public_workspace_id': [scope['scope_id'] for scope in scopes if scope['scope_type'] == 'public'],
        })
    if action_type == DOCUMENT_ACTION_TYPE_NONE:
        return normalized_action
    if action_type == DOCUMENT_ACTION_TYPE_CHOOSE:
        # Workflow-only, opt-in, closed source contract. Never becomes broad relevance Search.
        if not allow_runtime_choice:
            raise ValueError('Runtime document action choice is available only in workflows.')
        if allowed_action_types is not None and DOCUMENT_ACTION_TYPE_MERGE not in allowed_action_types and not (
            DOCUMENT_ACTION_TYPE_ANALYZE in allowed_action_types or DOCUMENT_ACTION_TYPE_COMPARISON in allowed_action_types
            or DOCUMENT_ACTION_TYPE_SEARCH in allowed_action_types
        ):
            raise ValueError('No document action is available for runtime choice.')
        mode = source_action.get('target_mode')
        if mode not in ('selected', 'recent') or (mode == 'recent' and 'document_selection' not in normalized_action):
            raise ValueError('Runtime choice requires selected documents or guided recent criteria.')
        sources = source_action.get('document_sources')
        if mode == 'selected':
            if not isinstance(sources, list) or not 1 <= len(sources) <= 50:
                raise ValueError('Select between 1 and 50 documents for runtime choice.')
            ids = []
            for entry in sources:
                if not isinstance(entry, dict) or entry.keys() - {'scope_type', 'scope_id', 'document_id'}:
                    raise ValueError('Review the selected document workspaces.')
                normalize_document_selection({'scopes': [{key: value for key, value in entry.items() if key != 'document_id'}],
                                              'filters': {'operator': 'and', 'conditions': []}, 'on_empty': 'report'})
                identity = entry.get('document_id')
                if not isinstance(identity, str) or not identity.strip() or identity != identity.strip() or len(identity) > 256 or identity in ids:
                    raise ValueError('Choose unique available documents for runtime choice.')
                ids.append(identity)
            if source_action.get('document_ids') != ids:
                raise ValueError('Selected document sources must match the selected documents.')
            normalized_action['document_sources'] = copy.deepcopy(sources)
            normalized_action['document_ids'] = ids
        normalized_action.update({
            'target_mode': mode,
            'recent_window_minutes': source_action.get('recent_window_minutes', DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES),
            'doc_scope': source_action.get('doc_scope', 'all'),
            'active_group_ids': normalize_search_id_list(source_action.get('active_group_ids')),
            'active_public_workspace_id': normalize_search_id_list(source_action.get('active_public_workspace_id')),
        })
        if any(key in source_action for key in ('merge_kind', 'output_format', 'output_file_name', 'merge_options')):
            if not source_action.get('merge_kind') or not source_action.get('output_format'):
                raise MergeActionError('Runtime Merge needs an explicit file kind and output format.')
            merge = _normalize_merge_action({**source_action, 'target_mode': 'recent'}, {}, None)
            for key in ('merge_kind', 'output_format', 'output_file_name', 'merge_options'):
                if key in merge:
                    normalized_action[key] = merge[key]
        return normalized_action

    resolved_max_documents = _resolve_max_documents(
        action_type,
        max_documents=max_documents,
        max_documents_by_type=max_documents_by_type,
    )

    if action_type == DOCUMENT_ACTION_TYPE_SEARCH:
        target_mode = normalize_document_action_target_mode(source_action.get('target_mode'))
        if target_mode == DOCUMENT_ACTION_TARGET_MODE_ALL:
            raise ValueError('All Documents is exhaustive only for Analyze.')
        document_ids = normalize_search_id_list(source_action.get('document_ids'))
        if 'search_mode' in source_action:
            if source_action['search_mode'] not in ('selected', 'relevance'):
                raise ValueError('Search source must be selected documents or workspace relevance.')
            if source_action['search_mode'] == 'selected' and target_mode == 'selected' and not document_ids:
                raise ValueError('Select documents for this Search task or explicitly choose workspace relevance.')
            normalized_action['search_mode'] = source_action['search_mode']
        if resolved_max_documents is not None and len(document_ids) > resolved_max_documents:
            raise ValueError(f'Document search supports up to {resolved_max_documents} documents at a time.')

        normalized_action.update({
            'doc_scope': source_action.get('doc_scope', 'all'),
            'active_group_ids': normalize_search_id_list(source_action.get('active_group_ids')),
            'active_public_workspace_id': normalize_search_id_list(source_action.get('active_public_workspace_id')),
            'document_ids': document_ids,
            'target_mode': target_mode,
            'recent_window_minutes': normalize_recent_document_window_minutes(source_action.get('recent_window_minutes')),
        })
        if 'relevance_scopes' in source_action:
            if target_mode != 'selected' or document_ids or 'document_selection' in source_action:
                raise ValueError('Relevance workspaces cannot be combined with selected or recent documents.')
            scopes = normalize_document_selection({
                'scopes': source_action['relevance_scopes'],
                'filters': {'operator': 'and', 'conditions': []}, 'on_empty': 'report',
            })['scopes']
            normalized_action['relevance_scopes'] = scopes
        if bool(source_action.get('recent_targets_resolved')):
            normalized_action['recent_targets_resolved'] = True
        return normalized_action

    if allowed_action_types is not None:
        normalized_allowed_action_types = {
            normalize_document_action_type(allowed_action_type)
            for allowed_action_type in allowed_action_types
        }
        normalized_allowed_action_types.add(DOCUMENT_ACTION_TYPE_NONE)
        if action_type not in normalized_allowed_action_types:
            message = _build_document_action_disabled_message(action_type)
            raise MergeActionError(message) if action_type == DOCUMENT_ACTION_TYPE_MERGE else ValueError(message)

    if action_type == DOCUMENT_ACTION_TYPE_TAG:
        return _normalize_tag_action(source_action, normalized_action)

    if action_type == DOCUMENT_ACTION_TYPE_MERGE:
        return _normalize_merge_action(source_action, normalized_action, resolved_max_documents)

    if action_type == DOCUMENT_ACTION_TYPE_ANALYZE:
        if 'analysis_options' in source_action or 'transformation_spec' in source_action:
            normalized_action['analysis_options'] = normalize_analysis_options(
                source_action.get('analysis_options'), source_action.get('transformation_spec'),
            )
        target_mode = normalize_document_action_target_mode(source_action.get('target_mode'))
        if target_mode == DOCUMENT_ACTION_TARGET_MODE_ALL:
            normalized_action.update({
                'doc_scope': source_action.get('doc_scope', 'all'),
                'active_group_ids': normalize_search_id_list(source_action.get('active_group_ids')),
                'active_public_workspace_id': normalize_search_id_list(source_action.get('active_public_workspace_id')),
                'window_unit': source_action.get('window_unit') or 'pages',
                'window_size': source_action.get('window_size'),
                'window_percent': source_action.get('window_percent'),
                'max_retries_per_window': source_action.get('max_retries_per_window', 1),
                'analysis_mode': normalize_document_action_analysis_mode(source_action.get('analysis_mode')),
                'target_mode': target_mode,
            })
            return normalized_action
        recent_targets_resolved = bool(source_action.get('recent_targets_resolved'))
        if target_mode == DOCUMENT_ACTION_TARGET_MODE_RECENT and not normalize_search_id_list(source_action.get('document_ids')):
            source_action = dict(source_action)
            source_action['document_ids'] = ['__recent_document_window__']
        normalized_targets = normalize_document_analysis_targets(
            document_ids=source_action.get('document_ids'),
            doc_scope=source_action.get('doc_scope', 'all'),
            active_group_ids=source_action.get('active_group_ids'),
            active_public_workspace_id=source_action.get('active_public_workspace_id'),
            window_unit=source_action.get('window_unit'),
            window_size=source_action.get('window_size'),
            window_percent=source_action.get('window_percent'),
            max_retries_per_window=source_action.get('max_retries_per_window'),
            max_documents=resolved_max_documents,
        )
        normalized_action.update(normalized_targets)
        if target_mode == DOCUMENT_ACTION_TARGET_MODE_RECENT and normalized_action.get('document_ids') == ['__recent_document_window__']:
            normalized_action['document_ids'] = []
        normalized_action['analysis_mode'] = normalize_document_action_analysis_mode(source_action.get('analysis_mode'))
        normalized_action['target_mode'] = target_mode
        normalized_action['recent_window_minutes'] = normalize_recent_document_window_minutes(source_action.get('recent_window_minutes'))
        if recent_targets_resolved:
            normalized_action['recent_targets_resolved'] = True
        return normalized_action

    target_mode = normalize_document_action_target_mode(source_action.get('target_mode'))
    if target_mode == DOCUMENT_ACTION_TARGET_MODE_ALL:
        raise ValueError('All Documents is supported only for Analyze.')
    recent_targets_resolved = bool(source_action.get('recent_targets_resolved'))
    if target_mode == DOCUMENT_ACTION_TARGET_MODE_RECENT and not recent_targets_resolved:
        normalized_action.update({
            'doc_scope': source_action.get('doc_scope', 'all'),
            'active_group_ids': normalize_search_id_list(source_action.get('active_group_ids')),
            'active_public_workspace_id': normalize_search_id_list(source_action.get('active_public_workspace_id')),
            'target_mode': target_mode,
            'recent_window_minutes': normalize_recent_document_window_minutes(source_action.get('recent_window_minutes')),
        })
        return normalized_action

    left_candidates = normalize_search_id_list([source_action.get('left_document_id')])
    if not left_candidates:
        raise ValueError('Select one Source document for comparison.')

    left_document_id = left_candidates[0]
    right_document_ids = [
        document_id for document_id in normalize_search_id_list(source_action.get('right_document_ids'))
        if document_id != left_document_id
    ]
    if not right_document_ids:
        raise ValueError('Select one or more Target documents for comparison.')

    normalized_targets = normalize_document_analysis_targets(
        document_ids=[left_document_id, *right_document_ids],
        doc_scope=source_action.get('doc_scope', 'all'),
        active_group_ids=source_action.get('active_group_ids'),
        active_public_workspace_id=source_action.get('active_public_workspace_id'),
        window_unit=source_action.get('window_unit'),
        window_size=source_action.get('window_size'),
        window_percent=source_action.get('window_percent'),
        max_retries_per_window=source_action.get('max_retries_per_window'),
        max_documents=resolved_max_documents,
    )

    normalized_action.update(normalized_targets)
    normalized_action['left_document_id'] = left_document_id
    normalized_action['right_document_ids'] = [
        document_id for document_id in normalized_action.get('document_ids', [])
        if document_id != left_document_id
    ]
    normalized_action['target_mode'] = target_mode
    normalized_action['recent_window_minutes'] = normalize_recent_document_window_minutes(source_action.get('recent_window_minutes'))
    if recent_targets_resolved:
        normalized_action['recent_targets_resolved'] = True
    return normalized_action


def get_document_action_config(document_source, max_documents=None, max_documents_by_type=None, allowed_action_types=None,
                               allow_runtime_choice=False):
    document_source = document_source if isinstance(document_source, dict) else {}
    return normalize_document_action_config(
        action_payload=document_source.get('document_action'),
        existing_action=document_source.get('document_action'),
        legacy_analyze=document_source.get('analyze'),
        max_documents=max_documents,
        max_documents_by_type=max_documents_by_type,
        allowed_action_types=allowed_action_types,
        allow_runtime_choice=allow_runtime_choice,
    )


def build_analyze_config(action_config=None):
    action_config = action_config if isinstance(action_config, dict) else {}
    if action_config.get('type') != DOCUMENT_ACTION_TYPE_ANALYZE:
        return {
            'enabled': False,
            'document_ids': [],
            'doc_scope': 'all',
            'active_group_ids': [],
            'active_public_workspace_id': [],
            'window_unit': 'pages',
            'window_size': None,
            'window_percent': None,
            'max_retries_per_window': 1,
            'analysis_mode': DOCUMENT_ACTION_ANALYSIS_MODE_COMBINED,
            'target_mode': DOCUMENT_ACTION_TARGET_MODE_SELECTED,
            'recent_window_minutes': DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES,
        }

    return {
        'enabled': True,
        'document_ids': list(action_config.get('document_ids', [])),
        'doc_scope': action_config.get('doc_scope', 'all'),
        'active_group_ids': list(action_config.get('active_group_ids', [])),
        'active_public_workspace_id': list(action_config.get('active_public_workspace_id', [])),
        'window_unit': action_config.get('window_unit', 'pages'),
        'window_size': action_config.get('window_size'),
        'window_percent': action_config.get('window_percent'),
        'max_retries_per_window': action_config.get('max_retries_per_window', 1),
        'analysis_mode': normalize_document_action_analysis_mode(action_config.get('analysis_mode')),
        'target_mode': normalize_document_action_target_mode(action_config.get('target_mode')),
        'recent_window_minutes': normalize_recent_document_window_minutes(action_config.get('recent_window_minutes')),
        **({
            'analysis_options': normalize_analysis_options(
                action_config.get('analysis_options'), action_config.get('transformation_spec'),
            ),
        } if 'analysis_options' in action_config or 'transformation_spec' in action_config else {}),
    }