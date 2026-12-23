// mapArtifacts.ts
// Shared maps as records in Documents.
//
// A map in the documents list isn't a file: it has no source to download, extract or read again,
// and no document versions. Its record names the live map, and View opens it through the record,
// so whoever can open the document can open the map. What the reader may do is still decided by
// the server on each request; these checks only decide what to offer.

import { api } from './apiClient';
import { isScreeningAvailable } from './contentScreening';
import { documentId, normalizeTags } from './documentExplorer';
import type { DocumentReadScope } from './documentReadAdapter';
import { isSharedMapId, type MapAccessRef } from './sharedMaps';
import { isRecord } from './workspaceAuthoring';
import type { WorkspaceDocument } from './types';

type ArtifactFields = Pick<WorkspaceDocument, 'document_kind' | 'artifact_type'>;

/** A record that stands for something other than an extracted file. */
export const isArtifactDocument = (document: ArtifactFields): boolean => document.document_kind === 'artifact';

export const isMapDocument = (document: ArtifactFields): boolean =>
    isArtifactDocument(document) && document.artifact_type === 'map';

/** The live map a record stands for, or null when it isn't a map or names none. */
export function documentMapId(document: WorkspaceDocument): string | null {
    const mapId = document.artifact_ref?.map_id;
    return isMapDocument(document) && isSharedMapId(mapId) ? mapId : null;
}

/** How View reaches the map: through this record, in the workspace being browsed. */
export function documentMapAccess(scope: DocumentReadScope, document: WorkspaceDocument): MapAccessRef {
    return {
        documentId: documentId(document),
        workspace: scope.kind === 'group' ? `group:${scope.id}` : 'personal',
    };
}

export function canViewMap(document: WorkspaceDocument): boolean {
    return documentMapId(document) !== null && isScreeningAvailable(document)
        && document.shared_approval_status !== 'not_approved';
}

/** Anyone who can view a map may copy it into their own documents; in a group, the server says who may add one. */
export function canDuplicateMap(scope: DocumentReadScope, document: WorkspaceDocument): boolean {
    if (scope.kind === 'public' || !canViewMap(document)) {
        return false;
    }
    return scope.kind === 'personal' || document.document_actions?.includes('duplicate') === true;
}

/** Start a copy of a map. The copy is listed at once and fills in while the server works. */
export async function duplicateMap(scope: DocumentReadScope, document: WorkspaceDocument): Promise<{ id: string; title: string }> {
    if (!canDuplicateMap(scope, document)) {
        throw new Error('This map cannot be duplicated here. Refresh the document and try again.');
    }
    const id = encodeURIComponent(documentId(document));
    const response = await api.post<unknown>(scope.kind === 'group'
        ? `/api/group_documents/${id}/duplicate?group_id=${encodeURIComponent(scope.id)}`
        : `/api/documents/${id}/duplicate`, {});
    if (!isRecord(response) || typeof response.document_id !== 'string' || !response.document_id) {
        throw new Error('The copy was not confirmed. Refresh your documents before trying again.');
    }
    return { id: response.document_id, title: typeof response.title === 'string' ? response.title : 'the map' };
}

/** The tags SimpleChat keeps on a record. They can't be removed, so they carry a lock. */
export function systemTags(document: WorkspaceDocument): string[] {
    return normalizeTags(document.system_tags);
}

/** Whether every one of these documents has the tag locked, so removing it would change nothing. */
export function isLockedTag(documents: readonly WorkspaceDocument[], tag: string): boolean {
    return documents.length > 0 && documents.every((document) => systemTags(document).includes(tag));
}
