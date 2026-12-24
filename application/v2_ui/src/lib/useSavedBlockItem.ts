// useSavedBlockItem.ts
// One saved chart or diagram opened by itself, from Documents or as a card in a conversation.
//
// It answers in the shape `useBlockRevisions` does, so the same chart, diagram and editors draw and
// change it. The difference is where a change goes: to the item, not through a reply that shows it.

import { useCallback, useEffect, useMemo, useState } from 'react';
import type { AssistSendRequest, AssistSendResult } from './assistThread';
import { describeSourceProblem, readBlockEntryState, type BlockRevisionState } from './blockRevisions';
import { ApiError } from './apiClient';
import type { BlockRevisionEntry } from './endpoints';
import {
    changeSavedBlock, fetchSavedBlock, readSavedBlock, readSavedBlockConflict,
    type AttachedBlock, type SavedBlockAccess, type SavedBlockConflict, type SavedBlockItem,
} from './savedBlocks';
import { composerModelIdentity, isAbortError } from '../stores/chatStore';

export interface SavedBlockItemState {
    item: SavedBlockItem | null;
    /** Why the item could not be opened. */
    problem: string | null;
    revisions: BlockRevisionState;
}

const NOUNS = { simplechart: 'chart', mermaid: 'diagram' } as const;

const nothing = () => undefined;

/** What a conversation last showed of an item, in the shape of a stored entry. */
function shownEntry(shown: AttachedBlock): BlockRevisionEntry {
    return {
        current: 0,
        revisions: [{ id: 'shown', source: shown.source, origin: 'manual' }],
        artifact: {
            document_id: shown.document_id, title: shown.title, version: shown.version, live: shown.live,
            can_edit: shown.can_edit, can_open: shown.can_open, frozen_reason: shown.frozen_reason,
        },
    };
}

function errorText(error: unknown, fallback: string): string {
    return error instanceof Error && error.message ? error.message : fallback;
}

interface SavedBlockItemOptions {
    /** Reads the item again when it changes, such as when the conversation has a newer version. */
    refreshKey?: unknown;
    /** What to draw until the item is read, or instead of it when it can't be. */
    shown?: AttachedBlock;
    onChanged?: () => void;
}

/** `access` is null for an item that can no longer be opened, which then stays as it was `shown`. */
export function useSavedBlockItem(
    access: SavedBlockAccess | null, { refreshKey, shown, onChanged }: SavedBlockItemOptions = {},
): SavedBlockItemState {
    const { documentId, workspace, conversationId, shared } = access ?? {};
    const target = useMemo<SavedBlockAccess | null>(
        () => (documentId ? { documentId, workspace, conversationId, shared } : null),
        [documentId, workspace, conversationId, shared],
    );
    const [item, setItem] = useState<SavedBlockItem | null>(null);
    const [problem, setProblem] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [conflict, setConflict] = useState<SavedBlockConflict | null>(null);

    useEffect(() => {
        if (!target) {
            return undefined;
        }
        const controller = new AbortController();
        setProblem(null);
        fetchSavedBlock(target, controller.signal)
            .then((found) => { if (!controller.signal.aborted) setItem(found); })
            .catch((cause) => {
                if (!controller.signal.aborted) setProblem(errorText(cause, 'This item could not be opened.'));
            });
        return () => controller.abort();
    }, [target, refreshKey]);

    // Images have a hook of their own, `useSavedImageItem`.
    const kind = item?.block_kind ?? (shown?.block_kind === 'mermaid' ? 'mermaid' : 'simplechart');
    const entry = item?.block_revisions?.[kind]?.['0'] ?? (shown ? shownEntry(shown) : null);
    const saved = readSavedBlock(entry);
    const version = saved?.version;

    const change = useCallback(async (
        action: 'revision' | 'current' | 'assist', body: Record<string, unknown>, signal?: AbortSignal,
    ): Promise<AssistSendResult> => {
        if (!target) {
            return { ok: false, error: 'This item could not be opened.' };
        }
        setBusy(true);
        setError(null);
        try {
            setItem(await changeSavedBlock(target, action, { expected_version: version, ...body }, signal));
            setConflict(null);
            onChanged?.();
            return { ok: true };
        } catch (cause) {
            if (signal?.aborted || isAbortError(cause)) {
                return { ok: false, error: '', aborted: true };
            }
            const payload = cause instanceof ApiError && cause.status === 409
                ? cause.payload as Record<string, unknown> | null : null;
            const changed = readSavedBlockConflict(payload, kind, 0);
            setConflict(changed);
            const message = errorText(cause, 'That change could not be saved.');
            if (!changed) setError(message);
            return { ok: false, error: message };
        } finally {
            setBusy(false);
        }
    }, [target, version, kind, onChanged]);

    const state = readBlockEntryState(entry, item?.original_source ?? '');
    const canPersist = item !== null;
    return {
        item, problem,
        revisions: {
            ...state, canPersist, busy, error, saved, conflict,
            clearError: useCallback(() => setError(null), []),
            save: async (source, origin = 'manual', note = '') => {
                const invalid = describeSourceProblem(source, kind);
                if (invalid) {
                    setError(invalid);
                    return false;
                }
                return (await change('revision', { source, origin, note })).ok;
            },
            restore: async (revisionId) => (await change('current', { revision_id: revisionId })).ok,
            ask: (request: AssistSendRequest) => {
                const instruction = request.text.trim();
                return instruction
                    ? change('assist', { instruction, ...composerModelIdentity() }, request.signal)
                    : Promise.resolve({ ok: false, error: 'Describe the change you want.' } as AssistSendResult);
            },
            saveOver: async (source) => (
                conflict ? (await change('revision', {
                    source, origin: 'manual', note: '', expected_version: conflict.version,
                })).ok : false
            ),
            useTheirs: () => {
                if (conflict && item) setItem({ ...item, block_revisions: conflict.revisions });
                setConflict(null);
            },
            // It is always read with its whole history, and it is an item already.
            loadHistory: nothing,
            adopt: nothing,
            threadKey: canPersist ? `saved-item:${documentId}` : null,
            conversationId: conversationId ?? `document:${documentId}`,
            noun: NOUNS[kind],
        },
    };
}
