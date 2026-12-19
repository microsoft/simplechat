// LiveDictationConnectionTest.tsx
// "Test live dictation" in the Voice section: checks that a WebSocket from this browser reaches
// SimpleChat the way users' dictation does (lib/liveDictationProbe.ts). Uses saved settings.

import { useState } from 'react';
import { clsx } from 'clsx';
import { CheckCircle2, CircleSlash, Loader2, PlugZap, RotateCw, XCircle } from 'lucide-react';
import {
    PROBE_BLOCKED_STEPS,
    lastLiveDictationProbe,
    probeLiveDictation,
    type LiveDictationProbeOutcome,
    type LiveDictationProbeResult,
} from '../../lib/liveDictationProbe';
import { GlassButton } from '../ui/primitives';

const OUTCOME_STYLES: Record<LiveDictationProbeOutcome, { icon: typeof CheckCircle2; className: string }> = {
    connected: { icon: CheckCircle2, className: 'text-ok' },
    blocked: { icon: XCircle, className: 'text-danger' },
    not_configured: { icon: CircleSlash, className: 'text-warn' },
    error: { icon: XCircle, className: 'text-danger' },
};

export function LiveDictationConnectionTest({ label, help }: { label?: string; help?: string }) {
    const [busy, setBusy] = useState(false);
    // The last result in this page session, if the admin already ran the test.
    const [result, setResult] = useState<LiveDictationProbeResult | null>(() => lastLiveDictationProbe());

    const runTest = async () => {
        setBusy(true);
        try {
            setResult(await probeLiveDictation());
        } finally {
            setBusy(false);
        }
    };

    const styles = result ? OUTCOME_STYLES[result.outcome] : null;
    const Icon = styles?.icon;

    return (
        <div className="py-3" data-live-dictation-test>
            <span className="mb-1.5 block text-sm font-medium text-text-1">
                {label || 'Live dictation connection'}
            </span>
            <GlassButton
                type="button"
                variant="subtle"
                size="sm"
                disabled={busy}
                onClick={() => void runTest()}
            >
                {busy ? <Loader2 size={14} className="animate-spin" /> : result ? <RotateCw size={14} /> : <PlugZap size={14} />}
                {busy ? 'Testing…' : result ? 'Test again' : 'Test live dictation'}
            </GlassButton>
            {help ? <p className="mt-1.5 text-xs leading-relaxed text-text-3">{help}</p> : null}

            {result && Icon && styles ? (
                <div role="status" className="mt-2 rounded-lg border border-edge bg-surface-1 p-3">
                    <p
                        className={clsx('flex items-start gap-1.5 text-sm', styles.className)}
                        data-probe-outcome={result.outcome}
                    >
                        <Icon size={15} className="mt-0.5 shrink-0" />
                        {result.message}
                    </p>
                    {result.outcome === 'blocked' ? (
                        <ol className="mt-1.5 ml-5 list-decimal space-y-1 text-xs leading-relaxed text-text-2">
                            {PROBE_BLOCKED_STEPS.map((step) => (
                                <li key={step}>{step}</li>
                            ))}
                        </ol>
                    ) : null}
                </div>
            ) : null}
        </div>
    );
}
