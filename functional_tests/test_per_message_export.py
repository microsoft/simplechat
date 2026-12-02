#!/usr/bin/env python3
# test_per_message_export.py
"""
Functional tests for the per-message export feature and export route regressions.
Version: 0.261.543
Implemented in: 0.241.019; Updated in: 0.250.215

Covers:
 - Happy path: Word document built successfully from a valid message.
 - Word-native formatting: markdown content is converted into DOCX headings, lists, tables, and styled runs.
 - Email export: mailto drafts use word-style plain text and smarter subject selection.
 - Email chart export: inline charts are converted to PNG download payloads for mail drafts.
 - Edited chart export: frontend chart color edits are sent to backend export routes.
 - Markdown export logic: correct header, timestamp and content rendered.
 - Route regression: backend source defines POST /api/message/export-word.
 - Auth failure: unauthenticated caller receives 401.
 - Ownership failure: caller who does not own the conversation receives 403.
"""

import ast
import base64
import io
import json
import os
import re
import sys
from html import escape as _escape_html
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(
    0,
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'application', 'single_app')
)

from functions_evidence_status import append_export_evidence_notice  # noqa: E402
from functions_message_block_revisions import resolve_block_sources_in_content  # noqa: E402
from functions_markdown_task_lists import (  # noqa: E402
    TASK_CHECKED_GLYPH,
    TASK_UNCHECKED_GLYPH,
    render_task_list_markers_as_glyphs,
    split_task_glyph,
)
from functions_export_visuals import (  # noqa: E402
    EXPORT_VISUAL_KIND_CHART,
    EXPORT_VISUAL_KIND_DIAGRAM,
    EXPORT_VISUAL_KIND_IMAGE,
    EXPORT_VISUAL_KIND_MATH,
    EXPORT_VISUAL_WRAPPER_CLASSES,
    find_export_visual_caption_node,
    find_export_visual_wrapper,
    get_export_visual_kind,
    is_export_visual_caption_class,
)


# ---------------------------------------------------------------------------
# Helpers – replicate key logic from route_backend_conversation_export.py
# so the tests run without a live Flask + Cosmos DB environment.
# ---------------------------------------------------------------------------

def _normalize_content(content):
    """Replicate _normalize_content from route_backend_conversation_export."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                if item.get('type') == 'text':
                    parts.append(item.get('text', ''))
                elif item.get('type') == 'image_url':
                    parts.append('[Image]')
                else:
                    parts.append(str(item))
            else:
                parts.append(str(item))
        return '\n'.join(parts)
    if isinstance(content, dict):
        if content.get('type') == 'text':
            return content.get('text', '')
        return str(content)
    return str(content) if content else ''


def _verify_ownership(conversation, requesting_user_id):
    """Return (ok, status_code, error_msg)."""
    if conversation is None:
        return False, 404, 'Conversation not found'
    if conversation.get('user_id') != requesting_user_id:
        return False, 403, 'Access denied'
    return True, 200, None


def _check_auth(user_id):
    """Simulate the authentication guard at the start of the endpoint."""
    if not user_id:
        return False, 401, 'User not authenticated'
    return True, 200, None


def _build_markdown_export(role, content, sender, timestamp):
    """Replicate the client-side Markdown export logic from chat-message-export.js."""
    lines = []
    lines.append(f"### {sender}")
    if timestamp:
        lines.append(f"*{timestamp}*")
    lines.append('')
    lines.append(content)
    lines.append('')
    return '\n'.join(lines)


def _load_word_formatter_helpers():
    """Load the real DOCX formatter helpers from the export route source."""
    try:
        import markdown2
        from bs4 import BeautifulSoup, NavigableString, Tag
        from docx import Document as DocxDocument
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Inches, Pt
    except ImportError as exc:
        return None, exc

    route_file = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        '..',
        'application',
        'single_app',
        'route_backend_conversation_export.py'
    )

    with open(route_file, 'r', encoding='utf-8') as handle:
        source = handle.read()

    tree = ast.parse(source)
    helper_names = {
        '_add_markdown_content_to_doc',
        '_append_html_block_to_doc',
        '_append_list_items_to_doc',
        '_take_task_glyph_from_list_item',
        '_append_docx_checkbox',
        '_add_code_block_to_doc',
        '_add_html_table_to_doc',
        '_populate_table_cell',
        '_append_inline_html_runs',
        '_apply_run_formatting',
    }
    selected_nodes = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in helper_names
    ]

    loaded_names = {node.name for node in selected_nodes}
    missing_names = helper_names - loaded_names
    assert not missing_names, f"Missing formatter helpers in route file: {sorted(missing_names)}"

    module = ast.Module(body=selected_nodes, type_ignores=[])
    ast.fix_missing_locations(module)

    namespace = {
        'Any': Any,
        'Dict': Dict,
        'Optional': Optional,
        'markdown2': markdown2,
        'BeautifulSoup': BeautifulSoup,
        'NavigableString': NavigableString,
        'Tag': Tag,
        'DocxDocument': DocxDocument,
        'Inches': Inches,
        'OxmlElement': OxmlElement,
        'Pt': Pt,
        'qn': qn,
        'TASK_CHECKED_GLYPH': TASK_CHECKED_GLYPH,
        'TASK_UNCHECKED_GLYPH': TASK_UNCHECKED_GLYPH,
        'split_task_glyph': split_task_glyph,
        'append_export_evidence_notice': append_export_evidence_notice,
        'resolve_block_sources_in_content': resolve_block_sources_in_content,
        'DOCX_MARKDOWN_EXTRAS': ['fenced-code-blocks', 'tables', 'break-on-newline', 'cuddled-lists', 'strike'],
    }

    exec(compile(module, route_file, 'exec'), namespace)
    return namespace, None


def _load_email_export_helpers():
    """Load the real mailto-draft helpers from the export route source."""
    try:
        import markdown2
        from bs4 import BeautifulSoup, NavigableString, Tag
        from PIL import Image
    except ImportError as exc:
        return None, exc

    route_file = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        '..',
        'application',
        'single_app',
        'route_backend_conversation_export.py'
    )

    with open(route_file, 'r', encoding='utf-8') as handle:
        source = handle.read()

    tree = ast.parse(source)
    helper_names = {
        '_message_to_email_draft_payload',
        '_image_bytes_to_png_data_uri',
        '_render_message_export_content',
        '_get_message_export_image_assets',
        '_normalize_export_image_asset',
        '_replace_inline_image_proposal_blocks_with_export_html',
        '_parse_inline_image_proposal_payload',
        '_find_export_image_asset_for_proposal',
        '_build_export_inline_image_html',
        '_build_missing_export_inline_image_html',
        '_clean_export_visual_text',
        '_normalize_export_visual_id',
        '_normalize_export_prompt',
        '_extract_email_chart_png_attachments',
        '_safe_email_chart_attachment_filename',
        '_safe_email_image_attachment_filename',
        '_safe_email_visual_attachment_filename',
        '_format_email_chart_attachment_reference',
        '_render_markdown_to_email_lines',
        '_append_html_block_to_email_lines',
        '_append_html_list_to_email_lines',
        '_append_html_table_to_email_lines',
        '_extract_email_inline_text',
        '_finalize_email_body_text',
        '_build_message_email_subject',
        '_extract_message_email_subject',
        '_strip_explicit_message_email_subject',
        '_clean_email_subject',
        '_generate_message_email_subject_with_model',
        '_fallback_message_email_subject',
    }
    selected_nodes = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in helper_names
    ]

    loaded_names = {node.name for node in selected_nodes}
    missing_names = helper_names - loaded_names
    assert not missing_names, f"Missing email export helpers in route file: {sorted(missing_names)}"

    module = ast.Module(body=selected_nodes, type_ignores=[])
    ast.fix_missing_locations(module)

    namespace = {
        'Any': Any,
        'Dict': Dict,
        'List': List,
        'Optional': Optional,
        'Tuple': Tuple,
        'base64': base64,
        'io': io,
        'json': json,
        're': re,
        '_escape_html': _escape_html,
        'markdown2': markdown2,
        'BeautifulSoup': BeautifulSoup,
        'NavigableString': NavigableString,
        'Tag': Tag,
        'Image': Image,
        'append_export_evidence_notice': append_export_evidence_notice,
        'resolve_block_sources_in_content': resolve_block_sources_in_content,
        'DOCX_MARKDOWN_EXTRAS': ['fenced-code-blocks', 'tables', 'break-on-newline', 'cuddled-lists', 'strike'],
        'EMAIL_CHART_ATTACHMENT_FILENAME_PREFIX': 'message_chart',
        'EMAIL_IMAGE_ATTACHMENT_FILENAME_PREFIX': 'message_image',
        'EMAIL_VISUAL_ATTACHMENT_FILENAME_PREFIX_BY_KIND': {
            EXPORT_VISUAL_KIND_CHART: 'message_chart',
            EXPORT_VISUAL_KIND_IMAGE: 'message_image',
            EXPORT_VISUAL_KIND_DIAGRAM: 'message_diagram',
            EXPORT_VISUAL_KIND_MATH: 'message_formula',
        },
        'EMAIL_VISUAL_ATTACHMENT_LABELS': {
            EXPORT_VISUAL_KIND_CHART: 'Chart',
            EXPORT_VISUAL_KIND_IMAGE: 'Image',
            EXPORT_VISUAL_KIND_DIAGRAM: 'Diagram',
            EXPORT_VISUAL_KIND_MATH: 'Formula',
        },
        'EXPORT_VISUAL_KIND_CHART': EXPORT_VISUAL_KIND_CHART,
        'EXPORT_VISUAL_KIND_DIAGRAM': EXPORT_VISUAL_KIND_DIAGRAM,
        'EXPORT_VISUAL_KIND_IMAGE': EXPORT_VISUAL_KIND_IMAGE,
        'EXPORT_VISUAL_KIND_MATH': EXPORT_VISUAL_KIND_MATH,
        'EXPORT_VISUAL_WRAPPER_CLASSES': EXPORT_VISUAL_WRAPPER_CLASSES,
        'find_export_visual_caption_node': find_export_visual_caption_node,
        'find_export_visual_wrapper': find_export_visual_wrapper,
        'get_export_visual_kind': get_export_visual_kind,
        'is_export_visual_caption_class': is_export_visual_caption_class,
        'EMAIL_SUBJECT_CHAR_LIMIT': 120,
        'EMAIL_SUBJECT_SOURCE_CHAR_LIMIT': 12000,
        'INLINE_IMAGE_PROPOSAL_EXPORT_REGEX': re.compile(
            r"```simpleimage\s*([\s\S]*?)```",
            re.IGNORECASE,
        ),
        '_normalize_content': _normalize_content,
        'render_task_list_markers_as_glyphs': render_task_list_markers_as_glyphs,
        'replace_inline_chart_blocks_with_export_html': lambda content: content,
        'replace_inline_visual_blocks_with_export_html': lambda content, visual_assets=None: content,
        'normalize_visual_assets': lambda raw_assets, max_count=None: [],
        'decode_base64_image_data_uri': _decode_base64_image_data_uri,
        '_role_to_label': lambda role: {
            'assistant': 'Assistant',
            'user': 'User',
            'safety': 'Safety',
        }.get(role, str(role).capitalize() or 'Message'),
        '_build_message_citation_labels': lambda message: [
            citation.get('title') or citation.get('url') or str(citation)
            for citation in message.get('citations', [])
        ],
        '_initialize_gpt_client': lambda settings, requested_model='': (_FakeSubjectClient('Unused subject'), 'gpt-4o'),
        'debug_print': lambda *args, **kwargs: None,
        'log_event': lambda *args, **kwargs: None,
    }

    exec(compile(module, route_file, 'exec'), namespace)
    return namespace, None


def _decode_base64_image_data_uri(data_uri):
    candidate = str(data_uri or '').strip()
    if not candidate.startswith('data:image/') or ';base64,' not in candidate:
        return None

    try:
        _, encoded_payload = candidate.split(',', 1)
        return base64.b64decode(encoded_payload)
    except (ValueError, TypeError, base64.binascii.Error):
        return None


class _FakeSubjectClient:
    """Minimal fake OpenAI client used by subject generation tests."""

    def __init__(self, subject_text):
        self.subject_text = subject_text
        self.calls = []
        self.chat = self
        self.completions = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        message = type('Message', (), {'content': self.subject_text})()
        choice = type('Choice', (), {'message': message})()
        return type('Response', (), {'choices': [choice]})()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_happy_path_word_export():
    """Happy path: Word document is built without error for a valid message."""
    print("🔍 Testing happy path – Word document generation...")

    try:
        from docx import Document as DocxDocument
        from docx.shared import Pt
    except ImportError as exc:
        print(f"  ⚠️  python-docx not installed, skipping Word generation check: {exc}")
        print("✅ test_happy_path_word_export skipped (dependency missing)")
        return True

    # Arrange
    requesting_user_id = 'user-alice'
    conversation = {'id': 'conv-001', 'user_id': 'user-alice'}
    message = {
        'id': 'msg-001',
        'role': 'assistant',
        'content': '**Hello**, world!\n\nThis is a test.',
        'timestamp': '2025-06-01T10:00:00Z',
        'citations': [
            {'title': 'Reference Doc', 'url': 'https://example.com/ref'}
        ]
    }

    # Auth check
    auth_ok, auth_status, auth_err = _check_auth(requesting_user_id)
    assert auth_ok, f"Auth should pass, got {auth_status}: {auth_err}"

    # Ownership check
    ok, status, err = _verify_ownership(conversation, requesting_user_id)
    assert ok, f"Ownership check should pass, got {status}: {err}"

    # Build Word document
    doc = DocxDocument()
    doc.add_heading('Message Export', level=1)

    role = message.get('role', 'unknown').capitalize()
    timestamp = message.get('timestamp', '')

    meta_para = doc.add_paragraph()
    meta_run = meta_para.add_run(f"Role: {role}")
    meta_run.bold = True
    if timestamp:
        meta_para.add_run(f"    {timestamp}")

    doc.add_paragraph('')

    content = _normalize_content(message.get('content', ''))

    # Add content as a paragraph (simplified – full logic tested in route unit)
    doc.add_paragraph(content)

    citations = message.get('citations', [])
    if citations:
        doc.add_heading('Citations', level=2)
        for cit in citations:
            source = cit.get('title') or cit.get('url', 'Unknown')
            doc.add_paragraph(source, style='List Bullet')

    # Serialise to buffer – if this raises, the test fails
    buffer = io.BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    docx_bytes = buffer.read()

    assert len(docx_bytes) > 0, "Generated docx should be non-empty"

    # Round-trip verify
    buffer.seek(0)
    loaded = DocxDocument(io.BytesIO(docx_bytes))
    headings = [p.text for p in loaded.paragraphs if p.style.name.startswith('Heading')]
    assert 'Message Export' in headings, "Document should have 'Message Export' heading"

    print("✅ test_happy_path_word_export passed!")
    return True


def test_word_export_uses_word_formatting():
    """Word export should convert markdown into DOCX-native structures."""
    print("🔍 Testing Word export uses Word-native formatting...")

    helpers, import_error = _load_word_formatter_helpers()
    if import_error is not None:
        print(f"  ⚠️  Required formatter dependency missing, skipping check: {import_error}")
        print("✅ test_word_export_uses_word_formatting skipped (dependency missing)")
        return True

    from docx import Document as DocxDocument

    content = (
        "# Summary\n\n"
        "Paragraph with **bold** text, *italic* text, and `code`.\n\n"
        "- First item\n"
        "- Second item\n\n"
        "| Name | Value |\n"
        "| --- | --- |\n"
        "| Alpha | 42 |\n\n"
        "```python\n"
        "print('hello')\n"
        "```"
    )

    doc = DocxDocument()
    helpers['_add_markdown_content_to_doc'](doc, content)

    non_empty_paragraphs = [paragraph for paragraph in doc.paragraphs if paragraph.text.strip()]
    paragraph_texts = [paragraph.text.strip() for paragraph in non_empty_paragraphs]

    heading = next((paragraph for paragraph in non_empty_paragraphs if paragraph.text.strip() == 'Summary'), None)
    assert heading is not None, 'Expected a heading paragraph for the markdown heading'
    assert heading.style.name.startswith('Heading'), f"Expected heading style, found {heading.style.name}"

    body_paragraph = next((paragraph for paragraph in non_empty_paragraphs if 'Paragraph with' in paragraph.text), None)
    assert body_paragraph is not None, 'Expected the markdown body paragraph to be rendered'
    assert any('bold' in run.text and run.bold for run in body_paragraph.runs), 'Expected bold text to use a bold run'
    assert any('italic' in run.text and run.italic for run in body_paragraph.runs), 'Expected italic text to use an italic run'
    assert any('code' in run.text and run.font.name == 'Consolas' for run in body_paragraph.runs), 'Expected inline code to use a code font'

    bullet_paragraphs = [
        paragraph for paragraph in non_empty_paragraphs
        if paragraph.text.strip() in {'First item', 'Second item'}
    ]
    assert len(bullet_paragraphs) == 2, 'Expected both markdown bullets to be rendered as list items'
    assert all(paragraph.style.name == 'List Bullet' for paragraph in bullet_paragraphs), 'Expected markdown bullets to use the Word bullet list style'

    assert len(doc.tables) == 1, 'Expected markdown table syntax to render as a DOCX table'
    table = doc.tables[0]
    assert table.cell(0, 0).text.strip() == 'Name', 'Expected first table header cell to contain Name'
    assert table.cell(0, 1).text.strip() == 'Value', 'Expected second table header cell to contain Value'
    assert table.cell(1, 0).text.strip() == 'Alpha', 'Expected table data to populate DOCX cells'
    assert table.cell(1, 1).text.strip() == '42', 'Expected table data value to populate DOCX cells'

    code_paragraph = next((paragraph for paragraph in non_empty_paragraphs if "print('hello')" in paragraph.text), None)
    assert code_paragraph is not None, 'Expected fenced code block to render as a paragraph'
    assert any("print('hello')" in run.text and run.font.name == 'Consolas' for run in code_paragraph.runs), 'Expected fenced code block to use a code font'

    combined_text = '\n'.join(paragraph_texts)
    assert '**bold**' not in combined_text, 'Raw bold markdown should not remain in the exported DOCX text'
    assert '*italic*' not in combined_text, 'Raw italic markdown should not remain in the exported DOCX text'
    assert '```python' not in combined_text, 'Raw fenced code markdown should not remain in the exported DOCX text'

    print("✅ test_word_export_uses_word_formatting passed!")
    return True


def test_email_export_uses_word_style_plain_text_and_message_subject():
    """Email export should strip markdown syntax while preserving the document structure."""
    print("🔍 Testing email export uses word-style plain-text formatting...")

    helpers, import_error = _load_email_export_helpers()
    if import_error is not None:
        print(f"  ⚠️  Required email formatter dependency missing, skipping check: {import_error}")
        print("✅ test_email_export_uses_word_style_plain_text_and_message_subject skipped (dependency missing)")
        return True

    message = {
        'role': 'assistant',
        'timestamp': '2026-04-07T12:34:56Z',
        'content': (
            'Subject: Quarterly Budget Update\n\n'
            '# Executive Summary\n\n'
            'Paragraph with **bold** text, *italic* text, and `code`.\n\n'
            '- First item\n'
            '- Second item\n\n'
            '| Name | Value |\n'
            '| --- | --- |\n'
            '| Alpha | 42 |\n\n'
            '```python\n'
            "print('hello')\n"
            '```'
        ),
        'citations': [
            {'title': 'Reference Doc'}
        ]
    }

    draft = helpers['_message_to_email_draft_payload'](
        message=message,
        settings={},
        summary_model_deployment=''
    )

    body = draft['body']
    assert draft['subject'] == 'Quarterly Budget Update', draft
    assert draft['subject_source'] == 'message', draft
    assert 'Executive Summary\n=================' in body, body
    assert '- First item' in body and '- Second item' in body, body
    assert 'Reference Doc' in body and 'Citations\n---------' in body, body
    assert "    print('hello')" in body, body
    assert 'Name' in body and 'Value' in body and 'Alpha' in body and '42' in body, body
    assert 'Subject: Quarterly Budget Update' not in body, body
    assert 'Message Export' not in body, body
    assert 'Role: Assistant' not in body, body
    assert 'Timestamp: 2026-04-07T12:34:56Z' not in body, body

    assert '# Executive Summary' not in body, body
    assert '**bold**' not in body, body
    assert '*italic*' not in body, body
    assert '```python' not in body, body
    assert '| Name | Value |' not in body, body

    print("✅ test_email_export_uses_word_style_plain_text_and_message_subject passed!")
    return True


def test_email_export_generates_subject_with_summary_model_helper():
    """Email export should use the shared GPT initialization path for generated subjects."""
    print("🔍 Testing email export subject generation uses shared GPT helper...")

    helpers, import_error = _load_email_export_helpers()
    if import_error is not None:
        print(f"  ⚠️  Required email formatter dependency missing, skipping check: {import_error}")
        print("✅ test_email_export_generates_subject_with_summary_model_helper skipped (dependency missing)")
        return True

    fake_client = _FakeSubjectClient('Roadmap update follow-up')
    helpers['_initialize_gpt_client'] = lambda settings, requested_model='': (fake_client, 'gpt-4o')

    subject_payload = helpers['_build_message_email_subject'](
        content='Please send the updated product roadmap and launch timing to the stakeholder group.',
        settings={'unused': True},
        requested_model='summary-model'
    )

    assert subject_payload['subject'] == 'Roadmap update follow-up', subject_payload
    assert subject_payload['source'] == 'model', subject_payload
    assert fake_client.calls, 'Expected the subject generator to call the GPT client'
    assert fake_client.calls[0]['model'] == 'gpt-4o', fake_client.calls[0]
    assert 'email subject line' in fake_client.calls[0]['messages'][0]['content'].lower(), fake_client.calls[0]

    print("✅ test_email_export_generates_subject_with_summary_model_helper passed!")
    return True


def test_email_export_converts_inline_charts_to_png_download_payload():
    """Email export should convert inline chart blocks to downloadable PNG payloads."""
    print("🔍 Testing email export converts inline charts to PNG payloads...")

    helpers, import_error = _load_email_export_helpers()
    if import_error is not None:
        print(f"  ⚠️  Required email formatter dependency missing, skipping check: {import_error}")
        print("✅ test_email_export_converts_inline_charts_to_png_download_payload skipped (dependency missing)")
        return True

    sample_chart_data_uri = (
        'data:image/png;base64,'
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII='
    )
    chart_block = '```simplechart\n{"kind":"bar"}\n```'

    def fake_visual_export(content, visual_assets=None):
        return str(content or '').replace(
            chart_block,
            (
                '<div class="export-inline-chart">'
                f'<p><img src="{sample_chart_data_uri}" alt="Quarterly Revenue" /></p>'
                '<p class="export-inline-chart-caption"><em>Quarterly Revenue - Q1 summary</em></p>'
                '</div>'
            )
        )

    helpers['replace_inline_visual_blocks_with_export_html'] = fake_visual_export

    draft = helpers['_message_to_email_draft_payload'](
        message={
            'role': 'assistant',
            'content': f'Here is the chart.\n\n{chart_block}\n\nRevenue increased.',
            'citations': [],
        },
        settings={},
        summary_model_deployment=''
    )

    attachments = draft.get('attachments')
    assert isinstance(attachments, list), draft
    assert len(attachments) == 1, attachments
    attachment = attachments[0]
    assert attachment['content_type'] == 'image/png', attachment
    assert attachment['data_uri'] == sample_chart_data_uri, attachment
    assert attachment['filename'].startswith('message_chart_1_'), attachment
    assert attachment['filename'].endswith('.png'), attachment

    body = draft['body']
    assert 'Chart image exported as' in body, body
    assert attachment['filename'] in body, body
    assert 'Quarterly Revenue - Q1 summary' in body, body
    assert '```simplechart' not in body, body
    assert 'data:image/png;base64' not in body, body

    print("✅ test_email_export_converts_inline_charts_to_png_download_payload passed!")
    return True


def test_email_export_converts_inline_generated_images_to_png_download_payload():
    """Email export should convert approved inline image proposals to PNG payloads."""
    print("🔍 Testing email export converts inline generated images to PNG payloads...")

    helpers, import_error = _load_email_export_helpers()
    if import_error is not None:
        print(f"  ⚠️  Required email formatter dependency missing, skipping check: {import_error}")
        print("✅ test_email_export_converts_inline_generated_images_to_png_download_payload skipped (dependency missing)")
        return True

    sample_image_data_uri = (
        'data:image/png;base64,'
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII='
    )
    image_proposal = {
        'version': 1,
        'visualId': 'colonial_map_1700',
        'title': 'Map of British North American Colonies',
        'description': 'A classroom map of British North America around 1700.',
        'prompt': 'Create a labeled classroom map of British North America around 1700.',
        'visualType': 'map',
        'slideNumber': 1,
        'context': 'Introductory overview of colonial North America.',
    }
    image_block = '```simpleimage\n' + json.dumps(image_proposal) + '\n```'

    draft = helpers['_message_to_email_draft_payload'](
        message={
            'role': 'assistant',
            'content': f'Here is the proposed visual.\n\n{image_block}\n\nUse it with the introduction slide.',
            '_export_generated_image_assets': [
                {
                    'data_uri': sample_image_data_uri,
                    'proposal': image_proposal,
                    'title': image_proposal['title'],
                    'caption': image_proposal['description'],
                }
            ],
            'citations': [],
        },
        settings={},
        summary_model_deployment=''
    )

    attachments = draft.get('attachments')
    assert isinstance(attachments, list), draft
    assert len(attachments) == 1, attachments
    attachment = attachments[0]
    assert attachment['content_type'] == 'image/png', attachment
    assert attachment['data_uri'].startswith('data:image/png;base64,'), attachment
    assert attachment['filename'].startswith('message_image_1_'), attachment
    assert attachment['filename'].endswith('.png'), attachment
    assert attachment['visual_type'] == 'image', attachment

    body = draft['body']
    assert 'Image PNG exported as' in body, body
    assert attachment['filename'] in body, body
    assert 'Map of British North American Colonies' in body, body
    assert '```simpleimage' not in body, body
    assert 'visualId' not in body, body
    assert 'data:image/png;base64' not in body, body

    print("✅ test_email_export_converts_inline_generated_images_to_png_download_payload passed!")
    return True


def test_happy_path_markdown_export():
    """Happy path: Markdown file content is correctly formatted."""
    print("🔍 Testing happy path – Markdown export...")

    role = 'assistant'
    content = 'Here is a **bold** answer.'
    sender = 'Assistant'
    timestamp = '2025-06-01T10:05:00Z'

    markdown = _build_markdown_export(role, content, sender, timestamp)

    assert '### Assistant' in markdown, "Should have role heading"
    assert f'*{timestamp}*' in markdown, "Should include timestamp"
    assert content in markdown, "Should include message content"
    # File should start with the heading line
    assert markdown.startswith('### Assistant'), "Heading should be first line"

    print("✅ test_happy_path_markdown_export passed!")
    return True


def test_export_word_route_definition_present():
    """Route regression: the backend must define POST /api/message/export-word."""
    print("🔍 Testing backend route definition for Word export...")

    route_file = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        '..',
        'application',
        'single_app',
        'route_backend_conversation_export.py'
    )

    with open(route_file, 'r', encoding='utf-8') as handle:
        source = handle.read()

    tree = ast.parse(source)
    register_func = next(
        (
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == 'register_route_backend_conversation_export'
        ),
        None
    )

    assert register_func is not None, 'register_route_backend_conversation_export should exist'

    export_route_found = False
    for node in register_func.body:
        if not isinstance(node, ast.FunctionDef):
            continue

        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue

            func = decorator.func
            if not isinstance(func, ast.Attribute) or func.attr != 'route':
                continue

            if not decorator.args:
                continue

            route_arg = decorator.args[0]
            if not isinstance(route_arg, ast.Constant) or route_arg.value != '/api/message/export-word':
                continue

            methods_kw = next((keyword for keyword in decorator.keywords if keyword.arg == 'methods'), None)
            assert methods_kw is not None, 'Export Word route should declare allowed methods'
            assert isinstance(methods_kw.value, (ast.List, ast.Tuple)), 'Route methods should be a list or tuple'

            methods = [
                item.value for item in methods_kw.value.elts
                if isinstance(item, ast.Constant)
            ]
            assert 'POST' in methods, f'Expected POST method, found {methods}'
            assert node.name == 'api_export_message_word', f'Unexpected route handler name: {node.name}'
            export_route_found = True
            break

        if export_route_found:
            break

    assert export_route_found, 'Expected POST /api/message/export-word to be defined'

    print("✅ test_export_word_route_definition_present passed!")
    return True


def test_export_email_route_definition_present():
    """Route regression: the backend must define POST /api/message/export-email-draft."""
    print("🔍 Testing backend route definition for email export draft...")

    route_file = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        '..',
        'application',
        'single_app',
        'route_backend_conversation_export.py'
    )

    with open(route_file, 'r', encoding='utf-8') as handle:
        source = handle.read()

    tree = ast.parse(source)
    register_func = next(
        (
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == 'register_route_backend_conversation_export'
        ),
        None
    )

    assert register_func is not None, 'register_route_backend_conversation_export should exist'

    export_route_found = False
    for node in register_func.body:
        if not isinstance(node, ast.FunctionDef):
            continue

        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue

            func = decorator.func
            if not isinstance(func, ast.Attribute) or func.attr != 'route':
                continue

            if not decorator.args:
                continue

            route_arg = decorator.args[0]
            if not isinstance(route_arg, ast.Constant) or route_arg.value != '/api/message/export-email-draft':
                continue

            methods_kw = next((keyword for keyword in decorator.keywords if keyword.arg == 'methods'), None)
            assert methods_kw is not None, 'Export email draft route should declare allowed methods'
            assert isinstance(methods_kw.value, (ast.List, ast.Tuple)), 'Route methods should be a list or tuple'

            methods = [
                item.value for item in methods_kw.value.elts
                if isinstance(item, ast.Constant)
            ]
            assert 'POST' in methods, f'Expected POST method, found {methods}'
            assert node.name == 'api_export_message_email_draft', f'Unexpected route handler name: {node.name}'
            export_route_found = True
            break

        if export_route_found:
            break

    assert export_route_found, 'Expected POST /api/message/export-email-draft to be defined'

    print("✅ test_export_email_route_definition_present passed!")
    return True


def test_email_export_frontend_uses_mailto_draft_endpoint():
    """Frontend email export should keep using mailto while sourcing a backend draft."""
    print("🔍 Testing frontend email export keeps using mailto draft flow...")

    js_file = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        '..',
        'application',
        'single_app',
        'static',
        'js',
        'chat',
        'chat-message-export.js'
    )

    with open(js_file, 'r', encoding='utf-8') as handle:
        source = handle.read()

    assert "fetch('/api/message/export-email-draft'" in source, 'Expected frontend to fetch the backend email draft endpoint'
    assert 'buildMessageExportRequestBody(messageDiv, messageId, conversationId, role)' in source, 'Expected frontend email draft requests to include edited assistant markdown overrides'
    assert 'downloadEmailDraftAttachments(data?.attachments)' in source, 'Expected frontend to download chart PNG attachments from the draft payload'
    assert 'mailto:?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}' in source, 'Expected frontend to build a mailto URL from the draft payload'
    assert 'window.location.href = mailtoUrl;' in source, 'Expected frontend to continue using a mailto navigation'

    print("✅ test_email_export_frontend_uses_mailto_draft_endpoint passed!")
    return True


def test_per_message_export_uses_content_override_contract():
    """Edited assistant markdown must flow from the frontend into backend export routes."""
    print("🔍 Testing per-message export content override contract...")

    route_file = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        '..',
        'application',
        'single_app',
        'route_backend_conversation_export.py'
    )
    frontend_file = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        '..',
        'application',
        'single_app',
        'static',
        'js',
        'chat',
        'chat-message-export.js'
    )

    with open(route_file, 'r', encoding='utf-8') as handle:
        route_source = handle.read()
    with open(frontend_file, 'r', encoding='utf-8') as handle:
        frontend_source = handle.read()

    assert 'MESSAGE_EXPORT_CONTENT_OVERRIDE_MAX_LENGTH' in route_source
    assert 'def _get_message_export_content_override(data: Dict[str, Any]) -> Optional[str]:' in route_source
    assert 'def _apply_message_export_content_override(' in route_source
    assert route_source.count('message_content_override = _get_message_export_content_override(data)') >= 3
    assert route_source.count('_apply_message_export_content_override(message, message_content_override)') >= 3
    assert 'get_message_reference_citation_buckets' in route_source
    assert 'normalized_citations = _normalize_citations(_collect_raw_citation_buckets(message))' in route_source

    assert 'function buildMessageExportRequestBody(messageDiv, messageId, conversationId, role, extraFields = {})' in frontend_source
    assert 'requestBody.message_content_override = messageContentOverride;' in frontend_source
    assert "body: JSON.stringify(\n                await buildMessageExportRequestBody(messageDiv, messageId, conversationId, role)\n            )" in frontend_source
    assert 'delete requestBody.message_content_override;' in frontend_source

    print("✅ test_per_message_export_uses_content_override_contract passed!")
    return True


def test_auth_failure_unauthenticated():
    """Auth failure: an unauthenticated caller (no user_id) should get 401."""
    print("🔍 Testing auth failure – unauthenticated request...")

    for bad_user_id in (None, '', False):
        ok, status, err = _check_auth(bad_user_id)
        assert not ok, f"Auth should fail for user_id={bad_user_id!r}"
        assert status == 401, f"Expected 401, got {status}"
        assert err == 'User not authenticated', f"Unexpected error message: {err}"

    print("✅ test_auth_failure_unauthenticated passed!")
    return True


def test_ownership_failure_wrong_user():
    """Ownership failure: user requesting another user's conversation gets 403."""
    print("🔍 Testing ownership failure – wrong user...")

    conversation = {'id': 'conv-bob', 'user_id': 'user-bob'}
    requesting_user = 'user-alice'

    ok, status, err = _verify_ownership(conversation, requesting_user)

    assert not ok, "Ownership check should fail"
    assert status == 403, f"Expected 403, got {status}"
    assert err == 'Access denied', f"Unexpected error message: {err}"

    print("✅ test_ownership_failure_wrong_user passed!")
    return True


def test_ownership_failure_missing_conversation():
    """Ownership failure: conversation not found should return 404."""
    print("🔍 Testing ownership failure – conversation not found...")

    ok, status, err = _verify_ownership(None, 'user-alice')

    assert not ok, "Ownership check should fail for missing conversation"
    assert status == 404, f"Expected 404, got {status}"
    assert err == 'Conversation not found', f"Unexpected error message: {err}"

    print("✅ test_ownership_failure_missing_conversation passed!")
    return True


def test_normalize_content_variants():
    """Content normalisation handles strings, lists, and dicts correctly."""
    print("🔍 Testing content normalisation...")

    # Plain string – unchanged
    assert _normalize_content('hello') == 'hello'

    # List of text parts
    result = _normalize_content([
        {'type': 'text', 'text': 'Part 1'},
        {'type': 'text', 'text': 'Part 2'},
    ])
    assert result == 'Part 1\nPart 2', f"Unexpected: {result!r}"

    # Image entry in list
    result = _normalize_content([
        {'type': 'text', 'text': 'Before image'},
        {'type': 'image_url', 'image_url': {'url': 'https://example.com/img.png'}},
    ])
    assert '[Image]' in result, "Image entries should render as [Image]"

    # Dict with type=text
    assert _normalize_content({'type': 'text', 'text': 'Hi'}) == 'Hi'

    # None / empty
    assert _normalize_content(None) == ''
    assert _normalize_content('') == ''

    print("✅ test_normalize_content_variants passed!")
    return True


def test_markdown_export_no_timestamp():
    """Markdown export omits the timestamp line when timestamp is empty."""
    print("🔍 Testing Markdown export without timestamp...")

    markdown = _build_markdown_export('user', 'Hello!', 'User', '')

    assert '### User' in markdown
    assert 'Hello!' in markdown
    # No italicised timestamp line should be present
    lines = markdown.splitlines()
    italic_lines = [line for line in lines if line.startswith('*') and line.endswith('*')]
    assert not italic_lines, f"Should be no timestamp lines, found: {italic_lines}"

    print("✅ test_markdown_export_no_timestamp passed!")
    return True


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    tests = [
        test_happy_path_word_export,
        test_word_export_uses_word_formatting,
        test_email_export_uses_word_style_plain_text_and_message_subject,
        test_email_export_generates_subject_with_summary_model_helper,
        test_email_export_converts_inline_charts_to_png_download_payload,
        test_email_export_converts_inline_generated_images_to_png_download_payload,
        test_happy_path_markdown_export,
        test_export_word_route_definition_present,
        test_export_email_route_definition_present,
        test_email_export_frontend_uses_mailto_draft_endpoint,
        test_per_message_export_uses_content_override_contract,
        test_auth_failure_unauthenticated,
        test_ownership_failure_wrong_user,
        test_ownership_failure_missing_conversation,
        test_normalize_content_variants,
        test_markdown_export_no_timestamp,
    ]
    results = []

    for test_fn in tests:
        print(f"\n🧪 Running {test_fn.__name__}...")
        try:
            results.append(test_fn())
        except Exception as exc:
            print(f"❌ {test_fn.__name__} failed: {exc}")
            import traceback
            traceback.print_exc()
            results.append(False)

    success = all(results)
    passed = sum(1 for r in results if r)
    print(f"\n📊 Results: {passed}/{len(results)} tests passed")
    sys.exit(0 if success else 1)
