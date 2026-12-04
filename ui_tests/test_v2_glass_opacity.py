# test_v2_glass_opacity.py
"""
Browser regressions for the administrator's glass opacity in the modern interface.
Version: 0.261.559
Implemented in: 0.261.559

The production color runtime, theme CSS and Appearance preview run in Chromium with the
production stylesheet; only HTTP is stubbed. A saved opacity has to reach every glass surface
in both modes, under an administrator's color scheme and under a user's own color mode; the
standard value (50) has to leave the palette's glass exactly as designed; dialogs and menus
must never get clearer; and the admin preview has to show an unsaved value on the page and
hand the page back when it closes. Screenshots of each state are written to
ui_tests/artifacts/glass-opacity for review.
"""

from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

import test_v2_orchestration_plan_editor as editor_tests


connect_options = editor_tests.connect_options
editor_assets = editor_tests.editor_assets
editor_browser = editor_tests.editor_browser
pytestmark = pytest.mark.ui
ARTIFACTS = Path(__file__).resolve().parent / "artifacts" / "glass-opacity"

SURFACES = ("surface-1", "surface-2", "surface-3", "surface-modal")
# The chrome surfaces fade below the standard value; dialogs and menus only ever fill.
CHROME = ("surface-1", "surface-2", "surface-3")
STANDARD = 50
# The palette's glass as theme.css and colorScheme.ts design it: (rgb, alpha) per surface.
SHIPPED = {
    "light": {
        "surface-1": ((255, 255, 255), 0.62),
        "surface-2": ((255, 255, 255), 0.74),
        "surface-3": ((255, 255, 255), 0.86),
        "surface-modal": ((252, 253, 255), 0.97),
        "solid": (255, 255, 255),
    },
    "dark": {
        "surface-1": ((255, 255, 255), 0.055),
        "surface-2": ((255, 255, 255), 0.085),
        "surface-3": ((255, 255, 255), 0.12),
        "surface-modal": ((22, 29, 46), 0.97),
        "solid": (16, 23, 40),
    },
}
SCHEME_ALPHAS = {
    "light": {"surface-1": 0.62, "surface-2": 0.74, "surface-3": 0.86, "surface-modal": 0.97},
    "dark": {"surface-1": 0.55, "surface-2": 0.7, "surface-3": 0.85, "surface-modal": 0.97},
}
PALETTE = {
    "accent": "#2563EB",
    "onAccent": "#FFFFFF",
    "backdrop": "#F4EFE6",
    "panel": "#FFF7ED",
    "border": "#E7D9C4",
    "text1": "#1F2937",
    "text2": "#4B5563",
    "ok": "#047857",
    "warn": "#B45309",
    "danger": "#B91C1C",
    "info": "#0E7490",
}
DARK_PALETTE = {
    **PALETTE,
    "accent": "#7EA0FF",
    "onAccent": "#0B1020",
    "backdrop": "#0B1220",
    "panel": "#1B2433",
    "border": "#334155",
    "text1": "#F1F5F9",
    "text2": "#B3C0D4",
}
ADMIN_SCHEME = {"light": PALETTE, "dark": DARK_PALETTE}
USER_MODE = {"name": "Harbor", "base": "dark", "colors": {**DARK_PALETTE, "panel": "#12283A"}}
# Alphas are stored as 8-bit hex in the build, and channels round to whole numbers.
ALPHA_TOLERANCE = 0.01
CHANNEL_TOLERANCE = 2

MEASURE = """
() => {
    const parse = (value) => {
        let match = value.match(/^rgba?\\((.+)\\)$/);
        let scale = 255;
        if (!match) {
            match = value.match(/^color\\(srgb (.+)\\)$/);
            scale = 1;
        }
        if (!match) {
            return { raw: value };
        }
        const parts = match[1].split(/[\\s,/]+/).filter(Boolean).map(Number);
        return {
            rgb: parts.slice(0, 3).map((part) => Math.round((part / scale) * 255)),
            alpha: parts.length > 3 ? parts[3] : 1,
            raw: value,
        };
    };
    const read = (token) => {
        const probe = document.createElement('div');
        probe.style.backgroundColor = `var(--${token})`;
        document.body.append(probe);
        const value = getComputedStyle(probe).backgroundColor;
        probe.remove();
        return parse(value);
    };
    const glass = document.createElement('div');
    glass.className = 'glass';
    document.body.append(glass);
    const glassColor = parse(getComputedStyle(glass).backgroundColor);
    glass.remove();
    return {
        tokens: Object.fromEntries(
            ['surface-1', 'surface-2', 'surface-3', 'surface-modal'].map((token) => [token, read(token)]),
        ),
        glass: glassColor,
        stylesheet: document.getElementById('sc-color-scheme')?.textContent ?? null,
        cached: localStorage.getItem('simplechat.v2.color-css'),
        inline: ['--glass-fill', '--glass-fade'].map((knob) => document.documentElement.style.getPropertyValue(knob)),
    };
}
"""


class GlassApi:
    """Serve the bundle and the user's saved preferences; refuse anything else."""

    def __init__(self, assets, settings):
        self.assets = assets
        self.settings = deepcopy(settings)
        self.unexpected = []

    def handle(self, route):
        request = route.request
        path = urlsplit(request.url).path
        if request.method == "GET" and path in self.assets:
            route.fulfill(path=str(self.assets[path]))
        elif path == "/favicon.ico":
            route.fulfill(status=204)
        elif path == "/api/user/settings" and request.method == "GET":
            route.fulfill(json={"settings": self.settings})
        elif path == "/api/user/settings" and request.method == "POST":
            self.settings.update(request.post_data_json["settings"])
            route.fulfill(json={"message": "User settings updated successfully"})
        else:
            self.unexpected.append(f"{request.method} {path}")
            route.fulfill(status=404, json={"error": "Unexpected test request."})


def hex_rgb(value):
    return tuple(int(value[index : index + 2], 16) for index in (1, 3, 5))


def knob_values(opacity):
    """--glass-fill and --glass-fade for an opacity, as glassOpacity.ts writes them."""
    fill = max(0, opacity - STANDARD) / (100 - STANDARD)
    fade = max(0, STANDARD - opacity) / STANDARD
    return [f"{round(fraction * 1000) / 10:g}%" for fraction in (fill, fade)]


def knob_text(opacity):
    """The declarations the color stylesheet carries for an opacity: none at the standard look."""
    if opacity == STANDARD:
        return ""
    fill, fade = knob_values(opacity)
    return f"html:root{{--glass-fill:{fill};--glass-fade:{fade};}}"


def expected_surfaces(design, solid, opacity):
    """Each surface after the knobs: tint faded (chrome only), then mixed toward solid."""
    fill = max(0, opacity - STANDARD) / (100 - STANDARD)
    fade = max(0, STANDARD - opacity) / STANDARD
    result = {}
    for token, (rgb, alpha) in design.items():
        faded = alpha * (1 - fade) if token in CHROME else alpha
        mixed = faded * (1 - fill) + fill
        channels = tuple((channel * faded * (1 - fill) + target * fill) / mixed for channel, target in zip(rgb, solid))
        result[token] = (channels, mixed)
    return result


def assert_surfaces(measured, expected, label):
    for token, (rgb, alpha) in expected.items():
        actual = measured["tokens"][token]
        assert "alpha" in actual, f"{label}: {token} did not resolve to a color: {actual}"
        assert abs(actual["alpha"] - alpha) <= ALPHA_TOLERANCE, (
            f"{label}: {token} alpha {actual['alpha']} != {alpha:.3f} ({actual['raw']})"
        )
        if alpha > 0.02:
            assert all(abs(a - b) <= CHANNEL_TOLERANCE for a, b in zip(actual["rgb"], rgb)), (
                f"{label}: {token} color {actual['rgb']} != {[round(c) for c in rgb]} ({actual['raw']})"
            )
    assert measured["glass"] == measured["tokens"]["surface-1"], (
        f"{label}: a .glass element must paint --surface-1: {measured['glass']}"
    )


def design_for(variant, mode):
    """The palette's glass and solid color for a variant: shipped, admin scheme or user mode."""
    if variant == "shipped":
        design = dict(SHIPPED[mode])
        return {token: design[token] for token in SURFACES}, design["solid"]
    palette = USER_MODE["colors"] if variant == "user-mode" else ADMIN_SCHEME[mode]
    base = USER_MODE["base"] if variant == "user-mode" else mode
    panel = hex_rgb(palette["panel"])
    return {token: (panel, SCHEME_ALPHAS[base][token]) for token in SURFACES}, panel


@pytest.fixture
def glass_page(editor_browser, editor_assets):
    opened = []

    def make(*, mode="light", user_mode=False):
        context = editor_browser.new_context(viewport={"width": 1280, "height": 860})
        page = context.new_page()
        settings = {
            "darkModeEnabled": mode == "dark",
            "v2ColorMode": "custom" if user_mode else mode,
            "v2CustomColorMode": USER_MODE if user_mode else None,
        }
        api = GlassApi(editor_assets, settings)
        errors = []
        page.route("**/*", api.handle)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
        opened.append((context, api, errors))
        page.goto(editor_tests.ORIGIN + editor_tests.HARNESS)
        page.wait_for_function("() => Boolean(window.OrchHarness)")
        for url in editor_assets:
            if url.endswith(".css"):
                page.add_style_tag(url=editor_tests.ORIGIN + url)
        return page

    yield make
    for context, api, errors in opened:
        context.close()
        assert not api.unexpected, f"Unexpected browser requests: {api.unexpected}"
        assert not errors, f"Unexpected browser errors: {errors}"


def mount_shell(page, settings):
    page.evaluate(
        """async (settings) => {
            const H = window.OrchHarness;
            H.reset();
            H.stores.bootstrap.useBootstrapStore.setState({data: {
                features: {}, settings,
                user: {id: 'glass-tester', display_name: 'Glass tester'},
                branding: {app_title: 'SimpleChat'},
                catalogs: {models: [], agents: [], prompts: []},
                scope: {groups: [], public_workspaces: []},
                orchestration: {enabled: false, capabilities: []},
            }});
            await H.stores.userSettings.useUserSettingsStore.getState().load();
            H.stores.ui.hydrateUiPreferences(H.stores.userSettings.useUserSettingsStore.getState().settings);
            H.mount('mount-a', 'ColorModeExperience', {}, {initialEntries: ['/settings']});
        }""",
        settings,
    )
    expect(page.get_by_text("Color mode", exact=True)).to_be_visible()


def save_opacity(page, settings, opacity):
    """Deliver a saved value the way a bootstrap refresh does, and wait for the stylesheet."""
    page.evaluate(
        """(settings) => {
            const store = window.OrchHarness.stores.bootstrap.useBootstrapStore;
            store.setState({data: {...store.getState().data, settings}});
        }""",
        {**settings, "v2_glass_opacity_percent": opacity},
    )
    knobs = knob_text(opacity)
    page.wait_for_function(
        """(knobs) => {
            const css = document.getElementById('sc-color-scheme')?.textContent ?? '';
            return knobs ? css.endsWith(knobs) : !css.includes('--glass-');
        }""",
        arg=knobs,
    )


# A user's color mode has a single base, so it is checked once, on its dark base.
@pytest.mark.parametrize(
    ("variant", "mode"),
    [
        ("shipped", "light"),
        ("shipped", "dark"),
        ("admin-scheme", "light"),
        ("admin-scheme", "dark"),
        ("user-mode", "dark"),
    ],
)
def test_saved_opacity_sets_every_glass_surface(glass_page, variant, mode):
    page = glass_page(mode=mode, user_mode=variant == "user-mode")
    settings = {"allow_user_custom_color_modes": True}
    if variant == "admin-scheme":
        settings["v2_color_scheme"] = ADMIN_SCHEME
    mount_shell(page, {**settings, "v2_glass_opacity_percent": STANDARD})
    design, solid = design_for(variant, mode)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)

    for opacity in (STANDARD, 25, 75, 100, STANDARD):
        save_opacity(page, settings, opacity)
        measured = page.evaluate(MEASURE)
        label = f"{variant}/{mode}/{opacity}"
        assert_surfaces(measured, expected_surfaces(design, solid, opacity), label)
        knobs = knob_text(opacity)
        if knobs:
            assert measured["cached"] and measured["cached"].endswith(knobs), (
                f"{label}: the first-paint cache must carry the opacity: {measured['cached']}"
            )
        elif variant == "shipped":
            assert measured["stylesheet"] is None and measured["cached"] is None, (
                f"{label}: the standard look with the shipped colors needs no stylesheet"
            )
        page.screenshot(path=str(ARTIFACTS / f"shell-{variant}-{mode}-{opacity}.png"))


def test_out_of_range_and_malformed_values_are_contained(glass_page):
    page = glass_page(mode="light")
    settings = {"allow_user_custom_color_modes": True}
    mount_shell(page, {**settings, "v2_glass_opacity_percent": STANDARD})
    design, solid = design_for("shipped", "light")

    for stored, applied in ((500, 100), (-20, 25), ("75", 75), ("solid", STANDARD), (None, STANDARD)):
        page.evaluate(
            """(settings) => {
                const store = window.OrchHarness.stores.bootstrap.useBootstrapStore;
                store.setState({data: {...store.getState().data, settings}});
            }""",
            {**settings, "v2_glass_opacity_percent": stored},
        )
        knobs = knob_text(applied)
        page.wait_for_function(
            """(knobs) => {
                const css = document.getElementById('sc-color-scheme')?.textContent ?? '';
                return knobs ? css.endsWith(knobs) : !css.includes('--glass-');
            }""",
            arg=knobs,
        )
        assert_surfaces(page.evaluate(MEASURE), expected_surfaces(design, solid, applied), f"stored {stored!r}")


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_admin_preview_shows_the_draft_and_hands_the_page_back(glass_page, mode):
    page = glass_page(mode=mode)
    saved_opacity = 75
    settings = {"allow_user_custom_color_modes": True, "v2_glass_opacity_percent": saved_opacity}
    mount_shell(page, settings)
    page.wait_for_function(
        "(knobs) => (document.getElementById('sc-color-scheme')?.textContent ?? '').endsWith(knobs)",
        arg=knob_text(saved_opacity),
    )
    design, solid = design_for("shipped", mode)
    saved = page.evaluate(MEASURE)
    assert_surfaces(saved, expected_surfaces(design, solid, saved_opacity), f"{mode}/saved")
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    # Float the preview over the shell so it can be seen and photographed without scrolling.
    page.evaluate(
        """() => {
            document.getElementById('mount-b').style.cssText =
                'position:fixed;right:24px;bottom:24px;width:640px;z-index:100;padding:0 16px;'
                + 'border-radius:12px;background:var(--surface-solid)';
        }"""
    )

    # The admin page passes the draft as readSibling gives it: a string.
    for draft in ("100", "50", "25", "75"):
        page.evaluate(
            "(value) => window.OrchHarness.mount('mount-b', 'GlassOpacityPreview', {value})",
            draft,
        )
        preview = page.get_by_test_id("glass-opacity-preview")
        expect(preview).to_be_visible()
        page.wait_for_function(
            """([fill, fade]) => {
                const style = document.documentElement.style;
                return style.getPropertyValue('--glass-fill') === fill
                    && style.getPropertyValue('--glass-fade') === fade;
            }""",
            arg=knob_values(int(draft)),
        )
        measured = page.evaluate(MEASURE)
        assert_surfaces(measured, expected_surfaces(design, solid, int(draft)), f"{mode}/draft {draft}")
        assert measured["stylesheet"] == saved["stylesheet"], "The preview must not touch the saved stylesheet"
        panel = page.locator("[data-sample='panel']")
        menu = page.locator("[data-sample='menu']")
        assert panel.evaluate("(el) => getComputedStyle(el).backgroundColor") == measured["tokens"]["surface-1"]["raw"]
        assert menu.evaluate("(el) => getComputedStyle(el).backgroundColor") == measured["tokens"]["surface-modal"]["raw"]
        preview.screenshot(path=str(ARTIFACTS / f"preview-{mode}-{draft}.png"))

    page.evaluate("(value) => window.OrchHarness.mount('mount-b', 'GlassOpacityPreview', {value})", "100")
    page.wait_for_function("() => document.documentElement.style.getPropertyValue('--glass-fill') === '100%'")
    page.evaluate("() => window.OrchHarness.unmount('mount-b')")
    handed_back = page.evaluate(MEASURE)
    assert handed_back["inline"] == ["", ""], f"Closing the preview must remove its knobs: {handed_back['inline']}"
    assert_surfaces(handed_back, expected_surfaces(design, solid, saved_opacity), f"{mode}/after preview")
