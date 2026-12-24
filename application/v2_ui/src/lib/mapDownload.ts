// mapDownload.ts
// Maps as files. A shared map's file is written by the map server; an inline map's is written
// here, from what the message already holds.

import type { InlineMap, LonLat, MapField } from './inlineMaps';

export type MapExportFormat = 'geojson' | 'kml';

const FACT_NAMES = new Set(['label', 'description']);

/** The name in a download's header, when it is one the map server writes. */
export function sharedMapExportFileName(disposition: string | null, format: MapExportFormat): string {
    const named = /filename="([A-Za-z0-9-]{1,80})\.(?:geojson|kml)"/.exec(disposition ?? '');
    return `${named?.[1] ?? 'map'}.${format}`;
}

function properties(label: string, description: string, fields: MapField[] = []): Record<string, string> {
    const result: Record<string, string> = { ...(label ? { label } : {}), ...(description ? { description } : {}) };
    for (const field of fields) {
        const base = FACT_NAMES.has(field.label) ? `field: ${field.label}` : field.label;
        let name = base;
        for (let count = 2; Object.hasOwn(result, name); count += 1) name = `${base} (${count})`;
        // Defined, not assigned: a field may be called __proto__.
        Object.defineProperty(result, name, { value: field.value, enumerable: true, configurable: true, writable: true });
    }
    return result;
}

const feature = (type: string, coordinates: LonLat | LonLat[] | LonLat[][], facts: Record<string, string>) => ({
    type: 'Feature', geometry: { type, coordinates }, properties: facts,
});

/** An inline map as an RFC 7946 feature collection. Photos and colours are left out. */
export function inlineMapGeoJson(map: InlineMap): string {
    return JSON.stringify({
        type: 'FeatureCollection',
        name: map.title,
        features: [
            ...map.markers.map((item) => feature('Point', item.lonLat, properties(item.label, item.description, item.fields))),
            ...map.paths.map((item) => feature('LineString', item.coordinates, properties(item.label, item.description))),
            ...map.areas.map((item) => feature('Polygon', [item.coordinates], properties(item.label, item.description))),
        ],
    });
}

export function inlineMapFileName(map: InlineMap): string {
    const words = map.title.replace(/[^A-Za-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60).replace(/-$/, '');
    return `${words || 'map'}.geojson`;
}

/** Hand a file to the browser without leaving the page. */
export function saveMapFile(contents: Blob, fileName: string): void {
    const url = URL.createObjectURL(contents);
    const link = document.createElement('a');
    link.href = url;
    link.download = fileName;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
}
