# functions_chat_values.py
"""Small value readers shared by the chat stream and the tabular code: integers and log text."""


def _safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _bounded_int(value, default, minimum=None, maximum=None):
    parsed_value = _safe_int(value, default=default)
    if minimum is not None:
        parsed_value = max(parsed_value, minimum)
    if maximum is not None:
        parsed_value = min(parsed_value, maximum)
    return parsed_value


def _truncate_log_text(value, max_length=500):
    normalized = str(value or '').strip()
    if len(normalized) <= max_length:
        return normalized
    return f"{normalized[:max_length]}..."
