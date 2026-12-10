# functions_gap_loop.py
"""The gap loop: what follows an answer that states a gap in what was gathered.

Version: 1.0.145
Implemented in: 1.0.145

An answer's check can say that the answer met a requirement only by stating that what was
gathered does not hold it (``met_by: stated_gap``), and what would fill each such gap
(``gap_kinds``). This module is the one rule for a gap that another gather could fill
(``information_missing``). It reads no storage and calls no model: the orchestration harness
asks it at the answer step (``functions_orchestration_composition``), and classic chat's web
coverage check can ask it the same way.

- The planner decides, with a typed reply (``GAP_REPLY_KINDS``): ``gather``, a plan with steps
  that gather again, or ``cannot_be_filled`` with one of ``CANNOT_BE_FILLED_REASONS``. It is
  given the gap and what each step read and returned. Before 1.0.145 the server decided: it
  held an answer only while something stayed unread, and counted the turn's unused web search
  as unread. In run 21 three answers were held for gaps in the person's own records, the
  planner rightly added no web search, and its plan was refused; each held turn then took
  96 to 275 seconds to deliver the answer it already had. One answer whose web search had
  missed what was asked was not held, because the plan had read the web once.
- Again means not a repeat (``step_definition``): a step whose capability, arguments and inputs
  are those of a completed step reads what was read. Another query, another source, or a
  deeper read of a source already read is new.
- ``cannot_be_filled`` delivers the answer at once, with nothing run again. So does a reply the
  planner could not correct within its allowance, a spent call budget, and a decision that
  could not be made. Each has its own code (``GAP_OUTCOMES``).
- A gather plan is run by the next attempt. A further round is asked for only while the round
  before it returned evidence no earlier gather of the turn returned, and the answer still
  states a gap, within the turn's round limit (``returned_new_evidence``).
- Each round records whether its gaps closed (``gap_closure``). A gap the claim check listed as
  one of its items is found again in the next check by what it covers (``gap_anchors``): the
  claim check numbers its items in the order it lists them, and the next attempt's check lists
  them again, so an item's id there can name another item.

Design: docs/explanation/features/ORCHESTRATION_GATHER_AGAIN.md.
"""

import hashlib
import json

# What the planner may reply when it is asked about a gap. ``gather`` is a plan.
GAP_REPLY_GATHER = 'gather'
GAP_REPLY_CANNOT_BE_FILLED = 'cannot_be_filled'
GAP_REPLY_KINDS = (GAP_REPLY_GATHER, GAP_REPLY_CANNOT_BE_FILLED)
# Why no gather can fill a gap, as the planner says it. Closed: any other value is corrected.
CANNOT_BE_FILLED_READ_IN_FULL = 'sources_read_in_full'
CANNOT_BE_FILLED_NOT_REACHABLE = 'not_in_reachable_sources'
CANNOT_BE_FILLED_NEEDS_THE_PERSON = 'needs_the_person'
CANNOT_BE_FILLED_REASONS = (
    CANNOT_BE_FILLED_READ_IN_FULL, CANNOT_BE_FILLED_NOT_REACHABLE, CANNOT_BE_FILLED_NEEDS_THE_PERSON,
)

# What happened to a gap at the answer step. ``gather`` holds the answer for the next attempt;
# every other outcome delivers it now with the gap stated, and is the code its record names.
GAP_GATHER = GAP_REPLY_GATHER
GAP_CANNOT_BE_FILLED = GAP_REPLY_CANNOT_BE_FILLED
# The planner's replies were refused until its correction allowance was spent, or it failed.
GAP_NO_PLAN_ACCEPTED = 'no_plan_accepted'
# Nothing could ask the planner: no decider for this attempt, or one that raised.
GAP_DECISION_UNAVAILABLE = 'decision_unavailable'
# The turn's budget of model calls is spent, so the planner is not asked.
GAP_TURN_CALL_BUDGET = 'turn_call_budget'
# A later round: the round before it returned nothing no earlier gather of the turn returned.
GAP_NO_NEW_EVIDENCE = 'no_new_evidence'
GAP_OUTCOMES = (
    GAP_GATHER, GAP_CANNOT_BE_FILLED, GAP_NO_PLAN_ACCEPTED, GAP_DECISION_UNAVAILABLE,
    GAP_TURN_CALL_BUDGET, GAP_NO_NEW_EVIDENCE,
)

# Whether a gap a round set out to fill closed, by the requirement's id in the next check.
GAP_CLOSED = 'closed'
GAP_OPEN = 'open'
GAP_NOT_CHECKED = 'not_checked'

# How a satisfied requirement was met, as the answer check says it (functions_task_completeness).
_MET_BY_ANSWER = 'answer'
_MET_BY_STATED_GAP = 'stated_gap'
_INFORMATION_MISSING = 'information_missing'
# What identifies one returned source: a web page by its address, a document excerpt by its
# chunk, and a document by its identity and page where nothing finer is given.
_CITATION_IDENTITY = ('url', 'citation_id', 'document_id', 'page_number', 'chunk_sequence')
# What a claim item of the answer check covers, which every check of the turn names alike: the
# parts of the person's request, which the server numbers, and the plan's deliverables.
_ANCHOR_FIELDS = ('request_parts', 'deliverables')


def step_definition(step):
    """What a step does, whatever its step ID: its capability, arguments and inputs.

    Two steps with one definition read the same thing. A step whose definition is not that of
    any completed step is new: another query, another source, or a deeper read.
    """
    step = step if isinstance(step, dict) else {}
    return json.dumps(
        {name: step.get(name) for name in ('capability_id', 'arguments', 'inputs')},
        sort_keys=True, ensure_ascii=False, default=str,
    )


def information_gaps(stated_gaps):
    """The stated gaps that another gather could fill (``information_missing``)."""
    return [
        gap for gap in stated_gaps or ()
        if isinstance(gap, dict) and _INFORMATION_MISSING in (gap.get('gap_kinds') or (_INFORMATION_MISSING,))
    ]


def _citation_key(citation):
    identity = {
        name: citation.get(name) for name in _CITATION_IDENTITY
        if isinstance(citation.get(name), (str, int)) and not isinstance(citation.get(name), bool)
    }
    if not identity:
        return None
    return hashlib.sha256(
        json.dumps(identity, sort_keys=True, ensure_ascii=False).encode('utf-8'),
    ).hexdigest()


def gathered_evidence(citations):
    """What one gather step returned, as the loop keeps it: a count and a digest per source.

    ``sources`` is how many sources the step's result cited; ``keys`` the SHA-256 of each one's
    identity (``_CITATION_IDENTITY``), so a later round can tell a source it already had from
    one it did not. Identifiers only: no title, text or address is kept.
    """
    cited = [citation for citation in citations or () if isinstance(citation, dict)]
    keys = sorted({key for key in map(_citation_key, cited) if key})
    return {'sources': len(cited), 'keys': keys}


def returned_new_evidence(gap_round, gathered):
    """Whether the round's gather steps returned a source no earlier gather of the turn did.

    ``gap_round`` is what was saved when the round's plan was accepted (``gap_round_facts``):
    its gather step IDs and the sources the turn had returned until then. ``gathered`` is what
    each gather step of this attempt returned, by step ID.
    """
    if not isinstance(gap_round, dict):
        return False
    seen = set(gap_round.get('seen') or ())
    gathered = gathered if isinstance(gathered, dict) else {}
    return any(
        key not in seen
        for step_id in gap_round.get('gather_step_ids') or ()
        for key in (gathered.get(step_id) or {}).get('keys') or ()
    )


def gap_anchors(requirement_ids, items):
    """What each requirement covers, by the claim item the check listed for it.

    ``items`` are the answer check's claim items (``claim_items`` on its state): each has an
    ``id`` (``i1``, ``i2`` in the order the check listed them), the ``request_parts`` of the
    person's request it covers, numbered by the server from the person's own words, and the
    plan's ``deliverables`` it names. The ids are listed again by every attempt's check; what
    an item covers is named alike by every check of the turn. Returns ``{id: {'request_parts',
    'deliverables'}}`` for each requirement that is a claim item covering something. A
    requirement that is not one, such as a narrative answer's fixed obligation
    (``requested_content``), keeps its own id from check to check.
    """
    wanted = {value for value in requirement_ids or () if isinstance(value, str)}
    anchors = {}
    for item in items or ():
        if not isinstance(item, dict) or item.get('id') not in wanted:
            continue
        cover = {
            name: sorted({value for value in item.get(name) or () if isinstance(value, str)})
            for name in _ANCHOR_FIELDS
        }
        if any(cover.values()):
            anchors[item['id']] = cover
    return anchors


def _covers(anchor, cover):
    """Whether two claim items share a request part or a deliverable."""
    return any(
        set(anchor.get(name) or ()) & set(cover.get(name) or ())
        for name in _ANCHOR_FIELDS
    )


def gap_round_facts(round_number, gather_step_ids, gaps, gathered, *, earlier=None, anchors=None):
    """What is saved with a round's accepted plan, for the attempt that runs it.

    ``round``: this round's number, from 1. ``gather_step_ids``: the steps of the plan that
    gather again. ``gap_ids``: the requirements whose gaps the round sets out to fill.
    ``anchors``: what each of those that is a claim item covers (``gap_anchors``), by which the
    next check's items are matched to it. ``evidence``: what each gather step of the turn
    returned until now, by step ID, so a step the next attempt reuses keeps its count.
    ``seen``: the digests of every source returned.
    """
    evidence = {}
    for source in ((earlier or {}).get('evidence') or {}, gathered or {}):
        for step_id, facts in source.items():
            if isinstance(step_id, str) and isinstance(facts, dict):
                evidence[step_id] = {
                    'sources': facts.get('sources') if type(facts.get('sources')) is int else 0,
                    'keys': sorted({key for key in facts.get('keys') or () if isinstance(key, str)}),
                }
    gap_ids = sorted({gap['id'] for gap in gaps or () if isinstance(gap, dict) and isinstance(gap.get('id'), str)})
    anchors = anchors if isinstance(anchors, dict) else {}
    return {
        'round': int(round_number),
        'gather_step_ids': sorted({value for value in gather_step_ids or () if isinstance(value, str)}),
        'gap_ids': gap_ids,
        'anchors': {
            gap_id: {
                name: sorted({value for value in anchors[gap_id].get(name) or () if isinstance(value, str)})
                for name in _ANCHOR_FIELDS
            }
            for gap_id in gap_ids if isinstance(anchors.get(gap_id), dict)
        },
        'evidence': evidence,
        'seen': sorted({key for facts in evidence.values() for key in facts['keys']}),
    }


def gap_closure(gap_round, requirements, items=()):
    """Whether each gap a round set out to fill closed, by the next check's requirements.

    A gap that was a claim item (``anchors``) is the next check's requirements whose claim items
    (``items``) cover one of its request parts or deliverables; any other gap is the requirement
    with its id. ``open``: one of them was met again only by stating the gap. ``closed``: each
    was met by the answer itself. ``not_checked``: the check has none of them, or one it left
    unmet, unless it states no information gap at all and met every requirement, which closes
    every gap. Returns ``[{'id', 'outcome'}]`` in the round's order.
    """
    if not isinstance(gap_round, dict):
        return []
    rows = {item.get('id'): item for item in requirements or () if isinstance(item, dict)}
    stated = [
        item for item in rows.values()
        if item.get('met_by') == _MET_BY_STATED_GAP
        and _INFORMATION_MISSING in (item.get('gap_kinds') or (_INFORMATION_MISSING,))
    ]
    anchors = gap_round.get('anchors') if isinstance(gap_round.get('anchors'), dict) else {}
    covers = gap_anchors(rows, items)
    closure = []
    for gap_id in gap_round.get('gap_ids') or ():
        anchor = anchors.get(gap_id)
        if isinstance(anchor, dict):
            matched = [rows[item_id] for item_id, cover in covers.items() if _covers(anchor, cover)]
        else:
            matched = [rows[gap_id]] if gap_id in rows else []
        if any(row.get('met_by') == _MET_BY_STATED_GAP for row in matched):
            outcome = GAP_OPEN
        elif matched and all(
            row.get('status') == 'satisfied' and row.get('met_by') == _MET_BY_ANSWER for row in matched
        ):
            outcome = GAP_CLOSED
        elif not stated and rows and all(item.get('status') == 'satisfied' for item in rows.values()):
            outcome = GAP_CLOSED
        else:
            outcome = GAP_NOT_CHECKED
        closure.append({'id': gap_id, 'outcome': outcome})
    return closure


def gap_decision(outcome, **facts):
    """A decider's typed answer. ``outcome`` is one of ``GAP_OUTCOMES``; facts are codes and counts."""
    if outcome not in GAP_OUTCOMES:
        raise ValueError('A gap decision names an unknown outcome.')
    return {'outcome': outcome, **{name: value for name, value in facts.items() if value is not None}}
