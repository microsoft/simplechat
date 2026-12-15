# functions_document_action_defaults.py
"""Default document action capabilities, with the limits and action types they use.

functions_settings builds its defaults from this module while it loads, so it imports
nothing from the application: no configuration, settings or service module.
"""
import copy


DOCUMENT_ACTION_TYPE_ANALYZE = 'analyze'
DOCUMENT_ACTION_TYPE_COMPARISON = 'comparison'
DOCUMENT_ACTION_TYPE_MERGE = 'merge'
CHAT_DOCUMENT_ANALYSIS_MAX_DOCUMENTS = 3
WORKFLOW_DOCUMENT_ANALYSIS_MAX_DOCUMENTS = 10
MERGE_CHAT_DEFAULT_MAX_DOCUMENTS = 10
MERGE_WORKFLOW_DEFAULT_MAX_DOCUMENTS = 100
MERGE_CHAT_DEFAULT_MAX_ROWS = 250_000
MERGE_WORKFLOW_DEFAULT_MAX_ROWS = 1_000_000
# A workflow Merge task combines many files into one output file. The kind decides which
# files it reads and what it produces; a kind missing from
# functions_document_actions.MERGE_KINDS_AVAILABLE is refused.
MERGE_KIND_TABULAR = 'tabular'
MERGE_KIND_WORKBOOK = 'workbook'
MERGE_KIND_PDF = 'pdf'
MERGE_KIND_DOCX = 'docx'
MERGE_KIND_PPTX = 'pptx'
MERGE_KIND_EXTENSIONS = {
    MERGE_KIND_TABULAR: ('.csv', '.xlsx', '.xlsm', '.xls'),
    MERGE_KIND_WORKBOOK: ('.csv', '.xlsx', '.xlsm', '.xls'),
    MERGE_KIND_PDF: ('.pdf',),
    MERGE_KIND_DOCX: ('.docx',),
    MERGE_KIND_PPTX: ('.pptx',),
}
DEFAULT_DOCUMENT_ACTION_CAPABILITIES = {
    DOCUMENT_ACTION_TYPE_ANALYZE: {
        'enabled': True,
        'chat_max_documents': CHAT_DOCUMENT_ANALYSIS_MAX_DOCUMENTS,
        'workflow_max_documents': WORKFLOW_DOCUMENT_ANALYSIS_MAX_DOCUMENTS,
    },
    DOCUMENT_ACTION_TYPE_COMPARISON: {
        'enabled': True,
        'chat_max_documents': CHAT_DOCUMENT_ANALYSIS_MAX_DOCUMENTS,
        'workflow_max_documents': WORKFLOW_DOCUMENT_ANALYSIS_MAX_DOCUMENTS,
    },
    DOCUMENT_ACTION_TYPE_MERGE: {
        'enabled': True,
        'chat_max_documents': MERGE_CHAT_DEFAULT_MAX_DOCUMENTS,
        'workflow_max_documents': MERGE_WORKFLOW_DEFAULT_MAX_DOCUMENTS,
        'chat_max_rows': MERGE_CHAT_DEFAULT_MAX_ROWS,
        'workflow_max_rows': MERGE_WORKFLOW_DEFAULT_MAX_ROWS,
    },
}


def get_default_document_action_capabilities():
    return copy.deepcopy(DEFAULT_DOCUMENT_ACTION_CAPABILITIES)
