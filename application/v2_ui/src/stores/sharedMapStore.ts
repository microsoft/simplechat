// sharedMapStore.ts
// The shared maps linked to the conversation on screen, and the live map panel's state.
//
// The header's map button, the change cards under replies and the panel itself all read this
// store. A change card opens the panel at the version its change made; the header button opens
// the conversation's most recently changed map, following it live.

import { create } from 'zustand';
import { api } from '../lib/apiClient';
import {
    conversationSharedMapsPath,
    readSharedMapList,
    type SharedMapChange,
    type SharedMapList,
} from '../lib/sharedMaps';

const EMPTY_LIST: SharedMapList = { enabled: false, canWrite: false, items: [] };

interface SharedMapPanelState {
    open: boolean;
    mapId: string | null;
    /** The version shown, or null to follow the map live. */
    asOfVersion: number | null;
    fullScreen: boolean;
}

const CLOSED_PANEL: SharedMapPanelState = { open: false, mapId: null, asOfVersion: null, fullScreen: false };

interface SharedMapState {
    conversationId: string | null;
    list: SharedMapList;
    panel: SharedMapPanelState;
    /** Read the maps linked to a conversation. Switching conversations closes the panel. */
    loadMaps: (conversationId: string | null) => Promise<void>;
    /** A change card is on screen: reload the list when it names a map the list doesn't have yet. */
    noteChange: (change: SharedMapChange) => void;
    openMap: (mapId: string, asOfVersion?: number | null) => void;
    showVersion: (asOfVersion: number | null) => void;
    setFullScreen: (fullScreen: boolean) => void;
    closePanel: () => void;
    /** A live change arrived: keep the header's list current without reading it again. */
    noteVersion: (mapId: string, version: number) => void;
}

let loadSequence = 0;

export const useSharedMapStore = create<SharedMapState>((set, get) => ({
    conversationId: null,
    list: EMPTY_LIST,
    panel: CLOSED_PANEL,

    loadMaps: async (conversationId) => {
        const sequence = ++loadSequence;
        if (get().conversationId !== conversationId) {
            set({ conversationId, list: EMPTY_LIST, panel: CLOSED_PANEL });
        }
        if (!conversationId) {
            return;
        }
        try {
            const list = readSharedMapList(await api.get<unknown>(conversationSharedMapsPath(conversationId)));
            if (sequence === loadSequence && get().conversationId === conversationId) {
                set({ list });
            }
        } catch {
            // A conversation without access, or a map server that is down, shows no map button.
            if (sequence === loadSequence && get().conversationId === conversationId) {
                set({ list: EMPTY_LIST });
            }
        }
    },

    noteChange: (change) => {
        const { conversationId, list } = get();
        if (!conversationId || (change.conversationId && change.conversationId !== conversationId)) {
            return;
        }
        const known = list.items.find((item) => item.mapId === change.mapId);
        if (!known || known.version < change.version) {
            void get().loadMaps(conversationId);
        }
    },

    openMap: (mapId, asOfVersion = null) =>
        set((state) => ({ panel: { ...state.panel, open: true, mapId, asOfVersion: asOfVersion || null } })),

    showVersion: (asOfVersion) => set((state) => ({ panel: { ...state.panel, asOfVersion: asOfVersion || null } })),

    setFullScreen: (fullScreen) => set((state) => ({ panel: { ...state.panel, fullScreen } })),

    closePanel: () => set({ panel: CLOSED_PANEL }),

    noteVersion: (mapId, version) =>
        set((state) => ({
            list: {
                ...state.list,
                items: state.list.items.map((item) =>
                    item.mapId === mapId && item.version < version ? { ...item, version } : item,
                ),
            },
        })),
}));
