// ArtifactSaveModeChoice.tsx
// The one preference for files a conversation makes, in the two places it can be changed.

import { clsx } from 'clsx';
import {
    ARTIFACT_SAVE_MODES,
    ARTIFACT_SAVE_MODE_LABELS,
    readArtifactSaveMode,
    type ArtifactSaveMode,
} from '../../lib/artifactSaveMode';
import { useUserSettingsStore } from '../../stores/userSettingsStore';

/** The full choice, on the Settings page. */
export function ArtifactSaveModeChoice() {
    const value = readArtifactSaveMode(useUserSettingsStore((state) => state.settings.artifactSaveMode));
    const update = useUserSettingsStore((state) => state.update);
    return (
        <div role="radiogroup" aria-label="Save files from conversations" className="grid gap-1.5">
            {ARTIFACT_SAVE_MODES.map((mode) => (
                <button
                    key={mode}
                    type="button"
                    role="radio"
                    aria-checked={mode === value}
                    onClick={() => update({ artifactSaveMode: mode })}
                    className={clsx(
                        'rounded-lg border px-3 py-2 text-left transition-colors',
                        mode === value ? 'border-accent bg-accent-soft' : 'border-edge hover:bg-surface-2',
                    )}
                >
                    <span className={clsx('block text-sm', mode === value ? 'font-medium text-accent' : 'text-text-1')}>
                        {ARTIFACT_SAVE_MODE_LABELS[mode].label}
                    </span>
                    <span className="block text-xs text-text-3">{ARTIFACT_SAVE_MODE_LABELS[mode].description}</span>
                </button>
            ))}
        </div>
    );
}

/** The same choice in one line, where the saved files end up. */
export function ArtifactSaveModeSelect() {
    const settings = useUserSettingsStore((state) => state.settings);
    const loading = useUserSettingsStore((state) => state.loading);
    const update = useUserSettingsStore((state) => state.update);
    return (
        <label className="flex items-center gap-2 text-xs text-text-3">
            Files made in chat
            <select
                value={readArtifactSaveMode(settings.artifactSaveMode)}
                disabled={loading}
                onChange={(event) => update({ artifactSaveMode: event.target.value as ArtifactSaveMode })}
                className="rounded-lg border border-edge bg-surface-1 px-2 py-1 text-xs text-text-1"
            >
                {ARTIFACT_SAVE_MODES.map((mode) => (
                    <option key={mode} value={mode}>{ARTIFACT_SAVE_MODE_LABELS[mode].label}</option>
                ))}
            </select>
        </label>
    );
}
