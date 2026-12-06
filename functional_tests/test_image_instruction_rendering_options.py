#!/usr/bin/env python3
# test_image_instruction_rendering_options.py
"""
Functional test for image instructions reaching the rendering options.
Version: 1.0.40
Implemented in: 0.261.532
Reader's own chat client (moved from the block assist) covered in: 1.0.40

This test ensures that an image instruction such as "make the background transparent" sets the
image API's background option (the same option the editor's Controls set), that only values the
selected image model offers can be returned, that explicit options win, that a failed read
leaves the edit to proceed without options, and that editor edits ask for high input fidelity.
The reader keeps the classic single chat deployment as its client; an unconfigured one is a
failed read, not an error.
"""

import os
import sys
import types
import unittest
from unittest.mock import patch

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app"))

import functions_image_instruction_options as options  # noqa: E402


CAPABILITY = {
    "sizes": ["1024x1024", "1536x1024", "1024x1536"],
    "qualities": ["low", "medium", "high"],
    "backgrounds": ["opaque", "transparent"],
}


class FakeClient:
    def __init__(self, reply=None, error=None):
        self.calls = []
        self.reply = reply
        self.error = error
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        message = types.SimpleNamespace(content=self.reply)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])


def factory(client):
    return lambda _settings: (client, "chat-model")


class InstructionOptionTests(unittest.TestCase):
    def test_transparent_background_is_read_from_the_instruction(self):
        client = FakeClient('{"size": null, "quality": null, "background": "transparent"}')
        result = options.resolve_instruction_image_options(
            {}, "make the background transparent", CAPABILITY, client_factory=factory(client),
        )
        self.assertEqual(result, {"size": "", "quality": "", "background": "transparent"})
        schema = client.calls[0]["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["properties"]["background"]["enum"], ["opaque", "transparent", None])
        self.assertEqual(sorted(schema["required"]), ["background", "quality", "size"])

    def test_values_outside_the_model_options_are_dropped(self):
        client = FakeClient('{"size": "4096x4096", "quality": "ultra", "background": "transparent"}')
        result = options.resolve_instruction_image_options(
            {}, "huge and transparent", CAPABILITY, client_factory=factory(client),
        )
        self.assertEqual(result, {"size": "", "quality": "", "background": "transparent"})

    def test_explicit_options_win_and_are_not_asked_about(self):
        client = FakeClient('{"size": null, "quality": "high"}')
        result = options.resolve_instruction_image_options(
            {}, "sharper please", CAPABILITY,
            explicit={"background": "opaque"}, client_factory=factory(client),
        )
        self.assertEqual(result["background"], "opaque")
        self.assertEqual(result["quality"], "high")
        schema = client.calls[0]["response_format"]["json_schema"]["schema"]
        self.assertNotIn("background", schema["properties"])

    def test_no_call_when_the_model_offers_no_options(self):
        client = FakeClient("{}")
        result = options.resolve_instruction_image_options(
            {}, "make it transparent", {"sizes": [], "backgrounds": []}, client_factory=factory(client),
        )
        self.assertEqual(result, {"size": "", "quality": "", "background": ""})
        self.assertEqual(client.calls, [])

    def test_a_failed_read_leaves_options_unset(self):
        client = FakeClient(error=RuntimeError("chat model down"))
        with patch.object(options, "log_event") as log:
            result = options.resolve_instruction_image_options(
                {}, "transparent background", CAPABILITY, client_factory=factory(client),
            )
        self.assertEqual(result, {"size": "", "quality": "", "background": ""})
        self.assertTrue(log.called)

    def test_the_default_reader_needs_a_configured_chat_deployment(self):
        config = types.ModuleType("config")
        config.AzureOpenAI = object
        config.cognitive_services_scope = "https://cognitiveservices.azure.com/.default"
        with patch.dict(sys.modules, {"config": config}):
            for settings in ({}, {"gpt_model": {}}, {"enable_gpt_apim": True}):
                with self.assertRaisesRegex(ValueError, "configured"):
                    options.resolve_instruction_client(settings)
            with patch.object(options, "log_event") as log:
                result = options.resolve_instruction_image_options(
                    {}, "transparent background", CAPABILITY,
                )
        self.assertEqual(result, {"size": "", "quality": "", "background": ""})
        self.assertEqual(log.call_args.kwargs["extra"], {"error_type": "ValueError"})

    def test_malformed_reply_is_ignored(self):
        client = FakeClient("not json")
        result = options.resolve_instruction_image_options(
            {}, "transparent background", CAPABILITY, client_factory=factory(client),
        )
        self.assertEqual(result, {"size": "", "quality": "", "background": ""})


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

    def test_editor_edits_request_high_input_fidelity(self):
        self.assertIn(
            "input_fidelity='high' if effective_operation == 'edit' and capability.get('input_fidelity') else ''",
            self.edit_source,
        )
        self.assertIn("input_fidelity=input_fidelity,", self.edit_source)

    def test_image_mode_reads_rendering_options(self):
        block = self.chat_source[self.chat_source.index("# Image Generation"):]
        self.assertIn("rendering_options = resolve_request_image_options(", block)
        self.assertIn("**rendering_options", block)


def run_suite():
    """Run the suite for the __main__ runner."""
    print("Testing image instruction rendering options...")
    suite = unittest.TestSuite()
    loader = unittest.TestLoader()
    suite.addTests(loader.loadTestsFromTestCase(InstructionOptionTests))
    suite.addTests(loader.loadTestsFromTestCase(EditorWiringTests))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return result.wasSuccessful()


if __name__ == "__main__":
    success = run_suite()
    sys.exit(0 if success else 1)
