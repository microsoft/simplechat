#!/usr/bin/env python3
# test_image_instruction_rendering_options.py
"""
Functional test for image instructions reaching the rendering options.
Version: 1.0.40
Implemented in: 0.261.532
Reader on the requester's model connection covered in: 1.0.40

This test ensures that an image instruction such as "make the background transparent" sets the
image API's background option (the same option the editor's Controls set), that only values the
selected image model offers can be returned, that explicit options win, that a failed read
leaves the edit to proceed without options, and that editor edits ask for high input fidelity.
The reader binds the requester's chat model through chat's resolver: the prompt always carries
the options schema, ``response_format`` is sent only when the connection declares structured
output, length and sampling options follow the declared reasoning capability, and a failed read
is logged with a closed code.
"""

import os
import sys
import types
import unittest
from unittest.mock import patch

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app"))

import functions_image_instruction_options as options  # noqa: E402
from functions_model_connection_requests import ModelConnectionUnavailable  # noqa: E402


CAPABILITY = {
    "sizes": ["1024x1024", "1536x1024", "1024x1536"],
    "qualities": ["low", "medium", "high"],
    "backgrounds": ["opaque", "transparent"],
}

STRUCTURED = {"structuredOutput": True, "reasoning": False}


class FakeClient:
    def __init__(self, reply=None, error=None, finish_reason="stop", route_capabilities=None):
        self.calls = []
        self.reply = reply
        self.error = error
        self.finish_reason = finish_reason
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))
        if route_capabilities is not None:
            self._simplechat_route_policy = {"capabilities": route_capabilities}

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        message = types.SimpleNamespace(content=self.reply)
        choice = types.SimpleNamespace(message=message, finish_reason=self.finish_reason)
        return types.SimpleNamespace(choices=[choice])


class FakeBinding:
    def __init__(self, client, capabilities=None, provider="aoai", source="request"):
        self.client = client
        self.deployment = "chat-model"
        self.provider = provider
        self.source = source
        self.model_metadata = {"capabilities": dict(capabilities if capabilities is not None else STRUCTURED)}
        self.closed = 0

    def close(self):
        self.closed += 1


class ReaderCase(unittest.TestCase):
    def read(self, binding, instruction="make the background transparent", capability=CAPABILITY, **kwargs):
        self.bind_calls = []

        def bind(settings, *, user_id, model_selection=None):
            self.bind_calls.append({"user_id": user_id, "model_selection": model_selection})
            if isinstance(binding, Exception):
                raise binding
            return binding

        with patch.object(options, "bind_user_chat_model", bind), patch.object(options, "log_event") as log:
            result = options.resolve_instruction_image_options(
                {}, instruction, capability, user_id=kwargs.pop("user_id", "user-1"), **kwargs,
            )
        self.log = log
        return result

    def failure(self):
        warnings = [call for call in self.log.call_args_list if call.kwargs.get("level") is not None]
        self.assertEqual(len(warnings), 1)
        return warnings[0].kwargs["extra"]


class InstructionOptionTests(ReaderCase):
    def test_transparent_background_is_read_from_the_instruction(self):
        client = FakeClient('{"size": null, "quality": null, "background": "transparent"}')
        result = self.read(FakeBinding(client))
        self.assertEqual(result, {"size": "", "quality": "", "background": "transparent"})
        schema = client.calls[0]["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["properties"]["background"]["enum"], ["opaque", "transparent", None])
        self.assertEqual(sorted(schema["required"]), ["background", "quality", "size"])

    def test_values_outside_the_model_options_are_dropped(self):
        client = FakeClient('{"size": "4096x4096", "quality": "ultra", "background": "transparent"}')
        result = self.read(FakeBinding(client), "huge and transparent")
        self.assertEqual(result, {"size": "", "quality": "", "background": "transparent"})

    def test_explicit_options_win_and_are_not_asked_about(self):
        client = FakeClient('{"size": null, "quality": "high"}')
        result = self.read(FakeBinding(client), "sharper please", explicit={"background": "opaque"})
        self.assertEqual(result["background"], "opaque")
        self.assertEqual(result["quality"], "high")
        schema = client.calls[0]["response_format"]["json_schema"]["schema"]
        self.assertNotIn("background", schema["properties"])

    def test_no_call_when_the_model_offers_no_options(self):
        client = FakeClient("{}")
        result = self.read(FakeBinding(client), "make it transparent", {"sizes": [], "backgrounds": []})
        self.assertEqual(result, {"size": "", "quality": "", "background": ""})
        self.assertEqual(client.calls, [])
        self.assertEqual(self.bind_calls, [])


class ModelConnectionTests(ReaderCase):
    def test_the_read_is_bound_for_the_requester_and_their_model(self):
        binding = FakeBinding(FakeClient('{"background": "transparent"}'))
        selection = {"model_id": "model-1", "model_endpoint_id": "endpoint-1"}
        self.read(binding, user_id="user-9", model_selection=selection)
        self.assertEqual(self.bind_calls, [{"user_id": "user-9", "model_selection": selection}])
        self.assertEqual(binding.client.calls[0]["model"], "chat-model")
        self.assertEqual(binding.closed, 1)

    def test_the_schema_is_always_in_the_prompt(self):
        for capabilities in (STRUCTURED, {"structuredOutput": False}, {}):
            with self.subTest(capabilities=capabilities):
                client = FakeClient('{"background": "transparent"}')
                self.read(FakeBinding(client, capabilities))
                system = client.calls[0]["messages"][0]
                self.assertEqual(system["role"], "system")
                self.assertIn('"enum": ["opaque", "transparent", null]', system["content"])
                self.assertEqual(client.calls[0]["messages"][1],
                                 {"role": "user", "content": "make the background transparent"})

    def test_response_format_only_when_structured_output_is_declared(self):
        for capabilities, expected in (
            ({"structuredOutput": True}, True),
            ({"structuredOutput": False}, False),
            ({}, False),
        ):
            with self.subTest(capabilities=capabilities):
                client = FakeClient('{"background": "transparent"}')
                result = self.read(FakeBinding(client, capabilities))
                self.assertEqual("response_format" in client.calls[0], expected)
                self.assertEqual(result["background"], "transparent")

    def test_a_routed_connection_is_held_to_its_route(self):
        # The profile says structured output, the route the client enforces does not.
        client = FakeClient('{"background": "transparent"}', route_capabilities={"structuredOutput": False})
        self.read(FakeBinding(client, {"structuredOutput": True}))
        self.assertNotIn("response_format", client.calls[0])

    def test_length_and_sampling_follow_declared_reasoning(self):
        for capabilities, expected in (
            ({"reasoning": True}, {"max_completion_tokens": options.OPTIONS_REASONING_BUDGET}),
            ({"reasoning": False}, {"max_tokens": options.OPTIONS_REPLY_BUDGET,
                                    "temperature": options.OPTIONS_TEMPERATURE}),
            ({}, {}),
        ):
            with self.subTest(capabilities=capabilities):
                client = FakeClient('{"background": "transparent"}')
                self.read(FakeBinding(client, capabilities))
                sent = {key: client.calls[0][key] for key in
                        ("max_completion_tokens", "max_tokens", "temperature") if key in client.calls[0]}
                self.assertEqual(sent, expected)


class FailedReadTests(ReaderCase):
    def test_an_unavailable_model_leaves_options_unset(self):
        result = self.read(ModelConnectionUnavailable({"exception_type": "OrchestrationModelError",
                                                        "model_requested": True}))
        self.assertEqual(result, {"size": "", "quality": "", "background": ""})
        extra = self.failure()
        self.assertEqual(extra["failure_code"], "model_unavailable")
        self.assertEqual(extra["exception_type"], "OrchestrationModelError")

    def test_a_provider_failure_is_logged_with_its_codes(self):
        error = RuntimeError("PRIVATE provider text")
        error.status_code = 400
        error.body = {"code": "unsupported_parameter", "type": "invalid_request_error", "param": "max_tokens"}
        binding = FakeBinding(FakeClient(error=error), {"reasoning": False}, provider="custom", source="default")
        result = self.read(binding)
        self.assertEqual(result, {"size": "", "quality": "", "background": ""})
        extra = self.failure()
        self.assertEqual(extra, {
            "failure_code": "provider_failed", "user_id": "user-1",
            "model_provider": "custom", "model_source": "default", "model_reasoning": False,
            "exception_type": "RuntimeError", "provider_status": 400,
            "provider_code": "unsupported_parameter", "provider_error_type": "invalid_request_error",
            "provider_param": "max_tokens",
        })
        self.assertEqual(binding.closed, 1)

    def test_a_cut_off_reply_is_truncated(self):
        self.read(FakeBinding(FakeClient('{"backgr', finish_reason="length")))
        self.assertEqual(self.failure()["failure_code"], "reply_truncated")

    def test_malformed_reply_is_unusable(self):
        for reply in ("not json", "```json\n{}\n```", "[1]", None):
            with self.subTest(reply=reply):
                result = self.read(FakeBinding(FakeClient(reply)))
                self.assertEqual(result, {"size": "", "quality": "", "background": ""})
                self.assertEqual(self.failure()["failure_code"], "reply_unusable")

    def test_the_classic_client_is_gone(self):
        self.assertFalse(hasattr(options, "resolve_instruction_client"))
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app")
        with open(os.path.join(root, "functions_image_instruction_options.py"), encoding="utf-8-sig") as handle:
            source = handle.read()
        for name in ("gpt_model", "azure_openai_gpt", "enable_gpt_apim", "AzureOpenAI"):
            self.assertNotIn(name, source)


class EditorWiringTests(unittest.TestCase):
    """Source checks: the editor's Ask AI reads options and asks for input fidelity."""

    @classmethod
    def setUpClass(cls):
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app")
        with open(os.path.join(root, "functions_image_edit.py"), encoding="utf-8-sig") as handle:
            cls.edit_source = handle.read()
        with open(os.path.join(root, "route_backend_chats.py"), encoding="utf-8-sig") as handle:
            cls.chat_source = handle.read()

    def test_ask_ai_reads_rendering_options(self):
        start = self.edit_source.index("if revision_origin == ORIGIN_AI:")
        end = self.edit_source.index("elif revision_origin == ORIGIN_PROMPT:", start)
        block = self.edit_source[start:end]
        self.assertIn("resolve_instruction_image_options(", block)
        self.assertIn("explicit={'size': size, 'quality': quality, 'background': background}", block)
        self.assertIn("user_id=author_id, model_selection=model_selection,", block)

    def test_editor_edits_request_high_input_fidelity(self):
        self.assertIn(
            "input_fidelity='high' if effective_operation == 'edit' and capability.get('input_fidelity') else ''",
            self.edit_source,
        )
        self.assertIn("input_fidelity=input_fidelity,", self.edit_source)

    def test_image_mode_reads_rendering_options(self):
        block = self.chat_source[self.chat_source.index("# Image Generation"):]
        self.assertIn("rendering_options = resolve_request_image_options(", block)
        self.assertIn("user_id=user_id, model_selection=read_model_selection(data),", block)
        self.assertIn("**rendering_options", block)


def run_suite():
    """Run the suite for the __main__ runner."""
    print("Testing image instruction rendering options...")
    suite = unittest.TestSuite()
    loader = unittest.TestLoader()
    suite.addTests(loader.loadTestsFromTestCase(InstructionOptionTests))
    suite.addTests(loader.loadTestsFromTestCase(ModelConnectionTests))
    suite.addTests(loader.loadTestsFromTestCase(FailedReadTests))
    suite.addTests(loader.loadTestsFromTestCase(EditorWiringTests))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return result.wasSuccessful()


if __name__ == "__main__":
    success = run_suite()
    sys.exit(0 if success else 1)
