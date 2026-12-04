#!/usr/bin/env python3
# test_landing_page_layout_blocks.py
"""
Functional test for home page layout blocks, content width and per-location title switches.
Version: 0.261.547
Implemented in: 0.261.535

This test ensures that:
  - the home page text grammar (:::center, :::columns, +++) parses as documented, leaves
    plain Markdown untouched, and ignores fences inside code blocks;
  - rendering adds only fixed wrappers and every passage still goes through the sanitizing
    Markdown renderer, so a block cannot carry script;
  - the classic server parser, the V2 parser and the classic admin preview use the same
    patterns, so the three renderings agree;
  - the retired ``hide_app_title`` switch migrates to the three per-location switches;
  - the classic and V2 editor toolbars each offer a Cards button that inserts a
    ``:::columns cards`` block (added in 0.261.547).
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import bleach
import markdown2
import pytest
from markupsafe import Markup

sys.path.append(str(Path(__file__).resolve().parent))
sys.path.append(str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

from test_support.app_source import run_definitions  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

import functions_landing_layout as layout  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = REPO_ROOT / "application" / "single_app"
TS_PARSER = REPO_ROOT / "application" / "v2_ui" / "src" / "lib" / "landingLayout.ts"
JS_PARSER = APP_ROOT / "static" / "js" / "admin" / "admin_landing_layout.js"

PATTERN_NAMES = ("OPEN_ALIGN", "OPEN_COLUMNS", "CLOSE", "SEPARATOR", "FENCE_OPEN", "FENCE_CLOSE")


def _markdown_filter():
    """The real ``markdown_filter`` from app.py, run from its source."""
    namespace = {"markdown2": markdown2, "bleach": bleach, "re": re, "Markup": Markup}
    run_definitions("app.py", {"markdown_filter"}, namespace)
    return namespace["markdown_filter"]


def _render(text):
    markdown_filter = _markdown_filter()
    return str(layout.render_landing_layout(text, lambda passage: markdown_filter(passage, extras=["tables"])))


def test_plain_markdown_is_one_passage():
    assert_app_version_at_least("0.261.535")
    text = "# Welcome\n\nSome **bold** text.\n\n- one\n- two"
    assert layout.parse_landing_layout(text) == [{"kind": "markdown", "text": text}]


def test_alignment_and_columns_blocks():
    text = (
        ":::center\n## Welcome\nCentered line.\n:::\n\n"
        "Left by default.\n\n"
        ":::columns cards\n### Ask\nOne.\n+++\n### Search\nTwo.\n+++\n### Draft\nThree.\n:::"
    )
    nodes = layout.parse_landing_layout(text)
    assert [node["kind"] for node in nodes] == ["align", "markdown", "columns"]
    assert nodes[0]["align"] == "center"
    assert nodes[0]["children"] == [{"kind": "markdown", "text": "## Welcome\nCentered line."}]
    assert nodes[2]["style"] == "cards"
    assert len(nodes[2]["columns"]) == 3
    assert nodes[2]["columns"][1] == [{"kind": "markdown", "text": "### Search\nTwo."}]


def test_nesting_unclosed_and_stray_fences():
    nested = layout.parse_landing_layout(":::columns\n:::center\nA\n:::\n+++\nB\n:::")
    assert nested[0]["columns"][0][0]["kind"] == "align"
    assert nested[0]["columns"][1] == [{"kind": "markdown", "text": "B"}]

    # A block left open closes at the end; a stray close and a stray separator are text.
    unclosed = layout.parse_landing_layout(":::right\nTrailing")
    assert unclosed == [{"kind": "align", "align": "right", "children": [{"kind": "markdown", "text": "Trailing"}]}]
    stray = layout.parse_landing_layout("Text\n:::\n+++")
    assert stray == [{"kind": "markdown", "text": "Text\n:::\n+++"}]

    # Unknown block names are ordinary text.
    assert layout.parse_landing_layout(":::warning\nx\n:::")[0]["kind"] == "markdown"


def test_depth_limit_keeps_deeper_fences_as_text():
    text = ":::center\n:::left\n:::right\n:::center\nDeep\n:::\n:::\n:::\n:::"
    nodes = layout.parse_landing_layout(text)
    third = nodes[0]["children"][0]["children"][0]
    assert third["align"] == "right"
    # The fourth level is past MAX_LANDING_BLOCK_DEPTH, so its fence line stays text.
    assert third["children"][0]["kind"] == "markdown"
    assert ":::center" in third["children"][0]["text"]


def test_fences_inside_code_blocks_are_text():
    text = "```\n:::center\nnot a block\n:::\n```\n:::center\nreal\n:::"
    nodes = layout.parse_landing_layout(text)
    assert nodes[0] == {"kind": "markdown", "text": "```\n:::center\nnot a block\n:::\n```"}
    assert nodes[1]["kind"] == "align"


def test_render_wraps_sanitized_passages():
    html = _render(":::center\nHi <script>window.x=1</script>\n:::\n:::columns cards\nA\n+++\nB\n:::")
    assert '<div class="landing-block landing-align-center">' in html
    assert '<div class="landing-columns landing-columns-2 landing-columns-cards">' in html
    assert html.count('<div class="landing-column">') == 2
    assert "<script" not in html, "Passages inside a block are still sanitized"


def test_column_count_class_is_capped():
    html = _render(":::columns\n" + "\n+++\n".join(f"Col {n}" for n in range(6)) + "\n:::")
    assert "landing-columns-4" in html
    assert html.count('<div class="landing-column">') == 6


def test_tables_render_on_the_home_page():
    html = _render("| A | B |\n| --- | --- |\n| 1 | 2 |")
    assert "<table>" in html and "<td>1</td>" in html


def test_plain_text_renders_as_before():
    markdown_filter = _markdown_filter()
    text = "Welcome to **Contoso**. Read the [policy](acceptable_use_policy.html)."
    assert _render(text) == str(markdown_filter(text))


def test_width_and_alignment_normalization():
    assert layout.normalize_landing_content_width("WIDE") == "wide"
    assert layout.normalize_landing_content_width("enormous") == "standard"
    assert layout.normalize_landing_content_width(None) == "standard"
    assert layout.normalize_landing_alignment("center") == "center"
    assert layout.normalize_landing_alignment("sideways") == "left"


def _patterns_from_script(path):
    source = path.read_text(encoding="utf-8")
    patterns = {}
    for name in PATTERN_NAMES:
        match = re.search(rf"const {name} = /(.+)/(i?);", source)
        assert match, f"{path.name} defines no {name} pattern"
        patterns[name] = (match.group(1), bool(match.group(2)))
    return patterns


def test_three_parsers_use_the_same_patterns():
    python_patterns = {
        name: (getattr(layout, f"_{name}").pattern, bool(getattr(layout, f"_{name}").flags & re.IGNORECASE))
        for name in PATTERN_NAMES
    }
    for path in (TS_PARSER, JS_PARSER):
        assert _patterns_from_script(path) == python_patterns, (
            f"{path.name} has drifted from functions_landing_layout.py; the home page would "
            "render differently in the two interfaces"
        )
    for path in (TS_PARSER, JS_PARSER):
        source = path.read_text(encoding="utf-8")
        assert re.search(r"MAX_(?:LANDING_)?BLOCK_DEPTH = 3", source), path.name
        assert re.search(r"MAX_(?:LANDING_)?COLUMNS = 4", source), path.name
    assert layout.MAX_LANDING_BLOCK_DEPTH == 3 and layout.MAX_LANDING_COLUMNS == 4


def _title_migration():
    namespace = {}
    run_definitions(
        "functions_settings.py",
        {"APP_TITLE_VISIBILITY_KEYS", "normalize_app_title_visibility_settings"},
        namespace,
    )
    return namespace["normalize_app_title_visibility_settings"]


def test_hidden_title_migrates_to_every_location():
    migrate = _title_migration()
    stored = {"hide_app_title": True, "app_title": "Contoso"}
    assert migrate(stored) is True
    assert stored == {
        "app_title": "Contoso",
        "show_app_title_in_navigation": False,
        "show_app_title_on_home_page": False,
        "show_app_title_on_public_pages": False,
    }


def test_shown_title_and_migrated_documents():
    migrate = _title_migration()
    shown = {"hide_app_title": False}
    migrate(shown)
    assert shown == {
        "show_app_title_in_navigation": True,
        "show_app_title_on_home_page": True,
        "show_app_title_on_public_pages": True,
    }

    # Switches an administrator already set win over a leftover retired key.
    mixed = {"hide_app_title": True, "show_app_title_on_home_page": True}
    migrate(mixed)
    assert mixed["show_app_title_on_home_page"] is True
    assert mixed["show_app_title_in_navigation"] is False

    already = {"show_app_title_in_navigation": False}
    assert migrate(already) is False
    assert already == {"show_app_title_in_navigation": False}


CLASSIC_CARDS_SCRIPT = r"""
const fs = require('fs');
global.window = {};
eval(fs.readFileSync(process.argv[1], 'utf8'));
const button = window.adminLandingLayout.buildToolbar().find((item) => item && item.name === 'landing-cards');
if (!button) {
    console.log(JSON.stringify({ found: false }));
    process.exit(0);
}
let inserted = '';
const editor = {
    codemirror: {
        getCursor: () => ({ line: 0, ch: 0 }),
        getSelection: () => '',
        replaceSelection: (text) => { inserted = text; },
        focus: () => {},
    },
};
button.action(editor);
console.log(JSON.stringify({ found: true, title: button.title, inserted }));
"""


def test_classic_toolbar_cards_button_inserts_cards():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to run the classic editor toolbar")
    result = subprocess.run(
        [node, "-e", CLASSIC_CARDS_SCRIPT, str(JS_PARSER)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output["found"], "classic toolbar has no landing-cards button"

    nodes = layout.parse_landing_layout(output["inserted"])
    assert len(nodes) == 1
    assert nodes[0]["kind"] == "columns"
    assert nodes[0]["style"] == "cards"
    assert len(nodes[0]["columns"]) == 3

    html = _render(output["inserted"])
    assert '<div class="landing-columns landing-columns-3 landing-columns-cards">' in html


def test_v2_toolbar_offers_cards_action():
    source = (REPO_ROOT / "application" / "v2_ui" / "src" / "components" / "admin" / "fields.tsx").read_text(
        encoding="utf-8"
    )
    assert re.search(r"label:\s*'Cards',[^}]*insert:\s*\(\)\s*=>\s*cardsTemplate\(3\)", source)
    template = re.search(r"function cardsTemplate\(count: number\): string \{.*?\n\}", source, re.S)
    assert template and ":::columns cards" in template.group(0)
    # The column buttons no longer tell administrators to edit the fence by hand.
    assert 'Write ":::columns cards"' not in source


if __name__ == "__main__":
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    failures = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as error:  # noqa: BLE001 - report every failure, then exit non-zero
            failures += 1
            print(f"FAIL {test.__name__}: {error}")
    sys.exit(1 if failures else 0)
