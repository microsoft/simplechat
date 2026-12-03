#!/usr/bin/env python3
# test_top_nav_sidebar_offset_fix.py
"""
Functional test for top navigation sidebar offset alignment.
Version: 0.261.548
Implemented in: 0.233.163

This test ensures that the short sidebar sits below the fixed top navigation
bar and that inline template styles no longer hard-code the offset. It
validates both the template markup and the supporting navigation CSS rules.
"""

import os
import re


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(BASE_DIR, ".."))


def _read_file(*rel_path: str) -> str:
    with open(os.path.join(REPO_ROOT, *rel_path), "r", encoding="utf-8") as fh:
        return fh.read()


def test_sidebar_offset_alignment() -> bool:
    """Validate template styles and CSS positioning for the short sidebar.

    #584 (89c032599) moved the offset rules from navigation.css to sidebar.css and
    expressed them through --top-nav-height and --classification-banner-height, which
    navigation.css defines as 4.125rem (66px) and max(40px, 2.5rem); the sidebar markup
    no longer carries an inline style at all.
    """
    template_content = _read_file("application", "single_app", "templates", "_sidebar_short_nav.html")
    navigation_css = _read_file("application", "single_app", "static", "css", "navigation.css")
    sidebar_css = _read_file("application", "single_app", "static", "css", "sidebar.css")

    tag_match = re.search(r'<div id="sidebar-nav"[^>]*>', template_content)
    if not tag_match:
        raise AssertionError("Unable to locate the sidebar nav element in template.")
    style_match = re.search(r'style="([^"]*)"', tag_match.group(0))
    inline_style = style_match.group(1) if style_match else ""
    if "top:" in inline_style or "height:" in inline_style:
        raise AssertionError("Inline sidebar style should not include top/height after fix.")

    root_match = re.search(r":root\s*{([^}]*)}", navigation_css)
    if not root_match:
        raise AssertionError("navigation.css must define the navigation size variables in :root")
    root_block = root_match.group(1)
    if not re.search(r"--top-nav-height:\s*4\.125rem;", root_block):
        raise AssertionError("--top-nav-height must stay 4.125rem (66px)")
    if not re.search(r"--classification-banner-height:\s*max\(40px, 2\.5rem\);", root_block):
        raise AssertionError("--classification-banner-height must stay at least 40px")

    required_rules = {
        "nav.navbar.fixed-top + #sidebar-nav": "var(--top-nav-height)",
        "body.has-classification-banner nav.navbar + #sidebar-nav": "calc(var(--top-nav-height) + var(--classification-banner-height))",
    }

    for selector, expected_offset in required_rules.items():
        block_match = re.search(rf"(?m)^{re.escape(selector)}\s*{{([^}}]*)}}", sidebar_css)
        if not block_match:
            raise AssertionError(f"Missing CSS selector '{selector}' in sidebar.css")
        if f"top: {expected_offset}" not in block_match.group(1):
            raise AssertionError(
                f"CSS selector '{selector}' does not define top: {expected_offset}"
            )

    print("✅ Top nav sidebar offset fix validated.")
    return True


if __name__ == "__main__":
    success = test_sidebar_offset_alignment()
    raise SystemExit(0 if success else 1)
