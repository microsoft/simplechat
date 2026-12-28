// sharedMaps.ts
// Reading shared maps: the change cards the Azure Maps action leaves on a reply when it uses
// SimpleChat's shared map server, and the map snapshots the live map panel draws.
//
// A shared map is reached through a conversation that shows it or through its record in Documents,
// and every request says which (MapAccessRef). The agent opens it, adds places,
// routes and areas over several turns, and groups what it adds into phases. Each write is a new
// version, so the panel can show the map as it stood at any earlier point.
//
// Everything here is data an action or the map server returned, and is read the way inline maps
// are (inlineMaps.ts): text stays text, colours must look like colours, points must be real
// longitudes and latitudes, photos must be https links, and tiles come only from SimpleChat's own
// shared-map tile route. Nothing here touches the DOM, so it can be tested directly.

import {
    citationResult,
    readAreas,
    readMarkers,
    readPaths,
    readView,
    type MapArea,
    type MapMarker,
    type MapPath,
    type MapView,
} from './inlineMaps';
import { readComparePair, type ComparePair } from './mapCompare';
import { basemapName, basemapOptions, NO_BASEMAP, readHiddenLayerCount, readMapLayers, type MapLayer } from './mapLayers';

export const SHARED_MAP_CHANGE_RENDER_TYPE = 'shared_map_change';

/** SimpleChat's route for basemap tiles, which it fetches from the map server. */
export const SHARED_MAP_TILE_PATH = '/api/shared-maps/tiles';

const MAP_ID_PATTERN = /^map-[0-9a-f]{20}$/;
const PHASE_ID_PATTERN = /^P\d{1,3}$/;
const TILESET_PATTERN = /^[A-Za-z0-9._-]{1,64}$/;
const COLOR_PATTERN = /^#[0-9a-f]{3,8}$/i;
const DEFAULT_PHASE_COLOR = '#4dabf7';
const DEFAULT_TILESET = 'microsoft.base.road';
const LABEL_LIMIT = 5;
const UNCATEGORIZED = 'Uncategorized';

type UnknownRecord = Record<string, unknown>;

function isRecord(value: unknown): value is UnknownRecord {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function text(value: unknown, fallback = ''): string {
    return typeof value === 'string' && value.trim() ? value.trim() : fallback;
}

function count(value: unknown): number {
    return typeof value === 'number' && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
}

function phaseColor(value: unknown): string {
    const candidate = text(value);
    return COLOR_PATTERN.test(candidate) ? candidate : DEFAULT_PHASE_COLOR;
}

export function isSharedMapId(value: unknown): value is string {
    return typeof value === 'string' && MAP_ID_PATTERN.test(value);
}

/** A phase as a chip: its ID (P1, P2...), name and colour. */
export interface SharedMapPhaseRef {
    id: string;
    name: string;
    color: string;
}

function readPhaseRef(raw: unknown): SharedMapPhaseRef | null {
    if (!isRecord(raw)) {
        return null;
    }
    const id = text(raw.id);
    if (!PHASE_ID_PATTERN.test(id)) {
        return null;
    }
    return { id, name: text(raw.name, id), color: phaseColor(raw.color) };
}

/* -------------------------------------------------------------------------- */
/* Change cards                                                               */
/* -------------------------------------------------------------------------- */

export type SharedMapChangeAction =
    | 'create_map'
    | 'start_phase'
    | 'add_features'
    | 'update_feature'
    | 'retract_feature'
    | 'add_layer'
    | 'update_layer'
    | 'remove_layer'
    | 'update_map'
    | 'compare_layers'
    | 'show';

const CHANGE_ACTIONS = new Set<SharedMapChangeAction>([
    'create_map', 'start_phase', 'add_features', 'update_feature', 'retract_feature',
    'add_layer', 'update_layer', 'remove_layer', 'update_map', 'compare_layers', 'show',
]);

/** What one call of the action did to a shared map, as the change card under a reply shows it. */
export interface SharedMapChange {
    mapId: string;
    title: string;
    action: SharedMapChangeAction;
    /** The map's version once this change was made, so the card can open the map at that point. */
    version: number;
    phase: SharedMapPhaseRef | null;
    added: number;
    updated: number;
    retracted: number;
    skipped: number;
    /** How many layers the change added, changed and removed. */
    layers: { added: number; updated: number; removed: number };
    /** The background the change set, or empty. */
    basemap: string;
    /** The two layers the reply compares, which the card opens the map with. */
    compare: ComparePair | null;
    labels: string[];
    summary: string;
    conversationId: string;
    sourceActionName: string;
}

/** The change one citation describes, or null when it is not a shared map change. */
export function readSharedMapChange(citation: unknown): SharedMapChange | null {
    const result = citationResult(citation);
    if (!result || result.success === false || result.render_type !== SHARED_MAP_CHANGE_RENDER_TYPE) {
        return null;
    }
    const change = result.shared_map;
    if (!isRecord(change) || !isSharedMapId(change.map_id)) {
        return null;
    }
    const action = text(change.action) as SharedMapChangeAction;
    const version = count(change.version);
    if (!CHANGE_ACTIONS.has(action) || version < 1) {
        return null;
    }
    const layers = isRecord(result.layer_changes) ? result.layer_changes : {};
    const labels = Array.isArray(change.labels)
        ? change.labels.map((label) => text(label)).filter(Boolean).slice(0, LABEL_LIMIT)
        : [];
    return {
        mapId: change.map_id,
        title: text(change.title, 'Shared map'),
        action,
        version,
        phase: readPhaseRef(change.phase),
        added: count(change.added),
        updated: count(change.updated),
        retracted: count(change.retracted),
        skipped: count(change.skipped),
        layers: { added: count(layers.added), updated: count(layers.updated), removed: count(layers.removed) },
        basemap: text(result.basemap),
        compare: readComparePair(result.compare),
        labels,
        summary: text(result.summary),
        conversationId: text(change.conversation_id),
        sourceActionName: text(change.source_action_name),
    };
}

/** Every shared map change on a message, in citation order. A repeated identical call shows once. */
export function collectSharedMapChanges(citations: unknown): Array<{ key: string; change: SharedMapChange }> {
    if (!Array.isArray(citations)) {
        return [];
    }
    const seen = new Set<string>();
    const found: Array<{ key: string; change: SharedMapChange }> = [];
    citations.forEach((citation, index) => {
        const change = readSharedMapChange(citation);
        if (!change) {
            return;
        }
        const pair = change.compare ? `:${change.compare.left}:${change.compare.right}` : '';
        const fingerprint = `${change.mapId}:${change.action}:${change.version}${pair}`;
        if (!seen.has(fingerprint)) {
            seen.add(fingerprint);
            found.push({ key: `shared-map-${index}`, change });
        }
    });
    return found;
}

/** The card's headline: what the change did, in a few words. */
export function describeSharedMapChange(change: SharedMapChange): string {
    switch (change.action) {
        case 'create_map':
            return 'Created the shared map';
        case 'start_phase':
            return change.phase ? `Started phase ${change.phase.id}: ${change.phase.name}` : 'Started a new phase';
        case 'update_feature':
            return 'Updated a feature';
        case 'retract_feature':
            return 'Retracted a feature';
        case 'add_layer':
            return change.layers.added ? 'Added a layer' : 'That layer was already on the map';
        case 'update_layer':
            return change.layers.updated ? 'Changed a layer' : 'No change to the layer';
        case 'remove_layer':
            return change.layers.removed ? 'Removed a layer' : 'No change to the layer';
        case 'update_map':
            return change.basemap ? `Set the background to ${basemapName(change.basemap)}` : 'No change to the background';
        case 'compare_layers':
            return 'Compared two imagery layers';
        case 'show':
            return 'Showed the shared map';
        default: {
            const parts = [
                change.added ? `Added ${change.added}` : '',
                change.updated ? `updated ${change.updated}` : '',
                change.skipped ? `skipped ${change.skipped} already there` : '',
            ].filter(Boolean);
            return parts.length ? parts.join(', ') : 'No new features';
        }
    }
}

/* -------------------------------------------------------------------------- */
/* Maps linked to a conversation                                              */
/* -------------------------------------------------------------------------- */

export interface SharedMapListItem {
    mapId: string;
    title: string;
    version: number;
    activeCount: number;
    currentPhase: SharedMapPhaseRef | null;
    updatedAt: string;
    /** Selected as a source here, rather than made here. */
    attached: boolean;
    /** Deleted from the workspace. The conversation keeps showing it as it was. */
    archived: boolean;
}

export interface SharedMapList {
    enabled: boolean;
    canWrite: boolean;
    items: SharedMapListItem[];
}

export function readSharedMapList(raw: unknown): SharedMapList {
    if (!isRecord(raw) || raw.enabled !== true) {
        return { enabled: false, canWrite: false, items: [] };
    }
    const items = Array.isArray(raw.items) ? raw.items.flatMap((item): SharedMapListItem[] => {
        if (!isRecord(item) || !isSharedMapId(item.map_id)) {
            return [];
        }
        const counts = isRecord(item.counts) ? item.counts : {};
        return [{
            mapId: item.map_id,
            title: text(item.title, 'Shared map'),
            version: count(item.version),
            activeCount: count(counts.active),
            currentPhase: readPhaseRef(item.current_phase),
            updatedAt: text(item.updated_at),
            attached: item.attached === true,
            archived: item.archived === true,
        }];
    }) : [];
    // Most recently changed first: that is the map the conversation is working on.
    items.sort((left, right) => right.updatedAt.localeCompare(left.updatedAt));
    return { enabled: true, canWrite: raw.can_write === true, items };
}

/* -------------------------------------------------------------------------- */
/* Snapshots                                                                  */
/* -------------------------------------------------------------------------- */

export interface SharedMapPhase extends SharedMapPhaseRef {
    description: string;
    status: 'open' | 'closed';
    featureCount: number;
}

interface FeatureMeta {
    id: string;
    phaseId: string;
    category: string;
    createdVersion: number;
    updatedVersion: number;
}

export type SharedMapFeature =
    | (FeatureMeta & { kind: 'marker'; marker: MapMarker })
    | (FeatureMeta & { kind: 'path'; path: MapPath })
    | (FeatureMeta & { kind: 'area'; area: MapArea });

/** What this reader may do with the map, as SimpleChat worked it out for the path they came by. */
export interface SharedMapViewerAccess {
    /** False when the reader sees the last version shown to them and will get no more. */
    live: boolean;
    canWrite: boolean;
    /** Whether to offer restoring a version and undoing a change. */
    canRestore: boolean;
    /** Whether to offer Ask AI. Someone who can't change the map can still ask about it. */
    canAsk: boolean;
    /** Why the map stopped, in words, or empty while it is live. */
    notice: string;
}

const FROZEN_NOTICES: Record<string, string> = {
    deleted: 'This map is no longer in the workspace. You see the last version shown here.',
    unshared: 'This map is no longer shared with you. You see the last version shown here.',
};
const ARCHIVED_NOTICE = 'This map was deleted from the workspace, so it can no longer change.';

function readViewerAccess(raw: UnknownRecord): SharedMapViewerAccess {
    const access = isRecord(raw.access) ? raw.access : {};
    const live = access.live !== false;
    const archived = raw.archived === true;
    return {
        live: live && !archived,
        canWrite: live && !archived && access.can_write === true,
        canRestore: live && !archived && access.can_restore === true,
        canAsk: live && !archived && access.can_ask === true,
        notice: !live
            ? FROZEN_NOTICES[text(access.frozen_reason)] ?? FROZEN_NOTICES.deleted
            : archived ? ARCHIVED_NOTICE : '',
    };
}

/** A restore or an undo that hasn't finished. The map can't be changed until it has. */
export interface SharedMapRestoring {
    toVersion: number;
    /** The change being undone, or empty for a restore. */
    undoes: string;
}

function readRestoring(raw: unknown): SharedMapRestoring | null {
    return isRecord(raw) ? { toVersion: count(raw.to_version), undoes: text(raw.undoes) } : null;
}

export interface SharedMapSnapshot {
    mapId: string;
    title: string;
    summary: string;
    /** The map's own background, or `none`. */
    basemap: string;
    /** The backgrounds a reader can choose. */
    basemaps: Array<{ id: string; label: string }>;
    /** Where the map's own background comes from, or empty when it has none. */
    tileUrlTemplate: string;
    /** Imagery, from the bottom one up. */
    layers: MapLayer[];
    /** How many more layers the map has that this reader may not see. */
    hiddenLayers: number;
    attribution: string;
    backgroundColor: string;
    /** The map's latest version. */
    version: number;
    /** The version this snapshot shows. */
    asOfVersion: number;
    phases: SharedMapPhase[];
    features: SharedMapFeature[];
    view: MapView;
    access: SharedMapViewerAccess;
    restoring: SharedMapRestoring | null;
}

function featureMeta(raw: UnknownRecord): FeatureMeta | null {
    const id = text(raw.feature_id ?? raw.id);
    const phaseId = text(raw.phase_id);
    if (!id || !PHASE_ID_PATTERN.test(phaseId)) {
        return null;
    }
    const createdVersion = count(raw.created_version);
    return {
        id,
        phaseId,
        category: text(raw.category, UNCATEGORIZED).slice(0, 60),
        createdVersion,
        updatedVersion: Math.max(createdVersion, count(raw.updated_version)),
    };
}

/** The tile template for a tileset, or null when it is no background or not a plain identifier. */
export function sharedMapTileTemplate(tileset: unknown): string | null {
    const name = text(tileset, DEFAULT_TILESET);
    return name !== NO_BASEMAP && TILESET_PATTERN.test(name) ? `${SHARED_MAP_TILE_PATH}/${name}/{z}/{x}/{y}` : null;
}

/** A snapshot from the map server, or null when it is not a usable map. */
export function readSharedMapSnapshot(raw: unknown): SharedMapSnapshot | null {
    if (!isRecord(raw) || !isSharedMapId(raw.map_id)) {
        return null;
    }
    const basemap = text(raw.tileset_id, DEFAULT_TILESET);
    const tileUrlTemplate = basemap === NO_BASEMAP ? '' : sharedMapTileTemplate(basemap);
    const version = count(raw.version);
    if (tileUrlTemplate === null || version < 1) {
        return null;
    }
    const features: SharedMapFeature[] = [];
    const readEach = <T>(list: unknown, read: (items: unknown[]) => T[], wrap: (meta: FeatureMeta, item: T) => SharedMapFeature) => {
        if (!Array.isArray(list)) {
            return;
        }
        for (const entry of list) {
            const meta = isRecord(entry) ? featureMeta(entry) : null;
            const [item] = meta ? read([entry]) : [];
            if (meta && item) {
                features.push(wrap(meta, item));
            }
        }
    };
    readEach(raw.markers, readMarkers, (meta, marker) => ({ ...meta, kind: 'marker', marker }));
    readEach(raw.paths, readPaths, (meta, path) => ({ ...meta, kind: 'path', path }));
    readEach(raw.areas, readAreas, (meta, area) => ({ ...meta, kind: 'area', area }));

    const phases = Array.isArray(raw.phases) ? raw.phases.flatMap((phase): SharedMapPhase[] => {
        const ref = readPhaseRef(phase);
        if (!ref || !isRecord(phase)) {
            return [];
        }
        return [{
            ...ref,
            description: text(phase.description),
            status: phase.status === 'closed' ? 'closed' : 'open',
            featureCount: count(phase.feature_count),
        }];
    }) : [];

    const markers = features.flatMap((feature) => (feature.kind === 'marker' ? [feature.marker] : []));
    const paths = features.flatMap((feature) => (feature.kind === 'path' ? [feature.path] : []));
    const areas = features.flatMap((feature) => (feature.kind === 'area' ? [feature.area] : []));
    const asOfVersion = count(raw.as_of_version) || version;
    return {
        mapId: raw.map_id,
        title: text(raw.title, 'Shared map'),
        summary: text(raw.summary),
        basemap,
        basemaps: basemapOptions(raw.basemaps, basemap),
        tileUrlTemplate,
        layers: readMapLayers(raw.layers),
        hiddenLayers: readHiddenLayerCount(raw.hidden_layer_count),
        attribution: text(raw.tile_attribution),
        backgroundColor: COLOR_PATTERN.test(text(raw.background_color)) ? text(raw.background_color) : '#000000',
        version,
        asOfVersion: Math.min(asOfVersion, version),
        phases,
        features,
        view: readView(raw.view, markers, paths, areas),
        access: readViewerAccess(raw),
        restoring: readRestoring(raw.restoring),
    };
}

/** The features on show once hidden phases are taken out. */
export function visibleSharedMapFeatures(snapshot: SharedMapSnapshot, hiddenPhases: ReadonlySet<string>): SharedMapFeature[] {
    return hiddenPhases.size === 0
        ? snapshot.features
        : snapshot.features.filter((feature) => !hiddenPhases.has(feature.phaseId));
}

/** The legend: each category and how many of the shown features are in it, largest first. */
export function sharedMapCategories(features: SharedMapFeature[]): Array<{ category: string; count: number }> {
    const counts = new Map<string, number>();
    for (const feature of features) {
        counts.set(feature.category, (counts.get(feature.category) ?? 0) + 1);
    }
    return [...counts.entries()]
        .map(([category, total]) => ({ category, count: total }))
        .sort((left, right) => right.count - left.count || left.category.localeCompare(right.category));
}

/** The features added or changed after `version`, which the live map highlights for a moment. */
export function sharedMapFeaturesChangedSince(snapshot: SharedMapSnapshot, version: number): Set<string> {
    return new Set(snapshot.features.filter((feature) => feature.updatedVersion > version).map((feature) => feature.id));
}

/** The colour a feature's phase is drawn in, for the legend and the panel's list. */
export function sharedMapPhaseColor(snapshot: SharedMapSnapshot, phaseId: string): string {
    return snapshot.phases.find((phase) => phase.id === phaseId)?.color ?? DEFAULT_PHASE_COLOR;
}

/* -------------------------------------------------------------------------- */
/* Endpoints                                                                  */
/* -------------------------------------------------------------------------- */

export const conversationSharedMapsPath = (conversationId: string) =>
    `/api/conversations/${encodeURIComponent(conversationId)}/shared-maps`;

/**
 * How the reader reaches a map: a conversation that shows it, or its record in Documents.
 *
 * SimpleChat checks the one named and works out the rest from what it has stored, so this is
 * never a claim about who owns the map. `workspace` is `personal` or `group:<id>`; without it the
 * server looks for the record in every workspace the reader can open.
 */
export type MapAccessRef = { conversationId: string } | { documentId: string; workspace?: string };

export function mapAccessQuery(access: MapAccessRef): URLSearchParams {
    if ('conversationId' in access) {
        return new URLSearchParams({ conversation_id: access.conversationId });
    }
    return new URLSearchParams({
        document_id: access.documentId,
        ...(access.workspace ? { workspace: access.workspace } : {}),
    });
}

/** The same text for the same access, so an effect can depend on it. */
export const mapAccessKey = (access: MapAccessRef): string => mapAccessQuery(access).toString();

export function sharedMapSnapshotPath(mapId: string, access: MapAccessRef, asOfVersion?: number | null): string {
    const query = mapAccessQuery(access);
    if (asOfVersion) {
        query.set('as_of_version', String(asOfVersion));
    }
    return `/api/shared-maps/${encodeURIComponent(mapId)}/snapshot?${query.toString()}`;
}

/** The map as a file, at a version. `phases` limits it to some phases; empty means every one. */
export function sharedMapExportPath(
    mapId: string, access: MapAccessRef, format: 'geojson' | 'kml', asOfVersion: number, phases: string[] = [],
): string {
    const query = mapAccessQuery(access);
    query.set('format', format);
    query.set('as_of_version', String(asOfVersion));
    if (phases.length) {
        query.set('phases', phases.join(','));
    }
    return `/api/shared-maps/${encodeURIComponent(mapId)}/export?${query.toString()}`;
}

/** The map's change events. `EventSource` resends the last version it saw when it reconnects. */
export function sharedMapEventsPath(mapId: string, access: MapAccessRef, sinceVersion: number): string {
    const query = mapAccessQuery(access);
    query.set('since_version', String(Math.max(0, sinceVersion)));
    return `/api/shared-maps/${encodeURIComponent(mapId)}/events?${query.toString()}`;
}

/** The version a change event carries, or 0 when the frame is not a change. */
export function sharedMapEventVersion(data: unknown): number {
    if (typeof data !== 'string') {
        return 0;
    }
    try {
        const parsed: unknown = JSON.parse(data);
        return isRecord(parsed) ? count(parsed.version) : 0;
    } catch {
        return 0;
    }
}
