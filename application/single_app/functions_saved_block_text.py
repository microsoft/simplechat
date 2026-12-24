# functions_saved_block_text.py
"""A saved chart's, diagram's or image's title, and the text search finds it by.

Everything here comes from blocks a model or a person wrote, so it is treated as text only.
"""

from functions_chart_export import _normalize_export_chart_spec, _parse_chart_payload


SUMMARY_LIMIT = 12_000
MAX_SERIES = 40
MAX_LABELS = 60
IMAGE_TITLE_LIMIT = 80


def _one_line(value, limit=160):
    return " ".join(str(value or "").split())[:limit]


def read_chart(source):
    """The chart as the export reads it, or None when it doesn't parse."""
    payload = _parse_chart_payload(source)
    return _normalize_export_chart_spec(payload) if payload else None


def _diagram_title(source):
    """The text of a diagram's own ``title`` line, or nothing."""
    for line in source.splitlines():
        words = line.split(None, 1)
        if len(words) == 2 and words[0].lower() in ("title", "title:"):
            return _one_line(words[1].strip(" \"'"))
    return ""


def saved_block_title(block_kind, source, conversation_title=""):
    """The block's own title, or where it came from."""
    if block_kind == "simplechart":
        own, noun = _one_line((read_chart(source) or {}).get("title")), "Chart"
    else:
        own, noun = _diagram_title(source), "Diagram"
    if own:
        return own
    where = _one_line(conversation_title, 100)
    return f"{noun} from {where}" if where and where.lower() != "new conversation" else noun


def saved_image_title(message, prompt):
    """The title an image was proposed with, or the start of the prompt it was made from."""
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    proposal = metadata.get("image_proposal") if isinstance(metadata.get("image_proposal"), dict) else {}
    title = _one_line(proposal.get("title"), IMAGE_TITLE_LIMIT)
    if title:
        return title
    prompt = _one_line(prompt, 2000)
    if len(prompt) <= IMAGE_TITLE_LIMIT:
        return prompt or "Image"
    return prompt[:IMAGE_TITLE_LIMIT - 1].rstrip() + "\u2026"


def _number(value):
    value = value.get("y") if isinstance(value, dict) else value
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _plain(number):
    return f"{number:.6g}" if abs(number) < 1e15 else f"{number:.3e}"


def _series_line(dataset, position):
    values = [number for number in map(_number, dataset.get("data") or []) if number is not None]
    name = _one_line(dataset.get("label"), 80) or f"Series {position}"
    if not values:
        return f"- {name}: no numbers"
    return (
        f"- {name}: {len(values)} values, minimum {_plain(min(values))}, maximum {_plain(max(values))}, "
        f"total {_plain(sum(values))}"
    )


def chart_summary(title, source):
    """What a chart shows, without its rows: its axes, its series and their ranges."""
    chart = read_chart(source)
    lines = [f"Chart: {title}"]
    if chart is None:
        return "\n".join([*lines, _one_line(source, 2000)])[:SUMMARY_LIMIT]
    lines.append(f"Type: {chart['kind'].replace('_', ' ')}")
    for name, text in (
        ("Subtitle", chart["subtitle"]), ("Description", chart["description"]), ("Summary", chart["summary"]),
        ("Horizontal axis", chart["options"]["xAxisLabel"]), ("Vertical axis", chart["options"]["yAxisLabel"]),
    ):
        if text:
            lines.append(f"{name}: {_one_line(text, 400)}")
    labels = [label for label in chart["data"]["labels"] if label]
    if labels:
        shown = ", ".join(_one_line(label, 80) for label in labels[:MAX_LABELS])
        more = f", and {len(labels) - MAX_LABELS} more" if len(labels) > MAX_LABELS else ""
        lines.append(f"Categories ({len(labels)}): {shown}{more}")
    datasets = chart["data"]["datasets"]
    lines.append(f"Series ({len(datasets)}):")
    lines.extend(_series_line(dataset, position) for position, dataset in enumerate(datasets[:MAX_SERIES], start=1))
    if len(datasets) > MAX_SERIES:
        lines.append(f"{len(datasets) - MAX_SERIES} more series.")
    return "\n".join(lines)[:SUMMARY_LIMIT]


def diagram_summary(title, source):
    """The diagram's own text, which holds its labels."""
    heading = f"Diagram: {title}\n"
    room = SUMMARY_LIMIT - len(heading) - 60
    if len(source) <= room:
        return heading + source
    return f"{heading}{source[:room]}\n{len(source) - room} more characters in the diagram."


def image_summary(title, revision):
    """What an image was asked for, and what the image model saw in it when that is turned on."""
    lines = [f"Image: {title}"]
    for name, text in (
        ("Prompt", revision.get("prompt")), ("Description", revision.get("description")),
        ("Text in the image", revision.get("visible_text")),
    ):
        if text:
            lines.append(f"{name}: {_one_line(text, 5000)}")
    return "\n".join(lines)[:SUMMARY_LIMIT]


def block_summary(block_kind, title, source):
    return (chart_summary if block_kind == "simplechart" else diagram_summary)(title, source)
