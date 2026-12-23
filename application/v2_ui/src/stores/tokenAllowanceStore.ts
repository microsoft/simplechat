// tokenAllowanceStore.ts
// Which model connections last refused a request because their token quota is used up.
//
// In memory only: a reload forgets it, and the next refused request says it again. An entry is
// removed by the next successful reply on the same connection or once its reset time has passed.

import { useEffect, useState } from 'react';
import { create } from 'zustand';
import {
    activeTokenQuota, AGENT_CONNECTION, readTokenQuota, type TokenQuotaState,
} from '../lib/tokenAllowance';
import { useContextUsageStore } from './contextUsageStore';

interface TokenAllowanceState {
    byConnection: Record<string, TokenQuotaState>;
    /** Keep a used-up quota that an error or a run's final event reports. Other events change nothing. */
    noteFailure: (connection: string, event: unknown, message: string) => void;
    noteSuccess: (connection: string) => void;
}

export const useTokenAllowanceStore = create<TokenAllowanceState>((set) => ({
    byConnection: {},
    noteFailure: (connection, event, message) => {
        const quota = readTokenQuota(event, message, Date.now());
        if (quota) {
            set((state) => ({ byConnection: { ...state.byConnection, [connection]: quota } }));
        }
    },
    noteSuccess: (connection) => set((state) => {
        if (!state.byConnection[connection]) {
            return state;
        }
        const { [connection]: _cleared, ...byConnection } = state.byConnection;
        return { byConnection };
    }),
}));

/** The connection the next message uses, as far as the composer knows. */
export function currentConnection(): string {
    return useContextUsageStore.getState().selectedModel?.connection ?? AGENT_CONNECTION;
}

// The longest delay a browser timer takes; a later reset is checked again when it runs out.
const MAX_TIMER_MS = 2 ** 31 - 1;

/** The used-up quota of the connection now selected, or null. Ends by itself at the reset time. */
export function useTokenQuota(): TokenQuotaState | null {
    const connection = useContextUsageStore((state) => state.selectedModel?.connection ?? AGENT_CONNECTION);
    const saved = useTokenAllowanceStore((state) => state.byConnection[connection]);
    const [now, setNow] = useState(() => Date.now());
    const resetsAt = saved?.resetsAt ?? null;
    useEffect(() => {
        if (resetsAt === null) {
            return undefined;
        }
        const timer = window.setTimeout(
            () => setNow(Date.now()), Math.min(MAX_TIMER_MS, Math.max(0, resetsAt - Date.now()) + 50),
        );
        return () => window.clearTimeout(timer);
    }, [resetsAt, now]);
    return activeTokenQuota(saved, now);
}
