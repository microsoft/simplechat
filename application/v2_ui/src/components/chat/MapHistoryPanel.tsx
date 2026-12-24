// MapHistoryPanel.tsx
// The History tab of a shared map: every change, who made it, and the way back.
//
// Anyone who can open the map sees the list and can look at the map as it was after any change.
// Undo and Restore are offered only to people SimpleChat says may use them (`canRestore`), and both
// the route and the map server check again. Each is a new change, so either can itself be undone.

import { useCallback, useEffect, useState } from 'react';
import { clsx } from 'clsx';
import { History, Loader2, RotateCcw, Undo2 } from 'lucide-react';
import { api } from '../../lib/apiClient';
import {
    HISTORY_PAGE_VERSIONS,
    readSharedMapHistory,
    readSharedMapRewind,
    sharedMapHistoryPath,
    sharedMapRestorePath,
    sharedMapUndoPath,
    type SharedMapHistoryEntry,
    type SharedMapRefusal,
} from '../../lib/sharedMapHistory';
import { mapAccessKey, type MapAccessRef, type SharedMapSnapshot } from '../../lib/sharedMaps';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { GlassButton } from '../ui/primitives';

/** A large map goes back in several calls. This many without an end means something is wrong. */
const MAX_REWIND_CALLS = 60;

type Pending = { kind: 'restore' | 'undo'; entry: SharedMapHistoryEntry };
type Outcome = { tone: 'done' | 'failed'; text: string; refused: SharedMapRefusal[] };

function when(at: string): string {
    const date = new Date(at);
    return Number.isNaN(date.getTime()) ? '' : date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

/** The map is part way back. Shown on every tab, because the map on screen isn't the result yet. */
export function MapRestoringNotice({ snapshot }: { snapshot: SharedMapSnapshot }) {
    if (!snapshot.restoring) {
        return null;
    }
    return (
        <p role="status" className="border-b border-edge bg-surface-2 px-3 py-1.5 text-xs text-text-2">
            This map is being put back to an earlier version and can't be changed until that's done.
            {snapshot.access.canRestore && ' If it seems to have stopped, open History to carry on.'}
        </p>
    );
}

export function MapHistoryPanel({ mapId, access, snapshot, shownVersion, onShowVersion, onChanged }: {
    mapId: string;
    access: MapAccessRef;
    snapshot: SharedMapSnapshot;
    /** The version on the map now, or null while it follows the latest. */
    shownVersion: number | null;
    onShowVersion: (version: number | null) => void;
    /** The map has a new version made from here. */
    onChanged: () => void;
}) {
    const accessKey = mapAccessKey(access);
    const latest = snapshot.version;
    const { canRestore } = snapshot.access;
    const [entries, setEntries] = useState<SharedMapHistoryEntry[]>([]);
    const [pages, setPages] = useState(1);
    const [status, setStatus] = useState<'loading' | 'ready' | 'failed'>('loading');
    const [pending, setPending] = useState<Pending | null>(null);
    const [working, setWorking] = useState(false);
    const [outcome, setOutcome] = useState<Outcome | null>(null);

    // Every page is read again after a change: parts of one action can straddle two pages.
    useEffect(() => {
        const controller = new AbortController();
        const ends = Array.from({ length: pages }, (_, page) => latest - page * HISTORY_PAGE_VERSIONS).filter((end) => end > 0);
        Promise.all(ends.map((end) => api.get<{ items?: unknown[] }>(sharedMapHistoryPath(mapId, access, end), controller.signal)))
            .then((answers) => {
                setEntries(readSharedMapHistory({ items: answers.flatMap((answer) => answer.items ?? []) }));
                setStatus('ready');
            })
            .catch(() => {
                if (!controller.signal.aborted) setStatus('failed');
            });
        return () => controller.abort();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [mapId, accessKey, latest, pages]);

    const goBack = useCallback(async (path: string, body: unknown, doneText: string) => {
        setPending(null);
        setOutcome(null);
        setWorking(true);
        try {
            let result = readSharedMapRewind(await api.post(path, body));
            for (let call = 1; !result.done && call < MAX_REWIND_CALLS; call += 1) {
                result = readSharedMapRewind(await api.post(path, body));
            }
            if (!result.done) {
                throw new Error('This is taking longer than expected. Try again to carry on.');
            }
            setOutcome({
                tone: 'done',
                text: !result.unchanged ? doneText : result.refused.length ? 'Nothing was changed.' : 'The map already looks like that.',
                refused: result.refused,
            });
            onShowVersion(null);
        } catch (reason) {
            setOutcome({
                tone: 'failed',
                text: reason instanceof Error && reason.message ? reason.message : 'The map could not be changed.',
                refused: [],
            });
        } finally {
            setWorking(false);
            onChanged();
        }
    }, [onChanged, onShowVersion]);

    const restoreTo = (version: number) =>
        goBack(sharedMapRestorePath(mapId, access), { to_version: version, seen_version: latest }, `Restored version ${version}.`);
    const undo = (changeId: string) => goBack(sharedMapUndoPath(mapId, access, changeId), undefined, 'The change was undone.');
    const confirm = () => pending && void (pending.kind === 'restore' ? restoreTo(pending.entry.version) : undo(pending.entry.id));

    const { restoring } = snapshot;
    const locked = working || Boolean(restoring);
    const oldestRead = Math.max(0, latest - pages * HISTORY_PAGE_VERSIONS);

    return (
        <section aria-label="History" className="flex flex-col">
            <div role="status" aria-live="polite">
                {working && (
                    <p className="flex items-center gap-1.5 border-b border-edge px-3 py-2 text-xs text-text-2">
                        <Loader2 size={13} className="animate-spin" aria-hidden="true" /> Putting the map back…
                    </p>
                )}
                {outcome && (
                    <div className={clsx('border-b border-edge px-3 py-2 text-xs', outcome.tone === 'failed' ? 'text-danger' : 'text-text-1')}>
                        <p>{outcome.text}</p>
                        {outcome.refused.length > 0 && (
                            <ul className="mt-1 list-disc space-y-0.5 pl-4 text-text-2">
                                {outcome.refused.map((item, index) => <li key={index}>{item.label}: {item.message}</li>)}
                            </ul>
                        )}
                    </div>
                )}
            </div>
            {restoring && !working && canRestore && (
                <div className="flex items-center justify-between gap-2 border-b border-edge px-3 py-2 text-xs text-text-2">
                    <span>The map stopped part way back.</span>
                    <GlassButton
                        size="sm"
                        onClick={() => void (restoring.undoes ? undo(restoring.undoes) : restoreTo(restoring.toVersion))}
                    >
                        Carry on
                    </GlassButton>
                </div>
            )}

            {status === 'loading' && <p className="px-3 py-3 text-xs text-text-3">Loading history…</p>}
            {status === 'failed' && <p role="alert" className="px-3 py-3 text-xs text-text-2">The map's history could not be loaded.</p>}
            {status === 'ready' && (
                <ol className="divide-y divide-edge">
                    {entries.map((entry) => {
                        const isLatest = entry.version === latest;
                        const shown = shownVersion === entry.version || (shownVersion === null && isLatest);
                        return (
                            <li key={entry.id} className={clsx('px-3 py-2 text-xs', shown && 'bg-accent-soft')}>
                                <div className="flex items-baseline justify-between gap-2">
                                    <span className="font-medium text-text-1">{entry.summary}</span>
                                    <span className="shrink-0 text-[11px] text-text-3">Version {entry.version}</span>
                                </div>
                                {entry.labels.length > 0 && <p className="truncate text-text-2">{entry.labels.join(', ')}</p>}
                                {entry.note && <p className="text-text-2">“{entry.note}”</p>}
                                {entry.refused > 0 && <p className="text-text-2">Left alone, because of later changes or limits: {entry.refused}</p>}
                                <p className="text-[11px] text-text-3">
                                    {[entry.who, entry.origin, entry.phaseId, when(entry.at)].filter(Boolean).join(' · ')}
                                </p>
                                <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[11px] font-medium">
                                    <button
                                        type="button"
                                        onClick={() => onShowVersion(isLatest ? null : entry.version)}
                                        aria-pressed={shown}
                                        aria-label={`Show the map at version ${entry.version}`}
                                        className="inline-flex items-center gap-1 text-accent hover:underline"
                                    >
                                        <History size={11} aria-hidden="true" /> {shown ? 'Showing' : 'Show'}
                                    </button>
                                    {canRestore && !isLatest && (
                                        <button
                                            type="button"
                                            disabled={locked}
                                            onClick={() => setPending({ kind: 'restore', entry })}
                                            aria-label={`Restore version ${entry.version}`}
                                            className="inline-flex items-center gap-1 text-text-2 hover:text-text-1 disabled:opacity-50"
                                        >
                                            <RotateCcw size={11} aria-hidden="true" /> Restore this version
                                        </button>
                                    )}
                                    {canRestore && entry.undoable && (
                                        <button
                                            type="button"
                                            disabled={locked}
                                            onClick={() => setPending({ kind: 'undo', entry })}
                                            aria-label={`Undo the change made in version ${entry.version}`}
                                            className="inline-flex items-center gap-1 text-text-2 hover:text-text-1 disabled:opacity-50"
                                        >
                                            <Undo2 size={11} aria-hidden="true" /> Undo this change
                                        </button>
                                    )}
                                </div>
                            </li>
                        );
                    })}
                </ol>
            )}
            {status === 'ready' && oldestRead > 0 && (
                <button
                    type="button"
                    onClick={() => setPages((count) => count + 1)}
                    className="border-t border-edge px-3 py-2 text-xs font-medium text-accent hover:underline"
                >
                    Show earlier changes
                </button>
            )}

            {pending && (
                <ConfirmDialog
                    title={pending.kind === 'restore' ? `Restore version ${pending.entry.version}?` : 'Undo this change?'}
                    description={pending.kind === 'restore'
                        ? `The map's places, routes, areas, imagery layers and basemap go back to how they were in version ${pending.entry.version}, for everyone. Phases, titles and phase names stay as they are now.`
                        : `“${pending.entry.summary}” is taken back for everyone. Anything a later change also touched is left as it is.`}
                    confirmLabel={pending.kind === 'restore' ? 'Restore' : 'Undo'}
                    tone="primary"
                    onConfirm={confirm}
                    onClose={() => setPending(null)}
                >
                    <p className="text-sm text-text-2">This is recorded in History as a new change, and you can undo it.</p>
                </ConfirmDialog>
            )}
        </section>
    );
}
