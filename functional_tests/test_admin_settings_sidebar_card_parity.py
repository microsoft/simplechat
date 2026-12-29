# test_admin_settings_sidebar_card_parity.py
"""
Functional test for Admin Settings sidebar card parity.
Version: 0.261.550
Implemented in: 0.250.195

This test ensures every top-level Admin Settings configuration card has an
equivalent left-sidebar destination and every static destination resolves.
"""

import re
import sys
from collections import defaultdict
from pathlib import Path

from bs4 import BeautifulSoup
from jinja2 import Environment

from test_support.templates import (
    read_admin_settings_template,
    resolve_template_includes,
)
from test_support.app_stubs import import_app_module
from test_support.nav import DECLARED_ADMIN_NAV, get_section_ids, iter_tabs
from test_support.versioning import assert_app_version_at_least


ROOT_DIR = Path(__file__).resolve().parents[1]
ADMIN_TEMPLATE = (
    ROOT_DIR / "application" / "single_app" / "templates" / "admin_settings.html"
)
SIDEBAR_TEMPLATE = (
    ROOT_DIR / "application" / "single_app" / "templates" / "_sidebar_nav.html"
)
SIDEBAR_SCRIPT = (
    ROOT_DIR
    / "application"
    / "single_app"
    / "static"
    / "js"
    / "admin"
    / "admin_sidebar_nav.js"
)
EXCLUDED_TAB_IDS = {"latest-features"}


def _read(path):
    """Read a repository text file."""
    return path.read_text(encoding="utf-8")


def _parse_section_map(script_source):
    """Return sidebar section aliases from the JavaScript map."""
    match = re.search(
        r"const sectionMap = \{(?P<body>.*?)^\s*\};",
        script_source,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert match is not None, "Admin sidebar sectionMap was not found"
    return dict(
        re.findall(
            r"'([^']+)'\s*:\s*'([^']+)'",
            match.group("body"),
        )
    )


def _is_top_level_configuration_card(card, pane):
    """Return whether a card is top-level within its tab and outside a modal."""
    for parent in card.parents:
        if parent is pane:
            return True
        classes = parent.get("class", []) if hasattr(parent, "get") else []
        if "modal" in classes or "card" in classes:
            return False
    return False


def _top_level_cards(pane):
    """Return top-level configuration cards in document order."""
    return [
        card
        for card in pane.select(".card")
        if _is_top_level_configuration_card(card, pane)
    ]


def _card_title(card):
    """Return a readable card title for assertion output."""
    heading = card.find(["h1", "h2", "h3", "h4", "h5", "h6"])
    if heading is None:
        return card.get("id", "<unknown card>")
    return " ".join(heading.get_text(" ", strip=True).split())


def _navigation_contract():
    """Read the admin template and the navigation map.

    Navigation structure now comes from ``admin_settings_nav.ADMIN_NAV`` rather
    than from literal sidebar markup, because both the sidebar and the top tab
    strip render from that one definition. Asserting against the map checks the
    contract itself instead of one of its two renderings.
    """
    admin_source = resolve_template_includes(
        _read(ADMIN_TEMPLATE), ADMIN_TEMPLATE.parent
    )
    sidebar_source = _read(SIDEBAR_TEMPLATE)
    script_source = _read(SIDEBAR_SCRIPT)
    admin_soup = BeautifulSoup(admin_source, "html.parser")
    sidebar_soup = BeautifulSoup(sidebar_source, "html.parser")
    section_map = _parse_section_map(script_source)

    # The statically composed template holds every conditional pane (the
    # content-screening pane renders only when that package is installed), so
    # compare it with the declared map, before unavailable tabs are withheld.
    declared_tabs = [tab for group in DECLARED_ADMIN_NAV for tab in group["tabs"]]
    tab_targets = {tab["id"] for tab in declared_tabs}
    section_targets = defaultdict(list)
    for tab in declared_tabs:
        for section in tab["sections"]:
            if section.get("v2_only"):
                # The classic page has no card for it and its sidebar skips it.
                continue
            section_targets[tab["id"]].append(
                section_map.get(section["id"], section["id"])
            )

    return {
        "admin_source": admin_source,
        "sidebar_source": sidebar_source,
        "script_source": script_source,
        "admin_soup": admin_soup,
        "sidebar_soup": sidebar_soup,
        "section_map": section_map,
        "tab_targets": tab_targets,
        "section_targets": section_targets,
    }


def test_every_top_level_card_has_sidebar_destination():
    """Require card parity and preserve card order within each submenu."""
    assert_app_version_at_least("0.250.195")
    contract = _navigation_contract()
    tab_content = contract["admin_soup"].find(id="adminSettingsTabContent")
    assert tab_content is not None, "Admin Settings tab content was not found"

    errors = []
    panes = tab_content.find_all("div", class_="tab-pane", recursive=False)
    for pane in panes:
        tab_id = pane.get("id")
        if not tab_id or tab_id in EXCLUDED_TAB_IDS:
            continue

        cards = _top_level_cards(pane)
        card_ids = []
        for card in cards:
            card_id = card.get("id")
            if not card_id:
                errors.append(
                    f"{tab_id}: top-level card '{_card_title(card)}' has no id"
                )
                continue
            # Alternative {% if %}/{% else %} branches of one card share its
            # id; only one of them renders.
            if card_id not in card_ids:
                card_ids.append(card_id)

        if len(card_ids) == 1 and tab_id in contract["tab_targets"]:
            continue

        targets = contract["section_targets"][tab_id]
        for card_id in card_ids:
            if card_id not in targets:
                errors.append(
                    f"{tab_id}: card '{card_id}' has no sidebar destination"
                )

        ordered_card_targets = [
            target for target in targets if target in set(card_ids)
        ]
        if ordered_card_targets != card_ids:
            errors.append(
                f"{tab_id}: card/sidebar order differs: "
                f"{card_ids} != {ordered_card_targets}"
            )

    assert not errors, "\n".join(errors)


def test_v2_only_sections_are_left_out_of_the_classic_page():
    """A V2-only section is described for V2, has no classic card, and is skipped by the classic sidebar."""
    contract = _navigation_contract()
    sections = {
        section["id"] for group in DECLARED_ADMIN_NAV for tab in group["tabs"]
        for section in tab["sections"] if section.get("v2_only")
    }
    assert sections == {
        "geospatial-card", "planetary-computer-card", "map-imagery-card", "azure-maps-lookups-card",
    }
    fields = import_app_module("admin_settings_fields")
    for section_id in sections:
        assert fields.ADMIN_SETTINGS_FIELDS[section_id], f"{section_id} has no V2 fields"
        keys = {field["key"] for field in fields.ADMIN_SETTINGS_FIELDS[section_id]}
        assert contract["admin_soup"].find(id=section_id) is None, f"{section_id} has a classic card"
        for key in keys:
            assert contract["admin_soup"].find(attrs={"name": key}) is None, f"classic has a control for {key}"

    loop = re.search(
        r"{% for admin_section in admin_tab\.sections.*?{% endfor %}", contract["sidebar_source"], re.DOTALL,
    ).group(0)
    drawn = Environment(autoescape=True).from_string(loop).render(
        admin_tab={"id": "actions", "sections": [
            section for group in DECLARED_ADMIN_NAV for tab in group["tabs"] if tab["id"] == "actions"
            for section in tab["sections"]
        ]},
        app_settings={}, mcp_ui_enabled=False,
    )
    assert 'data-section="shared-map-server-card"' in drawn
    for section_id in sections:
        assert section_id not in drawn


def test_every_static_sidebar_section_target_resolves():
    """Reject sidebar links that cannot resolve to rendered template IDs."""
    contract = _navigation_contract()
    template_ids = {
        element["id"] for element in contract["admin_soup"].select("[id]")
    }
    errors = []

    for link in contract["sidebar_soup"].select(
        ".admin-nav-section[data-section]"
    ):
        raw_target = link["data-section"]
        if "{{" in raw_target:
            continue
        resolved_target = contract["section_map"].get(raw_target, raw_target)
        if resolved_target not in template_ids:
            errors.append(
                f"Sidebar target '{raw_target}' resolves to missing "
                f"'{resolved_target}'"
            )
        nav_text = link.select_one(".nav-text")
        if nav_text is None or not nav_text.get_text(strip=True):
            errors.append(f"Sidebar target '{raw_target}' has no search label")

    assert not errors, "\n".join(errors)


def test_sidebar_section_map_contains_only_real_aliases():
    """Keep the sidebar sectionMap free of dead and redundant entries.

    scrollToSection resolves a target with `sectionMap[sectionId] || sectionId`,
    so an entry that maps a key to itself is a no-op that still has to be
    maintained. The map had grown to 72 entries, 66 of them no-ops, and one
    pointing at an element that does not exist anywhere in the template.
    """
    print("Testing admin sidebar sectionMap hygiene...")

    script = SIDEBAR_SCRIPT.read_text(encoding="utf-8")
    composed = read_admin_settings_template()

    section_map = _parse_section_map(script)
    template_ids = set(re.findall(r'\sid="([^"]+)"', composed))
    linked_sections = set(get_section_ids())

    identity = sorted(key for key, value in section_map.items() if key == value)
    assert not identity, (
        "sectionMap entries that map a key to itself are redundant because "
        f"scrollToSection already falls back to the raw id: {identity}"
    )

    dangling = sorted(
        f"{key} -> {value}"
        for key, value in section_map.items()
        if value not in template_ids
    )
    assert not dangling, (
        f"sectionMap targets resolve to elements that do not exist: {dangling}"
    )

    unreferenced = sorted(
        key for key in section_map if key not in linked_sections
    )
    assert not unreferenced, (
        "sectionMap aliases that no sidebar link uses should be removed: "
        f"{unreferenced}"
    )

    print(f"sectionMap holds {len(section_map)} real alias(es), all resolving.")


def test_conditional_agent_template_destination_matches_card():
    """Keep the optional Agent Template Approvals card and link in sync.

    The card is rendered only when the agent template gallery is enabled, so
    its navigation entry has to carry the same condition. Otherwise the sidebar
    offers a destination that does not exist on the page.
    """
    contract = _navigation_contract()
    card_marker = 'id="agent-template-approvals-section"'

    card_condition = contract["admin_source"].index(
        "{% if settings.enable_agent_template_gallery %}"
    )
    card_position = contract["admin_source"].index(card_marker)
    card_end = contract["admin_source"].index("{% endif %}", card_position)
    assert card_condition < card_position < card_end

    conditioned = {
        section["id"]: section.get("condition")
        for _, tab in iter_tabs()
        for section in tab["sections"]
    }
    assert conditioned.get("agent-template-approvals-section") == (
        "enable_agent_template_gallery"
    ), (
        "The Agent Template Approvals nav entry must declare the same "
        "condition as its card, otherwise the sidebar links to a destination "
        "that is not rendered."
    )


def test_sidebar_search_no_results_uses_safe_text_rendering():
    """Prevent sidebar search input from being interpolated into HTML."""
    script_source = _read(SIDEBAR_SCRIPT)

    assert "noResultsDiv.innerHTML" not in script_source
    assert (
        'message.textContent = `No settings found for "${searchTerm}"`;'
        in script_source
    )
    assert "noResultsDiv.append(searchIcon, message);" in script_source


if __name__ == "__main__":
    tests = [
        test_every_top_level_card_has_sidebar_destination,
        test_every_static_sidebar_section_target_resolves,
        test_conditional_agent_template_destination_matches_card,
        test_sidebar_search_no_results_uses_safe_text_rendering,
    ]
    results = []

    for test in tests:
        print(f"Running {test.__name__}...")
        try:
            test()
            print("PASS")
            results.append(True)
        except Exception as exc:
            print(f"FAIL: {exc}")
            results.append(False)

    print(f"Results: {sum(results)}/{len(results)} tests passed")
    sys.exit(0 if all(results) else 1)
