// useSavedImageItem.ts
// One saved image opened by itself, from Documents or as a card in a conversation.
//
// The image counterpart of `useSavedBlockItem.ts`: it answers in the shape `useImageRevisions` does,
// so the same editor shows and changes it, and a change goes to the item instead of a message.

import { useCallback, useEffect, useMemo, useState } from 'react';
import type { AssistSendResult } from './assistThread';
import { ApiError } from './apiClient';
import { imageChangeFields, type ImageRevisionEntry } from './endpoints';
import {
    describeImageChangeProblem, IMAGE_ASSIST_REPLY, imageRevisionOperation, readImageEntryState,
    toImageEditCapability, type ImageRevisionChange, type ImageRevisionState,
} from './imageRevisions';
import {
    changeSavedBlock, fetchSavedBlock, readSavedBlock, readSavedImageConflict, savedImageUrl,
    type AttachedBlock, type SavedBlockAccess, type SavedImageConflict, type SavedImageItem,
} from './savedBlocks';
import { useBootstrapStore } from '../stores/bootstrapStore';
import { composerModelIdentity, isAbortError } from '../stores/chatStore';

const nothing = () => undefined;

/** What a conversation last showed of an image, in the shape of a stored entry. */
function shownEntry(shown: AttachedBlock): ImageRevisionEntry {
    return {
        current: 0,
        revisions: [{ id: shown.revision_id ?? '', origin: 'original', prompt: shown.prompt ?? '', instruction: '' }],
        artifact: {
            document_id: shown.document_id, title: shown.title, version: shown.version, live: shown.live,
            can_edit: shown.can_edit, can_open: shown.can_open, frozen_reason: shown.frozen_reason,
        },
    };
}

function errorText(error: unknown, fallback: string): string {
    return error instanceof Error && error.message ? error.message : fallback;
}

export interface SavedImageItemState {
    item: SavedImageItem | null;
    /** Why the image could not be opened. */
    problem: string | null;
    revisions: ImageRevisionState;
    /** The current version's address. */
    imageSrc: string;
    /** The same, sent as a file to keep. */
    downloadHref: string;
}

/** `readItem` is false for an image that can no longer be opened, which then stays as it was `shown`. */
export function useSavedImageItem(access: SavedBlockAccess, { readItem = true, refreshKey, shown, onChanged }: {
    readItem?: boolean;
    refreshKey?: unknown;
    shown?: AttachedBlock;
    onChanged?: () => void;
} = {}): SavedImageItemState {
    const { documentId, workspace, conversationId, shared } = access;
    const target = useMemo<SavedBlockAccess>(
        () => ({ documentId, workspace, conversationId, shared }), [documentId, workspace, conversationId, shared],
    );
    const [item, setItem] = useState<SavedImageItem | null>(null);
    const [problem, setProblem] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [conflict, setConflict] = useState<SavedImageConflict | null>(null);

    useEffect(() => {
        if (!readItem) {
            return undefined;
        }
        const controller = new AbortController();
        setProblem(null);
        fetchSavedBlock<SavedImageItem>(target, controller.signal)
            .then((found) => { if (!controller.signal.aborted) setItem(found); })
            .catch((cause) => {
                if (!controller.signal.aborted) setProblem(errorText(cause, 'This image could not be opened.'));
            });
        return () => controller.abort();
    }, [target, readItem, refreshKey]);

    const entry = item?.image_revisions ?? (shown ? shownEntry(shown) : undefined);
    const saved = readSavedBlock(entry);
    const version = saved?.version;
    const state = readImageEntryState(entry, saved);

    const change = useCallback(async (
        action: 'revision' | 'current', body: Record<string, unknown>, signal?: AbortSignal,
    ): Promise<AssistSendResult> => {
        setBusy(true);
        setError(null);
        try {
            setItem(await changeSavedBlock<SavedImageItem>(target, action, { expected_version: version, ...body }, signal));
            setConflict(null);
            onChanged?.();
            return { ok: true, reply: IMAGE_ASSIST_REPLY };
        } catch (cause) {
            if (signal?.aborted || isAbortError(cause)) {
                return { ok: false, error: '', aborted: true };
            }
            const changed = readSavedImageConflict(cause instanceof ApiError && cause.status === 409
                ? cause.payload as Record<string, unknown> | null : null);
            setConflict(changed);
            return { ok: false, error: errorText(cause, 'That image could not be changed.') };
        } finally {
            setBusy(false);
        }
    }, [target, version, onChanged]);

    const revise = (request: ImageRevisionChange, signal?: AbortSignal, submissionId?: string) => {
        const capability = toImageEditCapability(useBootstrapStore.getState().data?.capabilities?.image_edit);
        const refused = describeImageChangeProblem(capability, request);
        if (refused) {
            return Promise.resolve<AssistSendResult>({ ok: false, error: refused });
        }
        return change('revision', {
            ...imageChangeFields({ ...request, operation: imageRevisionOperation(capability, request) }),
            ...(submissionId ? { submission_id: submissionId } : {}),
            ...(request.instruction ? composerModelIdentity() : {}),
        }, signal);
    };
    // The Ask tab's thread shows its own outcome. Everything else reports in the editor.
    const reported = async (attempt: Promise<AssistSendResult>) => {
        const result = await attempt;
        if (!result.ok && result.error) setError(result.error);
        return result.ok;
    };

    const canPersist = item !== null;
    const revisionUrl = useCallback((revisionId: string) => savedImageUrl(target, revisionId), [target]);
    const currentId = state.current?.id ?? '';
    return {
        item, problem,
        imageSrc: revisionUrl(currentId),
        downloadHref: savedImageUrl(target, currentId, true),
        revisions: {
            ...state, canPersist, busy, saved, conflict, revisionUrl, noun: 'image',
            error: conflict ? null : error,
            clearError: useCallback(() => setError(null), []),
            prompt: state.current?.prompt ?? '',
            revise: (request) => reported(revise(request)),
            ask: (request, asked) => revise(
                { ...asked, origin: 'ai', instruction: request.text }, request.signal, request.submissionId,
            ),
            restore: (revisionId) => reported(change('current', { revision_id: revisionId })),
            useTheirs: () => {
                if (conflict && item) setItem({ ...item, image_revisions: conflict.entry });
                setConflict(null);
            },
            // It is always read with its whole history, and it is an item already.
            loadHistory: nothing,
            adopt: nothing,
            threadKey: canPersist ? `saved-item:${documentId}` : null,
            conversationId: conversationId ?? `document:${documentId}`,
        },
    };
}
