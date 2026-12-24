// UsageBackfill.tsx
// Adds conversations that are older than the usage index to "Used in".
//
// It acts immediately and is not part of the page's Save. The cost is checked first, and the work runs on
// the server, so leaving the page changes nothing.

import { useCallback, useEffect, useState } from 'react';
import { AlertCircle, CheckCircle2, Info, Loader2 } from 'lucide-react';
import {
    USAGE_BACKFILL_POLL_MS,
    changeUsageBackfill,
    describeUsageBackfill,
    getUsageBackfill,
    usageBackfillActions,
    type UsageBackfill as State,
    type UsageBackfillAction,
} from '../../lib/documentUsageBackfill';
import { GlassButton } from '../ui/primitives';
import { ReadoutLine, ReadoutRow } from './ReadoutRow';

const messageOf = (error: unknown) => (error instanceof Error ? error.message : 'The request could not be completed.');

export function UsageBackfill({ label, help, disabled }: { label: string; help?: string; disabled?: boolean }) {
    const [state, setState] = useState<State | null>(null);
    const [busy, setBusy] = useState<UsageBackfillAction | null>(null);
    const [error, setError] = useState<string | null>(null);

    const load = useCallback(async (signal?: AbortSignal) => {
        try {
            const next = await getUsageBackfill(signal);
            if (!signal?.aborted) {
                setState(next);
                setError(null);
            }
        } catch (failure) {
            if (!signal?.aborted) {
                setError(messageOf(failure));
            }
        }
    }, []);

    useEffect(() => {
        const controller = new AbortController();
        void load(controller.signal);
        return () => controller.abort();
    }, [load]);

    const running = state?.status === 'running';
    useEffect(() => {
        if (!running) {
            return undefined;
        }
        const controller = new AbortController();
        const timer = window.setInterval(() => void load(controller.signal), USAGE_BACKFILL_POLL_MS);
        return () => {
            window.clearInterval(timer);
            controller.abort();
        };
    }, [load, running]);

    const act = async (action: UsageBackfillAction) => {
        setBusy(action);
        setError(null);
        try {
            setState(await changeUsageBackfill(action));
        } catch (failure) {
            setError(messageOf(failure));
        } finally {
            setBusy(null);
        }
    };

    const described = state && describeUsageBackfill(state);
    return (
        <ReadoutRow label={label} help={help}>
            <div className="space-y-2">
                <div role="status">
                    {described ? (
                        <ReadoutLine
                            tone={state.status === 'complete' ? 'ok' : 'info'}
                            icon={running ? Loader2 : state.status === 'complete' ? CheckCircle2 : Info}
                            detail={described.detail}
                        >
                            {described.text}
                        </ReadoutLine>
                    ) : null}
                </div>
                {error ? (
                    <p role="alert" className="flex items-start gap-1.5 text-xs text-danger">
                        <AlertCircle size={13} className="mt-0.5 shrink-0" aria-hidden="true" />
                        {error}
                    </p>
                ) : null}
                <div className="flex flex-wrap gap-2">
                    {(state ? usageBackfillActions(state) : []).map(({ action, label: name }) => (
                        <GlassButton
                            key={action}
                            type="button"
                            disabled={disabled || busy !== null}
                            onClick={() => void act(action)}
                        >
                            {busy === action ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : null}
                            {name}
                        </GlassButton>
                    ))}
                </div>
            </div>
        </ReadoutRow>
    );
}
