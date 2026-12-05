// glassOpacity.ts
// The glass opacity an administrator sets under Admin Settings > Appearance.
//
// The setting is one number on the scale the slider shows: 50 is the standard frosted glass,
// 100 is fully solid, and lower values let more of the backdrop show through. theme.css builds
// every --surface-* token from the palette's glass and two knobs, which this module derives
// from the setting:
//   --glass-fill  how far each surface is mixed toward its solid color (above 50)
//   --glass-fade  how much of each surface's tint is taken away (below 50)
// At the standard look both are 0%, so the surfaces are exactly the palette's.
//
// The bounds mirror GLASS_OPACITY_* in admin_settings_fields.py, which clamps a saved value
// to them; a stored value that is not a number falls back to the standard look here.

export const GLASS_OPACITY_MIN = 25;
export const GLASS_OPACITY_MAX = 100;
export const GLASS_OPACITY_DEFAULT = 50;

export const GLASS_OPACITY_KNOBS = ['--glass-fill', '--glass-fade'] as const;

/** The setting as a whole number within the slider's bounds, or the standard look. */
export function normalizeGlassOpacity(value: unknown): number {
    let number = Number.NaN;
    if (typeof value === 'number') {
        number = value;
    } else if (typeof value === 'string' && value.trim() !== '') {
        number = Number(value);
    }
    if (!Number.isFinite(number)) {
        return GLASS_OPACITY_DEFAULT;
    }
    return Math.min(GLASS_OPACITY_MAX, Math.max(GLASS_OPACITY_MIN, Math.round(number)));
}

function percent(fraction: number): string {
    return `${Math.round(fraction * 1000) / 10}%`;
}

/** Both theme.css knobs for a setting, as CSS percentages. */
export function glassOpacityKnobs(value: unknown): Record<(typeof GLASS_OPACITY_KNOBS)[number], string> {
    const opacity = normalizeGlassOpacity(value);
    const fill = Math.max(0, opacity - GLASS_OPACITY_DEFAULT) / (100 - GLASS_OPACITY_DEFAULT);
    const fade = Math.max(0, GLASS_OPACITY_DEFAULT - opacity) / GLASS_OPACITY_DEFAULT;
    return { '--glass-fill': percent(fill), '--glass-fade': percent(fade) };
}

/** The declarations the color stylesheet adds for a setting: none at the standard look. */
export function glassOpacityDeclarations(value: unknown): Record<string, string> {
    return normalizeGlassOpacity(value) === GLASS_OPACITY_DEFAULT ? {} : glassOpacityKnobs(value);
}
