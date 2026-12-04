#!/usr/bin/env python3
# test_v2_glass_backdrop_filter_build.py
"""
Functional test for the V2 glass blur in Chromium browsers.
Version: 0.261.557
Implemented in: 0.261.557

This test ensures that the CSS the V2 build ships keeps the standard backdrop-filter on the
glass surfaces, so they blur in Chrome, Edge and Android Chrome as they do in Safari, and that
the surfaces which move once the blur works stay where they belong.

The production build runs Tailwind's optimizer (Lightning CSS). When a rule lists the standard
backdrop-filter before -webkit-backdrop-filter, the optimizer keeps only the -webkit- one, which
Chromium ignores; listed the other way round, both survive. So theme.css lists the -webkit-
declaration first, and the build test compiles theme.css with the production pipeline (Tailwind
compile, Lightning CSS optimize, esbuild minify, from application/v2_ui/node_modules, which CI
installs before this suite) and checks the CSS that ships rather than the source.

A non-none backdrop-filter also makes an element a stacking context and the containing block
for its fixed-position descendants. Three kinds of surface moved once the blur worked:
- the account menu on the collapsed rail, which hangs past the rail's edge, was drawn under the
  composer; the rail now raises itself while the menu is open;
- the viewers a reply opens (citation, diagram, chart, image) covered only the glass panel the
  reply sits in (the conversation drawer, the plan editor, the artifact preview); they are now
  drawn outside it, with the reply's markdown typography they have always had;
- a dialog an Admin Settings card renders in place (AdminModal) covered only its card. The
  cards in a page (GlassPanel's default, SectionCard, the editor sections) now take
  .glass-card: the glass surface, edge and shadow without the blur, which over the page
  backdrop's soft gradients showed nothing anyway.
The opaque drawer surface on phones (glass-solid) drops the blur too, since nothing shows
through it.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
UI = REPO_ROOT / "application" / "v2_ui"
V2_SRC = UI / "src"
CHAT = V2_SRC / "components" / "chat"

THEME = V2_SRC / "styles" / "theme.css"
SIDEBAR = V2_SRC / "components" / "layout" / "Sidebar.tsx"
OVERLAY = CHAT / "MarkdownOverlay.tsx"
TYPOGRAPHY = V2_SRC / "lib" / "markdownTypography.ts"
MARKDOWN = CHAT / "AssistantMarkdown.tsx"
PRIMITIVES = V2_SRC / "components" / "ui" / "primitives.tsx"
SECTION_CARD = V2_SRC / "components" / "ui" / "SectionCard.tsx"
EDITOR_FRAME = V2_SRC / "components" / "workspace" / "WorkspaceEditorFrame.tsx"

GLASS_RULES = {
    ".glass": "blur(var(--blur-glass)) saturate(180%)",
    ".glass-raised": "blur(calc(var(--blur-glass) * 1.25)) saturate(180%)",
    ".glass-modal": "blur(calc(var(--blur-glass) * 1.5)) saturate(180%)",
}
# What a card keeps of .glass: everything but the blur.
CARD_SURFACE = {
    "background-color": "var(--surface-1)",
    "border": "1px solid var(--edge)",
    "box-shadow": "var(--shadow-glass)",
}
BLUR_PROPERTIES = ("-webkit-backdrop-filter", "backdrop-filter")
REDUCED_TRANSPARENCY_SELECTOR = ".glass,.glass-flat,.glass-card,.glass-raised,.glass-modal"
ACCOUNT_MENU_CLASS = "has-[#sidebar-account-menu]:z-40"
SOLID_DRAWER_CLASS = "max-xl:glass-solid"

# The viewers a reply's markdown opens, by the file that opens them.
REPLY_VIEWERS = {
    "CitationChip.tsx": ["CitationTarget"],
    "InlineChart.tsx": ["ChartEditor"],
    "MermaidDiagram.tsx": ["DiagramLightbox", "DiagramEditor"],
    "InlineImageProposal.tsx": ["ImageLightbox", "ImageEditor"],
}

# Vite 6 minifies CSS with esbuild for its default build target ('modules').
VITE_CSS_TARGET = ["es2020", "edge88", "firefox78", "chrome87", "safari14"]

# Builds theme.css the way @tailwindcss/vite does in a production build: compile, build the
# given class names, then Tailwind's optimize (Lightning CSS); Vite then minifies with esbuild.
BUILD_PROBE = r"""
const { createRequire } = require('node:module');
const fs = require('node:fs');
const path = require('node:path');
const [ui, candidatesJson, targetJson] = process.argv.slice(1);
const uiRequire = createRequire(path.join(ui, 'package.json'));
const { compile, optimize } = uiRequire('@tailwindcss/node');
const esbuild = uiRequire('esbuild');
(async () => {
    const themePath = path.join(ui, 'src', 'styles', 'theme.css');
    const compiler = await compile(fs.readFileSync(themePath, 'utf8'), {
        base: path.dirname(themePath),
        onDependency() {},
    });
    const optimized = optimize(compiler.build(JSON.parse(candidatesJson)), { minify: true }).code;
    const minified = await esbuild.transform(optimized, {
        loader: 'css',
        minify: true,
        target: JSON.parse(targetJson),
    });
    process.stdout.write(minified.code);
})().catch((error) => {
    console.error(error);
    process.exit(1);
});
"""


def _read(path):
    return path.read_text(encoding="utf-8")


def _css_block(css, opener):
    """The body of the first `opener ... { ... }` block in readable CSS."""
    start = css.find(opener)
    assert start >= 0, f"theme.css has no {opener!r} block"
    open_brace = css.index("{", start)
    depth = 0
    for index in range(open_brace, len(css)):
        if css[index] == "{":
            depth += 1
        elif css[index] == "}":
            depth -= 1
            if depth == 0:
                return css[open_brace + 1 : index]
    raise AssertionError(f"Unclosed block after {opener!r}")


def _declaration_list(body):
    """A declaration block as (name, value) pairs in source order, comments dropped."""
    pairs = []
    for part in re.sub(r"/\*.*?\*/", "", body, flags=re.S).split(";"):
        if ":" in part:
            name, value = part.split(":", 1)
            pairs.append((name.strip(), re.sub(r"\s+", " ", value.strip())))
    return pairs


def _rule_and_context(css, selector):
    """The declarations of `selector{...}` in minified CSS and the at-rule preludes around it."""
    start = css.find(selector + "{")
    assert start >= 0, f"The built CSS has no {selector} rule"
    stack = []
    prelude_start = 0
    quote = None
    for index, char in enumerate(css[:start]):
        if quote:
            if char == quote and css[index - 1] != "\\":
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "{":
            stack.append(css[prelude_start:index].strip())
            prelude_start = index + 1
        elif char == "}":
            if stack:
                stack.pop()
            prelude_start = index + 1
        elif char == ";":
            prelude_start = index + 1
    body_start = start + len(selector) + 1
    body = css[body_start : css.index("}", body_start)]
    return dict(_declaration_list(body)), [prelude for prelude in stack if prelude.startswith("@")]


def _assert_webkit_first(pairs, where):
    names = [name for name, _ in pairs]
    assert "-webkit-backdrop-filter" in names and "backdrop-filter" in names, (
        f"{where} must declare both -webkit-backdrop-filter and backdrop-filter, found {names}"
    )
    assert names.index("-webkit-backdrop-filter") < names.index("backdrop-filter"), (
        f"{where} must list -webkit-backdrop-filter before backdrop-filter: the production "
        "optimizer drops the standard property when it comes first, and Chromium reads only that one"
    )
    values = dict(pairs)
    assert values["-webkit-backdrop-filter"] == values["backdrop-filter"], (
        f"{where} must give both backdrop-filter declarations the same value, found {values}"
    )
    return values["backdrop-filter"]


def test_glass_rules_list_the_webkit_declaration_first():
    """Every backdrop-filter pair in theme.css is in the order the optimizer keeps whole."""
    print("Testing the declaration order in theme.css...")

    theme = _read(THEME)
    for selector, value in GLASS_RULES.items():
        pairs = _declaration_list(_css_block(theme, f"{selector} {{"))
        assert _assert_webkit_first(pairs, selector) == value, (
            f"{selector} changed its blur; update GLASS_RULES if that was deliberate"
        )

    media = _css_block(theme, "@media (prefers-reduced-transparency: reduce)")
    reduced = _declaration_list(_css_block(media, ".glass-modal {"))
    assert _assert_webkit_first(reduced, "The reduced-transparency glass rule") == "none"

    solid = _declaration_list(_css_block(theme, "@utility glass-solid"))
    assert _assert_webkit_first(solid, "glass-solid") == "none", (
        "glass-solid is opaque, so it must turn the blur off rather than pay for one nobody sees"
    )

    # No other rule in the file may bring the losing order back.
    for match in re.finditer(r"(?<![-\w])backdrop-filter\s*:", theme):
        before = theme[:match.start()]
        block_start = max(before.rfind("{"), before.rfind("}"))
        assert "-webkit-backdrop-filter" in before[block_start:], (
            "A rule in theme.css lists the standard backdrop-filter before -webkit-backdrop-filter "
            f"(or without it): {theme[block_start:match.end() + 60]!r}"
        )

    print("Declaration order test passed!")
    return True


def test_production_css_build_keeps_the_standard_backdrop_filter():
    """The CSS that ships carries both declarations on every glass surface."""
    print("Testing the production CSS build...")

    assert (UI / "node_modules" / "@tailwindcss" / "node").is_dir(), (
        "Run `npm ci` in application/v2_ui first: this test builds theme.css with its packages"
    )

    completed = subprocess.run(
        [
            "node", "-e", BUILD_PROBE, str(UI),
            json.dumps([ACCOUNT_MENU_CLASS, SOLID_DRAWER_CLASS]), json.dumps(VITE_CSS_TARGET),
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert completed.returncode == 0, f"Building theme.css failed:\n{completed.stderr}"
    css = completed.stdout

    for selector, value in GLASS_RULES.items():
        rule, context = _rule_and_context(css, selector)
        assert rule.get("backdrop-filter") == value, (
            f"The build dropped the standard backdrop-filter from {selector}, so it does not blur in "
            f"Chrome, Edge or Android Chrome: {rule}"
        )
        assert rule.get("-webkit-backdrop-filter") == value, (
            f"The build dropped -webkit-backdrop-filter from {selector}, so it does not blur in Safari: {rule}"
        )
        assert context == ["@layer components"], f"Expected {selector} in the components layer, found {context}"

    reduced, reduced_context = _rule_and_context(css, REDUCED_TRANSPARENCY_SELECTOR)
    assert reduced.get("backdrop-filter") == "none" and reduced.get("-webkit-backdrop-filter") == "none", (
        f"Under reduced transparency the glass must stop blurring in every engine: {reduced}"
    )
    assert any("prefers-reduced-transparency" in prelude for prelude in reduced_context), (
        f"The rule without blur must apply only under reduced transparency, found {reduced_context}"
    )

    raised, _ = _rule_and_context(css, r".has-\[\#sidebar-account-menu\]\:z-40:has(#sidebar-account-menu)")
    assert raised.get("z-index") == "40", f"The rail must rise while its account menu is open: {raised}"

    card, card_context = _rule_and_context(css, ".glass-card")
    for name, value in CARD_SURFACE.items():
        assert card.get(name) == value, f"A card must keep the glass {name}, found {card}"
    assert not any(name in card for name in BLUR_PROPERTIES), (
        f"A card must not blur: a blurred card confines the dialogs it renders in place, found {card}"
    )
    assert card_context == ["@layer components"], f"Expected .glass-card in the components layer, found {card_context}"

    solid, _ = _rule_and_context(css, r".max-xl\:glass-solid")
    assert all(solid.get(name) == "none" for name in BLUR_PROPERTIES), (
        f"The opaque drawer surface must turn the blur off in every engine: {solid}"
    )

    print("Production CSS build test passed!")
    return True


def test_cards_take_the_glass_surface_without_the_blur():
    """Cards in a page use .glass-card; the blurred .glass stays with the chrome."""
    print("Testing the card surface...")

    theme = _read(THEME)
    card = dict(_declaration_list(_css_block(theme, ".glass-card {")))
    glass = dict(_declaration_list(_css_block(theme, ".glass {")))
    assert card == CARD_SURFACE, f".glass-card must be the glass surface, edge and shadow only, found {card}"
    assert {name: glass.get(name) for name in CARD_SURFACE} == CARD_SURFACE, (
        f".glass changed its surface, edge or shadow; keep .glass-card in step with it: {glass}"
    )

    primitives = _read(PRIMITIVES)
    assert "card: 'glass-card'," in primitives and "glass: 'glass'," in primitives, (
        "GlassPanel must offer the card surface and keep the blurred glass for chrome"
    )
    assert "elevation = 'card'," in primitives, (
        "GlassPanel's default must be the card: nearly every default panel is a card in a page"
    )

    section_card = _read(SECTION_CARD)
    assert "'glass-card glass-edge rounded-2xl'," in section_card, "SectionCard must use the card surface"
    editor_frame = _read(EDITOR_FRAME)
    assert 'className="glass-card glass-edge group/editor-section' in editor_frame, (
        "The editor's collapsible section must use the card surface, like its other sections"
    )
    for name, source in (("SectionCard.tsx", section_card), ("WorkspaceEditorFrame.tsx", editor_frame)):
        assert not re.search(r"""["'`]glass glass-edge""", source), f"{name} still draws a blurred card"

    print("Card surface test passed!")
    return True


def test_collapsed_rail_raises_itself_while_the_account_menu_is_open():
    """The rail's blur makes it a stacking context, so it rises while its menu hangs past it."""
    print("Testing the account menu on the collapsed rail...")

    sidebar = _read(SIDEBAR)
    assert "const panelId = 'sidebar-account-menu';" in sidebar, (
        "The account menu panel must keep the id the rail's :has() rule looks for"
    )
    assert re.search(r"\{open && \(\s*<div\s+id=\{panelId\}", sidebar), (
        "The account menu panel must exist only while the menu is open, or the rail stays raised"
    )
    assert f"!mobile && '{ACCOUNT_MENU_CLASS}'" in sidebar, (
        "The desktop rail must take z-40 while the account menu is open: its glass blur makes it a "
        "stacking context, so without this the composer covers the menu on the collapsed rail"
    )

    print("Account menu test passed!")
    return True


def test_reply_viewers_are_drawn_outside_glass_panels():
    """Viewers opened from a reply go to the reply's dialog or the body, with its typography."""
    print("Testing where reply viewers are drawn...")

    overlay = _read(OVERLAY)
    assert "createPortal(" in overlay, "MarkdownOverlay must portal the viewer out of the reply"
    assert "closest('[role=\"dialog\"][aria-modal=\"true\"]') ?? document.body" in overlay, (
        "A viewer must go into the dialog the reply sits in (so it stays above the plan editor's "
        "z-[70]) and into the body otherwise"
    )
    assert "clsx('contents', MARKDOWN_TYPOGRAPHY_CLASS)" in overlay, (
        "The viewer must keep the reply's markdown typography on a wrapper that draws no box"
    )

    typography = _read(TYPOGRAPHY)
    assert "export const MARKDOWN_TYPOGRAPHY_CLASS = clsx(" in typography
    for rule in ("[&_h2]:text-base", "[&_p]:my-2", "[&_th]:border", "[&_li.task-list-item]:list-none"):
        assert rule in typography, f"The markdown typography lost {rule}"

    markdown = _read(MARKDOWN)
    assert "className={MARKDOWN_TYPOGRAPHY_CLASS}" in markdown, (
        "AssistantMarkdown must use the shared typography, so the viewers match the reply"
    )
    assert "'[&_h2]:" not in markdown, "The typography must live in one place, lib/markdownTypography.ts"

    for file_name, viewers in REPLY_VIEWERS.items():
        source = _read(CHAT / file_name)
        assert "import { MarkdownOverlay } from './MarkdownOverlay';" in source, file_name
        for viewer in viewers:
            opened = len(re.findall(rf"<{viewer}\b", source))
            wrapped = len(re.findall(rf"<MarkdownOverlay>\s*<{viewer}\b", source))
            assert opened >= 1 and wrapped == opened, (
                f"{file_name} opens {viewer} {opened} time(s) but wraps {wrapped} in MarkdownOverlay; "
                "drawn in place, a fixed viewer covers only the glass panel the reply sits in"
            )

    print("Reply viewer placement test passed!")
    return True


if __name__ == "__main__":
    tests = [
        test_glass_rules_list_the_webkit_declaration_first,
        test_production_css_build_keeps_the_standard_backdrop_filter,
        test_cards_take_the_glass_surface_without_the_blur,
        test_collapsed_rail_raises_itself_while_the_account_menu_is_open,
        test_reply_viewers_are_drawn_outside_glass_panels,
    ]

    results = []
    for test in tests:
        print(f"\nRunning {test.__name__}...")
        try:
            results.append(bool(test()))
        except Exception as exc:  # noqa: BLE001 - surface any failure with a traceback
            print(f"Test failed: {exc}")
            import traceback

            traceback.print_exc()
            results.append(False)

    print(f"\nResults: {sum(results)}/{len(results)} tests passed")
    sys.exit(0 if all(results) else 1)
