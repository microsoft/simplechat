# functions_orchestration_confirmation.py
"""How long a read confirms a record for the checks that only read (from 1.0.163).

An Orchestrate attempt checks, before nearly every read of its checkpoints and results, that
its conversation is still the person's and that its run is still its own. Each check was a
read of the conversation and of the run, made again however recently the same check had
read them. In runs 20 and 21 those reads were two thirds of every Cosmos call the server made:
about 520 calls a second on one instance during a hand-over, and the hand-over, the reuse of
retained steps and the planner's context build waited behind them.

A check that only reads now accepts a confirmation made less than ``CONFIRMATION_SECONDS``
ago, by the same reader. A cancellation, a deletion, a lost access or another owner is seen
within that interval. A check before a write still reads now, and every write is still fenced
by its own conditional write, so nothing is written on a confirmation. A failed read is never
kept: the next check reads again.

From 1.0.165 a retained result's analysis guard follows the same rule
(``WorkflowResultStore._analysis_guard``): the checks made while an attempt opens a result
accept its confirmation, and every write path reads it now. A write to the guard in the same
process drops its confirmation (``forget``), so that process sees its own write at once.
"""

import threading
import time

# How long one read confirms a record for the checks that only read.
CONFIRMATION_SECONDS = 1.0


class Confirmation:
    """A reader whose result confirms its record for ``CONFIRMATION_SECONDS``.

    ``read`` is called with no arguments and returns the record, or raises when the record
    may not be read. The record returned is shared by every check in the interval: read it,
    never change it.
    """

    def __init__(self, read):
        if not callable(read):
            raise TypeError("A confirmation needs a reader.")
        self._read = read
        self._lock = threading.Lock()
        self._confirmed = None

    def __call__(self):
        with self._lock:
            confirmed = self._confirmed
        if confirmed is not None and time.monotonic() - confirmed[0] < CONFIRMATION_SECONDS:
            return confirmed[1]
        return self.now()

    def now(self):
        """Read now, and keep what was read as the confirmation."""
        read_at = time.monotonic()
        with self._lock:
            self._confirmed = None
        record = self._read()
        with self._lock:
            self._confirmed = (read_at, record)
        return record

    def forget(self):
        """Drop what was confirmed, after a write to the record: the next check reads now."""
        with self._lock:
            self._confirmed = None


def read_now(read):
    """The check before a write: a read made now, also for a reader that accepts a confirmation."""
    return read.now if isinstance(read, Confirmation) else read
