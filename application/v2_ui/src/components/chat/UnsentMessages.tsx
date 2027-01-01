// UnsentMessages.tsx
// First messages that did not reach the server, shown above the composer whatever chat is open.

import { useBootstrapStore } from '../../stores/bootstrapStore';
import { useUnsentMessageStore } from '../../stores/unsentMessageStore';
import { GlassButton } from '../ui/primitives';

export function UnsentMessages() {
    const accountId = useBootstrapStore((state) => state.data?.user?.id ?? '');
    const entries = useUnsentMessageStore((state) => state.entries);
    const sendAgain = useUnsentMessageStore((state) => state.sendAgain);
    const dismiss = useUnsentMessageStore((state) => state.dismiss);
    return entries.filter((entry) => entry.accountId === accountId).map((entry) => (
        <section
            key={entry.id}
            aria-label="Message not sent"
            className="mb-2 rounded-xl bg-surface-2 px-3 py-2 text-xs text-text-2 [overflow-wrap:anywhere]"
        >
            <div role="alert">
                <p className="font-medium text-danger">Your message was not sent</p>
                <p className="mt-0.5">{entry.error}</p>
            </div>
            <blockquote className="mt-1 max-h-24 overflow-y-auto whitespace-pre-wrap border-l-2 border-edge pl-2 text-text-1">
                {entry.text}
            </blockquote>
            <div className="mt-2 flex flex-wrap gap-2">
                <GlassButton disabled={entry.sending} onClick={() => void sendAgain(entry.id)}>
                    {entry.sending ? 'Sending...' : 'Send again'}
                </GlassButton>
                <GlassButton disabled={entry.sending} onClick={() => dismiss(entry.id)}>Dismiss</GlassButton>
            </div>
        </section>
    ));
}
