# case_details.py
"""Test-arrangement fixture for the Case section of a legal workspace.

Version: 1.0.439
Implemented in: 1.0.439

It adds one route to the group settings fixture, ``/api/groups/<g>/case-details``. The answers are
arranged by the test; ``functional_tests/test_case_details.py`` checks that ``case_answer`` has the
same shape as the server's.
"""

import copy
import json

import pytest

from ui_tests.fixtures.group_settings import GroupSettingsFixture

CASE_PATH = "/api/groups/group-a/case-details"


def case_answer(can_edit=True):
    """What the server answers for a case with a value in every field."""
    answer = {
        "schema_version": 1, "group_id": "group-a",
        "details": {
            "case_number": "C-7", "case_title": "Supplier fraud", "lead_investigator": "Lee Investigator",
            "records_schedule": "GRS 2.8", "classification": "Restricted", "case_type": "Civil", "status": "open",
            "opened_on": "2026-05-01", "closed_on": None, "disposition_date": None,
            "related_cases": [{"id": "case-2", "name": "Second case", "case_number": "C-8"}],
            "reference_numbers": ["R-1", "R-2"], "custom": {"court": "District", "claim": 12},
        },
        "custom_fields": [
            {"key": "court", "label": "Court", "type": "choice", "options": ["District", "Appeals"]},
            {"key": "claim", "label": "Claim", "type": "number"},
        ],
        "can_edit": can_edit, "edit_refusal": None if can_edit else "group_manager_required", "revision": "rev-1",
    }
    if can_edit:
        answer["choices"] = {
            "case_types": ["Civil", "Criminal"], "statuses": ["open", "cold", "closed"],
            "related_cases": [
                {"id": "case-2", "name": "Second case", "case_number": "C-8"},
                {"id": "case-3", "name": "Third case", "case_number": ""},
            ],
        }
    return answer


class CaseDetailsFixture(GroupSettingsFixture):
    def __init__(self, page):
        self.case = case_answer()
        self.saves = []
        # Each refusal answers one save; "changed" also replaces the case, as another person's save does.
        self.refusals = []
        super().__init__(page)
        self.make_legal()

    def make_legal(self, role="Owner"):
        context = self.configure("group-a", role=role)
        context["workspace"].update(workspace_type="legal", legal_since="2026-12-22T18:00:00+00:00")
        context["sections"]["case"] = {
            "enabled": True, "can_manage": role in ("Owner", "Admin"), "reason": None, "group": "manage",
        }

    def _dispatch(self, route, entry):
        if entry.path != CASE_PATH:
            super()._dispatch(route, entry)
            return
        if entry.method == "GET":
            self._json(route, {"case": self.case})
            return
        body = json.loads(route.request.post_data)
        self.saves.append(body)
        if self.refusals:
            status, payload, replacement = self.refusals.pop(0)
            if replacement is not None:
                self.case = replacement
            self._json(route, payload, status)
            return
        saved = copy.deepcopy(self.case)
        for name, value in body.items():
            if name == "related_cases":
                saved["details"][name] = [
                    item for item in saved["choices"]["related_cases"] if item["id"] in value
                ]
            elif name == "custom":
                saved["details"]["custom"].update(value)
            elif name != "revision":
                saved["details"][name] = value
        saved["revision"] = f"rev-{len(self.saves) + 1}"
        self.case = saved
        self._json(route, {"case": saved})


@pytest.fixture
def case_ui(page):
    fixture = CaseDetailsFixture(page)
    yield fixture
    fixture.assert_clean()
