// attachedBlockStore.ts
// The charts, diagrams and images from Documents that the open conversation shows.
//
// They belong to the conversation, not to a reply, so they are read beside its messages: when it
// opens, when a turn adds one, and after one of them changes.

import { create } from 'zustand';
import { fetchAttachedBlocks, type AttachedBlock } from '../lib/savedBlocks';

interface AttachedBlockState {
    conversationId: string | null;
    items: AttachedBlock[];
    load: (conversationId: string, shared: boolean) => Promise<void>;
}

let reads = 0;

export const useAttachedBlockStore = create<AttachedBlockState>((set, get) => ({
    conversationId: null,
    items: [],
    load: async (conversationId, shared) => {
        const read = ++reads;
        if (get().conversationId !== conversationId) {
            set({ conversationId, items: [] });
        }
        try {
            const answer = await fetchAttachedBlocks(conversationId, shared);
            if (read === reads) {
                set({ items: Array.isArray(answer?.items) ? answer.items : [] });
            }
        } catch {
            // The conversation reads without them. Opening it again asks again.
        }
    },
}));
