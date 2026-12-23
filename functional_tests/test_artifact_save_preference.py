#!/usr/bin/env python3
# test_artifact_save_preference.py
"""
Functional test for the choice of saving generated files to the workspace.
Version: 1.0.372
Implemented in: 1.0.372

This test ensures that the choice accepts always, ask and never and nothing else, that someone who never
chose is asked every time, that saving it keeps other settings, and that both interfaces write the same key.
"""

import re
import sys
from pathlib import Path

import pytest

from test_v2_orchestration_start_mode_preference import settings_api  # noqa: F401 - the real settings route


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
V2 = ROOT / "application" / "v2_ui" / "src"
sys.path.insert(0, str(APP))

from functions_artifact_save_mode import (  # noqa: E402
    ARTIFACT_SAVE_MODES, ARTIFACT_SAVE_MODE_SETTING, is_artifact_save_mode, read_artifact_save_mode,
)


@pytest.mark.parametrize("settings", [None, {}, {ARTIFACT_SAVE_MODE_SETTING: None}, {ARTIFACT_SAVE_MODE_SETTING: "ALWAYS"}])
def test_someone_who_never_chose_is_asked_every_time(settings):
    assert read_artifact_save_mode(settings) == "ask"


@pytest.mark.parametrize("mode", ARTIFACT_SAVE_MODES)
def test_each_choice_is_stored_beside_the_other_settings(settings_api, mode):  # noqa: F811
    client, _state = settings_api
    assert client("POST", {"settings": {ARTIFACT_SAVE_MODE_SETTING: mode}}).status_code == 200
    stored = client().get_json()["settings"]
    assert stored == {"darkModeEnabled": True, ARTIFACT_SAVE_MODE_SETTING: mode}
    assert read_artifact_save_mode(stored) == mode


@pytest.mark.parametrize("value", ["", "Always", "on", None, True, 1])
def test_anything_else_rejects_the_whole_update(settings_api, value):  # noqa: F811
    client, state = settings_api
    response = client("POST", {"settings": {ARTIFACT_SAVE_MODE_SETTING: value, "darkModeEnabled": False}})
    assert response.status_code == 400
    assert not state["writes"]


@pytest.mark.parametrize("value", [[], {}, ["always"]])
def test_a_value_that_is_not_text_is_not_a_choice(value):
    assert is_artifact_save_mode(value) is False


def test_both_interfaces_offer_the_same_three_choices_under_the_same_key():
    shared = (V2 / "lib" / "artifactSaveMode.ts").read_text(encoding="utf-8")
    modes = re.search(r"ARTIFACT_SAVE_MODES: readonly ArtifactSaveMode\[\] = \[(.*?)\]", shared).group(1)
    assert set(re.findall(r"'(\w+)'", modes)) == set(ARTIFACT_SAVE_MODES)
    settings = (V2 / "lib" / "userSettings.ts").read_text(encoding="utf-8")
    writable = re.search(r"WRITABLE_USER_SETTING_KEYS = \[(.*?)\] as const", settings, re.DOTALL).group(1)
    assert f"'{ARTIFACT_SAVE_MODE_SETTING}'" in writable

    select = (APP / "templates" / "_artifact_save_mode_select.html").read_text(encoding="utf-8")
    assert set(re.findall(r'<option value="(\w+)"', select)) == set(ARTIFACT_SAVE_MODES)
    script = (APP / "static" / "js" / "artifact-save-preference.js").read_text(encoding="utf-8")
    assert f"const SETTING_KEY = '{ARTIFACT_SAVE_MODE_SETTING}';" in script
    for page in ("profile.html", "workspace.html"):
        template = (APP / "templates" / page).read_text(encoding="utf-8")
        assert "{% include '_artifact_save_mode_select.html' %}" in template and "js/artifact-save-preference.js" in template


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
