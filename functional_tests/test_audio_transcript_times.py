#!/usr/bin/env python3
# test_audio_transcript_times.py
"""
Functional test for the times of an audio transcript.
Version: 1.0.445
Implemented in: 1.0.445

This test ensures that an uploaded recording keeps when each stretch of its transcript starts:
that the times of the pieces it is sent in are counted from the start of the recording, that
chunks end between phrases, that both ways of transcribing give the times, that a reply without
phrases still gives its text, and that voice dictation gets the same plain texts as before.

The Speech service, FFmpeg and AI Search are stand-ins. No recording is transcribed.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / 'functional_tests', ROOT / 'application' / 'single_app'):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_documents as documents

SETTINGS = {
    'speech_service_endpoint': 'https://speech.example', 'speech_service_key': 'test-value',
    'enable_enhanced_citations': False, 'enable_extract_meta_data': False,
}


def reply(*phrases, with_phrases=True):
    """What the fast transcription API returns: ``(milliseconds, text)`` for each phrase."""
    body = {
        'durationMilliseconds': 540000,
        'combinedPhrases': [{'text': ' '.join(text for _offset, text in phrases)}],
    }
    if with_phrases:
        body['phrases'] = [
            {'offsetMilliseconds': offset, 'durationMilliseconds': 900, 'text': text, 'locale': 'en-US'}
            for offset, text in phrases
        ]
    return body


@pytest.fixture
def audio(monkeypatch, tmp_path):
    """Upload a recording that FFmpeg cuts into as many pieces as there are replies."""
    state = SimpleNamespace(saved=[], replies=[], words=400, updates=[])
    source = tmp_path / 'call.mp3'
    source.write_bytes(b'audio')

    def split(path):
        pieces = []
        for number, _reply in enumerate(state.replies):
            piece = tmp_path / f'piece_{number}.wav'
            piece.write_bytes(b'piece')
            pieces.append(str(piece))
        return pieces

    def post(url, headers, files):
        body = state.replies.pop(0)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)

    monkeypatch.setattr(documents, 'get_settings', lambda: SETTINGS)
    monkeypatch.setattr(documents, 'get_chunk_size_config', lambda settings: {'transcript': {'value': state.words}})
    monkeypatch.setattr(documents, '_split_audio_file', split)
    monkeypatch.setattr(documents, 'AZURE_ENVIRONMENT', 'public')
    monkeypatch.setattr(documents.requests, 'post', post)
    monkeypatch.setattr(documents, 'save_chunks', lambda **fields: state.saved.append(fields))

    def run():
        documents.process_audio_document(
            document_id='d1', user_id='u1', temp_file_path=str(source), original_filename='call.mp3',
            update_callback=lambda **fields: state.updates.append(fields),
        )
        return [(chunk['page_number'], chunk['start_time'], chunk['page_text_content']) for chunk in state.saved]

    state.run = run
    return state


def test_times_are_counted_from_the_start_of_the_recording(audio):
    audio.words = 4
    audio.replies = [
        reply((1500, 'Good morning all.'), (4000, 'We start with sales.')),
        reply((250, 'Sales are up.'), (3661250, 'Thank you.')),
    ]
    assert audio.run() == [
        (1, '00:00:01.500', 'Good morning all.'),
        (2, '00:00:04.000', 'We start with sales.'),
        (3, '00:09:00.250', 'Sales are up.'),
        (4, '01:10:01.250', 'Thank you.'),
    ]


def test_a_chunk_ends_between_phrases_and_starts_with_its_first(audio):
    audio.words = 5
    audio.replies = [reply((0, 'one two'), (1000, 'three four'), (2000, 'five six'), (3000, 'a b c d e f g'))]
    assert audio.run() == [
        (1, '00:00:00.000', 'one two three four'), (2, '00:00:02.000', 'five six'),
        (3, '00:00:03.000', 'a b c d e'), (4, '00:00:03.000', 'f g'),
    ], 'A phrase longer than a chunk is cut, and its parts have its start.'


def test_a_reply_without_phrases_gives_text_without_times(audio):
    audio.words = 3
    audio.replies = [reply((0, 'one two three four'), with_phrases=False)]
    assert audio.run() == [(1, None, 'one two three'), (2, None, 'four')]


def test_a_silent_recording_is_one_empty_chunk_as_before(audio):
    audio.replies = [reply()]
    assert audio.run() == [(1, None, '')]


def test_the_speech_sdk_gives_the_same_times(audio, monkeypatch):
    """The path of the clouds without the fast transcription API."""
    sdk, spoken = documents.speechsdk, [[(15_000_000, 'Good morning.')], [(2_500_000, 'Goodbye.')]]

    class Signal:
        def connect(self, handler):
            self.handler = handler

        def disconnect_all(self):
            pass

    class Recognizer:
        def __init__(self, **_kwargs):
            self.recognized, self.session_stopped, self.canceled = Signal(), Signal(), Signal()

        def start_continuous_recognition(self):
            for offset, text in spoken.pop(0):
                self.recognized.handler(SimpleNamespace(result=SimpleNamespace(
                    reason=sdk.ResultReason.RecognizedSpeech, text=text, offset=offset)))
            self.session_stopped.handler(SimpleNamespace())

        def stop_continuous_recognition(self):
            pass

    monkeypatch.setattr(documents, 'AZURE_ENVIRONMENT', 'usgovernment')
    monkeypatch.setattr(documents, '_get_speech_config', lambda *_: object())
    monkeypatch.setattr(sdk, 'AudioConfig', lambda **_: object())
    monkeypatch.setattr(sdk, 'SpeechRecognizer', Recognizer)
    audio.words, audio.replies = 2, [None, None]
    assert audio.run() == [(1, '00:00:01.500', 'Good morning.'), (2, '00:09:00.250', 'Goodbye.')]


def test_dictation_still_gets_plain_texts(audio, tmp_path):
    path = tmp_path / 'dictated.wav'
    path.write_bytes(b'audio')
    audio.replies = [reply((0, 'Hello.'), (900, 'How are you?'))]
    texts = documents._transcribe_audio_with_fast_api(
        str(path), 'dictated.wav', 'audio/wav', SETTINGS, 'https://speech.example', 'en-US')
    assert texts == ['Hello. How are you?']


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
