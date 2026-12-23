// workspaceSaveStore.ts
// How far each generated file got on its way into a workspace, as the server last said.
//
// Cards ask for their own file as they mount. The requests of one render are sent together, one
// per conversation, because a long thread can hold dozens of files. The server holds the record;
// this only keeps the last answer and which saves are in flight.

import { create } from 'zustand';
import { fetchWorkspaceSaves } from '../lib/endpoints';
import {
    AUTOMATIC_SAVE_CHECKS_MS,
    type WorkspaceSave,
    type WorkspaceSaveDestination,
} from '../lib/workspaceSaves';

const FILES_PER_REQUEST = 100;

interface ConversationSaves {
    destination: WorkspaceSaveDestination | null;
    personalAvailable: boolean;
}

interface WorkspaceSaveStoreState {
    conversations: Record<string, ConversationSaves>;
    /** Keyed by `saveKey`. */
    files: Record<string, WorkspaceSave>;
    busy: Record<string, boolean>;
    /** Ask the server about one file. Requests made together are sent together. */
    request: (conversationId: string, messageId: string) => void;
    setFile: (key: string, save: WorkspaceSave) => void;
    setBusy: (key: string, busy: boolean) => void;
}

export function saveKey(conversationId: string, messageId: string): string {
    return `${conversationId}:${messageId}`;
}

let waiting: Record<string, Set<string>> = {};
let scheduled = false;
const checksDone: Record<string, number> = {};

export const useWorkspaceSaveStore = create<WorkspaceSaveStoreState>((set, get) => {
    const read = async (conversationId: string, messageIds: string[]) => {
        try {
            const answer = await fetchWorkspaceSaves(conversationId, messageIds);
            set((state) => ({
                conversations: {
                    ...state.conversations,
                    [conversationId]: {
                        destination: answer.destination ?? null,
                        personalAvailable: answer.personal_available === true,
                    },
                },
                files: {
                    ...state.files,
                    ...Object.fromEntries(Object.entries(answer.files ?? {})
                        .map(([messageId, save]) => [saveKey(conversationId, messageId), save])),
                },
            }));
            if (answer.mode !== 'always') {
                return;
            }
            // An automatic save runs after the file is ready, so it can land a little later than the card.
            const due = messageIds.filter((messageId) => answer.files?.[messageId]?.state === 'not_saved');
            for (const messageId of due) {
                const key = saveKey(conversationId, messageId);
                const wait = AUTOMATIC_SAVE_CHECKS_MS[checksDone[key] ?? 0];
                if (wait !== undefined) {
                    checksDone[key] = (checksDone[key] ?? 0) + 1;
                    setTimeout(() => get().request(conversationId, messageId), wait);
                }
            }
        } catch {
            // Without an answer no control is drawn. The next time the thread is opened asks again.
        }
    };

    const flush = () => {
        const batch = waiting;
        waiting = {};
        scheduled = false;
        for (const [conversationId, ids] of Object.entries(batch)) {
            const all = [...ids];
            for (let start = 0; start < all.length; start += FILES_PER_REQUEST) {
                void read(conversationId, all.slice(start, start + FILES_PER_REQUEST));
            }
        }
    };

    return {
        conversations: {},
        files: {},
        busy: {},
        request: (conversationId, messageId) => {
            (waiting[conversationId] ??= new Set()).add(messageId);
            if (!scheduled) {
                scheduled = true;
                setTimeout(flush, 0);
            }
        },
        setFile: (key, save) => set((state) => ({ files: { ...state.files, [key]: save } })),
        setBusy: (key, busy) => set((state) => ({ busy: { ...state.busy, [key]: busy } })),
    };
});
