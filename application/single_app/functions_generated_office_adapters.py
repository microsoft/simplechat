# functions_generated_office_adapters.py
"""Explicit-source bridges to the headless Office services, without publication."""

import io
import math
import re
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from dataclasses import fields, replace
from typing import Any, Callable, Iterable, Mapping, Optional

from jsonschema import Draft202012Validator, ValidationError

import functions_office_file_renderers as office
from functions_export_visuals import normalize_visual_source
from functions_mermaid_export import build_mermaid_alt_text
from functions_document_transform import (
    DocumentTransformError,
    DocumentTransformLimits,
    transform_document,
    validate_document_transform,
)
from functions_export_cleanup import ClosingExportResource
from functions_generated_export_contracts import (
    GeneratedFileExportError,
    GeneratedFileExportLimits,
    GeneratedFileExportStream,
    PREPARED_SLIDE_DIMENSIONS,
    PREPARED_SLIDE_TITLE_HEIGHT,
    PREPARED_SLIDE_TITLE_LEFT,
    PREPARED_SLIDE_TITLE_TOP,
)
from functions_generated_export_registry import (
    ASSEMBLED_DOCUMENT_PROFILE,
    DOCUMENT_TRANSFORM_PROFILE,
    EXACT_TABULAR_DEFAULT_SHEET_NAME,
    EXACT_TABULAR_WORKBOOK_PROFILE,
    GENERATED_IMAGE_REFERENCE_PATTERN,
    PREPARED_SLIDE_DECK_VERSION,
    get_prepared_slide_deck_schema,
    resolve_generated_file_export_format,
)
from functions_mermaid_server_render import (
    is_mermaid_server_rendering_available,
    render_mermaid_visual_assets,
)
from functions_structured_file_renderers import (
    _INVALID_XML_CHARACTERS,
    _OutputWriter,
    _SourceChecks,
    _iter_records,
    _render_text,
    _tabular_request_columns,
    _validate_column_names,
    _validate_export_limits,
    _validate_source_limits,
    _validate_value,
)


# The deck-local reference a drawn diagram is embedded under; it never leaves the renderer.
DECK_DIAGRAM_REFERENCE = 'simplechat-diagram:{index}'


class _PreparationChecks:
    def __init__(self, check):
        if check is not None and not callable(check):
            raise GeneratedFileExportError('invalid_options', 'An execution check must be callable.')
        self.check = check

    def run(self):
        if self.check is not None:
            self.check()


class _SourceFailureBoundary:
    """Remember escaping caller failures before an Office helper classifies them.

    In particular, InterruptedError is an OSError, not a retryable source outage.
    Checks still raise through the helper's normal cleanup path; only the adapter
    restores the original exception after that cleanup has completed.
    """

    def __init__(self):
        self.failure = None
        self.traceback = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if (
            exc_value is not None
            and not isinstance(exc_value, (StopIteration, GeneratorExit))
            and self.failure is None
        ):
            self.failure = exc_value
            self.traceback = traceback
        return False

    def call(self, callback, *args):
        with self:
            return callback(*args)

    def rows(self, records):
        with ClosingExportResource(records):
            while True:
                try:
                    record = self.call(next, records)
                except StopIteration:
                    return
                yield record

    def invoke(self, renderer, prepared, **kwargs):
        try:
            return renderer(prepared, **kwargs)
        except office.OfficeRenderError:
            if self.failure is None:
                raise
        # Re-raise outside the handler so the helper wrapper cannot replace the
        # caller's exception cause, identity, or cancellation classification.
        raise self.failure.with_traceback(self.traceback)


def _office_limits(limits, export_limits, max_output_bytes=None):
    limits = office.OfficeRenderLimits() if limits is None else limits
    if not isinstance(limits, office.OfficeRenderLimits) or any(
        type(getattr(limits, field.name)) is not int or getattr(limits, field.name) <= 0
        for field in fields(office.OfficeRenderLimits)
    ):
        raise GeneratedFileExportError('invalid_limit', 'Positive Office renderer limits are required.')
    return replace(
        limits,
        max_output_bytes=limits.max_output_bytes if max_output_bytes is None else min(
            max_output_bytes, limits.max_output_bytes,
        ),
        max_rows=min(export_limits.max_records, limits.max_rows),
    )


def _deck_text(value):
    if _INVALID_XML_CHARACTERS.search(value):
        raise GeneratedFileExportError('invalid_data', 'Prepared slide text must be valid XML text.')
    return value


def _box_facts(box):
    return {name: round(getattr(box, name), 3) for name in ('left', 'top', 'width', 'height')}


def _layout_refused(rule, **facts):
    """A slide layout refusal that names the rule it broke, in measurements only.

    Before 0.261.549 every layout refusal was one code, and the author of the slides was told
    a sentence listing every way a slide can fail to fit. Three decks in one test run were
    corrected twice from that sentence and came back unchanged (FAA-10, FDA-10, OAGT-07).
    """
    error = office.OfficeRenderError('layout_overflow')
    error.detail = {'rule': rule, **facts}
    return error


def _validate_slide_geometry(box, occupied, width, height, names=None):
    if box.left + box.width > width + 0.001 or box.top + box.height > height + 0.001:
        raise _layout_refused(
            'box_extends_outside_the_slide', box=_box_facts(box),
            slide_size={'width': round(width, 3), 'height': round(height, 3)},
        )
    for position, other in enumerate(occupied):
        if (
            min(box.left + box.width, other.left + other.width) > max(box.left, other.left) + 0.001
            and min(box.top + box.height, other.top + other.height) > max(box.top, other.top) + 0.001
        ):
            raise _layout_refused(
                'box_overlaps_another', box=_box_facts(box),
                overlaps=names[position] if names and position < len(names) else 'another shape',
                other_box=_box_facts(other),
            )
    occupied.append(box)


def _font_size_candidates(requested, minimum=8):
    candidates = [requested]
    start = int(math.floor(requested))
    for size in range(start, minimum - 1, -1):
        if size not in candidates:
            candidates.append(size)
    return tuple(candidates)


def _horizontally_overlaps(left, right):
    return min(left.left + left.width, right.left + right.width) > max(left.left, right.left) + 0.001


def _max_available_box_height(box, occupied, slide_height):
    if box.height < 0.5:
        return box.height
    limit_bottom = max(box.top + box.height, slide_height - 0.25)
    for other in occupied:
        if other is box:
            continue
        if _horizontally_overlaps(box, other) and other.top >= box.top + box.height - 0.001:
            limit_bottom = min(limit_bottom, other.top - 0.05)
    return max(box.height, limit_bottom - box.top)


def _fit_slide_text_box(box, paragraphs, requested_font, occupied, slide_height):
    candidates = _font_size_candidates(requested_font, minimum=8)
    max_height = _max_available_box_height(box, occupied, slide_height)
    for target_height in (
        (box.height,) if max_height <= box.height + 0.001 else (box.height, max_height)
    ):
        floor = 16 if target_height == box.height and max_height > box.height + 0.001 else 8
        for font_size in candidates:
            if font_size < floor:
                continue
            try:
                needed_height = 9
                for paragraph in paragraphs:
                    needed_height += office._slide_text_height(
                        paragraph.text, box.width, font_size, paragraph.level, paragraph.list_kind,
                    )
            except office.OfficeRenderError as exc:
                if exc.code != 'layout_overflow':
                    raise
                continue
            if needed_height <= target_height * 72:
                fitted_height = box.height if needed_height <= box.height * 72 else min(
                    target_height, math.ceil(needed_height) / 72.0,
                )
                return office.SlideBox(box.left, box.top, box.width, fitted_height), font_size
    facts = {
        'box': _box_facts(box), 'tallest_height_this_box_may_grow_to': round(max_height, 3),
        'smallest_font_size_tried': candidates[-1], 'paragraphs': len(paragraphs),
        'characters': sum(len(paragraph.text) for paragraph in paragraphs),
    }
    try:
        needed = 9
        for paragraph in paragraphs:
            needed += office._slide_text_height(
                paragraph.text, box.width, candidates[-1], paragraph.level, paragraph.list_kind,
            )
        facts['height_needed_at_that_font_size'] = round(needed / 72.0, 3)
    except office.OfficeRenderError as exc:
        if exc.code != 'layout_overflow':
            raise
        facts['a_word_is_wider_than_the_box_at_that_font_size'] = True
    raise _layout_refused('text_does_not_fit_its_box', **facts)


def _fit_slide_table(box, rows, columns, requested_font, occupied, slide_height):
    candidates = _font_size_candidates(requested_font, minimum=8)
    max_height = _max_available_box_height(box, occupied, slide_height)
    for target_height in (
        (box.height,) if max_height <= box.height + 0.001 else (box.height, max_height)
    ):
        floor = 10 if target_height == box.height and max_height > box.height + 0.001 else 8
        row_height_limit = target_height * 72 / len(rows)
        for font_size in candidates:
            if font_size < floor:
                continue
            max_cell_needed = 0
            fits = True
            for row in rows:
                for cell in row:
                    try:
                        needed_height = office._slide_text_height(cell, box.width / columns, font_size) + 9
                    except office.OfficeRenderError as exc:
                        if exc.code != 'layout_overflow':
                            raise
                        fits = False
                        break
                    max_cell_needed = max(max_cell_needed, needed_height)
                    if needed_height > row_height_limit:
                        fits = False
                        break
                if not fits:
                    break
            if fits:
                needed_total = max_cell_needed * len(rows)
                fitted_height = box.height if needed_total <= box.height * 72 else min(
                    target_height, math.ceil(needed_total) / 72.0,
                )
                return office.SlideBox(box.left, box.top, box.width, fitted_height), font_size
    facts = {
        'box': _box_facts(box), 'tallest_height_this_box_may_grow_to': round(max_height, 3),
        'smallest_font_size_tried': candidates[-1], 'rows': len(rows), 'columns': columns,
        'characters_in_the_longest_cell': max(len(cell) for row in rows for cell in row),
    }
    try:
        tallest = max(
            office._slide_text_height(cell, box.width / columns, candidates[-1]) + 9
            for row in rows for cell in row
        )
        facts['height_needed_at_that_font_size'] = round(tallest * len(rows) / 72.0, 3)
    except office.OfficeRenderError as exc:
        if exc.code != 'layout_overflow':
            raise
        facts['a_word_is_wider_than_its_column_at_that_font_size'] = True
    raise _layout_refused('table_does_not_fit_its_box', **facts)


def _schema_issues(value, schema, limit=8):
    """Where a prepared value departs from its schema: paths, rules and names, never content.

    A shape that matches none of the shape kinds is reported by the rules of the kind its
    ``type`` names, or by the kinds there are when it names none of them. Before 0.261.549
    the author was told only that the value did not match its schema.
    """
    issues = []

    def expected(issue):
        return issue.validator_value if type(issue.validator_value) in (str, int, float, bool, list) else None

    def add(issue):
        if len(issues) >= limit:
            return
        if issue.validator in ('oneOf', 'anyOf') and issue.context:
            kinds = [
                branch.get('properties', {}).get('type', {}).get('const')
                for branch in (
                    schema.get('$defs', {}).get(str(option.get('$ref', '')).rsplit('/', 1)[-1], option)
                    for option in issue.validator_value if isinstance(option, dict)
                )
            ]
            named = issue.instance.get('type') if isinstance(issue.instance, dict) else None
            if all(kinds) and named not in kinds:
                issues.append({
                    'path': [*issue.absolute_path, 'type'], 'rule': 'enum', 'expected': kinds,
                    'observed_type': type(named).__name__,
                })
                return
            branch = kinds.index(named) if all(kinds) and named in kinds else None
            for inner in issue.context:
                if branch is None or (inner.schema_path and inner.schema_path[0] == branch):
                    add(inner)
            return
        entry = {
            'path': list(issue.absolute_path), 'rule': issue.validator,
            'observed_type': type(issue.instance).__name__,
        }
        if expected(issue) is not None:
            entry['expected'] = expected(issue)
        if issue.validator == 'additionalProperties' and isinstance(issue.instance, dict):
            allowed = set((issue.schema or {}).get('properties') or ())
            entry['properties_not_in_the_schema'] = sorted(
                str(name)[:60] for name in issue.instance if name not in allowed
            )[:8]
            entry['properties_in_the_schema'] = sorted(allowed)
        if issue.validator == 'required' and isinstance(issue.instance, dict):
            entry['missing'] = [name for name in issue.validator_value if name not in issue.instance]
        issues.append(entry)

    for issue in Draft202012Validator(schema).iter_errors(value):
        add(issue)
        if len(issues) >= limit:
            break
    return issues


def _refuse_unavailable_images(value, available, limit=8):
    """Refuse image shapes whose reference the author was not supplied: paths only, never content."""
    issues = []
    for slide_index, slide in enumerate(value['slides']):
        for shape_index, shape in enumerate(slide['shapes']):
            if shape['type'] == 'image' and shape['source'] not in available:
                issues.append({
                    'path': ['slides', slide_index, 'shapes', shape_index, 'source'],
                    'rule': 'image_unavailable', 'images_supplied': len(available),
                })
                if len(issues) == limit:
                    break
        if len(issues) == limit:
            break
    if issues:
        error = GeneratedFileExportError(
            'invalid_data', 'The prepared slide deck places an image its author was not supplied.',
        )
        error.issues = issues
        raise error


def prepare_generated_slide_deck(
    value: Any, *, limits: Optional[GeneratedFileExportLimits] = None,
    office_limits: Optional[office.OfficeRenderLimits] = None,
    check: Optional[Callable[[], Any]] = None,
    diagram_pictures: Optional[Mapping[str, bytes]] = None,
    available_images: Optional[Iterable[str]] = None,
) -> office.PreparedDeck:
    """Validate composition JSON before persistence; never compose or render slides.

    Structural, count, geometry, physical text-fit and configured-size validation
    happens here. Image references remain opaque server-resolved asset identifiers.

    ``diagram_pictures`` (from ``draw_diagram_pictures``) is supplied only when rendering.
    A diagram shape with a picture becomes that picture, fitted to its box. One without a
    picture, because Chromium is unavailable or the Mermaid source does not parse, is
    written as its code in the same box. Validation before persistence passes nothing and
    checks the shape's structure and geometry only.

    ``available_images``, when given, are the image references the deck's author was
    supplied (from 1.0.212). An image shape naming any other is refused as ``invalid_data``
    with the shape's path and the rule ``image_unavailable``, so its author can take it out
    before the file is rendered. A workflow task is supplied none; a chat step's images are
    placed by its own composition (``place_deck_images``) and it passes ``None``.
    """
    limits = GeneratedFileExportLimits() if limits is None else limits
    _validate_export_limits(limits, 1)
    renderer_limits = _office_limits(office_limits, limits)
    checks = _PreparationChecks(check)
    checks.run()
    _validate_value(value, limits, checks, PREPARED_SLIDE_DECK_VERSION)
    try:
        Draft202012Validator(get_prepared_slide_deck_schema()).validate(value)
    except ValidationError as exc:
        error = GeneratedFileExportError('invalid_data', 'The prepared slide deck does not match its JSON schema.')
        error.issues = _schema_issues(value, get_prepared_slide_deck_schema())
        raise error from exc
    if value['slide_count'] != len(value['slides']):
        error = GeneratedFileExportError('count_mismatch', 'The declared slide count does not match the prepared slides.')
        error.issues = [{'slide_count_declared': value['slide_count'], 'slides_prepared': len(value['slides'])}]
        raise error
    if available_images is not None:
        _refuse_unavailable_images(value, frozenset(available_images))
    if len(value['slides']) > renderer_limits.max_slides:
        error = office.OfficeRenderError('limit_exceeded')
        error.detail = {
            'rule': 'slides_over_limit', 'slide_limit': renderer_limits.max_slides,
            'slides_prepared': len(value['slides']),
        }
        raise error
    size = value.get('size', 'wide')
    width, height = PREPARED_SLIDE_DIMENSIONS[size]
    slides = []
    shape_count = 0
    cell_count = 0
    image_count = 0
    diagram_references = {}
    deck_images = {}
    for slide_number, slide in enumerate(value['slides'], start=1):
        checks.run()
        try:
            prepared_slide, shape_count, cell_count, image_count = _prepare_slide(
                slide, width, height, renderer_limits, checks, diagram_pictures, diagram_references,
                deck_images, shape_count, cell_count, image_count,
            )
        except office.OfficeRenderError as exc:
            if exc.code == 'layout_overflow':
                # Which slide, beside the shape and the rule the refusal already names.
                exc.detail = {'slide_number': slide_number, **(exc.detail or {'rule': 'content_does_not_fit'})}
            raise
        slides.append(prepared_slide)
    checks.run()
    return office.PreparedDeck(
        tuple(slides), value['slide_count'], title=_deck_text(value.get('title', '')), size=size,
        images=deck_images,
    )


def _prepare_slide(
    slide, width, height, renderer_limits, checks, diagram_pictures, diagram_references,
    deck_images, shape_count, cell_count, image_count,
):
    """One slide, validated and fitted. A layout refusal names the shape it is about."""
    slide_title = _deck_text(slide['title'])
    slide_notes = _deck_text(slide.get('notes', ''))
    names = []
    if slide['layout'] == 'title_and_content':
        title_box = office.SlideBox(
            PREPARED_SLIDE_TITLE_LEFT, PREPARED_SLIDE_TITLE_TOP,
            width - 2 * PREPARED_SLIDE_TITLE_LEFT, PREPARED_SLIDE_TITLE_HEIGHT,
        )
        try:
            office._slide_title_font_size(slide_title, title_box)
        except office.OfficeRenderError as exc:
            if exc.code != 'layout_overflow':
                raise
            raise _layout_refused(
                'title_does_not_fit_the_title_rectangle', title_rectangle=_box_facts(title_box),
                title_characters=len(slide_title), title_lines=slide_title.count('\n') + 1,
                smallest_title_font_size_tried=14,
            ) from exc
        occupied = [title_box]
        names.append('the title rectangle')
    else:
        occupied = []
    shapes = []
    shape_count += len(slide['shapes'])
    if shape_count > renderer_limits.max_shapes:
        raise office.OfficeRenderError('limit_exceeded')
    shape_boxes = []
    shape_number = 0
    try:
        for shape_number, shape in enumerate(slide['shapes'], start=1):
            box = office.SlideBox(**shape['box'])
            _validate_slide_geometry(box, occupied, width, height, names)
            names.append(f'shape number {shape_number}')
            shape_boxes.append(box)
        for index, shape in enumerate(slide['shapes']):
            shape_number = index + 1
            box = shape_boxes[index]
            if shape['type'] == 'text_box':
                paragraphs = []
                for paragraph in shape['paragraphs']:
                    _deck_text(paragraph['text'])
                    if paragraph.get('url') is not None:
                        _deck_text(paragraph['url'])
                        office._safe_link(paragraph['url'], allow_fragment=False)
                    paragraphs.append(office.SlideParagraph(**paragraph))
                paragraphs_tuple = tuple(paragraphs)
                fitted_box, fitted_font = _fit_slide_text_box(
                    box, paragraphs_tuple, shape.get('font_size', 18), occupied, height,
                )
                occupied[occupied.index(box)] = fitted_box
                prepared = office.SlideTextBox(fitted_box, paragraphs_tuple, fitted_font)
            elif shape['type'] == 'table':
                columns = len(shape['rows'][0])
                if any(len(row) != columns for row in shape['rows']):
                    raise GeneratedFileExportError('invalid_data', 'Prepared slide tables must be rectangular.')
                cell_count += len(shape['rows']) * columns
                if cell_count > renderer_limits.max_cells or columns > renderer_limits.max_columns:
                    raise office.OfficeRenderError('limit_exceeded')
                rows = tuple(tuple(_deck_text(cell) for cell in row) for row in shape['rows'])
                fitted_box, fitted_font = _fit_slide_table(
                    box, rows, columns, shape.get('font_size', 12), occupied, height,
                )
                occupied[occupied.index(box)] = fitted_box
                prepared = office.SlideTable(fitted_box, rows, shape.get('header', True), fitted_font)
            elif shape['type'] == 'diagram':
                source = normalize_visual_source(_deck_text(shape['source']))
                if not source:
                    raise GeneratedFileExportError('invalid_data', 'A slide diagram requires Mermaid source.')
                alt = _deck_text(shape.get('alt', '')) or build_mermaid_alt_text(source)
                picture = diagram_pictures.get(source) if diagram_pictures is not None else None
                if diagram_pictures is None or picture is not None:
                    image_count += 1
                    if image_count > renderer_limits.max_images:
                        raise office.OfficeRenderError('limit_exceeded')
                    reference = diagram_references.setdefault(
                        source, DECK_DIAGRAM_REFERENCE.format(index=len(diagram_references) + 1),
                    )
                    if picture is not None:
                        deck_images[reference] = picture
                    prepared = office.SlideImage(box, reference, alt)
                else:
                    paragraphs_tuple = tuple(
                        office.SlideParagraph(text=line) for line in source.split('\n')
                    )
                    fitted_box, fitted_font = _fit_slide_text_box(
                        box, paragraphs_tuple, 12, occupied, height,
                    )
                    occupied[occupied.index(box)] = fitted_box
                    prepared = office.SlideTextBox(fitted_box, paragraphs_tuple, fitted_font)
            else:
                image_count += 1
                if image_count > renderer_limits.max_images:
                    raise office.OfficeRenderError('limit_exceeded')
                if re.fullmatch(GENERATED_IMAGE_REFERENCE_PATTERN, shape['source']) is None:
                    raise GeneratedFileExportError('invalid_data', 'Prepared images require an opaque asset reference.')
                prepared = office.SlideImage(box, shape['source'], _deck_text(shape.get('alt', '')))
            shapes.append(prepared)
            checks.run()
    except office.OfficeRenderError as exc:
        if exc.code == 'layout_overflow' and shape_number:
            exc.detail = {'shape_number': shape_number, **(exc.detail or {'rule': 'content_does_not_fit'})}
        raise
    return office.PreparedSlide(
        slide_title, tuple(shapes), slide_notes, slide['layout'],
    ), shape_count, cell_count, image_count


def deck_diagram_sources(value):
    """The distinct Mermaid sources a prepared slide deck's diagram shapes carry."""
    sources = []
    slides = value.get('slides') if isinstance(value, dict) else None
    for slide in slides if isinstance(slides, list) else ():
        shapes = slide.get('shapes') if isinstance(slide, dict) else None
        for shape in shapes if isinstance(shapes, list) else ():
            if isinstance(shape, dict) and shape.get('type') == 'diagram' and isinstance(shape.get('source'), str):
                source = normalize_visual_source(shape['source'])
                if source and source not in sources:
                    sources.append(source)
    return sources


def _collect_report_text(source, request, limits, checks, renderer_limits):
    byte_limit = min(limits.max_value_bytes, renderer_limits.max_input_bytes)
    if source.character_count > byte_limit:
        raise GeneratedFileExportError('value_limit', 'The complete report exceeds the input byte limit.')
    with io.BytesIO() as buffer:
        writer = _OutputWriter(
            buffer, byte_limit, checks, limit_code='value_limit',
            limit_message='The complete report exceeds the input byte limit.',
        )
        _render_text(writer, source, request, limits, checks)
        checks.run()
        return buffer.getvalue().decode('utf-8')


def _workbook_records(source, request, columns, limits, checks):
    expected_keys = set(columns)
    with ClosingExportResource(_iter_records(source, limits, checks, request.profile)) as records:
        for record in records:
            if set(record) != expected_keys:
                raise GeneratedFileExportError('invalid_data', 'Every workbook row must match the declared columns.')
            for value in record.values():
                if type(value) not in (str, int, float, bool, type(None)):
                    raise office.OfficeRenderError('unsupported_content')
                if type(value) is float and (
                    (value == 0 and math.copysign(1, value) < 0)
                    or float(format(value, '.15g')) != value
                ):
                    raise office.OfficeRenderError('unsupported_content')
            yield record


def _image_resolver(callback, checks, boundary):
    if callback is None:
        return None

    def resolve(reference):
        if type(reference) is not str or re.fullmatch(GENERATED_IMAGE_REFERENCE_PATTERN, reference) is None:
            raise GeneratedFileExportError('invalid_data', 'Images require an opaque server-resolved asset reference.')
        boundary.call(checks.run)
        content = boundary.call(callback, reference)
        boundary.call(checks.run)
        return content

    return resolve


def _render_assembled_document(source, request, entry, *, max_output_bytes, check, limits, document_reader):
    """Assemble a merged file again from its original files and deliver it only if identical."""
    # The merge engine and its assemblers load only when a merged file is rendered.
    from functions_document_merge_assembly import DocumentAssemblyError, assembled_output_format, reassemble_document

    if not callable(document_reader):
        raise GeneratedFileExportError('unsupported_source', 'A merged file needs its original files.')
    limits = GeneratedFileExportLimits() if limits is None else limits
    _validate_source_limits(source, limits, max_output_bytes, check)
    checks = _SourceChecks(source, check)
    checks.run()
    value = source.read_value()
    try:
        if assembled_output_format(value) != entry.format_id:
            raise GeneratedFileExportError('unsupported_source', 'This merged file is a different format.')
        merged, content_sha256 = reassemble_document(
            value, document_reader, max_output_bytes=max_output_bytes, check=checks.run,
        )
    except DocumentAssemblyError as exc:
        raise GeneratedFileExportError(exc.code, exc.message) from exc
    try:
        checks.run()
        return GeneratedFileExportStream(
            file_content=merged.open_stream(), output_format=entry.format_id, media_type=entry.media_type,
            size_bytes=merged.size_bytes, content_sha256=content_sha256, record_count=0,
            profile=request.profile, source_kind=source.kind, file_extension=entry.file_extension,
            character_count=None, metadata={'renderer_profile': request.profile},
        )
    except BaseException:
        merged.close()
        raise


def draw_diagram_pictures(sources):
    """PNG pictures of Mermaid diagram sources, keyed by their normalized source.

    Drawn with the Chromium the container image already installs, the same library code
    the browser uses. A diagram that cannot be drawn is simply absent, and so is every
    diagram when Chromium is unavailable: the renderer then keeps it as a code block.
    """
    if not sources or not is_mermaid_server_rendering_available():
        return {}
    return {
        asset['normalized_source']: asset['image_bytes']
        for asset in render_mermaid_visual_assets(list(sources))
    }


def _render_generated_office_source(
    source, request, *, max_output_bytes, check=None, limits=None, office_limits=None,
    image_resolver=None, document_reader=None, document_transform_source_reader=None, phase=None,
):
    """Render one explicit source as an Office file.

    ``phase(name)``, when given, times each named part of the work: ``source_read``,
    ``diagrams`` and ``content_check`` here, and the renderer's own parts (from 1.0.9).
    """
    entry = resolve_generated_file_export_format(request, getattr(source, 'kind', None))
    if entry.renderer_id != 'office':
        raise GeneratedFileExportError('unsupported_format', 'This Office export format is not supported.')
    if image_resolver is not None and (not entry.rich_media or not callable(image_resolver)):
        raise GeneratedFileExportError('invalid_options', 'This export does not accept the supplied image resolver.')
    if phase is not None and not callable(phase):
        raise GeneratedFileExportError('invalid_options', 'A phase timer must be callable.')
    timed = phase if phase is not None else (lambda name: nullcontext())
    if document_transform_source_reader is not None and request.profile != DOCUMENT_TRANSFORM_PROFILE:
        raise GeneratedFileExportError('invalid_options', 'Only a transformed file reads a reference document.')
    if request.profile == DOCUMENT_TRANSFORM_PROFILE:
        if document_reader is not None:
            raise GeneratedFileExportError('invalid_options', 'A transformed file requires its reference reader.')
        return _render_document_transform(
            source, request, entry, max_output_bytes=max_output_bytes, check=check,
            limits=limits, office_limits=office_limits, image_resolver=image_resolver,
            document_transform_source_reader=document_transform_source_reader,
        )
    if request.profile == ASSEMBLED_DOCUMENT_PROFILE:
        return _render_assembled_document(
            source, request, entry, max_output_bytes=max_output_bytes, check=check, limits=limits,
            document_reader=document_reader,
        )
    if document_reader is not None:
        raise GeneratedFileExportError('invalid_options', 'Only a merged file reads original files.')
    limits = GeneratedFileExportLimits() if limits is None else limits
    _validate_source_limits(source, limits, max_output_bytes, check)
    renderer_limits = _office_limits(office_limits, limits, max_output_bytes)
    checks = _SourceChecks(source, check)
    checks.run()
    boundary = _SourceFailureBoundary()
    renderer_checks = office.OfficeRenderChecks(source_check=lambda: boundary.call(checks.run), phase=phase)
    arguments = {'limits': renderer_limits, 'checks': renderer_checks}
    rows = None
    with ExitStack() as resources:
        if entry.format_id == 'xlsx':
            columns = _validate_column_names(
                _tabular_request_columns(source, request), limits, checks, label='XLSX',
            )
            sheet_name = request.sheet_name
            if sheet_name is None and request.profile == EXACT_TABULAR_WORKBOOK_PROFILE:
                sheet_name = EXACT_TABULAR_DEFAULT_SHEET_NAME
            rows = resources.enter_context(ClosingExportResource(
                boundary.rows(_workbook_records(source, request, columns, limits, checks)),
            ))
            prepared = office.PreparedWorkbook((
                office.PreparedSheet(sheet_name, columns, rows, checks.expected_count),
            ))
            renderer = office.render_prepared_xlsx
        elif entry.format_id in ('docx', 'pdf'):
            with timed('source_read'):
                content = _collect_report_text(source, request, limits, checks, renderer_limits)
            content_format = 'markdown' if source.kind == 'markdown' else 'text'
            diagrams = {}
            if content_format == 'markdown' and entry.rich_media:
                with timed('diagrams'):
                    diagrams = draw_diagram_pictures(office.report_diagram_sources(content))
                checks.run()
            prepared = office.PreparedReport(
                content, content_format=content_format,
                title=request.title if request.title is not None else '',
                diagrams=diagrams,
            )
            renderer = office.render_prepared_docx if entry.format_id == 'docx' else office.render_prepared_pdf
        elif entry.format_id == 'pptx':
            with timed('source_read'):
                value = source.read_value()
            with timed('diagrams'):
                diagram_pictures = draw_diagram_pictures(deck_diagram_sources(value)) if entry.rich_media else {}
            checks.run()
            with timed('content_check'):
                prepared = prepare_generated_slide_deck(
                    value, limits=limits, office_limits=renderer_limits, check=checks.run,
                    diagram_pictures=diagram_pictures,
                )
            renderer = office.render_prepared_pptx
        else:
            raise GeneratedFileExportError('unsupported_format', 'This Office renderer is not supported.')
        if entry.rich_media:
            arguments['image_resolver'] = _image_resolver(image_resolver, checks, boundary)
        checks.run()
        rendered = resources.enter_context(ClosingExportResource(
            boundary.invoke(renderer, prepared, **arguments),
        ))
        if rows is not None:
            rows.close()
        checks.run()
        expected_count = checks.expected_count
        if entry.format_id == 'xlsx' and rendered.metadata.get('record_count') != expected_count:
            raise GeneratedFileExportError('count_mismatch', 'The rendered workbook count is inconsistent.')
        if source.kind in ('text', 'markdown') and rendered.metadata.get('content_char_count') != expected_count:
            raise GeneratedFileExportError('count_mismatch', 'The rendered report character count is inconsistent.')
        result = GeneratedFileExportStream(
            file_content=rendered.file_content, output_format=entry.format_id, media_type=rendered.media_type,
            size_bytes=rendered.size_bytes, content_sha256=rendered.content_sha256,
            record_count=expected_count if source.kind == 'records' else 0,
            profile=request.profile, source_kind=source.kind, file_extension=entry.file_extension,
            character_count=expected_count if source.kind in ('text', 'markdown') else None,
            metadata={**rendered.metadata, 'renderer_profile': rendered.profile},
        )
        resources.pop_all()
        return result


def _render_document_transform(
    source, request, entry, *, max_output_bytes, check, limits, office_limits,
    image_resolver, document_transform_source_reader,
):
    """Apply retained operations to authorized native bytes, with no content preparation."""
    if not callable(document_transform_source_reader):
        raise GeneratedFileExportError('unsupported_source', 'A transformed file needs its reference document.')
    limits = GeneratedFileExportLimits() if limits is None else limits
    _validate_source_limits(source, limits, max_output_bytes, check)
    renderer_limits = _office_limits(office_limits, limits, max_output_bytes)
    defaults = DocumentTransformLimits()
    transform_limits = replace(
        defaults,
        max_source_bytes=min(defaults.max_source_bytes, renderer_limits.max_input_bytes),
        max_output_bytes=renderer_limits.max_output_bytes,
        max_json_bytes=min(defaults.max_json_bytes, limits.max_value_bytes),
        max_json_nodes=min(defaults.max_json_nodes, limits.max_value_nodes),
        max_json_depth=min(defaults.max_json_depth, limits.max_depth),
    )
    checks = _SourceChecks(source, check)
    boundary = _SourceFailureBoundary()
    with ExitStack() as resources:
        try:
            boundary.call(checks.run)
            value = boundary.call(source.read_value)
            prepared = validate_document_transform(
                value, limits=transform_limits, check=lambda: boundary.call(checks.run),
            )
            if prepared['output_format'] != entry.format_id:
                raise GeneratedFileExportError('invalid_data', 'The prepared transformation has a different output format.')
            content = boundary.call(document_transform_source_reader, deepcopy(prepared['reference']['handle']))
            boundary.call(checks.run)
            rendered = resources.enter_context(ClosingExportResource(transform_document(
                content, prepared, limits=transform_limits,
                check=lambda: boundary.call(checks.run),
                image_resolver=_image_resolver(image_resolver, checks, boundary),
            )))
            boundary.call(checks.run)
        except DocumentTransformError as exc:
            if boundary.failure is not None:
                raise boundary.failure.with_traceback(boundary.traceback)
            code, message = {
                'reference_changed': ('source_changed', 'The reference document changed; prepare the edits again.'),
                'invalid_limits': ('invalid_limit', 'Positive transformation limits are required.'),
                'resource_limit': ('value_limit', 'The document transformation exceeds its resource limits.'),
                'source_too_large': ('size_limit', 'The reference document exceeds its size limit.'),
                'input_too_large': ('size_limit', 'The reference document exceeds its size limit.'),
                'output_too_large': ('size_limit', 'The transformed document exceeds its size limit.'),
                'active_content': ('unsupported_content', 'The reference document contains unsafe active content.'),
                'unsafe_xml': ('unsupported_content', 'The reference document contains unsafe XML.'),
                'encrypted_document': ('unsupported_content', 'Encrypted reference documents cannot be transformed.'),
                'adapter_unavailable': ('unsupported_format', 'This document transformation format is unavailable.'),
                'cancelled': ('cancelled', 'Document transformation was cancelled.'),
            }.get(exc.code, ('invalid_data', 'The document transformation data or package is invalid.'))
            raise GeneratedFileExportError(code, message) from exc
        result = GeneratedFileExportStream(
            file_content=rendered.file_content, output_format=entry.format_id, media_type=rendered.media_type,
            size_bytes=rendered.size_bytes, content_sha256=rendered.content_sha256, record_count=0,
            profile=request.profile, source_kind=source.kind, file_extension=entry.file_extension,
            character_count=None, metadata={**rendered.metadata, 'renderer_profile': request.profile},
        )
        resources.pop_all()
        return result
