// unsentMessageStore.ts
// First messages that never reached the server, kept in this tab until sent again or dismissed.

import { create } from 'zustand';
import type { UnsentMessage } from '../lib/firstSend';

export interface UnsentEntry {
    id: string;
    accountId: string;
    text: string;
    error: string;
    again: UnsentMessage['again'];
    sending: boolean;
}

interface UnsentMessageState {
    entries: UnsentEntry[];
    add: (accountId: string, text: string, message: UnsentMessage) => void;
    dismiss: (id: string) => void;
    sendAgain: (id: string) => Promise<void>;
}

let sequence = 0;

export const useUnsentMessageStore = create<UnsentMessageState>((set, get) => ({
    entries: [],
    add: (accountId, text, message) => set((state) => ({
        entries: [...state.entries, {
            id: `unsent-${++sequence}`, accountId, text,
            error: message.error, again: message.again, sending: false,
        }],
    })),
    dismiss: (id) => set((state) => ({ entries: state.entries.filter((entry) => entry.id !== id) })),
    sendAgain: async (id) => {
        const entry = get().entries.find((item) => item.id === id);
        // Two quick clicks must not send the message twice.
        if (!entry || entry.sending) return;
        const change = (values: Partial<UnsentEntry>) => set((state) => ({
            entries: state.entries.map((item) => item.id === id ? { ...item, ...values } : item),
        }));
        change({ sending: true });
        try {
            const result = await entry.again();
            if (result) change({ sending: false, error: result.error, again: result.again });
            else get().dismiss(id);
        } catch (error) {
            change({
                sending: false,
                error: error instanceof Error ? error.message : 'This message could not be sent.',
            });
        }
    },
}));
