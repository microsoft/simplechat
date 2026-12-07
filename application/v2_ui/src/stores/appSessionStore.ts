// appSessionStore.ts
// Runtime sign-in state stays separate from bootstrap so expiry never discards an open draft.

import { create } from 'zustand';

export const SESSION_REQUIRED_MESSAGE = 'Your SimpleChat session needs to be renewed. Sign in again to continue.';

/**
 * Which sign-in ended.
 *
 * `platform` is the hosting platform's own sign-in layer in front of the app (App Service
 * authentication): it turned a request away and would not renew itself. `app` is SimpleChat's
 * own session. They are renewed in different places, so the banner offers the one that applies.
 */
export type SessionEndCause = 'platform' | 'app';

interface AppSessionState {
    status: 'ready' | 'required' | 'changed';
    /** Set while `status` is `required`. */
    cause: SessionEndCause | null;
    viewerId: string;
    revision: number;
    requireSignIn(revision: number, cause: SessionEndCause): void;
    confirmUser(viewerId: string, revision: number): boolean;
}

export const useAppSessionStore = create<AppSessionState>((set, get) => ({
    status: 'ready',
    cause: null,
    viewerId: '',
    revision: 0,
    requireSignIn: (revision, cause) => {
        const current = get();
        if (current.revision !== revision || current.status === 'changed') return;
        set({ status: 'required', cause, revision: revision + 1 });
    },
    confirmUser: (viewerId, revision) => {
        const current = get();
        if (!viewerId || current.revision !== revision || current.status === 'changed') return false;
        if (current.viewerId && current.viewerId !== viewerId) {
            set({ status: 'changed', cause: null, revision: revision + 1 });
            return false;
        }
        if (current.status !== 'ready' || current.viewerId !== viewerId) {
            set({ status: 'ready', cause: null, viewerId, revision: revision + 1 });
        }
        return true;
    },
}));

/**
 * Resolves once the session can be used for reads again: at once unless it needs renewing.
 *
 * The one gate every read the page makes passes through (`apiClient`). While the session needs
 * renewing, every read would be turned away, so the pollers wait here instead of failing in a
 * loop: in test run 18 nine tabs sent 319 polls in one minute after the platform's sign-in
 * ended, and every one failed. A renewed session (`ready`) or a different account (`changed`,
 * which the page reports on its own) opens the gate. Rejects with an `AbortError` when the
 * caller stops waiting, so a poll its owner abandoned is never sent later.
 */
export function whenAppSessionUsable(signal?: AbortSignal): Promise<void> {
    if (useAppSessionStore.getState().status !== 'required') return Promise.resolve();
    if (signal?.aborted) return Promise.reject(abortError());
    return new Promise((resolve, reject) => {
        const stop = () => {
            unsubscribe();
            signal?.removeEventListener('abort', abort);
        };
        const abort = () => {
            stop();
            reject(abortError());
        };
        const unsubscribe = useAppSessionStore.subscribe((state) => {
            if (state.status === 'required') return;
            stop();
            resolve();
        });
        signal?.addEventListener('abort', abort, { once: true });
    });
}

function abortError(): Error {
    return new DOMException('The request was stopped while the session needed renewing.', 'AbortError');
}
