# test_chat_stream_replay_batching.py
#!/usr/bin/env python3
"""
Functional test for batched Cosmos stream replay saves.
Version: 1.0.104
Implemented in: 1.0.104

This test ensures that, without Redis, a streamed answer reaches the reader
without waiting for Cosmos: the stream session queues each piece and the replay
writer saves the queue in the background as one merged element, at most one save
at a time per stream. It also checks that a final event, a stop, a removal, a
failed save and a reconnect keep the order and guarantees they had when every
piece was saved before the reader received it.
"""

import os
import sys
import threading
import time
from unittest.mock import Mock

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_chat_content_streaming import Cache, frame, stream_classes  # noqa: E402 (adds the app to sys.path)
from app_settings_cache import StreamReplayUnconfirmed  # noqa: E402
from functions_chat_content_checks import strip_private_chat_checks  # noqa: E402
from functions_stream_replay_writer import StreamReplayWriter  # noqa: E402


REPLACEMENT = {
    "done": True, "blocked": True, "role": "safety", "replace_content": True,
    "conversation_id": "conversation", "message_id": "answer",
    "content": "Reply removed.", "full_content": "Reply removed.",
}


def cosmos_session(replay_writer=None):
    """A session for an attempt without Redis, whose first piece has been recorded."""
    cache = Cache()
    cache.app_cache_is_using_redis = False
    module = stream_classes(cache, Mock(return_value=None))
    session = module.ActiveConversationStreamSession(
        "owner", "conversation", submission_id="turn", replay_writer=replay_writer,
    )
    session.initialize()
    session.publish(frame({"content": "first ", "submission_id": "turn"}), require_shared=True)
    return cache, module, session


def piece(text):
    return frame({"content": text, "submission_id": "turn"})


def saved_text(cache, key):
    """All answer text in the saved replay, in order."""
    import json

    text = []
    for element in cache.events[key]:
        for block in element.split("\n\n"):
            if block.startswith("data: "):
                payload = json.loads(block[len("data: "):])
                text.append(payload.get("content") or "")
    return "".join(text)


def next_within(iterator, seconds=5.0):
    """Take the next replay event, failing instead of hanging if none arrives."""
    result = {}

    def take():
        result["event"] = next(iterator)

    reader = threading.Thread(target=take, daemon=True)
    reader.start()
    reader.join(seconds)
    assert "event" in result, "No replay event arrived in time."
    return result["event"]


def wait_until(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def test_writer_runs_a_job_once_per_interval_however_often_it_is_scheduled():
    writer = StreamReplayWriter(interval_seconds=0.05, max_workers=2)
    runs = []
    job = Mock(write_pending_replay=lambda: runs.append(time.monotonic()))
    for _ in range(200):
        writer.schedule(job)
    assert wait_until(lambda: len(runs) == 1)
    time.sleep(0.2)
    assert len(runs) == 1


def test_writer_saves_one_stream_while_another_stream_save_is_slow():
    writer = StreamReplayWriter(interval_seconds=0.01, max_workers=2)
    release = threading.Event()
    slow_started, fast_done = threading.Event(), threading.Event()

    def slow_save():
        slow_started.set()
        release.wait(5)

    writer.schedule(Mock(write_pending_replay=slow_save))
    assert slow_started.wait(5)
    writer.schedule(Mock(write_pending_replay=fast_done.set))
    try:
        assert fast_done.wait(5), "A slow save held up another stream's save."
    finally:
        release.set()


def test_reader_gets_every_piece_while_a_save_is_blocked_and_saves_never_overlap():
    cache, _module, session = cosmos_session(StreamReplayWriter(interval_seconds=0.02, max_workers=4))
    original_append = cache.append_stream_session_event
    release, save_started = threading.Event(), threading.Event()
    in_flight, overlap, saves = [0], [0], []
    guard = threading.Lock()

    def slow_append(key, event, **kwargs):
        with guard:
            in_flight[0] += 1
            overlap[0] = max(overlap[0], in_flight[0])
        save_started.set()
        release.wait(5)
        original_append(key, event, **kwargs)
        saves.append(kwargs.get("progress_events"))
        with guard:
            in_flight[0] -= 1

    cache.append_stream_session_event = slow_append
    words = [f"word{index} " for index in range(1300)]
    started = time.perf_counter()
    for word in words[:650]:
        assert session.publish(piece(word), require_shared=True)
    assert save_started.wait(5)
    # The first save is now blocked; publishing the rest must not wait for it.
    for word in words[650:]:
        assert session.publish(piece(word), require_shared=True)
    publish_seconds = time.perf_counter() - started
    release.set()
    assert wait_until(lambda: sum(count or 0 for count in saves) == len(words))

    assert publish_seconds < 2.0, f"Publishing waited on Cosmos ({publish_seconds:.2f} s)."
    assert overlap[0] == 1
    assert len(saves) <= 3, f"Expected a few merged saves, got {len(saves)}."
    assert saved_text(cache, session.cache_key) == "first " + "".join(words)
    progress = cache.get_cosmos_stream_progress(session.cache_key)
    assert (progress.event_count, progress.content_chars) == (1300, len("".join(words)))


def test_agent_pieces_are_batched_after_the_first_without_metadata_writes():
    cache, module, session = cosmos_session()
    cache.set_stream_session_meta = Mock(wraps=cache.set_stream_session_meta)
    cache.append_stream_session_event = Mock(wraps=cache.append_stream_session_event)
    for index in range(20):
        # Agent streams yield their text, so it is published without require_shared.
        assert session.publish(piece(f"a{index} "))
    cache.set_stream_session_meta.assert_not_called()
    cache.append_stream_session_event.assert_not_called()
    module.STREAM_REPLAY_WRITER.run()
    assert cache.append_stream_session_event.call_count == 1
    assert cache.events[session.cache_key][-1] == piece("".join(f"a{index} " for index in range(20)))


def test_final_event_follows_every_piece_the_reader_already_has():
    cache, module, session = cosmos_session()
    for word in ("one ", "two ", "three"):
        session.publish(piece(word), require_shared=True)
    done = frame({"done": True, "message_id": "answer", "full_content": "first one two three"})
    assert session.publish(done)
    assert cache.events[session.cache_key] == [piece("first "), piece("one two three"), done]
    module.STREAM_REPLAY_WRITER.run()
    assert len(cache.events[session.cache_key]) == 3
    session.close()
    status = session.get_status_snapshot()
    assert (status["content_event_count"], status["status"]) == (4, "completed")


def test_failed_required_save_ends_the_stream_at_the_next_piece_but_final_events_publish():
    cache, module, session = cosmos_session()
    original_append = cache.append_stream_session_event

    def failing_append(key, event, **kwargs):
        if kwargs.get("progress_events"):
            raise StreamReplayUnconfirmed("Cosmos stream publication could not be confirmed.")
        return original_append(key, event, **kwargs)

    cache.append_stream_session_event = failing_append
    assert session.publish(piece("lost "), require_shared=True)
    module.STREAM_REPLAY_WRITER.run()
    with pytest.raises(StreamReplayUnconfirmed):
        session.publish(piece("next "), require_shared=True)
    # The final event is not refused because of the earlier save.
    done = frame({"done": True, "message_id": "answer", "full_content": "first lost "})
    assert session.publish(done)
    assert cache.events[session.cache_key][-1] == done


def test_failed_save_of_pieces_that_need_no_confirmation_does_not_stop_the_stream():
    cache, module, session = cosmos_session()
    original_append = cache.append_stream_session_event
    failures = [1]

    def failing_once(key, event, **kwargs):
        if kwargs.get("progress_events") and failures:
            failures.pop()
            raise StreamReplayUnconfirmed("Temporary")
        return original_append(key, event, **kwargs)

    cache.append_stream_session_event = failing_once
    assert session.publish(piece("agent "))
    module.STREAM_REPLAY_WRITER.run()
    assert session.publish(piece("text "))
    module.STREAM_REPLAY_WRITER.run()
    assert cache.events[session.cache_key][-1] == piece("text ")


def test_unconfirmed_replay_drops_waiting_text_without_a_save():
    cache, module, session = cosmos_session()
    session.publish(piece("unsaved "), require_shared=True)
    cache.append_stream_session_event = Mock(side_effect=AssertionError("No save after an unconfirmed replay"))
    terminal = frame({
        "error": "Response replay could not be confirmed.", "error_code": "stream_replay_unconfirmed",
        "done": True, "replace_content": True, "content": "", "full_content": "",
    })
    assert session.publish(terminal)
    module.STREAM_REPLAY_WRITER.run()
    session.close()
    cache.append_stream_session_event.assert_not_called()


def test_stop_saves_text_already_shown_and_refuses_text_after_it():
    cache, module, session = cosmos_session()
    for word in ("shown ", "before ", "stop "):
        session.publish(piece(word), require_shared=True)
    status = session.request_cancel()
    assert status["content_event_count"] == 4
    assert saved_text(cache, session.cache_key) == "first shown before stop "
    assert not session.publish(piece("after stop"), require_shared=True)
    module.STREAM_REPLAY_WRITER.run()
    session.close()
    assert "after stop" not in saved_text(cache, session.cache_key)


def test_removal_after_text_went_out_never_saves_the_waiting_text():
    cache, module, session = cosmos_session()
    session.publish(piece("private-canary"), require_shared=True)
    assert session.retract(REPLACEMENT)
    module.STREAM_REPLAY_WRITER.run()
    session.close()
    assert "private-canary" not in "".join(cache.events[session.cache_key])
    assert list(session.iter_events()) == [frame(strip_private_chat_checks(REPLACEMENT))]


def test_reconnect_on_the_writing_worker_reads_its_own_copy_and_other_workers_read_cosmos():
    cache, module, session = cosmos_session()
    session.publish(piece("second"), require_shared=True)
    module.STREAM_REPLAY_WRITER.run()
    cache.get_stream_session_events = Mock(wraps=cache.get_stream_session_events)

    same_worker = session.iter_events()
    assert next_within(same_worker) == piece("first ")
    assert next_within(same_worker) == piece("second")
    cache.get_stream_session_events.assert_not_called()

    other_worker = module.ActiveConversationStreamSession("owner", "conversation", submission_id="turn")
    from_cosmos = other_worker.iter_events()
    assert next_within(from_cosmos) == piece("first ")
    assert cache.get_stream_session_events.called


def test_reconnect_on_another_worker_sees_saved_text_and_then_the_next_save():
    cache, module, session = cosmos_session()
    session.publish(piece("waiting"), require_shared=True)
    other_worker = module.ActiveConversationStreamSession("owner", "conversation", submission_id="turn")
    events = other_worker.iter_events()
    assert next_within(events) == piece("first ")
    module.STREAM_REPLAY_WRITER.run()
    assert next_within(events) == piece("waiting")


def test_merge_writes_one_frame_per_run_of_matching_fields():
    _cache, module, _session = cosmos_session()
    pieces = [
        ({"content": "a", "submission_id": "turn"}, 1, True),
        ({"content": "b", "submission_id": "turn"}, 1, True),
        ({"content": "c"}, 1, False),
    ]
    merged = module._merge_replay_pieces(pieces)
    assert merged == piece("ab") + frame({"content": "c"})


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
