// SpeechCapsule.tsx
// The Read aloud control for one reply, used by chat messages and Ask AI.
//
// At rest it is a speaker button. While the reply is read it becomes a small capsule: Pause or
// Resume, Stop, a waveform, and the quality pill (green HD, amber SD). Clicking the pill
// switches quality from the sentence being read. The pill shows the quality the server actually
// used, so a voice that has no HD version shows SD rather than hiding the change.

import { clsx } from 'clsx';
import { Loader2, Pause, Play, Square, Volume2 } from 'lucide-react';
import {
    pauseSpeech,
    resumeSpeech,
    setSpeechQuality,
    speak,
    stopSpeech,
    useSpeechProgress,
    type SpeechQuality,
} from '../../lib/speechPlayback';

export function QualityPill({
    quality,
    onClick,
    compact = false,
}: {
    quality: SpeechQuality;
    onClick?: () => void;
    compact?: boolean;
}) {
    const className = clsx(
        'inline-flex items-center rounded-full border font-semibold tracking-wide',
        compact ? 'h-4 px-1 text-[9px]' : 'h-5 px-1.5 text-[10px]',
        quality === 'hd' ? 'border-ok/40 bg-ok-soft text-ok' : 'border-warn/40 bg-warn-soft text-warn',
    );
    if (!onClick) {
        return <span className={className}>{quality.toUpperCase()}</span>;
    }
    const label = quality === 'hd'
        ? 'HD voice, most natural. Switch to SD, which starts faster'
        : 'SD voice, starts faster. Switch to HD, which is most natural';
    return (
        <button type="button" onClick={onClick} title={label} aria-label={label} className={className}>
            {quality.toUpperCase()}
        </button>
    );
}

function Wave({ paused }: { paused: boolean }) {
    return (
        <span className="speech-wave inline-flex h-3 items-center gap-[2px]" data-paused={paused} aria-hidden="true">
            {[5, 9, 6, 11, 7].map((height, index) => (
                <span key={index} className="w-[3px] rounded-full bg-current"
                    style={{ height, animationDelay: `${index * 120}ms` }} />
            ))}
        </span>
    );
}

export interface SpeechCapsuleProps {
    /** Identifies the reply to the shared reader; unique across the page. */
    speechKey: string;
    /** The reply's text (markdown is fine); it is cleaned and split before reading. */
    text: string;
    /** Smaller sizes for Ask AI's bubbles. */
    compact?: boolean;
    /** Draws the at-rest control, given the function that starts reading. */
    renderIdle: (start: () => void, disabled: boolean) => React.ReactNode;
}

export function SpeechCapsule({ speechKey, text, compact = false, renderIdle }: SpeechCapsuleProps) {
    const progress = useSpeechProgress(speechKey);
    const { state } = progress;

    if (state === 'idle') {
        // Speech is optional, so a failure just leaves the control back at rest.
        return <>{renderIdle(() => void speak(speechKey, text).catch(() => undefined), !text.trim())}</>;
    }

    const paused = state === 'paused';
    const iconSize = compact ? 11 : 13;
    const buttonClass = 'rounded p-0.5 transition-colors hover:bg-surface-2';
    return (
        <span
            role="group"
            aria-label="Reading aloud"
            data-testid="speech-capsule"
            data-state={state}
            className={clsx(
                'inline-flex items-center gap-1 rounded-lg bg-accent-soft text-accent',
                compact ? 'px-1 py-0.5' : 'px-1.5 py-1',
            )}
        >
            <button
                type="button"
                onClick={paused ? resumeSpeech : pauseSpeech}
                title={paused ? 'Resume reading' : 'Pause reading'}
                aria-label={paused ? 'Resume reading' : 'Pause reading'}
                className={buttonClass}
            >
                {paused
                    ? <Play size={iconSize} className="fill-current" />
                    : <Pause size={iconSize} className="fill-current" />}
            </button>
            <button type="button" onClick={stopSpeech} title="Stop reading" aria-label="Stop reading" className={buttonClass}>
                <Square size={iconSize - 2} className="fill-current" />
            </button>
            <span className="mx-0.5 inline-flex w-[23px] justify-center">
                {state === 'loading'
                    ? <Loader2 size={iconSize} className="animate-spin" aria-label="Preparing speech" />
                    : <Wave paused={paused} />}
            </span>
            {progress.quality ? (
                <QualityPill
                    compact={compact}
                    quality={progress.quality}
                    onClick={() => setSpeechQuality(progress.quality === 'hd' ? 'sd' : 'hd')}
                />
            ) : null}
        </span>
    );
}

/** The plain speaker used at rest outside the chat message row, such as in Ask AI. */
export function SpeakerTextButton({ onClick, disabled }: { onClick: () => void; disabled: boolean }) {
    return (
        <button
            type="button"
            onClick={onClick}
            disabled={disabled}
            aria-label="Read aloud"
            title="Read aloud"
            className={clsx(
                'inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium transition-colors',
                'text-text-2 hover:bg-surface-1 hover:text-text-1 disabled:cursor-not-allowed disabled:opacity-50',
            )}
        >
            <Volume2 size={12} aria-hidden="true" />
            Read aloud
        </button>
    );
}
