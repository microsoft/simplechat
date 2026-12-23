# golden_records.py
"""Log records as a golden fixture stores them, and the check that no fixture pins a source line.

A golden compares what the code did. A source position in a log record says where it did it: the
file and the function are part of that, the line is not, because it moves whenever anything above
it in the file is edited. The line stays in telemetry; it is left out only of what a golden
records. Everything else in a record is stored as it was logged.

A test that records log entries for a golden passes each one through ``golden_log_record``, both
when it writes the fixture and when it compares with it, so the comparison itself stays exact.
"""

import os
import re
from pathlib import Path

from test_support.orchestration_research import _definitions

REPO_ROOT = Path(__file__).resolve().parents[2]
APPLICATION = REPO_ROOT / "application"
FIXTURE_ROOTS = (REPO_ROOT / "functional_tests", REPO_ROOT / "ui_tests")
SKIPPED_FOLDERS = frozenset({"node_modules", "__pycache__"})

# The format's own writer and reader. They are loaded from the source file because another test in
# the process may have put a stand-in ``functions_appinsights`` in ``sys.modules``.
_ERROR_SITE = _definitions("functions_appinsights.py", names={
    "ERROR_SITE_FRAME_RE", "ERROR_SITE_SEPARATOR", "error_site_frames",
})
ERROR_SITE_SEPARATOR = _ERROR_SITE["ERROR_SITE_SEPARATOR"]
error_site_frames = _ERROR_SITE["error_site_frames"]

_PROJECTED_FRAME = re.compile(r"[^:\s]+\.py:[^:\s]+")
# ``file:line``, ``file:function:line``, or Python's own ``File "...", line N``.
_SOURCE_LINE = re.compile(r'(?P<file>[\w.\-]+\.\w+)(?:", line |:(?:[^:\s"]+:)?)[0-9]+')


def _project_error_site(value):
    return ERROR_SITE_SEPARATOR.join(f"{file}:{function}" for file, function, _line in error_site_frames(value))


def _is_projected_error_site(value):
    return isinstance(value, str) and all(
        _PROJECTED_FRAME.fullmatch(frame) and not frame.rsplit(":", 1)[1].isdigit()
        for frame in value.split(ERROR_SITE_SEPARATOR)
    )


# Every log field that holds a source position: what a golden stores of it, and the check that a
# stored value has that form.
SOURCE_POSITION_FIELDS = {
    "error_site": (_project_error_site, _is_projected_error_site),
}


def golden_log_record(message, level, extra):
    """One log entry as a golden stores it.

    A listed field whose value is not in its stated format raises ``ValueError``.
    """
    return {
        "message": str(message),
        "level": level,
        "extra": {
            key: SOURCE_POSITION_FIELDS[key][0](value) if key in SOURCE_POSITION_FIELDS else value
            for key, value in (extra or {}).items()
        },
    }


def _files(root):
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if name not in SKIPPED_FOLDERS]
        for name in names:
            yield Path(folder) / name


def application_file_names():
    """The names of the application's source files, whose lines move as they are edited."""
    return frozenset(path.name for path in _files(APPLICATION))


def json_fixtures():
    """Every JSON data file of the functional and UI tests."""
    return sorted(path for root in FIXTURE_ROOTS for path in _files(root) if path.suffix == ".json")


def source_lines_held(value, file_names, path="$"):
    """``(path, text)`` for each place in parsed JSON that pins a line of an application file."""
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            where = f"{path}.{key}"
            if _holds_source_line(key, file_names):
                found.append((path, key))
            if key in SOURCE_POSITION_FIELDS and not SOURCE_POSITION_FIELDS[key][1](item):
                found.append((where, str(item)))
            else:
                found.extend(source_lines_held(item, file_names, where))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(source_lines_held(item, file_names, f"{path}[{index}]"))
    elif isinstance(value, str) and _holds_source_line(value, file_names):
        found.append((path, value))
    return found


def _holds_source_line(text, file_names):
    return any(match.group("file") in file_names for match in _SOURCE_LINE.finditer(text))
