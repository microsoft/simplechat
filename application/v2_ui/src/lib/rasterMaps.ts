// rasterMaps.ts
// What an uploaded GeoTIFF's document says about drawing it on a map, and the request that asks for it.

import type { WorkspaceDocument } from './types';

export interface RasterMapState {
    text: string;
    /** False only for a file that can never be drawn as it is. */
    showable: boolean;
}

/** Where a raster stands, in words. Null for a document that is not a GeoTIFF. */
export function rasterMapState(document: WorkspaceDocument): RasterMapState | null {
    if (!document.raster_width) return null;
    switch (document.raster_map_status) {
        case 'ready':
            return { text: 'Ready', showable: true };
        case 'building':
            return { text: 'Being prepared, which can take several minutes for a large file', showable: true };
        case 'unavailable':
            return { text: `Can't be drawn. ${document.raster_map_reason ?? ''}`.trim(), showable: false };
        case 'failed':
            return { text: 'Preparing it stopped. Showing it starts again.', showable: true };
        default:
            return { text: 'Prepared the first time it is shown', showable: true };
    }
}

/** What the composer starts with. The person reads and sends it. */
export function showOnMapRequest(document: WorkspaceDocument): string {
    return `Show ${document.file_name || 'this file'} on a map.`;
}
