# benchmark_stream_replay.py
"""Benchmark how a streamed chat answer reaches the browser, before and after batched replay saves.

Runs the shipped stream session code (ActiveConversationStreamSession in
functions_chat_stream_registry.py, with the cache layer in app_settings_cache.py) from two
versions of the repository: a base git ref, by default HEAD (the code before the
change under test), and the working tree. Storage is in memory, but every Cosmos
and Redis call waits as it would over a network: the round trip, plus the time
to send and receive its bytes and to parse the response. The answer is
published the way the chat route publishes it, one piece at a time at model
speed, with the route's cancel check before each piece.

Scenarios:
    nothing-saved   pieces go straight to the browser and nothing is saved
    redis           Redis configured (the working tree; batching does not change it)
    cosmos-before   no Redis, base ref: each piece is saved to Cosmos first
    cosmos-after    no Redis, working tree: each piece goes to the browser first
                    and the waiting pieces are saved every 0.5 seconds

Paths: "direct" is a chat model answer (the route's direct content publication);
"agent" is an agent answer (content published through the general event path).

Cosmos request units (RU) are estimates. Each call is charged by the size of the
item it reads or writes, using Microsoft's published charges for items with
indexing turned off (read: 1 RU at 1 KB, 10 RU at 100 KB; write: 5 RU at 1 KB,
50 RU at 100 KB), interpolated by size. A patch is charged at least as a write of
the whole item, and indexed replay text costs more, so measure your own account
before relying on the totals. Deployments get an autoscale maximum of 1,000 RU/s
per container by default; --ru-cap applies such a limit to the concurrency runs
(a call that finds the budget spent waits, as the Cosmos SDK does after a 429).

Usage:
    python scripts/benchmark_stream_replay.py --out stream_replay_results.json
    python scripts/benchmark_stream_replay.py --quick
    python scripts/benchmark_stream_replay.py --report stream_replay_results.json
"""

import argparse
import ast
import importlib.util
import json
import logging
import queue
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from azure.core.exceptions import AzureError
from redis.exceptions import ConnectionError as RedisConnectionError

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
# The app's modules import each other by bare name, as they do when the app runs
# from its own folder, so that folder goes on the path before they are imported.
sys.path.insert(0, str(APP))

from functions_chat_content_checks import strip_private_chat_checks  # noqa: E402
from functions_stream_replay_writer import STREAM_REPLAY_FLUSH_SECONDS, StreamReplayWriter  # noqa: E402
from functions_stream_timing import StreamTiming  # noqa: E402


WORKING_TREE = "working-tree"
# The session classes and their helpers were in the chat route until 1.0.256, which moved them down
# into two modules. A version's sources are whichever of these files it has.
SESSION_FILES = (
    "application/single_app/route_backend_chats.py",
    "application/single_app/functions_chat_values.py",
    "application/single_app/functions_chat_stream_registry.py",
)
CACHE_FILE = "application/single_app/app_settings_cache.py"
WORDS = 1000
PIECES = 1300
PIECES_PER_SECOND = 50.0
SUBMISSION_PREFIX = "5b0f3c1e-7a2d-4e8b-9c6f-"
SYSTEM_PROPERTY_BYTES = 150
PARSE_BYTES_PER_SECOND = 100_000_000
DEFAULT_RU_CAP = 1000
SCENARIOS = ("nothing-saved", "redis", "cosmos-before", "cosmos-after")
PATHS = ("direct", "agent")
SESSION_NAMES = {
    "BackgroundStreamBridge", "ActiveConversationStreamSession", "ActiveConversationStreamRegistry",
    "_safe_int", "_utcnow_iso", "_parse_iso_datetime", "_truncate_log_text",
    "_build_stream_status_payload", "_extract_sse_event_payload", "_merge_replay_pieces",
}
VOCABULARY = (
    "the", "stream", "answer", "reaches", "browser", "while", "storage", "keeps", "replay",
    "copy", "for", "readers", "that", "reconnect", "later", "and", "each", "piece", "waits",
    "only", "when", "needed", "because", "network", "round", "trips", "add", "up", "quickly",
)


@dataclass(frozen=True)
class Network:
    name: str
    description: str
    cosmos_round_trip: float
    redis_round_trip: float
    bytes_per_second: float
    time_scale: float


NETWORKS = {
    "azure": Network(
        "azure", "App Service, Cosmos DB and Redis in one Azure region",
        cosmos_round_trip=0.010, redis_round_trip=0.001, bytes_per_second=125_000_000, time_scale=1.0,
    ),
    "remote": Network(
        "remote", "App on a laptop; Cosmos DB and Redis in Azure Government over a VPN",
        cosmos_round_trip=0.100, redis_round_trip=0.100, bytes_per_second=2_500_000, time_scale=0.25,
    ),
}


def write_request_units(item_bytes):
    """Estimated RU to write an item: 5 RU at 1 KB and 50 RU at 100 KB, by size."""
    return max(5.0, 5.0 + (item_bytes / 1024 - 1) * 45 / 99)


def read_request_units(item_bytes):
    """Estimated RU to read an item: 1 RU at 1 KB and 10 RU at 100 KB, by size."""
    return max(1.0, 1.0 + (item_bytes / 1024 - 1) * 9 / 99)


def encoded_length(value):
    return len(json.dumps(value, default=str))


class Clock:
    """Simulated seconds. Below a time scale of 1 every wait is shortened by that factor and
    every reading stretched by it, so a long run finishes sooner with the same results."""

    def __init__(self, scale):
        self.scale = scale
        self._origin = time.perf_counter()
        samples = []
        for _ in range(15):
            began = time.perf_counter()
            time.sleep(0.001)
            samples.append(time.perf_counter() - began - 0.001)
        # The operating system wakes a sleeping thread a little late; wait that much less.
        self._oversleep = max(0.0, statistics.median(samples))

    def now(self):
        return (time.perf_counter() - self._origin) / self.scale

    def sleep(self, seconds):
        if seconds > 0:
            time.sleep(max(0.0, seconds * self.scale - self._oversleep))

    def sleep_until(self, moment):
        self.sleep(moment - self.now())


class ScaledTime:
    """The time module as the stream session sees it: monotonic readings in simulated seconds."""

    def __init__(self, clock):
        self._clock = clock

    def monotonic(self):
        return self._clock.now()

    def sleep(self, seconds):
        self._clock.sleep(seconds)

    def __getattr__(self, name):
        return getattr(time, name)


class Throughput:
    """A container's provisioned RU/s. A call that finds the budget spent waits for it to
    refill, as the Cosmos SDK does when it retries a throttled (429) request."""

    def __init__(self, request_units_per_second, clock):
        self.rate = float(request_units_per_second)
        self._clock = clock
        self._lock = threading.Lock()
        self._tokens = self.rate
        self._updated = clock.now()

    def wait_for(self, request_units):
        with self._lock:
            now = self._clock.now()
            self._tokens = min(self.rate, self._tokens + (now - self._updated) * self.rate)
            self._updated = now
            self._tokens -= request_units
            return 0.0 if self._tokens >= 0 else -self._tokens / self.rate


class CallLog:
    """Every storage call, and when each replay save became visible to other workers."""

    def __init__(self):
        self._lock = threading.Lock()
        self.calls = []
        self.saves = []

    def add_call(self, record):
        with self._lock:
            self.calls.append(record)

    def add_save(self, item_id, applied_at, saved_pieces):
        with self._lock:
            self.saves.append((item_id, applied_at, saved_pieces))

    def clear(self):
        with self._lock:
            self.calls.clear()
            self.saves.clear()


class CosmosStatusError(AzureError):
    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code


class MemoryContainer:
    """In-memory stand-in for a Cosmos container: point operations and serialized item sizes.

    Patch filter predicates are not evaluated: each stream has one writer and no call fails,
    so the conditions the cache layer sets always hold."""

    def __init__(self):
        self.items = {}
        self._lock = threading.RLock()
        self._list_sizes = {}

    def item_bytes(self, item_id):
        with self._lock:
            body = self.items.get(item_id)
            if body is None:
                return 0
            size, scalars = SYSTEM_PROPERTY_BYTES, {}
            for key, value in body.items():
                if not isinstance(value, list):
                    scalars[key] = value
                    continue
                count, encoded = self._list_sizes.get((item_id, key), (0, 2))
                if count > len(value):
                    count, encoded = 0, 2
                for element in value[count:]:
                    encoded += encoded_length(element) + 2
                self._list_sizes[(item_id, key)] = (len(value), encoded)
                size += encoded_length(key) + 2 + encoded
            return size + encoded_length(scalars)

    def _snapshot(self, item_id):
        return {key: list(value) if isinstance(value, list) else value for key, value in self.items[item_id].items()}

    def _store(self, body):
        item_id = body["id"]
        for key in [key for key in self._list_sizes if key[0] == item_id]:
            del self._list_sizes[key]
        self.items[item_id] = {key: list(value) if isinstance(value, list) else value for key, value in body.items()}
        return self._snapshot(item_id)

    def read_item(self, item, partition_key, **kwargs):
        with self._lock:
            if item not in self.items:
                raise CosmosStatusError(404, "Item not found.")
            return self._snapshot(item)

    def create_item(self, body, **kwargs):
        with self._lock:
            if body["id"] in self.items:
                raise CosmosStatusError(409, "Item already exists.")
            return self._store(body)

    def upsert_item(self, body, **kwargs):
        with self._lock:
            return self._store(body)

    def replace_item(self, item, body, **kwargs):
        with self._lock:
            if item not in self.items:
                raise CosmosStatusError(404, "Item not found.")
            return self._store(body)

    def delete_item(self, item, partition_key, **kwargs):
        with self._lock:
            if self.items.pop(item, None) is None:
                raise CosmosStatusError(404, "Item not found.")

    def patch_item(self, item, partition_key, patch_operations, *, filter_predicate=None, no_response=False, **kwargs):
        with self._lock:
            body = self.items.get(item)
            if body is None:
                raise CosmosStatusError(404, "Item not found.")
            for operation in patch_operations:
                _, field, *nested = operation["path"].split("/")
                if operation["op"] == "add" and nested == ["-"]:
                    body[field].append(operation["value"])
                elif operation["op"] == "incr":
                    body[field] = body.get(field, 0) + operation["value"]
                elif nested:
                    body[field] = {**(body.get(field) or {}), nested[0]: operation["value"]}
                else:
                    body[field] = operation["value"]
            return {} if no_response else self._snapshot(item)


class MemoryRedisPipeline:
    """Commands queue locally; execute sends them in one round trip."""

    def __init__(self, client):
        self._client = client
        self._commands = []

    def __getattr__(self, name):
        def queue_command(*args, **kwargs):
            self._commands.append((name, args, kwargs))
            return self
        return queue_command

    def execute(self):
        return [getattr(self._client, name)(*args, **kwargs) for name, args, kwargs in self._commands]


class MemoryRedis:
    """In-memory Redis with the commands the stream cache uses."""

    def __init__(self):
        self.values = {}
        self._lock = threading.RLock()

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, **kwargs):
        self.values[key] = value
        return True

    def setex(self, key, seconds, value):
        return self.set(key, value)

    def setnx(self, key, value):
        with self._lock:
            if key in self.values:
                return False
            self.values[key] = value
            return True

    def incr(self, key):
        with self._lock:
            self.values[key] = int(self.values.get(key, 0)) + 1
            return self.values[key]

    def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)

    def exists(self, key):
        return key in self.values

    def expire(self, key, seconds):
        return key in self.values

    def rpush(self, key, value):
        with self._lock:
            self.values.setdefault(key, []).append(value)
            return len(self.values[key])

    def lrange(self, key, start, end):
        values = self.values.get(key, [])
        return values[start:] if end == -1 else values[start:end + 1]

    def eval(self, script, key_count, *keys_and_args):
        """The content publication script: append the piece to the replay and report it published."""
        keys, args = keys_and_args[:key_count], keys_and_args[key_count:]
        self.rpush(keys[1], args[0])
        return 1

    def pipeline(self):
        return MemoryRedisPipeline(self)


class AttemptRecord:
    """The durable attempt a stream reads about once a second to see whether Stop was pressed."""

    def __init__(self, submission_id):
        self.submission_id = submission_id
        self._record = {
            "id": submission_id, "submission_id": submission_id, "state": "running",
            "cancel_reason": None, "user_message_id": "question", "conversation_id": "conversation",
            "updated_at": "2026-12-08T00:00:00",
        }

    def read(self):
        return dict(self._record)


class StorageLink:
    """Make each call to a storage client wait as it would over the network: any throttling,
    half the round trip and the request's transfer before the call reaches the store, then
    half the round trip, the response's transfer and its parse."""

    def __init__(self, target, *, kind, network, clock, log, throughput=None, remote=None, wrap=None):
        self._target = target
        self._kind = kind
        self._network = network
        self._clock = clock
        self._log = log
        self._throughput = throughput
        self._remote = remote
        self._wrap = wrap or {}
        self._round_trip = network.redis_round_trip if kind == "redis" else network.cosmos_round_trip

    def __getattr__(self, name):
        member = getattr(self._target, name)
        if name in self._wrap:
            return lambda *args, **kwargs: self._wrap[name](member(*args, **kwargs))
        if name.startswith("_") or not callable(member) or (self._remote is not None and name not in self._remote):
            return member
        return lambda *args, **kwargs: self._call(name, member, args, kwargs)

    def _request(self, name, args, kwargs):
        """Bytes sent, the estimated RU and whether the call writes."""
        if self._kind == "redis":
            return sum(len(str(value)) for value in args), None, False
        if self._kind == "attempt":
            return 0, read_request_units(1024), False
        container = self._target
        if name in ("create_item", "upsert_item", "replace_item"):
            body = kwargs.get("body") or (args[1] if name == "replace_item" else args[0])
            sent = encoded_length(body)
            return sent, write_request_units(sent + SYSTEM_PROPERTY_BYTES), True
        item_id = kwargs.get("item", args[0] if args else None)
        current = container.item_bytes(item_id) if isinstance(item_id, str) else 0
        if name == "patch_item":
            operations = kwargs.get("patch_operations") or args[2]
            sent = encoded_length(operations) + len(kwargs.get("filter_predicate") or "")
            grows = sum(encoded_length(operation["value"]) + 2 for operation in operations if operation["op"] == "add")
            return sent, write_request_units(current + grows), True
        if name == "delete_item":
            return 0, write_request_units(current), True
        return 0, read_request_units(current), False

    def _response(self, name, args, kwargs, result, error):
        if error is not None:
            return 0
        if self._kind == "redis":
            return len(str(result)) if result is not None else 0
        if self._kind == "attempt":
            return encoded_length(result) + SYSTEM_PROPERTY_BYTES
        if name == "delete_item" or (name == "patch_item" and kwargs.get("no_response")):
            return 0
        item_id = kwargs.get("item")
        if item_id is None and args and isinstance(args[0], str):
            item_id = args[0]
        if item_id is None:
            body = kwargs.get("body") or (args[0] if args and isinstance(args[0], dict) else None)
            item_id = body.get("id") if isinstance(body, dict) else None
        return self._target.item_bytes(item_id) if isinstance(item_id, str) else encoded_length(result)

    def _call(self, name, member, args, kwargs):
        clock, network = self._clock, self._network
        started = clock.now()
        sent, request_units, writes = self._request(name, args, kwargs)
        throttled = self._throughput.wait_for(request_units) if self._throughput and request_units else 0.0
        clock.sleep(throttled + self._round_trip / 2 + sent / network.bytes_per_second)
        error = None
        try:
            result = member(*args, **kwargs)
        except Exception as caught:
            result, error = None, caught
        applied = clock.now()
        received = self._response(name, args, kwargs, result, error)
        clock.sleep(
            self._round_trip / 2 + received / network.bytes_per_second + received / PARSE_BYTES_PER_SECOND
        )
        if name == "patch_item" and error is None and any(
            operation["op"] == "add" for operation in kwargs.get("patch_operations") or ()
        ):
            item = self._target.items.get(kwargs.get("item")) or {}
            self._log.add_save(kwargs.get("item"), applied, item.get("streamed_content_events", 0))
        role = "producer" if threading.current_thread().name.startswith("producer") else "background"
        self._log.add_call({
            "kind": self._kind, "method": name, "role": role, "writes": writes,
            "started": started, "seconds": clock.now() - started, "throttled": throttled,
            "sent": sent, "received": received, "request_units": request_units or 0.0,
            "failed": error is not None,
        })
        if error is not None:
            raise error
        return result


def load_sources(ref):
    """Session sources and cache layer source: from git for a ref, from disk for the working tree."""
    if ref == WORKING_TREE:
        names = [name for name in SESSION_FILES if (ROOT / name).is_file()]
        texts = [(ROOT / name).read_text(encoding="utf-8") for name in (*names, CACHE_FILE)]
    else:
        names = subprocess.run(
            ["git", "ls-tree", "--name-only", ref, "--", *SESSION_FILES], cwd=ROOT, check=True,
            capture_output=True, text=True, encoding="utf-8",
        ).stdout.split()
        texts = [
            subprocess.run(
                ["git", "show", f"{ref}:{name}"], cwd=ROOT, check=True, capture_output=True,
                text=True, encoding="utf-8",
            ).stdout
            for name in (*names, CACHE_FILE)
        ]
    return texts[:-1], texts[-1]


def load_version(ref):
    """The app version (config.py VERSION) at a ref or in the working tree."""
    name = "application/single_app/config.py"
    text = (ROOT / name).read_text(encoding="utf-8") if ref == WORKING_TREE else subprocess.run(
        ["git", "show", f"{ref}:{name}"], cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout
    for line in text.splitlines():
        if line.startswith("VERSION = "):
            return line.split("=", 1)[1].strip().strip("\"'")
    return ref


def load_cache_module(source, label):
    name = f"app_settings_cache_benchmark_{label.replace('-', '_')}"
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader=None))
    module.__file__ = str(APP / "app_settings_cache.py")
    sys.modules[name] = module
    exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


def load_session_module(sources, cache, clock, writer):
    """The stream session classes from a version of the app, bound to that version's cache layer."""
    definitions = []
    for node in (node for source in sources for node in ast.parse(source).body):
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in SESSION_NAMES:
            definitions.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and (
                target.id.startswith("STREAM_STATUS_")
                or target.id in {"STREAM_REPLAY_UNCONFIRMED", "TERMINAL_STREAM_STATUSES"}
            )
            for target in node.targets
        ):
            definitions.append(node)
    namespace = {
        "queue": queue, "threading": threading, "time": ScaledTime(clock), "json": json,
        "logging": logging, "datetime": datetime, "app_settings_cache": cache, "StreamTiming": StreamTiming,
        "log_event": lambda *args, **kwargs: None, "strip_private_chat_checks": strip_private_chat_checks,
        "log_chat_execution_outcome": lambda *args, **kwargs: None, "VERSION": "benchmark",
        # The class reads these from config here, and by name in the older versions this also loads.
        "config": SimpleNamespace(
            VERSION="benchmark", cosmos_conversation_handoffs_container=None, cosmos_messages_container=None,
        ),
        "retracted_stream_payload": lambda *args, **kwargs: None, "ChatAttemptStore": None,
        "cosmos_conversation_handoffs_container": None, "cosmos_messages_container": None,
        "_authorize_personal_conversation_access": lambda *args, **kwargs: {},
        "AzureError": AzureError, "STREAM_REPLAY_WRITER": writer,
    }
    exec(compile(ast.Module(body=definitions, type_ignores=[]), str(APP / "functions_chat_stream_registry.py"), "exec"), namespace)
    return SimpleNamespace(**namespace)


def answer_pieces(words=WORDS, pieces=PIECES):
    """A deterministic answer of `words` words streamed as `pieces` pieces (some words split in two)."""
    extra = max(0, pieces - words)
    result = []
    for index in range(words):
        word = VOCABULARY[(index * 7) % len(VOCABULARY)]
        text = word if index == 0 else f" {word}"
        if (index + 1) * extra // words > index * extra // words and len(text) > 2:
            middle = len(text) // 2
            result.extend((text[:middle], text[middle:]))
        else:
            result.append(text)
    return result


def no_redis(**kwargs):
    raise RedisConnectionError("Redis is not configured for this scenario.")


def drive_stream(session, path, frames, final_frame, clock, start, pace, result):
    """Publish an answer the way the chat route does: a cancel check, then the piece, at model speed."""
    try:
        delivered, waits = [], []
        for index, frame in enumerate(frames):
            clock.sleep_until(start + index * pace)
            began = clock.now()
            if session is not None:
                atomic = path == "direct" and session.can_publish_content_atomically()
                if session.is_cancel_requested(check_cache=not atomic):
                    raise RuntimeError("The stream reported a Stop request.")
                accepted = (
                    session.publish(frame, allow_redis_fast_path=atomic, require_shared=True)
                    if path == "direct" else session.publish(frame)
                )
                if not accepted:
                    raise RuntimeError("The stream refused a piece.")
            ended = clock.now()
            delivered.append(ended)
            waits.append(ended - began)
        last_piece = clock.now()
        if session is not None:
            session.publish(final_frame)
            session.close()
        result.update(start=start, delivered=delivered, waits=waits, last_piece=last_piece, finished=clock.now())
    except Exception as error:  # reported by the caller, which joins this thread
        result["error"] = f"{type(error).__name__}: {error}"


def run_measurement(spec):
    """Run one measurement in this process and return its summary."""
    network = NETWORKS[spec["network"]]
    scenario, path, streams = spec["scenario"], spec["path"], spec["streams"]
    clock = Clock(spec["time_scale"])
    log = CallLog()
    pieces = answer_pieces(spec["words"], spec["pieces"])
    pace = 1.0 / spec["pieces_per_second"]
    sessions, containers, version = [], None, None
    if scenario != "nothing-saved":
        ref = spec["base_ref"] if scenario == "cosmos-before" else WORKING_TREE
        version = load_version(ref)
        session_sources, cache_source = load_sources(ref)
        cache = load_cache_module(cache_source, scenario)
        container = MemoryContainer()
        containers = container
        throughput = Throughput(spec["ru_cap"], clock) if spec.get("ru_cap") else None
        settings_link = StorageLink(
            container, kind="cosmos", network=network, clock=clock, log=log, throughput=throughput,
        )
        if scenario == "redis":
            pipeline_link = lambda pipeline: StorageLink(  # noqa: E731
                pipeline, kind="redis", network=network, clock=clock, log=log, remote={"execute"},
            )
            redis_link = StorageLink(
                MemoryRedis(), kind="redis", network=network, clock=clock, log=log,
                wrap={"pipeline": pipeline_link},
            )
            settings = {"enable_redis_cache": True, "redis_url": "redis.benchmark.invalid"}
            create_redis = lambda **kwargs: redis_link  # noqa: E731
        else:
            settings, create_redis = {"enable_redis_cache": False}, no_redis
        cache.configure_app_cache(settings, dependencies=cache.AppCacheDependencies(
            settings_container=settings_link, governance_container=settings_link,
            create_redis_client=create_redis, log_event=lambda *args, **kwargs: None,
        ))
        if cache.app_cache_is_using_redis != (scenario == "redis"):
            raise RuntimeError(f"The cache layer did not configure the {scenario} scenario.")
        writer = StreamReplayWriter(interval_seconds=STREAM_REPLAY_FLUSH_SECONDS * clock.scale)
        module = load_session_module(session_sources, cache, clock, writer)
        for index in range(streams):
            submission_id = f"{SUBMISSION_PREFIX}{index:012x}"
            attempt = StorageLink(AttemptRecord(submission_id), kind="attempt", network=network, clock=clock, log=log)
            options = {"submission_id": submission_id, "attempt_store": attempt}
            if scenario == "cosmos-after":
                options["replay_writer"] = writer
            session = module.ActiveConversationStreamSession("owner", f"conversation-{index}", **options)
            session.initialize()
            replay_item = cache._build_cosmos_cache_doc_id(cache._get_stream_session_events_key(session.cache_key))
            sessions.append((session, submission_id, replay_item))
        log.clear()
    else:
        sessions = [(None, f"{SUBMISSION_PREFIX}{index:012x}", None) for index in range(streams)]

    text = "".join(pieces)
    threads, results = [], []
    begin = clock.now() + 0.2
    for index, (session, submission_id, _) in enumerate(sessions):
        frames = [
            f"data: {json.dumps({'content': piece, 'submission_id': submission_id})}\n\n" for piece in pieces
        ]
        final_frame = "data: " + json.dumps({
            "done": True, "conversation_id": f"conversation-{index}", "message_id": "answer",
            "user_message_id": "question", "full_content": text, "message_persisted": True,
            "metadata": {"complete": True}, "submission_id": submission_id,
        }) + "\n\n"
        result = {}
        thread = threading.Thread(
            target=drive_stream, name=f"producer-{index}",
            args=(session, path, frames, final_frame, clock, begin + index * pace / streams, pace, result),
        )
        threads.append(thread)
        results.append(result)
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    errors = [result["error"] for result in results if "error" in result]
    if errors:
        raise RuntimeError(f"{spec['label']}: {errors[0]}")
    return {**summarize(spec, pieces, pace, sessions, results, log, containers), "version": version}


def summarize(spec, pieces, pace, sessions, results, log, container):
    generation = (len(pieces) - 1) * pace
    per_stream = []
    saves_by_item = {}
    for item_id, applied, saved in log.saves:
        saves_by_item.setdefault(item_id, []).append((applied, saved))
    for (session, _, replay_item), result in zip(sessions, results):
        delivered = result["delivered"]
        lags = []
        if spec["scenario"] == "cosmos-after":
            saves = sorted(saves_by_item.get(replay_item, []))
            cursor = 0
            for index in range(1, len(delivered)):
                while cursor < len(saves) and saves[cursor][1] < index:
                    cursor += 1
                visible = saves[cursor][0] if cursor < len(saves) else result["finished"]
                lags.append(max(0.0, visible - delivered[index]))
        waits = sorted(result["waits"])
        per_stream.append({
            "answer_seconds": delivered[-1] - result["start"],
            "last_piece_late_seconds": delivered[-1] - (result["start"] + generation),
            "finish_seconds": result["finished"] - result["last_piece"],
            "mean_wait_ms": 1000 * statistics.fmean(waits),
            "p95_wait_ms": 1000 * waits[int(0.95 * (len(waits) - 1))],
            "max_wait_ms": 1000 * waits[-1],
            "shared_copy_behind_max_seconds": max(lags) if lags else 0.0,
            "shared_copy_behind_mean_seconds": statistics.fmean(lags) if lags else 0.0,
            "replay_item_bytes": container.item_bytes(replay_item) if container and replay_item else 0,
        })
    calls = {}
    totals = {"sent": 0, "received": 0, "request_units": 0.0, "throttled_seconds": 0.0}
    for record in log.calls:
        key = f"{record['kind']}.{record['method']}.{record['role']}"
        calls[key] = calls.get(key, 0) + 1
        totals["sent"] += record["sent"]
        totals["received"] += record["received"]
        if record["kind"] == "cosmos":
            totals["request_units"] += record["request_units"]
        totals["throttled_seconds"] += record["throttled"]
    attempt_units = sum(record["request_units"] for record in log.calls if record["kind"] == "attempt")

    def mean(field):
        return statistics.fmean(stream[field] for stream in per_stream)

    def worst(field):
        return max(stream[field] for stream in per_stream)

    return {
        **{key: spec[key] for key in ("label", "scenario", "path", "network", "streams", "ru_cap", "words")},
        "pieces": len(pieces), "pieces_per_second": spec["pieces_per_second"], "generation_seconds": generation,
        "time_scale": spec["time_scale"],
        "answer_seconds": mean("answer_seconds"), "slowest_answer_seconds": worst("answer_seconds"),
        "last_piece_late_seconds": mean("last_piece_late_seconds"), "finish_seconds": mean("finish_seconds"),
        "mean_wait_ms": mean("mean_wait_ms"), "p95_wait_ms": mean("p95_wait_ms"), "max_wait_ms": worst("max_wait_ms"),
        "shared_copy_behind_max_seconds": worst("shared_copy_behind_max_seconds"),
        "shared_copy_behind_mean_seconds": mean("shared_copy_behind_mean_seconds"),
        "replay_item_bytes": mean("replay_item_bytes"),
        "calls": calls, "bytes_sent": totals["sent"], "bytes_received": totals["received"],
        "settings_request_units": totals["request_units"], "attempt_request_units": attempt_units,
        "throttled_seconds": totals["throttled_seconds"],
    }


def measurement_specs(args):
    specs = []

    def add(scenario, path, network, streams=1, ru_cap=None, time_scale=None):
        label = f"{scenario}/{path or '-'}/{network}/{streams}" + (f"/cap{ru_cap}" if ru_cap else "")
        specs.append({
            "label": label, "scenario": scenario, "path": path or "-", "network": network,
            "streams": streams, "ru_cap": ru_cap, "base_ref": args.base_ref,
            "time_scale": (time_scale or NETWORKS[network].time_scale) * args.time_factor,
            "words": args.words, "pieces": args.pieces, "pieces_per_second": args.pieces_per_second,
        })

    for network in args.networks:
        add("nothing-saved", None, network)
        for scenario in ("redis", "cosmos-before", "cosmos-after"):
            for path in PATHS:
                add(scenario, path, network)
    for streams in args.concurrency:
        for scenario in ("cosmos-before", "cosmos-after"):
            if scenario == "cosmos-before" and streams > args.max_before_streams:
                continue
            # Before-code runs spend their time waiting for throughput, so a faster clock keeps
            # them short; after-code runs publish every piece, so they keep real time.
            scale = args.concurrency_time_scale if scenario == "cosmos-before" else 1.0
            add(scenario, "direct", "azure", streams=streams, ru_cap=args.ru_cap, time_scale=scale)
    return specs


def calls_by(result, kind=None, role=None, writes_only=False):
    total = 0
    for key, count in result["calls"].items():
        call_kind, method, call_role = key.split(".")
        if kind and call_kind != kind:
            continue
        if role and call_role != role:
            continue
        if writes_only and method not in ("patch_item", "upsert_item", "create_item", "replace_item", "delete_item"):
            continue
        total += count
    return total


SCENARIO_NAMES = {
    "nothing-saved": "Nothing saved (lower bound)",
    "redis": "Redis ({version})",
    "cosmos-before": "Cosmos, before ({version})",
    "cosmos-after": "Cosmos, after ({version})",
}


def scenario_name(result):
    return SCENARIO_NAMES[result["scenario"]].format(version=result.get("version") or "")


def report(results, args):
    lines = []
    single = [result for result in results if result["streams"] == 1 and not result["ru_cap"]]
    for network in [name for name in NETWORKS if any(result["network"] == name for result in single)]:
        profile = NETWORKS[network]
        runs = [result for result in single if result["network"] == network]
        lines += [
            f"### {profile.description}",
            "",
            (
                f"Cosmos round trip {profile.cosmos_round_trip * 1000:g} ms, Redis round trip "
                f"{profile.redis_round_trip * 1000:g} ms, {profile.bytes_per_second * 8 / 1e6:g} Mbit/s. "
                f"Answer: {runs[0]['words']:,} words in {runs[0]['pieces']:,} pieces at "
                f"{runs[0]['pieces_per_second']:g} pieces a second ({runs[0]['generation_seconds']:.1f} s from the model)."
            ),
            "",
            (
                "| Scenario | Path | Last word reaches the browser | Words a second | Wait per piece (mean / p95) "
                "| Storage calls while streaming (answer path / background) | Data returned to the app "
                "| Estimated RU per answer | Saved copy behind the browser (max) |"
            ),
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for result in runs:
            calls_answer = calls_by(result, role="producer")
            calls_background = calls_by(result, role="background")
            behind = (
                f"{result['shared_copy_behind_max_seconds']:.2f} s" if result["scenario"] == "cosmos-after"
                else "0 (saved first)" if result["scenario"] != "nothing-saved" else "n/a"
            )
            lines.append(
                f"| {scenario_name(result)} | {result['path']} | {result['answer_seconds']:.1f} s "
                f"| {result['words'] / result['answer_seconds']:.1f} "
                f"| {result['mean_wait_ms']:.1f} / {result['p95_wait_ms']:.1f} ms "
                f"| {calls_answer:,} / {calls_background:,} "
                f"| {result['bytes_received'] / 1e6:.1f} MB "
                f"| {result['settings_request_units'] + result['attempt_request_units']:,.0f} "
                f"| {behind} |"
            )
        lines.append("")
    lines += scale_report(single, args)
    concurrent = [result for result in results if result["ru_cap"]]
    if concurrent:
        cap = concurrent[0]["ru_cap"]
        lines += [
            f"### Simultaneous answers sharing a {cap:,} RU/s container (measured, direct path, Azure profile)",
            "",
            (
                "| Scenario | Answers at once | Average answer reaches the browser | Slowest | Words a second (each) "
                "| Time spent waiting for throughput | Saved copy behind (max) |"
            ),
            "|---|---|---|---|---|---|---|",
        ]
        for result in sorted(concurrent, key=lambda item: (item["scenario"] != "cosmos-before", item["streams"])):
            lines.append(
                f"| {scenario_name(result)} | {result['streams']:,} | {result['answer_seconds']:.1f} s "
                f"| {result['slowest_answer_seconds']:.1f} s | {result['words'] / result['answer_seconds']:.1f} "
                f"| {result['throttled_seconds']:,.0f} s across all calls "
                f"| {result['shared_copy_behind_max_seconds']:.2f} s |"
            )
        lines.append("")
    return "\n".join(lines)


def scale_report(single, args):
    """Totals for many users from the measured per-answer figures (Azure profile)."""
    lines = []
    azure = {(result["scenario"], result["path"]): result for result in single if result["network"] == "azure"}
    if not azure:
        return lines
    for path in PATHS:
        before, after = azure.get(("cosmos-before", path)), azure.get(("cosmos-after", path))
        if not before or not after:
            continue
        generation = before["generation_seconds"]
        lines += [
            f"### Many users, {path} path (calculated from the Azure-profile runs)",
            "",
            (
                f"Each user streams one {before['words']:,}-word answer; \"at once\" means every user's answer "
                f"streams in the same {generation:.0f} seconds. A day assumes {args.answers_per_day} such answers per user. "
                f"Default deployments give the settings container an autoscale maximum of {DEFAULT_RU_CAP:,} RU/s."
            ),
            "",
            (
                "| Users | Cosmos writes a second, at once (before / after) | Estimated RU/s, at once (before / after) "
                "| Data returned a second (before / after) | Cosmos writes a day (before / after) "
                "| Estimated RU a day (before / after) |"
            ),
            "|---|---|---|---|---|---|",
        ]
        for users in (1, 10, 100, 1000):
            writes = [
                calls_by(result, kind="cosmos", writes_only=True) for result in (before, after)
            ]
            units = [result["settings_request_units"] for result in (before, after)]
            data = [result["bytes_received"] for result in (before, after)]
            day = users * args.answers_per_day
            lines.append(
                f"| {users:,} | {users * writes[0] / generation:,.0f} / {users * writes[1] / generation:,.0f} "
                f"| {users * units[0] / generation:,.0f} / {users * units[1] / generation:,.0f} "
                f"| {users * data[0] / generation / 1e6:,.1f} / {users * data[1] / generation / 1e6:,.2f} MB "
                f"| {day * writes[0]:,} / {day * writes[1]:,} "
                f"| {day * units[0]:,.0f} / {day * units[1]:,.0f} |"
            )
        lines.append("")
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-ref", default="HEAD", help="git ref of the code before the change (default HEAD)")
    parser.add_argument("--networks", nargs="+", default=list(NETWORKS), choices=list(NETWORKS))
    parser.add_argument("--words", type=int, default=WORDS)
    parser.add_argument("--pieces", type=int, default=PIECES)
    parser.add_argument("--pieces-per-second", type=float, default=PIECES_PER_SECOND)
    parser.add_argument("--concurrency", type=int, nargs="*", default=[1, 10, 100],
                        help="simultaneous answers for the throughput runs (none to skip them)")
    parser.add_argument("--max-before-streams", type=int, default=10,
                        help="largest simultaneous run for the before code, whose runs take far longer")
    parser.add_argument("--concurrency-time-scale", type=float, default=0.25)
    parser.add_argument("--ru-cap", type=int, default=DEFAULT_RU_CAP)
    parser.add_argument("--answers-per-day", type=int, default=20)
    parser.add_argument("--processes", type=int, default=8)
    parser.add_argument("--only", nargs="*", help="run only labels containing one of these texts")
    parser.add_argument("--quick", action="store_true", help="a short smoke run: 100 words, fast clock")
    parser.add_argument("--out", help="write the results as JSON to this file")
    parser.add_argument("--report", help="print the report for a results file instead of running")
    args = parser.parse_args()

    if args.report:
        results = json.loads(Path(args.report).read_text(encoding="utf-8"))["results"]
        print(report(results, args))
        return 0
    args.time_factor = 1.0
    if args.quick:
        args.words, args.pieces, args.concurrency, args.time_factor = 100, 130, [2], 0.25
    specs = measurement_specs(args)
    if args.only:
        specs = [spec for spec in specs if any(text in spec["label"] for text in args.only)]
    results = []
    with ProcessPoolExecutor(max_workers=max(1, min(args.processes, len(specs)))) as pool:
        for spec, result in zip(specs, pool.map(run_measurement, specs)):
            results.append(result)
            print(f"done {spec['label']}: last word at {result['answer_seconds']:.1f} s", flush=True)
    if args.out:
        Path(args.out).write_text(json.dumps({"args": vars(args), "results": results}, indent=2), encoding="utf-8")
    print()
    print(report(results, args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
