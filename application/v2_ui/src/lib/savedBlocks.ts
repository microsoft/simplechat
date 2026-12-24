// savedBlocks.ts
// Charts and diagrams saved to a workspace: what the server says about one, and the requests on it.
//
// A saved block is one item with one history, wherever it is shown. In a reply it arrives as the
// block's own entry with an `artifact` marker (`functions_saved_blocks.py`), so drawing it needs
// nothing new; the marker says whether it is live, who may change it, and which version it is.

import { api } from './apiClient';
import type {
    BlockRevisionEntry, MessageBlockRevisions, RevisionPlace, SavedBlockMarker,
} from './endpoints';
import type { ModelIdentity } from './models';
import type { WorkspaceSave, WorkspaceSaveDestination } from './workspaceSaves';
import type { ArtifactSaveMode } from './artifactSaveMode';

export type SavedBlockKind = 'mermaid' | 'simplechart';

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

export function readSavedBlock(entry: BlockRevisionEntry | null | undefined): SavedBlockInfo | null {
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

/** Someone changed the item while the reader was editing. Their draft is still theirs. */
export interface SavedBlockConflict {
    changedBy: string;
    changedIn: RevisionPlace | null;
    /** What the item is now, to look at before choosing. */
    source: string;
    version: number;
    revisions: MessageBlockRevisions;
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
    return {
        changedBy: typeof payload.changed_by === 'string' ? payload.changed_by : 'Someone',
        changedIn: (payload.changed_in as RevisionPlace | undefined) ?? null,
        source, version: saved.version, revisions,
    };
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
    original_source: string;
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
    block_kind: SavedBlockKind;
    source_hash: string;
    original_source: string;
    block_revisions: MessageBlockRevisions;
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

export function fetchSavedBlock(access: SavedBlockAccess, signal?: AbortSignal) {
    const query = new URLSearchParams(
        Object.entries(accessFields(access)).map(([name, value]) => [name, String(value)]),
    );
    return api.get<SavedBlockItem>(`${savedBlockPath(access)}${query.size ? `?${query}` : ''}`, signal);
}

export const changeSavedBlock = (
    access: SavedBlockAccess, action: 'revision' | 'current' | 'assist',
    body: Record<string, unknown> & Partial<ModelIdentity>, signal?: AbortSignal,
) => api.post<SavedBlockItem>(savedBlockPath(access, action), { ...accessFields(access), ...body }, signal);

/** A chart or diagram from Documents that a conversation shows. */
export interface AttachedBlock {
    document_id: string;
    artifact_type: 'chart' | 'diagram';
    block_kind: SavedBlockKind;
    /** The question it was added with. */
    message_id: string;
    title: string;
    source: string;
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
