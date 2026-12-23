// inlineMapStore.ts
// Which maps in answers have changed since their message was loaded, here or by another participant.
//
// The message keeps the map it arrived with. A card whose map has changed reads it again from its artifact,
// and the server answers with the version that is kept.

import { create } from 'zustand';

interface InlineMapState {
    /** How many changes this page has seen, by the map's artifact. */
    changes: Record<string, number>;
    noteChange: (artifactId: string) => void;
}

export const useInlineMapStore = create<InlineMapState>((set) => ({
    changes: {},
    noteChange: (artifactId) => set((state) => ({
        changes: { ...state.changes, [artifactId]: (state.changes[artifactId] ?? 0) + 1 },
    })),
}));
