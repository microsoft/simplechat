# check_turn_ends.py
"""List the stream frames that can end a chat turn without naming a saved message.

Version: 1.0.220
Implemented in: 1.0.220

The rule (from 1.0.220): every terminal stream frame of a turn names the saved message
that ends it. A turn whose work failed ends with a saved reply that says so
(functions_chat_turn_end.end_turn_with_failure_reply), as an orchestration run does. In
run 24, NASA-02 turn 3 ended with an error frame and nothing saved after its form.

A frame is a dict display in application/single_app that a function yields (directly,
through serialize_sse or json.dumps, or in an f-string), passes to serialize_sse, assigns to
a name it yields or serializes, or that has "done": True. It is terminal when it has a
"done" or an "error" key. It names a saved message when it has a
"message_id" key whose value is not None (a conditional with a None branch does not).
Frames made by a function call (build_run_done_event, turn_end_frame, the blocked-reply
builders) are not dict displays here: those builders take the saved message.

Many exits did not follow the rule when it was written. They are listed in
functional_tests/turn_end_without_reply.json with the kind of end each is:

- failure: the person's message is saved and the turn's work failed (the follow-up).
- save_failed: the turn's reply could not be saved, so there is no message to name (the
  one stated exception; the frame says message_saved: False and why).
- person_cancel: the person stopped the turn; no reply is saved for that by design.
- wait: the turn is not over; it waits on the person (an answer, a sign-in, a plan review,
  the retry that delivers a saved reply) or on another submission.
- refusal: a request refused before anything of the turn was saved.
- not_a_turn: a replay or relay of another stream's frames, or a repeat of an ended request.

functional_tests/test_run24_turn_always_replies.py fails when a frame is not listed (a
new exit must save and name its message) or a listed one is gone (remove its entry). With
--base, this script fails when the list gained an entry compared with a git revision: the
list may only shrink.

Usage (from the repository root):

    python scripts/check_turn_ends.py              # print the current exits as JSON
    python scripts/check_turn_ends.py --base origin/Development
"""

import argparse
import ast
from collections import Counter
import json
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "application" / "single_app"
INVENTORY_PATH = "functional_tests/turn_end_without_reply.json"
KINDS = ("failure", "save_failed", "person_cancel", "wait", "refusal", "not_a_turn")
FRAME_WRAPPERS = {"serialize_sse", "dumps", "make_json_serializable"}
# The calls a turn's stream sends a frame through: a generator's yield, serialize_sse, the
# planning and run streams' emit, and the chat stream bridge's publish_background_event.
STREAM_SINKS = {"serialize_sse", "emit", "publish_background_event"}
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _called_name(node):
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name):
            return node.func.id
        if isinstance(node.func, ast.Attribute):
            return node.func.attr
    return None


def _frame_dicts(node):
    """The dict displays a frame value is made of."""
    if isinstance(node, ast.Dict):
        yield node
    elif isinstance(node, ast.Call) and _called_name(node) in FRAME_WRAPPERS and node.args:
        yield from _frame_dicts(node.args[0])
    elif isinstance(node, ast.JoinedStr):
        for value in node.values:
            if isinstance(value, ast.FormattedValue):
                yield from _frame_dicts(value.value)


def _frame_parts(node):
    """``(dicts, names, calls)`` a frame value is made of: displays, variables, builder calls."""
    dicts, names, calls = [], [], []

    def walk(value):
        if isinstance(value, ast.Dict):
            dicts.append(value)
        elif isinstance(value, ast.Name):
            names.append(value.id)
        elif isinstance(value, ast.Call) and _called_name(value) in FRAME_WRAPPERS and value.args:
            walk(value.args[0])
        elif isinstance(value, ast.Call) and _called_name(value):
            calls.append(value)
        elif isinstance(value, ast.JoinedStr):
            for part in value.values:
                if isinstance(part, ast.FormattedValue):
                    walk(part.value)

    walk(node)
    return dicts, names, calls


def _keys(frame):
    keys = []
    for key in frame.keys:
        if key is None:
            keys.append("**")
        elif isinstance(key, ast.Constant) and isinstance(key.value, str):
            keys.append(key.value)
        else:
            keys.append("?")
    return keys


def _is_none(node):
    return isinstance(node, ast.Constant) and node.value is None


def _names_message(value):
    if _is_none(value):
        return False
    if isinstance(value, ast.IfExp) and (_is_none(value.body) or _is_none(value.orelse)):
        return False
    return True


def names_saved_message(frame):
    for key, value in zip(frame.keys, frame.values):
        if isinstance(key, ast.Constant) and key.value == "message_id":
            return _names_message(value)
    return False


def is_terminal(frame):
    return bool({"done", "error"} & set(_keys(frame)))


def _own_nodes(function):
    """The nodes of ``function`` without those of the functions and classes inside it."""
    pending = list(ast.iter_child_nodes(function))
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, FUNCTIONS + (ast.ClassDef, ast.Lambda)):
            pending.extend(ast.iter_child_nodes(node))


def _done_is_true(frame):
    for key, value in zip(frame.keys, frame.values):
        if isinstance(key, ast.Constant) and key.value == "done":
            return isinstance(value, ast.Constant) and value.value is True
    return False


def _sink_values(function):
    """The values ``function`` sends to a stream: yielded, or passed to a stream sink."""
    for node in _own_nodes(function):
        if isinstance(node, ast.Yield) and node.value is not None:
            yield node.value
        elif isinstance(node, ast.Call) and _called_name(node) in STREAM_SINKS and node.args:
            yield node.args[0]


def _returned_values(function):
    for node in _own_nodes(function):
        if isinstance(node, ast.Return) and node.value is not None:
            yield node.value


def _functions(tree, path):
    """``(qualified name, node)`` of every function in a module."""
    found = []

    def visit(node, scope):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, FUNCTIONS + (ast.ClassDef,)):
                name = scope + [child.name]
                if isinstance(child, FUNCTIONS):
                    found.append((f"{path}::{'.'.join(name)}", child))
                visit(child, name)
            else:
                visit(child, scope)

    visit(tree, [])
    return found


def _returned_parts(function):
    """``(dicts, calls)`` ``function`` returns, directly or through a name it assigns."""
    assigned = {}
    for node in _own_nodes(function):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assigned.setdefault(target.id, []).append(node.value)
    dicts, calls = [], []
    for value in _returned_values(function):
        found, names, called = _frame_parts(value)
        dicts.extend(found)
        calls.extend(called)
        for name in names:
            for assigned_value in assigned.get(name, []):
                more, _names, more_calls = _frame_parts(assigned_value)
                dicts.extend(more)
                calls.extend(more_calls)
    return dicts, calls


def _takes_message_id(function):
    arguments = function.args
    return "message_id" in [argument.arg for argument in arguments.posonlyargs + arguments.args + arguments.kwonlyargs]


def scan(app_dir=APP_DIR):
    """``{exit: count}`` for every terminal frame that names no saved message.

    A frame is sent to a stream when a function yields it (directly, through
    serialize_sse or json.dumps, or in an f-string), passes it to a stream sink, or puts
    a builder's frame in a list. A frame is a dict display (also one assigned to a name
    that is sent, or with ``"done": True`` anywhere), or a call to a frame builder: a
    function that returns a terminal dict display. A builder call is an exit of its caller
    unless the builder takes ``message_id`` and the call passes one.
    """
    functions = []
    for path in sorted(Path(app_dir).rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        functions.extend(_functions(tree, path.relative_to(Path(app_dir)).as_posix()))
    # A frame builder returns a terminal dict display, or the frame of another builder.
    returned = [(function, _returned_parts(function)) for _qualified, function in functions]
    terminal_builders = {}
    changed = True
    while changed:
        changed = False
        for function, (dicts, calls) in returned:
            if function in terminal_builders.get(function.name, []):
                continue
            if any(is_terminal(frame) for frame in dicts) or any(
                _called_name(call) in terminal_builders for call in calls
            ):
                terminal_builders.setdefault(function.name, []).append(function)
                changed = True
    # A name several functions share is a builder only when all of them are.
    names = Counter(function.name for _qualified, function in functions)
    terminal_builders = {
        name: nodes for name, nodes in terminal_builders.items() if len(nodes) == names[name]
    }
    builder_nodes = {id(node) for nodes in terminal_builders.values() for node in nodes}
    builder_returns = {id(function): parts for function, parts in returned}

    found, seen = Counter(), set()

    def record(owner, frame):
        if id(frame) in seen:
            return
        seen.add(id(frame))
        if is_terminal(frame) and not names_saved_message(frame):
            found[f"{owner}::{','.join(sorted(set(_keys(frame))))}"] += 1

    def call_names_message(builder, call):
        """Whether every terminal frame ``builder`` returns names a saved message for ``call``."""
        arguments = builder.args.posonlyargs + builder.args.args
        positions = {argument.arg: index for index, argument in enumerate(arguments)}
        dicts, calls = builder_returns[id(builder)]
        if any(_called_name(inner) in terminal_builders for inner in calls):
            return False
        for frame in dicts:
            if not is_terminal(frame):
                continue
            value = next((value for key, value in zip(frame.keys, frame.values)
                          if isinstance(key, ast.Constant) and key.value == "message_id"), None)
            if value is None or not _names_message(value):
                return False
            if isinstance(value, ast.Name) and value.id in positions | {
                argument.arg: None for argument in builder.args.kwonlyargs
            }:
                # The builder names what its caller passes: the call must pass a message id.
                passed = [keyword.value for keyword in call.keywords if keyword.arg == value.id]
                index = positions.get(value.id)
                if not passed and index is not None and index < len(call.args):
                    passed = [call.args[index]]
                if not (passed and _names_message(passed[0])):
                    return False
        return True

    def record_call(owner, call):
        builder = _called_name(call)
        if builder not in terminal_builders or id(call) in seen:
            return
        seen.add(id(call))
        if all(call_names_message(node, call) for node in terminal_builders[builder]):
            return
        found[f"{owner}::{builder}()"] += 1

    # A builder's returned frames are counted where it is called, not where it makes them.
    for nodes in terminal_builders.values():
        for node in nodes:
            seen.update(id(frame) for frame in builder_returns[id(node)][0])
    updates = set()
    for _qualified, function in functions:
        for node in _own_nodes(function):
            # A dict merged into another (result.update({...})) is part of a frame, not one.
            if isinstance(node, ast.Call) and _called_name(node) == "update":
                updates.update(id(argument) for argument in node.args)

    for qualified, function in functions:
        sent_names = set()
        values = list(_sink_values(function))
        for node in _own_nodes(function):
            # A list of frames a stream sends later (the run's final frames).
            if isinstance(node, ast.List):
                values.extend(element for element in node.elts if isinstance(element, ast.Call)
                              and _called_name(element) in terminal_builders)
        for value in values:
            dicts, names, calls = _frame_parts(value)
            for frame in dicts:
                record(qualified, frame)
            sent_names.update(names)
            for call in calls:
                record_call(qualified, call)
        for node in _own_nodes(function):
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id in sent_names for target in node.targets
            ):
                dicts, _names, calls = _frame_parts(node.value)
                for frame in dicts:
                    record(qualified, frame)
                for call in calls:
                    record_call(qualified, call)
            elif isinstance(node, ast.Dict) and _done_is_true(node) and id(node) not in updates:
                # A builder's own frame is counted where it is called.
                record(qualified, node)
    return dict(found)


def inventory_counts(text):
    """``{exit: count}`` from the inventory file's text (empty text: no entries)."""
    if not text.strip():
        return {}
    return {entry["exit"]: entry["count"] for entry in json.loads(text)["exits"]}


def text_at(revision):
    result = subprocess.run(
        ["git", "show", f"{revision}:{INVENTORY_PATH}"], cwd=REPO_ROOT,
        capture_output=True, text=True, encoding="utf-8",
    )
    if result.returncode != 0:
        if "does not exist" in result.stderr or "exists on disk, but not in" in result.stderr:
            return ""
        raise SystemExit(f"git show {revision}:{INVENTORY_PATH} failed: {result.stderr.strip()}")
    return result.stdout


def grown(base, current):
    """Entries the current inventory has more of than the base, as ``(exit, base, current)``.

    A base revision without the file has no baseline yet: nothing is reported, so the
    change that adds the file can land.
    """
    if base is None:
        return []
    return sorted(
        (exit_id, base.get(exit_id, 0), count) for exit_id, count in current.items()
        if count > base.get(exit_id, 0)
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--base", help="git revision whose inventory the current one may not exceed")
    arguments = parser.parse_args(argv)
    if not arguments.base:
        print(json.dumps(scan(), indent=2, sort_keys=True))
        return 0
    current_path = REPO_ROOT / INVENTORY_PATH
    current = inventory_counts(current_path.read_text(encoding="utf-8") if current_path.is_file() else "")
    base_text = text_at(arguments.base)
    added = grown(inventory_counts(base_text) if base_text else None, current)
    if added:
        print(f"{INVENTORY_PATH} gained entries. It may only shrink: a new way for a turn to end "
              "must save its reply and name it (functions_chat_turn_end).")
        for exit_id, before, after in added:
            print(f"  + {exit_id} ({before} -> {after})")
        return 1
    print(f"{INVENTORY_PATH}: no new entries compared with {arguments.base}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
