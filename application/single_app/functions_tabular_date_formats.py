# functions_tabular_date_formats.py
"""Dates written in a declared format, read through a closed set of format elements.

A calculation reads ISO 8601 dates. A dataset of a calculation may instead declare a column's
date format, built from the elements and separators below and nothing else. The engine reads
the column's cells under that format before any step, so every place a program reads a date
reads that column the same way. A cell the format does not read is a finding, never a guess.

The preparation reports, for each column, which formats of a closed list read every filled
cell, as it reports the decimal mark. It never chooses one: two formats that both read every
cell (01/02/2026) are both reported, and the program declares which one the table uses.
"""

from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
import re


DATE_FORMAT_MAX_LENGTH = 64
# Each element: the part of a date it writes, the pattern of its text, and whether that text
# always has the same width. Two-digit years, fractions of a second and time zones are not
# elements: ISO 8601 text, which needs no format, writes the last two.
DATE_FORMAT_ELEMENTS = {
    "YYYY": ("year", r"\d{4}", True),
    "MMMM": ("month", r"[A-Za-z]{3,9}", False),
    "MMM": ("month", r"[A-Za-z]{3}", True),
    "MM": ("month", r"\d{2}", True),
    "M": ("month", r"\d{1,2}", False),
    "DD": ("day", r"\d{2}", True),
    "D": ("day", r"\d{1,2}", False),
    "HH": ("hour", r"\d{2}", True),
    "H": ("hour", r"\d{1,2}", False),
    "hh": ("hour", r"\d{2}", True),
    "h": ("hour", r"\d{1,2}", False),
    "mm": ("minute", r"\d{2}", True),
    "ss": ("second", r"\d{2}", True),
    "A": ("meridiem", r"[AaPp][Mm]", True),
}
DATE_FORMAT_SEPARATORS = ("-", "/", ".", ",", ":", " ", "T")
# Longest first, so MMMM is never read as MM twice.
_ELEMENTS_LONGEST_FIRST = tuple(sorted(DATE_FORMAT_ELEMENTS, key=len, reverse=True))
_TWELVE_HOUR = frozenset({"hh", "h"})
_LETTERS = frozenset({"MMMM", "MMM", "A"})
MONTH_ABBREVIATIONS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTH_NAMES = (
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december",
)
# What a finding says a format is built from. Fixed, so a test can pin it to the grammar.
DATE_FORMAT_GRAMMAR = (
    "YYYY (year), MM or M (month number), MMM or MMMM (English month name), DD or D (day), "
    "and for a time HH or H (24-hour) or hh or h with A (12-hour, AM or PM), mm (minutes) "
    "and ss (seconds), with - / . , : space or T between them"
)


class DateFormatError(ValueError):
    """A declared format the grammar does not allow. ``rule`` is a closed token."""

    def __init__(self, rule, message):
        self.rule = rule
        super().__init__(message)


@dataclass(frozen=True)
class CompiledDateFormat:
    text: str
    pattern: object
    # The element each group of the pattern reads, in order.
    elements: tuple
    has_time: bool


def _tokens(text):
    position, tokens = 0, []
    while position < len(text):
        element = next((name for name in _ELEMENTS_LONGEST_FIRST if text.startswith(name, position)), None)
        if element is not None:
            tokens.append(("element", element))
            position += len(element)
        elif text[position] in DATE_FORMAT_SEPARATORS:
            tokens.append(("separator", text[position]))
            position += 1
        else:
            raise DateFormatError(
                "unknown_character", "A date format holds only its elements and separators.",
            )
    return tokens


@lru_cache(maxsize=512)
def compile_date_format(text):
    """The compiled format, or DateFormatError naming the rule it breaks."""
    if not isinstance(text, str) or not text or len(text) > DATE_FORMAT_MAX_LENGTH:
        raise DateFormatError("format_length", "A date format is 1 to 64 characters.")
    tokens = _tokens(text)
    elements = [name for kind, name in tokens if kind == "element"]
    parts = [DATE_FORMAT_ELEMENTS[name][0] for name in elements]
    for part in set(parts):
        if parts.count(part) > 1:
            raise DateFormatError("element_repeated", "A date format writes each part of a date once.")
    if not {"year", "month", "day"} <= set(parts):
        raise DateFormatError(
            "date_part_missing", "A date format writes a year (YYYY), a month and a day.",
        )
    time_parts = [part for part in parts if part in ("hour", "minute", "second", "meridiem")]
    if time_parts and not {"hour", "minute"} <= set(time_parts):
        raise DateFormatError("time_incomplete", "A time in a date format writes an hour and minutes.")
    order = [part for part in parts if part in ("hour", "minute", "second")]
    if order != [part for part in ("hour", "minute", "second") if part in order]:
        raise DateFormatError("time_out_of_order", "A time is written hours, then minutes, then seconds.")
    twelve_hour = any(name in _TWELVE_HOUR for name in elements)
    if twelve_hour != ("meridiem" in parts):
        raise DateFormatError(
            "meridiem_mismatch", "hh or h is written with A, and A with hh or h; HH and H take no A.",
        )
    for (first_kind, first), (second_kind, second) in zip(tokens, tokens[1:]):
        # Two elements with nothing between them must each have a fixed width, or where one
        # ends and the next begins could be read two ways.
        if first_kind == second_kind == "element" and (first in _LETTERS) == (second in _LETTERS) and not (
            DATE_FORMAT_ELEMENTS[first][2] and DATE_FORMAT_ELEMENTS[second][2]
        ):
            raise DateFormatError(
                "elements_adjacent",
                "Two elements written without a separator between them must both have a fixed width.",
            )
    pattern = "".join(
        f"({DATE_FORMAT_ELEMENTS[name][1]})" if kind == "element" else re.escape(name)
        for kind, name in tokens
    )
    return CompiledDateFormat(text, re.compile(pattern), tuple(elements), bool(time_parts))


def _moment(match, elements, *, either_name=False):
    """The date or datetime a matched cell writes, or None when the values make no date.

    ``either_name`` is for the preparation's candidates only: a month name there may be an
    abbreviation or a full name, and the reported format says which every cell used.
    """
    values = {}
    for element, written in zip(elements, match.groups()):
        part = DATE_FORMAT_ELEMENTS[element][0]
        if part == "month" and element in ("MMM", "MMMM"):
            lowered = written.lower()
            if element == "MMM" or (either_name and lowered in MONTH_ABBREVIATIONS):
                names = MONTH_ABBREVIATIONS
            else:
                names = MONTH_NAMES
            if lowered not in names:
                return None
            values["month"] = names.index(lowered) + 1
        elif part == "meridiem":
            values["meridiem"] = written.lower()
        else:
            values[part] = int(written)
        if part == "hour":
            values["twelve_hour"] = element in _TWELVE_HOUR
    hour = values.get("hour", 0)
    if values.get("twelve_hour"):
        if not 1 <= hour <= 12:
            return None
        hour = (0 if hour == 12 else hour) + (12 if values.get("meridiem") == "pm" else 0)
    try:
        if "hour" not in values:
            return date(values["year"], values["month"], values["day"])
        return datetime(
            values["year"], values["month"], values["day"], hour, values["minute"], values.get("second", 0),
        )
    except ValueError:
        return None


def _cell_text(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def read_date_with_format(value, compiled):
    """The date or datetime a cell writes under a compiled format, or None when it does not.

    A cell that already holds a date is read as that date. Text is read whole, after the
    spaces around it, and only as the format writes it.
    """
    if isinstance(value, (date, datetime)):
        return value
    text = _cell_text(value)
    if not text:
        return None
    match = compiled.pattern.fullmatch(text)
    return _moment(match, compiled.elements) if match else None


def iso_date_text(moment, has_time):
    """ISO 8601 text for what a declared format read: the day, or the day and its time."""
    if isinstance(moment, datetime):
        return moment.isoformat(timespec="seconds") if has_time else moment.date().isoformat()
    return datetime(moment.year, moment.month, moment.day).isoformat(timespec="seconds") if has_time else (
        moment.isoformat()
    )


# The formats the preparation tries, a closed list. Each is written with the widest elements
# (M, D, H, h, MMMM) and is reported with the narrowest that read every cell: MM where every
# month has two digits, MMM where every month name is an abbreviation.
_NUMERIC_DATES = (
    *(f"YYYY{mark}M{mark}D" for mark in "-/."),
    *(f"M{mark}D{mark}YYYY" for mark in "-/."),
    *(f"D{mark}M{mark}YYYY" for mark in "-/."),
    "YYYYMMDD", "MMDDYYYY", "DDMMYYYY",
)
_NAMED_DATES = (
    "D MMMM YYYY", "D-MMMM-YYYY", "D/MMMM/YYYY", "DMMMMYYYY", "MMMM D, YYYY", "MMMM D YYYY",
)
_TIMES = ("", " H:mm", " H:mm:ss", " h:mm A", " h:mm:ss A")
CANDIDATE_DATE_FORMATS = tuple(
    f"{written}{time_written}" for written in _NUMERIC_DATES + _NAMED_DATES for time_written in _TIMES
)
_NARROWER = {"M": "MM", "D": "DD", "H": "HH", "h": "hh"}
MAX_REPORTED_DATE_FORMATS = 8


class DateFormatCandidates:
    """The candidate formats that read every filled cell given so far.

    ``add`` takes one cell; an empty cell reads under every format. Once no candidate is
    left, a cell costs one comparison.
    """

    def __init__(self):
        self.filled = 0
        self._alive = {
            text: {"compiled": compile_date_format(text), "short": set(), "abbreviated": True, "named": True}
            for text in CANDIDATE_DATE_FORMATS
        }

    @property
    def exhausted(self):
        return not self._alive

    def add(self, value):
        if not self._alive or value is None:
            return
        if isinstance(value, (date, datetime)):
            self.filled += 1
            return
        text = _cell_text(value)
        if text is None:
            # A number with a fraction, a boolean: no text format writes it.
            self.filled += 1
            self._alive.clear()
            return
        if not text:
            return
        self.filled += 1
        if len(text) > 40 or not any(character.isdigit() for character in text):
            self._alive.clear()
            return
        for written, state in list(self._alive.items()):
            compiled = state["compiled"]
            match = compiled.pattern.fullmatch(text)
            if match is None or _moment(match, compiled.elements, either_name=True) is None:
                del self._alive[written]
                continue
            for element, found in zip(compiled.elements, match.groups()):
                if element in _NARROWER and len(found) == 1:
                    state["short"].add(element)
                elif element == "MMMM":
                    lowered = found.lower()
                    state["abbreviated"] = state["abbreviated"] and lowered in MONTH_ABBREVIATIONS
                    state["named"] = state["named"] and lowered in MONTH_NAMES
            if not (state["abbreviated"] or state["named"]):
                del self._alive[written]

    def formats(self):
        """The narrowest form of each candidate that read every filled cell, in list order."""
        if not self.filled:
            return []
        reported = []
        for state in self._alive.values():
            written = []
            for kind, name in _tokens(state["compiled"].text):
                if kind == "element" and name in _NARROWER and name not in state["short"]:
                    name = _NARROWER[name]
                elif kind == "element" and name == "MMMM" and state["abbreviated"]:
                    name = "MMM"
                written.append(name)
            text = "".join(written)
            if text not in reported:
                reported.append(text)
        return reported[:MAX_REPORTED_DATE_FORMATS]


def date_formats_reading_every_cell(values):
    """The candidate formats that read every filled cell of ``values``, narrowest first."""
    candidates = DateFormatCandidates()
    for value in values:
        candidates.add(value)
        if candidates.exhausted:
            return []
    return candidates.formats()
