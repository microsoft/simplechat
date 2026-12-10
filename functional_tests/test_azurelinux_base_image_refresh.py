#!/usr/bin/env python3
# test_azurelinux_base_image_refresh.py
"""
Functional test for the scheduled Azure Linux base image refresh.
Version: 1.0.170
Implemented in: 1.0.170

This test ensures that scripts/refresh_azurelinux_base_images.py selects the
newest Azure Linux 3.0 release that is at least 14 days old, keeps the Python
builder and runtime images on one release, never downgrades a newer pin held
under a security exception, retires that exception once the release is 14 days
old, rewrites every recorded pin consistently, and that the workflow running it
meets the repository's pin audit.
"""

import importlib.util
import json
import os
from pathlib import Path
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

ROOT = Path(__file__).resolve().parents[1]


def load_module(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


refresh = load_module("refresh_azurelinux_base_images", "scripts/refresh_azurelinux_base_images.py")
audit = load_module("dependency_pin_audit_for_refresh", "scripts/check_dependency_pins.py")

NOW = refresh.parse_time("2026-12-09T23:00:00Z")
LIST = "application/vnd.docker.distribution.manifest.list.v2+json"


def digest(seed):
    return "sha256:" + (seed * 64)[:64]


def tag(name, published, seed, modified=None, manifest_type=LIST):
    return {
        "name": name, "digest": digest(seed), "manifestType": manifest_type,
        "createdDate": published + ".0000000+00:00",
        "lastModifiedDate": (modified or published) + ".0000000+00:00",
    }


def catalogs():
    return {
        refresh.BASE_PYTHON: [
            tag("3", "2026-12-09T17:22:37", "0"),
            tag("3.12.16-1-azl3.0.20261028", "2026-10-29T14:10:14", "1"),
            tag("3.12.16-2-azl3.0.20261120", "2026-11-20T13:22:23", "2", modified="2026-11-22T17:47:59"),
            tag("3.12.16-2-azl3.0.20261120-amd64", "2026-11-22T17:47:50", "3"),
            tag("3.12.16-2-azl3.0.20261128", "2026-12-02T15:01:20", "4"),
            tag("3.13.1-1-azl3.0.20261120", "2026-11-21T00:00:00", "5"),
        ],
        refresh.DISTROLESS_PYTHON: [
            tag("3.12.16-1-azl3.0.20261028", "2026-10-29T14:10:46", "6"),
            tag("3.12.16-2-azl3.0.20261120", "2026-11-22T17:48:29", "7"),
            tag("3.12.16-2-azl3.0.20261128", "2026-12-02T15:01:48", "8"),
        ],
        refresh.BASE_NODEJS: [
            tag("24.22.3-1-azl3.0.20261116", "2026-11-17T02:53:36", "9"),
            tag("24.22.3-2-azl3.0.20261120", "2026-11-22T17:58:59", "a"),
            tag("24.23.0-1-azl3.0.20261207", "2026-12-09T17:35:50", "b"),
            tag("26.1.0-1-azl3.0.20261101", "2026-11-02T00:00:00", "c"),
        ],
    }


def reference(repository, name, seed):
    return f"mcr.microsoft.com/{repository}:{name}@{digest(seed)}"


OLD_PYTHON = reference(refresh.BASE_PYTHON, "3.12.16-1-azl3.0.20261028", "1")
OLD_DISTROLESS = reference(refresh.DISTROLESS_PYTHON, "3.12.16-1-azl3.0.20261028", "6")
OLD_NODE = reference(refresh.BASE_NODEJS, "24.22.3-1-azl3.0.20261116", "9")


def make_repo(root, python=OLD_PYTHON, distroless=OLD_DISTROLESS, node=OLD_NODE,
              exception=None, lock_selected="2026-11-19T12:15:27+00:00", lock_exception=None):
    files = {
        refresh.APP_DOCKERFILE: f"FROM {node} AS v2uibuilder\nFROM {python} AS builder\nFROM {distroless}\n",
        refresh.MAP_DOCKERFILE: f"FROM {python} AS builder\nFROM {distroless}\n",
        refresh.RPM_LOCK_SCRIPT: f'ROOT = None\nBASE_IMAGE = "{python}"\n',
        ".github/workflows/x.yml": "python-version: '3.12.12'\n",
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    selections = []
    for ref, released in ((python, "2026-10-29T14:10:14Z"), (distroless, "2026-10-29T14:10:46Z"), (node, None)):
        entry = {"reference": ref, "file": refresh.APP_DOCKERFILE, "source": "https://example.invalid/catalog"}
        if released:
            entry["released_at"] = released
        else:
            entry["inherited_from"] = {"commit": "a" * 40, "reference": ref.split("@")[0]}
        if exception:
            entry["released_at"] = exception
            entry.pop("inherited_from", None)
            entry["security_exception"] = {
                "advisory": "Test advisory", "approved_by": "Owner",
                "approved_at": "2026-12-09", "reason": "Test",
            }
        selections.append(entry)
    selections.append({
        "reference": "3.12.12", "file": ".github/workflows/x.yml",
        "released_at": "2025-10-09T23:59:59Z", "source": "https://www.python.org/",
    })
    (root / refresh.SELECTIONS).write_text(json.dumps(
        {"selected_at": "2026-11-19T12:15:27Z", "minimum_age_days": 14, "selections": selections}, indent=4,
    ), encoding="utf-8")
    lock = {"base_image": python, "selected_at": lock_selected, "minimum_age_days": 14,
            "profiles": {"common": [{"name": "curl"}], "chromium": [{"name": "nss"}]}}
    if lock_exception:
        lock["security_exception"] = lock_exception
    (root / refresh.RPM_LOCK).parent.mkdir(parents=True, exist_ok=True)
    (root / refresh.RPM_LOCK).write_text(json.dumps(lock, indent=2), encoding="utf-8")
    return root


def test_selects_newest_release_at_least_fourteen_days_old(tmp_path):
    plan = refresh.build_plan(make_repo(tmp_path), catalogs(), NOW)
    # 20261128 and 20261207 are younger than 14 days; arch-suffixed, alias and other-line tags are ignored.
    assert {name: tag.name for name, tag in plan.updates.items()} == {
        refresh.BASE_PYTHON: "3.12.16-2-azl3.0.20261120",
        refresh.DISTROLESS_PYTHON: "3.12.16-2-azl3.0.20261120",
        refresh.BASE_NODEJS: "24.22.3-2-azl3.0.20261120",
    }
    assert plan.updates[refresh.BASE_PYTHON].digest == digest("2")
    assert plan.regenerate_rpm_lock and plan.rpm_reasons == ["the builder image moved"]


def test_a_re_pushed_tag_is_dated_from_its_latest_push(tmp_path):
    plan = refresh.build_plan(make_repo(tmp_path), catalogs(), refresh.parse_time("2026-12-05T00:00:00Z"))
    # Created 2026-11-20 but re-pushed 2026-11-22: not yet 14 days old on 2026-12-05.
    assert refresh.BASE_PYTHON not in plan.updates
    assert plan.selected[refresh.BASE_PYTHON].name == "3.12.16-1-azl3.0.20261028"


def test_python_builder_and_runtime_move_only_together(tmp_path):
    data = catalogs()
    data[refresh.DISTROLESS_PYTHON] = [t for t in data[refresh.DISTROLESS_PYTHON] if "20261120" not in t["name"]]
    plan = refresh.build_plan(make_repo(tmp_path), data, NOW)
    assert refresh.BASE_PYTHON not in plan.updates and refresh.DISTROLESS_PYTHON not in plan.updates
    assert refresh.BASE_NODEJS in plan.updates
    assert not plan.regenerate_rpm_lock


def test_apply_rewrites_every_recorded_pin(tmp_path):
    root = make_repo(tmp_path)
    plan = refresh.build_plan(root, catalogs(), NOW)
    changed = refresh.apply_plan(root, plan)
    assert set(changed) == {refresh.APP_DOCKERFILE, refresh.MAP_DOCKERFILE, refresh.RPM_LOCK_SCRIPT, refresh.SELECTIONS}
    new_python = plan.updates[refresh.BASE_PYTHON].reference
    for name in (refresh.APP_DOCKERFILE, refresh.MAP_DOCKERFILE):
        text = (root / name).read_text(encoding="utf-8")
        assert new_python in text and OLD_PYTHON not in text and OLD_DISTROLESS not in text
    assert f'BASE_IMAGE = "{new_python}"' in (root / refresh.RPM_LOCK_SCRIPT).read_text(encoding="utf-8")
    evidence = json.loads((root / refresh.SELECTIONS).read_text(encoding="utf-8"))
    assert evidence["selected_at"] == "2026-12-09T23:00:00Z"
    node = next(e for e in evidence["selections"] if refresh.BASE_NODEJS in e["reference"])
    assert node == {
        "reference": plan.updates[refresh.BASE_NODEJS].reference, "file": refresh.APP_DOCKERFILE,
        "released_at": "2026-11-22T17:58:59Z",
        "source": "https://mcr.microsoft.com/api/v1/catalog/azurelinux/base/nodejs/tags?reg=mar",
    }
    # The repository's own audit accepts the rewritten evidence: synced references, 14-day ages.
    assert audit.audit_selections(root) == []


def test_newer_pin_under_security_exception_is_never_downgraded(tmp_path):
    root = make_repo(
        tmp_path,
        python=reference(refresh.BASE_PYTHON, "3.12.16-2-azl3.0.20261207", "d"),
        distroless=reference(refresh.DISTROLESS_PYTHON, "3.12.16-2-azl3.0.20261207", "e"),
        node=reference(refresh.BASE_NODEJS, "24.23.0-1-azl3.0.20261207", "b"),
        exception="2026-12-09T17:22:37Z",
        lock_selected="2026-12-09T21:17:18+00:00",
        lock_exception={"advisory": "Test", "approved_by": "Owner", "approved_at": "2026-12-09", "reason": "Test"},
    )
    plan = refresh.build_plan(root, catalogs(), NOW)
    assert not plan.updates and not plan.changed and not plan.regenerate_rpm_lock
    assert [name for name, _ in plan.kept_exceptions] == list(refresh.REPOSITORIES)
    assert refresh.format_time(plan.rpm_exception_until) == "2026-12-23T21:17:18Z"
    assert refresh.apply_plan(root, plan) == []
    assert "keep (pin is newer than the 14-day window)" in refresh.describe(plan)


def test_security_exception_is_retired_once_the_release_is_fourteen_days_old(tmp_path):
    root = make_repo(
        tmp_path,
        python=reference(refresh.BASE_PYTHON, "3.12.16-2-azl3.0.20261207", "d"),
        distroless=reference(refresh.DISTROLESS_PYTHON, "3.12.16-2-azl3.0.20261207", "e"),
        node=reference(refresh.BASE_NODEJS, "24.23.0-1-azl3.0.20261207", "b"),
        exception="2026-12-09T17:22:37Z",
        lock_selected="2026-12-09T21:17:18+00:00",
        lock_exception={"advisory": "Test", "approved_by": "Owner", "approved_at": "2026-12-09", "reason": "Test"},
    )
    later = refresh.parse_time("2026-12-24T00:00:00Z")
    plan = refresh.build_plan(root, catalogs(), later)
    assert not plan.updates and plan.changed
    assert plan.expired_exceptions == list(refresh.REPOSITORIES)
    assert plan.rpm_reasons == ["the lock's security exception is past the 14-day minimum"]
    assert refresh.apply_plan(root, plan) == [refresh.SELECTIONS]
    evidence = json.loads((root / refresh.SELECTIONS).read_text(encoding="utf-8"))
    assert not any("security_exception" in entry for entry in evidence["selections"])
    assert audit.audit_selections(root) == []


def test_stale_rpm_lock_is_refreshed_without_an_image_change(tmp_path):
    root = make_repo(tmp_path, lock_selected="2026-11-01T00:00:00+00:00")
    data = catalogs()
    for name in refresh.REPOSITORIES:
        data[name] = [t for t in data[name] if "20261120" not in t["name"]]
    plan = refresh.build_plan(root, data, NOW)
    assert not plan.changed
    assert plan.rpm_reasons == ["the lock was resolved 38 days ago"]
    assert "RPM lock refresh only" in refresh.describe(plan)


def test_rpm_lock_change_ignores_a_new_resolution_time(tmp_path):
    old = {"base_image": "x", "selected_at": "2026-11-19", "minimum_age_days": 14, "profiles": {"common": [1]}}
    (tmp_path / "old.json").write_text(json.dumps(old), encoding="utf-8")
    (tmp_path / "same.json").write_text(json.dumps(dict(old, selected_at="2026-12-09")), encoding="utf-8")
    (tmp_path / "new.json").write_text(json.dumps(dict(old, profiles={"common": [2]})), encoding="utf-8")
    assert not refresh.rpm_lock_changed(tmp_path / "old.json", tmp_path / "same.json")
    assert refresh.rpm_lock_changed(tmp_path / "old.json", tmp_path / "new.json")


def test_command_line_dry_run_writes_nothing_and_reports_outputs(tmp_path):
    root = make_repo(tmp_path / "repo")
    catalog_dir = tmp_path / "catalogs"
    catalog_dir.mkdir()
    for name, records in catalogs().items():
        (catalog_dir / (name.replace("/", "_") + ".json")).write_text(json.dumps(records), encoding="utf-8")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    output = tmp_path / "github_output"
    assert refresh.main([
        "--dry-run", "--root", str(root), "--catalog-dir", str(catalog_dir),
        "--now", "2026-12-09T23:00:00Z", "--github-output", str(output),
    ]) == 0
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
    values = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
    assert values["changed"] == "true" and values["regenerate_rpm_lock"] == "true"
    assert values["builder_image"].endswith("3.12.16-2-azl3.0.20261120@" + digest("2"))


def test_workflow_is_scheduled_pinned_and_targets_development():
    path = ".github/workflows/refresh-azurelinux-base-images.yml"
    source = (ROOT / path).read_text(encoding="utf-8")
    assert audit.audit_workflow(path, source) == []
    for needed in ("schedule:", "workflow_dispatch:", "--base Development", "runs-on: ubuntu-24.04",
                   "scripts/lock_azurelinux_packages.py", "INSTALL_PLAYWRIGHT_CHROMIUM=true",
                   "INSTALL_PLAYWRIGHT_CHROMIUM=false", "functional_tests/test_dependency_pin_audit.py",
                   "check_dependency_pins.py", "/workspace"):
        assert needed in source, needed


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
