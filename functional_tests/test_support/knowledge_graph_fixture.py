# knowledge_graph_fixture.py
"""
Run the V2 knowledge graph's TypeScript from Python tests.

`build_graph` returns a made-up graph from the V2 interface's own seeded generator
(application/v2_ui/src/lib/knowledgeGraphFixtures.ts), so the browser tests, the logic tests and
the development-only switch all use one set of data and none of them can drift from the others.
"""

import functools
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


V2_DIR = Path(__file__).resolve().parents[2] / "application" / "v2_ui"
GENERATOR = V2_DIR / "src" / "lib" / "knowledgeGraphFixtures.ts"


def run_typescript(entry, *, timeout=120):
    """Bundle one TypeScript file with the V2 toolchain and run it in Node."""
    esbuild = V2_DIR / "node_modules" / ".bin" / ("esbuild.cmd" if sys.platform == "win32" else "esbuild")
    if not esbuild.is_file():
        raise AssertionError("The V2 toolchain is missing; run npm ci in application/v2_ui.")
    # Inside node_modules, so the packages the bundle leaves external still resolve.
    handle, name = tempfile.mkstemp(prefix=".cache-knowledge-graph-", suffix=".mjs", dir=V2_DIR / "node_modules")
    os.close(handle)
    bundle = Path(name)
    try:
        subprocess.run(
            [
                str(esbuild), str(entry), "--bundle", "--platform=node", "--format=esm", "--packages=external",
                "--define:import.meta.env={}", f"--outfile={bundle}", "--allow-overwrite", "--log-level=error",
            ],
            cwd=V2_DIR, check=True, timeout=timeout,
        )
        return subprocess.run(
            ["node", str(bundle)], cwd=V2_DIR, capture_output=True, text=True, encoding="utf-8",
            check=False, timeout=timeout,
        )
    finally:
        bundle.unlink(missing_ok=True)


@functools.lru_cache(maxsize=None)
def _graph_json(nodes, building):
    handle, name = tempfile.mkstemp(suffix=".ts")
    entry = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(
                f"import {{ buildKnowledgeGraphFixture }} from {json.dumps(GENERATOR.as_posix())};\n"
                "process.stdout.write(JSON.stringify(buildKnowledgeGraphFixture("
                f"{{ nodes: {int(nodes)}, building: {json.dumps(bool(building))} }})));\n"
            )
        result = run_typescript(entry)
    finally:
        entry.unlink(missing_ok=True)
    if result.returncode:
        raise AssertionError(f"The knowledge graph generator failed:\n{result.stderr}")
    return result.stdout


def build_graph(nodes=320, building=False):
    """A fresh copy of the generated graph: status, schema, nodes, edges, versions and documents."""
    return json.loads(_graph_json(nodes, building))
