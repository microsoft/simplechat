// artifactSaveMode.ts
// What happens to a file a conversation makes: saved to the workspace, offered, or left alone.
//
// One account preference, shared with the classic interface. An absent value means "Ask every
// time", so nobody's files are saved until they choose it. The server reads the same key when it
// saves automatically (`functions_artifact_save_mode.py`).

export type ArtifactSaveMode = 'always' | 'ask' | 'never';

export const ARTIFACT_SAVE_MODES: readonly ArtifactSaveMode[] = ['ask', 'always', 'never'];

export const DEFAULT_ARTIFACT_SAVE_MODE: ArtifactSaveMode = 'ask';

export const ARTIFACT_SAVE_MODE_LABELS: Record<ArtifactSaveMode, { label: string; description: string }> = {
    ask: {
        label: 'Ask every time',
        description: 'Each file shows a Save to workspace button. Nothing is saved until you press it.',
    },
    always: {
        label: 'Always save',
        description: 'Each new file you ask for is saved as soon as it is ready.',
    },
    never: {
        label: 'Never save',
        description: 'No button is shown. You can still save a file from its menu.',
    },
};

export function readArtifactSaveMode(value: unknown): ArtifactSaveMode {
    return value === 'always' || value === 'ask' || value === 'never' ? value : DEFAULT_ARTIFACT_SAVE_MODE;
}
