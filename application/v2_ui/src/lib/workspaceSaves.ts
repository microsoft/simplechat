// workspaceSaves.ts
// What the Save to workspace control shows, decided from what the server says about a file.
//
// The server keeps the record of each save on the file itself and answers how far it got
// (`functions_workspace_saves.py`), so a reload, another tab and the classic interface agree.
// These are the rules for turning that answer, the person's preference and a request in flight
// into one control, written as pure functions so each can be checked without a DOM.

import type { ArtifactSaveMode } from './artifactSaveMode';
import type { PromotionTarget } from './generatedArtifactActions';
import { groupWorkspaceDocumentPath } from './groupWorkspaceNavigation';
import { publicWorkspaceDocumentPath } from './publicWorkspaceNavigation';

export type WorkspaceSaveState =
    | 'not_saved' | 'saved' | 'waiting_approval' | 'rejected' | 'removed' | 'unconfirmed' | 'blocked';

/** How far one file got. */
export interface WorkspaceSave {
    state: WorkspaceSaveState;
    /** False when another participant saved it to the conversation's group. */
    own?: boolean;
    reason_code?: string;
    workspace_scope?: 'personal' | 'group' | 'public';
    group_id?: string;
    public_workspace_id?: string;
    document_id?: string;
    /** On a chart or diagram that is itself the saved item now. */
    live_item_id?: string;
}

/** Where this conversation's files go. Null when the person has no workspace for them. */
export interface WorkspaceSaveDestination {
    workspace_scope: 'personal' | 'group';
    group_id?: string;
    name: string;
    approval_required: boolean;
    open: boolean;
}

export interface WorkspaceSavesResponse {
    mode: ArtifactSaveMode;
    destination: WorkspaceSaveDestination | null;
    personal_available: boolean;
    files: Record<string, WorkspaceSave>;
}

export interface SaveControlInput {
    mode: ArtifactSaveMode;
    save: WorkspaceSave;
    destination: WorkspaceSaveDestination | null;
    personalAvailable: boolean;
    busy: boolean;
}

export interface SaveControl {
    /** The state in words, when there is one to report. */
    status: { text: string; tone: 'ok' | 'warn' | 'muted' } | null;
    /** Opens the saved document. */
    href: string | null;
    /** The one button drawn on the item, or null. */
    button: { label: string; action: 'save' | 'save_personal' | 'cancel' } | null;
    /** Whether "Save to workspace" sits in the item's menu instead. */
    inMenu: boolean;
    /** Why the file cannot be saved. */
    note: string | null;
}

const REASONS: Record<string, string> = {
    download_approval_pending: 'This file can be saved once it is approved for download.',
    download_not_approved: 'This file was not approved, so it cannot be saved.',
    file_type_not_allowed: 'This type of file cannot be added to a workspace.',
    workspace_uploads_closed: 'The group is not accepting files at the moment.',
    no_workspace: 'You have no workspace this file can be saved to.',
    no_file_storage: 'Images cannot be saved yet, because file storage is not set up. Ask an administrator.',
};

const NOTHING: SaveControl = { status: null, href: null, button: null, inMenu: false, note: null };

export function savedDocumentPath(save: WorkspaceSave): string | null {
    if (!save.document_id) {
        return null;
    }
    if (save.workspace_scope === 'group') {
        return save.group_id ? groupWorkspaceDocumentPath(save.group_id, save.document_id) : null;
    }
    if (save.workspace_scope === 'public') {
        return save.public_workspace_id
            ? publicWorkspaceDocumentPath(save.public_workspace_id, save.document_id) : null;
    }
    return `/workspace/documents?document_id=${encodeURIComponent(save.document_id)}`;
}

/** The single control for a file. A file already saved says so whatever the preference is. */
export function saveControl({ mode, save, destination, personalAvailable, busy }: SaveControlInput): SaveControl {
    if (busy) {
        return { ...NOTHING, status: { text: 'Saving…', tone: 'muted' } };
    }
    const offer = (): SaveControl => (
        mode === 'never'
            ? { ...NOTHING, inMenu: true }
            : { ...NOTHING, button: { label: 'Save to workspace', action: 'save' } }
    );
    switch (save.state) {
        case 'saved':
            return { ...NOTHING, status: { text: 'Saved to workspace', tone: 'ok' }, href: savedDocumentPath(save) };
        case 'waiting_approval':
            return {
                ...NOTHING,
                status: { text: 'Waiting for approval', tone: 'warn' },
                button: save.own ? { label: 'Cancel request', action: 'cancel' } : null,
            };
        case 'rejected':
            return {
                ...NOTHING,
                status: { text: 'Not approved', tone: 'warn' },
                button: personalAvailable ? { label: 'Save to my workspace', action: 'save_personal' } : null,
            };
        case 'removed': {
            const again = destination?.open ? offer() : NOTHING;
            return { ...again, status: { text: 'No longer in the workspace', tone: 'muted' } };
        }
        case 'unconfirmed':
            return {
                ...NOTHING,
                note: 'The save could not be confirmed. Checking again does not make a second copy.',
                button: { label: 'Check again', action: 'save' },
            };
        case 'blocked':
            // Under "never" nothing was offered, so there is nothing to explain.
            return mode === 'never' ? NOTHING : { ...NOTHING, note: REASONS[save.reason_code ?? ''] ?? null };
        default:
            return destination ? offer() : NOTHING;
    }
}

/** The state a save request's answer leaves the file in, so the control changes without another read. */
export function saveFromAnswer(answer: unknown, target: Pick<PromotionTarget, 'scope' | 'groupId' | 'publicWorkspaceId'>): WorkspaceSave {
    const body = (answer && typeof answer === 'object' ? answer : {}) as {
        publication?: { state?: string; document_id?: string };
    };
    const states: Record<string, WorkspaceSaveState> = {
        queued: 'saved', approved: 'saved', pending_approval: 'waiting_approval',
        rejected: 'rejected', cancelled: 'not_saved',
    };
    return {
        state: states[body.publication?.state ?? ''] ?? 'unconfirmed',
        own: true,
        workspace_scope: target.scope,
        ...(target.groupId ? { group_id: target.groupId } : {}),
        ...(target.publicWorkspaceId ? { public_workspace_id: target.publicWorkspaceId } : {}),
        ...(body.publication?.document_id ? { document_id: body.publication.document_id } : {}),
    };
}

/** How long to wait before each look for an automatic save that has not shown up yet. */
export const AUTOMATIC_SAVE_CHECKS_MS: readonly number[] = [3000, 8000, 20000, 60000];
