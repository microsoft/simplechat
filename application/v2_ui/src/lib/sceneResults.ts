// sceneResults.ts
// Reading the scene lists a Planetary Computer action leaves on a reply.
//
// Every value comes from an outside imagery catalog, so it is read as data: ids and names stay text,
// numbers must be finite, and nothing here is ever used as an address. Nothing here touches the DOM,
// so it can be tested directly.

import { citationResult } from './inlineMaps';

export const SCENE_RESULTS_RENDER_TYPE = 'imagery_search_results';
const SCENE_SEARCH_FUNCTION_NAME = 'search_scenes';
const MAX_SCENES = 50;

type UnknownRecord = Record<string, unknown>;

export interface Scene {
    itemId: string;
    /** When the scene was taken, or the period it covers. */
    acquired: string;
    cloudCover: string;
    area: string;
}

export interface SceneResults {
    collectionTitle: string;
    scenes: Scene[];
    moreAvailable: boolean;
    /** Who the data is from, its licence and the action that found it. */
    credit: string;
}

export interface SceneResultsCitation {
    key: string;
    results?: SceneResults;
    /** Where the full list is stored, when the message keeps only its first rows. */
    artifactId?: string;
}

function isRecord(value: unknown): value is UnknownRecord {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function text(value: unknown): string {
    return typeof value === 'string' ? value.trim() : '';
}

function finite(value: unknown): value is number {
    return typeof value === 'number' && Number.isFinite(value);
}

function sceneDay(value: unknown): string {
    const moment = text(value) ? new Date(text(value)) : null;
    return moment && !Number.isNaN(moment.getTime())
        ? moment.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' })
        : '';
}

function readScene(raw: unknown): Scene | null {
    if (!isRecord(raw) || !text(raw.item_id)) {
        return null;
    }
    const range = [sceneDay(raw.acquired_from), sceneDay(raw.acquired_to)].filter(Boolean);
    const cover = raw.cloud_cover;
    const box = raw.bbox;
    return {
        itemId: text(raw.item_id),
        acquired: sceneDay(raw.acquired_at) || range.join(' to ') || 'Date not given',
        cloudCover: !finite(cover) ? '–' : cover > 0 && cover < 1 ? '<1%' : `${Math.round(cover)}%`,
        area: Array.isArray(box) && box.length === 4 && box.every(finite)
            ? box.map((part) => part.toFixed(2)).join(', ')
            : '–',
    };
}

/** The scene list in one agent citation, or null when the citation is not one. */
export function readSceneResults(citation: unknown): SceneResults | null {
    const result = citationResult(citation);
    if (!result || result.success === false || result.render_type !== SCENE_RESULTS_RENDER_TYPE || !Array.isArray(result.scenes)) {
        return null;
    }
    const scenes = result.scenes.map(readScene).filter((scene): scene is Scene => scene !== null).slice(0, MAX_SCENES);
    const providers = Array.isArray(result.providers) ? result.providers.map(text).filter(Boolean) : [];
    return {
        collectionTitle: text(result.collection_title) || text(result.collection_id) || 'Imagery',
        scenes,
        moreAvailable: result.more_available === true,
        credit: [
            providers.length ? `Data: ${providers.join(', ')}` : '',
            text(result.licence) ? `Licence: ${text(result.licence)}` : '',
            text(result.source_action_name),
        ].filter(Boolean).join(' · '),
    };
}

/** What the card says it holds. */
export function describeSceneResults(results: SceneResults): string {
    const total = results.scenes.length;
    if (total === 0) {
        return 'No scenes found';
    }
    return `${total} scene${total === 1 ? '' : 's'}${results.moreAvailable ? ', more in the catalog' : ''}`;
}

/** Every scene list on a message, in citation order. A repeated identical search shows once. */
export function collectSceneResults(citations: unknown): SceneResultsCitation[] {
    if (!Array.isArray(citations)) {
        return [];
    }
    const seen = new Set<string>();
    const found: SceneResultsCitation[] = [];
    citations.forEach((citation, index) => {
        if (!isRecord(citation)) {
            return;
        }
        const results = readSceneResults(citation) ?? undefined;
        const artifactId = citation.success !== false && (results || text(citation.function_name) === SCENE_SEARCH_FUNCTION_NAME)
            ? text(citation.artifact_id) || undefined
            : undefined;
        if (!results && !artifactId) {
            return;
        }
        const fingerprint = artifactId ?? JSON.stringify(results);
        if (!seen.has(fingerprint)) {
            seen.add(fingerprint);
            found.push({ key: `scenes-${index}`, results, artifactId });
        }
    });
    return found;
}
