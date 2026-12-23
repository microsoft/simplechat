# functions_generated_export_registry.py
"""Static, source-aware capabilities for the explicit serialization branch."""

from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Tuple

from jsonschema import Draft202012Validator, ValidationError

from functions_document_transform import DOCUMENT_TRANSFORM_SCHEMA_VERSION, get_document_transform_schema
from functions_export_visuals import EXPORT_VISUAL_ASSET_MAX_SOURCE_LENGTH
from functions_generated_export_contracts import (
    GeneratedFileExportError,
    GeneratedFileExportLimits,
    GeneratedFileExportRequest,
    PREPARED_SLIDE_DIMENSIONS,
    PREPARED_SLIDE_TITLE_HEIGHT,
    PREPARED_SLIDE_TITLE_LEFT,
    PREPARED_SLIDE_TITLE_TOP,
)


@dataclass(frozen=True)
class GeneratedFileExportProfile:
    profile: str
    source_kinds: Tuple[str, ...]
    required_options: Tuple[str, ...] = ()
    optional_options: Tuple[str, ...] = ()


@dataclass(frozen=True)
class GeneratedFileExportFormat:
    format_id: str
    aliases: Tuple[str, ...]
    file_extension: str
    media_type: str
    profiles: Tuple[GeneratedFileExportProfile, ...]
    renderer_id: str
    dependencies: Tuple[str, ...] = ()
    renderer_version: int = 1
    streaming: bool = True
    rich_media: bool = False


PREPARED_SLIDE_DECK_VERSION = 'prepared_slide_deck_v1'
EXACT_TABULAR_RECORDS_PROFILE = 'exact_tabular_records_v1'
EXACT_TABULAR_WORKBOOK_PROFILE = 'exact_tabular_workbook_v1'
EXACT_TABULAR_PROFILES = (EXACT_TABULAR_RECORDS_PROFILE, EXACT_TABULAR_WORKBOOK_PROFILE)
# A file assembled again from the original files a document merge described and checked.
ASSEMBLED_DOCUMENT_PROFILE = 'assembled_document_v1'
DOCUMENT_TRANSFORM_PROFILE = DOCUMENT_TRANSFORM_SCHEMA_VERSION
# Profiles that read workspace documents rather than the run's own results.
WORKFLOW_FILE_DOCUMENT_PROFILES = (ASSEMBLED_DOCUMENT_PROFILE, DOCUMENT_TRANSFORM_PROFILE)
EXACT_TABULAR_DEFAULT_SHEET_NAME = 'Sheet1'
GENERATED_IMAGE_REFERENCE_PATTERN = r'^asset:[A-Za-z0-9][A-Za-z0-9._-]{0,127}$'
_OPTION_SCHEMAS = {
    'columns': {
        'type': 'array', 'minItems': 1, 'uniqueItems': True,
        'items': {'type': 'string', 'minLength': 1},
        'description': 'Ordered public field names; every record must have exactly these keys.',
    },
    'title': {'type': 'string', 'maxLength': 255},
    'sheet_name': {
        'type': 'string', 'minLength': 1, 'maxLength': 31,
        'pattern': r'^[^\[\]:*?/\\]+$',
        'not': {'anyOf': [{'pattern': "^'"}, {'pattern': "'$"}]},
        'description': 'One explicit sheet name; at most 31 UTF-16 code units, not only whitespace.',
    },
}
# The fields that carry the deck's content are marked 'x-content' (from 1.0.56): 'text' is read
# as text, 'block' whole, as a fenced block is. The answer check numbers only those fields as
# parts of the answer (functions_claim_check.answer_content); the schema version, the counts,
# the layout and every box's measurements state nothing about the subject. JSON Schema ignores
# a keyword it does not define, so validation is unchanged.
_PREPARED_SLIDE_DECK_SCHEMA = {
    '$schema': 'https://json-schema.org/draft/2020-12/schema',
    'title': 'SimpleChat prepared slide deck v1',
    'type': 'object',
    'additionalProperties': False,
    'required': ['schema_version', 'slide_count', 'slides'],
    'properties': {
        'schema_version': {'const': PREPARED_SLIDE_DECK_VERSION},
        'slide_count': {
            'type': 'integer', 'minimum': 1,
            'description': 'Must equal the number of entries in slides.',
        },
        'title': {'type': 'string', 'maxLength': 255, 'default': '', 'x-content': 'text'},
        'size': {
            'enum': list(PREPARED_SLIDE_DIMENSIONS), 'default': 'wide',
            'description': 'Slide dimensions in inches: ' + '; '.join(
                f'{name} is {width:g} wide by {height:g} high'
                for name, (width, height) in PREPARED_SLIDE_DIMENSIONS.items()
            ) + '.',
        },
        'slides': {'type': 'array', 'minItems': 1, 'items': {'$ref': '#/$defs/slide'}},
    },
    '$defs': {
        'box': {
            'type': 'object', 'additionalProperties': False,
            'required': ['left', 'top', 'width', 'height'],
            'description': (
                'Position and dimensions in inches. left + width must not exceed the slide width; '
                'top + height must not exceed its height. Boxes must not overlap each other or '
                'the title rectangle reserved by title_and_content.'
            ),
            'properties': {
                'left': {'type': 'number', 'minimum': 0},
                'top': {'type': 'number', 'minimum': 0},
                'width': {'type': 'number', 'exclusiveMinimum': 0},
                'height': {'type': 'number', 'exclusiveMinimum': 0},
            },
        },
        'paragraph': {
            'type': 'object', 'additionalProperties': False, 'required': ['text'],
            'properties': {
                'text': {'type': 'string', 'x-content': 'text'},
                'list_kind': {'enum': ['none', 'bullet', 'number'], 'default': 'none'},
                'level': {'type': 'integer', 'minimum': 0, 'maximum': 8, 'default': 0},
                'bold': {'type': 'boolean', 'default': False},
                'italic': {'type': 'boolean', 'default': False},
                'url': {
                    'anyOf': [{'type': 'null'}, {'type': 'string', 'pattern': r'^(https?://|mailto:)'}],
                    'default': None,
                },
            },
            'anyOf': [
                {'properties': {'level': {'const': 0}}},
                {'required': ['list_kind'], 'properties': {'list_kind': {'enum': ['bullet', 'number']}}},
            ],
        },
        'text_box': {
            'type': 'object', 'additionalProperties': False,
            'required': ['type', 'box', 'paragraphs'],
            'properties': {
                'type': {'const': 'text_box'},
                'box': {'$ref': '#/$defs/box'},
                'paragraphs': {
                    'type': 'array', 'minItems': 1, 'items': {'$ref': '#/$defs/paragraph'},
                },
                'font_size': {'type': 'number', 'minimum': 8, 'maximum': 40, 'default': 18},
            },
        },
        'table': {
            'type': 'object', 'additionalProperties': False, 'required': ['type', 'box', 'rows'],
            'properties': {
                'type': {'const': 'table'},
                'box': {'$ref': '#/$defs/box'},
                'rows': {
                    'type': 'array', 'minItems': 1,
                    'items': {'type': 'array', 'minItems': 1, 'items': {'type': 'string', 'x-content': 'text'}},
                    'description': 'A rectangular table of prepared literal strings; no scalar coercion.',
                },
                'header': {'type': 'boolean', 'default': True},
                'font_size': {'type': 'number', 'minimum': 8, 'maximum': 32, 'default': 12},
            },
        },
        'image': {
            'type': 'object', 'additionalProperties': False, 'required': ['type', 'box', 'source'],
            'properties': {
                'type': {'const': 'image'},
                'box': {'$ref': '#/$defs/box'},
                'source': {'type': 'string', 'pattern': GENERATED_IMAGE_REFERENCE_PATTERN},
                'alt': {'type': 'string', 'default': '', 'x-content': 'text'},
            },
        },
        'diagram': {
            'type': 'object', 'additionalProperties': False, 'required': ['type', 'box', 'source'],
            'description': (
                'A flowchart, sequence, state, class, entity-relationship, timeline, or other Mermaid '
                'diagram. The server draws it as a picture scaled to fit inside the box. Write Mermaid '
                'diagrams only here, never as code in a text_box.'
            ),
            'properties': {
                'type': {'const': 'diagram'},
                'box': {'$ref': '#/$defs/box'},
                'source': {
                    'type': 'string', 'minLength': 1, 'maxLength': EXPORT_VISUAL_ASSET_MAX_SOURCE_LENGTH,
                    'description': 'Mermaid source only, without the ```mermaid fence.',
                    'x-content': 'block',
                },
                'alt': {
                    'type': 'string', 'default': '', 'x-content': 'text',
                    'description': 'What the diagram shows, for screen readers.',
                },
            },
        },
        'slide': {
            'type': 'object', 'additionalProperties': False,
            'required': ['layout', 'title', 'shapes'],
            'properties': {
                'layout': {
                    'enum': ['title_and_content', 'blank'],
                    'description': (
                        f'title_and_content reserves a title rectangle at left={PREPARED_SLIDE_TITLE_LEFT}, '
                        f'top={PREPARED_SLIDE_TITLE_TOP}, width=slide width minus '
                        f'{2 * PREPARED_SLIDE_TITLE_LEFT:g}, height={PREPARED_SLIDE_TITLE_HEIGHT}. '
                        'Do not add a second title shape or place content in that rectangle. '
                        f'Place body content at top >= {PREPARED_SLIDE_TITLE_TOP + PREPARED_SLIDE_TITLE_HEIGHT:g} '
                        'to clear it. blank reserves no title rectangle and requires an empty title.'
                    ),
                },
                'title': {'type': 'string', 'x-content': 'text'},
                'notes': {'type': 'string', 'default': '', 'x-content': 'text'},
                'shapes': {
                    'type': 'array',
                    'items': {
                        'oneOf': [
                            {'$ref': '#/$defs/text_box'}, {'$ref': '#/$defs/table'}, {'$ref': '#/$defs/image'},
                            {'$ref': '#/$defs/diagram'},
                        ],
                    },
                },
            },
            'if': {'properties': {'layout': {'const': 'blank'}}},
            'then': {'properties': {'title': {'const': ''}}},
            'else': {'properties': {'title': {'minLength': 1}}},
        },
    },
}


_STRUCTURED_PROFILES = (
    GeneratedFileExportProfile('structured_records_v1', ('records',)),
    GeneratedFileExportProfile('structured_value_v1', ('structured_value',)),
)
_ASSEMBLED_PROFILE = GeneratedFileExportProfile(ASSEMBLED_DOCUMENT_PROFILE, ('structured_value',))
_TRANSFORM_PROFILE = GeneratedFileExportProfile(DOCUMENT_TRANSFORM_PROFILE, ('structured_value',))
GENERATED_FILE_EXPORT_REGISTRY = (
    GeneratedFileExportFormat(
        'csv', ('csv',), 'csv', 'text/csv; charset=utf-8',
        (
            GeneratedFileExportProfile('tabular_records_v1', ('records',), ('columns',)),
            # Every retained column in retained order, for results whose schema is known only at run time.
            GeneratedFileExportProfile(EXACT_TABULAR_RECORDS_PROFILE, ('records',)),
        ),
        'csv',
    ),
    GeneratedFileExportFormat(
        'json', ('json',), 'json', 'application/json',
        (GeneratedFileExportProfile('exact_records_v1', ('records',)),) + _STRUCTURED_PROFILES,
        'json',
    ),
    GeneratedFileExportFormat(
        'xml', ('xml',), 'xml', 'application/xml',
        (GeneratedFileExportProfile('typed_xml_v1', ('records', 'structured_value')),),
        'xml',
    ),
    GeneratedFileExportFormat(
        'yaml', ('yaml', 'yml'), 'yaml', 'application/yaml',
        _STRUCTURED_PROFILES, 'yaml', ('PyYAML',),
    ),
    GeneratedFileExportFormat(
        'md', ('md', 'markdown'), 'md', 'text/markdown; charset=utf-8',
        (GeneratedFileExportProfile('prepared_text_v1', ('markdown',)),),
        'text',
    ),
    GeneratedFileExportFormat(
        'txt', ('txt', 'text'), 'txt', 'text/plain; charset=utf-8',
        (GeneratedFileExportProfile('prepared_text_v1', ('text',)),),
        'text',
    ),
    GeneratedFileExportFormat(
        'xlsx', ('xlsx',), 'xlsx', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        (
            GeneratedFileExportProfile('tabular_workbook_v1', ('records',), ('columns', 'sheet_name')),
            GeneratedFileExportProfile(EXACT_TABULAR_WORKBOOK_PROFILE, ('records',), optional_options=('sheet_name',)),
            _ASSEMBLED_PROFILE,
        ),
        'office', ('openpyxl',),
    ),
    GeneratedFileExportFormat(
        'docx', ('docx',), 'docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        (
            GeneratedFileExportProfile('prepared_report_v1', ('text', 'markdown'), optional_options=('title',)),
            _ASSEMBLED_PROFILE,
            _TRANSFORM_PROFILE,
        ),
        'office', ('python-docx', 'markdown2', 'beautifulsoup4', 'Pillow'),
        streaming=False, rich_media=True,
    ),
    GeneratedFileExportFormat(
        'pdf', ('pdf',), 'pdf', 'application/pdf',
        (
            GeneratedFileExportProfile('prepared_report_v1', ('text', 'markdown'), optional_options=('title',)),
            _ASSEMBLED_PROFILE,
        ),
        'office', ('PyMuPDF', 'markdown2', 'beautifulsoup4', 'Pillow'),
        streaming=False, rich_media=True,
    ),
    GeneratedFileExportFormat(
        'pptx', ('pptx',), 'pptx', 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
        (
            GeneratedFileExportProfile(PREPARED_SLIDE_DECK_VERSION, ('structured_value',)),
            _ASSEMBLED_PROFILE, _TRANSFORM_PROFILE,
        ),
        'office', ('python-pptx', 'PyMuPDF', 'Pillow'),
        streaming=False, rich_media=True,
    ),
)
_OFFICE_FAILURE_CODES = (
    'invalid_input', 'unsupported_content', 'limit_exceeded', 'layout_overflow',
    'cancelled', 'access_denied', 'source_changed', 'source_unavailable',
    'check_failed', 'render_io', 'render_failed',
)


def get_prepared_slide_deck_schema():
    """Return the same strict, self-contained JSON schema used by composition and Render."""
    return deepcopy(_PREPARED_SLIDE_DECK_SCHEMA)


def _options_schema(profile):
    supported = profile.required_options + profile.optional_options
    return {
        'type': 'object',
        'properties': {name: deepcopy(_OPTION_SCHEMAS[name]) for name in supported},
        'required': list(profile.required_options),
        'additionalProperties': False,
    }


def _input_schema(profile):
    if profile.profile == DOCUMENT_TRANSFORM_PROFILE:
        return get_document_transform_schema()
    if profile.profile == PREPARED_SLIDE_DECK_VERSION:
        return get_prepared_slide_deck_schema()
    if profile.profile == ASSEMBLED_DOCUMENT_PROFILE:
        # Only a document merge's retained "assembly" output; Render checks it in full.
        return {'type': 'object'}
    if profile.profile in ('prepared_text_v1', 'prepared_report_v1'):
        return {'type': 'string'}
    if profile.source_kinds == ('records',):
        record = {'type': 'object'}
        if profile.profile in ('tabular_records_v1', 'tabular_workbook_v1', *EXACT_TABULAR_PROFILES):
            record['additionalProperties'] = {'type': ['string', 'number', 'boolean', 'null']}
        return {'type': 'array', 'items': record}
    return {}


def prepared_content_schema(output_format, profile):
    """The schema a structured value prepared for this format and profile must meet (from 1.0.212).

    The same schema the catalogue publishes as the profile's ``input_schema``, so a task that
    writes content for a file is given the renderer's own schema, not a second grammar. ``{}``
    is an open schema. Raises ``GeneratedFileExportError`` for a pair that does not read a
    structured value.
    """
    entry = resolve_generated_file_export_format(
        GeneratedFileExportRequest(output_format, profile), 'structured_value',
    )
    found = next(item for item in entry.profiles if item.profile == profile)
    return _input_schema(found)


def _office_limits_catalog():
    # Binary dependencies are only loaded when Office capabilities are inspected or rendered.
    from functions_office_file_renderers import OfficeRenderLimits

    return asdict(OfficeRenderLimits())
GENERATED_FILE_EXPORT_FAILURE_CODES = (
    'unsupported_format', 'unsupported_profile', 'unsupported_source',
    'invalid_options', 'invalid_limit', 'invalid_source', 'incomplete_source',
    'invalid_data', 'count_mismatch', 'size_limit', 'record_limit', 'value_limit',
)


def get_generated_file_export_catalog():
    """Return fresh JSON-safe declarations, not an orchestration admission list."""
    return [
        {
            'format_id': entry.format_id,
            'aliases': list(entry.aliases),
            'file_extension': entry.file_extension,
            'media_type': entry.media_type,
            'renderer_version': entry.renderer_version,
            'profiles': [
                {
                    'profile': profile.profile,
                    'source_kinds': list(profile.source_kinds),
                    'required_options': list(profile.required_options),
                    'supported_options': list(profile.required_options + profile.optional_options),
                    'requires_complete': True,
                    'options_schema': _options_schema(profile),
                    'input_schema': _input_schema(profile),
                }
                for profile in entry.profiles
            ],
            'streaming': entry.streaming,
            'rich_media': entry.rich_media,
            'dependencies': ['jsonschema', *entry.dependencies],
            'default_limits': asdict(GeneratedFileExportLimits()),
            **({'office_default_limits': _office_limits_catalog()} if entry.renderer_id == 'office' else {}),
            'max_output_bytes_required': True,
            'failure_codes': list(GENERATED_FILE_EXPORT_FAILURE_CODES) + (
                list(_OFFICE_FAILURE_CODES) if entry.renderer_id == 'office' else []
            ),
            'validation_failures_retryable': False,
            'retryable_failure_codes': ['source_unavailable', 'render_io'] if entry.renderer_id == 'office' else [],
        }
        for entry in GENERATED_FILE_EXPORT_REGISTRY
    ]


def resolve_generated_file_export_format(request, source_kind):
    """Resolve only declared spellings and profiles; never infer or fall back."""
    if not isinstance(request, GeneratedFileExportRequest):
        raise GeneratedFileExportError('invalid_options', 'An explicit export request is required.')
    if type(request.output_format) is not str:
        raise GeneratedFileExportError('unsupported_format', 'This export format is not supported.')
    entry = next(
        (entry for entry in GENERATED_FILE_EXPORT_REGISTRY if request.output_format in entry.aliases),
        None,
    )
    if entry is None:
        raise GeneratedFileExportError('unsupported_format', 'This export format is not supported.')
    profile = next(
        (profile for profile in entry.profiles if request.profile == profile.profile),
        None,
    ) if type(request.profile) is str else None
    if profile is None:
        raise GeneratedFileExportError('unsupported_profile', 'This export profile is not supported.')
    if type(source_kind) is not str or source_kind not in profile.source_kinds:
        raise GeneratedFileExportError('unsupported_source', 'This export source is not supported.')
    options = {
        name: list(value) if name == 'columns' and type(value) is tuple else value
        for name in _OPTION_SCHEMAS
        if (value := getattr(request, name)) is not None
    }
    try:
        Draft202012Validator(_options_schema(profile)).validate(options)
    except ValidationError as exc:
        raise GeneratedFileExportError(
            'invalid_options', 'The export options do not match the selected profile.',
        ) from exc
    return entry
