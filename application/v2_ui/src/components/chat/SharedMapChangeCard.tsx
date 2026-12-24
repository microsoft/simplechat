// SharedMapChangeCard.tsx
// What the Azure Maps action did to the conversation's shared map, shown under the reply.
//
// A shared map is one map for the whole conversation, so a reply does not get a map of its own.
// It gets a card saying what changed (a map created, a phase started, places added, updated or
// retracted) and a button that opens the live map panel at the version this change made.
// Everything on the card is action output and is rendered by React as text.

import { useEffect, useMemo } from 'react';
import { Columns2, History, Map as MapIcon } from 'lucide-react';
import {
    collectSharedMapChanges,
    describeSharedMapChange,
    type SharedMapChange,
    type SharedMapPhaseRef,
} from '../../lib/sharedMaps';
import { useSharedMapStore } from '../../stores/sharedMapStore';

export function SharedMapPhaseChip({ phase }: { phase: SharedMapPhaseRef }) {
    return (
        <span className="inline-flex max-w-[14rem] shrink-0 items-center gap-1.5 rounded-full border border-edge bg-surface-2 px-2 py-0.5 text-[11px] text-text-2">
            <span aria-hidden="true" className="h-2 w-2 shrink-0 rounded-full" style={{ backgroundColor: phase.color }} />
            <span className="truncate">{phase.id} {'·'} {phase.name}</span>
        </span>
    );
}

export function SharedMapChangeCard({ change }: { change: SharedMapChange }) {
    const openMap = useSharedMapStore((state) => state.openMap);
    const headline = describeSharedMapChange(change);

    return (
        <div className="w-full max-w-3xl rounded-xl border border-edge bg-surface-1 px-3 py-2">
            <div className="flex items-start gap-2">
                <MapIcon size={15} className="mt-0.5 shrink-0 text-accent" aria-hidden="true" />
                <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium text-text-1">{change.title}</span>
                    <span className="block text-xs text-text-2">{headline}</span>
                </span>
                {change.phase && <SharedMapPhaseChip phase={change.phase} />}
            </div>
            {change.labels.length > 0 && (
                <p className="mt-1 truncate pl-6 text-xs text-text-3" title={change.labels.join(', ')}>
                    {change.labels.join(' · ')}
                    {change.added + change.updated > change.labels.length ? ' …' : ''}
                </p>
            )}
            <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 pl-6 text-[11px] text-text-3">
                <span>Version {change.version}</span>
                {change.sourceActionName && (
                    <>
                        <span aria-hidden="true">{'·'}</span>
                        <span>{change.sourceActionName}</span>
                    </>
                )}
                <span className="ml-auto flex gap-1">
                    {change.compare && (
                        <button
                            type="button"
                            onClick={() => openMap(change.mapId, change.version, change.compare)}
                            className="inline-flex items-center gap-1 rounded-md bg-accent-soft px-2 py-1 text-xs font-medium text-accent hover:brightness-110"
                        >
                            <Columns2 size={13} aria-hidden="true" />
                            Open comparison
                        </button>
                    )}
                    {!change.compare && <button
                        type="button"
                        onClick={() => openMap(change.mapId, change.version)}
                        className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-text-2 hover:bg-surface-2 hover:text-text-1"
                    >
                        <History size={13} aria-hidden="true" />
                        Open map at this point
                    </button>}
                    <button
                        type="button"
                        onClick={() => openMap(change.mapId)}
                        className="inline-flex items-center gap-1 rounded-md bg-accent-soft px-2 py-1 text-xs font-medium text-accent hover:brightness-110"
                    >
                        <MapIcon size={13} aria-hidden="true" />
                        Open live map
                    </button>
                </span>
            </div>
        </div>
    );
}

/** Every shared map change on a message, under the reply. */
export function SharedMapChangeCards({ citations }: { citations: unknown }) {
    const changes = useMemo(() => collectSharedMapChanges(citations), [citations]);
    const noteChange = useSharedMapStore((state) => state.noteChange);

    // A reply that created a map, or moved one on, makes the header's map button current.
    useEffect(() => {
        for (const { change } of changes) {
            noteChange(change);
        }
    }, [changes, noteChange]);

    if (changes.length === 0) {
        return null;
    }
    return (
        <div className="mt-3 flex flex-col gap-2">
            {changes.map(({ key, change }) => (
                <SharedMapChangeCard key={key} change={change} />
            ))}
        </div>
    );
}
