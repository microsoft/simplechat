#!/usr/bin/env python3
# test_v2_conversation_drawer_phone_surface.py
"""
Functional test for the conversation drawer's solid surface on phones.
Version: 0.261.554
Implemented in: 0.261.554

This test ensures that the V2 conversation drawer, which holds the Orchestrate plan panel,
has a solid surface wherever it lies over the chat. From the xl breakpoint the drawer sits
beside the chat; below it, the drawer lies over the chat, and the glass surface it has
beside the chat (62% white in light mode, 5.5% in dark) let the user's message, the plan
card and its Approve button show through the plan text. Below xl the drawer now takes the
`glass-solid` utility: the page backdrop painted under its usual glass surface, so it keeps
the color it has beside the chat and nothing behind it shows.

The last test compiles theme.css with the Tailwind compiler, the Lightning CSS optimizer
and the esbuild minifier the production build runs (from application/v2_ui/node_modules,
which CI installs before this suite). That optimizer is where the glass blur was lost: it
keeps only the -webkit-backdrop-filter of each glass rule, which Chromium ignores, so the
surface is checked in the CSS that ships rather than only in the source.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
UI = REPO_ROOT / "application" / "v2_ui"
V2_SRC = UI / "src"
APP_DIR = REPO_ROOT / "application" / "single_app"

DRAWER = V2_SRC / "components" / "chat" / "ConversationDrawer.tsx"
THEME = V2_SRC / "styles" / "theme.css"
COLOR_SCHEME = V2_SRC / "lib" / "colorScheme.ts"

SOLID_BACKGROUND_COLOR = "var(--backdrop-base)"
SOLID_BACKGROUND_IMAGE = "linear-gradient(var(--surface-1), var(--surface-1))"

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


def _drawer_classes():
    """The class names on the drawer's <aside>, in source order."""
    source = _read(DRAWER)
    match = re.search(
        r'<aside\s+aria-label="Conversation details"\s+className="([^"]+)"', source
    )
    assert match, "ConversationDrawer.tsx no longer renders the drawer as an <aside> with a static class list"
    return match.group(1).split()


def _css_block(css, opener):
    """The body of the first `opener { ... }` block in readable CSS."""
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


def _declarations(body):
    """A CSS declaration block as a dict, with comments dropped and whitespace in values collapsed."""
    result = {}
    for part in re.sub(r"/\*.*?\*/", "", body, flags=re.S).split(";"):
        if ":" in part:
            name, value = part.split(":", 1)
            result[name.strip()] = re.sub(r"\s+", " ", value.strip()).replace(", ", ",")
    return result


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
    return _declarations(body), [prelude for prelude in stack if prelude.startswith("@")]


def test_drawer_takes_the_solid_surface_exactly_where_it_lies_over_the_chat():
    """`glass-solid` applies below the breakpoint where the drawer stops sitting beside the chat."""
    print("Testing where the drawer takes the solid surface...")

    classes = _drawer_classes()
    assert "glass" in classes, "The drawer must keep the glass surface it has beside the chat"
    assert "absolute" in classes, "Expected the drawer to lie over the chat below its breakpoint"

    static_variants = [name.split(":")[0] for name in classes if name.endswith(":static")]
    assert len(static_variants) == 1, (
        f"Expected one breakpoint where the drawer moves beside the chat, found {static_variants}"
    )
    breakpoint = static_variants[0]

    solid = [name for name in classes if name.split(":")[-1] == "glass-solid"]
    assert solid == [f"max-{breakpoint}:glass-solid"], (
        f"The drawer lies over the chat below {breakpoint}, so it must take max-{breakpoint}:glass-solid "
        f"and nothing else from glass-solid (found {solid}); applying it at every width would change "
        "the desktop drawer"
    )

    print("Drawer surface placement test passed!")
    return True


def test_solid_surface_is_the_glass_over_an_opaque_page_backdrop():
    """The utility paints an opaque backdrop under the drawer's glass in every color scheme."""
    print("Testing the solid surface definition...")

    theme = _read(THEME)
    solid = _declarations(_css_block(theme, "@utility glass-solid"))
    assert solid.get("background-color") == SOLID_BACKGROUND_COLOR, (
        f"glass-solid must start from the page backdrop, found {solid}"
    )
    assert solid.get("background-image") == SOLID_BACKGROUND_IMAGE.replace(", ", ","), (
        f"glass-solid must lay the glass surface over that backdrop, found {solid}"
    )

    glass = _declarations(_css_block(theme, ".glass {"))
    assert glass.get("background-color") == "var(--surface-1)", (
        "glass-solid reproduces the .glass surface; update it if .glass changes surface"
    )

    # The backdrop is what makes the surface opaque, so it must never carry alpha: the shipped
    # light and dark values are six-digit hex, and a custom palette sets it from a color the
    # client and the server both accept only as #RRGGBB.
    for opener in (":root {", ".dark {"):
        value = _declarations(_css_block(theme, opener)).get("--backdrop-base", "")
        assert re.fullmatch(r"#[0-9a-fA-F]{6}", value), (
            f"--backdrop-base in {opener[:-2]} must be an opaque #RRGGBB color, found {value!r}"
        )

    scheme = _read(COLOR_SCHEME)
    assert "'--backdrop-base': palette.backdrop," in scheme, (
        "A custom color scheme must set --backdrop-base from its validated backdrop color"
    )
    assert "const HEX_COLOR = /^#?([0-9a-f]{6})$/i;" in scheme, (
        "Client palette colors must stay six-digit hex, without alpha"
    )
    server = _read(APP_DIR / "functions_color_schemes.py")
    assert "_HEX_COLOR = re.compile(r'^#?([0-9A-Fa-f]{6})$')" in server, (
        "Server palette colors must stay six-digit hex, without alpha"
    )

    print("Solid surface definition test passed!")
    return True


def test_production_css_build_keeps_the_solid_surface():
    """The CSS that ships carries the solid surface below xl and leaves the desktop drawer alone."""
    print("Testing the production CSS build...")

    assert (UI / "node_modules" / "@tailwindcss" / "node").is_dir(), (
        "Run `npm ci` in application/v2_ui first: this test builds theme.css with its packages"
    )

    classes = _drawer_classes()
    completed = subprocess.run(
        ["node", "-e", BUILD_PROBE, str(UI), json.dumps(classes), json.dumps(VITE_CSS_TARGET)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert completed.returncode == 0, f"Building theme.css failed:\n{completed.stderr}"
    css = completed.stdout

    solid, solid_context = _rule_and_context(css, r".max-xl\:glass-solid")
    assert solid.get("background-color") == SOLID_BACKGROUND_COLOR, (
        f"The build dropped or changed the solid backdrop: {solid}"
    )
    assert solid.get("background-image") == SOLID_BACKGROUND_IMAGE.replace(", ", ","), (
        f"The build dropped or changed the glass layer over the backdrop: {solid}"
    )
    assert solid_context[:1] == ["@layer utilities"], (
        f"glass-solid must sit in the utilities layer to outrank .glass, found {solid_context}"
    )
    below_xl = [prelude for prelude in solid_context if prelude.startswith("@media")]
    assert len(below_xl) == 1 and "80rem" in below_xl[0] and (
        "not all and" in below_xl[0] or "<" in below_xl[0] or "max-width" in below_xl[0]
    ), f"glass-solid must apply only below the xl breakpoint (80rem), found {below_xl}"

    beside, beside_context = _rule_and_context(css, r".xl\:static")
    assert beside.get("position") == "static"
    from_xl = [prelude for prelude in beside_context if prelude.startswith("@media")]
    assert len(from_xl) == 1 and "80rem" in from_xl[0] and "not all" not in from_xl[0], (
        f"The drawer must move beside the chat at the same 80rem breakpoint, found {from_xl}"
    )

    glass, glass_context = _rule_and_context(css, ".glass")
    assert glass.get("background-color") == "var(--surface-1)", (
        f"The drawer's desktop surface changed: {glass}"
    )
    assert glass_context == ["@layer components"], (
        f"Expected .glass in the components layer, found {glass_context}"
    )

    print("Production CSS build test passed!")
    return True


if __name__ == "__main__":
    tests = [
        test_drawer_takes_the_solid_surface_exactly_where_it_lies_over_the_chat,
        test_solid_surface_is_the_glass_over_an_opaque_page_backdrop,
        test_production_css_build_keeps_the_solid_surface,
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
