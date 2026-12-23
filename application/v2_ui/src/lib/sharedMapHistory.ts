// sharedMapHistory.ts
// A shared map's change log as a person reads it: what each change did in words, who made it, and
// whether it can be undone. The log comes from SimpleChat's shared-map routes, one entry per version.
//
// A restore or an undo that needed several versions is one entry here, because it was one action.
// Text in the log was written by people and agents: it stays text, and nothing here touches the DOM.

import { mapAccessQuery, type MapAccessRef } from './sharedMaps';

/** How many versions one read of the log covers. */
export const HISTORY_PAGE_VERSIONS = 50;

const CHANGE_ID_PATTERN = /^C-\d{6,8}$/;
const LABEL_LIMIT = 3;

type UnknownRecord = Record<string, unknown>;

export interface SharedMapHistoryEntry {
    /** The change to undo. For an action in several parts, its last one: undoing any part undoes them all. */
    id: string;
    /** The map's version once this was done, which is the one to look at. */
    version: number;
    /** The first version it made. The same as `version` unless it took several. */
    firstVersion: number;
    /** What it did, in words. */
    summary: string;
    /** The instruction or the reason, when one was given. */
    note: string;
    labels: string[];
    who: string;
    /** Where it came from: Ask AI, an agent, a workflow or a person. */
    origin: string;
    at: string;
    phaseId: string;
    undoable: boolean;
    /** How many things an undo left as they were. */
    refused: number;
}

/** Something an undo left alone, and why. */
export interface SharedMapRefusal {
    label: string;
    message: string;
}

/** What a restore or an undo answered. */
export interface SharedMapRewindResult {
    done: boolean;
    unchanged: boolean;
    version: number;
    refused: SharedMapRefusal[];
}

function isRecord(value: unknown): value is UnknownRecord {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function text(value: unknown): string {
    return typeof value === 'string' ? value.trim() : '';
}

function wholeNumber(value: unknown): number {
    return typeof value === 'number' && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
}

function size(value: unknown): number {
    return Array.isArray(value) ? value.length : 0;
}

const plural = (count: number, noun: string) => `${count} ${noun}${count === 1 ? '' : 's'}`;

const FEATURE_LISTS = [['added', 'Added'], ['updated', 'Changed'], ['retracted', 'Removed'], ['reactivated', 'Brought back']] as const;
const LAYER_LISTS = [
    ['layers_added', 'Added'], ['layers_updated', 'Changed'], ['layers_removed', 'Removed'], ['layers_reactivated', 'Brought back'],
] as const;

/** "Added 3 features, removed 1 imagery layer", from the lists of a change. */
function describeItems(change: UnknownRecord): string {
    const parts = [
        ...FEATURE_LISTS.map(([list, verb]) => [size(change[list]), verb, 'feature'] as const),
        ...LAYER_LISTS.map(([list, verb]) => [size(change[list]), verb, 'imagery layer'] as const),
    ].filter(([count]) => count > 0).map(([count, verb, noun]) => `${verb} ${plural(count, noun)}`);
    const sentence = parts.map((part, index) => (index === 0 ? part : part.charAt(0).toLowerCase() + part.slice(1))).join(', ');
    return sentence || 'Changed the map';
}

function describe(change: UnknownRecord): string {
    const note = text(change.note);
    switch (change.action) {
        case 'create_map': return 'Made the map';
        case 'start_phase': return note ? `Started the phase ${note}` : 'Started a phase';
        case 'update_phase': return note ? `Changed the phase ${note}` : 'Changed a phase';
        case 'update_map': return note ? `Changed the ${note}` : 'Changed the map';
        case 'archive_map': return 'Deleted the map';
        case 'restore': return `Restored version ${wholeNumber(change.to_version)}`;
        case 'undo': return `Undid the change made in version ${Number(text(change.undoes).slice(2)) || '?'}`;
        default: return describeItems(change);
    }
}

function readEntry(change: UnknownRecord): SharedMapHistoryEntry | null {
    const id = text(change.id);
    const version = wholeNumber(change.version);
    if (!CHANGE_ID_PATTERN.test(id) || version < 1) {
        return null;
    }
    const actor = isRecord(change.actor) ? change.actor : {};
    const agent = isRecord(actor.agent) ? text(actor.agent.name) : '';
    const person = text(actor.display_name);
    const askAi = change.origin === 'ask_ai';
    const given = askAi || change.action === 'retract_feature' || change.action === 'remove_layer';
    return {
        id,
        version,
        firstVersion: version,
        summary: describe(change),
        note: given ? text(change.note) : '',
        labels: (Array.isArray(change.labels) ? change.labels : []).map(text).filter(Boolean).slice(0, LABEL_LIMIT),
        who: agent && person ? `${agent}, for ${person}` : agent || person || 'Someone',
        origin: askAi ? 'Ask AI' : text(actor.run_id) ? 'Workflow' : agent ? 'Agent' : '',
        at: text(change.at),
        phaseId: text(change.phase_id),
        undoable: change.undoable === true,
        refused: wholeNumber(change.refused),
    };
}

/** The log's entries, newest first, with every part of one restore or undo as a single entry. */
export function readSharedMapHistory(raw: unknown): SharedMapHistoryEntry[] {
    const items = isRecord(raw) && Array.isArray(raw.items) ? raw.items : [];
    const entries: SharedMapHistoryEntry[] = [];
    const operations = new Map<string, SharedMapHistoryEntry>();
    const oldestFirst = items.filter(isRecord).sort((left, right) => wholeNumber(left.version) - wholeNumber(right.version));
    for (const change of oldestFirst) {
        const entry = readEntry(change);
        if (!entry) {
            continue;
        }
        const operationId = text(change.operation_id);
        const earlier = operations.get(operationId);
        if (operationId && earlier) {
            Object.assign(earlier, { ...entry, firstVersion: earlier.firstVersion });
            continue;
        }
        if (operationId) {
            operations.set(operationId, entry);
        }
        entries.push(entry);
    }
    return entries.reverse();
}

/** What a restore or an undo did, from the route's answer. */
export function readSharedMapRewind(raw: unknown): SharedMapRewindResult {
    const result = isRecord(raw) ? raw : {};
    return {
        done: result.status === 'complete',
        unchanged: result.unchanged === true,
        version: wholeNumber(result.version),
        refused: (Array.isArray(result.refused) ? result.refused : []).filter(isRecord).map((item) => ({
            label: text(item.label) || 'An item',
            message: text(item.message),
        })),
    };
}

const mapPath = (mapId: string, rest: string, query: URLSearchParams) =>
    `/api/shared-maps/${encodeURIComponent(mapId)}/${rest}?${query.toString()}`;

/**
 * The part of the log that ends at `lastVersion`. Every version is one entry of the log, so a page
 * is a run of versions and the newest one can be read first.
 */
export function sharedMapHistoryPath(mapId: string, access: MapAccessRef, lastVersion: number): string {
    const query = mapAccessQuery(access);
    query.set('since_version', String(Math.max(0, lastVersion - HISTORY_PAGE_VERSIONS)));
    query.set('limit', String(HISTORY_PAGE_VERSIONS));
    return mapPath(mapId, 'changes', query);
}

export const sharedMapRestorePath = (mapId: string, access: MapAccessRef): string => mapPath(mapId, 'restore', mapAccessQuery(access));

export const sharedMapUndoPath = (mapId: string, access: MapAccessRef, changeId: string): string =>
    mapPath(mapId, `changes/${encodeURIComponent(changeId)}/undo`, mapAccessQuery(access));
