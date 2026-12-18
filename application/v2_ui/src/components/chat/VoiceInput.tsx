// VoiceInput.tsx
// The microphone control for a dictating box: a button at rest, a compact recording pill while
// listening, and a short Finishing… state while the last words arrive.
//
// The dictation itself lives in `useDictation` (lib/useDictation.ts), which the box's owner
// calls with its text, setter and textarea and passes here as `dictation`. Words appear in the
// box as they are spoken and the user can edit around them. Check finishes, X cancels and rolls
// back only the dictated words, and Escape in the box stops at once.

import { useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { AlertTriangle, Check, Loader2, Mic, X } from 'lucide-react';
import { prepareLiveDictation } from '../../lib/dictationEngines';
import type { DictationController, DictationStatus } from '../../lib/useDictation';

export type RecordingState = DictationStatus;

export interface VoiceInputProps {
    /** The box's dictation, from `useDictation`. */
    dictation: DictationController;
    /** Reports state changes so the composer can display Listening… / Finishing… inline. */
    onStateChange?: (state: RecordingState) => void;
    /** Disables starting voice input when the surrounding composer cannot accept text. */
    disabled?: boolean;
    /** Compact sizing for Ask AI side-panel footers. */
    compact?: boolean;
    /** Accessible label for the idle microphone button. */
    ariaLabel?: string;
}

function useElapsedSeconds(running: boolean): number {
    const [seconds, setSeconds] = useState(0);
    useEffect(() => {
        setSeconds(0);
        if (!running) {
            return;
        }
        const timer = window.setInterval(() => setSeconds((value) => value + 1), 1000);
        return () => window.clearInterval(timer);
    }, [running]);
    return seconds;
}

function formatSeconds(seconds: number): string {
    return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

export function VoiceInput({
    dictation,
    onStateChange,
    disabled = false,
    compact = false,
    ariaLabel = 'Voice input',
}: VoiceInputProps) {
    const { status, bars, error, retry } = dictation;
    const elapsed = useElapsedSeconds(status === 'recording');
    const finishingElapsed = useElapsedSeconds(status === 'transcribing');
    const reported = useRef<RecordingState>('idle');

    useEffect(() => {
        if (reported.current !== status) {
            reported.current = status;
            onStateChange?.(status);
        }
    }, [onStateChange, status]);

    if (status === 'recording') {
        return (
            <div
                role="status"
                aria-label="Recording voice input"
                data-testid="voice-input-recording"
                data-dictation-mode={dictation.mode ?? 'connecting'}
                onKeyDown={(event) => {
                    if (event.key === 'Escape') {
                        event.preventDefault();
                        dictation.stopNow();
                    }
                }}
                className={clsx(
                    'inline-flex items-center gap-1.5 rounded-xl border border-danger bg-danger-soft px-2.5',
                    compact ? 'h-8 text-[11px]' : 'h-9 text-xs',
                )}
            >
                <span
                    aria-hidden="true"
                    className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-danger"
                />
                <span
                    aria-hidden="true"
                    data-testid="voice-input-waveform"
                    className="inline-flex h-4 items-center gap-0.5 text-danger"
                >
                    {bars.map((height, index) => (
                        <span
                            key={index}
                            style={{ height: `${Math.round(height * 16)}px` }}
                            className="w-0.5 rounded-full bg-current transition-[height] duration-100"
                        />
                    ))}
                </span>
                <span className="font-mono text-xs text-danger tabular-nums">{formatSeconds(elapsed)}</span>
                <button
                    type="button"
                    onClick={dictation.cancel}
                    aria-label="Cancel recording"
                    title="Cancel and remove dictated words"
                    className="rounded-md p-1 text-text-3 hover:bg-surface-2 hover:text-text-1"
                >
                    <X size={compact ? 14 : 15} />
                </button>
                <button
                    type="button"
                    onClick={dictation.stop}
                    aria-label="Send recording"
                    title="Finish dictation"
                    className="rounded-md bg-surface-2 p-1 text-accent hover:bg-surface-3"
                >
                    <Check size={compact ? 14 : 15} />
                </button>
            </div>
        );
    }

    if (status === 'transcribing') {
        return (
            <div
                role="status"
                aria-live="polite"
                data-testid="voice-input-finishing"
                className={clsx(
                    'inline-flex items-center gap-1.5 rounded-xl border border-accent/50 bg-accent-soft px-2.5 text-accent',
                    compact ? 'h-8 text-[11px]' : 'h-9 text-xs',
                )}
            >
                <Loader2 size={compact ? 13 : 14} className="shrink-0 animate-spin" aria-hidden="true" />
                <span className="font-medium">Finishing…</span>
                <span className="font-mono text-[11px] tabular-nums">{formatSeconds(finishingElapsed)}</span>
                <button
                    type="button"
                    onClick={dictation.cancel}
                    aria-label="Cancel transcription"
                    title="Cancel transcription"
                    className="rounded-md p-1 text-text-3 hover:bg-surface-2 hover:text-text-1"
                >
                    <X size={compact ? 13 : 14} />
                </button>
            </div>
        );
    }

    if (error && retry) {
        return (
            <div
                role="alert"
                data-testid="voice-input-error-pill"
                className={clsx(
                    'inline-flex items-center gap-1.5 rounded-xl border border-danger/60 bg-danger-soft px-2.5 text-danger',
                    compact ? 'h-8 text-[11px]' : 'h-9 text-xs',
                )}
            >
                <AlertTriangle size={13} className="shrink-0" aria-hidden="true" />
                <span className="font-medium">Last clip failed</span>
                <button
                    type="button"
                    onClick={retry}
                    className="rounded-md bg-surface-2 px-1.5 py-0.5 text-[11px] font-semibold text-accent hover:bg-surface-3"
                >
                    Retry
                </button>
                <button
                    type="button"
                    onClick={dictation.dismissError}
                    aria-label="Dismiss voice error"
                    title="Dismiss"
                    className="rounded-md p-1 text-text-3 hover:bg-surface-2 hover:text-text-1"
                >
                    <X size={13} />
                </button>
            </div>
        );
    }

    return (
        <button
            type="button"
            onClick={() => void dictation.start()}
            onPointerEnter={prepareLiveDictation}
            onFocus={prepareLiveDictation}
            disabled={disabled}
            aria-label={ariaLabel}
            title={error ?? ariaLabel}
            data-testid="voice-input-button"
            className={clsx(
                'inline-flex items-center justify-center rounded-xl border',
                'bg-surface-1 transition-colors disabled:cursor-not-allowed disabled:opacity-60',
                compact ? 'h-8 w-8 rounded-lg' : 'h-9 w-9',
                error
                    ? 'border-danger text-danger'
                    : 'border-edge text-text-2 hover:bg-surface-2 hover:text-text-1',
            )}
        >
            <Mic size={compact ? 15 : 16} />
        </button>
    );
}
