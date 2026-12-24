// blockSaveStore.ts
// How far each chart, diagram and generated image got on its way into a workspace, as the server last said.
//
// The counterpart of `workspaceSaveStore.ts` for items that are part of a reply instead of a file.
// Blocks ask as they mount, and the requests of one render are sent together.

import { create } from 'zustand';
import { fetchBlockSaves, type BlockTarget } from '../lib/savedBlocks';
import { AUTOMATIC_SAVE_CHECKS_MS, type WorkspaceSave, type WorkspaceSaveDestination } from '../lib/workspaceSaves';

const BLOCKS_PER_REQUEST = 50;

export interface BlockConversationSaves {
    destination: WorkspaceSaveDestination | null;
    personalAvailable: boolean;
}

interface BlockSaveStoreState {
    conversations: Record<string, BlockConversationSaves>;
    /** Keyed by `blockSaveKey`. */
    blocks: Record<string, WorkspaceSave>;
    busy: Record<string, boolean>;
    request: (conversationId: string, shared: boolean, target: BlockTarget) => void;
    setBlock: (key: string, save: WorkspaceSave) => void;
    setBusy: (key: string, busy: boolean) => void;
}

export function blockSaveKey(
    conversationId: string, target: Pick<BlockTarget, 'message_id' | 'block_kind' | 'block_index'>,
): string {
    return `${conversationId}:${target.message_id}:${target.block_kind}:${target.block_index}`;
}

let waiting: Record<string, { shared: boolean; targets: Map<string, BlockTarget> }> = {};
let scheduled = false;
const checksDone: Record<string, number> = {};

export const useBlockSaveStore = create<BlockSaveStoreState>((set, get) => {
    const read = async (conversationId: string, shared: boolean, targets: BlockTarget[]) => {
        try {
            const answer = await fetchBlockSaves(conversationId, shared, targets);
            const found = Object.fromEntries(
                (answer.blocks ?? []).map((save) => [blockSaveKey(conversationId, save), save]),
            );
            set((state) => ({
                conversations: {
                    ...state.conversations,
                    [conversationId]: {
                        destination: answer.destination ?? null,
                        personalAvailable: answer.personal_available === true,
                    },
                },
                blocks: { ...state.blocks, ...found },
            }));
            if (answer.mode !== 'always') {
                return;
            }
            // An automatic save runs after the reply is stored, so it can land a little later than the reply.
            for (const target of targets) {
                const key = blockSaveKey(conversationId, target);
                const wait = AUTOMATIC_SAVE_CHECKS_MS[checksDone[key] ?? 0];
                if (found[key]?.state === 'not_saved' && wait !== undefined) {
                    checksDone[key] = (checksDone[key] ?? 0) + 1;
                    setTimeout(() => get().request(conversationId, shared, target), wait);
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
        for (const [conversationId, { shared, targets }] of Object.entries(batch)) {
            const all = [...targets.values()];
            for (let start = 0; start < all.length; start += BLOCKS_PER_REQUEST) {
                void read(conversationId, shared, all.slice(start, start + BLOCKS_PER_REQUEST));
            }
        }
    };

    return {
        conversations: {},
        blocks: {},
        busy: {},
        request: (conversationId, shared, target) => {
            const entry = (waiting[conversationId] ??= { shared, targets: new Map() });
            entry.targets.set(blockSaveKey(conversationId, target), target);
            if (!scheduled) {
                scheduled = true;
                setTimeout(flush, 0);
            }
        },
        setBlock: (key, save) => set((state) => ({ blocks: { ...state.blocks, [key]: save } })),
        setBusy: (key, busy) => set((state) => ({ busy: { ...state.busy, [key]: busy } })),
    };
});
