// ReadAloudButton.tsx
// A small Read aloud control for replies outside the chat message list, such as Ask AI.
//
// It plays through the shared reader (lib/speechPlayback), the same one the chat page's Read
// aloud button and auto-play use, so only one reply is read at a time anywhere in the app and a
// reply auto-play started shows here as playing and can be stopped here.

import { clsx } from 'clsx';
import { Loader2, Volume2, VolumeX } from 'lucide-react';
import { speak, stopSpeech, useSpeechState } from '../../lib/speechPlayback';

export interface ReadAloudButtonProps {
    /** Identifies the reply to the shared reader; unique across the page. */
    speechKey: string;
    /** Plain text to read. Never rendered, so it may hold anything. */
    text: string;
    className?: string;
    testId?: string;
}

export function ReadAloudButton({ speechKey, text, className, testId = 'read-aloud' }: ReadAloudButtonProps) {
    const state = useSpeechState(speechKey);
    const label = state === 'playing' ? 'Stop reading' : 'Read aloud';

    const toggle = () => {
        if (state !== 'idle') {
            stopSpeech();
            return;
        }
        // Speech is optional, so a failure just leaves the control back at rest.
        void speak(speechKey, text).catch(() => undefined);
    };

    return (
        <button
            type="button"
            onClick={toggle}
            disabled={state === 'loading' || !text.trim()}
            aria-label={label}
            aria-pressed={state === 'playing'}
            title={label}
            data-testid={testId}
            data-state={state}
            className={clsx(
                'inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium transition-colors',
                'disabled:cursor-not-allowed disabled:opacity-50',
                state === 'playing'
                    ? 'bg-accent-soft text-accent'
                    : 'text-text-2 hover:bg-surface-1 hover:text-text-1',
                className,
            )}
        >
            {state === 'loading' ? (
                <Loader2 size={12} className="animate-spin" aria-hidden="true" />
            ) : state === 'playing' ? (
                <VolumeX size={12} aria-hidden="true" />
            ) : (
                <Volume2 size={12} aria-hidden="true" />
            )}
            {label}
        </button>
    );
}
