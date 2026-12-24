# workspace_agreement.py
"""Test-arrangement fixture for a group's workspace agreement.

Version: 1.0.440
Implemented in: 1.0.440

It adds the agreement's three routes to the group settings fixture and keeps the page's
``agreement`` state in step with them. ``functional_tests/test_workspace_agreement.py`` checks that
``agreement_answer`` has the same shape as the server's.
"""

import copy
import json

import pytest

from ui_tests.fixtures.group_settings import GroupSettingsFixture

AGREEMENT_PATH = "/api/groups/group-a/agreement"


def agreement_answer(role="Owner", *, text="Use it **only** for this case.", version=1, accepted=False):
    answer = {
        "group_id": "group-a", "group_name": "Group A",
        "agreement": {
            "version": version, "text": text, "text_sha256": f"sha-{version}", "ask_on": ["open", "upload", "chat"],
            "accepted": accepted, "disclosures": [],
        },
        "changed_at": "2026-12-20T15:00:00+00:00", "required": False, "can_edit": role == "Owner", "edit_refusal": None if role == "Owner" else "group_owner_required",
    }
    if role == "Owner":
        answer["editor"] = {
            "enabled": True, "version": version, "text": text, "ask_on": ["open", "upload", "chat"],
            "text_max_length": 20000, "added": [],
        }
        answer["revision"] = f"rev-{version}"
    return answer


class WorkspaceAgreementFixture(GroupSettingsFixture):
    def __init__(self, page):
        self.accepts = []
        self.saves = []
        # Each refusal answers one write and replaces what the server holds, as another person's change does.
        self.refusals = []
        super().__init__(page)
        self.arrange()

    def arrange(self, role="Owner", **values):
        self.role = role
        self.answer = agreement_answer(role, **values)
        self.configure("group-a", role=role)
        self._state()

    def _state(self):
        applies = self.answer["agreement"]
        self.groups["group-a"]["agreement"] = {
            "applies": applies is not None, "needed": applies is not None and not applies["accepted"],
        }

    def _dispatch(self, route, entry):
        if entry.path == "/api/groups/group-a/membership/members" and entry.query.get("page_size") != ["1"]:
            self._json(route, {
                "members": [], "page": 1, "page_size": 20, "total_count": 0,
                "membership_management": {"schema_version": 1, "operations": []},
            })
            return
        if entry.path not in (AGREEMENT_PATH, f"{AGREEMENT_PATH}/accept"):
            super()._dispatch(route, entry)
            return
        if entry.method == "GET":
            self._json(route, self.answer)
            return
        body = json.loads(route.request.post_data)
        (self.accepts if entry.method == "POST" else self.saves).append(body)
        if self.refusals:
            status, payload, self.answer = self.refusals.pop(0)
            self._state()
            self._json(route, payload, status)
            return
        self.answer = copy.deepcopy(self.answer)
        if entry.method == "POST":
            self.answer["agreement"]["accepted"] = True
        else:
            version = self.answer["editor"]["version"] + ("text" in body)
            self.answer = agreement_answer(
                self.role, version=version, text=body.get("text", self.answer["editor"]["text"]),
                accepted="text" not in body and self.answer["agreement"]["accepted"],
            )
            self.answer["editor"].update({key: value for key, value in body.items() if key != "revision"})
        self._state()
        self._json(route, self.answer)


@pytest.fixture
def agreement_ui(page):
    fixture = WorkspaceAgreementFixture(page)
    yield fixture
    fixture.assert_clean()
