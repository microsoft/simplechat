# elicitation_choices.py
"""Bootstrap-free presentation hints for open questions, never authorization choices."""

MAX_CUSTOM_ANSWER_LENGTH = 4000
MAX_CHOICES = 40
MAX_CHOICE_VALUE_LENGTH = 500
MAX_CHOICE_LABEL_LENGTH = 200
MAX_CHOICE_DESCRIPTION_LENGTH = 500
CHOICE_PROPERTIES = ("value", "label", "description")


class ChoiceHintError(ValueError):
    """A choice hint its author can correct.

    ``rule`` names the one condition that failed and ``detail`` locates it with indexes,
    counts, limits and closed lists. Neither holds any of a choice's own text, so both can be
    logged and returned to the author.
    """

    def __init__(self, message, rule, **detail):
        self.rule, self.detail = rule, detail
        super().__init__(message)


def normalize_choice_hint(rules, hint):
    """Keep suggestions outside JSON Schema enums so custom answers remain honest."""
    value_rules = rules.get("items", {}) if rules["type"] == "array" else rules
    choices = hint.get("choices")
    closed = "enum" in value_rules
    allow_custom = hint.get("allow_custom", not closed)

    def question(rule, **detail):
        return ChoiceHintError("Invalid choice question.", rule, **detail)

    def choice_refused(rule, index, **detail):
        return ChoiceHintError("Invalid question choice.", rule, choice_index=index, **detail)

    if value_rules.get("type") != "string":
        raise question("choice_field_not_string", expected_type="string")
    if type(allow_custom) is not bool:
        raise question("allow_custom_not_boolean", expected_type="boolean")
    if allow_custom and closed:
        raise question("allow_custom_with_enum")
    if not allow_custom and not closed:
        raise question("closed_choices_without_enum")
    if closed and any(not isinstance(value, str) for value in value_rules["enum"]):
        raise question("enum_value_not_string", expected_type="string")
    if type(choices) is not list:
        raise question("choices_not_a_list", expected_type="array")
    if not 1 <= len(choices) <= MAX_CHOICES:
        raise question("choice_count_out_of_range", choice_count=len(choices), schema_limit=MAX_CHOICES)
    normalized, seen = [], set()
    for index, choice in enumerate(choices):
        choice = {"value": choice} if isinstance(choice, str) else choice
        if type(choice) is not dict:
            raise choice_refused("choice_not_text_or_object", index)
        unknown = set(choice) - set(CHOICE_PROPERTIES)
        if unknown:
            raise choice_refused(
                "choice_property_unknown", index,
                allowed_properties=list(CHOICE_PROPERTIES), extra_property_count=len(unknown),
            )
        value = choice.get("value")
        value = value.strip() if isinstance(value, str) else value
        label = choice.get("label", value)
        description = choice.get("description", "")
        if not isinstance(value, str) or not value.strip() or len(value) > MAX_CHOICE_VALUE_LENGTH:
            raise choice_refused("choice_value_invalid", index, schema_limit=MAX_CHOICE_VALUE_LENGTH)
        if not isinstance(label, str) or not label.strip() or len(label) > MAX_CHOICE_LABEL_LENGTH:
            raise choice_refused("choice_label_invalid", index, schema_limit=MAX_CHOICE_LABEL_LENGTH)
        if not isinstance(description, str) or len(description) > MAX_CHOICE_DESCRIPTION_LENGTH:
            raise choice_refused("choice_description_invalid", index, schema_limit=MAX_CHOICE_DESCRIPTION_LENGTH)
        if value in seen:
            raise choice_refused("choice_value_duplicate", index)
        if closed and value not in value_rules["enum"]:
            raise choice_refused("choice_value_not_in_enum", index)
        seen.add(value)
        normalized.append({"value": value, "label": label, "description": description})
    if closed and set(value_rules["enum"]) != seen:
        raise ChoiceHintError(
            "Closed question hints must preserve every offered value.", "closed_choices_not_all_offered",
            choice_count=len(seen), enum_value_count=len(set(value_rules["enum"])),
        )
    return {"input": "choices", "choices": normalized, "allow_custom": allow_custom}


def choice_answer_errors(elicitation, content):
    errors = []
    for name, hint in ((elicitation.get("ui_hints") or {}).get("fields") or {}).items():
        if hint.get("input") != "choices" or name not in content:
            continue
        allowed = {choice["value"] for choice in hint["choices"]}
        values = content[name] if isinstance(content[name], list) else [content[name]]
        if any(not isinstance(value, str) or len(value) > MAX_CUSTOM_ANSWER_LENGTH for value in values):
            errors.append(f"'{name}' has an invalid or overly long answer.")
        elif not hint["allow_custom"] and any(value not in allowed for value in values):
            errors.append(f"'{name}' is not one of the offered choices.")
    return errors
