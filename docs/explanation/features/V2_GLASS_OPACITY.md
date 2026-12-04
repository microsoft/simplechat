# V2 Glass Opacity

## Overview

Administrators can set how solid the modern (V2) interface's glass surfaces look: the navigation rail, the header, the composer, cards, drawers, menus and dialogs. The setting is one slider under **Admin Settings > Appearance > Branding > Appearance**. It applies to everyone, in light mode and dark mode, with the shipped colors, an administrator's color scheme or a user's own color mode.

- **Version:** 0.261.559 (`application/single_app/config.py`)
- **Scope:** V2 interface only. The classic interface has no glass surfaces and is unchanged. The public standalone pages (`modern-standalone.css`: the signed-out landing page, the rate-limit page and the like) keep the standard glass, as they keep the shipped colors.
- **Dependencies:**
  - Builds on [V2 Custom Color Schemes](V2_CUSTOM_COLOR_SCHEMES.md): the value travels in the same generated stylesheet and first-paint cache.
  - CSS `color-mix()`, which every browser the V2 interface supports has. No new npm or Python packages.

## Technical Specifications

### The scale

The slider runs from 25% to 100% in steps of 5. The default is 50%.

| Value | Look |
|-------|------|
| 100% | Fully solid: every surface is its palette's solid panel color. |
| 75% | Halfway from the standard glass to solid. |
| 50% | The standard frosted glass, exactly as the palette designs it. |
| 25% | Half the standard tint, so more of the backdrop shows through. |

Above 50%, every surface is mixed toward its solid color. Below 50%, part of the tint of the chrome surfaces (`--surface-1`, `--surface-2`, `--surface-3`) is taken away. Dialog and menu surfaces (`--surface-modal`) only ever get more solid, because text behind a dialog or menu must never read through it. The slider stops at 25%, half the standard tint, so text on a panel that lies over other content (a drawer over the chat, the composer over messages) keeps some backing.

### Setting

| Key | Type | Default | Bounds |
|-----|------|---------|--------|
| `v2_glass_opacity_percent` | integer | `50` | 25 to 100 |

- Declared as a `range` field in the `appearance-section` of `admin_settings_fields.py`, with the constants `GLASS_OPACITY_MIN_PERCENT`, `GLASS_OPACITY_MAX_PERCENT` and `GLASS_OPACITY_DEFAULT_PERCENT`.
- The settings PATCH clamps a saved value to the bounds and refuses a value that is not a number.
- The default lives in `functions_settings.py`. The key reaches every user through `sanitize_settings_for_user()` in the V2 bootstrap settings.
- V2 only: `test_v2_admin_appearance_parity.py` lists it in `V2_ONLY_APPEARANCE_FIELDS`.

### Applying the value

`theme.css` separates the palette's glass from the surfaces everything paints with:

- The palette sets `--surface-1-base`, `--surface-2-base`, `--surface-3-base` and `--surface-modal-base` (theme.css for the shipped colors, `paletteDeclarations()` in `colorScheme.ts` for a scheme or user mode).
- One rule for `:root` and `.dark` builds the `--surface-*` tokens from those and two knobs:
  - `--glass-fill`: how far a surface is mixed toward `--surface-solid`.
  - `--glass-fade`: how much of a chrome surface's tint is taken away. Mixing with `transparent` in srgb keeps the tint's color and lowers only its alpha.
- Both knobs default to `0%`, which leaves every surface exactly as designed.

`glassOpacity.ts` turns the setting into the two knobs. `useColorSchemeRuntime` reads the setting from the bootstrap settings and passes it to `buildColorSchemeCss()`, which adds `html:root{--glass-fill:…;--glass-fade:…;}` to the generated `<style id="sc-color-scheme">` when the value is not 50. That stylesheet is cached in `localStorage` for first paint, so the opacity applies before the bundle loads, the same way custom colors do. A stored value that is not a number falls back to 50 in the browser.

In the production CSS, the build's optimizer writes each `--surface-*` token twice: the palette's glass for browsers without `color-mix()`, then the mixed value inside an `@supports` check. A browser without `color-mix()` therefore shows the standard glass and ignores the setting rather than losing its surfaces.

The phone drawer's `glass-solid` utility paints `--surface-1` over the opaque backdrop, so it follows the setting too.

### Admin preview

The `glass-opacity-preview` component field follows the slider. While the Appearance section is open, `GlassOpacityPreview.tsx` sets the two knobs inline on the document from the unsaved value, so the rail, the header and the cards around the slider show it as the slider moves. A sample puts a panel and a menu over busy content, where the difference is easiest to see. Leaving the section removes the inline knobs and hands the page back to the saved value; saving makes the new value the saved one for everyone.

### Files

| File | Change |
|------|--------|
| `application/single_app/admin_settings_fields.py` | Bounds, the slider field and the preview field |
| `application/single_app/functions_settings.py` | Default `v2_glass_opacity_percent: 50` |
| `application/v2_ui/src/lib/glassOpacity.ts` | New: bounds, normalization and the two knobs |
| `application/v2_ui/src/lib/colorScheme.ts` | Palettes set the `*-base` tokens; the stylesheet carries the knobs |
| `application/v2_ui/src/lib/useColorSchemeRuntime.ts` | Passes the bootstrap setting to the stylesheet |
| `application/v2_ui/src/styles/theme.css` | `*-base` palette tokens, the knobs, and the rule that mixes them |
| `application/v2_ui/src/components/admin/GlassOpacityPreview.tsx` | New: the live preview |
| `application/v2_ui/src/pages/AdminSettingsPage.tsx` | Renders the preview with the unsaved value |

## Usage

1. Open **Admin Settings**, choose **Appearance**, then the **Branding** tab, and scroll to the **Appearance** card.
2. Move **Glass opacity**. The page and the preview show the new value as the slider moves.
3. Select **Save**. Users get the new opacity the next time their page loads its settings.

To go back to the standard look, set the slider to 50%.

## Testing and Validation

- `functional_tests/test_v2_glass_opacity_setting.py` checks:
  - the field, its bounds and the preview;
  - save clamping and sanitization;
  - that the browser bounds mirror the server's;
  - the browser mapping, run in Node from the bundled module;
  - the `theme.css` tokens;
  - the CSS the production build ships, compiled with the Tailwind compiler, the Lightning CSS optimizer and the esbuild minifier.
- `ui_tests/test_v2_glass_opacity.py` runs the real color runtime, theme CSS and preview in Chromium with the production stylesheet. It checks:
  - the resolved color of every surface at 25, 50, 75 and 100, in both modes, with the shipped colors, an administrator scheme and a user's color mode;
  - out-of-range and malformed stored values;
  - that the preview shows a draft and then hands the page back to the saved value.
- **Limitations:**
  - The setting controls opacity only. The backdrop blur is unchanged, and at 100% it no longer shows because nothing behind a solid surface is visible.
  - In dark mode with the shipped colors, the standard glass is already a faint tint, so values below 50% change little.
