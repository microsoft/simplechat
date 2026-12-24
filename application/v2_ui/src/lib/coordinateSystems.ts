// coordinateSystems.ts
// Naming the coordinate system of a map file that declares none.
//
// The server holds such a file until a person chooses, and never guesses. What a person may choose
// for is decided there on each request; the checks here only decide what to offer.

import { api } from './apiClient';
import { isScreeningAvailable } from './contentScreening';
import {
    isDocumentProcessingComplete, isDocumentProcessingFailure, isDocumentWaitingForInput,
} from './documentProcessingStatus';
import { documentId } from './documentExplorer';
import type { DocumentReadScope } from './documentReadAdapter';
import { isArtifactDocument } from './mapArtifacts';
import { isRecord } from './workspaceAuthoring';
import type { WorkspaceDocument } from './types';

export interface CoordinateSystem {
    code: string;
    name: string;
    kind: string;
    area: string;
}

export interface CoordinateSystemPlacement {
    /** West, south, east, north in WGS 84; null when the numbers have no position in the system. */
    bounds: number[] | null;
    /** Whether that touches the area the system is meant for; null when that isn't known. */
    insideArea: boolean | null;
}

function coordinateSystem(value: unknown): CoordinateSystem | null {
    if (!isRecord(value) || typeof value.code !== 'string' || typeof value.name !== 'string') return null;
    return {
        code: value.code,
        name: value.name,
        kind: typeof value.kind === 'string' ? value.kind : '',
        area: typeof value.area === 'string' ? value.area : '',
    };
}

const isBox = (value: unknown): value is number[] =>
    Array.isArray(value) && value.length === 4 && value.every((item) => Number.isFinite(item));

/** The file's own coordinate range, as [min x, min y, max x, max y], when it gave a usable one. */
export function rawExtent(document: WorkspaceDocument): number[] | null {
    return isBox(document.geo_crs_extent) ? document.geo_crs_extent : null;
}

/** Whether to offer the choice: only for a file that named no system, and not while it is processed. */
export function canChooseCoordinateSystem(
    scope: DocumentReadScope, document: WorkspaceDocument, currentUserId: string | null | undefined,
): boolean {
    if (isArtifactDocument(document) || !isScreeningAvailable(document) || document.is_current_version === false) return false;
    if (document.geo_crs_state !== 'needed' && document.geo_crs_state !== 'assigned') return false;
    if (![isDocumentWaitingForInput, isDocumentProcessingComplete, isDocumentProcessingFailure]
        .some((matches) => matches(document.status))) return false;
    return scope.kind === 'personal'
        ? Boolean(currentUserId) && document.user_id === currentUserId
        : document.document_actions?.includes('set_coordinate_system') === true;
}

export async function searchCoordinateSystems(query: string, signal?: AbortSignal): Promise<CoordinateSystem[]> {
    const response = await api.get<unknown>(`/api/coordinate-systems?q=${encodeURIComponent(query)}`, signal);
    if (!isRecord(response) || !Array.isArray(response.coordinate_systems)) {
        throw new Error('The list of coordinate systems could not be read. Try again.');
    }
    return response.coordinate_systems.map(coordinateSystem).filter((item) => item !== null);
}

export async function placeCoordinateSystem(code: string, extent: number[]): Promise<CoordinateSystemPlacement> {
    const response = await api.post<unknown>('/api/coordinate-systems/placement', { code, extent });
    if (!isRecord(response)) throw new Error('The position could not be worked out.');
    return {
        bounds: isBox(response.bounds) ? response.bounds : null,
        insideArea: typeof response.inside_area === 'boolean' ? response.inside_area : null,
    };
}

export async function setCoordinateSystem(scope: DocumentReadScope, document: WorkspaceDocument, code: string): Promise<void> {
    const id = encodeURIComponent(documentId(document));
    const base = scope.kind === 'group' ? `/api/groups/${encodeURIComponent(scope.id)}/documents`
        : scope.kind === 'public' ? `/api/public-workspaces/${encodeURIComponent(scope.id)}/documents`
            : '/api/documents';
    const response = await api.post<unknown>(`${base}/${id}/coordinate-system`, { code });
    if (!isRecord(response) || response.document_id !== documentId(document)) {
        throw new Error('The coordinate system was not confirmed. Refresh the document before trying again.');
    }
}

const degrees = (value: number, positive: string, negative: string) =>
    `${Math.abs(value).toFixed(3)}° ${value < 0 ? negative : positive}`;

/** Where a choice puts the file, in words. */
export function placementText(placement: CoordinateSystemPlacement): string {
    if (!placement.bounds) return "The file's coordinates have no position in this system. Choose another one.";
    const [west, south, east, north] = placement.bounds;
    const place = `Puts the file between ${degrees(south, 'N', 'S')} and ${degrees(north, 'N', 'S')}, `
        + `${degrees(west, 'E', 'W')} and ${degrees(east, 'E', 'W')}.`;
    return placement.insideArea === false ? `${place} That is outside the area this system is meant for.` : place;
}
