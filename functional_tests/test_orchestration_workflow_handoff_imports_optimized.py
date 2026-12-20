#!/usr/bin/env python3
# test_orchestration_workflow_handoff_imports_optimized.py
"""
Functional test for cold imports of the chat workflow hand-off modules under ``python -O``.
Version: 1.0.XXX
Implemented in: 0.261.250; split into this file in 1.0.XXX

This test ensures that the workflow hand-off step module, the one-time workflow builder and the
hand-off decisions module load in a fresh optimized interpreter in every order the application
uses, and that each order resolves every import made inside a function of a hand-off module, with
only Cosmos DB doubled and every network socket blocked. The orders and the probe are shared with
test_orchestration_workflow_handoff_imports.py, which runs them in a normal interpreter. They were
one file until 1.0.XXX; thirty cold interpreters in one file came close to the suite's per-file
limit and passed it in a full run.

Checks use explicit raises, so they hold under ``python -O``.
"""

import sys

import pytest

from test_support.handoff_import_probe import IMPORT_ORDERS, order_id, run_probe


@pytest.mark.parametrize("order", IMPORT_ORDERS, ids=order_id)
def test_the_hand_off_modules_load_optimized_in_every_application_import_order(order):
    run_probe(order, optimized=True)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
