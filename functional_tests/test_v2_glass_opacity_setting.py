#!/usr/bin/env python3
# test_v2_glass_opacity_setting.py
"""
Functional test for the admin glass opacity setting in the modern interface.
Version: 0.261.559
Implemented in: 0.261.559

This test ensures that administrators can set how solid the V2 glass surfaces are from Admin
Settings > Appearance: the field and its live preview are declared in the appearance section,
saves are clamped to the slider's bounds, the value reaches every user's bootstrap settings,
the browser mirror of the bounds matches the server's, the browser maps the value to the two
theme.css knobs the same way on every input, and every --surface-* token is built from the
palette's glass and those knobs -- in the source and in the CSS the production build ships.

The last two tests need application/v2_ui/node_modules (CI installs it before this suite): one
bundles the browser module with esbuild and runs it in Node, the other compiles theme.css with
the Tailwind compiler, the Lightning CSS optimizer and the esbuild minifier the build runs.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))
# The real functions_settings for sanitization; test_support.app_stubs passes settings through.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

# Importing functions_settings opens a Cosmos client. Under pytest, conftest.py has already put
# the in-memory client in place when no account is configured; run as a script, do the same here.
if __name__ == "__main__":
    from test_support.offline_cosmos import install_offline_cosmos  # noqa: E402

    install_offline_cosmos()

import functions_settings as settings_module  # noqa: E402
from test_support.app_stubs import import_app_module  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = REPO_ROOT / "application" / "single_app"
UI = REPO_ROOT / "application" / "v2_ui"
THEME = UI / "src" / "styles" / "theme.css"
GLASS_MODULE = UI / "src" / "lib" / "glassOpacity.ts"
COLOR_SCHEME = UI / "src" / "lib" / "colorScheme.ts"
ADMIN_PAGE = UI / "src" / "pages" / "AdminSettingsPage.tsx"

fields_module = import_app_module("admin_settings_fields")

KEY = "v2_glass_opacity_percent"
CHROME_SURFACES = ("surface-1", "surface-2", "surface-3")
# The three chrome surfaces fade and fill; dialogs and menus only fill.
EXPECTED_MIX = {
    **{
        name: (
            f"color-mix(in srgb, color-mix(in srgb, var(--{name}-base), transparent var(--glass-fade)), "
            "var(--surface-solid) var(--glass-fill))"
        )
        for name in CHROME_SURFACES
    },
    "surface-modal": "color-mix(in srgb, var(--surface-modal-base), var(--surface-solid) var(--glass-fill))",
}

# Vite 6 minifies CSS with esbuild for its default build target ('modules').
VITE_CSS_TARGET = ["es2020", "edge88", "firefox78", "chrome87", "safari14"]

# Builds theme.css the way @tailwindcss/vite does in a production build: compile, then
# Tailwind's optimize (Lightning CSS); Vite then minifies with esbuild.
BUILD_PROBE = r"""
const { createRequire } = require('node:module');
const fs = require('node:fs');
const path = require('node:path');
const [ui, targetJson] = process.argv.slice(1);
const uiRequire = createRequire(path.join(ui, 'package.json'));
const { compile, optimize } = uiRequire('@tailwindcss/node');
const esbuild = uiRequire('esbuild');
(async () => {
    const themePath = path.join(ui, 'src', 'styles', 'theme.css');
    const compiler = await compile(fs.readFileSync(themePath, 'utf8'), {
        base: path.dirname(themePath),
        onDependency() {},
    });
    const optimized = optimize(compiler.build(['bg-surface-1']), { minify: true }).code;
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

# Runs the browser module and the color stylesheet builder on fixed inputs and prints the results.
LOGIC_PROBE = """
import {
    GLASS_OPACITY_DEFAULT,
    GLASS_OPACITY_MAX,
    GLASS_OPACITY_MIN,
    glassOpacityDeclarations,
    glassOpacityKnobs,
    normalizeGlassOpacity,
} from '../src/lib/glassOpacity';
import { buildColorSchemeCss } from '../src/lib/colorScheme';

const palette = {
    accent: '#0F7B6C', onAccent: '#FFFFFF', backdrop: '#EEF2FB', panel: '#FFFFFF', border: '#DCE3EE',
    text1: '#0F172A', text2: '#475569', ok: '#059669', warn: '#D97706', danger: '#DC2626', info: '#0E7490',
};
const inputs = [50, 100, 25, 75, 0, 500, -20, 62.4, 33, '75', ' 60 ', 'solid', '', null, undefined, true, NaN, Infinity];
console.log(JSON.stringify({
    bounds: [GLASS_OPACITY_MIN, GLASS_OPACITY_DEFAULT, GLASS_OPACITY_MAX],
    normalized: inputs.map((value) => normalizeGlassOpacity(value)),
    knobs: [25, 33, 50, 75, 100].map((value) => glassOpacityKnobs(value)),
    standardDeclarations: glassOpacityDeclarations(50),
    css: {
        standard: buildColorSchemeCss({ scheme: null, custom: null, glassOpacity: 50 }),
        omitted: buildColorSchemeCss({ scheme: null, custom: null }),
        solid: buildColorSchemeCss({ scheme: null, custom: null, glassOpacity: 100 }),
        scheme: buildColorSchemeCss({ scheme: { light: palette, dark: palette }, custom: null, glassOpacity: 25 }),
        custom: buildColorSchemeCss({
            scheme: null,
            custom: { name: 'Mine', base: 'dark', colors: palette },
            glassOpacity: '75',
        }),
    },
}));
"""


def _read(path):
    return path.read_text(encoding="utf-8")


def _appearance_fields():
    return [field for section_id, field in fields_module.iter_fields() if section_id == "appearance-section"]


def _block(css, opener):
    """The body of the first rule that starts with ``opener`` (a selector and its brace)."""
    start = css.find(opener)
    assert start >= 0, f"theme.css has no {opener!r} rule"
    body_start = start + len(opener)
    return css[body_start : css.index("\n}", body_start)]


def _declarations(body):
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body))


def test_version_is_at_least_implementation_version():
    """The app version includes this feature."""
    assert_app_version_at_least("0.261.559")


def test_appearance_declares_the_slider_and_its_preview():
    """A range field on the slider's scale, followed by the live preview."""
    print("Testing the Appearance field...")
    fields = _appearance_fields()
    keys = [field.get("key") or field.get("component") for field in fields]
    assert KEY in keys, f"{KEY} is not in the appearance section: {keys}"
    field = fields[keys.index(KEY)]
    assert field["type"] == "range"
    assert field["min"] == fields_module.GLASS_OPACITY_MIN_PERCENT == 25
    assert field["max"] == fields_module.GLASS_OPACITY_MAX_PERCENT == 100
    assert field["default"] == fields_module.GLASS_OPACITY_DEFAULT_PERCENT == 50
    assert field["step"] == 5 and field["suffix"] == "%"
    assert (field["default"] - field["min"]) % field["step"] == 0, "The standard look must sit on a slider step"
    preview = fields[keys.index(KEY) + 1]
    assert preview == {**preview, "type": "component", "component": "glass-opacity-preview"}, preview
    assert "case 'glass-opacity-preview':" in _read(ADMIN_PAGE), "The admin page must render the preview"
    assert f"readSibling('{KEY}')" in _read(ADMIN_PAGE), "The preview must follow the unsaved value"
    print("Appearance field test passed!")
    return True


def test_saves_are_clamped_to_the_slider():
    """The settings PATCH keeps a saved value inside the slider's range."""
    print("Testing save normalization...")
    normalize = fields_module.normalize_admin_settings_updates
    for submitted, stored in ((75, 75), ("70", 70), (500, 100), (0, 25), (-5, 25), (62.9, 62)):
        normalized, errors, _ = normalize({KEY: submitted})
        assert not errors, errors
        assert normalized[KEY] == stored, (submitted, normalized)
    normalized, errors, _ = normalize({KEY: "solid"})
    assert KEY in errors and KEY not in normalized, (normalized, errors)
    print("Save normalization test passed!")
    return True


def test_every_user_receives_the_setting():
    """A default exists, and sanitization passes the value to the V2 bootstrap."""
    print("Testing defaults and sanitization...")
    assert f"'{KEY}': 50," in _read(APP_ROOT / "functions_settings.py")
    sanitized = settings_module.sanitize_settings_for_user({KEY: 80, "azure_openai_gpt_key": "x"})
    assert sanitized[KEY] == 80, sanitized
    assert "azure_openai_gpt_key" not in sanitized
    runtime = _read(UI / "src" / "lib" / "useColorSchemeRuntime.ts")
    assert f"?.{KEY}" in runtime and "glassOpacity," in runtime, (
        "useColorSchemeRuntime must read the setting from the bootstrap and pass it to the stylesheet"
    )
    print("Defaults and sanitization test passed!")
    return True


def test_browser_bounds_mirror_the_server():
    """glassOpacity.ts clamps to the same bounds the PATCH does."""
    source = _read(GLASS_MODULE)
    for name, value in (
        ("GLASS_OPACITY_MIN", fields_module.GLASS_OPACITY_MIN_PERCENT),
        ("GLASS_OPACITY_MAX", fields_module.GLASS_OPACITY_MAX_PERCENT),
        ("GLASS_OPACITY_DEFAULT", fields_module.GLASS_OPACITY_DEFAULT_PERCENT),
    ):
        assert f"export const {name} = {value};" in source, f"{name} must be {value} in glassOpacity.ts"
    return True


def test_theme_builds_every_surface_from_the_palette_glass():
    """Palettes set *-base tokens; one rule mixes them with the knobs for light and dark."""
    print("Testing theme.css...")
    theme = _read(THEME)
    light = _declarations(_block(theme, ":root {"))
    dark = _declarations(_block(theme, ".dark {"))
    for declarations, mode in ((light, "light"), (dark, "dark")):
        for name in (*CHROME_SURFACES, "surface-modal"):
            assert f"--{name}-base" in declarations, f"{mode} must design --{name}-base"
            assert f"--{name}" not in declarations, f"{mode} must not set --{name} past the opacity"
        assert "--surface-solid" in declarations, f"{mode} needs the solid surface the knobs mix toward"
    assert light["--glass-fill"] == "0%" and light["--glass-fade"] == "0%"
    mixed = _declarations(_block(theme, ":root,\n.dark {"))
    for name, expression in EXPECTED_MIX.items():
        assert mixed.get(f"--{name}") == expression, f"--{name} is {mixed.get(f'--{name}')!r}"

    scheme = _read(COLOR_SCHEME)
    for name in (*CHROME_SURFACES, "surface-modal"):
        assert f"'--{name}-base': rgba(palette.panel," in scheme, f"Palettes must set --{name}-base"
        assert f"'--{name}': " not in scheme, f"A palette must not set --{name} past the opacity"
    print("theme.css test passed!")
    return True


def test_browser_maps_the_setting_to_the_knobs():
    """The bundled browser module clamps, maps and writes the knobs the same way every time."""
    print("Testing the browser mapping...")
    assert (UI / "node_modules" / "esbuild").is_dir(), (
        "Run `npm ci` in application/v2_ui first: this test bundles glassOpacity.ts with its esbuild"
    )
    # Written inside node_modules so the probe's relative imports reach src/ and bare imports resolve.
    probe = UI / "node_modules" / ".cache-glass-opacity-probe.ts"
    bundle = UI / "node_modules" / ".cache-glass-opacity-probe.mjs"
    probe.write_text(LOGIC_PROBE, encoding="utf-8")
    try:
        subprocess.run(
            [
                "npx", "esbuild", str(probe), "--bundle", "--platform=node", "--format=esm",
                "--packages=external", f"--outfile={bundle}", "--log-level=error",
            ],
            cwd=str(UI),
            check=True,
            shell=(sys.platform == "win32"),
        )
        completed = subprocess.run(
            ["node", str(bundle)], cwd=str(UI), capture_output=True, text=True, encoding="utf-8",
        )
    finally:
        for path in (probe, bundle):
            if path.exists():
                path.unlink()
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)

    assert result["bounds"] == [25, 50, 100]
    # [50, 100, 25, 75, 0, 500, -20, 62.4, 33, '75', ' 60 ', 'solid', '', null, undefined, true, NaN, Infinity]
    assert result["normalized"] == [50, 100, 25, 75, 25, 100, 25, 62, 33, 75, 60, 50, 50, 50, 50, 50, 50, 50]
    assert result["knobs"] == [
        {"--glass-fill": "0%", "--glass-fade": "50%"},
        {"--glass-fill": "0%", "--glass-fade": "34%"},
        {"--glass-fill": "0%", "--glass-fade": "0%"},
        {"--glass-fill": "50%", "--glass-fade": "0%"},
        {"--glass-fill": "100%", "--glass-fade": "0%"},
    ]
    assert result["standardDeclarations"] == {}

    css = result["css"]
    assert css["standard"] == "" and css["omitted"] == "", "The standard look needs no stylesheet"
    assert css["solid"] == "html:root{--glass-fill:100%;--glass-fade:0%;}"
    assert css["scheme"].startswith("html:root{--backdrop-base:#EEF2FB;")
    assert "--surface-1-base:rgb(255 255 255 / 0.62);" in css["scheme"]
    assert "html.dark{" in css["scheme"] and "--surface-1:" not in css["scheme"]
    assert css["scheme"].endswith("}html:root{--glass-fill:0%;--glass-fade:50%;}")
    assert css["custom"].startswith("html:root,html.dark{") and "--surface-1-base:rgb(255 255 255 / 0.55);" in css["custom"]
    assert css["custom"].endswith("}html:root{--glass-fill:50%;--glass-fade:0%;}")
    print("Browser mapping test passed!")
    return True


def test_production_css_build_keeps_the_mixed_surfaces():
    """The CSS that ships mixes every surface, with the palette's glass where color-mix is missing."""
    print("Testing the production CSS build...")
    assert (UI / "node_modules" / "@tailwindcss" / "node").is_dir(), (
        "Run `npm ci` in application/v2_ui first: this test builds theme.css with its packages"
    )
    completed = subprocess.run(
        ["node", "-e", BUILD_PROBE, str(UI), json.dumps(VITE_CSS_TARGET)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert completed.returncode == 0, f"Building theme.css failed:\n{completed.stderr}"
    css = re.sub(r"\s+", "", completed.stdout)

    for name, expression in EXPECTED_MIX.items():
        values = set(re.findall(rf"--{name}:([^;}}]+)", css))
        assert values == {f"var(--{name}-base)", expression.replace(" ", "")}, (
            f"--{name} must ship as the mix, falling back to the palette's glass: {values}"
        )
        mixed = css.index(f"--{name}:{expression.replace(' ', '')}")
        supports = css.rfind("@supports", 0, mixed)
        assert supports >= 0 and "color-mix" in css[supports : css.index("{", supports)], (
            f"The mixed --{name} must be guarded by an @supports color-mix check"
        )
    assert "--glass-fill:0%" in css and "--glass-fade:0%" in css
    for selector, token in ((".glass{", "surface-1"), (".glass-modal{", "surface-modal")):
        start = css.index(selector)
        assert f"background-color:var(--{token})" in css[start : css.index("}", start)], selector
    assert "bg-surface-1{background-color:var(--surface-1)}" in css.replace("\\", "")
    print("Production CSS build test passed!")
    return True


if __name__ == "__main__":
    tests = [
        test_version_is_at_least_implementation_version,
        test_appearance_declares_the_slider_and_its_preview,
        test_saves_are_clamped_to_the_slider,
        test_every_user_receives_the_setting,
        test_browser_bounds_mirror_the_server,
        test_theme_builds_every_surface_from_the_palette_glass,
        test_browser_maps_the_setting_to_the_knobs,
        test_production_css_build_keeps_the_mixed_surfaces,
    ]
    results = []
    for test in tests:
        try:
            test()
            results.append(True)
        except Exception as error:  # noqa: BLE001 - report every failure, then exit non-zero
            import traceback

            print(f"Test failed: {test.__name__}: {error}")
            traceback.print_exc()
            results.append(False)
    print(f"\n{sum(results)}/{len(results)} tests passed")
    sys.exit(0 if all(results) else 1)
