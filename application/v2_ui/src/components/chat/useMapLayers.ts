// useMapLayers.ts
// A map's background and imagery as one reader has them, with what went wrong with each layer.

import { useCallback, useEffect, useMemo, useState } from 'react';
import {
    clampPosition,
    DIVIDER_START,
    putOnSide,
    resolveComparePair,
    type ComparePair,
    type CompareSide,
} from '../../lib/mapCompare';
import {
    chooseBasemap,
    chooseLayer,
    chooseOnly,
    hasChoices,
    NO_CHOICES,
    readMapLayerChoices,
    saveMapLayerChoices,
    shownLayers,
    type MapLayerChoices,
    type ShownLayer,
} from '../../lib/mapLayerPreferences';
import type { MapLayer } from '../../lib/mapLayers';

/**
 * `remember` names the person and the map to keep the choices for. Without it they last as long as the card.
 * A choice that is no longer on offer, such as a background an admin removed, falls back to the map's own.
 *
 * `asked` is a pair the map was opened to compare, from a link or the answer itself. It comes before what the reader
 * had, and is kept only once the reader changes something about it. `canCompare` is the admin's switch.
 */
export function useMapLayers(
    layers: readonly MapLayer[],
    basemaps: ReadonlyArray<{ id: string }>,
    mapBasemap: string,
    remember: { userId: string; mapId: string } | null,
    { asked = null, canCompare = true }: { asked?: ComparePair | null; canCompare?: boolean } = {},
) {
    const userId = remember?.userId ?? '';
    const mapId = remember?.mapId ?? '';
    const [choices, setChoices] = useState<MapLayerChoices>(() => (userId ? readMapLayerChoices(userId, mapId) : NO_CHOICES));
    const [opened, setOpened] = useState(asked);
    useEffect(() => setOpened(asked), [asked]);
    const [problems, setProblems] = useState<Record<string, string>>({});

    const change = useCallback((next: MapLayerChoices) => {
        setChoices(next);
        saveMapLayerChoices(userId, mapId, next);
    }, [userId, mapId]);
    const onProblem = useCallback((layerId: string, message: string) => {
        setProblems((current) => ((current[layerId] ?? '') === message ? current : { ...current, [layerId]: message }));
    }, []);

    const kept = choices.compare;
    const comparing = canCompare && (opened !== null || kept?.on === true);
    const wanted = opened ?? kept ?? null;
    const possible = useMemo(() => (canCompare ? resolveComparePair(layers, wanted) : null), [canCompare, layers, wanted]);
    const pair = comparing ? possible : null;
    const left = pair?.left ?? '';
    const right = pair?.right ?? '';
    const position = (opened ? null : kept?.position) ?? DIVIDER_START;
    const setCompare = (next: ComparePair & { on?: boolean; position?: number }) => {
        setOpened(null);
        change({ ...choices, compare: { left: next.left, right: next.right, on: next.on ?? true, position: clampPosition(next.position ?? position) } });
    };

    return {
        shown: useMemo(() => shownLayers(layers, choices, left ? { left, right } : null), [layers, choices, left, right]),
        /** The two layers being compared, or null. */
        pair: useMemo(() => (left ? { left, right } : null), [left, right]),
        position,
        canCompare: possible !== null,
        onCompare: (on: boolean) => {
            if (possible) setCompare({ ...(pair ?? possible), on });
        },
        onSide: (side: CompareSide, id: string) => {
            if (pair) setCompare(putOnSide(pair, side, id));
        },
        onDivider: (to: number) => {
            // A layer standing in for one that isn't here now doesn't take its place in what is kept.
            if (pair) setCompare({ ...(wanted ?? pair), position: to });
        },
        onOnly: (id: string) => change(chooseOnly(choices, layers, id)),
        basemap: basemaps.some((option) => option.id === choices.basemap) ? choices.basemap : mapBasemap,
        problems,
        changed: hasChoices(choices) || pair !== null,
        onProblem,
        onBasemap: (id: string) => change(chooseBasemap(choices, id, mapBasemap)),
        onLayer: (layer: ShownLayer, to: { visible?: boolean; opacity?: number }) => change(chooseLayer(choices, layer, to)),
        reset: () => {
            setOpened(null);
            change(NO_CHOICES);
        },
    };
}
