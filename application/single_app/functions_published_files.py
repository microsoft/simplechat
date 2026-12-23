# functions_published_files.py
"""Files an action's function saves in the conversation, and what a plan knows about them.

Version: 1.0.435
Implemented in: 1.0.435

A few action functions make a file the person can download: ``create_geojson_file`` and ``export_map``.
This module is the one statement of which functions those are and what a saved file's record holds. It
imports nothing from the application, so plugins, the action catalog, the plan rules, the answer step
and the end of a run all read it.

- A plugin declares its functions in ``PUBLISHED_FILE_FORMATS``, from ``PUBLISHING_FUNCTIONS`` here. No
  other function can save a file in an orchestrated step (functions_orchestration_execution_policy).
- A plan can promise a file only from an action the catalog says makes that format (``publishing_action_refs``).
- Whether one was made is read from the record the save itself wrote with the step, never from what a
  model wrote (``published_by_step``).
"""

GEOJSON_FORMAT = 'geojson'
KML_FORMAT = 'kml'

# Each publishing function and the formats it saves.
PUBLISHING_FUNCTIONS = {
    'create_geojson_file': (GEOJSON_FORMAT,),
    'export_map': (GEOJSON_FORMAT, KML_FORMAT),
}
PUBLISHED_FORMATS = (GEOJSON_FORMAT, KML_FORMAT)
# What a saved file's card says made it. V2 and the saved history read it as any other generated file.
PUBLISHED_FILE_CAPABILITY = 'action_file'

# The action types that offer a publishing function, written here because the action catalog must not
# load the plugins. A test holds them to the plugins' own constants.
_GEOSPATIAL_TYPE = 'geospatial'
_AZURE_MAPS_TYPE = 'azure_maps_openlayers'
_SHARED_MAP_SOURCE = 'shared_map_server'

CARD_FIELDS = (
    'capability', 'artifact_message_id', 'conversation_id', 'storage_scope', 'file_name', 'output_format', 'summary',
)
# The key of a step's saved result, and of a publishing function's own result.
PUBLISHED_FILES_KEY = 'published_files'
GENERATED_FILE_KEY = 'generated_file'

_STEP_CAPABILITIES = ('action_invoke', 'agent_invoke')
_MESSAGES = {
    'step_not_completed': 'The step that makes it did not finish.',
    'no_file': 'The action did not save the file.',
    'fewer_files': 'Only {made} of the {expected} planned files were saved.',
}


def published_file_formats(*function_names):
    """``PUBLISHED_FILE_FORMATS`` for a plugin that offers these publishing functions."""
    return {name: PUBLISHING_FUNCTIONS[name] for name in function_names}


def action_file_formats(action):
    """The formats a stored action can save, from its type and, for Azure Maps, its map source."""
    declared = action.get('type') if isinstance(action, dict) else None
    declared = declared.strip().lower() if isinstance(declared, str) else ''
    if declared == _GEOSPATIAL_TYPE:
        return list(PUBLISHING_FUNCTIONS['create_geojson_file'])
    fields = action.get('additionalFields') or action.get('additional_fields') if declared == _AZURE_MAPS_TYPE else None
    source = fields.get('map_source') if isinstance(fields, dict) else None
    if isinstance(source, str) and source.strip().lower() == _SHARED_MAP_SOURCE:
        return list(PUBLISHING_FUNCTIONS['export_map'])
    return []


def published_file_card(message, conversation_id, summary=''):
    """The card of a saved file, in the shape every generated file's card has."""
    return {
        'capability': PUBLISHED_FILE_CAPABILITY,
        'artifact_message_id': message['id'],
        'conversation_id': conversation_id,
        'storage_scope': 'chat',
        'file_name': message['file_name'],
        'output_format': message['output_format'],
        'summary': summary,
    }


def _card(value):
    if not isinstance(value, dict) or value.get('capability') != PUBLISHED_FILE_CAPABILITY:
        return None
    card = {key: value.get(key) for key in CARD_FIELDS}
    if not all(isinstance(item, str) for item in card.values()) or not card['artifact_message_id'] or not card['file_name']:
        return None
    return card


def published_files(values, conversation_id=None):
    """The cards in these saved step results, each file once. ``conversation_id`` leaves out any other's."""
    found = {}
    for value in values:
        for entry in (value.get(PUBLISHED_FILES_KEY) if isinstance(value, dict) else None) or ():
            card = _card(entry)
            if card and (conversation_id is None or card['conversation_id'] == conversation_id):
                found.setdefault(card['artifact_message_id'], card)
    return list(found.values())


def files_from_citations(citations, conversation_id):
    """The files a direct chat's or a workflow agent's calls saved, from the calls' own results."""
    found = []
    for citation in citations or ():
        result = citation.get('function_result') if isinstance(citation, dict) else None
        if (
            isinstance(result, dict) and citation.get('success') is not False
            and citation.get('function_name') in PUBLISHING_FUNCTIONS
        ):
            found.append({PUBLISHED_FILES_KEY: [result.get(GENERATED_FILE_KEY)]})
    return published_files(found, conversation_id)


def publishing_action_refs(actions):
    """The actions that make each format, from the catalog the planner is shown: ``{format: [action_ref]}``."""
    refs = {}
    for action in actions or ():
        if not isinstance(action, dict) or not isinstance(action.get('action_ref'), str):
            continue
        for file_format in action.get('file_formats') or ():
            if isinstance(file_format, str):
                refs.setdefault(file_format, []).append(action['action_ref'])
    return refs


def published_outputs(values):
    """The files behind the results an answer step reads, for its check: ``[{'kind', 'description'}]``."""
    return [
        {'kind': 'file', 'description': f'{card["file_name"]} {card["output_format"]}'} for card in published_files(values)
    ]


def published_by_step(plan, task_results, read_value, conversation_id):
    """The files each action and agent step saved, by step id.

    Read from the step's saved result, so a step an earlier attempt finished counts the same, and a file
    of an attempt whose result was not kept is not listed. ``read_value(reference)`` reads a retained
    value through the owning authorization service.
    """
    found = {}
    for step in plan.get('steps') or ():
        if not step.get('enabled', True) or step.get('capability_id') not in _STEP_CAPABILITIES:
            continue
        task = (task_results or {}).get(step['step_id'])
        if getattr(task, 'status', None) not in ('complete', 'partial'):
            continue
        cards = published_files((
            read_value(reference) for reference in getattr(task, 'outputs', None) or ()
            if reference.output_name == 'prepared'
        ), conversation_id)
        if cards:
            found[step['step_id']] = cards
    return found


def published_file_delivery(plan, statuses, made):
    """Whether each file the plan promised from an action was saved.

    Returns ``{'id', 'kind', 'state', 'message'}`` entries, the last only where it is not delivered.
    ``made`` is ``published_by_step``'s result. Files that render steps make are not here.
    """
    states = []
    for deliverable in plan.get('deliverables') or ():
        if deliverable.get('kind') != 'file' or deliverable.get('status') != 'planned':
            continue
        producers = [
            step for step in plan.get('steps') or ()
            if step.get('enabled', True) and step.get('capability_id') == 'action_invoke'
            and deliverable['id'] in (step.get('delivers') or ())
        ]
        if not producers:
            continue
        expected = max(len(producers), deliverable.get('quantity') or 1)
        count = sum(
            1 for step in producers for card in (made or {}).get(step['step_id']) or ()
            if card['output_format'] == deliverable.get('format')
        )
        state = {'id': deliverable['id'], 'kind': 'file', 'state': 'delivered'}
        if count < expected:
            unfinished = any(statuses.get(step['step_id']) not in ('completed', 'partial') for step in producers)
            reason = 'fewer_files' if count else 'step_not_completed' if unfinished else 'no_file'
            state.update(state='not_delivered', message=_MESSAGES[reason].format(made=count, expected=expected))
        states.append(state)
    return states
