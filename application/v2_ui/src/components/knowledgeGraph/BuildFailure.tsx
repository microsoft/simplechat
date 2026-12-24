// BuildFailure.tsx
// Why a workspace's graph couldn't be built, when it is tried again, and starting it again now.

import { useState } from 'react';
import type { KnowledgeGraphFailure } from '../../lib/knowledgeGraph';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { errorMessage } from '../workspace/useSectionResource';

function describe(failure: KnowledgeGraphFailure | null): string {
    if (!failure) return "Some files couldn't be read, so they aren't in the graph.";
    const reason = `The last build failed. ${failure.message}`.trim();
    if (!failure.retry_at) return `${reason} It isn't tried again by itself.`;
    const when = new Date(failure.retry_at).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
    return `${reason} It is tried again at ${when}.`;
}

/** Renders nothing where nothing failed. `onRebuild` starts it again and resolves once the page is up to date. */
export function BuildFailure({ failure, canRebuild, onRebuild }: {
    failure: KnowledgeGraphFailure | null;
    canRebuild: boolean;
    onRebuild: () => Promise<void>;
}) {
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    if (!failure && !canRebuild) return null;
    const rebuild = async () => {
        setBusy(true);
        setError('');
        try {
            await onRebuild();
        } catch (cause) {
            setError(errorMessage(cause, "The build couldn't be started."));
        } finally {
            setBusy(false);
        }
    };
    return (
        <GlassPanel elevation="flat" role="status" aria-label="Knowledge graph problem" className="space-y-2 p-3 text-sm text-warn">
            <p>{describe(failure)}</p>
            {canRebuild ? (
                <GlassButton size="sm" disabled={busy} onClick={() => void rebuild()}>{failure ? 'Build again' : 'Try those files again'}</GlassButton>
            ) : null}
            {error ? <p role="alert" className="text-danger">{error}</p> : null}
        </GlassPanel>
    );
}
