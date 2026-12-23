# functions_orchestration_acts_on.py
"""What a follow-up request acts on: stated by the resolver, kept by the server, held by the plan.

Version: 1.0.262
Implemented in: 1.0.262

A follow-up names something an earlier turn gave: "label the whole plan", "check both". Before
1.0.262 the resolver wrote such a request out in words and nothing typed said what it was about.
In run 25 a request to label a map and its plan was planned as one sentence of text while the map
was offered and unused (USFS-03 turn 4), and a request about two layouts read only the turn that
held one of them (ARMY-07 turn 3).

The exchange is typed at both ends:

- ``resolver_outputs`` lists, for each earlier turn the resolver is shown, what that turn gave
  the person (``run_named_outputs``), each under a short id the server made for this call.
- ``normalize_acts_on`` reads the resolver's ``acts_on``: which of those the request acts on and
  whether it changes or reads each. An id the server did not list is refused.
- ``offered_acts_on`` keeps what can be bound this turn, once the offer is made, and
  ``acts_on_as_shown`` leaves out an answer whose text was edited or masked since.
- ``acts_on_findings`` says which entries a plan does not meet. Nothing here reads the request.

A change that cannot be made because what made the output is not available this turn is the
server's to say: ``earlier_output_notes`` records it on the plan and the reply states it.
"""

import json
from copy import deepcopy

from functions_orchestration_shown_outputs import (
    CAPABILITY_SHOWN_OUTPUTS, LATER_CHANGE_BIND, OUTPUT_KIND_ANSWER, OUTPUT_KIND_CHART, OUTPUT_KIND_IMAGE,
    answer_as_saved, run_named_outputs,
)


RELATION_CHANGE = 'change'
RELATION_READ = 'read'
ACTS_ON_RELATIONS = (RELATION_CHANGE, RELATION_READ)

# Why a resolver's reply could not be used, as closed reasons.
ACTS_ON_MISSING = 'missing_acts_on'
ACTS_ON_INVALID = 'invalid_acts_on'
ACTS_ON_UNKNOWN = 'unknown_acts_on_output'
ACTS_ON_DUPLICATE = 'duplicate_acts_on_output'
ACTS_ON_UNEXPECTED = 'unexpected_acts_on'

RULE_CHANGED_OUTPUT_NOT_REMADE = 'changed_output_not_remade'
RULE_ACTS_ON_NOT_READ = 'acts_on_not_read'
RULE_CHART_VALUES_NOT_BOUND = 'chart_values_not_bound'
# The plan rules whose refusal never ends a turn: the planner is told, and a plan that still does
# not meet one when it is not asked again stands, recorded as one that does. It is still held to
# every other rule.
STANDING_RULES = frozenset({
    RULE_CHANGED_OUTPUT_NOT_REMADE, RULE_ACTS_ON_NOT_READ, RULE_CHART_VALUES_NOT_BOUND,
})

# Why an earlier output could not be changed this turn, by what made it. Server-decided.
MAKER_UNAVAILABLE_REASONS = {
    'action_invoke': 'The action that made it is not available for this request.',
    'agent_invoke': 'The agent that made it is not available for this request.',
    'generate_image': 'Images cannot be generated for this request.',
    'render_file': 'Files cannot be created for this request.',
}

# The same line for a plan that stood without making the output again.
NOT_REMADE_REASON = 'The plan for this reply did not make it again.'

# Added to the resolver's contract for a call that lists earlier outputs.
ACTS_ON_INSTRUCTIONS = """

Entries of previous_source_requests list in outputs what that turn gave the user: its answer and
each map, chart, image, file or operation it showed, each with an id, its kind and its name. Add a
seventh field to the JSON object:
  "acts_on": [{"output": "<id of a listed output>", "relation": "change" | "read"}]
acts_on lists every listed output the latest request is about, each once. relation is change when
the request asks for that output itself to be different, and read when the request uses it, asks
about it, checks it or makes something else from it. A follow_up always includes acts_on; it is an
empty array when the request is about none of them. It is an empty array for any other relationship."""


class ActsOnError(ValueError):
    """The resolver's ``acts_on`` could not be used. ``reason`` is one of the closed reasons."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def resolver_outputs(runs, entries):
    """What each earlier turn gave the person, under ids made for one resolver call.

    ``entries`` are the run ledger's, so only turns still visible in the conversation are named;
    ``runs`` are the conversation's saved runs. Returns ``{run id: [{id, kind, name, results,
    maker}]}``. The ids say nothing: the turn's place in the list and the output's in the turn.
    """
    by_id = {run.get('id'): run for run in runs or () if isinstance(run, dict)}
    listed = {}
    for turn, entry in enumerate(entries or (), 1):
        run = by_id.get(entry.get('run_id')) if isinstance(entry, dict) else None
        outputs = run_named_outputs(run) if run is not None else []
        if outputs:
            listed[entry['run_id']] = [
                {'id': f'o{turn}_{position}', **output} for position, output in enumerate(outputs, 1)
            ]
    return listed


def shown_to_resolver(outputs):
    """The part of a turn's outputs the resolver is given: never an alias or a maker."""
    return [{key: output[key] for key in ('id', 'kind', 'name')} for output in outputs or ()]


def normalize_acts_on(value, listed, relationship):
    """The outputs the resolver says the request acts on, as the server's own facts.

    A resolver that was shown no output states nothing. A reply that leaves the field out, names
    an id the server did not list, names one twice or gives another relation is refused with its
    closed reason. A question states nothing about what the request acts on.
    """
    known = {
        output['id']: {'run_id': run_id, **output} for run_id, outputs in (listed or {}).items() for output in outputs
    }
    if not known or relationship == 'clarification':
        return []
    if value is None:
        if relationship == 'follow_up':
            raise ActsOnError(ACTS_ON_MISSING)
        return []
    if not isinstance(value, list) or any(
        not isinstance(item, dict) or not isinstance(item.get('output'), str)
        or item.get('relation') not in ACTS_ON_RELATIONS for item in value
    ):
        raise ActsOnError(ACTS_ON_INVALID)
    if value and relationship != 'follow_up':
        raise ActsOnError(ACTS_ON_UNEXPECTED)
    named = [item['output'] for item in value]
    if any(name not in known for name in named):
        raise ActsOnError(ACTS_ON_UNKNOWN)
    if len(named) != len(set(named)):
        raise ActsOnError(ACTS_ON_DUPLICATE)
    return [
        {
            'relation': item['relation'],
            **{key: deepcopy(known[item['output']][key])
               for key in ('kind', 'name', 'run_id', 'results', 'maker') if key in known[item['output']]},
        }
        for item in value
    ]


def acts_on_run_ids(resolution):
    """The runs that hold what the request acts on: each is offered, whatever the request names."""
    return {
        entry['run_id'] for entry in (resolution or {}).get('acts_on') or ()
        if isinstance(entry, dict) and isinstance(entry.get('run_id'), str)
    }


def offered_acts_on(entries, aliases):
    """The entries a plan of this turn can meet, and how many it cannot.

    An entry keeps the results this turn is offered. One whose results are no longer kept or
    accessible is left out and counted: no plan could bind it.
    """
    kept = []
    for entry in entries or ():
        results = [alias for alias in entry.get('results') or () if alias in aliases]
        if results:
            kept.append({**entry, 'results': results})
    return kept, len(entries or ()) - len(kept)


def acts_on_answer_ids(entries, runs):
    """The messages of the answers the request acts on, by run id."""
    acted_on = {entry['run_id'] for entry in entries or () if entry.get('kind') == OUTPUT_KIND_ANSWER}
    return {
        run['id']: run['assistant_message_id'] for run in runs
        if run.get('id') in acted_on and run.get('assistant_message_id')
    }


def acts_on_as_shown(entries, runs, messages):
    """The entries a plan may be held to, and how many are left out.

    An answer the person edited or masked no longer shows its saved text. The kept result still
    holds the original, so a plan is never told to read it: the conversation gives the text as it
    stands now.
    """
    shown = {message['id']: message for message in messages}
    answers = {
        run_id for run_id, message_id in acts_on_answer_ids(entries, runs).items()
        if answer_as_saved(next(run for run in runs if run.get('id') == run_id), shown.get(message_id))
    }
    kept = [
        entry for entry in entries or () if entry.get('kind') != OUTPUT_KIND_ANSWER or entry.get('run_id') in answers
    ]
    return kept, len(entries or ()) - len(kept)


def _enabled_steps(plan):
    return [
        step for step in plan.get('steps') or ()
        if isinstance(step, dict) and step.get('enabled', True)
    ]


def _same_maker(step, maker):
    """Whether a step makes the output again.

    For a capability that works on its own content (an action, an agent) the maker is that very
    action or agent. An image or a file is made again by any step of its capability: the same
    spreadsheet in another format is still made by a file step.
    """
    if step.get('capability_id') != maker.get('capability_id'):
        return False
    row = CAPABILITY_SHOWN_OUTPUTS.get(maker['capability_id']) or {}
    if row.get('later_change') != LATER_CHANGE_BIND:
        return True
    name = row.get('maker_argument')
    arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
    return name is None or arguments.get(name) == maker.get(name)


def _draws_chart(step):
    arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
    return 'chart' in (arguments.get('visuals') or ())


def maker_available(maker, *, capability_ids, action_refs, agent_names):
    """Whether what made an output can run in this turn, by the turn's own catalogs."""
    capability_id = maker.get('capability_id')
    if capability_id not in capability_ids:
        return False
    if capability_id == 'action_invoke':
        return maker.get('action_ref') in action_refs
    if capability_id == 'agent_invoke':
        return maker.get('agent_name') in agent_names
    return True


def acts_on_observation(feedback):
    """What the planner is told, once, about earlier outputs its plan does not read."""
    return (
        'An observation about that plan. It is not a refusal. '
        + json.dumps({'observation': {
            'code': RULE_ACTS_ON_NOT_READ, **feedback, 'plan_accepted_if_returned_unchanged': True,
        }}, sort_keys=True)
        + ' Return the same plan if it needs none of these, or a complete plan that reads them. '
        'Return one JSON object.'
    )


def acts_on_findings(plan, entries, reads, lineage, available):
    """Which entries a plan does not meet, as ``(rule, entry facts)`` pairs.

    ``reads`` are the earlier results the plan's enabled steps bind. ``lineage(aliases)`` gives
    those results and every offered result they were made from. ``available(maker)`` says whether
    a maker can run this turn.

    - Every entry is read: some step binds the output, or a result it was made from. A change to
      an image is not held to this: an image is made from its prompt, which the planner is given
      as a fact, and binding the old one would put it into the new one.
    - A change is made: some step makes the output again, unless what made it is not available.
      A chart an action drew may also be drawn by an answer step.
    """
    steps, found = _enabled_steps(plan), []
    for entry in entries or ():
        maker = entry.get('maker')
        facts = {
            'kind': entry.get('kind'), 'name': entry.get('name'), 'relation': entry.get('relation'),
            'results': list(entry.get('results') or ()),
        }
        changed = entry.get('relation') == RELATION_CHANGE
        if changed and maker and available(maker) and not any(
            _same_maker(step, maker) or (entry.get('kind') == OUTPUT_KIND_CHART and _draws_chart(step))
            for step in steps
        ):
            found.append((RULE_CHANGED_OUTPUT_NOT_REMADE, {**facts, 'made_by': dict(maker)}))
        if changed and entry.get('kind') == OUTPUT_KIND_IMAGE:
            continue
        behind = lineage(facts['results'])
        if not reads & behind:
            found.append((RULE_ACTS_ON_NOT_READ, {
                **facts, 'made_from': sorted(behind - set(facts['results'])),
            }))
    return found


def earlier_output_notes(entries, available, not_remade=()):
    """The changes this turn does not make: what made the output is not available, or the plan stood
    without making it again (``not_remade``, as ``changed_output_not_remade`` listed them)."""
    return [
        {'kind': entry.get('kind'), 'name': entry.get('name'), 'not_remade': True} for entry in not_remade
    ] + [
        {'kind': entry.get('kind'), 'name': entry.get('name'), 'capability_id': entry['maker']['capability_id']}
        for entry in entries or ()
        if entry.get('relation') == RELATION_CHANGE and entry.get('maker') and not available(entry['maker'])
    ]
