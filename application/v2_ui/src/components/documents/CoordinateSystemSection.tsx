// CoordinateSystemSection.tsx
// The picker for a map file that names no coordinate system.

import { useEffect, useId, useState } from 'react';
import {
    canChooseCoordinateSystem, placeCoordinateSystem, placementText, rawExtent, searchCoordinateSystems, setCoordinateSystem,
    type CoordinateSystem, type CoordinateSystemPlacement,
} from '../../lib/coordinateSystems';
import type { DocumentReadScope } from '../../lib/documentReadAdapter';
import { isDocumentWaitingForInput } from '../../lib/documentProcessingStatus';
import type { WorkspaceDocument } from '../../lib/types';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { toast } from '../../stores/toastStore';
import { GlassButton } from '../ui/primitives';
import { errorMessage } from '../workspace/useSectionResource';

const SEARCH_DELAY_MS = 250;

function Picker({ document, scope, disabled, onChosen }: {
    document: WorkspaceDocument;
    scope: DocumentReadScope;
    disabled: boolean;
    onChosen: () => void;
}) {
    const [query, setQuery] = useState('');
    const [systems, setSystems] = useState<CoordinateSystem[] | null>(null);
    const [chosen, setChosen] = useState<CoordinateSystem | null>(null);
    const [placement, setPlacement] = useState<CoordinateSystemPlacement | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);
    const searchId = useId();
    const groupName = useId();
    const extent = rawExtent(document);
    const extentKey = extent?.join(',') ?? '';

    useEffect(() => {
        const controller = new AbortController();
        const timer = window.setTimeout(() => {
            searchCoordinateSystems(query.trim(), controller.signal).then((found) => {
                if (controller.signal.aborted) return;
                setSystems(found);
                setError(null);
            }).catch((cause: unknown) => {
                if (!controller.signal.aborted) setError(errorMessage(cause, 'Could not search coordinate systems.'));
            });
        }, query ? SEARCH_DELAY_MS : 0);
        return () => {
            controller.abort();
            window.clearTimeout(timer);
        };
    }, [query]);

    useEffect(() => {
        setPlacement(null);
        if (!chosen || !extentKey) return;
        let current = true;
        // The position is a help, not a condition: without it the choice can still be made.
        placeCoordinateSystem(chosen.code, extentKey.split(',').map(Number)).then((placed) => {
            if (current) setPlacement(placed);
        }).catch(() => undefined);
        return () => { current = false; };
    }, [chosen, extentKey]);

    const save = async () => {
        if (!chosen) return;
        setSaving(true);
        setError(null);
        try {
            await setCoordinateSystem(scope, document, chosen.code);
            toast.success(`Reading the file again in ${chosen.name}.`);
            onChosen();
        } catch (cause) {
            setError(errorMessage(cause, 'Could not set the coordinate system.'));
        } finally {
            setSaving(false);
        }
    };

    // A chosen system stays in the list when a new search no longer finds it.
    const listed = systems && chosen && !systems.some((system) => system.code === chosen.code)
        ? [chosen, ...systems] : systems;

    return (
        <div className="flex flex-col gap-2">
            {extent ? (
                <p className="text-xs text-text-3">
                    The file's coordinates run from {extent[0]}, {extent[1]} to {extent[2]}, {extent[3]}.
                </p>
            ) : null}
            <label htmlFor={searchId} className="text-xs font-medium text-text-2">Coordinate system</label>
            <input
                id={searchId}
                type="search"
                value={query}
                maxLength={100}
                placeholder="Name, area or EPSG code"
                onChange={(event) => setQuery(event.target.value)}
                className="w-full rounded-lg border border-edge bg-transparent px-2 py-1.5 text-xs text-text-1"
            />
            <div role="radiogroup" aria-label="Matching coordinate systems" className="max-h-56 overflow-y-auto">
                {listed?.map((system) => (
                    <label key={system.code} className="flex cursor-pointer items-start gap-2 rounded-lg px-1.5 py-1 text-xs hover:bg-surface-2">
                        <input
                            type="radio"
                            name={groupName}
                            className="mt-0.5"
                            checked={chosen?.code === system.code}
                            onChange={() => setChosen(system)}
                        />
                        <span className="min-w-0">
                            <span className="block break-words text-text-1">{system.name} ({system.code})</span>
                            <span className="block break-words text-text-3">{system.area}</span>
                        </span>
                    </label>
                ))}
                {listed?.length === 0 ? <p className="text-xs text-text-3">No coordinate system matches.</p> : null}
            </div>
            {placement ? <p role="status" className="text-xs text-text-2">{placementText(placement)}</p> : null}
            {error ? <p role="alert" className="text-xs text-danger">{error}</p> : null}
            <div>
                <GlassButton size="sm" disabled={!chosen || saving || disabled} onClick={() => void save()}>
                    {saving ? 'Setting…' : 'Use this system'}
                </GlassButton>
            </div>
        </div>
    );
}

export function CoordinateSystemSection({ document, scope, disabled, onChosen }: {
    document: WorkspaceDocument;
    scope: DocumentReadScope;
    disabled: boolean;
    onChosen: () => void;
}) {
    const [changing, setChanging] = useState(false);
    const currentUserId = useBootstrapStore((state) => state.data?.user?.id);
    const canChoose = canChooseCoordinateSystem(scope, document, currentUserId);
    const waiting = isDocumentWaitingForInput(document.status);
    if (!waiting && !canChoose) return null;
    const layers = document.geo_crs_layers ?? [];
    return (
        <section className="border-t border-edge px-3 py-2.5" aria-label="Choose a coordinate system">
            <h4 className="mb-1 text-[11px] font-semibold tracking-wide text-text-3 uppercase">Coordinate system</h4>
            {waiting ? (
                <p className="mb-2 text-xs text-text-2">
                    {document.geo_crs_note
                        || "This file doesn't say which coordinate system it uses, so it can't be placed on a map yet."}
                    {layers.length > 0 ? ` Layers without one: ${layers.join(', ')}.` : ''}
                    {canChoose ? '' : ' Someone who manages this document has to choose one.'}
                </p>
            ) : (
                <p className="mb-2 text-xs text-text-2">
                    The file names no system. {document.geo_assigned_crs} was chosen for it.
                </p>
            )}
            {canChoose && (waiting || changing)
                ? <Picker document={document} scope={scope} disabled={disabled} onChosen={onChosen} />
                : null}
            {canChoose && !waiting && !changing ? (
                <GlassButton variant="subtle" size="sm" disabled={disabled} onClick={() => setChanging(true)}>
                    Change coordinate system
                </GlassButton>
            ) : null}
        </section>
    );
}
