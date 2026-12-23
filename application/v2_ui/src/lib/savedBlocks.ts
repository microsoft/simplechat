// savedBlocks.ts
// Charts, diagrams and generated images saved to a workspace: what the server says about one, and the requests on it.
//
// A saved block is one item with one history, wherever it is shown. In a reply it arrives as the
// block's own entry with an `artifact` marker (`functions_saved_blocks.py`), so drawing it needs
// nothing new; the marker says whether it is live, who may change it, and which version it is.

import { api, apiUrl } from './apiClient';
import type {
    ImageRevisionEntry, MessageBlockRevisions, RevisionPlace, SavedBlockMarker,
} from './endpoints';
import type { ModelIdentity } from './models';
import type { WorkspaceSave, WorkspaceSaveDestination } from './workspaceSaves';
import type { ArtifactSaveMode } from './artifactSaveMode';

export type SavedBlockKind = 'mermaid' | 'simplechart' | 'image';

/** An image is a message of its own, so the server files it under one fixed name instead of a fingerprint. */
export const IMAGE_BLOCK_HASH = 'image';

export interface SavedBlockInfo {
    documentId: string;
    title: string;
    version: number;
    /** False when the item was deleted, or is no longer shared with the reader. */
    live: boolean;
    canEdit: boolean;
    /** Whether the reader can open it from Documents. A conversation alone doesn't give that. */
    canOpen: boolean;
    /** Whether the whole history is here, or only the current version. */
    complete: boolean;
    frozenReason: string;
}

export function readSavedBlock(entry: { artifact?: SavedBlockMarker } | null | undefined): SavedBlockInfo | null {
    const marker: SavedBlockMarker | undefined = entry?.artifact;
    if (!marker?.document_id) {
        return null;
    }
    return {
        documentId: marker.document_id,
        title: marker.title ?? '',
        version: typeof marker.version === 'number' ? marker.version : 0,
        live: marker.live === true,
        canEdit: marker.live === true && marker.can_edit === true,
        canOpen: marker.can_open === true,
        complete: marker.complete === true,
        frozenReason: marker.frozen_reason ?? '',
    };
}

/** Why a saved item can't be changed here, or null when it can. */
export function savedBlockReadOnlyReason(saved: SavedBlockInfo | null, noun: string): string | null {
    // A deleted item is an ordinary block of the conversation again.
    if (!saved || saved.canEdit || saved.frozenReason === 'deleted') {
        return null;
    }
    if (!saved.live) {
        return saved.frozenReason === 'unshared'
            ? `This ${noun} is no longer shared with you. You see the version this conversation last showed.`
            : `This ${noun} can't be opened from the workspace at the moment. You see the version last shown here.`;
    }
    return `You can view this ${noun} but not change it. Duplicate it in Documents to make your own.`;
}

/** Someone changed the item while the reader was editing. */
export interface SavedItemConflict {
    changedBy: string;
    changedIn: RevisionPlace | null;
    version: number;
}

/** The same for a chart or diagram, whose draft is still the reader's. */
export interface SavedBlockConflict extends SavedItemConflict {
    /** What the item is now, to look at before choosing. */
    source: string;
    revisions: MessageBlockRevisions;
}

/** The same for an image, with what it is now. */
export interface SavedImageConflict extends SavedItemConflict {
    entry: ImageRevisionEntry;
}

const conflictAuthor = (payload: Record<string, unknown>) => ({
    changedBy: typeof payload.changed_by === 'string' ? payload.changed_by : 'Someone',
    changedIn: (payload.changed_in as RevisionPlace | undefined) ?? null,
});

export function readSavedImageConflict(payload: Record<string, unknown> | null): SavedImageConflict | null {
    const entry = payload?.image_revisions as ImageRevisionEntry | undefined;
    const saved = readSavedBlock(entry);
    return payload?.code === 'saved_item_changed' && entry && saved
        ? { ...conflictAuthor(payload), version: saved.version, entry } : null;
}

export function readSavedBlockConflict(
    payload: Record<string, unknown> | null, kind: string, blockIndex: number,
): SavedBlockConflict | null {
    if (payload?.code !== 'saved_item_changed') {
        return null;
    }
    const revisions = payload.block_revisions as MessageBlockRevisions | undefined;
    const entry = revisions?.[kind]?.[String(blockIndex)];
    const saved = readSavedBlock(entry);
    const source = entry?.revisions?.[entry.current ?? 0]?.source;
    if (!revisions || !saved || typeof source !== 'string') {
        return null;
    }
    return { ...conflictAuthor(payload), source, version: saved.version, revisions };
}

/** Where a version was made, in words. A conversation the reader can't open is never named. */
export function describePlace(place: RevisionPlace | null | undefined): string {
    if (!place) {
        return '';
    }
    if (place.place === 'documents') {
        return 'in Documents';
    }
    return place.place === 'conversation' && place.title ? `in ${place.title}` : 'in another conversation';
}

/* -------------------------------------------------------------------------- */
/* Requests                                                                    */
/* -------------------------------------------------------------------------- */

export interface BlockTarget {
    message_id: string;
    block_kind: string;
    block_index: number;
    source_hash: string;
}

export interface BlockSavesResponse {
    mode: ArtifactSaveMode;
    destination: WorkspaceSaveDestination | null;
    personal_available: boolean;
    blocks: (WorkspaceSave & Omit<BlockTarget, 'source_hash'>)[];
}

export const fetchBlockSaves = (conversationId: string, shared: boolean, blocks: BlockTarget[]) =>
    api.post<BlockSavesResponse>('/api/saved-blocks/state', { conversation_id: conversationId, shared, blocks });

export const saveBlock = (conversationId: string, shared: boolean, target: BlockTarget, extra: {
    original_source?: string;
    workspace_scope?: 'personal';
    /** Add the block to this saved item as its newest version, instead of making a new item. */
    as_version_of?: string;
}) => api.post<WorkspaceSave>('/api/saved-blocks', { conversation_id: conversationId, shared, ...target, ...extra });

export const cancelBlockSave = (conversationId: string, shared: boolean, target: BlockTarget) =>
    api.post<WorkspaceSave>('/api/saved-blocks/cancel', { conversation_id: conversationId, shared, ...target });

/** How a reader reaches an item: from Documents, or through a conversation that shows it. */
export interface SavedBlockAccess {
    documentId: string;
    /** `personal` or `group:<id>`, when it is opened from that workspace. */
    workspace?: string;
    conversationId?: string;
    shared?: boolean;
    /** The reply's block that is the item. Without it, the conversation shows the item by itself. */
    block?: BlockTarget;
}

export interface SavedBlockItem {
    document_id: string;
    title: string;
    block_kind: Exclude<SavedBlockKind, 'image'>;
    source_hash: string;
    original_source: string;
    block_revisions: MessageBlockRevisions;
}

/** A saved image, whose versions are files read through `savedImageUrl`. */
export interface SavedImageItem {
    document_id: string;
    title: string;
    block_kind: 'image';
    image_revisions: ImageRevisionEntry;
}

function accessFields(access: SavedBlockAccess): Record<string, unknown> {
    return {
        ...(access.workspace ? { workspace: access.workspace } : {}),
        ...(access.conversationId ? { conversation_id: access.conversationId, shared: access.shared === true } : {}),
        ...(access.block ?? {}),
    };
}

export function savedBlockPath(access: SavedBlockAccess, action = ''): string {
    const path = `/api/saved-blocks/${encodeURIComponent(access.documentId)}`;
    return action ? `${path}/${action}` : path;
}

const accessQuery = (access: SavedBlockAccess, extra: Record<string, unknown> = {}) => new URLSearchParams(
    Object.entries({ ...accessFields(access), ...extra }).map(([name, value]) => [name, String(value)]),
);

export function fetchSavedBlock<Item = SavedBlockItem>(access: SavedBlockAccess, signal?: AbortSignal) {
    const query = accessQuery(access);
    return api.get<Item>(`${savedBlockPath(access)}${query.size ? `?${query}` : ''}`, signal);
}

export const changeSavedBlock = <Item = SavedBlockItem>(
    access: SavedBlockAccess, action: 'revision' | 'current' | 'assist',
    body: Record<string, unknown> & Partial<ModelIdentity>, signal?: AbortSignal,
) => api.post<Item>(savedBlockPath(access, action), { ...accessFields(access), ...body }, signal);

/** One version of a saved image. Its own address keeps a browser from showing an older copy. */
export function savedImageUrl(access: SavedBlockAccess, revisionId: string, download = false): string {
    const query = accessQuery(access, { ...(revisionId ? { rev: revisionId } : {}), ...(download ? { download: 1 } : {}) });
    return apiUrl(`${savedBlockPath(access, 'image')}?${query}`);
}

/** A chart, diagram or image from Documents that a conversation shows. */
export interface AttachedBlock {
    document_id: string;
    /** `personal` or `group:<id>`: where the item is kept. */
    workspace: string;
    artifact_type: 'chart' | 'diagram' | 'image';
    block_kind: SavedBlockKind;
    /** The question it was added with. */
    message_id: string;
    title: string;
    /** The text of a chart or diagram. An image has a prompt and the id of the version shown. */
    source: string;
    prompt?: string;
    revision_id?: string;
    version: number;
    live: boolean;
    can_edit: boolean;
    can_open: boolean;
    frozen_reason?: string;
}

export const fetchAttachedBlocks = (conversationId: string, shared: boolean, signal?: AbortSignal) =>
    api.get<{ items: AttachedBlock[] }>(
        `/api/conversations/${encodeURIComponent(conversationId)}/saved-blocks${shared ? '?shared=true' : ''}`, signal,
    );
