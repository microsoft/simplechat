// CompletedResults.tsx
// The finished steps of a turn that ended with no answer, one card each, under its reply.
//
// The reply names the steps; a card holds what one of them found. Its text is read when the card
// is first opened, because the server confirms the person's access and the content check on every
// read, and a closed card should cost neither. A result that was withheld or can no longer be read
// is already said in the reply, so it has no card to open.
//
// From 1.0.268 the form the server writes before a step shows the drafts it is about the same way.

import { useEffect, useState } from 'react';
import {
    fetchCompletedResult, type OrchestrationCompletedResult, type OrchestrationCompletedResultText,
} from '../../lib/orchestration';
import { GlassButton } from '../ui/primitives';
import { AssistantMarkdown } from './AssistantMarkdown';

function ResultCard({ conversationId, runId, result }: {
    conversationId: string;
    runId: string;
    result: OrchestrationCompletedResult;
}) {
    const [open, setOpen] = useState(false);
    const [loaded, setLoaded] = useState<OrchestrationCompletedResultText | null>(null);
    const [error, setError] = useState('');
    const [tries, setTries] = useState(0);

    useEffect(() => {
        if (!open || loaded) return;
        const controller = new AbortController();
        setError('');
        void fetchCompletedResult(conversationId, runId, result.step_id, controller.signal)
            .then((value) => {
                if (!controller.signal.aborted) setLoaded(value);
            })
            .catch((failure: unknown) => {
                if (controller.signal.aborted) return;
                setError(failure instanceof Error && failure.message
                    ? failure.message : 'This result could not be opened. Try again.');
            });
        return () => controller.abort();
    }, [open, loaded, conversationId, runId, result.step_id, tries]);

    return (
        <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)}
            className="min-w-0 rounded-xl border border-edge bg-surface-2 p-3 text-xs">
            <summary className="cursor-pointer break-words text-sm font-medium text-text-1">
                {result.title}
                {result.label ? (
                    <span className="ml-2 text-xs font-normal text-text-3">
                        {result.label}{result.partial ? ', incomplete' : ''}
                    </span>
                ) : null}
            </summary>
            {open ? (
                <div className="mt-2 min-w-0">
                    {error ? (
                        <div className="space-y-2">
                            <p role="alert" className="alert break-words rounded-lg bg-warn-soft p-2 text-warn">{error}</p>
                            <GlassButton size="sm" variant="subtle" aria-label={`Open ${result.title} again`}
                                onClick={() => setTries((count) => count + 1)}>
                                Try again
                            </GlassButton>
                        </div>
                    ) : !loaded ? (
                        <p role="status" className="text-text-3">Opening the saved result…</p>
                    ) : loaded.state === 'withheld' ? (
                        <p role="status" className="alert break-words rounded-lg bg-warn-soft p-2 text-warn">
                            {loaded.notice || 'This result is withheld by the application\'s content rules.'}
                        </p>
                    ) : (
                        <>
                            <AssistantMarkdown content={loaded.text} />
                            {loaded.truncated ? (
                                <p className="mt-2 text-text-3">Only the first part of this long result is shown.</p>
                            ) : null}
                        </>
                    )}
                </div>
            ) : null}
        </details>
    );
}

export function CompletedResults({ conversationId, runId, results, label = 'Results of the steps that finished' }: {
    conversationId: string;
    runId: string;
    results?: readonly OrchestrationCompletedResult[];
    label?: string;
}) {
    const readable = (results ?? []).filter((result) => result.state === 'shown');
    if (!readable.length) return null;
    return (
        <section aria-label={label} className="mt-3 min-w-0 space-y-2">
            {readable.map((result) => (
                <ResultCard key={`${runId}:${result.step_id}`} conversationId={conversationId} runId={runId} result={result} />
            ))}
        </section>
    );
}
