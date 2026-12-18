# functions_rate_limit.py
"""Helpers for the user-visible rate limiting (HTTP 429) response message.

SimpleChat returns 429 from several unrelated places: chat streaming when
provider retries are exhausted, text to speech, the Swagger spec endpoints and
inbound MCP tool calls. Each of those used to carry its own hard-coded string,
so a throttled user got a different and usually unhelpful explanation depending
on which surface they happened to hit.

Resolution lives here so every surface renders the same admin-authored message,
and so the fallback rules are defined exactly once.
"""

import re

RATE_LIMIT_MESSAGE_DEFAULT = (
    "**You have reached the request limit.**\n\n"
    "Too many requests were sent in a short period of time. "
    "Please wait a moment and try again."
)
RATE_LIMIT_MESSAGE_MAX_LENGTH = 3000

# The limits that can stop a piece of work, by the typed failure's code (from 1.0.283).
TOKEN_QUOTA_CODE = 'provider_quota_exceeded'
REQUEST_LIMIT_CODE = 'provider_rate_limited'
_LIMIT_REASONS = {
    TOKEN_QUOTA_CODE: 'the token quota is used up',
    REQUEST_LIMIT_CODE: 'the request limit was reached',
}
LIMIT_CODES = frozenset(_LIMIT_REASONS)


def normalize_rate_limit_message(value):
    """Return a non-empty, bounded Markdown message."""
    candidate = str(value or '').replace('\r\n', '\n').replace('\r', '\n').strip()
    if not candidate:
        return RATE_LIMIT_MESSAGE_DEFAULT
    return candidate[:RATE_LIMIT_MESSAGE_MAX_LENGTH]


def build_rate_limit_message(settings):
    """Return the Markdown message shown when a request is rate limited.

    Falls back to the built-in default when an admin has not opted in to a
    custom message, so a throttled user is never left with an empty response.
    """
    rate_limit_settings = settings if isinstance(settings, dict) else {}

    if not rate_limit_settings.get('enable_custom_rate_limit_message', False):
        return RATE_LIMIT_MESSAGE_DEFAULT

    return normalize_rate_limit_message(rate_limit_settings.get('rate_limit_message'))


def build_limit_stop_message(settings, code, stopped, *, extra='', markdown=True):
    """The administrator's rate limit message, then what stopped and which limit stopped it.

    ``stopped`` is the start of a sentence, such as "Your request was not planned". ``markdown``
    is False for a surface that shows plain text, such as a workflow run's error.
    """
    message = build_rate_limit_message(settings)
    sentence = f'{stopped} because {_LIMIT_REASONS[code]}.'
    if extra:
        sentence = f'{sentence} {extra}'
    if markdown:
        return f'{message}\n\n{sentence}'
    return f'{plain_limit_text(message)} {sentence}'


def plain_limit_text(message):
    """A Markdown message as one plain line. A link keeps its address."""
    text = re.sub(r'!?\[([^\]]*)\]\(([^)\s]+)[^)]*\)', r'\1 (\2)', str(message or ''))
    text = re.sub(r'(?m)^\s{0,3}(?:#{1,6}|>|[-*+])\s+', '', text)
    text = re.sub(r'\*\*|__|`', '', text)
    text = re.sub(r'(?<!\w)\*(\S[^*]*)\*', r'\1', text)
    return re.sub(r'\s+', ' ', text).strip()


def build_rate_limit_error_payload(settings, **extra):
    """Return the JSON body for a rate limited response.

    The message stays raw Markdown because callers render it differently: the
    chat client parses it with marked, while server-rendered pages run it
    through the Jinja markdown filter.
    """
    payload = {
        'error': build_rate_limit_message(settings),
        'rate_limited': True,
    }

    for key, value in extra.items():
        if value is not None:
            payload[key] = value

    return payload
