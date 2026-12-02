#!/usr/bin/env python3
# test_content_review_nav_hidden_when_screening_off.py
"""
Functional test for hiding the Content review navigation entry while screening is off.
Version: 0.261.525
Implemented in: 0.261.525

This test ensures that the V2 rail and every classic navigation template show the
Content review link only when enable_content_screening is on.
"""

import re
import sys
import os
from pathlib import Path

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

REPO_ROOT = Path(__file__).resolve().parents[1]
SIDEBAR_PATH = REPO_ROOT / "application" / "v2_ui" / "src" / "components" / "layout" / "Sidebar.tsx"
TEMPLATES = REPO_ROOT / "application" / "single_app" / "templates"
CLASSIC_NAV_TEMPLATES = ("_sidebar_nav.html", "_sidebar_short_nav.html", "_top_nav.html")


def test_v2_rail_gates_content_review_on_screening():
    """The V2 rail row names the screening flag and the rail filters on it."""
    print("Testing V2 rail Content review gating...")
    source = SIDEBAR_PATH.read_text(encoding="utf-8")

    entry = re.search(r"\{\s*to: '/content-review',(.*?)\n    \},", source, re.DOTALL)
    assert entry, "The Content review rail entry could not be located"
    assert "feature: 'enable_content_screening'" in entry.group(1), (
        "The Content review rail entry must be gated on enable_content_screening"
    )
    assert "NAV_ITEMS.filter((item) => !item.feature || features?.[item.feature] === true)" in source, (
        "The rail must drop rows whose feature flag is not on"
    )
    print("V2 rail Content review gating test passed!")
    return True


def test_classic_nav_gates_content_review_on_screening():
    """Every classic Content review link sits inside an enable_content_screening block."""
    print("Testing classic navigation Content review gating...")
    for name in CLASSIC_NAV_TEMPLATES:
        source = (TEMPLATES / name).read_text(encoding="utf-8")
        links = [match.start() for match in re.finditer(r'href="/content-review"', source)]
        assert links, f"{name} no longer links to /content-review"
        for position in links:
            before = source[:position]
            opened = before.rfind("{% if app_settings.enable_content_screening %}")
            assert opened != -1, f"A Content review link in {name} is not gated on screening"
            between = before[opened:]
            assert "{% endif %}" not in between, (
                f"A Content review link in {name} sits outside its screening block"
            )
    print("Classic navigation Content review gating test passed!")
    return True


if __name__ == "__main__":
    results = [
        test_v2_rail_gates_content_review_on_screening(),
        test_classic_nav_gates_content_review_on_screening(),
    ]
    sys.exit(0 if all(results) else 1)
