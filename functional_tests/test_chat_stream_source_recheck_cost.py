#!/usr/bin/env python3
# test_chat_stream_source_recheck_cost.py
"""
Functional test for the chat stream source re-check slowdown fix.
Version: 1.0.164
Runs with Content Screening active (withheld from 1.0) from: 1.0.164
Implemented in: 1.0.38

This test ensures that a streamed answer never re-reads its sources per chunk,
that the request-source fence makes no reads while content screening is off,
and that with screening on a source held during the stream still keeps the
answer from being saved. Fake Cosmos containers only; no Azure resources.
"""

from test_support.screening_gate import activate_screening_for_module  # noqa: E402

# Content Screening is withheld from 1.0; these tests describe it active.
setUpModule, tearDownModule = activate_screening_for_module()

import ast
import asyncio
from pathlib import Path
import sys
import unittest

from azure.core import MatchConditions
from azure.cosmos.exceptions import CosmosHttpResponseError

sys.path.append(str(Path(__file__).resolve().parent))

from test_content_screening_access import APP_ROOT, ScreeningAccessFixture, fake_module

# Resolve application modules only after the fixture module set the path.
from content_screening import access
from content_screening.contracts import DocumentHeldError, ScreeningError
from functions_stream_timing import PhaseTimings, StreamTiming
from test_support.m365 import CosmosContainer

ROUTE_PATH = APP_ROOT / "route_backend_chats.py"
FENCE = "assert_current_request_sources_available"


def _route_tree():
    return ast.parse(ROUTE_PATH.read_text(encoding="utf-8-sig"), filename=str(ROUTE_PATH))


def _calls(node, name):
    return [
        call for call in ast.walk(node)
        if isinstance(call, ast.Call) and getattr(call.func, "id", getattr(call.func, "attr", None)) == name
    ]


class StreamLoopTests(unittest.TestCase):
    def test_direct_stream_loop_does_not_recheck_sources_per_chunk(self):
        loops = [
            node for node in ast.walk(_route_tree())
            if isinstance(node, ast.For) and getattr(node.target, "id", None) == "chunk"
            and getattr(node.iter, "id", None) == "chunks"
        ]
        self.assertTrue(loops, "The direct model stream loop was not found.")
        for loop in loops:
            self.assertEqual(_calls(loop, FENCE), [])

    def test_agent_stream_loop_does_not_recheck_sources_per_response(self):
        loops = [
            node for node in ast.walk(_route_tree())
            if isinstance(node, ast.While) and any(
                isinstance(arg, ast.Name) and arg.id == "stream_reader"
                for call in _calls(node, "next") + _calls(node, "call") for arg in call.args
            )
        ]
        self.assertTrue(loops, "The agent stream loop was not found.")
        for loop in loops:
            self.assertEqual(_calls(loop, FENCE), [])

    def test_mid_stream_screening_failure_clears_streamed_text(self):
        source = ROUTE_PATH.read_text(encoding="utf-8-sig")
        handlers = [
            node for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.ExceptHandler) and getattr(node.type, "id", None) == "ScreeningError"
            and any(isinstance(child, ast.Return) for child in node.body)
            and any("accumulated_content" in ast.unparse(child) for child in node.body)
        ]
        self.assertTrue(handlers, "The stream's ScreeningError handler was not found.")
        for handler in handlers:
            text = ast.unparse(handler)
            self.assertIn("'replace_content': True", text)
            self.assertIn("'message_persisted': False", text)


class GuardedStreamTests(ScreeningAccessFixture):
    def test_guarded_stream_checks_sources_twice_not_per_item(self):
        validations = []

        class Service:
            async def _inner_get_streaming_chat_message_contents(self):
                for index in range(50):
                    yield index

        service = access.guard_chat_service(Service(), source_validator=lambda: validations.append(True))

        async def consume():
            return [value async for value in service._inner_get_streaming_chat_message_contents()]

        with self.app.test_request_context():
            self.assertEqual(len(asyncio.run(consume())), 50)
        self.assertEqual(len(validations), 2)

    def test_guarded_stream_with_screening_on_reads_each_source_twice(self):
        self.enable_screening()

        class Service:
            async def _inner_get_streaming_chat_message_contents(self):
                for index in range(50):
                    yield index

        service = access.guard_chat_service(Service())

        async def consume():
            return [value async for value in service._inner_get_streaming_chat_message_contents()]

        with self.app.test_request_context():
            access.assert_document_available("document-1", user_id="user-1")
            before = self.personal.reads["document-1"]
            asyncio.run(consume())
        self.assertEqual(self.personal.reads["document-1"] - before, 2)


class DisabledScreeningFenceTests(ScreeningAccessFixture):
    def test_fence_makes_no_reads_while_screening_is_off(self):
        with self.app.test_request_context():
            access.assert_document_available("document-1", user_id="user-1")
            reads = sum(self.personal.reads.values()) + sum(self.scans.reads.values())
            for _ in range(100):
                access.assert_current_request_sources_available("user-1")
            self.assertEqual(sum(self.personal.reads.values()) + sum(self.scans.reads.values()), reads)

    def test_recorded_failure_still_raises_while_screening_is_off(self):
        self.hold()
        with self.app.test_request_context():
            with self.assertRaises(DocumentHeldError):
                access.assert_document_available("document-1", user_id="user-1")
            with self.assertRaises(DocumentHeldError):
                access.assert_current_request_sources_available("user-1")

    def test_settings_are_read_once_per_request(self):
        settings_reads = []

        def get_settings():
            settings_reads.append(True)
            return {"enable_content_screening": True}

        sys.modules["functions_settings"] = fake_module("functions_settings", get_settings=get_settings)
        with self.app.test_request_context():
            access.assert_document_available("document-1", user_id="user-1")
            for _ in range(5):
                access.assert_current_request_sources_available("user-1")
        self.assertEqual(len(settings_reads), 1)


class MessagesContainer(CosmosContainer):
    """SDK-default point/write responses with ETags; deletes enforce IfNotModified."""

    def __init__(self, on_write=None):
        super().__init__(partition_field="conversation_id")
        self.on_write = on_write
        self.deleted = []

    def delete_item(self, item, partition_key, *, etag=None, match_condition=None):
        current = self.read_item(item, partition_key)
        if etag is not None and (match_condition != MatchConditions.IfNotModified or current["_etag"] != etag):
            raise CosmosHttpResponseError(status_code=412, message="Conditional delete conflict.")
        super().delete_item(item, partition_key)
        self.deleted.append(item)


class QuarantineStopTests(ScreeningAccessFixture):
    def persist_function(self, messages, persisted):
        tree = _route_tree()
        node = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_persist_screened_assistant"
        )

        def persist_chat_reply(container, message):
            saved = container.create_item(body=message)
            persisted.append(message["id"])
            if messages.on_write:
                messages.on_write()
            return saved

        namespace = {
            FENCE: access.assert_current_request_sources_available,
            "current_request_source_provenance": access.current_request_source_provenance,
            "g": {}, "note_case_conversations": lambda message, *_noted: message,
            "note_own_chats": lambda message, *_noted: message,
            "prepare_checked_reply": lambda *_args, **_kwargs: None,
            "persist_chat_reply": persist_chat_reply,
            "cosmos_messages_container": messages,
            "reply_is_retracted": lambda _result: False,
            "record_chat_content_incident": lambda *_args: None,
            "ChatRetryError": RuntimeError,
            "MixedSourceCancellationError": RuntimeError,
            "ScreeningError": ScreeningError,
            "MatchConditions": MatchConditions,
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROUTE_PATH), "exec"), namespace)
        return namespace["_persist_screened_assistant"]

    def message(self):
        return {"id": "assistant-1", "conversation_id": "conversation-1", "role": "assistant", "content": "answer"}

    def test_hold_during_stream_prevents_the_save(self):
        self.enable_screening()
        messages, persisted = MessagesContainer(), []
        persist = self.persist_function(messages, persisted)
        with self.app.test_request_context():
            access.assert_document_available("document-1", user_id="user-1")
            self.hold()
            with self.assertRaises(DocumentHeldError):
                persist(self.message(), "user-1")
        self.assertEqual(persisted, [])

    def test_hold_seen_after_the_write_deletes_the_saved_answer(self):
        self.enable_screening()
        messages, persisted = MessagesContainer(on_write=self.hold), []
        persist = self.persist_function(messages, persisted)
        with self.app.test_request_context():
            access.assert_document_available("document-1", user_id="user-1")
            with self.assertRaises(DocumentHeldError):
                persist(self.message(), "user-1")
        self.assertEqual(persisted, ["assistant-1"])
        self.assertEqual(messages.deleted, ["assistant-1"])
        self.assertEqual(messages.items, {})

    def test_saves_normally_when_the_source_stays_available(self):
        self.enable_screening()
        messages, persisted = MessagesContainer(), []
        persist = self.persist_function(messages, persisted)
        with self.app.test_request_context():
            access.assert_document_available("document-1", user_id="user-1")
            result = persist(self.message(), "user-1")
        self.assertEqual(persisted, ["assistant-1"])
        self.assertEqual(messages.deleted, [])
        self.assertTrue(result["metadata"]["screening_sources"])


class StreamTimingTests(ScreeningAccessFixture):
    def test_source_recheck_phase_is_recorded(self):
        from flask import g

        phases = PhaseTimings()
        with self.app.test_request_context():
            g.stream_producer_timing = phases
            access.assert_document_available("document-1", user_id="user-1")
            access.assert_current_request_sources_available("user-1")
            access.assert_current_request_sources_available("user-1")
        fields = phases.properties()
        self.assertEqual(fields["source_recheck_count"], 2)
        self.assertIn("source_recheck_total_ms", fields)

    def test_producer_record_reports_first_content_once(self):
        records = []
        timing = StreamTiming(lambda message, fields: records.append((message, fields)))
        with timing.report_on_exit("producer", timing.producer):
            timing.mark_first_content()
            first = timing._first_content_ms
            timing.mark_first_content()
        message, fields = records[-1]
        self.assertEqual(message, "[STREAMING] Timing producer")
        self.assertEqual(fields["first_content_ms"], first)


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    sys.exit(0 if result.wasSuccessful() else 1)
