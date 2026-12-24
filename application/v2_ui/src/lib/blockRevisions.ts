// blockRevisions.ts
// Reads and writes the edit history of one diagram inside a message.
//
// A rendered diagram has no identity of its own, so its history is addressed exactly the way
// its colours are — by the block's position among blocks of the same kind, plus a fingerprint
// of the block's *original* source. See blockVisualStyle.ts, which does the same thing for the
// same reasons; the two deliberately share the addressing so they agree about what a block is.
//
// The fingerprint is always taken over the original source, never the current one. That is what
// lets colours survive an edit: recolouring a diagram and then rewriting it should not lose the
// colour, and it would if the key moved every time the source changed.
//
// Nothing here rewrites the message. The stored `content` keeps the diagram the model produced,
// and the current revision is substituted over it at render time. The server does the same
// substitution when it builds the model's history, so the conversation and the screen agree on
// which version is real without the message itself ever being edited.

import { useCallback, useMemo, useState } from 'react';
import { useChatStore } from '../stores/chatStore';
import type { ConversationKind } from '../stores/chatStore';
import { ASSIST_INSTRUCTION_LIMITS } from './assistLimits';
import { blockThreadKey, type AssistSendRequest, type AssistSendResult } from './assistThread';
import { describeChartProblem } from './chartEdits';
import {
    fetchSavedBlock, readSavedBlock, type SavedBlockConflict, type SavedBlockInfo,
} from './savedBlocks';
import { fingerprintSource } from './visualPalettes';
import type {
    BlockRevision,
    BlockRevisionChatTurn,
    BlockRevisionEntry,
    MessageBlockRevisions,
} from './endpoints';

export type { BlockRevision, BlockRevisionChatTurn } from './endpoints';

/** Fence languages that can be edited. Matches BLOCK_REVISION_KINDS on the server. */
export const EDITABLE_BLOCK_KINDS = ['mermaid', 'simplechart'] as const;
export type EditableBlockKind = (typeof EDITABLE_BLOCK_KINDS)[number];

/** Longest source the server will store. Matches MAX_SOURCE_LENGTH. */
export const MAX_BLOCK_SOURCE_LENGTH = 20000;

/**
 * Longest instruction the assist endpoint accepts. Matches MAX_INSTRUCTION_LENGTH.
 *
 * Longer text is refused in the editor with a counter, never cut short, because a silently
 * truncated instruction asks the model for something the reader did not write.
 */
export const MAX_INSTRUCTION_LENGTH = ASSIST_INSTRUCTION_LIMITS.block;

/**
 * A line that would close the fence the diagram lives in.
 *
 * The server refuses these outright, because a source containing one would let an edit break
 * out of its own code block and inject markdown into the message. Checked here too so the
 * editor can say so while it is being typed rather than only on save.
 */
const FENCE_BREAKOUT_PATTERN = /^ {0,3}(?:`{3,}|~{3,})/m;

/**
 * Whether a source is something the server will accept, and why not when it is not.
 *
 * The first three checks are what the server itself enforces and apply to every kind. The kind
 * is then given a chance to add its own: a chart payload can be the right length and free of
 * fences and still not be a chart, which is worth saying before it is stored rather than after,
 * when the block would render as an error.
 */
export function describeSourceProblem(
    source: string,
    kind: EditableBlockKind = 'mermaid',
): string | null {
    const candidate = String(source ?? '').trim();
    if (!candidate) {
        return kind === 'simplechart'
            ? 'The chart cannot be empty.'
            : 'The diagram cannot be empty.';
    }
    if (candidate.length > MAX_BLOCK_SOURCE_LENGTH) {
        return `The ${kind === 'simplechart' ? 'chart' : 'diagram'} is too long by ${
            candidate.length - MAX_BLOCK_SOURCE_LENGTH
        } characters.`;
    }
    if (FENCE_BREAKOUT_PATTERN.test(candidate)) {
        return `The ${
            kind === 'simplechart' ? 'chart' : 'diagram'
        } cannot contain a line of backticks or tildes.`;
    }
    if (kind === 'simplechart') {
        return describeChartProblem(candidate);
    }
    return null;
}

/**
 * The stored entry for one block, or null when none of it still applies.
 *
 * An entry whose fingerprint no longer matches describes different content — the message was
 * edited, or a mask removed a block and shifted the positions — so it is reported as absent
 * rather than applied to whatever now sits at that position.
 */
function readStoredEntry(
    metadata: unknown,
    kind: string,
    blockIndex: number,
    sourceHash: string,
): BlockRevisionEntry | null {
    if (!metadata || typeof metadata !== 'object') {
        return null;
    }

    const stored = (metadata as Record<string, unknown>).block_revisions;
    if (!stored || typeof stored !== 'object') {
        return null;
    }

    const forKind = (stored as Record<string, unknown>)[kind];
    if (!forKind || typeof forKind !== 'object') {
        return null;
    }

    const entry = (forKind as Record<string, unknown>)[String(blockIndex)];
    if (!entry || typeof entry !== 'object') {
        return null;
    }

    const storedHash = (entry as BlockRevisionEntry).source_hash;
    if (typeof storedHash === 'string' && storedHash && storedHash !== sourceHash) {
        return null;
    }

    return entry as BlockRevisionEntry;
}

/** The revisions in a stored entry, ignoring anything that is not one. */
function readRevisions(entry: BlockRevisionEntry | null): BlockRevision[] {
    if (!entry || !Array.isArray(entry.revisions)) {
        return [];
    }
    return entry.revisions.filter(
        (revision): revision is BlockRevision =>
            Boolean(revision) && typeof revision?.source === 'string',
    );
}

/** Where `current` points, clamped into the revisions that actually exist. */
function readCurrentIndex(entry: BlockRevisionEntry | null, total: number): number {
    const current = entry?.current;
    if (typeof current !== 'number' || !Number.isInteger(current) || total === 0) {
        return 0;
    }
    return Math.min(Math.max(current, 0), total - 1);
}

export interface BlockRevisionState {
    /** The source to render: the current revision, or the original when there is none. */
    source: string;
    /** Every stored version, oldest first, with the original at index zero. */
    revisions: BlockRevision[];
    /** Which of them is showing. */
    currentIndex: number;
    /** The diagram's own sub-conversation. */
    chat: BlockRevisionChatTurn[];
    /** Whether anything other than the original is showing. */
    isEdited: boolean;
    /** Whether this block has any stored history at all. */
    hasHistory: boolean;
    /**
     * Whether a change can be kept.
     *
     * False while a reply is still streaming, because there is no message yet, and false for a
     * block the renderer could not number, because writing it would land in another block's slot.
     */
    canPersist: boolean;
    /** True while a request is in flight, so the editor can disable itself. */
    busy: boolean;
    error: string | null;
    clearError: () => void;
    /** Store an edited source as a new revision and show it. */
    save: (source: string, origin?: 'manual' | 'control', note?: string) => Promise<boolean>;
    /** Show one of the stored revisions. Nothing is discarded. */
    restore: (revisionId: string) => Promise<boolean>;
    /**
     * Ask the model to change the diagram, scoped to this block.
     *
     * Sent from the Ask tab's thread, which shows the outcome itself, so a failure is returned
     * rather than set as `error`.
     */
    ask: (request: AssistSendRequest) => Promise<AssistSendResult>;
    /** The Ask tab's thread, or null while nothing can be kept. */
    threadKey: string | null;
    /** The conversation an edit would be written to. */
    conversationId: string | null;
    /** Set when the block is a saved item: one history, shared by every conversation showing it. */
    saved: SavedBlockInfo | null;
    /** Someone changed the saved item meanwhile. Nothing the reader wrote has been stored or lost. */
    conflict: SavedBlockConflict | null;
    /** After a conflict: store the reader's own source as the newest version. */
    saveOver: (source: string) => Promise<boolean>;
    /** After a conflict: go on from what the item is now. */
    useTheirs: () => void;
    /** Read a saved item's whole history. A list of messages carries only the current version. */
    loadHistory: () => void;
    /** Turn to the saved item this block became after its message was read. */
    adopt: (documentId: string) => void;
    noun: 'chart' | 'diagram';
}

/** What one stored entry says to draw, for a block in a reply or a saved item opened by itself. */
export function readBlockEntryState(entry: BlockRevisionEntry | null, original: string) {
    const revisions = readRevisions(entry);
    const currentIndex = readCurrentIndex(entry, revisions.length);
    const saved = readSavedBlock(entry);
    return {
        source: revisions[currentIndex]?.source || original,
        revisions, currentIndex,
        chat: Array.isArray(entry?.chat) ? entry.chat : [],
        // A saved item that was only ever saved shows its first version in second place.
        isEdited: saved ? saved.version > 1 : revisions.length > 0 && currentIndex > 0,
        hasHistory: revisions.length > 1,
    };
}

/**
 * The edit history of one block, and the operations on it.
 *
 * `source` is the block's *original* source — the fence body as the model wrote it. Everything
 * is keyed off its fingerprint, and the hook returns the source that should actually be drawn.
 */
export function useBlockRevisions(
    kind: EditableBlockKind,
    source: string,
    messageId?: string,
    blockIndex?: number,
): BlockRevisionState {
    const sourceHash = useMemo(() => fingerprintSource(source), [source]);
    const canPersist =
        Boolean(messageId) && typeof blockIndex === 'number' && Number.isInteger(blockIndex);

    // Selecting the raw metadata rather than a derived object keeps the subscription stable:
    // zustand compares by reference, and building a new object inside the selector would
    // re-render every diagram in the thread on any store change.
    const storedMetadata = useChatStore((state) =>
        messageId
            ? state.messages.find((message) => message.id === messageId)?.metadata
            : undefined,
    );

    const entry = useMemo(
        () =>
            canPersist
                ? readStoredEntry(storedMetadata, kind, blockIndex as number, sourceHash)
                : null,
        [canPersist, storedMetadata, kind, blockIndex, sourceHash],
    );

    const revisions = useMemo(() => readRevisions(entry), [entry]);
    const currentIndex = readCurrentIndex(entry, revisions.length);
    const chat = useMemo(
        () => (Array.isArray(entry?.chat) ? entry.chat : []),
        [entry],
    );

    const resolved = revisions.length > 0 ? revisions[currentIndex]?.source : '';
    const effectiveSource = resolved || source;

    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [conflict, setConflict] = useState<SavedBlockConflict | null>(null);
    const saved = useMemo(() => readSavedBlock(entry), [entry]);
    // A saved item is guarded by its version. The number of versions here is not the item's own.
    const guard = saved
        ? { expectedVersion: saved.version, onConflict: setConflict }
        : { expectedRevisionCount: revisions.length || undefined, onConflict: setConflict };

    const saveBlockRevision = useChatStore((state) => state.saveBlockRevision);
    const restoreBlockRevision = useChatStore((state) => state.restoreBlockRevision);
    const askBlockRevision = useChatStore((state) => state.askBlockRevision);

    /**
     * Run one operation, holding the busy flag and surfacing whatever went wrong.
     *
     * The conversation is captured when the call is made rather than read inside it: a reader
     * can switch threads while a model edit is in flight, and the edit belongs to the
     * conversation it was started in.
     *
     * Its *kind* is captured at the same moment and for the same reason. A shared conversation
     * is written through a different endpoint, and deciding which one later would consult a
     * rail row that may no longer describe the conversation this edit belongs to. Matches how
     * `blockVisualStyle.ts` carries the kind alongside the id.
     */
    const run = useCallback(
        async (
            operation: (
                conversationId: string,
                conversationKind: ConversationKind | null,
            ) => Promise<string | null>,
        ) => {
            if (!canPersist) {
                return false;
            }
            const { activeConversationId, activeConversationKind } = useChatStore.getState();
            const conversationId = activeConversationId ?? '';
            if (!conversationId) {
                return false;
            }

            setBusy(true);
            setError(null);
            try {
                const failure = await operation(conversationId, activeConversationKind);
                if (failure) {
                    setError(failure);
                    return false;
                }
                setConflict(null);
                return true;
            } finally {
                setBusy(false);
            }
        },
        [canPersist],
    );

    const save = useCallback(
        (next: string, origin: 'manual' | 'control' = 'manual', note = '', overVersion?: number) => {
            const problem = describeSourceProblem(next, kind);
            if (problem) {
                setError(problem);
                return Promise.resolve(false);
            }
            return run((conversationId, conversationKind) =>
                saveBlockRevision({
                    messageId: messageId as string,
                    conversationId,
                    conversationKind,
                    blockKind: kind,
                    blockIndex: blockIndex as number,
                    sourceHash,
                    source: next,
                    originalSource: source,
                    origin,
                    note,
                    ...guard,
                    ...(overVersion === undefined ? {} : { expectedVersion: overVersion }),
                }),
            );
        },
        // eslint-disable-next-line react-hooks/exhaustive-deps -- `guard` is rebuilt from these.
        [blockIndex, kind, messageId, revisions.length, saved?.version, run, saveBlockRevision, source, sourceHash],
    );

    const restore = useCallback(
        (revisionId: string) =>
            run((conversationId, conversationKind) =>
                restoreBlockRevision({
                    messageId: messageId as string,
                    conversationId,
                    conversationKind,
                    blockKind: kind,
                    blockIndex: blockIndex as number,
                    sourceHash,
                    revisionId,
                    ...guard,
                }),
            ),
        // eslint-disable-next-line react-hooks/exhaustive-deps -- `guard` is rebuilt from these.
        [blockIndex, kind, messageId, restoreBlockRevision, revisions.length, saved?.version, run, sourceHash],
    );

    const ask = useCallback(
        async (request: AssistSendRequest): Promise<AssistSendResult> => {
            const noun = kind === 'simplechart' ? 'chart' : 'diagram';
            const instruction = request.text.trim();
            if (!instruction) {
                return { ok: false, error: 'Describe the change you want.' };
            }
            if (instruction.length > MAX_INSTRUCTION_LENGTH) {
                return {
                    ok: false,
                    error: `Shorten the request to ${MAX_INSTRUCTION_LENGTH} characters or fewer.`,
                };
            }
            const { activeConversationId, activeConversationKind } = useChatStore.getState();
            if (!canPersist || !activeConversationId) {
                return { ok: false, error: `This ${noun} cannot be edited until the reply has finished.` };
            }

            setBusy(true);
            setError(null);
            try {
                const outcome = await askBlockRevision({
                    messageId: messageId as string,
                    conversationId: activeConversationId,
                    conversationKind: activeConversationKind,
                    blockKind: kind,
                    blockIndex: blockIndex as number,
                    sourceHash,
                    instruction,
                    originalSource: source,
                    ...guard,
                    submissionId: request.submissionId,
                    signal: request.signal,
                    earlierSubmissionIds: request.earlierSubmissionIds,
                });
                if (outcome.aborted) {
                    return { ok: false, error: '', aborted: true };
                }
                if (outcome.earlierApplied) {
                    return { ok: false, error: '', earlierApplied: true };
                }
                return outcome.error ? { ok: false, error: outcome.error } : { ok: true };
            } finally {
                setBusy(false);
            }
        },
        // eslint-disable-next-line react-hooks/exhaustive-deps -- `guard` is rebuilt from these.
        [askBlockRevision, blockIndex, canPersist, kind, messageId, revisions.length, saved?.version, source, sourceHash],
    );

    const readItem = useCallback((documentId: string) => {
        const { activeConversationId: openId, activeConversationKind } = useChatStore.getState();
        if (!messageId || typeof blockIndex !== 'number' || !openId) {
            return;
        }
        fetchSavedBlock({
            documentId, conversationId: openId, shared: activeConversationKind === 'collaborative',
            block: { message_id: messageId, block_kind: kind, block_index: blockIndex, source_hash: sourceHash },
        }).then((item) => {
            const found = item.block_revisions?.[kind]?.['0'];
            const stored = (useChatStore.getState().messages.find((message) => message.id === messageId)?.metadata as
                { block_revisions?: MessageBlockRevisions } | undefined)?.block_revisions;
            if (found) {
                // Filed under this block's own fingerprint: the item may have started as another block.
                useChatStore.getState().mergeBlockRevisions(messageId, {
                    ...stored, [kind]: { ...stored?.[kind], [String(blockIndex)]: { ...found, source_hash: sourceHash } },
                });
            }
        }).catch(() => setError('The earlier versions could not be loaded. Close and reopen the editor to try again.'));
    }, [blockIndex, kind, messageId, sourceHash]);
    const loadHistory = useCallback(() => {
        if (saved?.live && !saved.complete) readItem(saved.documentId);
    }, [readItem, saved]);

    const activeConversationId = useChatStore((state) => state.activeConversationId);
    const conversationId = canPersist ? activeConversationId : null;
    const threadKey = conversationId
        ? blockThreadKey(conversationId, kind, messageId as string, blockIndex as number)
        : null;

    return {
        source: effectiveSource,
        revisions,
        currentIndex,
        chat,
        isEdited: saved ? saved.version > 1 : revisions.length > 0 && currentIndex > 0,
        hasHistory: revisions.length > 1,
        canPersist,
        busy,
        // A conflict has its own message, with the choices that go with it.
        error: conflict ? null : error,
        clearError: useCallback(() => setError(null), []),
        save,
        restore,
        ask,
        threadKey,
        conversationId,
        saved,
        conflict,
        saveOver: (next) => (conflict ? save(next, 'manual', '', conflict.version) : Promise.resolve(false)),
        useTheirs: () => {
            if (conflict && messageId) {
                useChatStore.getState().mergeBlockRevisions(messageId, conflict.revisions);
            }
            setConflict(null);
            setError(null);
        },
        loadHistory,
        adopt: readItem,
        noun: kind === 'simplechart' ? 'chart' : 'diagram',
    };
}
