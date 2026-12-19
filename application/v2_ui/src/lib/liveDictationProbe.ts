// liveDictationProbe.ts
// The admin "Test live dictation" check, shared by the V2 admin pane and the classic admin page.
//
// Live dictation streams over a WebSocket to SimpleChat, so it works only where App Service has
// web sockets on and any gateway in front of SimpleChat passes them. This opens a WebSocket from
// the admin's own browser along that same path, to a probe route that answers one ping and
// closes, with no Speech session and no audio. App Service settings are not read through Azure
// Resource Manager: that needs management permissions, and it would miss a gateway.

import { CREDENTIALS_MODE, apiUrl } from './apiClient';
import { liveDictationSocketUrl } from './dictationEngines';

export type LiveDictationProbeOutcome = 'connected' | 'blocked' | 'not_configured' | 'error';

export interface LiveDictationProbeResult {
    outcome: LiveDictationProbeOutcome;
    /** Plain-language summary for the admin. */
    message: string;
    /** For `not_configured`: `speech_input_off` or `endpoint_missing`. */
    reason?: string;
}

export const PROBE_TIMEOUT_MS = 8000;

export const PROBE_MESSAGES: Record<LiveDictationProbeOutcome, string> = {
    connected: 'Connected: live dictation is available.',
    blocked: 'Blocked: the WebSocket was refused or never opened, so voice input will record and upload instead.',
    not_configured: 'Not configured: turn on voice input and set the Speech endpoint, then save.',
    error: 'The test could not run. Reload the page and try again.',
};

/** Steps shown when the probe is blocked. */
export const PROBE_BLOCKED_STEPS: string[] = [
    'In the Azure portal, open the App Service, go to Configuration > General settings, set Web sockets to On, and save. App Service restarts the app.',
    'If SimpleChat is behind Application Gateway, Front Door or API Management, allow WebSockets there too. API Management needs a WebSocket API; Application Gateway supports WebSockets by default.',
];

const NOT_CONFIGURED_MESSAGES: Record<string, string> = {
    speech_input_off: 'Not configured: voice input (speech-to-text) is off. Turn it on and save.',
    endpoint_missing: 'Not configured: there is no Speech endpoint. Set it and save.',
    transcription_model_selected: 'Not used: dictation is transcribed by the model chosen under Dictation transcription model, so voice input records and uploads. Clear that choice to use live dictation.',
};

export interface ProbeOptions {
    fetcher?: typeof fetch;
    createSocket?: (url: string) => WebSocket;
    pageUrl?: string;
    timeoutMs?: number;
}

/** The last result in this page session, so the pane can show it again; never stored. */
let lastResult: LiveDictationProbeResult | null = null;

export function lastLiveDictationProbe(): LiveDictationProbeResult | null {
    return lastResult;
}

function result(outcome: LiveDictationProbeOutcome, reason?: string): LiveDictationProbeResult {
    const message = outcome === 'not_configured' && reason && NOT_CONFIGURED_MESSAGES[reason]
        ? NOT_CONFIGURED_MESSAGES[reason]
        : PROBE_MESSAGES[outcome];
    return reason ? { outcome, message, reason } : { outcome, message };
}

function openProbeSocket(url: string, createSocket: (url: string) => WebSocket, timeoutMs: number): Promise<boolean> {
    return new Promise((resolve) => {
        let settled = false;
        let socket: WebSocket;
        const finish = (connected: boolean) => {
            if (settled) {
                return;
            }
            settled = true;
            window.clearTimeout(timer);
            socket.onopen = null;
            socket.onmessage = null;
            socket.onerror = null;
            socket.onclose = null;
            try {
                socket.close(1000);
            } catch {
                // Already closed.
            }
            resolve(connected);
        };
        const timer = window.setTimeout(() => finish(false), timeoutMs);
        try {
            socket = createSocket(url);
        } catch {
            window.clearTimeout(timer);
            resolve(false);
            return;
        }
        socket.onmessage = (message) => {
            let type: unknown;
            try {
                type = (JSON.parse(String(message.data)) as { type?: unknown }).type;
            } catch {
                return;
            }
            if (type === 'ready') {
                socket.send(JSON.stringify({ type: 'ping' }));
            } else if (type === 'pong') {
                finish(true);
            }
        };
        socket.onerror = () => finish(false);
        socket.onclose = () => finish(false);
    });
}

/** Run the connection test: are the settings in place, and does a WebSocket get through? */
export async function probeLiveDictation(options: ProbeOptions = {}): Promise<LiveDictationProbeResult> {
    const fetcher = options.fetcher ?? fetch;
    let outcome: LiveDictationProbeResult;
    try {
        const response = await fetcher(apiUrl('/api/admin/speech/live-check'), {
            method: 'GET',
            credentials: CREDENTIALS_MODE,
            cache: 'no-store',
            headers: { Accept: 'application/json' },
        });
        if (!response.ok) {
            outcome = result('error');
        } else {
            const check = (await response.json()) as { configured?: boolean; reason?: string | null };
            if (!check.configured) {
                outcome = result('not_configured', check.reason || undefined);
            } else {
                const connected = await openProbeSocket(
                    liveDictationSocketUrl(options.pageUrl ?? window.location.href, '/api/admin/speech/live-probe'),
                    options.createSocket ?? ((url: string) => new WebSocket(url)),
                    options.timeoutMs ?? PROBE_TIMEOUT_MS,
                );
                outcome = result(connected ? 'connected' : 'blocked');
            }
        }
    } catch {
        outcome = result('error');
    }
    lastResult = outcome;
    return outcome;
}
