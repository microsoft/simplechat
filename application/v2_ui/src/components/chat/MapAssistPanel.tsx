// MapAssistPanel.tsx
// The Ask AI tab of a map, shared or in an answer: ask about it, or change it by describing the change.
//
// A change is made on the server as the reader, for everyone who sees the map, and shows in History. Nothing
// is added to the conversation. The thread is this page's own: it is gone when the page is, and other people
// never see it, though the instruction behind a change is kept with that change in History.

import { useId } from 'react';
import { MapPin, X } from 'lucide-react';
import { api } from '../../lib/apiClient';
import { ASSIST_INSTRUCTION_LIMITS } from '../../lib/assistLimits';
import { useAssistThread, type AssistSend } from '../../lib/assistThread';
import { mapAssistTurns, readMapAssistAnswer, type MapViewTarget } from '../../lib/sharedMapAssist';
import { composerModelIdentity } from '../../stores/chatStore';
import { AssistThread } from './AssistThread';

/** The feature a request is about, chosen in its popup. */
export interface MapAssistSubject {
    id: string;
    label: string;
}

export interface MapAssistPanelProps {
    /** Where the request goes. It says which map, and how the reader reaches it. */
    path: string;
    threadKey: string;
    conversationId: string | null;
    canWrite: boolean;
    /** Shown before anything is said. */
    emptyState: string;
    subject?: MapAssistSubject | null;
    onClearSubject?: () => void;
    onMoveView?: (view: MapViewTarget) => void;
    /** The map has a new version made from here. */
    onChanged: () => void;
}

export function MapAssistPanel({
    path, threadKey, conversationId, canWrite, emptyState, subject = null, onClearSubject, onMoveView, onChanged,
}: MapAssistPanelProps) {
    const inputId = useId();

    const send: AssistSend = async ({ text, submissionId, signal }) => {
        try {
            const answer = readMapAssistAnswer(await api.post(path, {
                instruction: text,
                submission_id: submissionId,
                turns: mapAssistTurns(thread.exchanges),
                ...(subject ? { subject_feature_id: subject.id } : {}),
                ...composerModelIdentity(),
            }, signal));
            if (answer.version) onChanged();
            if (answer.view) onMoveView?.(answer.view);
            return { ok: true, reply: answer.text };
        } catch (reason) {
            if (signal.aborted) {
                return { ok: false, error: '', aborted: true };
            }
            return { ok: false, error: reason instanceof Error && reason.message ? reason.message : 'The map could not be asked.' };
        }
    };
    const thread = useAssistThread({
        key: threadKey,
        conversationId,
        mode: 'local',
        maxLength: ASSIST_INSTRUCTION_LIMITS.map,
        send,
        retain: true,
    });

    return (
        <AssistThread
            thread={thread}
            conversationId={conversationId}
            inputId={inputId}
            label={canWrite ? 'Ask about the map, or describe a change' : 'Ask about the map'}
            labelClassName="block px-3 pt-2 text-xs font-medium text-text-2"
            logLabel="Ask AI about this map"
            assistantName="AI"
            emptyState={emptyState}
            sendLabel="Send"
            busyLabel="Working…"
            placeholder={canWrite ? 'Add the ferry terminal at 801 Alaskan Way' : 'Which places were added this week?'}
            composerNote={subject ? (
                <p className="mt-2 flex items-center gap-1.5 text-[11px] text-text-2">
                    <MapPin size={12} className="shrink-0 text-accent" aria-hidden="true" />
                    <span className="min-w-0 truncate">About {subject.label}</span>
                    <button
                        type="button"
                        onClick={onClearSubject}
                        aria-label={`Stop asking about ${subject.label}`}
                        className="rounded p-0.5 text-text-3 hover:bg-surface-2 hover:text-text-1"
                    >
                        <X size={12} />
                    </button>
                </p>
            ) : undefined}
            counterHint="Enter to send · Shift+Enter for a new line"
            className="min-h-0 flex-1"
            logClassName="p-3"
            composerClassName="border-t border-edge p-3"
        />
    );
}
