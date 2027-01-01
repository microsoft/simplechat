# functions_orchestration_person_fields.py
"""The fields of an outward item that only a person gives: who it goes to, and when it is.

Version: 1.0.325
Implemented in: 1.0.268

An email needs a recipient and an invite needs a start and an end. Before 1.0.268 a plan that had
none of them either left the item out, or left the step's model to write one. This module is the
one statement of those fields and the one set of rules about them. It imports nothing from the
application, so the action catalog, the plan rules, the form and the write gate all read it.

- ``PERSON_FIELDS`` names the fields of the two Microsoft 365 functions that send or create
  something for other people. A needed field may be asked for. Any other field is stated only when
  the request gives it, and is never asked for.
- A plan step states where each value comes from, in ``person_fields``: the request, an answer,
  a source the step reads, or nobody yet (``ask``).
- ``person_field_findings`` says what a plan leaves unstated. ``settle_person_fields`` turns what
  still does not hold into ``ask``, so a plan always runs. None of it ever ends a turn.
- An email or invite is known by its exact subject (``subject``), which the plan, the form, the
  answer and the call all carry (from 1.0.269). An item number only tells items apart within one
  plan. A form's answer is used for the item it was given for and for no other, whichever origin a
  plan states for it.
- ``PersonFieldGate`` holds each call to what was stated for its own item, before anything is sent.
  It is the one gate for every step that sends: an action step and a local agent step alike
  (from 1.0.325; before, an agent step had a gate of its own that knew no items, so a second
  email with a new subject could go to an address given once).
- Where an item goes out without a card, its start and end are confirmed by the person when it
  invites anybody else, and a group's members are chosen from the group in a form: nothing the
  plan read from the request, or the app looked up, is a time or an attendee by itself (1.0.325).

The gate also says what a call lacks that only the person can give (``open_points``). The step
then asks for it at that call (functions_orchestration_call_requests). Where the directory found
more than one person for a name, the form lists them and the person picks.

What a remote agent sends happens on its own service, where nothing here sees it. Its step is
marked as not checked, and the reply says so.

Values are compared as typed values: a set of addresses, an exact time. Nothing here looks for
something that may be a value. One stated value is compared with text: where an item goes out
without the person seeing it, an address stated as given by the request must stand, whole, in
something the person wrote (``PersonWords``), or in a form's answer for that very item.
"""

import hashlib
import json
import re
import unicodedata
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from functions_call_outcomes import failed_result, source_value


PERSON_FIELDS_VERSION = 1
PERSON_FIELDS_VERSION_KEY = 'person_fields_version'

FIELD_PEOPLE = 'people'
FIELD_MOMENT = 'date_time'
FIELD_ZONE = 'time_zone'
FIELD_FLAG = 'boolean'
FIELD_TEXT = 'text'
# Only for a field a step asked for at a call, whose type is its function's own (from 1.0.269).
FIELD_NUMBER = 'number'
FIELD_INTEGER = 'integer'
FIELD_LIST = 'text_list'

# The signed-in person, where a list of people names them.
SELF = 'self'

PERSON_FIELDS = {
    'send_mail': (
        {'field': 'to_recipients', 'type': FIELD_PEOPLE, 'needed': True,
         'title': 'Who should receive the email?'},
        {'field': 'cc_recipients', 'type': FIELD_PEOPLE, 'needed': False,
         'title': 'Who should be copied on the email?'},
        {'field': 'bcc_recipients', 'type': FIELD_PEOPLE, 'needed': False,
         'title': 'Who should be blind-copied on the email?'},
    ),
    'create_calendar_invite': (
        {'field': 'start_datetime', 'type': FIELD_MOMENT, 'needed': True,
         'title': 'When does the event start?'},
        {'field': 'end_datetime', 'type': FIELD_MOMENT, 'needed': True,
         'title': 'When does the event end?'},
        {'field': 'timezone', 'type': FIELD_ZONE, 'needed': False},
        {'field': 'attendee_emails', 'type': FIELD_PEOPLE, 'needed': False,
         'title': 'Who should the invite go to?'},
        {'field': 'include_group_members', 'type': FIELD_FLAG, 'needed': False},
        {'field': 'group_id', 'type': FIELD_TEXT, 'needed': False},
    ),
}
ITEM_NAMES = {'send_mail': 'email', 'create_calendar_invite': 'calendar invite'}

# The functions of the same actions that read the directory, and the typed parts of their results.
DIRECTORY_FUNCTIONS = frozenset({'search_users', 'get_user_by_email'})
PROFILE_FUNCTION = 'get_my_profile'
_DIRECTORY_ADDRESS_KEYS = ('mail', 'userPrincipalName')
SOURCE_DIRECTORY = 'directory'
DIRECTORY_SEARCH = 'search_users'
# How many people a form offers, and how many a repeated search is told to return.
_MAX_PEOPLE_OFFERED = 25
# How many members of a group one form can list (the form's own limit of choices).
_MAX_GROUP_CHOICES = 40
# The one written form of a time a form's field may be filled in with.
_FORM_MOMENT = re.compile(r'^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d$')
# The fields of an invite that say who it goes to.
_INVITE_PEOPLE = ('attendee_emails', 'include_group_members')
_MOMENT_FIELDS = ('start_datetime', 'end_datetime')

ORIGIN_REQUEST = 'request'
ORIGIN_ANSWER = 'answer'
ORIGIN_FOUND = 'found'
ORIGIN_ASK = 'ask'
# Written by the server: people a plan named, whom nobody gave, in an item nobody sees first.
ORIGIN_LEFT_OUT = 'left_out'
ORIGINS = (ORIGIN_REQUEST, ORIGIN_ANSWER, ORIGIN_FOUND, ORIGIN_ASK, ORIGIN_LEFT_OUT)

# On an entry whose addresses are not in the person's words. The person sees them on the card, so
# the entry stands only while its action shows one.
REVIEWED_ONLY = 'reviewed_only'

# The delivery mode in which the person sees the item on a card before it goes out.
REVIEWED_MODE = 'draft_manual'

RULE_NOT_ACCOUNTED = 'needed_field_not_accounted'
RULE_NOT_ANSWERED = 'person_field_not_answered'
RULE_ALREADY_ASKED = 'person_field_already_asked'
RULE_SOURCE_NOT_ALLOWED = 'person_field_source_not_allowed'
RULE_NOT_WRITTEN = 'person_field_not_in_request'
RULE_NOT_TOLD_APART = 'person_items_not_told_apart'
# The two ways an address breaks RULE_NOT_WRITTEN (the second from 1.0.269).
ADDRESS_NOT_WRITTEN = 'address_is_not_in_what_the_user_wrote'
ADDRESS_OF_ANOTHER_ITEM = 'address_is_a_form_answer_not_given_for_this_item'
PERSON_FIELD_RULES = frozenset({
    RULE_NOT_ACCOUNTED, RULE_NOT_ANSWERED, RULE_ALREADY_ASKED, RULE_SOURCE_NOT_ALLOWED, RULE_NOT_WRITTEN,
    RULE_NOT_TOLD_APART,
})

# Why an item was not made. Closed, and each is said to the person in these words.
NOT_GIVEN = 'needed_fields_not_given'
NO_ONE_TO_ASK = 'needed_fields_no_one_to_ask'
EXPIRED = 'needed_fields_expired'
LIMIT_REACHED = 'field_request_limit'
NOT_STATED = 'needed_fields_not_stated'
NOT_FOUND = 'needed_fields_not_found'
VALUES_NOT_USED = 'stated_values_not_used'
FORM_UNAVAILABLE = 'field_request_unavailable'
NOT_WRITTEN = 'address_not_given_by_person'
AFTER_WRITE = 'request_after_write'
ASKED_BEFORE = 'needed_fields_asked_before'
LEFT_EMPTY = 'needed_fields_left_empty'
NOT_TOLD_APART = 'item_not_told_apart'
NOT_TIED = 'call_not_matched_to_item'
ALREADY_MADE = 'item_already_made'
NOT_HELD = 'item_not_held_for_approval'
# A group invite that goes out without a card, whose members could not be listed (from 1.0.325).
GROUP_UNREADABLE = 'group_members_unreadable'
GROUP_TOO_LARGE = 'group_too_large'
NOT_MADE_REASONS = {
    NOT_TOLD_APART: 'the plan has another one with the same subject, so an answer for {fields} could not be matched to it',
    NOT_TIED: 'its step did not say which of the planned ones it was',
    NOT_HELD: 'you asked to approve it first, and its action no longer holds it for your approval',
    ALREADY_MADE: 'it would be an extra one, and the one in the plan had already been made',
    LEFT_EMPTY: 'its step tried to make it without {fields}, and did not try again',
    ASKED_BEFORE: 'it needs {fields}, and this turn had already asked for that without getting an answer',
    AFTER_WRITE: (
        'it needs {fields}, and its step had already made a change, or may have, so it could not stop to ask'
    ),
    NOT_GIVEN: 'you chose to continue without giving {fields}',
    NO_ONE_TO_ASK: 'it needs {fields}, and there was nobody to ask in this run',
    EXPIRED: 'the form asking for {fields} was not answered in time',
    LIMIT_REACHED: 'it needs {fields}, and this turn had already asked its questions',
    NOT_STATED: 'the plan for this reply did not say what to use for {fields}',
    NOT_FOUND: 'no address was found for {fields}',
    VALUES_NOT_USED: 'it was not prepared with the values given for {fields}',
    FORM_UNAVAILABLE: 'it needs {fields}, and the form asking for them could not be shown',
    NOT_WRITTEN: 'it would go out without your review, and the address planned for {fields} is not one you gave for it',
    GROUP_UNREADABLE: (
        'it would go out without your review, and the members of its group could not be read for you to choose from'
    ),
    GROUP_TOO_LARGE: (
        'it would go out without your review, and its group has more members than one form can list for you to '
        'choose from'
    ),
}
# What an item is without a person who was left out of it, in the server's own words.
_LEFT_OUT_WORDS = {
    'to_recipients': 'is not a recipient of the email', 'cc_recipients': 'is not copied on the email',
    'bcc_recipients': 'is not blind-copied on the email',
    'attendee_emails': 'is not invited by the calendar invite',
}
_FIELD_WORDS = {
    'to_recipients': 'the recipient', 'cc_recipients': 'the copied people',
    'bcc_recipients': 'the blind-copied people', 'start_datetime': 'the start time',
    'end_datetime': 'the end time', 'timezone': 'the time zone', 'attendee_emails': 'the attendees',
    'include_group_members': 'the group members', 'group_id': 'the group',
}

# On a remote agent's operate step: what it sent or changed happened on its own service, where
# nothing here sees it, so none of it was checked against what the person gave (from 1.0.325).
REMOTE_UNCHECKED = 'effects_not_checked'
REMOTE_UNCHECKED_NOTE = (
    'Recorded by the server: this agent runs on its own service, so what it sent or changed was not '
    'checked against what the user gave. Do not say that it was checked.'
)

REFUSAL_CODE = 'person_field_changed'
# Why a point was raised at a call (from 1.0.269). Closed, and set by the server.
POINT_VALUE_REQUIRED = 'person_value_required'
POINT_REQUESTED = 'step_requested'
_MAX_ENTRIES = 60
_MAX_VALUES = 100
_MAX_TEXT = 320
_MAX_LABEL = 120
_MAX_SUBJECT = 1000

PERSON_FIELD_INSTRUCTIONS = """Fields only a person gives. Where a function in an action's
operation_capabilities lists person_fields, it sends something to people or puts it on a calendar.
A step that uses that action with execution_intent operate states person_fields, a step key beside
arguments: a list of objects, or [] when the step calls none of those functions. Each object is
{"function", "field", "origin"} with what the origin needs, and covers every field in needed for
each function the step calls:
- "request" with "value": the user's message gives it. Where delivery_mode is not draft_manual the
  item goes out without the user seeing it, so each address must stand in something the user wrote.
  An address from a document, a result or an earlier answer of yours does not.
- "answer" with "value": an answer in clarifications or person_field_answers gives it.
- "found" with "source": "directory" when this step looks the person up, with the name in "value",
  or the name of one of this step's inputs whose records hold it. Only where delivery_mode is
  draft_manual. A date or time is never in the directory.
- "ask": nobody has given it.
Never write a value nobody gave; state ask. Before the step runs the server asks the user for
every field stated ask, in one form beside the prepared content, so do not ask for them with a
question of your own and do not leave the step out because one is missing. State a field in
only_if_requested only when the request gives it, and never as ask. A value for people is a list of
email addresses, where "self" is the signed-in user. A date and time is YYYY-MM-DDTHH:MM in the
user's time zone, or in the zone stated for the timezone field. A step that makes several emails or
invites gives each its own number in "item", starting at 1.
Every object also has "subject": the exact subject that email or invite will have, the same in each
object of one item. It tells the items apart. Give two items different subjects when one of them has
an origin other than "request". An entry in person_field_answers is for the item with its subject
and for no other: to use it, give that item the same subject, character for character.
An agent whose catalog entry lists may_send can send email or create invites through its own
actions. An agent_invoke step of such an agent with execution_intent operate states person_fields
the same way, one item for each email or invite the agent is to make, or [] when it is to make
none. Its delivery mode is known only when it runs, so state each such item as one that goes out
without the user seeing it: "found" is not available for it. An item the step does not state is
asked for when the agent makes it, or not made.

"""

# What the planner is told an agent may send, where the agent loads actions (from 1.0.325).
AGENT_SENDS = ('send_mail', 'create_calendar_invite')

GATE_INSTRUCTIONS = (
    'person_fields lists each email or invite this step may make, with the exact values to use. '
    'Use those values unchanged and add nobody. Where look_up is given, find that person with the '
    'directory functions or take the address from the named input it names, and use only an address '
    'returned there. Do not make an item listed in do_not_make. Where subject is given, write it unchanged as '
    'the subject of that item: the call is matched to its item by it. Make each item once.'
)


def field_definitions(function):
    return PERSON_FIELDS.get(function) or ()


def field_definition(function, field):
    return next((item for item in field_definitions(function) if item['field'] == field), None)


def point_definition(point):
    """The definition of one form point: the list above, or what its own function states."""
    return field_definition(point['function'], point['field']) or {
        'field': point['field'], 'type': point['type'], 'needed': True, 'title': point['title'],
    }


def item_name(function):
    return ITEM_NAMES.get(function, 'action')


def exact_subject(value):
    """The subject that identifies an email or invite: the whole text without outer spaces, or None."""
    value = value.strip() if isinstance(value, str) else ''
    return value if 0 < len(value) <= _MAX_SUBJECT else None


def item_label(value):
    """The words that name one email, invite or action: its subject, or what its step calls it."""
    return ' '.join(str(value or '').replace('"', "'").split())[:_MAX_LABEL]


def call_content(function, parameters):
    """One call without its person fields, as a digest: what it is, whoever it goes to."""
    skipped = {definition['field'] for definition in field_definitions(function) or ()}
    return call_digest(function, {key: value for key, value in parameters.items() if key not in skipped})


def call_digest(function, parameters):
    """One whole call exactly as its step's model wrote it, as a digest."""
    return hashlib.sha256(
        json.dumps([function, parameters], sort_keys=True, default=str).encode('utf-8'),
    ).hexdigest()[:32]


def planner_fields(function):
    """The fields of one function as the planner is told of them, or None for a function with none."""
    definitions = field_definitions(function)
    if not definitions:
        return None
    return {
        'needed': {item['field']: item['type'] for item in definitions if item['needed']},
        'only_if_requested': {item['field']: item['type'] for item in definitions if not item['needed']},
    }


def agent_may_send():
    """What the planner is told of an agent that loads actions: the items it may make, by function."""
    return {function: planner_fields(function) for function in AGENT_SENDS}


def agent_send_entries(agents):
    """The entries ``step_functions`` reads for the agents a planner was shown that may send."""
    return [
        agent_send_entry(agent['name']) for agent in agents or ()
        if isinstance(agent, dict) and isinstance(agent.get('name'), str) and agent.get('may_send')
    ]


def agent_send_entry(agent_name, capabilities=None):
    """The catalog entry ``step_functions`` reads for one agent's step.

    ``capabilities`` are the agent's own operation capabilities, read when its step runs. Without
    them (when a plan is made) the agent may make every item, and each goes out without a card.
    """
    if capabilities is None:
        capabilities = [{'function_name': function, 'delivery_mode': None} for function in AGENT_SENDS]
    return {'agent_name': agent_name, 'operation_capabilities': list(capabilities)}


# ----------------------------------------------------------------------------------------------
# Typed values
# ----------------------------------------------------------------------------------------------

def is_address(value):
    """Whether one whole value has the form of an address: never a search inside a longer text."""
    if not isinstance(value, str) or not 3 <= len(value) <= _MAX_TEXT or any(char.isspace() for char in value):
        return False
    name, separator, domain = value.partition('@')
    return bool(separator and name and domain) and '@' not in domain and not set(value) & set(',;<>"')


def people(value):
    """The people a value names, lower-cased and in order, as the send function splits them."""
    found = []
    pending = [value]
    while pending:
        item = pending.pop(0)
        if isinstance(item, str):
            for separator in (';', '\n'):
                item = item.replace(separator, ',')
            found.extend(part.strip().lower() for part in item.split(',') if part.strip())
        elif isinstance(item, dict):
            address = item.get('emailAddress')
            pending.insert(0, address.get('address') if isinstance(address, dict) else next(
                (item[key] for key in ('email', 'address', 'mail', 'userPrincipalName') if item.get(key)), None,
            ))
        elif isinstance(item, (list, tuple, set)):
            pending[0:0] = list(item)
        elif item is not None:
            found.append(str(item).strip().lower())
    return list(dict.fromkeys(found))


def moment(value):
    """One date and time written as ISO 8601, or None. A date with no time is not one."""
    if not isinstance(value, str) or len(value) > 40 or 'T' not in value.strip().upper().replace(' ', 'T', 1):
        return None
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError:
        return None


def _zone(name):
    if not isinstance(name, str) or not name.strip():
        return None
    try:
        return ZoneInfo(name.strip())
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def same_moment(first, second, zone=None):
    """Whether two written times are the same time. One without an offset is read in ``zone``."""
    first, second = moment(first), moment(second)
    if first is None or second is None:
        return False
    if (first.tzinfo is None) == (second.tzinfo is None):
        return first == second
    place = _zone(zone)
    if place is None:
        return False
    return (first if first.tzinfo else first.replace(tzinfo=place)) == (
        second if second.tzinfo else second.replace(tzinfo=place)
    )


def _flag(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {'true', 'false', ''}:
        return value.strip().lower() == 'true'
    return None


def typed_value(definition, value):
    """A stated or answered value as its field's type, or None when it is not one."""
    kind = definition['type']
    if kind == FIELD_PEOPLE:
        named = people(value)
        return named if named and all(item == SELF or is_address(item) for item in named) else None
    if kind == FIELD_MOMENT:
        return value.strip() if moment(value) is not None else None
    if kind == FIELD_FLAG:
        return _flag(value)
    if kind in (FIELD_NUMBER, FIELD_INTEGER):
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        return value if number and (kind == FIELD_NUMBER or value == int(value)) else None
    if kind == FIELD_LIST:
        texts = [item.strip() for item in value if isinstance(item, str)] if isinstance(value, list) else []
        return texts if texts and all(texts) and len(texts) == len(value) else None
    return value.strip() if isinstance(value, str) and value.strip() else None


# ----------------------------------------------------------------------------------------------
# What the person wrote
# ----------------------------------------------------------------------------------------------

# Characters an address may hold beside letters and digits. Next to one, an address is part of a
# longer one. A backslash and an ellipsis mark text that is escaped or cut there.
_BEFORE_ADDRESS = frozenset('.!#$%&+-/=?^_{|}~@\\\u2026')
_AFTER_ADDRESS = frozenset('-_%@\\\u2026')
# These may also stand around an address, as quotes or emphasis do.
_AROUND_ADDRESS = frozenset("'`*")


def _joins(character):
    """Whether a character continues a word: a letter, a digit, a mark, or one that is not shown."""
    return unicodedata.category(character)[0] in 'LNM' or unicodedata.category(character) == 'Cf'


def _starts_there(text, start):
    position = start - 1
    while position >= 0 and text[position] in _AROUND_ADDRESS:
        position -= 1
    return position < 0 or not (_joins(text[position]) or text[position] in _BEFORE_ADDRESS)


def _ends_there(text, end):
    if end >= len(text):
        return True
    if text[end] == '.':
        # The end of a sentence, unless the domain goes on after it.
        return end + 1 >= len(text) or not (_joins(text[end + 1]) or text[end + 1] in _AFTER_ADDRESS)
    return not (_joins(text[end]) or text[end] in _AFTER_ADDRESS)


def stands_in(address, text):
    """Whether one known address stands in ``text`` as a whole address, whatever its case.

    ``ann@x.com`` does not stand in ``joann@x.com`` or in ``ann@x.com.au``. Where it cannot be told,
    the answer is no, and the person is asked.
    """
    if not is_address(address) or not isinstance(text, str):
        return False
    wanted, text = address.lower(), text.lower()
    start = text.find(wanted)
    while start >= 0:
        if _starts_there(text, start) and _ends_there(text, start + len(wanted)):
            return True
        start = text.find(wanted, start + 1)
    return False


class PersonWords:
    """What the person wrote that a plan was made from: the only text an address is compared with.

    ``texts`` are this turn's message, answers to the planner's own questions and changes to the plan,
    as they were typed. A form's answer is not one for a planned item: it was asked for one item
    (``_unwritten``).
    ``addresses`` are those an earlier plan of the turn was already held to. ``read_earlier`` returns
    the person's earlier messages. It is called once, and only for an address nothing else gives.
    Never an assistant's text, a document, a memory, a tool's result or a rewritten request.
    """

    def __init__(self, texts=(), *, addresses=(), read_earlier=None):
        self.texts = [text for text in texts if isinstance(text, str) and text]
        self.addresses = set(people(list(addresses)))
        self.read_earlier = read_earlier

    def give(self, address):
        if address in self.addresses or any(stands_in(address, text) for text in self.texts):
            return True
        if self.read_earlier is None:
            return False
        read, self.read_earlier = self.read_earlier, None
        earlier = [text for text in read() or () if isinstance(text, str) and text]
        self.texts.extend(earlier)
        return any(stands_in(address, text) for text in earlier)


def answer_texts(answers):
    """Each text the person gave as an answer, whole, for ``PersonWords``."""
    texts = []
    for answer in answers or ():
        value = answer.get('value') if isinstance(answer, dict) else None
        texts.extend(
            item for item in (value if isinstance(value, (list, tuple)) else [value]) if isinstance(item, str)
        )
    return texts


def form_answers(answers):
    """The answers the server's own forms got. Each was asked for one item, which it names."""
    return [answer for answer in answers or () if answer.get('function') is not None]


def _answered_with(address, answers):
    """Whether one of these answers gives this address, whole."""
    return any(stands_in(address, text) for text in answer_texts(answers))


def given_addresses(plan, answers=()):
    """The addresses a settled plan holds as given by the person, for a plan made from it.

    ``answers`` are the turn's ``person_field_answers``. An address a form gave was given for one
    item, so it is not passed on for every item. If the person also typed it, their words give it.
    """
    if not states_person_fields(plan):
        return []
    asked_for = form_answers(answers)
    return [
        person for step in plan.get('steps') or () for entry in step.get('person_fields') or ()
        if entry.get('origin') == ORIGIN_REQUEST and entry.get(REVIEWED_ONLY) is not True
        and field_definition(entry['function'], entry['field'])['type'] == FIELD_PEOPLE
        for person in people(entry.get('value')) if person != SELF and not _answered_with(person, asked_for)
    ]


def left_out_findings(plan):
    """Who a settled plan left out, as the findings a plan made from it is settled with."""
    return [
        {
            'step': step['step_id'], 'function': entry['function'], 'item': entry.get('item', 1),
            'field': entry['field'], 'people': people(entry.get('value')),
        }
        for step in (plan or {}).get('steps') or () for entry in step.get('person_fields') or ()
        if entry.get('origin') == ORIGIN_LEFT_OUT
    ]


# ----------------------------------------------------------------------------------------------
# What a plan states
# ----------------------------------------------------------------------------------------------

def _clean_value(value):
    if isinstance(value, (bool, str)):
        return value[:_MAX_TEXT * 20] if isinstance(value, str) else value
    if isinstance(value, (list, tuple)):
        return [item[:_MAX_TEXT] for item in value if isinstance(item, str)][:_MAX_VALUES]
    return None


def normalize_person_fields(value):
    """The readable entries of a step's ``person_fields``; None when the step stated nothing.

    An entry that cannot be read is left out, and the plan rules then say its field is not
    accounted for. A value here is never a reason to refuse the whole plan.
    """
    if not isinstance(value, list):
        return None
    entries = []
    for entry in value[:_MAX_ENTRIES]:
        if not isinstance(entry, dict) or not isinstance(entry.get('function'), str):
            continue
        definition = field_definition(entry['function'], entry.get('field'))
        if definition is None or entry.get('origin') not in ORIGINS:
            continue
        item = entry.get('item', 1)
        clean = {
            'function': entry['function'], 'field': definition['field'], 'origin': entry['origin'],
            'item': item if type(item) is int and 1 <= item <= _MAX_ENTRIES else 1,
        }
        subject = exact_subject(entry.get('subject'))
        if subject:
            clean['subject'] = subject
        stated = _clean_value(entry.get('value'))
        if stated not in (None, '', []):
            clean['value'] = stated
        if isinstance(entry.get('source'), str) and entry['source'].strip():
            clean['source'] = entry['source'].strip()[:_MAX_TEXT]
        if entry.get(REVIEWED_ONLY) is True:
            # Set again by every settlement, so a planner's own word for it never stands.
            clean[REVIEWED_ONLY] = True
        if clean['origin'] == ORIGIN_ASK and definition['type'] == FIELD_MOMENT and form_moment(entry.get('proposed')):
            # The time an invite's form is filled in with (from 1.0.325). Settlement writes every
            # ask entry anew, so a planner's own proposal never stands either.
            clean['proposed'] = form_moment(entry['proposed'])
        if clean['origin'] == ORIGIN_LEFT_OUT and (
            definition['type'] != FIELD_PEOPLE or typed_value(definition, clean.get('value')) is None
        ):
            continue
        entries.append(clean)
    return entries


def step_functions(step, actions):
    """The functions with person fields an operate step may call, by name, with delivery mode.

    Also whether the step's action offers a directory function, under ``SOURCE_DIRECTORY``. An
    action step is found in ``actions`` by its action_ref, and a local agent's step by an entry
    ``agent_send_entry`` made for its agent (from 1.0.325). Where an agent's actions offer one
    function in several modes, the one that does not hold it on a card is the one it has.
    """
    arguments = step.get('arguments') or {}
    if step.get('enabled', True) is False or arguments.get('execution_intent') != 'operate':
        return {}
    if step.get('capability_id') == 'action_invoke':
        key, wanted = 'action_ref', arguments.get('action_ref')
    elif step.get('capability_id') == 'agent_invoke':
        key, wanted = 'agent_name', arguments.get('agent_name')
    else:
        return {}
    action = next((
        item for item in actions or () if isinstance(item, dict) and wanted and item.get(key) == wanted
    ), None)
    capabilities = [
        item for item in (action or {}).get('operation_capabilities') or () if isinstance(item, dict)
    ]
    offered = {}
    for item in capabilities:
        function = item.get('function_name')
        if function in PERSON_FIELDS and offered.get(function, REVIEWED_MODE) == REVIEWED_MODE:
            offered[function] = item.get('delivery_mode')
    if offered:
        offered[SOURCE_DIRECTORY] = any(item.get('function_name') in DIRECTORY_FUNCTIONS for item in capabilities)
    return offered


def stated_items(entries):
    """A step's entries by the item they belong to, ``{(function, number): [entry]}``, in order."""
    items = {}
    for entry in entries or ():
        items.setdefault((entry['function'], entry.get('item', 1)), []).append(entry)
    return items


def _subject_of(stated):
    """The one subject an item's entries give, or None when they give none or several."""
    subjects = {entry['subject'] for entry in stated if entry.get('subject')}
    return subjects.pop() if len(subjects) == 1 else None


def _takes_a_value(stated):
    """Whether an item takes a value from outside the plan, so the server has to know the item."""
    return any(entry['origin'] in (ORIGIN_ASK, ORIGIN_ANSWER, ORIGIN_FOUND) for entry in stated)


def item_identities(plan, actions):
    """How each email and invite of a plan is told from the others, counted across its steps.

    ``{(step, function, item): {'subject', 'shared', 'alone', 'needs_own'}}``. ``shared`` means
    that another item of the function has the same subject, and ``alone`` that there is no other.
    ``needs_own`` is an item that shares one, or has none, where a value has to find its item.
    """
    items = {}
    for step in (plan or {}).get('steps') or ():
        offered = step_functions(step, actions)
        for (function, number), stated in stated_items(step.get('person_fields')).items():
            if function in offered:
                # An invite whose times the person confirms takes a value from outside the plan too.
                takes = _takes_a_value(stated) or any(
                    entry.get('origin') == ORIGIN_ASK for entry in _confirmed_times(stated, offered[function], (), {})
                )
                items[(step['step_id'], function, number)] = (_subject_of(stated), takes)
    identities = {}
    for key, (subject, takes) in items.items():
        others = [other for name, other in items.items() if name != key and name[1] == key[1]]
        same = [other for other in others if subject is not None and other[0] == subject]
        identities[key] = {
            'subject': subject, 'shared': bool(same), 'alone': not others,
            'needs_own': bool(others) and (
                takes if subject is None else bool(same) and (takes or any(other[1] for other in same))
            ),
        }
    return identities


def _for_this_item(answer, function, identity):
    """Whether the server's form asked for this answer for this very email or invite."""
    if answer.get('function') != function:
        return False
    if answer.get('subject'):
        return answer['subject'] == identity['subject'] and not identity['shared']
    # Saved without a subject: it can be meant only where one item was asked about and one is planned.
    return identity['alone'] and not answer.get('for') and answer.get('one_of_several') is not True


def recorded_answer(answers, entry, value, identity):
    """The answer the person gave in this turn for this field of this email or invite, or None.

    ``answers`` are ``person_field_answers`` entries (the server's form) and the whole values of
    the planner's own questions. A form's answer is for the item it was asked for. An answer to a
    planner's question names no item, so it stands only where the plan writes that value itself.
    A value is never looked for inside a longer answer.
    """
    definition = field_definition(entry['function'], entry['field'])
    given = [
        typed_value(definition, answer.get('value')) for answer in answers or ()
        if answer.get('field') == entry['field'] and _for_this_item(answer, entry['function'], identity)
    ]
    wanted = typed_value(definition, value) if value is not None else None
    if wanted is None:
        # A plan that names no value is read only where one answer can be meant.
        return given[0] if len(given) == 1 else None
    given += [
        typed_value(definition, answer.get('value')) for answer in answers or () if answer.get('function') is None
    ]
    return wanted if any(
        answer is not None and (set(wanted) <= set(answer) if definition['type'] == FIELD_PEOPLE else wanted == answer)
        for answer in given
    ) else None


def clarification_values(clarifications):
    """Each whole value the person gave to this turn's questions, for ``recorded_answer``."""
    values = []
    for question in clarifications or ():
        content = question.get('answer') if isinstance(question, dict) else None
        if isinstance(content, dict) and question.get('action', 'accept') == 'accept':
            values.extend({'function': None, 'value': value} for value in content.values())
    return values


def _unwritten(entry, words, answers, identity):
    """The addresses an entry states as given by the request that the person did not give for its item.

    Each address is judged by itself. The person's words give it to any item, and a form's answer
    gives it only to the item it was asked for, as in ``recorded_answer``.
    """
    definition = field_definition(entry['function'], entry['field'])
    if definition['type'] != FIELD_PEOPLE:
        return []
    own = [answer for answer in form_answers(answers) if _for_this_item(answer, entry['function'], identity)]
    return [
        person for person in typed_value(definition, entry.get('value')) or ()
        if person != SELF and not _answered_with(person, own) and not (words is not None and words.give(person))
    ]


def _unwritten_findings(unwritten, answers):
    """What the planner is told of these addresses: nobody gave them, or a form did for another item."""
    elsewhere = [person for person in unwritten if _answered_with(person, form_answers(answers))]
    nowhere = [person for person in unwritten if person not in elsewhere]
    return [
        {'problem': problem, 'people': named}
        for problem, named in ((ADDRESS_NOT_WRITTEN, nowhere), (ADDRESS_OF_ANOTHER_ITEM, elsewhere)) if named
    ]


def _entry_problem(entry, step, offered, answers, words, identity):
    """Why one entry cannot stand as it is stated: ``(rule, code)``, or None."""
    definition = field_definition(entry['function'], entry['field'])
    origin, value = entry['origin'], entry.get('value')
    if origin == ORIGIN_ASK:
        return None if definition['needed'] else (RULE_NOT_ACCOUNTED, 'field_is_never_asked')
    if origin == ORIGIN_LEFT_OUT:
        return None
    if origin == ORIGIN_REQUEST:
        if typed_value(definition, value) is None:
            return RULE_NOT_ACCOUNTED, 'value_is_not_of_its_type'
        if offered.get(entry['function']) != REVIEWED_MODE and _unwritten(entry, words, answers, identity):
            return RULE_NOT_WRITTEN, ADDRESS_NOT_WRITTEN
        return None
    if origin == ORIGIN_ANSWER:
        return None if recorded_answer(answers, entry, value, identity) is not None else (
            RULE_NOT_ANSWERED, 'no_such_answer_for_this_item',
        )
    source = entry.get('source')
    if definition['type'] not in (FIELD_PEOPLE, FIELD_MOMENT):
        return RULE_SOURCE_NOT_ALLOWED, 'field_is_not_looked_up'
    if offered.get(entry['function']) != REVIEWED_MODE:
        return RULE_SOURCE_NOT_ALLOWED, 'item_is_not_reviewed_before_it_goes_out'
    if source == SOURCE_DIRECTORY and definition['type'] == FIELD_PEOPLE and offered.get(SOURCE_DIRECTORY):
        return None
    if source in (step.get('inputs') or {}):
        return None
    return RULE_SOURCE_NOT_ALLOWED, 'source_is_not_read_by_this_step'


def person_field_findings(plan, actions, answers=(), asked=(), words=None, kept=frozenset()):
    """What the plan does not say about its person fields, by rule: ``{rule: [finding]}``.

    ``asked`` are the points a form already asked for in this turn. ``words`` are the person's own
    (``PersonWords``); with none, no address is one the person wrote. Every step that may send or
    create something is held to this, and a step that says nothing is a finding, never exempt.
    ``kept`` are finished steps of an earlier attempt: only their subjects count here.
    """
    findings, identities = {}, item_identities(plan, actions)

    def add(rule, **finding):
        findings.setdefault(rule, []).append(finding)

    for step in (plan or {}).get('steps') or ():
        offered = step_functions(step, actions)
        if not offered or step['step_id'] in kept:
            continue
        entries = step.get('person_fields')
        if not isinstance(entries, list):
            add(RULE_NOT_ACCOUNTED, step=step['step_id'], problem='person_fields_missing',
                functions=sorted(name for name in offered if name in PERSON_FIELDS))
            continue
        for (function, number), stated in stated_items(entries).items():
            where = {'step': step['step_id'], 'function': function, 'item': number}
            if function not in offered:
                add(RULE_NOT_ACCOUNTED, **where, problem='function_not_offered')
                continue
            identity = identities[(step['step_id'], function, number)]
            if identity['needs_own']:
                add(RULE_NOT_TOLD_APART, **where, **(
                    {'problem': 'subject_shared', 'subject': identity['subject']} if identity['subject']
                    else {'problem': 'subject_missing'}
                ))
            covered = {entry['field'] for entry in stated if entry['origin'] != ORIGIN_LEFT_OUT}
            missing = [
                item['field'] for item in field_definitions(function) if item['needed'] and item['field'] not in covered
            ]
            if missing:
                add(RULE_NOT_ACCOUNTED, **where, problem='needed_fields_missing', fields=missing)
            for entry in stated:
                problem = _entry_problem(entry, step, offered, answers, words, identity)
                if problem is not None and problem[0] == RULE_NOT_WRITTEN:
                    for told in _unwritten_findings(_unwritten(entry, words, answers, identity), answers):
                        add(RULE_NOT_WRITTEN, **where, field=entry['field'], **told)
                elif problem is not None:
                    add(problem[0], **where, field=entry['field'], problem=problem[1])
                elif entry['origin'] == ORIGIN_ASK and any(
                    # A form raised at a call asked for its own fields, not for what a plan states.
                    # It asked for its own item too, where both say which one they are.
                    not point.get('at_call') or (
                        (point['function'], point['field']) == (function, entry['field'])
                        and point.get('subject') in (None, identity['subject'])
                    )
                    for point in asked
                ):
                    add(RULE_ALREADY_ASKED, **where, field=entry['field'], problem='this_turn_already_asked')
    return findings


def settle_person_fields(plan, actions, answers=(), *, kept=frozenset(), words=None, told=()):
    """The person fields an accepted plan runs with, and the stamp that says it states them.

    What the planner was told and still did not meet becomes a typed outcome instead of ending the
    turn: a needed field nobody gave is asked for, and a field that is never asked for is left out.

    People left out because the person did not give their address for the item are kept as ``left_out``, and
    the reply says so. ``told`` are the ``RULE_NOT_WRITTEN`` findings earlier plans were returned
    with: somebody this plan no longer names was left out all the same. ``kept`` are finished steps of an earlier attempt, which stay exactly as they ran.
    """
    plan[PERSON_FIELDS_VERSION_KEY] = PERSON_FIELDS_VERSION
    identities = item_identities(plan, actions)
    for step in plan.get('steps') or ():
        if step['step_id'] in kept:
            continue
        offered = step_functions(step, actions)
        if not offered:
            step.pop('person_fields', None)
            continue
        settled = []
        for (function, number), stated in stated_items(step.get('person_fields') or ()).items():
            if function not in offered:
                continue
            identity = identities[(step['step_id'], function, number)]
            own = {'subject': identity['subject']} if identity['subject'] else {}
            begin = len(settled)
            for definition in field_definitions(function):
                given, ask, left_out = [], False, []
                for entry in (item for item in stated if item['field'] == definition['field']):
                    entry = {key: value for key, value in entry.items() if key not in (REVIEWED_ONLY, 'subject')}
                    entry.update(own)
                    was_left_out = entry['origin'] == ORIGIN_LEFT_OUT
                    if was_left_out:
                        # Looked at again: the person may have given the address since.
                        entry['origin'] = ORIGIN_REQUEST
                    problem = _entry_problem(entry, step, offered, answers, words, identity)
                    if problem and problem[0] == RULE_NOT_WRITTEN and (was_left_out or not definition['needed']):
                        unwritten = _unwritten(entry, words, answers, identity)
                        left_out.extend(unwritten)
                        entry['value'] = [
                            person for person in typed_value(definition, entry['value']) if person not in unwritten
                        ]
                        if not entry['value']:
                            continue
                    elif entry['origin'] == ORIGIN_ASK or problem:
                        ask = True
                        continue
                    if entry['origin'] == ORIGIN_REQUEST:
                        entry['value'] = typed_value(definition, entry['value'])
                        if _unwritten(entry, words, answers, identity):
                            entry[REVIEWED_ONLY] = True
                    elif entry['origin'] == ORIGIN_ANSWER:
                        entry['value'] = recorded_answer(answers, entry, entry.get('value'), identity)
                    if definition['type'] != FIELD_PEOPLE and given:
                        continue
                    given.append(entry)
                settled.extend(given)
                if definition['needed'] and (not given or (ask and definition['type'] == FIELD_PEOPLE)):
                    settled.append({
                        'function': function, 'field': definition['field'], 'origin': ORIGIN_ASK, 'item': number,
                        **own,
                    })
                if left_out:
                    settled.append({
                        'function': function, 'field': definition['field'], 'origin': ORIGIN_LEFT_OUT,
                        'item': number, 'value': list(dict.fromkeys(left_out)), **own,
                    })
            settled[begin:] = _confirmed_times(settled[begin:], offered.get(function), answers, identity)
        step['person_fields'] = settled
    _keep_told_left_out(plan, kept, told)
    return plan


def form_moment(value):
    """A time as a form's field is filled in with (YYYY-MM-DDTHH:MM), or None where it cannot be.

    A time with its own offset is not one: the form shows times in one zone, so filling it in
    would change which time it is.
    """
    written = moment(value)
    if written is None or written.tzinfo is not None or written.second or written.microsecond:
        return None
    text = written.strftime('%Y-%m-%dT%H:%M')
    return text if _FORM_MOMENT.match(text) else None


def _invites_others(entries):
    """Whether an invite's settled entries send it to anybody but the person who makes it."""
    for entry in entries:
        if entry['origin'] in (ORIGIN_ASK, ORIGIN_LEFT_OUT) or entry['field'] not in _INVITE_PEOPLE:
            continue
        if entry['field'] == 'include_group_members':
            if _flag(entry.get('value')) is True:
                return True
        elif entry['origin'] == ORIGIN_FOUND or any(person != SELF for person in people(entry.get('value'))):
            return True
    return False


def _confirmed_times(entries, mode, answers, identity):
    """An invite's entries, with its start and end confirmed by the person where that is needed.

    Where an invite goes out without a card to anybody else, a start or end that the plan read
    from the request is a reading, not a value the person gave (from 1.0.325). It is asked for,
    filled in with what the plan read, unless the person already answered for this very item.
    """
    if mode == REVIEWED_MODE or not entries or entries[0]['function'] != 'create_calendar_invite':
        return entries
    if not _invites_others(entries):
        return entries
    confirmed = []
    for entry in entries:
        if entry['field'] not in _MOMENT_FIELDS or entry['origin'] != ORIGIN_REQUEST:
            confirmed.append(entry)
            continue
        answered = recorded_answer(answers, entry, None, identity)
        if answered is not None:
            confirmed.append({**entry, 'origin': ORIGIN_ANSWER, 'value': answered})
            continue
        asked = {key: value for key, value in entry.items() if key != 'value'}
        asked['origin'] = ORIGIN_ASK
        proposed = form_moment(entry.get('value'))
        if proposed:
            asked['proposed'] = proposed
        confirmed.append(asked)
    return confirmed


def _keep_told_left_out(plan, kept, told):
    """Record the people a plan stopped naming once its planner was told nobody gave them."""
    places = [
        (step, function, number) for step in plan.get('steps') or () if step['step_id'] not in kept
        for function, number in stated_items(step.get('person_fields'))
    ]
    for finding in told or ():
        items = [place for place in places if place[1] == finding['function']]
        place = next(
            (item for item in items if (item[0]['step_id'], item[2]) == (finding['step'], finding['item'])),
            items[0] if items else None,
        )
        if place is None:
            continue
        stated = [
            entry for step, function, number in items
            for entry in stated_items(step['person_fields'])[(function, number)] if entry['field'] == finding['field']
        ]
        if any(entry['origin'] == ORIGIN_ASK for entry in stated):
            # The form asks for this field, so whoever the person names there is complete.
            continue
        named = {person for entry in stated for person in people(entry.get('value'))}
        missing = [person for person in finding['people'] if person not in named]
        if missing:
            subject = _subject_of(stated_items(place[0]['person_fields'])[(place[1], place[2])])
            place[0]['person_fields'].append({
                'function': finding['function'], 'field': finding['field'], 'origin': ORIGIN_LEFT_OUT,
                'item': place[2], 'value': missing, **({'subject': subject} if subject else {}),
            })


def left_out_texts(step, not_made=()):
    """Who a step's emails and invites went without, and why, one sentence for each person.

    An item in ``not_made`` was not made at all, which is said instead.
    """
    missing = {(entry.get('function'), entry.get('item', 1)) for entry in not_made or ()}
    return list(dict.fromkeys(
        f"{person} {_LEFT_OUT_WORDS[entry['field']]}: you did not give the address for this "
        f"{ITEM_NAMES[entry['function']]}, and it is not shown to you before it goes out."
        for entry in (step or {}).get('person_fields') or () if entry.get('origin') == ORIGIN_LEFT_OUT
        and (entry['function'], entry.get('item', 1)) not in missing
        for person in people(entry.get('value'))
    ))


def states_person_fields(plan):
    """Whether this plan was made under these rules. A plan saved before 1.0.268 was not."""
    return isinstance(plan, dict) and plan.get(PERSON_FIELDS_VERSION_KEY) == PERSON_FIELDS_VERSION


def step_digest(step):
    """What a step asks and does. A later attempt that runs the same step reuses its answer."""
    return hashlib.sha256(json.dumps(
        [step['step_id'], step.get('arguments'), step.get('person_fields')], sort_keys=True, default=str,
    ).encode('utf-8')).hexdigest()


def untied_items(step):
    """The items of one step that no subject tells apart, ``{(function, item)}``.

    Calls for these are matched by their stated values alone, and no answer is taken for them.
    """
    items = {key: _subject_of(stated) for key, stated in stated_items(step.get('person_fields')).items()}
    return {
        key for key, subject in items.items() if any(
            other != key and other[0] == key[0] and (subject is None or subject == items[other]) for other in items
        )
    }


def asked_points(step):
    """The fields this step asks the person for, each as one point of the form."""
    digest, untied = step_digest(step), untied_items(step)
    return [
        {
            'key': f"{digest}:{entry['function']}:{entry.get('item', 1)}:{entry['field']}",
            'step_id': step['step_id'], 'function': entry['function'],
            'item': entry.get('item', 1), 'field': entry['field'],
            'type': field_definition(entry['function'], entry['field'])['type'],
            **({'subject': entry['subject']} if entry.get('subject') else {}),
            # A time the plan read from the request, which the form fills in for the person to confirm.
            **({'proposed': entry['proposed']} if form_moment(entry.get('proposed')) else {}),
        }
        for entry in step.get('person_fields') or ()
        if entry['origin'] == ORIGIN_ASK and (entry['function'], entry.get('item', 1)) not in untied
    ]


def makes_only_asked(step):
    """Whether every email or invite this step may make needs an answer from the person."""
    items = stated_items(step.get('person_fields')).values()
    return bool(items) and all(any(entry['origin'] == ORIGIN_ASK for entry in stated) for stated in items)


def execution_order(steps, waits):
    """Steps in the order they run: those that ask for a field, and what needs them, come last.

    Returns ``[(index, step)]`` with each step's own index. The one form is then raised when
    everything that does not depend on it is done, so every draft it concerns can be shown.
    """
    held = set()
    for step in steps:
        if waits(step) or held & set(step.get('depends_on') or ()):
            held.add(step['step_id'])
    numbered = list(enumerate(steps))
    return [pair for pair in numbered if pair[1]['step_id'] not in held] + [
        pair for pair in numbered if pair[1]['step_id'] in held
    ]


# ----------------------------------------------------------------------------------------------
# The form the server writes
# ----------------------------------------------------------------------------------------------

# What happens to an item once its fields are given, by its action's delivery mode.
_DELIVERY_WORDS = {
    REVIEWED_MODE: 'Nothing is sent until you approve the {item} on its card.',
    'draft_delayed': (
        'If you send these details, the {item} goes out after a short delay without waiting for your approval.'
    ),
    'auto_send': 'If you send these details, the {item} goes out without an approval card.',
}
_PEOPLE_HELP = 'One email address on each line.'
_MISSING_ITEM_FIELD = 'Give every detail of the {item}, or leave all of them empty to continue without it.'
_FORM_TYPES = {
    FIELD_MOMENT: {'type': 'string', 'format': 'date-time'}, FIELD_FLAG: {'type': 'boolean'},
    FIELD_NUMBER: {'type': 'number'}, FIELD_INTEGER: {'type': 'integer'}, FIELD_TEXT: {'type': 'string'},
}


def _point_help(point, definition, time_zone):
    """What the form says beside one field."""
    if definition['type'] == FIELD_PEOPLE:
        if point.get('group'):
            return [
                'These are the members of the group. Choose who the invite goes to; the others are not invited.',
            ]
        if not point.get('choices'):
            return [_PEOPLE_HELP]
        if point.get('written'):
            return ['The step wrote these addresses. Choose the ones you mean, or enter another email address.']
        named = f' for "{point["named"]}"' if point.get('named') else ''
        return [f'The directory found these people{named}. Choose who you mean, or enter another email address.']
    if definition['type'] == FIELD_MOMENT:
        zone = f"Time zone: {time_zone or 'UTC'}."
        if form_moment(point.get('proposed')):
            return [zone, 'Filled in with the time the plan read from your request. Check it before you send.']
        return [zone]
    return [point['description']] if point.get('description') else []


def _point_item(point):
    """Which email, invite or action a field asked for at a call is for, or None where the plan says it."""
    if point['function'] in PERSON_FIELDS:
        label = point.get('label') or item_label(point.get('subject'))
        return f'the {item_name(point["function"])} "{label}"' if label else None
    words = ' '.join(point['function'].replace('_', ' ').split())
    return f'the action "{words}"' + (f' for "{point["label"]}"' if point.get('label') else '')


def _point_property(point, definition, alone):
    if definition['type'] in (FIELD_PEOPLE, FIELD_LIST):
        # Nobody is a valid answer for a field an email or invite can go without (from 1.0.325).
        return {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1 if alone and definition['needed'] else 0}
    proposed = form_moment(point.get('proposed')) if definition['type'] == FIELD_MOMENT else None
    return {
        **_FORM_TYPES[definition['type']], **({'enum': list(point['values'])} if point.get('values') else {}),
        **({'default': proposed} if proposed else {}),
    }


def form_question(points, *, modes, step_titles=None, time_zone=None):
    """The question the server writes for ``points``, and each point with its form field's name.

    Everything in it comes from the definitions above and from the plan's own step titles. With
    one item every field is required. With several, an item whose fields stay empty is not made.
    """
    items = list(dict.fromkeys((point['step_id'], point['function'], point['item']) for point in points))
    properties, named, choices = {}, [], {}
    for position, point in enumerate(points, 1):
        definition = point_definition(point)
        title = definition['title']
        if len(items) > 1:
            number = items.index((point['step_id'], point['function'], point['item'])) + 1
            title = f"{item_name(point['function']).capitalize()} {number}: {title}"
        which = _point_item(point)
        help_text = [*([f'For {which}.'] if which else []), *_point_help(point, definition, time_zone)]
        step_title = str((step_titles or {}).get(point['step_id']) or '').strip()
        if step_title:
            help_text.append(f'For the step "{step_title}".')
        name = f'field_{position}'
        properties[name] = {
            **_point_property(point, definition, len(items) == 1),
            'title': title, 'description': ' '.join(help_text),
        }
        if point.get('choices'):
            choices[name] = {'input': 'choices', 'allow_custom': True, 'choices': deepcopy(point['choices'])}
        named.append({**point, 'name': name})
    message = ['These details are needed, and only you can give them.']
    which = _point_item(points[0]) if len(items) == 1 else None
    if which:
        message.append(f'They are for {which}.')
    for function in dict.fromkeys(point['function'] for point in points):
        words = _DELIVERY_WORDS.get(modes.get(function))
        if words:
            message.append(words.format(item=item_name(function)))
    message.append(
        'You can also continue without them: the content is then in the reply and nothing is sent or created.'
        if all(point['function'] in PERSON_FIELDS for point in points)
        else 'You can also continue without them: what needs them is then not done, and the reply says so.'
    )
    return {
        'message': ' '.join(message),
        'requested_schema': {
            'type': 'object', 'properties': properties,
            'required': list(properties) if len(items) == 1 else [],
        },
        'ui_hints': {
            'order': list(properties), 'pages': [list(properties)], **({'fields': choices} if choices else {}),
        },
    }, named


def form_values(points, content):
    """What the person gave for each point, as ``({key: typed value}, problem)``.

    ``problem`` is the server's own sentence for the person when a value is not one its field can
    hold. A point left empty has no value, except a list of people the item can go without: left
    empty, it is nobody (from 1.0.325).
    """
    values, items, nobody = {}, {}, {}
    for point in points:
        definition = point_definition(point)
        given = (content or {}).get(point['name'])
        whose = (point['step_id'], point['function'], point['item'])
        item = items.setdefault(whose, {})
        if given in (None, '', []) and definition['type'] == FIELD_PEOPLE and not definition['needed']:
            # Nobody, for a field the item can go without, once anything else of it is given.
            nobody.setdefault(whose, []).append(point['key'])
            continue
        if given in (None, '', []):
            item[point['field']] = None
            continue
        value = typed_value(definition, given)
        if value is None:
            return {}, {
                FIELD_PEOPLE: 'Enter each person as one email address.',
                FIELD_MOMENT: 'Enter both a date and a time.', FIELD_INTEGER: 'Enter a whole number.',
                FIELD_NUMBER: 'Enter a number.',
            }.get(definition['type'], 'Enter a value.')
        values[point['key']] = item[point['field']] = value
    for whose, keys in nobody.items():
        if any(value is not None for value in items[whose].values()) or len(items) == 1:
            values.update({key: [] for key in keys})
            items[whose].update({key: [] for key in keys})
    for (_step_id, function, _item), given in items.items():
        if any(value is None for value in given.values()) and any(value is not None for value in given.values()):
            return {}, _MISSING_ITEM_FIELD.format(item=item_name(function))
        start, end = moment(given.get('start_datetime')), moment(given.get('end_datetime'))
        if start and end and (start.tzinfo is None) == (end.tzinfo is None) and end <= start:
            return {}, 'The end must be after the start.'
    return values, None


def not_held(for_approval, modes):
    """Of the functions a step was to call for approval, those whose action now sends by itself."""
    return {function for function in for_approval if modes.get(function) != REVIEWED_MODE}


def gate_items(step, resolved):
    """What one step may make, for ``PersonFieldGate``.

    ``resolved`` holds each asked point by key, as ``{'value': typed}`` or ``{'reason': code}``.
    """
    points = {(point['function'], point['item'], point['field']): point['key'] for point in asked_points(step)}
    items, untied = [], untied_items(step)
    for (function, number), entries in stated_items(step.get('person_fields')).items():
        item = {'function': function, 'item': number, 'fields': {}, 'found': [], 'reason': None, 'missing': []}
        if _subject_of(entries):
            item['subject'] = _subject_of(entries)
        for entry in entries:
            field = entry['field']
            if entry['origin'] == ORIGIN_LEFT_OUT:
                continue
            if entry.get(REVIEWED_ONLY) is True:
                item.setdefault(REVIEWED_ONLY, []).append(field)
            if entry['origin'] == ORIGIN_FOUND:
                item['found'].append({
                    'field': field, 'source': entry['source'],
                    **({'value': entry['value']} if 'value' in entry else {}),
                })
                continue
            value = entry.get('value')
            if entry['origin'] == ORIGIN_ASK:
                outcome = {'reason': NOT_TOLD_APART} if (function, number) in untied else (
                    resolved.get(points[(function, number, field)]) or {'reason': FORM_UNAVAILABLE}
                )
                if outcome.get('reason'):
                    item['reason'] = outcome['reason']
                    item['missing'].append(field)
                    continue
                value = outcome['value']
            if entry['origin'] == ORIGIN_ANSWER and (function, number) in untied:
                # A plan saved before items had subjects. A call that has the value stands; the
                # step's model is not told it, because it may have been another item's.
                item.setdefault('not_shown', []).append(field)
            if isinstance(value, list):
                value = list(dict.fromkeys([*(item['fields'].get(field) or []), *value]))
            item['fields'][field] = value
        items.append(item)
    return items


def not_made_note(execution_steps):
    """The reply's note of every email or invite that was not made, from the step records."""
    lines = [
        f'- {not_made_text(entry)}' for step in execution_steps or () if isinstance(step, dict)
        for entry in step.get('person_fields_not_made') or ()
    ]
    return 'Not sent or created:\n' + '\n'.join(dict.fromkeys(lines)) if lines else ''


def unchecked_note(execution_steps):
    """The reply's note of each remote agent step whose effects nothing here could check."""
    if not any(isinstance(step, dict) and step.get(REMOTE_UNCHECKED) is True for step in execution_steps or ()):
        return ''
    return (
        'Not checked: an agent in this reply runs on its own service. Anything it sent or created was '
        'not checked against the people, dates and times you gave.'
    )


def left_out_note(plan, execution_steps):
    """The reply's note of everyone an email or invite went without, from the plan that ran.

    Read from the plan, not from what a step returned, so it is said for a step that failed after
    its call too.
    """
    ran = {
        step['step_id']: step.get('person_fields_not_made') for step in execution_steps or ()
        if isinstance(step, dict) and step.get('status') not in (None, 'pending', 'skipped')
    }
    lines = [
        f'- {text}' for step in (plan or {}).get('steps') or () if step.get('step_id') in ran
        for text in left_out_texts(step, ran[step['step_id']])
    ] + [
        # Whom an agent's email went without, which only its step knew (1.0.269 to 1.0.325). Kept
        # for the records of runs made before agent steps had planned items.
        f'- {text}' for step in execution_steps or () if isinstance(step, dict)
        for text in left_out_texts({'person_fields': step.get('person_fields_left_out')})
    ]
    return 'Left out of an email or invite:\n' + '\n'.join(dict.fromkeys(lines)) if lines else ''


# ----------------------------------------------------------------------------------------------
# The write gate
# ----------------------------------------------------------------------------------------------

def field_words(fields, titles=None):
    titles = titles or {}
    words = [
        f'"{titles[field]}"' if field in titles else _FIELD_WORDS[field] for field in fields
        if field in titles or field in _FIELD_WORDS
    ]
    return ' and '.join([', '.join(words[:-1]), words[-1]] if len(words) > 1 else words) or 'its details'


def not_made_text(entry):
    """One item that was not made and why, in the server's own words."""
    reason = NOT_MADE_REASONS[entry['reason']].format(fields=field_words(entry['fields'], entry.get('titles')))
    label = f' "{entry["label"]}"' if entry.get('label') else ''
    if entry['function'] not in ITEM_NAMES:
        return f'The action for{label} was not run: {reason}.' if label else f'One action was not run: {reason}.'
    # With this reason, item 0 is a further call for an item that was made (``check``). With another,
    # it may be one that was never made.
    which = 'A further' if entry.get('item') == 0 and entry['reason'] == VALUES_NOT_USED else 'The'
    return f"{which} {ITEM_NAMES[entry['function']]}{label} was not made: {reason}."


def _record_scalars(value):
    """Every whole text value inside structured data. A bare text is not structured data."""
    pending, found = ([value] if isinstance(value, (dict, list, tuple)) else []), []
    while pending:
        item = pending.pop()
        for part in item.values() if isinstance(item, dict) else item:
            if isinstance(part, (dict, list, tuple)):
                pending.append(part)
            elif isinstance(part, str):
                found.append(part.strip())
    return found


def prepared_content(named_inputs):
    """The content an item was to carry, for the reply when the item is not made. ``""`` for none."""
    texts = [
        value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        for value in map(source_value, (named_inputs or {}).values()) if value not in (None, '', [], {})
    ]
    return '\n\n'.join(texts)


def _person_found(item):
    """One person of a directory search, from its typed fields, or None without an address."""
    if not isinstance(item, dict):
        return None
    addresses = [item[key].strip().lower() for key in _DIRECTORY_ADDRESS_KEYS if is_address(item.get(key))]
    if not addresses:
        return None
    details = [item.get(key) for key in ('jobTitle', 'department', 'officeLocation')]
    return {
        'addresses': list(dict.fromkeys(addresses)), 'name': str(item.get('displayName') or '').strip()[:_MAX_TEXT],
        'detail': ', '.join(
            detail.strip() for detail in details if isinstance(detail, str) and detail.strip()
        )[:_MAX_TEXT],
    }


def _name_key(name):
    return ' '.join(str(name or '').split()).casefold()


class DirectoryRecord:
    """What the directory returned to one step, from typed fields only.

    ``lookups`` keeps each search with everyone it found and whether the directory had more, so an
    address the step's model took from a search that found several people is known as a choice.
    """

    def __init__(self, self_address=None):
        self.self_addresses = set(people(self_address)) if self_address else set()
        self.directory = set()
        self.lookups = []
        # The call being checked, as its step sees it (``StepCalls``): ``item`` and ``bound`` where a
        # form was raised for this very call, its ``content``, its ``label`` and its model ``reply``.
        self.call = {}

    def subject_of(self, function, number):
        """The subject a plan gives this item, or None. An agent's step has no planned items."""
        return None

    def planned_subject(self, function, number):
        """This item's subject where it alone has it, so that a call can be known by it."""
        return None

    def item_of(self, function, parameters):
        """The number of the item a call about to be made is, or None where no plan states items."""
        return None

    def _corrects(self, entry):
        """Whether the call being made is a refused one, made again once the model had seen why.

        Calls written in one reply are never corrections of each other.
        """
        return bool(self.call.get('content')) and (
            entry.get('content') == self.call['content'] and entry.get('reply') != self.call.get('reply')
        )

    def observe(self, function, result, parameters=None):
        """Keep the addresses the directory returned in this step, from their typed fields."""
        if function not in DIRECTORY_FUNCTIONS and function != PROFILE_FUNCTION:
            return
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except ValueError:
                return
        target = self.self_addresses if function == PROFILE_FUNCTION else self.directory
        pending = [result]
        while pending:
            item = pending.pop()
            if isinstance(item, dict):
                if item.get('error'):
                    continue
                target.update(
                    item[key].strip().lower() for key in _DIRECTORY_ADDRESS_KEYS if is_address(item.get(key))
                )
                pending.extend(value for value in item.values() if isinstance(value, (dict, list)))
            elif isinstance(item, list):
                pending.extend(item)
        if function == DIRECTORY_SEARCH and isinstance(result, dict) and not result.get('error'):
            rows = result.get('value') if isinstance(result.get('value'), list) else []
            self.lookups.append({
                'query': _name_key((parameters or {}).get('query')), 'complete': not result.get('truncated'),
                'people': [person for person in map(_person_found, rows[:_MAX_VALUES]) if person],
            })

    def directory_state(self):
        return {
            'directory': sorted(self.directory), 'self': sorted(self.self_addresses), 'lookups': deepcopy(self.lookups),
        }

    def restore_directory(self, state):
        self.directory.update(state['directory'])
        self.self_addresses.update(state['self'])
        self.lookups = [*deepcopy(state['lookups']), *self.lookups]

    def found_with(self, address):
        """The searches that returned this address."""
        return [found for found in self.lookups if any(address in person['addresses'] for person in found['people'])]

    @staticmethod
    def offered(lookups):
        """The people these searches found, each once, as the form's choices."""
        choices = {}
        for person in (person for found in lookups for person in found['people']):
            address = person['addresses'][0]
            choices.setdefault(address, {
                'value': address, 'label': (f"{person['name']} ({address})" if person['name'] else address)[:200],
                'description': person['detail'],
            })
        return list(choices.values())[:_MAX_PEOPLE_OFFERED]

    @staticmethod
    def answered_value(point, outcome):
        """An answer with the people of the call it did not ask about; a closed reason as it is."""
        if 'value' not in outcome or point['type'] != FIELD_PEOPLE:
            return outcome
        return {'value': list(dict.fromkeys([*(point.get('keep') or ()), *outcome['value']]))}


def _point(function, definition, item=1, **facts):
    """One field a call needs from the person, before its step and key are added."""
    return {
        'function': function, 'item': item, 'field': definition['field'], 'type': definition['type'],
        'reason': POINT_VALUE_REQUIRED, **{key: value for key, value in facts.items() if value},
    }


class PersonFieldGate(DirectoryRecord):
    """Holds one step's calls to the values its plan stated or the person gave.

    ``items`` is ``[{'function', 'item', 'fields': {field: typed value}, 'found': [{'field',
    'source', 'value'}], 'reason': code or None, 'missing': [field]}]``. ``check`` runs before a
    call has any effect. A call that differs is refused and the step's model is told what to use.

    A call belongs to one item. With one item in the plan it is that one. With several it is the one
    with the call's exact subject, or, where a subject is shared or missing, the one not yet made
    whose stated values all equal the call's. Any other call is refused and told the items. Where
    the item goes out without a card, one that was made takes no second, different call.

    ``open_points`` says which fields a call needs that nobody has given yet. What the person then
    answered, or did not, is kept in ``at_call``, never in ``items``: ``items`` is what the plan
    stated, and is what the step's saved operations are recorded under.
    """

    def __init__(
        self, items, *, named_inputs=None, self_address=None, time_zone=None, zone_name=None, modes=None,
        for_approval=(),
    ):
        super().__init__(self_address)
        self.items = [dict(item, made=False, refused=False) for item in items]
        self.named_inputs = named_inputs or {}
        # An item the plan did not foresee, once its fields were asked for at a call.
        self.added = []
        self.at_call = {}
        # The email or invite each of those was asked for: its label, content and model reply.
        self.asked_for = {}
        self._numbers = {}
        # The calls that were made, as digests, and those refused that no stated item speaks for.
        self.made_calls = {}
        self.extra = []
        self.told_to_search = set()
        self.time_zone = time_zone
        # Gives a Microsoft (Windows) zone name's IANA name; supplied by its owner.
        self.zone_name = zone_name or (lambda name: name)
        self.modes = modes or {}
        # What the plan was to prepare for approval and the action now sends by itself: never called.
        self.for_approval = frozenset(for_approval)
        self.not_held = not_held(for_approval, self.modes)
        for item in self.items:
            if item['function'] in self.not_held:
                item.update(reason=NOT_HELD, missing=[])
            unseen = item.get(REVIEWED_ONLY)
            if unseen and not item['reason'] and self.modes.get(item['function']) != REVIEWED_MODE:
                # Planned for a card, and the action no longer shows one: nobody would see the address.
                item.update(reason=NOT_WRITTEN, missing=list(dict.fromkeys(unseen)))
        self.unstated = {}
        # Reads a group's members for the person to choose from: ``reader(group_id)`` gives
        # ``[{'address', 'name'}]``, or None where they cannot be read. Set by the step's call.
        self.group_reader = None
        # The invites whose group the person chose from, or could not: ``{(function, item)}``.
        self.group_chosen = set()

    def fingerprint_value(self):
        return [
            {key: item[key] for key in ('function', 'item', 'subject', 'fields', 'found', 'reason') if key in item}
            for item in self.items
        ]

    def _view(self, item):
        """An item with what the person gave at a call, or the closed reason that nobody did."""
        given = self.at_call.get((item['function'], item['item']))
        if not given:
            return item
        view = {**item, 'fields': dict(item['fields']), 'missing': list(item['missing'])}
        view['found'] = [found for found in item['found'] if found['field'] not in given]
        for field, outcome in given.items():
            if 'value' in outcome:
                view['fields'][field] = deepcopy(outcome['value'])
            else:
                view['reason'] = outcome['reason']
                view['missing'].append(field)
        if (item['function'], item['item']) in self.group_chosen:
            # The person chose who of the group is invited, so the group itself is not added.
            view['fields']['include_group_members'] = False
            view['fields'].pop('group_id', None)
        return view

    def settle_at_call(self, point, outcome):
        """Keep what one field asked for at a call came to: ``{'value': ...}`` or ``{'reason': ...}``."""
        function, number = point['function'], point['item']
        if not any((item['function'], item['item']) == (function, number) for item in [*self.items, *self.added]):
            self.added.append({
                'function': function, 'item': number, 'fields': {}, 'found': [], 'reason': None, 'missing': [],
                'made': False, 'refused': False,
            })
        self.asked_for.setdefault((function, number), {
            'label': point.get('label'), 'content': point.get('content'), 'subject': point.get('subject'),
            'reply': self.call.get('reply'),
        })
        outcome = self.answered_value(point, outcome)
        self.at_call.setdefault((function, number), {})[point['field']] = outcome
        if point.get('group'):
            self.group_chosen.add((function, number))
        return outcome

    def _group_point(self, function, number, wanted, group_id, keep=(), written=()):
        """The point that lists a group's members, where an invite would add all of them unseen.

        None where none is needed (from 1.0.325). Where the members cannot be listed, the item
        is given its closed reason instead, and is not made. ``written`` are other addresses the
        call named, offered beside the members.
        """
        if (
            function != 'create_calendar_invite' or self.modes.get(function) == REVIEWED_MODE
            or _flag(wanted) is not True or (function, number) in self.group_chosen
        ):
            return None
        definition = field_definition(function, 'attendee_emails')
        keep = [person for person in people(list(keep or ())) if person not in self.self_addresses]
        members = self.group_reader(str(group_id or '').strip()) if callable(self.group_reader) else None
        choices = {}
        for member in members or ():
            address = str(member.get('address') or '').strip().lower()
            if is_address(address) and address not in self.self_addresses and address not in keep:
                name = str(member.get('name') or '').strip()[:_MAX_TEXT]
                choices.setdefault(address, {
                    'value': address, 'label': (f'{name} ({address})' if name else address)[:200], 'description': '',
                })
        for address in written:
            if address not in keep:
                choices.setdefault(address, {'value': address, 'label': address, 'description': ''})
        point = _point(function, definition, number, keep=keep, group=True, choices=list(choices.values()))
        reason = GROUP_UNREADABLE if members is None else (
            GROUP_TOO_LARGE if len(choices) > _MAX_GROUP_CHOICES else None
        )
        if reason:
            self.settle_at_call(point, {'reason': reason})
            return None
        if not choices:
            # Nobody but the people it names is in the group, so there is nobody to choose.
            self.settle_at_call(point, {'value': []})
            return None
        return point

    def call_parameters(self, function, parameters):
        """The call to make, where the person chose who of a group it invites; else the call as written.

        The group's own flag is then off, so the action adds nobody else (from 1.0.325).
        """
        if function != 'create_calendar_invite' or not self.group_chosen or _flag(
            parameters.get('include_group_members'),
        ) is not True:
            return parameters
        chosen = [number for name, number in self.group_chosen if name == function]
        number = self.call.get('item') if self.call.get('bound') else None
        if number is None:
            subject = exact_subject(parameters.get('subject'))
            named = [
                each for each in chosen if subject and subject in (
                    self.subject_of(function, each), (self.asked_for.get((function, each)) or {}).get('subject'),
                )
            ]
            number = named[0] if len(named) == 1 else (chosen[0] if len(chosen) == 1 else None)
        view = next((
            self._view(item) for item in [*self.items, *self.added] if (item['function'], item['item']) == (function, number)
        ), None)
        if view is None or view['reason']:
            return parameters
        attendees = []
        for person in view['fields'].get('attendee_emails') or ():
            attendees.extend(sorted(self.self_addresses) if person == SELF else [person])
        return {
            **parameters, 'attendee_emails': list(dict.fromkeys(attendees)), 'include_group_members': False,
            'group_id': '',
        }

    def new_item(self, function):
        """The number of an item the plan did not foresee. A number is given out once."""
        taken = [item['item'] for item in [*self.items, *self.added] if item['function'] == function]
        self._numbers[function] = max([0, *taken, self._numbers.get(function, 0)]) + 1
        return self._numbers[function]

    def subject_of(self, function, number):
        """The subject the plan gives this item, or None."""
        return next((
            item.get('subject') for item in self.items if (item['function'], item['item']) == (function, number)
        ), None)

    def planned_subject(self, function, number):
        """This item's subject where it alone has it, so that a call can be known by it."""
        subject = self.subject_of(function, number)
        same = [item for item in self.items if item['function'] == function and item.get('subject') == subject]
        return subject if subject and len(same) == 1 else None

    def requested_item(self, function, label):
        """``(number, problem)``: the item the step's model asks about by ``label``.

        A planned item is named by its exact subject, and the only one needs no name. Where the plan
        has none, a name finds the item a form already asked about under it, or begins one.
        """
        planned = [item for item in self.items if item['function'] == function]
        if planned:
            named = planned if len(planned) == 1 else [
                item for item in planned if item.get('subject') and item['subject'] == exact_subject(label)
            ]
            if len(named) != 1:
                return None, 'for_must_be_one_planned_subject'
            made = named[0]['made'] and self.modes.get(function) != REVIEWED_MODE
            return (None, 'item_already_made') if made else (named[0]['item'], None)
        key = _name_key(item_label(label))
        if not key:
            return None, 'for_required'
        for item in self.added:
            asked = self.asked_for.get((function, item['item'])) or {}
            if item['function'] == function and _name_key(asked.get('label')) == key:
                return item['item'], None
        return self.new_item(function), None

    def item_value(self, function, number, field):
        """What the plan or the person gave for a field of this item, or None."""
        for item in map(self._view, [*self.items, *self.added]):
            if (item['function'], item['item']) == (function, number) and not item['reason']:
                value = item['fields'].get(field)
                return None if value in (None, '', []) else deepcopy(value)
        return None

    def requested_points(self, function, number, fields):
        """The points of fields the step's model asks for, with who the directory found for them."""
        item = next((
            item for item in map(self._view, [*self.items, *self.added])
            if (item['function'], item['item']) == (function, number)
        ), None)
        if item is None:
            return self._new_points(function, number, {})
        points = []
        for field in fields:
            names = [
                name for found in item['found'] if found['field'] == field
                for name in (found['value'] if isinstance(found.get('value'), list) else [found.get('value')]) if name
            ]
            searches = [found for found in self.lookups if found['query'] in {_name_key(name) for name in names}]
            stated = item['fields'].get(field)
            points.append(_point(
                function, field_definition(function, field), number, named=', '.join(names),
                choices=self.offered(searches), keep=stated if isinstance(stated, list) else None,
            ))
        return points

    def _new_points(self, function, number, parameters):
        """Everything an item the plan did not foresee needs. One form asks for all of it.

        Every person it names is chosen by the person: from those the directory found and the
        addresses the call wrote, and, for an invite of a group that goes out without a card, from
        the group's members. A time the call wrote is filled in for the person to confirm. Nothing
        the call wrote stands by itself (from 1.0.325; before, only the needed fields were asked
        for, and the others had to be left out).
        """
        points = []
        for definition in field_definitions(function):
            field, value = definition['field'], parameters.get(definition['field'])
            if definition['type'] == FIELD_PEOPLE:
                written = [person for person in people(value) if is_address(person) and not (
                    field == 'attendee_emails' and person in self.self_addresses
                )]
                if field == 'attendee_emails' and _flag(parameters.get('include_group_members')) is True and (
                    self.modes.get(function) != REVIEWED_MODE
                ):
                    group = self._group_point(
                        function, number, True, parameters.get('group_id'), written=written,
                    )
                    if group is None:
                        # The members could not be listed, and the item is not made: nothing is asked.
                        # Or nobody else is in the group, and there is nobody to choose.
                        if self._view_reason(function, number):
                            return []
                        continue
                    points.append(group)
                    continue
                if not definition['needed'] and not written:
                    continue
                choices = self.offered([found for person in written for found in self.found_with(person)])
                known = {choice['value'] for choice in choices}
                choices += [
                    {'value': person, 'label': person, 'description': ''} for person in written if person not in known
                ]
                points.append(_point(
                    function, definition, number, choices=choices[:_MAX_PEOPLE_OFFERED], written=bool(written),
                ))
            elif definition['needed']:
                proposed = form_moment(value) if definition['type'] == FIELD_MOMENT else None
                points.append(_point(function, definition, number, proposed=proposed))
        return points

    def _view_reason(self, function, number):
        """The closed reason an item already has, or None."""
        return next((
            self._view(item)['reason'] for item in [*self.items, *self.added]
            if (item['function'], item['item']) == (function, number)
        ), None)

    def _differs(self, item, function, parameters):
        """The fields in which a call is not what this item states."""
        return [
            definition['field'] for definition in field_definitions(function)
            if not self._field_holds(item, definition, parameters.get(definition['field']))
        ]

    def _own_item(self, function, parameters):
        """The planned item this call is, or None when that cannot be told."""
        planned = [item for item in self.items if item['function'] == function]
        if len(planned) <= 1:
            return planned[0] if planned else None
        subject = exact_subject(parameters.get('subject'))
        same = [item for item in planned if subject and item.get('subject') == subject]
        if len(same) == 1:
            return same[0]
        # Nothing but the stated values tells these apart.
        held = [
            item for item in same or [item for item in planned if not item.get('subject')]
            if not self._view(item)['reason'] and not self._differs(self._view(item), function, parameters)
        ]
        waiting = [item for item in held if not item['made']]
        if not waiting and self.modes.get(function) == REVIEWED_MODE:
            waiting = held
        if len(waiting) > 1:
            waiting = [item for item in waiting if self._searched_for(item, function, parameters)]
        return waiting[0] if len(waiting) == 1 else None

    def _searched_for(self, item, function, parameters):
        """Whether the search for this item's own person gave the call its address."""
        called = {
            person for definition in field_definitions(function) if definition['type'] == FIELD_PEOPLE
            for person in people(parameters.get(definition['field']))
        }
        queries = {found['query'] for person in called for found in self.found_with(person)}
        return any(
            _name_key(name) in queries for found in item['found'] if found['source'] == SOURCE_DIRECTORY
            for name in (found['value'] if isinstance(found.get('value'), list) else [found.get('value')]) if name
        )

    def _closed(self, item):
        """Whether this item takes no other call: it was made, and nobody would see a second one."""
        return item['made'] and self.modes.get(item['function']) != REVIEWED_MODE

    def open_points(self, function, parameters):
        """What this call needs that only the person can give: ``(points, names)``.

        ``names`` are the people to search for by their whole stated name first: a search for less
        than the name, or one the directory cut short, does not show whether one person is meant.
        Nothing is open where the call only differs from what was stated: ``check`` refuses that.
        """
        if function not in PERSON_FIELDS or function in self.not_held or self.call.get('bound'):
            return [], []
        if call_digest(function, parameters) in self.made_calls:
            return [], []
        if any(item['function'] == function for item in self.items):
            base = self._own_item(function, parameters)
            item = self._view(base) if base is not None else None
            if item is None or item['reason'] or self._closed(base):
                return [], []
            points, names = self._unresolved(item, parameters)
            fits = set(self._differs(item, function, parameters)) <= {found['field'] for found in item['found']}
            if not fits:
                return [], []
            if not names:
                group = self._group_point(
                    function, item['item'], item['fields'].get('include_group_members'),
                    item['fields'].get('group_id') or parameters.get('group_id'), item['fields'].get('attendee_emails'),
                )
                if group is not None:
                    points.append(group)
            return points, names
        # The plan foresaw none. A call that does not carry what was given for another is a new one.
        same = None
        # An unforeseen item that was made, where nobody sees a second one, covers no other call: a
        # further email or invite is an item of its own, asked for by itself (from 1.0.325).
        for item in (self._view(item) for item in self.added if item['function'] == function and not self._closed(item)):
            if item['reason']:
                asked = self.asked_for.get((function, item['item'])) or {}
                if self.call.get('content') and asked.get('content') == self.call['content']:
                    same = item['item']
            elif not any(field_definition(function, field)['needed'] for field in self._differs(item, function, parameters)):
                return [], []
        if same is not None:
            # The call that was already refused, made again.
            self.call['item'] = same
            return [], []
        return self._new_points(function, self.new_item(function), parameters), []

    def _unresolved(self, item, parameters):
        points, names = [], []
        reviewed = self.modes.get(item['function']) == REVIEWED_MODE
        for field in dict.fromkeys(found['field'] for found in item['found']):
            definition = field_definition(item['function'], field)
            sources = [found for found in item['found'] if found['field'] == field]
            stated = list(item['fields'].get(field) or []) if definition['type'] == FIELD_PEOPLE else []
            wanted = [name for found in sources for name in (
                found['value'] if isinstance(found.get('value'), list) else [found.get('value')]
            ) if name]
            facts = {'item': item['item'], 'keep': stated}
            if definition['type'] != FIELD_PEOPLE or all(found['source'] != SOURCE_DIRECTORY for found in sources):
                readable = any(
                    is_address(str(value)) or moment(str(value)) is not None
                    for found in sources for value in self._source_values(found)
                )
                if not readable or not reviewed:
                    points.append(_point(item['function'], definition, **facts))
                continue
            facts['named'] = ', '.join(wanted)
            called = [
                person for person in people(parameters.get(field)) if person in self.directory and person not in stated
            ]
            if not reviewed:
                # Nobody sees this item before it goes out, so a person the directory found is asked about.
                searches = [found for person in called for found in self.found_with(person)]
                points.append(_point(item['function'], definition, choices=self.offered(searches), **facts))
                continue
            if not self.directory:
                if self.lookups:
                    points.append(_point(item['function'], definition, **facts))
                continue
            unsure = {person: self._others(person, wanted) for person in called}
            unsure = {person: searches for person, searches in unsure.items() if searches}
            whole = [name for name in wanted if _name_key(name) not in self.told_to_search and not any(
                found['complete'] and found['query'] == _name_key(name) for found in self.lookups
            )] if unsure else []
            if whole:
                names.extend(whole)
            elif unsure:
                facts['keep'] = [*stated, *(person for person in called if person not in unsure)]
                points.append(_point(
                    item['function'], definition,
                    choices=self.offered([found for searches in unsure.values() for found in searches]), **facts,
                ))
        return points, names

    def _others(self, person, wanted):
        """The searches in which this person was one of several, or may have been; none when only they match."""
        searches = self.found_with(person)
        names = {_name_key(name) for name in wanted}
        if any(
            found['complete'] and len(found['people']) == 1 and (not names or found['query'] in names)
            for found in searches
        ):
            return []
        return [found for found in searches if len(found['people']) > 1 or not found['complete']]

    def search_refusal(self, function, names):
        """The refusal that has the step's model search for a whole name before anybody is asked."""
        self.told_to_search.update(_name_key(name) for name in names)
        item = next((item for item in self.items if item['function'] == function and not item['made']), None)
        if item is not None:
            # Not made unless the model comes back with the person it then finds.
            item['refused'] = True
        return failed_result({
            'error': REFUSAL_CODE, 'error_type': 'invalid_argument', 'operation': function,
            'reason': 'several_people_may_match', 'look_up': list(names), 'top': _MAX_PEOPLE_OFFERED,
            'message': (
                'The search that gave this address found several people, or the directory had more. Call '
                'search_users with each whole name in look_up and this top, then make this call again. '
                'Nothing was sent.'
            ),
        })

    def task(self, own=None):
        """What the step's model is told: the values to use, who to look up, what not to make.

        What a form at a call was answered is told only in the refusal of a call for that item
        (``own``, its function and number), never here or for another item.
        """
        told = []
        for base in [*self.items, *self.added]:
            key, item = (base['function'], base['item']), self._view(base)
            if key in self.at_call and key != own and not item['reason']:
                if base not in self.items:
                    continue
                item = base
            entry = {'function': item['function'], 'item': item['item']}
            subject = item.get('subject') or (self.asked_for.get(key) or {}).get('subject')
            if subject:
                entry['subject'] = subject
            if item['reason']:
                entry['do_not_make'] = item['reason']
            else:
                entry['values'] = {
                    field: sorted(self.self_addresses) + [person for person in value if person != SELF]
                    if isinstance(value, list) and SELF in value and self.self_addresses else deepcopy(value)
                    for field, value in item['fields'].items() if field not in item.get('not_shown', ())
                }
                if item.get('not_shown'):
                    entry['not_shown'] = list(dict.fromkeys(item['not_shown']))
                if item['function'] == 'create_calendar_invite' and 'timezone' not in entry['values'] and self.time_zone:
                    entry['values']['timezone'] = self.time_zone
                if item['found']:
                    entry['look_up'] = deepcopy(item['found'])
            told.append(entry)
        return {'instructions': GATE_INSTRUCTIONS, 'items': told}

    def _source_values(self, found):
        if found['source'] == SOURCE_DIRECTORY:
            return self.directory
        return set(_record_scalars(source_value(self.named_inputs.get(found['source']))))

    def _people_hold(self, item, definition, value):
        called = set(people(value))
        stated = item['fields'].get(definition['field']) or []
        for person in stated:
            if person == SELF:
                if not called & self.self_addresses:
                    return False
                called -= self.self_addresses
            elif person in called:
                called.discard(person)
            else:
                return False
        sources = [found for found in item['found'] if found['field'] == definition['field']]
        for found in sources:
            if not called & {str(entry).lower() for entry in self._source_values(found)}:
                return False
        allowed = {
            str(entry).lower() for found in sources for entry in self._source_values(found) if is_address(str(entry))
        }
        if definition['field'] == 'attendee_emails':
            # The organizer is never invited: the invite itself leaves their address out.
            allowed |= self.self_addresses
        return called <= allowed

    def _zone_of(self, item):
        return self.zone_name(item['fields'].get('timezone') or self.time_zone)

    def _field_holds(self, item, definition, value):
        field, stated = definition['field'], item['fields'].get(definition['field'])
        kind = definition['type']
        if kind == FIELD_PEOPLE:
            return self._people_hold(item, definition, value)
        if kind == FIELD_MOMENT:
            sources = [found for found in item['found'] if found['field'] == field]
            zone = self._zone_of(item)
            return any(
                same_moment(value, candidate, zone)
                for candidate in ([stated] if stated else [part for found in sources for part in self._source_values(found)])
            )
        if kind == FIELD_ZONE:
            # A time means nothing without its zone, so the zone is held as the time is.
            expected = stated or self.time_zone
            return not expected or self.zone_name(str(value or '').strip()) == self.zone_name(expected)
        if kind == FIELD_FLAG:
            return (False if value is None else _flag(value)) == bool(stated)
        return str(value or '').strip() == (stated or '')

    def check(self, function, parameters):
        """None when the call may be made, else the refusal returned to the step's model."""
        if function not in PERSON_FIELDS:
            return None
        items = [item for item in [*self.items, *self.added] if item['function'] == function]
        if function in self.not_held:
            if not items:
                self.unstated[function] = NOT_HELD
            return self._refusal(function, [], NOT_HELD)
        if not items:
            self.unstated[function] = NOT_STATED
            return self._refusal(function, [], NOT_STATED)
        if call_digest(function, parameters) in self.made_calls:
            # The same call again: its operation's own record answers it.
            return None
        asked = next((item for item in items if item['item'] == self.call.get('item')), None)
        if asked is not None and self._view(asked)['reason']:
            return self._refusal(function, self._view(asked)['missing'], self._view(asked)['reason'], asked)
        if any(item['function'] == function for item in self.items):
            own = asked if asked is not None and self.call.get('bound') else self._own_item(function, parameters)
            if own is None:
                return self._untied(function, parameters)
            if self._closed(own):
                self._keep_extra(function, ALREADY_MADE, parameters)
                return self._refusal(function, [], ALREADY_MADE, own)
            items = [own]
        elif asked is not None and self.call.get('bound'):
            items = [asked]
        else:
            items = [item for item in items if not self._closed(item)]
            if not items:
                self._keep_extra(function, ALREADY_MADE, parameters)
                return self._refusal(function, [], ALREADY_MADE)
        differing = None
        for base in items:
            item = self._view(base)
            if item['reason']:
                continue
            if item['found'] and self.modes.get(function) != REVIEWED_MODE:
                wrong = [found['field'] for found in item['found']]
            else:
                wrong = self._differs(item, function, parameters)
            if not wrong:
                return None
            if differing is None or len(wrong) < len(differing[1]):
                differing = (base, wrong)
        if differing is None:
            first = self._view(items[0])
            return self._refusal(function, first['missing'], first['reason'], items[0])
        base, wrong = differing
        base['refused'] = True
        if base['made'] and any(field_definition(function, field)['needed'] for field in wrong):
            # The item itself was made, so it does not speak for this further call.
            self._keep_extra(function, VALUES_NOT_USED, parameters, [
                field for field in wrong if field_definition(function, field)['needed']
            ])
        return self._refusal(function, wrong, None, base)

    def _keep_extra(self, function, reason, parameters, fields=()):
        entry = {
            'function': function, 'reason': reason, 'fields': list(fields),
            'label': item_label(parameters.get('subject')),
            'content': self.call.get('content') or call_content(function, parameters), 'reply': self.call.get('reply'),
        }
        if not any((kept['content'], kept['reason']) == (entry['content'], reason) for kept in self.extra):
            self.extra.append(entry)

    def _untied(self, function, parameters):
        """The refusal of a call that could be several planned items, or none, with what they are."""
        waiting = [item for item in self.items if item['function'] == function and not self._closed(item)]
        for item in waiting:
            item.update(refused=True, untied=True)
        if not waiting:
            self._keep_extra(function, ALREADY_MADE, parameters)
        return failed_result({
            'error': REFUSAL_CODE, 'error_type': 'invalid_argument', 'operation': function,
            'reason': NOT_TIED if waiting else ALREADY_MADE,
            'message': (
                'The plan has several items of this function and this call is not exactly one of them. Use the '
                'subject and values of one item in person_fields that was not made yet. Nothing was sent.'
            ),
            'person_fields': [
                entry for entry in self.task()['items'] if entry['function'] == function
                and any(item['item'] == entry['item'] for item in waiting)
            ],
        })

    def _refusal(self, function, fields, reason, own=None):
        if reason == ALREADY_MADE:
            message = f'The plan has one {ITEM_NAMES[function]} here and it was already made. Do not make another one.'
        elif reason:
            message = f'This {ITEM_NAMES[function]} is not to be made in this step.' + (
                ' Nobody gave these fields for it, and no other value stands for them.' if fields else ''
            )
        else:
            message = (
                'These fields must hold exactly the values in person_fields, or an address the named '
                'source returned in this step. Nothing was sent.'
            )
        # The values of an answer only where this call is the one it was asked for.
        told = (function, own['item']) if own is not None and self.call.get('bound') else None
        return failed_result({
            'error': REFUSAL_CODE, 'error_type': 'invalid_argument', 'operation': function, 'fields': list(fields),
            'message': message, **({'reason': reason} if reason else {}), 'person_fields': self.task(told)['items'],
        })

    def made(self, function, parameters):
        """Record that a call was made, for the item it is."""
        digest = call_digest(function, parameters)
        if digest in self.made_calls:
            return
        self.extra = [entry for entry in self.extra if entry['function'] != function or not self._corrects(entry)]
        for base in self.added:
            if base['function'] == function and self._view(base)['reason'] and self._corrects(
                self.asked_for.get((function, base['item'])) or {},
            ):
                base['made'] = True
        own = self._item_called(function, parameters)
        if own is not None:
            own['made'] = True
        self.made_calls[digest] = own['item'] if own is not None else None

    def _item_called(self, function, parameters):
        """The item an allowed call is: the one it was asked about, or the one its values are."""
        if any(item['function'] == function for item in self.items):
            asked = next((
                item for item in self.items if (item['function'], item['item']) == (function, self.call.get('item'))
            ), None)
            return asked if asked is not None and self.call.get('bound') else self._own_item(function, parameters)
        return next((
            item for item in self.added if item['function'] == function and not item['made']
            and not self._view(item)['reason'] and not self._differs(self._view(item), function, parameters)
        ), None)

    def item_of(self, function, parameters):
        """The number of the item an allowed call is, kept with the call's own record (from 1.0.270)."""
        digest = call_digest(function, parameters)
        if digest in self.made_calls:
            return self.made_calls[digest]
        own = self._item_called(function, parameters)
        return own['item'] if own is not None else None

    def made_before(self, function, number):
        """An earlier attempt of this step, or the part before a wait, made this item."""
        for item in [*self.items, *self.added]:
            if (item['function'], item['item']) == (function, number):
                item['made'] = True

    def not_made(self):
        """The items this step did not make because of their person fields, with the closed reason."""
        outcomes = []
        for item in map(self._view, [*self.items, *self.added]):
            if item['made']:
                continue
            label = (self.asked_for.get((item['function'], item['item'])) or {}).get('label') or item_label(
                item.get('subject'),
            )
            entry = {'function': item['function'], 'item': item['item'], **({'label': label} if label else {})}
            needed = [definition['field'] for definition in field_definitions(item['function']) if definition['needed']]
            if item['reason']:
                outcomes.append({**entry, 'reason': item['reason'], 'fields': list(item['missing'])})
            elif item.get('untied'):
                outcomes.append({**entry, 'reason': NOT_TIED, 'fields': needed})
            elif item['refused']:
                unfound = [
                    found['field'] for found in item['found']
                    if not any(is_address(str(value)) or moment(str(value)) for value in self._source_values(found))
                ]
                outcomes.append({
                    **entry, 'reason': NOT_FOUND if unfound else VALUES_NOT_USED,
                    'fields': list(dict.fromkeys(unfound)) or needed,
                })
        for function, reason in self.unstated.items():
            outcomes.append({
                'function': function, 'item': 1, 'reason': reason,
                'fields': [item['field'] for item in field_definitions(function) if item['needed']],
            })
        return [*outcomes, *({
            'function': entry['function'], 'item': 0, 'reason': entry['reason'], 'fields': entry['fields'],
            **({'label': entry['label']} if entry['label'] else {}),
        } for entry in self.extra)]

