#!/usr/bin/env python3
# test_office_diagram_png_rendering.py
"""
Functional test for Mermaid diagrams embedded as pictures in generated Office files.
Version: 0.261.498
Implemented in: 0.261.498

This test ensures that a Word, PDF, or PowerPoint file the assistant generates shows
each Mermaid diagram as a PNG picture instead of its raw code. Word and PDF replace each
top-level ```mermaid fence that has a drawn picture; a slide deck's diagram shape becomes
a picture fitted to its box. A diagram with no picture (Chromium unavailable, or source
that does not parse, or over the image budget) keeps its code, and never fails the file.

Chromium is replaced with synthetic PNGs here, so the test runs without a browser.
"""

import importlib
import io
import os
import sys
from pathlib import Path
from unicodedata import normalize
from unittest.mock import patch

import fitz
import pytest
from docx import Document
from PIL import Image
from pptx import Presentation

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from test_generated_file_structured_renderers import TextSource, ValueSource


ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / 'application' / 'single_app'
with patch.object(sys, 'path', [str(APP_ROOT), *sys.path]):
    exports = importlib.import_module('functions_generated_file_exports')
    adapters = importlib.import_module('functions_generated_office_adapters')
    office = importlib.import_module('functions_office_file_renderers')
    services = importlib.import_module('functions_orchestration_services')
    visuals = importlib.import_module('functions_export_visuals')


FLOWCHART = 'flowchart TD\n    A[Request] --> B{Approved?}\n    B -->|Yes| C[Ship]'
TITLED = '---\ntitle: Approval flow\n---\nflowchart LR\n    A --> B'
REPORT = (
    '# Process\n\nIntro.\n\n'
    f'```mermaid\n{FLOWCHART}\n```\n\n'
    f'```mermaid\n{TITLED}\n```\n\n'
    '```python\nprint("ordinary code")\n```\n\n'
    'Closing.\n'
)


def png_bytes(width=48, height=32):
    with Image.new('RGB', (width, height), (20, 120, 80)) as image, io.BytesIO() as stream:
        image.save(stream, format='PNG')
        return stream.getvalue()


def word_parts(file_content):
    document = Document(file_content)
    text = '\n'.join(paragraph.text for paragraph in document.paragraphs)
    return len(document.inline_shapes), text


def fake_chromium(drawn):
    """Stand in for the Chromium renderer: draw only the sources in ``drawn``."""

    def render(sources):
        assets = []
        for item in sources:
            source = item['source'] if isinstance(item, dict) else item
            if visuals.normalize_visual_source(source) in drawn:
                assets.append({
                    'kind': 'diagram', 'source': source,
                    'data_uri': visuals.build_export_visual_png_data_uri(png_bytes()),
                })
        return visuals.normalize_visual_assets(assets)

    return render


def test_report_diagram_sources_are_top_level_fences_only():
    """Only fences at the start of a line are diagrams; indented ones stay code."""
    content = REPORT + '\n- item\n  ```mermaid\n  flowchart LR\n  X-->Y\n  ```\n'
    assert office.report_diagram_sources(content) == [FLOWCHART, TITLED]


@pytest.mark.parametrize('renderer', ['docx', 'pdf'])
def test_report_diagrams_are_embedded_as_pictures(renderer):
    """Each diagram with a picture is an image, its code is gone, other code stays."""
    pictures = {FLOWCHART: png_bytes(), TITLED: png_bytes()}
    report = office.PreparedReport(REPORT, title='Report', diagrams=pictures)
    render = office.render_prepared_docx if renderer == 'docx' else office.render_prepared_pdf
    with render(report) as result:
        assert result.metadata['image_count'] == 2
        assert result.metadata['content_char_count'] == len(REPORT)
        if renderer == 'docx':
            image_count, text = word_parts(result.file_content)
        else:
            with fitz.open(stream=result.file_content.read(), filetype='pdf') as document:
                image_count = sum(len(page.get_images()) for page in document)
                # PDF typesetting turns "fl" into a ligature; compare the plain letters.
                text = normalize('NFKC', '\n'.join(page.get_text() for page in document))
    assert image_count == 2
    assert 'flowchart TD' not in text and 'flowchart LR' not in text
    assert 'Approval flow' in text, 'the titled diagram keeps its caption'
    assert 'ordinary code' in text


def test_diagram_without_picture_stays_a_code_block():
    """A diagram Chromium could not draw keeps its code; the file still renders."""
    report = office.PreparedReport(REPORT, diagrams={TITLED: png_bytes()})
    with office.render_prepared_docx(report) as result:
        image_count, text = word_parts(result.file_content)
    assert image_count == 1
    assert 'flowchart TD' in text and 'flowchart LR' not in text


def test_diagrams_over_the_image_budget_stay_code_instead_of_failing():
    """Diagrams share half the pixel budget; one that does not fit stays code."""
    limits = office.OfficeRenderLimits(max_total_image_pixels=2 * 48 * 32 + 10)
    report = office.PreparedReport(REPORT, diagrams={FLOWCHART: png_bytes(), TITLED: png_bytes()})
    with office.render_prepared_docx(report, limits=limits) as result:
        image_count, text = word_parts(result.file_content)
    assert image_count == 1
    assert 'flowchart LR' in text


def test_plain_text_reports_never_embed_diagrams():
    report = office.PreparedReport(REPORT, content_format='text', diagrams={FLOWCHART: png_bytes()})
    with office.render_prepared_docx(report) as result:
        image_count, text = word_parts(result.file_content)
    assert image_count == 0
    assert 'flowchart TD' in text


@pytest.mark.parametrize('output_format', ['docx', 'pdf'])
def test_generated_report_draws_its_diagrams_on_the_server(output_format, monkeypatch):
    """The generated-file bridge draws a Markdown report's diagrams before rendering."""
    requested = []

    def render(sources):
        requested.extend(sources)
        return fake_chromium({FLOWCHART, TITLED})(sources)

    monkeypatch.setattr(adapters, 'is_mermaid_server_rendering_available', lambda: True)
    monkeypatch.setattr(adapters, 'render_mermaid_visual_assets', render)
    source = TextSource([REPORT], len(REPORT), 'markdown')
    request = exports.GeneratedFileExportRequest(output_format, 'prepared_report_v1')
    with exports.build_generated_file_export(
        source=source, export_request=request, max_output_bytes=32 * 1024 * 1024,
    ) as result:
        assert result.metadata['image_count'] == 2
    assert requested == [FLOWCHART, TITLED]


def test_generated_report_keeps_code_when_chromium_is_unavailable(monkeypatch):
    monkeypatch.setattr(adapters, 'is_mermaid_server_rendering_available', lambda: False)
    source = TextSource([REPORT], len(REPORT), 'markdown')
    request = exports.GeneratedFileExportRequest('docx', 'prepared_report_v1')
    with exports.build_generated_file_export(
        source=source, export_request=request, max_output_bytes=32 * 1024 * 1024,
    ) as result:
        image_count, text = word_parts(result.file_content)
    assert image_count == 0
    assert 'flowchart TD' in text


def diagram_deck():
    return {
        'schema_version': 'prepared_slide_deck_v1',
        'slide_count': 1,
        'slides': [{
            'layout': 'title_and_content', 'title': 'Approval process',
            'shapes': [{
                'type': 'diagram', 'source': FLOWCHART,
                'box': {'left': 0.75, 'top': 1.5, 'width': 11.8, 'height': 5.5},
            }],
        }],
    }


def test_deck_diagram_shape_is_part_of_the_composition_schema():
    assert services.validate_composition_profile('prepared_slide_deck_v1', diagram_deck()) is True
    assert adapters.deck_diagram_sources(diagram_deck()) == [FLOWCHART]


def test_deck_diagram_with_picture_is_a_fitted_slide_picture():
    prepared = adapters.prepare_generated_slide_deck(diagram_deck(), diagram_pictures={FLOWCHART: png_bytes()})
    with office.render_prepared_pptx(prepared) as result:
        deck = Presentation(result.file_content)
    shapes = list(deck.slides[0].shapes)
    pictures = [shape for shape in shapes if shape.shape_type == 13]
    assert len(pictures) == 1
    assert not any(shape.has_text_frame and 'flowchart' in shape.text_frame.text for shape in shapes)
    picture = pictures[0]
    assert picture.width <= 11.8 * 914400 + 1 and picture.height <= 5.5 * 914400 + 1
    assert 'Flowchart' in picture._element.nvPicPr.cNvPr.get('descr')


def test_deck_diagram_without_picture_keeps_its_code():
    prepared = adapters.prepare_generated_slide_deck(diagram_deck(), diagram_pictures={})
    with office.render_prepared_pptx(prepared) as result:
        deck = Presentation(result.file_content)
    text = '\n'.join(shape.text_frame.text for shape in deck.slides[0].shapes if shape.has_text_frame)
    assert 'flowchart TD' in text


def test_generated_deck_draws_its_diagrams_on_the_server(monkeypatch):
    monkeypatch.setattr(adapters, 'is_mermaid_server_rendering_available', lambda: True)
    monkeypatch.setattr(adapters, 'render_mermaid_visual_assets', fake_chromium({FLOWCHART}))
    request = exports.GeneratedFileExportRequest('pptx', 'prepared_slide_deck_v1')
    with exports.build_generated_file_export(
        source=ValueSource(diagram_deck()), export_request=request, max_output_bytes=32 * 1024 * 1024,
    ) as result:
        assert result.metadata['image_count'] == 1


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
