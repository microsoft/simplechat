#!/usr/bin/env python3
# test_random_uuid_plain_http_fallback.py
"""
Functional test for random ids on a plain-HTTP host.
Version: 1.0.336
Implemented in: 1.0.336

This test ensures that sending a chat message does not depend on
`crypto.randomUUID`, which browsers offer only in secure contexts (HTTPS and
localhost). On any other plain-HTTP host the V2 chat and the classic chat threw
"crypto.randomUUID is not a function" when they sent, retried or edited a
message, and the classic agent editors threw when they saved a new agent.

It runs the two shared helpers, `application/v2_ui/src/lib/randomUuid.ts` and
`randomUuid` in `static/js/chat/chat-utils.js`, in Node with `randomUUID`
removed and checks they still return version 4 UUIDs, and it checks that every
file in the V2 source and the classic scripts that calls `randomUUID()` directly
also tests whether it exists.
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
V2_SOURCE = ROOT / "application" / "v2_ui" / "src"
CLASSIC_SCRIPTS = ROOT / "application" / "single_app" / "static" / "js"
V2_HELPER = V2_SOURCE / "lib" / "randomUuid.ts"
CLASSIC_HELPER = CLASSIC_SCRIPTS / "chat" / "chat-utils.js"

UUID_V4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
DIRECT_CALL = re.compile(r"\.randomUUID\(\)")
# A file that calls randomUUID() directly must check that it exists first.
EXISTENCE_CHECK = re.compile(
    r"typeof\s+[\w.?]*randomUUID\s*===\s*['\"]function['\"]"
    r"|\?\.randomUUID\b(?!\()"
    r"|['\"]randomUUID['\"]\s+in\b"
    r"|&&\s*[\w.]+\.randomUUID\b(?!\()"
)

# The files whose send, retry, edit and save paths called randomUUID() unguarded before 1.0.336.
V2_CALLERS = (
    "stores/chatStore.ts",
    "lib/endpoints.ts",
    "lib/chatRetryAttempts.ts",
    "lib/actionRecovery.ts",
    "components/chat/UserInputCards.tsx",
)
CLASSIC_CALLERS = (
    "chat/chat-streaming.js",
    "chat/chat-retry.js",
    "chat/chat-action-recovery.js",
    "agent_modal_stepper.js",
    "workspace/group_agents.js",
)

NODE_PROBE = r"""
const target = process.argv[1];
const crypto = globalThis.crypto;
Object.defineProperty(globalThis, 'crypto', {
    configurable: true,
    value: { getRandomValues: (bytes) => crypto.getRandomValues(bytes) },
});
const { randomUuid } = await import(target);
const ids = Array.from({ length: 50 }, () => randomUuid());
Object.defineProperty(globalThis, 'crypto', { configurable: true, value: crypto });
const secure = randomUuid();
console.log(JSON.stringify({ ids, secure }));
"""


def _run_helper(path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed")
    result = subprocess.run(
        [node, "--input-type=module", "-e", NODE_PROBE, path.as_uri()],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def _check_helper(path):
    output = _run_helper(path)
    assert all(UUID_V4.match(value) for value in output["ids"]), output["ids"][:3]
    assert len(set(output["ids"])) == len(output["ids"]), "the fallback repeated an id"
    assert UUID_V4.match(output["secure"]), output["secure"]


def test_v2_helper_returns_uuids_without_random_uuid():
    """The V2 helper builds a version 4 UUID from getRandomValues when randomUUID is missing."""
    _check_helper(V2_HELPER)


def test_classic_helper_returns_uuids_without_random_uuid():
    """The classic chat helper does the same."""
    _check_helper(CLASSIC_HELPER)


def test_send_paths_use_the_helpers():
    """The files that threw on a plain-HTTP host import the helper and call randomUUID() no more."""
    for relative in V2_CALLERS:
        text = (V2_SOURCE / relative).read_text(encoding="utf-8")
        assert "randomUuid" in text and "/randomUuid'" in text, relative
        assert not DIRECT_CALL.search(text), relative
    for relative in CLASSIC_CALLERS:
        text = (CLASSIC_SCRIPTS / relative).read_text(encoding="utf-8")
        assert re.search(r"import \{[^}]*\brandomUuid\b[^}]*\} from ['\"][./]+(chat/)?chat-utils\.js['\"]", text), relative
        assert not DIRECT_CALL.search(text), relative


def test_no_unguarded_random_uuid_calls():
    """Every other file that calls randomUUID() directly checks that it exists."""
    unguarded = []
    sources = [
        *V2_SOURCE.rglob("*.ts"),
        *V2_SOURCE.rglob("*.tsx"),
        *(path for path in CLASSIC_SCRIPTS.rglob("*.js") if ".min." not in path.name),
    ]
    for path in sources:
        text = path.read_text(encoding="utf-8", errors="replace")
        if DIRECT_CALL.search(text) and not EXISTENCE_CHECK.search(text):
            unguarded.append(path.relative_to(ROOT).as_posix())
    assert not unguarded, (
        "These files call randomUUID() without checking that it exists; it is missing on "
        f"plain-HTTP hosts. Use randomUuid from lib/randomUuid.ts or chat/chat-utils.js: {unguarded}"
    )


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
