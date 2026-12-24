// sharedMapAssist.ts
// Ask AI on a shared map: what is sent, and how the answer is read.
//
// The server answers with words, what it did to the map, and where to move this reader's view. Everything
// in an answer is text a model wrote or numbers the server worked out: text stays text, and a view is used
// only when it is a real place. The thread itself lives in this page, so a follow-up sends its earlier turns.

import type { AssistExchange } from './assistThread';
import { mapAccessKey, mapAccessQuery, type MapAccessRef } from './sharedMaps';

/** Earlier turns a follow-up sends. The server keeps no more than this. */
const MAX_TURNS = 12;

/** Where to move the reader's own view of the map. */
export type MapViewTarget =
    | { kind: 'all' }
    | { kind: 'bounds'; bounds: [number, number, number, number]; zoom: number | null };

export interface MapAssistAnswer {
    /** The words the thread keeps: what was done, what was said, and what could not be done. */
    text: string;
    /** The version the change made, or null when nothing changed. */
    version: number | null;
    view: MapViewTarget | null;
}

export interface MapAssistTurn {
    role: 'user' | 'assistant';
    content: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}

const text = (value: unknown) => (typeof value === 'string' ? value.trim() : '');

function position(longitude: unknown, latitude: unknown): [number, number] | null {
    const valid = typeof longitude === 'number' && typeof latitude === 'number'
        && Math.abs(longitude) <= 180 && Math.abs(latitude) <= 90;
    return valid ? [longitude, latitude] : null;
}

function readView(raw: unknown): MapViewTarget | null {
    if (!isRecord(raw)) {
        return null;
    }
    if (raw.fit === 'all') {
        return { kind: 'all' };
    }
    if (Array.isArray(raw.bounds)) {
        const [west, south, east, north] = raw.bounds;
        const low = position(west, south);
        const high = position(east, north);
        return low && high && low[0] <= high[0] && low[1] <= high[1] ? { kind: 'bounds', bounds: [...low, ...high], zoom: null } : null;
    }
    const center = Array.isArray(raw.center) ? position(raw.center[0], raw.center[1]) : null;
    const zoom = typeof raw.zoom === 'number' && raw.zoom >= 1 && raw.zoom <= 22 ? raw.zoom : 14;
    return center ? { kind: 'bounds', bounds: [...center, ...center], zoom } : null;
}

export function readMapAssistAnswer(raw: unknown): MapAssistAnswer {
    const answer = isRecord(raw) ? raw : {};
    const refused = (Array.isArray(answer.refused) ? answer.refused : []).map(text).filter(Boolean);
    const parts = [text(answer.summary), text(answer.reply), refused.map((reason) => `- ${reason}`).join('\n')].filter(Boolean);
    return {
        text: parts.join('\n\n') || 'There was no answer. Try asking in another way.',
        version: typeof answer.version === 'number' && answer.version > 0 ? answer.version : null,
        view: readView(answer.view),
    };
}

/** The finished exchanges of this page's thread as turns, so "make it bigger" has something to refer to. */
export function mapAssistTurns(exchanges: readonly AssistExchange[]): MapAssistTurn[] {
    return exchanges
        .filter((exchange) => exchange.status === 'done' && exchange.reply)
        .flatMap((exchange): MapAssistTurn[] => [
            { role: 'user', content: exchange.text },
            { role: 'assistant', content: exchange.reply ?? '' },
        ])
        .slice(-MAX_TURNS);
}

export function sharedMapAssistPath(mapId: string, access: MapAccessRef): string {
    return `/api/shared-maps/${encodeURIComponent(mapId)}/assist?${mapAccessQuery(access).toString()}`;
}

/** One thread per map and way of reaching it. */
export const mapThreadKey = (mapId: string, access: MapAccessRef): string => `map:${mapId}:${mapAccessKey(access)}`;
