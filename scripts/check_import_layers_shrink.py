# check_import_layers_shrink.py
"""Fail when functional_tests/import_layers.json gains an allowed import link.

Version: 1.0.214
Implemented in: 1.0.214

import_layers.json gives every module of application/single_app a band and lists
the imports that break the layering today: links that point to a higher band or
close a cycle (allowed_links), star-imported modules without __all__
(star_targets_without_all), and modules that call import_module with a computed
name (loaders). These lists may only shrink: a change that needs a new upward
import moves the code down, passes it in as an argument, or registers it once at
startup instead of listing it (docs/explanation/features/IMPORT_LAYERING_GUARD.md).
This compares the lists on the current checkout with those at a base git revision
and reports every entry that is new. Bands of modules are not compared: the guard
test itself fails when a band change makes an import point upward.

Usage (from the repository root):

    python scripts/check_import_layers_shrink.py --base origin/Development
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
LAYERS_PATH = "functional_tests/import_layers.json"
SHRINK_ONLY = ("allowed_links", "star_targets_without_all", "loaders")


def entries(text):
    """The shrink-only entries of the file's text, as (list name, entry) pairs."""
    if not text.strip():
        return set()
    layers = json.loads(text)
    found = set()
    for key in SHRINK_ONLY:
        for entry in layers.get(key, []):
            found.add((key, " -> ".join(entry) if isinstance(entry, list) else entry))
    return found


def text_at(revision):
    """The file's text at ``revision``, or an empty string where it does not exist."""
    result = subprocess.run(
        ["git", "show", f"{revision}:{LAYERS_PATH}"], cwd=REPO_ROOT,
        capture_output=True, text=True, encoding="utf-8",
    )
    if result.returncode != 0:
        if "does not exist" in result.stderr or "exists on disk, but not in" in result.stderr:
            return ""
        raise SystemExit(f"git show {revision}:{LAYERS_PATH} failed: {result.stderr.strip()}")
    return result.stdout


def new_entries(base_text, current_text):
    """Entries the current file has and the base file does not, sorted.

    Where the base has no file yet, nothing is new: the change that adds the file
    sets the starting lists.
    """
    if not base_text.strip():
        return []
    return sorted(entries(current_text) - entries(base_text))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, help="git revision to compare against")
    args = parser.parse_args(argv)

    current_path = REPO_ROOT / LAYERS_PATH
    current_text = current_path.read_text(encoding="utf-8") if current_path.is_file() else ""
    base_text = text_at(args.base)
    added = new_entries(base_text, current_text)
    removed = len(entries(base_text) - entries(current_text))
    if added:
        print(f"{LAYERS_PATH} gained {len(added)} entr{'y' if len(added) == 1 else 'ies'}. "
              "These lists can only shrink: move the code down, pass it in as an argument, "
              "or register it once at startup, instead of listing the import.")
        for key, entry in added:
            print(f"  + {key}: {entry}")
        return 1
    print(f"{LAYERS_PATH}: no new entries ({removed} removed compared with {args.base}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
