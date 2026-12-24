// readOnlyMessage.ts
// Whether message content is being shown to someone who may only read it.
//
// Set around a conversation opened through approved access. Inside it, charts and diagrams offer
// no editing or download, image proposals can't be approved, citations don't open, and images and
// clips are named instead of loaded.

import { createContext, useContext } from 'react';

const ReadOnlyMessage = createContext(false);

export const ReadOnlyMessageProvider = ReadOnlyMessage.Provider;

export function useReadOnlyMessage(): boolean {
    return useContext(ReadOnlyMessage);
}
