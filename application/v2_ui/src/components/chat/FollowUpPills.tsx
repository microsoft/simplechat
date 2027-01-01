// FollowUpPills.tsx
// Suggested next questions under the latest assistant answer.
//
// Clicking a pill sends its text straight away as the next message, through the composer, so
// the turn carries the model, search and workspace choices the composer holds. Whatever the
// person has typed in the box is left alone. The pills stop showing once anything is sent,
// because the answer they hang under is no longer the last message.

import { useEffect, useState } from 'react';
import { Bookmark, CornerDownRight } from 'lucide-react';
import type { FollowUpSuggestion } from '../../lib/followThrough';
import { useChatStore } from '../../stores/chatStore';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { useUserSettingsStore } from '../../stores/userSettingsStore';
import { turnOffSuggestions } from '../../lib/suggestionPreferences';

/** Whether follow-up pills are on for this reader: an administrator switch and their own. */
export function useSuggestedFollowUpsEnabled(): boolean {
    const featureOn = useBootstrapStore(
        (state) => state.data?.features?.enable_suggested_follow_ups !== false,
    );
    const userOn = useUserSettingsStore((state) => state.settings.suggestedFollowUpsEnabled !== false);
    return featureOn && userOn;
}

export function FollowUpPills({
    followUps,
    disabled = false,
}: {
    followUps: FollowUpSuggestion[];
    /** True while a response or plan is still running. */
    disabled?: boolean;
}) {
    const queueComposerSend = useChatStore((state) => state.queueComposerSend);
    // Guards a double click in the moment before the sent message reaches the thread.
    // Released after a moment, so a send the composer refused (and said why) can be tried again.
    const [sentId, setSentId] = useState<string | null>(null);
    useEffect(() => {
        if (sentId === null) {
            return undefined;
        }
        const timer = window.setTimeout(() => setSentId(null), 2000);
        return () => window.clearTimeout(timer);
    }, [sentId]);

    if (followUps.length === 0) {
        return null;
    }

    return (
        <div role="group" aria-label="Suggested follow-ups" className="mt-2 flex flex-wrap gap-2">
            {followUps.map((item) => {
                const fromMemory = item.basis === 'memory';
                return (
                    <button
                        key={item.id}
                        type="button"
                        disabled={disabled || sentId !== null}
                        title={fromMemory ? 'Suggested from your saved memories' : undefined}
                        onClick={() => {
                            setSentId(item.id);
                            queueComposerSend(item.text);
                        }}
                        className="group inline-flex min-h-8 items-center gap-1.5 rounded-full border border-edge-strong bg-surface-1 px-3 py-1.5 text-left text-[13.5px] text-text-1 transition-colors hover:border-accent hover:bg-accent-soft disabled:cursor-not-allowed disabled:opacity-60 disabled:hover:border-edge-strong disabled:hover:bg-surface-1 pointer-coarse:min-h-10"
                    >
                        {fromMemory ? (
                            <Bookmark size={13} aria-hidden="true" className="shrink-0 text-change-user" />
                        ) : (
                            <CornerDownRight
                                size={13}
                                aria-hidden="true"
                                className="shrink-0 text-text-3 transition-colors group-hover:text-accent"
                            />
                        )}
                        <span>{item.text}</span>
                        {fromMemory && <span className="sr-only"> (suggested from your saved memories)</span>}
                    </button>
                );
            })}
            <button
                type="button"
                title="Stop suggesting follow-up questions. You can turn them back on in User Settings > Preferences > Memory and data."
                onClick={() => void turnOffSuggestions('suggestedFollowUpsEnabled')}
                className="inline-flex min-h-8 items-center rounded px-1.5 text-xs text-text-3 hover:text-text-1 hover:underline pointer-coarse:min-h-10"
            >
                Turn off suggestions
            </button>
        </div>
    );
}
