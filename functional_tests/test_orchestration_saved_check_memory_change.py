#!/usr/bin/env python3
# test_orchestration_saved_check_memory_change.py
"""
Functional test for a saved answer check that goes on after a memory was saved.
Version: 1.0.423
Implemented in: 1.0.423

The check of an answer is saved with a digest of what it checks, so that a check is only gone on
from for the same answer. This test ensures that:
1. The text of saved memories is given to the check and is no part of that digest, while a change to
   anything else it checks still is. A run saved before 1.0.423 keeps the digest it was saved with.
2. The delivery of a held answer finishes on its first attempt after a memory was added, changed or
   removed. A clicked "Retry check" is tested in ``test_orchestration_waiting_run_holdings.py``.
3. Every module that reads a run's memories is known, so a new use is looked at here.

The task runtime, leases, checkpoints and the answer check are real. Storage transport, model calls,
the decision to gather again and what is remembered are doubled.
"""

import ast
import importlib
import os
import sys
from pathlib import Path

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_attempt_follow_drivers import attempts, follow, run_task, workflow_harness  # noqa: E402,F401
from test_orchestration_follow_without_a_person import FIRST, GAP, gathers, held, refuse  # noqa: E402,F401
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_orchestration_waiting_run_holdings import NEW_MEMORY, OLD_MEMORY  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

APP = Path(__file__).resolve().parents[1] / 'application' / 'single_app'
MEMORY = {'added': [OLD_MEMORY, NEW_MEMORY], 'changed': [NEW_MEMORY], 'removed': []}
MEMORY_CHANGES = pytest.mark.parametrize('change', list(MEMORY))
# Taken from 1.0.419 (42c51183e) for exactly the inputs of ``_check``. It must never change: a check
# saved by an earlier version is gone on from only when it has the digest that version wrote.
BEFORE_UPGRADE_CHECK = 'b19c72ff0c2acd570aa130c3a298be05961721456e708becc4d02a43640ccd58'


def test_version_includes_the_saved_check():
    assert_app_version_at_least('1.0.423')


def _check(completeness, *, memory=OLD_MEMORY, reading='A reading.', saved=None, read_when_used=()):
    """One check whose model cannot be asked, so what is saved of it is its start."""
    def unavailable(*args, **kwargs):
        raise ValueError('No model.')

    return completeness.check_and_correct(
        'The answer.', instruction={'instruction': 'Answer.'}, contract={'outputs': []},
        evidence={'read': {'value': reading},
                  **({'saved_memory': [{'role': 'system', 'content': memory}]} if memory else {})},
        policy=completeness.completeness_policy({}, 'chat_orchestration'), invoke=unavailable,
        validate=lambda value: [], saved_state=saved, read_when_used=read_when_used,
    )[1]


def test_which_check_this_is_leaves_out_what_is_read_when_used(harness):  # noqa: F811
    completeness = importlib.import_module('functions_task_completeness')
    names = ('saved_memory',)
    saved = _check(completeness, read_when_used=names)
    for memory in (OLD_MEMORY, NEW_MEMORY, None):
        assert _check(completeness, memory=memory, saved=saved, read_when_used=names)['identity'] == saved['identity']
    # What the answer was written from is still what the check is of.
    with pytest.raises(completeness.CompletenessError, match='completeness_checkpoint_mismatch'):
        _check(completeness, reading='Another reading.', saved=saved, read_when_used=names)


def test_a_check_saved_before_the_upgrade_keeps_its_digest(harness):  # noqa: F811
    completeness = importlib.import_module('functions_task_completeness')
    saved = _check(completeness)
    assert saved['identity'] == BEFORE_UPGRADE_CHECK
    assert _check(completeness, saved=saved)['identity'] == BEFORE_UPGRADE_CHECK
    with pytest.raises(completeness.CompletenessError, match='completeness_checkpoint_mismatch'):
        _check(completeness, memory=NEW_MEMORY, saved=saved)


@MEMORY_CHANGES
def test_a_held_answer_is_delivered_after_a_memory_change(held, follow, monkeypatch, change):  # noqa: F811
    """The answer is held to gather again, that attempt is refused, and a memory was saved meanwhile."""
    inputs = importlib.import_module('functions_orchestration_attempt_inputs')
    memories = [OLD_MEMORY]

    def remembered(real):
        def load_memory(*args, **kwargs):
            text = '\n'.join(memories)
            return {
                **real(*args, **kwargs), 'status': 'available' if text else 'empty', 'scope_type': 'user',
                'context_messages': [{'role': 'system', 'content': text}] if text else [],
            }
        return load_memory

    for module in (held.execution, inputs, held.bootstrap):
        if hasattr(module, 'load_orchestration_memory'):
            monkeypatch.setattr(module, 'load_orchestration_memory', remembered(module.load_orchestration_memory))
    asked = refuse(follow, monkeypatch, times=1)
    admit = follow._admit_attempt

    def after_the_memory_is_saved(*args):
        memories[:] = MEMORY[change]
        return admit(*args)

    monkeypatch.setattr(follow, '_admit_attempt', after_the_memory_is_saved)
    result = run_task(held)
    assert result['reply'].startswith(GAP)
    line = attempts(held, FIRST)
    # The refused attempt that would gather more, and one attempt that delivered the held answer.
    delivered = [item for item in line if item.get('hold_delivery')]
    assert len(asked) == 2 and len(delivered) == 1
    assert delivered[0]['status'] == 'completed', delivered[0].get('failure')
    # The plan and the answer: delivering it asks no model.
    assert len(held.model_calls) == 2


def test_only_known_code_reads_the_memories_of_a_run():
    """Every orchestration module that reads a running context's memories.

    None but ``functions_orchestration_checkpoints`` puts their text in something a run is compared
    by, and it does so for a run saved before 1.0.423 only. The fix document lists each.
    """
    readers = set()
    for path in [*APP.glob('functions_orchestration_*.py'), APP / 'functions_turn_follow_through.py']:
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if (
                isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
                and node.attr in ('memory_context', 'reload_memory_context')
            ) or (
                isinstance(node, ast.Call) and getattr(node.func, 'id', '') in ('getattr', '_ctx')
                and len(node.args) > 1 and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in ('memory_context', 'reload_memory_context')
            ):
                readers.add(path.name)
    assert readers == {
        # The answer and its check, the chart a gather step draws, the reply's citations and its
        # follow-up, and the comparison.
        'functions_orchestration_actions.py', 'functions_orchestration_checkpoints.py',
        'functions_orchestration_composition.py', 'functions_orchestration_execution.py',
    }


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
