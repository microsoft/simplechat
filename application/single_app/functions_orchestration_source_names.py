# functions_orchestration_source_names.py
"""Sources by name: a model reads and writes a short label in place of each document ID.

Version: 0.261.502
Implemented in: 0.261.502

A document ID is a long opaque string. A model that must copy one into every step that reads a
document sometimes changes it, drops one, or writes one it was never given, and its plan is
refused for that. Nothing about the request was wrong.

``SourceNames`` is the boundary. Before a model is called, every document ID in what it is
sent is replaced by a label (``doc:1``, ``doc:2``, ...). After its reply is parsed, a label in
the place of an ID is replaced by that ID. The rest of the application never sees a label, and
the model never sees one of this request's IDs, so to the model the label is the document's ID.

- The mapping is exact and mechanical. An ID is replaced wherever it stands as a whole token.
  A label is replaced where it is a whole value or a whole key.
- A label inside longer text the model wrote (an instruction, a title) is replaced by the
  document's file name, so a person or a later step reads a name, not a label.
- A label the request does not have is left as written. The plan's own check then refuses it
  as a document that is not available, by the code it already has.
- With no documents the mapping changes nothing, so every caller uses the same code.

``source_coverage`` and ``source_coverage_note`` say which selected sources a plan does not
read: once to the planner as an observation, to the person on the plan, and after the answer.
A selected source a step gives a workflow to read when it runs is accounted for, not unused: the
workflow's proposal or run lists it, and nothing says it was left out (from 1.0.306).

Design: section 7.4 of docs/explanation/features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md.
"""

import re

SOURCES_BY_NAME_SETTING = 'enable_chat_orchestration_sources_by_name'
LABEL_PREFIX = 'doc:'
# A label or an ID is a whole token when no character of an identifier touches it.
_TOKEN = r'A-Za-z0-9_\-'
_LABEL_IN_TEXT = re.compile(rf'(?<![{_TOKEN}:])doc:[1-9][0-9]{{0,5}}(?![{_TOKEN}:])')
SOURCE_COVERAGE_HEADING = 'Selected sources this answer did not use:'
SOURCE_COVERAGE_OBSERVATION = 'selected_sources_unused'


def sources_by_name_enabled(settings):
    return (settings or {}).get(SOURCES_BY_NAME_SETTING) is True


class SourceNames:
    """The labels of one request's documents, and the mapping in both directions."""

    def __init__(self, document_ids=(), file_names=None):
        ids = [value for value in dict.fromkeys(document_ids or ()) if isinstance(value, str) and value]
        self.labels = {document_id: f'{LABEL_PREFIX}{index}' for index, document_id in enumerate(ids, 1)}
        self.ids = {label: document_id for document_id, label in self.labels.items()}
        self.file_names = {
            document_id: name for document_id, name in (file_names or {}).items()
            if document_id in self.labels and isinstance(name, str) and name
        }
        # Longest first, so an ID that begins with another ID is matched whole.
        ordered = sorted(self.labels, key=len, reverse=True)
        self._ids_in_text = re.compile(
            rf'(?<![{_TOKEN}])(?:' + '|'.join(re.escape(value) for value in ordered) + rf')(?![{_TOKEN}])'
        ) if ordered else None

    @classmethod
    def of(cls, enabled, *id_lists, file_names=None):
        """The names for these documents, in order, or a mapping that changes nothing."""
        if enabled is not True:
            return cls()
        return cls(
            [value for ids in id_lists for value in (ids or ()) if isinstance(value, str)], file_names,
        )

    def __bool__(self):
        return bool(self.labels)

    # --- what a model is sent ----------------------------------------------------------

    def _text_out(self, text):
        return self._ids_in_text.sub(lambda match: self.labels[match.group(0)], text)

    def outbound(self, value):
        """A copy in which every document ID is its label: in values, in keys and inside text."""
        if not self.labels:
            return value
        if isinstance(value, str):
            return self._text_out(value)
        if isinstance(value, dict):
            return {
                (self._text_out(key) if isinstance(key, str) else key): self.outbound(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [self.outbound(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.outbound(item) for item in value)
        return value

    # --- what a model replied ----------------------------------------------------------

    def _text_in(self, text):
        if text in self.ids:
            return self.ids[text]
        if LABEL_PREFIX not in text:
            return text

        def name(match):
            file_name = self.file_names.get(self.ids.get(match.group(0)))
            return f'"{file_name}"' if file_name else match.group(0)

        return _LABEL_IN_TEXT.sub(name, text)

    def inbound(self, value):
        """A copy in which a label is its document ID, and a label inside text is a file name."""
        if not self.labels:
            return value
        if isinstance(value, str):
            return self._text_in(value)
        if isinstance(value, dict):
            return {
                (self.ids.get(key, key) if isinstance(key, str) else key): self.inbound(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [self.inbound(item) for item in value]
        return value


ACTION_LABEL_PREFIX = 'act:'


class ActionNames:
    """The labels of one request's actions, and the mapping in both directions.

    An action reference is a long opaque string, and two references of one person's actions
    are the same for most of their length. The planner copied them. In one test run a plan
    whose step said to read spacecraft telemetry carried the reference of a ticket lookup,
    out of seven actions offered, and the turn was answered from a blocked lookup
    (0.261.552). From 0.261.553 the planner reads and writes ``act:1``, ``act:2``, ... as it
    reads ``doc:N`` for a document, and the server puts the reference back before any check.
    A label the request does not have is left as written, so the plan's own check refuses it
    by name.
    """

    def __init__(self, action_refs=()):
        refs = [value for value in dict.fromkeys(action_refs or ()) if isinstance(value, str) and value]
        self.labels = {ref: f'{ACTION_LABEL_PREFIX}{index}' for index, ref in enumerate(refs, 1)}
        self.refs = {label: ref for ref, label in self.labels.items()}
        ordered = sorted(self.labels, key=len, reverse=True)
        self._refs_in_text = re.compile('|'.join(re.escape(value) for value in ordered)) if ordered else None

    @classmethod
    def of(cls, enabled, action_refs):
        return cls(action_refs) if enabled is True else cls()

    def __bool__(self):
        return bool(self.labels)

    def outbound(self, value):
        """A copy in which every action reference is its label, in values and inside text."""
        if not self.labels:
            return value
        if isinstance(value, str):
            return self._refs_in_text.sub(lambda match: self.labels[match.group(0)], value)
        if isinstance(value, dict):
            return {key: self.outbound(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return type(value)(self.outbound(item) for item in value)
        return value

    def inbound(self, value):
        """A copy in which a value that is exactly a label is its action reference."""
        if not self.labels:
            return value
        if isinstance(value, str):
            return self.refs.get(value, value)
        if isinstance(value, dict):
            return {key: self.inbound(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.inbound(item) for item in value]
        return value


class BoundaryNames:
    """Every naming of one request, applied together where a model is sent or replies."""

    def __init__(self, *namings):
        self.namings = [naming for naming in namings if naming is not None]

    def __bool__(self):
        return any(bool(naming) for naming in self.namings)

    def outbound(self, value):
        for naming in self.namings:
            value = naming.outbound(value)
        return value

    def inbound(self, value):
        for naming in reversed(self.namings):
            value = naming.inbound(value)
        return value


def scope_continued(seeds):
    """Whether the turn stated no sources and read the chat's latest stated ones (from 1.0.200)."""
    scope = (seeds or {}).get('source_scope') if isinstance(seeds, dict) else None
    return isinstance(scope, dict) and scope.get('origin') == 'continued'


def source_coverage(
    selected_document_ids, used_document_ids, file_names=None, *, continued=False, workflow_input_ids=None,
):
    """Which selected sources a plan does not read, for the plan to carry. ``None`` when it reads all.

    ``workflow_input_ids`` are the documents a step of the plan gives a workflow to read when it
    runs (``workflow_input_document_ids``). A selected one the plan does not read now is not unused:
    it is recorded in ``workflow_inputs``, where nothing tells the person it was left out (from
    1.0.306; run 26, WF-06 and WF-10 proposed a workflow that reads both selected sources and the
    reply said the answer "did not read any of the 2 selected sources"). It is still not counted as
    read: the answer did not read it.
    """
    used = set(used_document_ids or ())
    handed = set(workflow_input_ids or ())
    selected = [value for value in dict.fromkeys(selected_document_ids or ()) if isinstance(value, str) and value]
    not_read = [value for value in selected if value not in used]
    unused = [value for value in not_read if value not in handed]
    to_workflow = [value for value in not_read if value in handed]
    if not not_read:
        return None
    names = file_names if isinstance(file_names, dict) else {}

    def row(value):
        return {
            'document_id': value,
            **({'file_name': names[value]} if isinstance(names.get(value), str) and names[value] else {}),
        }

    return {
        # The person selected nothing this turn: its sources are the chat's (from 1.0.200).
        **({'scope': 'continued'} if continued is True else {}),
        'selected_count': len(selected),
        'unused': [row(value) for value in unused],
        **({'workflow_inputs': [row(value) for value in to_workflow]} if to_workflow else {}),
    }


def _inline(name):
    """A file name as inline code, so a name cannot add links, formatting or lines."""
    return '`' + ' '.join(str(name).replace('`', "'").split()) + '`'


def _unused_names(coverage):
    unused = coverage.get('unused') if isinstance(coverage, dict) else None
    rows = [row for row in unused or () if isinstance(row, dict)]
    return [row['file_name'] for row in rows if isinstance(row.get('file_name'), str) and row['file_name']], len(rows)


def source_coverage_review(coverage):
    """What the plan says, for review, about the selected sources it does not read."""
    names, count = _unused_names(coverage)
    if not count:
        return ''
    if len(names) == count:
        return f'The plan does not read these selected sources: {", ".join(names)}. Review this before running.'
    return f'The plan does not read {count} of the selected sources. Review this before running.'


def source_coverage_note(plan):
    """What the reply says after the answer about selected sources no step read, or ''.

    Application-owned text, from the plan's ``source_coverage``. Never raises.
    """
    coverage = plan.get('source_coverage') if isinstance(plan, dict) else None
    names, count = _unused_names(coverage)
    if not count or coverage.get('scope') == 'continued':
        # A turn that selected nothing is not told which of the chat's sources it left unread
        # (from 1.0.200); the plan still records them.
        return ''
    selected = coverage.get('selected_count')
    if type(selected) is int and count == selected and count > 1:
        # The answer read none of them (from 0.261.554): one sentence says so. A turn that only
        # confirmed something listed every selected file by name as a source it did not use.
        return f'This answer did not read any of the {count} selected sources.'
    if len(names) == count:
        return f'{SOURCE_COVERAGE_HEADING} ' + ', '.join(_inline(name) for name in names) + '.'
    return f'{count} of the selected sources were not used in this answer.'
