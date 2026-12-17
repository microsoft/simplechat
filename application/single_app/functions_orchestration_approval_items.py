# functions_orchestration_approval_items.py
"""An email or a meeting invite prepared for the person's approval, as a deliverable of a plan.

Version: 1.0.270
Implemented in: 1.0.270

Before 1.0.270 a plan could not say that the user had asked for something to approve. In run 25
two turns asked for an email and a meeting for their approval (TRE-15, OIG-10); their plans wrote
the text in the answer and no card was ever made, and nothing noticed.

This module is the one statement of what such an item is. It imports nothing from the application,
so the action catalog, the plan rules, the answer step and the end of the run all read it.

- ``APPROVAL_ITEMS`` names the two items and the Microsoft 365 function that makes each.
- An item can be promised only by an action whose function holds it on a card until the person
  decides (``HOLDING_MODE``). ``holding_action_refs`` reads that from the catalog.
- Whether one was made is read from the receipts of the step's own calls (``held_items``), never
  from what a model wrote. A step that was to make a meeting and made an email made no meeting.
- ``approval_delivery`` compares the cards a step made with the items it was to make. Each item the
  plan states needs a card of its own: the receipt has the number of the item its call was, which the
  step's gate gave it. Two cards for one item are one item. Where an item has no card, none of its
  kind is stated as delivered, and the note names the missing one.
"""

import json


KIND_APPROVAL_ITEM = 'approval_item'
ITEM_EMAIL = 'email'
ITEM_MEETING = 'meeting'
APPROVAL_ITEMS = {ITEM_EMAIL: 'send_mail', ITEM_MEETING: 'create_calendar_invite'}
ITEM_OF_FUNCTION = {function: item for item, function in APPROVAL_ITEMS.items()}
# The one delivery mode in which nothing leaves until the person approves the card.
HOLDING_MODE = 'draft_manual'

_PLURALS = {ITEM_EMAIL: 'emails', ITEM_MEETING: 'meeting invites'}
_CARD_NAMES = {ITEM_EMAIL: 'Email', ITEM_MEETING: 'Meeting invite'}
REASON_STEP_NOT_COMPLETED = 'step_not_completed'
REASON_NO_CARD = 'no_card'
REASON_FEWER_CARDS = 'fewer_cards'
APPROVAL_DELIVERY_MESSAGES = {
    REASON_STEP_NOT_COMPLETED: (
        'The step that prepares it did not finish. A card it already made is still yours to approve or cancel.'
    ),
    REASON_NO_CARD: 'No approval card was made for it.',
    REASON_FEWER_CARDS: 'Only {held} of the {expected} planned {items} are on approval cards.',
}


def holding_action_refs(actions, item):
    """The actions of the catalog that hold this item on a card until the person approves it."""
    function = APPROVAL_ITEMS[item]
    return [
        action['action_ref'] for action in actions or ()
        if isinstance(action, dict) and isinstance(action.get('action_ref'), str) and any(
            isinstance(capability, dict) and capability.get('function_name') == function
            and capability.get('delivery_mode') == HOLDING_MODE
            for capability in action.get('operation_capabilities') or ()
        )
    ]


def _receipt_result(receipt):
    result = receipt.get('result')
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return None
    return result if isinstance(result, dict) else None


def held_items(receipts):
    """The emails and invites a step's calls put on a card: ``[{'item', 'subject', 'card', 'number'}]``.

    ``number`` is the plan's item the call was, or None where the plan states none.
    Read from the receipts of calls that were made. A call that is answered again from its receipt,
    as when a step continues after a form, is the same card and counts once.
    """
    found, seen = [], set()
    for receipt in receipts if isinstance(receipts, list) else ():
        if not isinstance(receipt, dict) or not isinstance(receipt.get('function_name'), str):
            continue
        item = ITEM_OF_FUNCTION.get(receipt['function_name'].rpartition(':')[2])
        result = _receipt_result(receipt)
        if (
            item is None or result is None or result.get('error')
            or result.get('delivery_mode') != HOLDING_MODE or result.get('pending_user_action') is not True
        ):
            continue
        action = result.get('pending_action') if isinstance(result.get('pending_action'), dict) else {}
        card = action.get('id') or json.dumps(result, sort_keys=True, default=str)
        if card in seen:
            continue
        seen.add(card)
        subject = action.get('subject')
        found.append({
            'item': item, 'card': card, 'subject': subject.strip() if isinstance(subject, str) else '',
            'number': receipt.get('item'),
        })
    return found


def _receipts_of(value):
    receipts = value.get('operation_receipts') if isinstance(value, dict) else None
    return receipts if isinstance(receipts, list) else []


def held_outputs(values):
    """The cards behind the results an answer step reads, for its check: ``[{'kind', 'description'}]``."""
    return [
        {
            'kind': KIND_APPROVAL_ITEM,
            'description': _CARD_NAMES[entry['item']] + (f' "{entry["subject"]}"' if entry['subject'] else '')
            + ', put on a card for the person to approve; this run did not send it',
        }
        for entry in held_items([receipt for value in values for receipt in _receipts_of(value)])
    ]


def _planned_items(plan):
    return [
        deliverable for deliverable in plan.get('deliverables') or ()
        if deliverable.get('kind') == KIND_APPROVAL_ITEM and deliverable.get('status') == 'planned'
    ]


def _producers(plan, deliverable):
    return [
        step for step in plan.get('steps') or ()
        if step.get('enabled', True) and deliverable['id'] in (step.get('delivers') or ())
    ]


def approval_functions(plan):
    """The functions each step calls for an item the plan promises for approval, by step id."""
    functions = {}
    for deliverable in _planned_items(plan):
        for step in _producers(plan, deliverable):
            functions.setdefault(step['step_id'], set()).add(APPROVAL_ITEMS[deliverable['item']])
    return functions


def held_by_step(plan, task_results, read_value):
    """The cards each step that was to prepare one made, by step id.

    Read from the step's saved result, so a step an earlier attempt finished counts the same.
    ``read_value(reference)`` reads a retained value through the owning authorization service.
    """
    wanted = {step['step_id'] for deliverable in _planned_items(plan) for step in _producers(plan, deliverable)}
    return {
        step_id: held_items([
            receipt for reference in getattr((task_results or {}).get(step_id), 'outputs', None) or ()
            if reference.output_name == 'prepared' for receipt in _receipts_of(read_value(reference))
        ])
        for step_id in sorted(wanted)
    }


def _items_without_a_card(subjects, missing):
    """The missing items by the subject the plan gives them. One without a subject is only counted."""
    lines = []
    for subject in dict.fromkeys(subjects[number] for number in missing if subjects[number]):
        same = [number for number, other in subjects.items() if other == subject]
        lines.append(
            f'No card was made for "{subject}".' if len(same) == 1
            else f'No card was made for {len(set(same) & set(missing))} of the {len(same)} called "{subject}".'
        )
    return lines


def approval_delivery(plan, statuses, held, not_made=None):
    """Whether each email and invite the plan was to prepare for approval is on a card.

    Returns ``{'id', 'kind', 'state', 'message', 'noted'}`` entries, the last two only where it is
    not delivered. ``held`` is ``held_by_step``'s result. ``not_made`` gives, by step, each item that
    was not made and why, as ``(function, number, sentence)``. ``noted`` says that those sentences,
    which the reply states in a note of their own, account for every missing item. Only the sentence
    of the missing item does: number 0 is a further call that was no item of the plan.

    Each item a step's ``person_fields`` state needs a card its own call made. Where the step delivers
    more than it states, or states none, the others are counted.
    """
    deliverables, states = _planned_items(plan), []
    for deliverable in deliverables:
        item, messages, noted = deliverable['item'], [], True
        function = APPROVAL_ITEMS[item]
        producers = _producers(plan, deliverable)
        for step in producers:
            declared = sum(
                1 for other in deliverables if other['item'] == item and other['id'] in step['delivers']
            )
            subjects = {}
            for entry in step.get('person_fields') or ():
                if entry.get('function') == function:
                    number = entry.get('item', 1)
                    subjects[number] = subjects.get(number) or entry.get('subject')
            expected = max(declared, len(subjects))
            cards = [entry for entry in (held or {}).get(step['step_id']) or () if entry['item'] == item]
            missing = [number for number in subjects if all(card['number'] != number for card in cards)]
            own = len(subjects) - len(missing)
            # The items that are only counted, each by a card that is not a stated item's only one.
            made = own + min(len(cards) - own, expected - len(subjects))
            reasons = {}
            for name, number, text in (not_made or {}).get(step['step_id']) or ():
                if name == function and number and (number in missing or number not in subjects):
                    reasons.setdefault(number, text)
            unexplained = [number for number in missing if number not in reasons]
            if statuses.get(step['step_id']) not in ('completed', 'partial'):
                messages.append(APPROVAL_DELIVERY_MESSAGES[REASON_STEP_NOT_COMPLETED])
                noted = False
            elif made < expected:
                text = APPROVAL_DELIVERY_MESSAGES[REASON_FEWER_CARDS if made else REASON_NO_CARD]
                messages.append(' '.join([
                    text.format(held=made, expected=expected, items=_PLURALS[item]),
                    *(_items_without_a_card(subjects, unexplained) if made or reasons else ()), *reasons.values(),
                ]))
                noted = noted and not unexplained and len(reasons) >= expected - made
        if messages:
            states.append({
                'id': deliverable['id'], 'kind': KIND_APPROVAL_ITEM, 'state': 'not_delivered',
                'message': ' '.join(dict.fromkeys(messages)), 'noted': noted,
            })
        elif producers:
            states.append({'id': deliverable['id'], 'kind': KIND_APPROVAL_ITEM, 'state': 'delivered'})
    return states
