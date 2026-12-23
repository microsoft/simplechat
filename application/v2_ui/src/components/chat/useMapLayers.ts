// useMapLayers.ts
// A map's background and imagery as one reader has them, with what went wrong with each layer.

import { useCallback, useMemo, useState } from 'react';
import {
    chooseBasemap,
    chooseLayer,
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
 */
export function useMapLayers(
    layers: readonly MapLayer[],
    basemaps: ReadonlyArray<{ id: string }>,
    mapBasemap: string,
    remember: { userId: string; mapId: string } | null,
) {
    const userId = remember?.userId ?? '';
    const mapId = remember?.mapId ?? '';
    const [choices, setChoices] = useState<MapLayerChoices>(() => (userId ? readMapLayerChoices(userId, mapId) : NO_CHOICES));
    const [problems, setProblems] = useState<Record<string, string>>({});

    const change = useCallback((next: MapLayerChoices) => {
        setChoices(next);
        saveMapLayerChoices(userId, mapId, next);
    }, [userId, mapId]);
    const onProblem = useCallback((layerId: string, message: string) => {
        setProblems((current) => ((current[layerId] ?? '') === message ? current : { ...current, [layerId]: message }));
    }, []);

    return {
        shown: useMemo(() => shownLayers(layers, choices), [layers, choices]),
        basemap: basemaps.some((option) => option.id === choices.basemap) ? choices.basemap : mapBasemap,
        problems,
        changed: hasChoices(choices),
        onProblem,
        onBasemap: (id: string) => change(chooseBasemap(choices, id, mapBasemap)),
        onLayer: (layer: ShownLayer, to: { visible?: boolean; opacity?: number }) => change(chooseLayer(choices, layer, to)),
        reset: () => change(NO_CHOICES),
    };
}
