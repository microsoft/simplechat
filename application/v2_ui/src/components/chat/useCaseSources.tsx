// useCaseSources.tsx
// Holds a message back until its writer has said whether a case team may read what it combines.
//
// Send asks `waits` first. It is true while the question is open or earlier answers are being read, and
// `onReady` then sends the same message again once there is an answer.

import { useEffect, useRef, useState, type ReactNode } from 'react';
import { flushSync } from 'react-dom';
import {
    caseCombinationKey, caseSourcesStatus, fetchCaseSourcesAnswers, saveCaseSourcesAnswer,
    type CaseCombination, type CaseSourcesAnswer,
} from '../../lib/caseSources';
import { CaseSourcesDialog } from './CaseSourcesDialog';

interface Held<Message> { combination: CaseCombination; message: Message; asking: boolean }

export function useCaseSources<Message>({ conversationId, ownerKey, isCurrent, combination, createConversation, onReady }: {
    /** Null for a new chat, which has no answers yet. */
    conversationId: string | null;
    /** The chat being written in. Leaving it drops the question. */
    ownerKey: string;
    isCurrent: () => boolean;
    /** What the message being written combines, for the line above the message box. */
    combination: CaseCombination | null;
    /** An answer belongs to a conversation, so a new chat's is created before its first message. */
    createConversation: (message: Message) => Promise<string>;
    onReady: (message: Message) => void;
}): {
    status: 'agreed' | 'refused' | 'ask' | 'unknown' | null;
    waits: (combination: CaseCombination | null, message: Message) => boolean;
    dialog: ReactNode;
} {
    const [known, setKnown] = useState<{ conversationId: string; answers: CaseSourcesAnswer[] } | null>(null);
    const [held, setHeld] = useState<Held<Message> | null>(null);
    // The question just answered. It isn't asked twice when the stored answer covers less than was shown.
    const settled = useRef<string | null>(null);
    const send = useRef(onReady);
    send.current = onReady;
    const answers = !conversationId ? [] : known?.conversationId === conversationId ? known.answers : null;

    const unread = Boolean(combination) && answers === null;
    useEffect(() => {
        if (!unread || !conversationId) return undefined;
        const request = new AbortController();
        fetchCaseSourcesAnswers(conversationId, request.signal)
            .then((read) => { if (!request.signal.aborted) setKnown({ conversationId, answers: read }); })
            // Send reads them again, and asks when that fails too.
            .catch(() => undefined);
        return () => request.abort();
    }, [unread, conversationId]);

    useEffect(() => {
        setHeld(null);
        settled.current = null;
    }, [ownerKey]);

    /** Send the held message. Only called after a request, never while rendering. */
    const release = (next: Held<Message>) => {
        settled.current = caseCombinationKey(next.combination);
        // Rendered first, so the send reads the answer and, for a new chat, its conversation.
        flushSync(() => setHeld(null));
        // As one update, the way a click sends. Otherwise the composer empties its text in a later render
        // than its sources, and what runs in between writes the old text back.
        flushSync(() => send.current(next.message));
        settled.current = null;
    };

    const readFirst = async (next: Held<Message>, id: string) => {
        let read: CaseSourcesAnswer[] = [];
        try {
            read = await fetchCaseSourcesAnswers(id);
            if (!isCurrent()) return;
            setKnown({ conversationId: id, answers: read });
        } catch {
            if (!isCurrent()) return;
        }
        if (caseSourcesStatus(next.combination, read) === 'ask') setHeld({ ...next, asking: true });
        else release(next);
    };

    const waits = (next: CaseCombination | null, message: Message) => {
        if (held) return true;
        if (!next || settled.current === caseCombinationKey(next)) return false;
        if (answers && caseSourcesStatus(next, answers) !== 'ask') return false;
        const waiting = { combination: next, message, asking: answers !== null };
        setHeld(waiting);
        if (answers === null && conversationId) void readFirst(waiting, conversationId);
        return true;
    };

    const answer = async (agreed: boolean): Promise<string | null> => {
        if (!held) return null;
        let id = conversationId;
        try {
            id ??= await createConversation(held.message);
            const stored = await saveCaseSourcesAnswer(id, held.combination, agreed);
            if (!isCurrent()) return null;
            setKnown({ conversationId: id, answers: stored });
        } catch (error) {
            if (!isCurrent()) return null;
            // Without a stored answer nothing opens, so a refusal doesn't have to wait for one.
            if (agreed || !id) return error instanceof Error ? error.message : 'Your answer couldn\u2019t be saved. Try again.';
        }
        release(held);
        return null;
    };

    return {
        status: !combination ? null : answers ? caseSourcesStatus(combination, answers) : 'unknown',
        waits,
        dialog: held?.asking
            ? <CaseSourcesDialog combination={held.combination} onAnswer={answer} onClose={() => setHeld(null)} /> : null,
    };
}
