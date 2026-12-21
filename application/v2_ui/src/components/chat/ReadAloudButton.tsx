// ReadAloudButton.tsx
// A small Read aloud control for replies outside the chat message list, such as Ask AI.
//
// It plays through the shared reader (lib/speechPlayback), the same one the chat page's Read
// aloud control and auto-play use, so only one reply is read at a time anywhere in the app and
// a reply auto-play started shows here as reading, with Pause, Stop and the quality pill.

import { clsx } from 'clsx';
import { SpeakerTextButton, SpeechCapsule } from './SpeechCapsule';

export interface ReadAloudButtonProps {
    /** Identifies the reply to the shared reader; unique across the page. */
    speechKey: string;
    /** Text to read. Never rendered, so it may hold anything. */
    text: string;
    className?: string;
    testId?: string;
}

export function ReadAloudButton({ speechKey, text, className, testId = 'read-aloud' }: ReadAloudButtonProps) {
    return (
        <span className={clsx('inline-flex', className)} data-testid={testId}>
            <SpeechCapsule
                compact
                speechKey={speechKey}
                text={text}
                renderIdle={(start, disabled) => <SpeakerTextButton onClick={start} disabled={disabled} />}
            />
        </span>
    );
}
