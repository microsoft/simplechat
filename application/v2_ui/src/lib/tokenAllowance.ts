// tokenAllowance.ts
// The token quota a gateway in front of a model connection enforces, as far as the app knows it.
//
// The only fact the server has is that a request was refused because the quota is used up, and
// sometimes when it resets. Nothing here estimates how much is left. The state is kept per
// connection, because the quota belongs to the connection and not to the conversation, and it is
// never added to the context ring's percentage, which measures something else.

/** The server's typed code for a used-up token quota. */
export const TOKEN_QUOTA_CODE = 'provider_quota_exceeded';

/** An agent runs on its own connection, which the composer does not know. */
export const AGENT_CONNECTION = 'agent';

export interface TokenQuotaState {
    /** The administrator's rate limit message, in Markdown. */
    message: string;
    /** When the quota resets, in milliseconds since the epoch, when the gateway said. */
    resetsAt: number | null;
}

function record(value: unknown): Record<string, unknown> {
    return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

/**
 * The used-up quota an error event or an orchestrated run's final event reports, or null.
 * Decided by the server's typed fields, never by the message.
 */
export function readTokenQuota(event: unknown, message: string, now: number): TokenQuotaState | null {
    const data = record(event);
    const quota = data.token_quota;
    const reported = Boolean(quota && typeof quota === 'object') || data.code === TOKEN_QUOTA_CODE;
    if (!reported) {
        return null;
    }
    const seconds = record(quota).retry_after_seconds;
    return {
        message,
        resetsAt: typeof seconds === 'number' && Number.isFinite(seconds) && seconds > 0
            ? now + seconds * 1000 : null,
    };
}

/** The state still in force at `now`: a quota whose reset time has passed is no longer used up. */
export function activeTokenQuota(state: TokenQuotaState | null | undefined, now: number): TokenQuotaState | null {
    return state && (state.resetsAt === null || state.resetsAt > now) ? state : null;
}

/** "Try again after 17 Dec 2026, 14:05", in the reader's own locale, or what to do without a time. */
export function describeQuotaReset(state: TokenQuotaState, locale?: string): string {
    if (state.resetsAt === null) {
        return 'The gateway did not say when the quota resets.';
    }
    const when = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' }).format(state.resetsAt);
    return `Try again after ${when}.`;
}
