# Config Unused `glob` and `ffmpeg` Imports Fix

**Version:** 1.0.185

## Issue

On the Development to Staging pull request (#2184), CodeQL raised two `py/unused-import` alerts in `config.py` that are not open on Staging:

- "Import of 'ffmpeg_py' is not used" (`import ffmpeg as ffmpeg_py`)
- "Import of 'glob' is not used" (`import glob`)

## Root Cause

`config.py` imported both modules for other modules. Only `functions_documents.py` used them, through `from config import *`, in its audio split helper: `ffmpeg_py` segments the audio into WAV files, and `glob.glob` collects the segments. Nothing in `config.py` itself used either name. CodeQL reported them after 1.0.181 changed `config.py`. That fix moved `jwt` and `pandas` out of `config.py` for the same reason.

## Technical Details

### Files Modified

- `application/single_app/config.py`: drops `import ffmpeg as ffmpeg_py` and `import glob`, and is now at version 1.0.185.
- `application/single_app/functions_documents.py`: imports `glob` and `ffmpeg as ffmpeg_py` directly.
- `functional_tests/cosmos_response_boundaries.json`: 45 `functions_documents.py` owners have a new `module_sha256`. Each owner's own boundary digest, points and queries are unchanged, so their reviews are kept, each with a 1.0.185 re-review note.

### Behavior Kept

`config.py` still imports `ffmpeg_binaries as ffmpeg_bin` and runs `ffmpeg_bin.init()` at import. `init()` only sets that package's binary path globals. ffmpeg-python looks up the `ffmpeg` command when a command runs, not at import, so it makes no difference that `functions_documents.py` now imports `ffmpeg` before it imports `config`.

No other module in `application/single_app` uses `glob` or `ffmpeg_py` without importing it itself.

## Validation

- `test_audio_ffmpeg_fallback.py`: 8 passed.
- `test_document_chunk_bookkeeping.py`: 152 passed.
- `test_python_syntax_check_workflow_scope.py`: 3 passed.
- `check_cosmos_response_boundaries.py`: 0 review gaps, and `--run-contracts` passes.
- A syntax-tree check of both files: `config.py` no longer binds `glob` or `ffmpeg_py` but still binds `ffmpeg_bin`. `functions_documents.py` binds both names it uses.

| | Before | After |
|---|---|---|
| `glob`, `ffmpeg_py` in `config.py` | imported, unused (2 CodeQL alerts) | not imported |
| `glob`, `ffmpeg_py` in `functions_documents.py` | taken from `from config import *` | imported directly |
| `ffmpeg_bin.init()` | runs when `config.py` is imported | unchanged |
