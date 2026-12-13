# functions_stream_replay_writer.py
"""Save live stream replay text in the background when Redis is not configured.

Without Redis, the replay copy that lets a page reconnect in the middle of an
answer lives in Cosmos. Saving every streamed piece before the reader receives
it made each piece wait for a Cosmos round trip. A stream session now keeps the
pieces it has not saved yet and asks this writer to save them. The writer runs
each session's save at most once per interval, never two saves of one session
at the same time, so a slow or throttled Cosmos makes the next save larger
instead of slowing the answer.
"""

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor


STREAM_REPLAY_FLUSH_SECONDS = 0.5
STREAM_REPLAY_WRITER_THREADS = 8

_logger = logging.getLogger(__name__)


class StreamReplayWriter:
    """Run scheduled replay saves on a small pool of threads in this worker process.

    A job is any object with ``write_pending_replay()``. Scheduling a job that is
    already waiting does nothing, so a job waits at most one interval and runs once
    however many pieces arrive meanwhile. The job schedules itself again when more
    text arrived during its save.
    """

    def __init__(
        self,
        *,
        interval_seconds=STREAM_REPLAY_FLUSH_SECONDS,
        max_workers=STREAM_REPLAY_WRITER_THREADS,
        clock=time.monotonic,
    ):
        self.interval_seconds = interval_seconds
        self._max_workers = max_workers
        self._clock = clock
        self._condition = threading.Condition()
        self._due = {}
        self._executor = None
        self._scheduler = None
        self._pid = None

    def schedule(self, job):
        """Call ``job.write_pending_replay()`` on a writer thread after the interval."""
        with self._condition:
            self._start_locked()
            if job not in self._due:
                self._due[job] = self._clock() + self.interval_seconds
                self._condition.notify()

    def _start_locked(self):
        pid = os.getpid()
        if self._pid == pid and self._scheduler is not None and self._scheduler.is_alive():
            return
        # Threads do not survive a fork, so a forked worker starts its own. Jobs a
        # parent process scheduled belong to the parent.
        self._pid = pid
        self._due = {}
        self._executor = ThreadPoolExecutor(
            max_workers=self._max_workers, thread_name_prefix='stream-replay-write',
        )
        self._scheduler = threading.Thread(
            target=self._run, name='stream-replay-scheduler', daemon=True,
        )
        self._scheduler.start()

    def _run(self):
        while True:
            with self._condition:
                while True:
                    now = self._clock()
                    ready = [job for job, due in self._due.items() if due <= now]
                    if ready:
                        for job in ready:
                            del self._due[job]
                        break
                    timeout = min(self._due.values()) - now if self._due else None
                    self._condition.wait(timeout)
                executor = self._executor
            for job in ready:
                executor.submit(self._write, job)

    @staticmethod
    def _write(job):
        try:
            job.write_pending_replay()
        except Exception:
            # The job records and reports its own save failures. This only keeps
            # an unexpected error from passing silently.
            _logger.exception("[STREAMING] Stream replay save job failed.")


STREAM_REPLAY_WRITER = StreamReplayWriter()
