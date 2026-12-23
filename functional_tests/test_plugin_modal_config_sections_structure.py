#!/usr/bin/env python3
# test_plugin_modal_config_sections_structure.py
"""
Functional test for the action dialog's per-type configuration sections.
Version: 1.0.159
Implemented in: 1.0.159

This test ensures that every action type's configuration section in
``_plugin_modal.html`` is a sibling of the others, never nested inside another
action type's section. The dialog shows one section and hides the rest with
``d-none``, so a section opened inside another stays hidden whenever its own
type is chosen: the Yamcs section once sat inside the Microsoft Decision-1
section and its settings never appeared. The test reads the section map from
``showConfigSectionForType`` in ``plugin_modal_stepper.js`` and the div tree of
the template, so a new action type is covered without editing this file.
"""

import os
import re
import sys
from html.parser import HTMLParser

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.join(REPO_ROOT, "application", "single_app")
MODAL_TEMPLATE = os.path.join(APP_DIR, "templates", "_plugin_modal.html")
STEPPER_JS = os.path.join(APP_DIR, "static", "js", "plugin_modal_stepper.js")

SECTION_SUFFIX = "-config-section"
# Sections that belong inside another section by design: the Microsoft 365 source
# cards live in the Microsoft Graph section, which shows the chosen one.
NESTED_BY_DESIGN = {
    "{{ m365_type }}-config-section": "msgraph-config-section",
}


def _read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


class _DivTree(HTMLParser):
    """Record each ``id``-bearing div with the ids of its div ancestors."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.divs = []
        self.unbalanced = []

    def handle_starttag(self, tag, attrs):
        if tag != "div":
            return
        div_id = dict(attrs).get("id")
        ancestors = [entry for entry in self.stack if entry]
        position = len(self.divs)
        self.divs.append({
            "id": div_id,
            "ancestors": ancestors,
            "parent_index": self._open_index[-1] if self._open_index else None,
            "index": position,
            "line": self.getpos()[0],
        })
        self.stack.append(div_id)
        self._open_index.append(position)

    def handle_endtag(self, tag):
        if tag != "div":
            return
        if not self.stack:
            self.unbalanced.append(self.getpos()[0])
            return
        self.stack.pop()
        self._open_index.pop()

    def feed(self, data):
        self._open_index = []
        super().feed(data)


def _parse_template():
    tree = _DivTree()
    tree.feed(_read(MODAL_TEMPLATE))
    tree.close()
    return tree


def _action_type_section_ids():
    """Return the section ids the dialog toggles, one per action type."""
    source = _read(STEPPER_JS)
    match = re.search(
        r"showConfigSectionForType\(\)\s*\{\s*const sections = \{(?P<body>.*?)\};",
        source,
        re.DOTALL,
    )
    assert match, "showConfigSectionForType section map not found"
    ids = re.findall(r"getElementById\('([a-z0-9-]+-config-section)'\)", match.group("body"))
    assert len(ids) >= 10, f"Expected the full section map, found {ids}"
    return ids


def test_template_divs_are_balanced():
    """An unclosed or extra div is what nests one section inside another."""
    tree = _parse_template()
    assert not tree.unbalanced, f"Extra closing </div> at lines {tree.unbalanced}"
    assert not tree.stack, f"Unclosed divs at end of template: {tree.stack}"


def test_config_sections_are_not_nested_in_other_sections():
    """No configuration section opens inside another type's section."""
    tree = _parse_template()
    sections = [div for div in tree.divs if (div["id"] or "").endswith(SECTION_SUFFIX)]
    assert sections, "No configuration sections found in the template"
    problems = []
    for div in sections:
        enclosing = [ancestor for ancestor in div["ancestors"] if ancestor.endswith(SECTION_SUFFIX)]
        allowed = NESTED_BY_DESIGN.get(div["id"])
        expected = [allowed] if allowed else []
        if enclosing != expected:
            problems.append(
                f"{div['id']} (line {div['line']}) is inside {enclosing or 'no section'}, "
                f"expected {expected or 'no section'}"
            )
    assert not problems, "Nested configuration sections:\n" + "\n".join(problems)


def test_action_type_sections_are_siblings():
    """Every section the dialog toggles exists once and shares one parent."""
    tree = _parse_template()
    by_id = {}
    for div in tree.divs:
        if div["id"]:
            by_id.setdefault(div["id"], []).append(div)
    parents = {}
    for section_id in _action_type_section_ids():
        matches = by_id.get(section_id, [])
        assert len(matches) == 1, f"{section_id} appears {len(matches)} times in the template"
        parents[section_id] = matches[0]["parent_index"]
    assert len(set(parents.values())) == 1, (
        "Action type sections do not share one parent: "
        + ", ".join(f"{key}->div#{value}" for key, value in sorted(parents.items()))
    )


def test_each_test_connection_control_sits_in_its_own_section():
    """A section's Test Connection button and result belong to that section."""
    tree = _parse_template()
    template = _read(MODAL_TEMPLATE)
    checked = 0
    for section_id in _action_type_section_ids():
        prefix = section_id[: -len(SECTION_SUFFIX)]
        result_id = f"{prefix}-test-connection-result"
        result_divs = [div for div in tree.divs if div["id"] == result_id]
        if not result_divs:
            continue
        checked += 1
        assert section_id in result_divs[0]["ancestors"], (
            f"{result_id} is outside {section_id}: {result_divs[0]['ancestors']}"
        )
        assert f'id="{prefix}-test-connection-btn"' in template
    assert checked >= 2, "Expected Test Connection controls for several action types"


def test_yamcs_fields_are_not_under_decision_section():
    """The case that hid the Yamcs settings stays fixed."""
    tree = _parse_template()
    yamcs = [div for div in tree.divs if div["id"] == "yamcs-config-section"]
    assert len(yamcs) == 1
    assert "microsoft-decision-config-section" not in yamcs[0]["ancestors"]
    for div in tree.divs:
        if (div["id"] or "").startswith("yamcs-"):
            assert "microsoft-decision-config-section" not in div["ancestors"], div["id"]


def run_all():
    tests = [
        test_template_divs_are_balanced,
        test_config_sections_are_not_nested_in_other_sections,
        test_action_type_sections_are_siblings,
        test_each_test_connection_control_sits_in_its_own_section,
        test_yamcs_fields_are_not_under_decision_section,
    ]
    passed = True
    for test in tests:
        print(f"Testing {test.__name__}...")
        try:
            test()
            print("Test passed!")
        except Exception as error:
            passed = False
            print(f"Test failed: {error}")
            import traceback
            traceback.print_exc()
    return passed


if __name__ == "__main__":
    sys.exit(0 if run_all() else 1)
