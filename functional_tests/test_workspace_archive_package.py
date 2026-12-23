#!/usr/bin/env python3
# test_workspace_archive_package.py
"""
Functional test for the workspace archive package format.
Version: 1.0.392
Implemented in: 1.0.392

This test ensures that a package can't be sealed while anything is unfinished, that verification
finds every changed, missing and added file, that ids and file names can't leave their folder, and
that the seal can be checked with standard tools.
"""

import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

import functions_workspace_archive_package as package


def build(outcomes=("written",), content=None):
    content = content if content is not None else {"documents/a/original.txt": b"evidence", "prompts/prompts.json": b"[]\n"}
    items = [
        {"kind": "documents", "source_id": f"d{index}", "outcome": outcome, "reason": "why"}
        for index, outcome in enumerate(outcomes)
    ]
    manifest = package.build_manifest(
        archive={"id": "a1"}, group={"id": "g1"}, sections=["prompts", "documents"], items=items,
        files=[package.file_entry(path, *package.hash_chunks([data])) for path, data in content.items()],
        built_with={"version": "1"},
    )
    stored = {**content, package.MANIFEST_PATH: package.json_bytes(manifest)}
    stored[package.SEAL_PATH] = package.seal_line(hashlib.sha256(stored[package.MANIFEST_PATH]).hexdigest())
    return stored


def verify(stored, **options):
    def read(path):
        if path not in stored:
            raise FileNotFoundError(path)
        yield stored[path]
    return package.verify_package(read, lambda: list(stored), **options)


def codes(result):
    return [(problem["code"], problem["path"]) for problem in result["problems"]]


def test_a_sealed_package_is_verified():
    stored = build()
    result = verify(stored)
    assert result["verified"] is True and result["files_checked"] == 2 and result["bytes_checked"] == 11
    assert verify(stored, expected_manifest_sha256=result["manifest_sha256"])["verified"] is True
    # The seal is a line that ``sha256sum -c manifest.sha256`` reads.
    assert stored["manifest.sha256"] == f"{result['manifest_sha256']}  manifest.json\n".encode()


@pytest.mark.parametrize("change, expected", [
    (lambda s: s.update({"documents/a/original.txt": b"evidencE"}), ("hash_mismatch", "documents/a/original.txt")),
    (lambda s: s.pop("prompts/prompts.json"), ("missing", "prompts/prompts.json")),
    (lambda s: s.update({"documents/planted.txt": b"x"}), ("not_in_manifest", "documents/planted.txt")),
    (lambda s: s.pop("manifest.sha256"), ("not_sealed", "manifest.sha256")),
    (lambda s: s.update({"manifest.sha256": b"abc"}), ("seal_unreadable", "manifest.sha256")),
    (lambda s: s.pop("manifest.json"), ("missing", "manifest.json")),
    (lambda s: s.update({"manifest.json": s["manifest.json"] + b" "}), ("hash_mismatch", "manifest.json")),
])
def test_every_change_is_found(change, expected):
    stored = build()
    change(stored)
    result = verify(stored)
    assert result["verified"] is False and codes(result) == [expected]


def test_a_package_that_was_rebuilt_with_its_own_seal_is_not_the_recorded_one():
    recorded = verify(build())["manifest_sha256"]
    forged = build(content={"documents/a/original.txt": b"other"})
    assert verify(forged)["verified"] is True
    assert codes(verify(forged, expected_manifest_sha256=recorded)) == [("not_the_recorded_package", "manifest.json")]


def test_the_check_before_sealing_needs_the_known_manifest():
    stored = build()
    recorded = verify(stored)["manifest_sha256"]
    del stored["manifest.sha256"]
    assert verify(stored, expected_manifest_sha256=recorded, sealed=False)["verified"] is True
    assert codes(verify(stored, expected_manifest_sha256="0" * 64, sealed=False)) == [("not_the_recorded_package", "manifest.json")]
    with pytest.raises(ValueError):
        verify(stored, sealed=False)


def test_a_storage_error_is_not_reported_as_a_bad_package():
    stored = build()

    def read(path):
        if path == "prompts/prompts.json":
            raise TimeoutError()
        yield stored[path]
    with pytest.raises(TimeoutError):
        package.verify_package(read, lambda: list(stored))


@pytest.mark.parametrize("outcome", ["failed", "", "unknown"])
def test_an_unfinished_item_stops_the_manifest(outcome):
    with pytest.raises(package.PackageNotSealableError):
        build(outcomes=("written", outcome))


def test_two_items_can_not_write_one_file_or_the_manifest():
    entry = package.file_entry("a", "0" * 64, 1)
    for files in ([entry, entry], [package.file_entry("manifest.json", "0" * 64, 1)], [package.file_entry("manifest.sha256", "0" * 64, 1)]):
        with pytest.raises(package.PackageNotSealableError):
            package.build_manifest(archive={}, group={}, sections=[], items=[], files=files, built_with={})


def test_gaps_are_named_and_what_was_never_there_is_not_a_gap():
    complete = json.loads(build(outcomes=("written", "absent"))["manifest.json"])
    assert complete["completeness"] == "complete" and complete["gaps"] == []
    gaps = json.loads(build(outcomes=("written", "gap"))["manifest.json"])
    assert gaps["completeness"] == "gaps" and gaps["gaps"] == [{"kind": "documents", "id": "d1", "reason": "why"}]
    assert gaps["item_counts"] == {"documents": {"written": 1, "gap": 1}}


def test_ids_and_names_stay_in_their_folder():
    assert package.safe_segment("0f-A_1.b") == "0f-A_1.b"
    for value in ("..", ".", "a/b", "a\\b", "", None, "a" * 200, "a\n", ".hidden"):
        segment = package.safe_segment(value)
        assert segment.startswith("id-") and len(segment) == 67
    assert package.stored_file_name("Report Final.PDF") == "original.pdf"
    for name in ("noextension", "x./../y", ".bashrc", "", None, "a.b c", "a.tar/evil"):
        assert package.stored_file_name(name) == "original"


def test_the_same_data_gives_the_same_bytes():
    assert package.json_bytes({"b": 1, "a": "é"}) == package.json_bytes({"a": "é", "b": 1})
    assert package.json_line({"b": 1, "a": 2}) == b'{"a":2,"b":1}\n'


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
