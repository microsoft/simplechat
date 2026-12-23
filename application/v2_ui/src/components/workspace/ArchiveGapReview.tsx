// ArchiveGapReview.tsx
// What is missing from a group's package, one card for each reason. The person who accepts the gaps
// ticks every reason first, so none is accepted unread.

import { useEffect, useRef, useState } from 'react';
import { ArrowLeft } from 'lucide-react';
import { gapName, gapReasonText, type GroupArchiveState } from '../../lib/workspaceArchive';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { Pill } from './primitives';

export function ArchiveGapReview({ state, disabled, backLabel, error, onBack, onAccept, onStop }: {
    state: GroupArchiveState;
    disabled: boolean;
    backLabel: string;
    error: string;
    onBack: () => void;
    onAccept: () => void;
    onStop: () => void;
}) {
    const [read, setRead] = useState<string[]>([]);
    const heading = useRef<HTMLHeadingElement>(null);
    useEffect(() => heading.current?.focus(), []);

    const { archive } = state;
    const work = state.package;
    const gaps = work?.gaps ?? [];
    const reasons = (work?.gap_reasons ?? []).map((entry) => ({ ...entry, key: `${entry.kind}/${entry.reason}` }));
    const waiting = archive?.state === 'gaps';
    const canAccept = waiting && archive.can_accept_gaps;
    const readCount = reasons.filter(({ key }) => read.includes(key)).length;
    const total = Object.values(work?.item_counts ?? {}).flatMap(Object.values).reduce((sum: number, count) => sum + Number(count), 0);

    return (
        <div className="space-y-4" data-testid="group-archive-gaps">
            <GlassButton size="sm" onClick={onBack}><ArrowLeft size={14} aria-hidden="true" />{backLabel}</GlassButton>
            <div>
                <h2 ref={heading} tabIndex={-1} className="text-base font-semibold text-text-1 focus:outline-none">
                    {canAccept ? 'Read what is missing from the package' : 'What is missing from the package'}
                </h2>
                <p className="mt-0.5 text-sm text-text-3">
                    {(work?.gap_count ?? 0).toLocaleString()}{total ? ` of ${total.toLocaleString()}` : ''} items are missing or can&apos;t be confirmed.
                    {canAccept ? ' Tick each reason once you have read it.' : ''}
                </p>
            </div>
            <ul className="space-y-3">
                {reasons.map(({ key, kind, reason, count }) => {
                    const text = gapReasonText(reason);
                    const listed = gaps.filter((gap) => gap.kind === kind && gap.reason === reason);
                    const body = <span className="block min-w-0 flex-1">
                        <span className="block text-sm font-semibold text-text-1">{text.title(count)}</span>
                        <span className="block text-sm text-text-2">{text.detail}</span>
                    </span>;
                    return (
                        <li key={key}><GlassPanel className="space-y-2 p-4">
                            {canAccept ? <label className="flex cursor-pointer items-start gap-3">
                                <input type="checkbox" className="mt-1 h-4 w-4 shrink-0 accent-accent" checked={read.includes(key)} disabled={disabled}
                                    onChange={(event) => setRead((current) => event.target.checked
                                        ? [...current, key] : current.filter((entry) => entry !== key))} />
                                {body}
                            </label> : body}
                            <ul aria-label="Items" className={canAccept ? 'max-h-48 space-y-1 overflow-y-auto pl-7' : 'max-h-48 space-y-1 overflow-y-auto'}>
                                {listed.map((gap) => <li key={gap.id} className="break-words text-xs text-text-2">{gapName(gap)}</li>)}
                                {count > listed.length ? <li className="text-xs text-text-3">
                                    {listed.length ? `And ${(count - listed.length).toLocaleString()} more. ` : ''}The package lists them all.
                                </li> : null}
                            </ul>
                        </GlassPanel></li>
                    );
                })}
            </ul>
            {waiting ? <GlassPanel className="space-y-3 p-4">
                <div className="flex flex-wrap items-center gap-3">
                    <p className="min-w-0 flex-1 basis-60 text-sm text-text-2">
                        {canAccept ? <>
                            <Pill tone={readCount === reasons.length ? 'ok' : 'neutral'}>{readCount} of {reasons.length} reasons read</Pill>{' '}
                            You are recorded as the person who accepted these gaps, with the list as you see it now.
                        </> : 'You asked for this archive, so someone else has to accept what is missing from it.'}
                    </p>
                    <div className="ml-auto flex flex-wrap items-center gap-2">    
                        <GlassButton size="sm" disabled={disabled} onClick={onStop}>Stop the archive</GlassButton>
                        {canAccept ? <GlassButton size="sm" variant="primary" disabled={disabled || !reasons.length || readCount < reasons.length}
                            onClick={onAccept}>Accept and archive</GlassButton> : null}
                    </div>
                </div>
                {error ? <p role="alert" className="text-sm text-danger">{error}</p> : null}
            </GlassPanel> : null}
        </div>
    );
}
