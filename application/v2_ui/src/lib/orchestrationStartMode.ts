// orchestrationStartMode.ts
// Which mode a conversation starts in when the user has not chosen one for it.
//
// Two account preferences decide it. `orchestrationStartMode` is what the user picked in
// Settings: always Orchestrate, always normal chat, or whatever they chose last.
// `orchestrationLastMode` is that last choice, written each time the composer's Orchestrate
// toggle is clicked. Both are stored on the account, so they follow the user to another
// browser, unlike the per-conversation choices in conversationMode.ts.
//
// An absent preference means "Remember my last choice", and an absent last choice means
// Orchestrate. Someone who never touches the toggle therefore still gets the deployment's
// default, and someone who turns it off is not handed it back on every new chat.

export type OrchestrationStartMode = 'orchestrate' | 'chat' | 'last';
export type OrchestrationLastMode = 'orchestrate' | 'chat';

export const ORCHESTRATION_START_MODES: readonly OrchestrationStartMode[] = ['last', 'orchestrate', 'chat'];

export const DEFAULT_ORCHESTRATION_START_MODE: OrchestrationStartMode = 'last';

export const ORCHESTRATION_START_MODE_LABELS: Record<OrchestrationStartMode, { label: string; description: string }> = {
    last: {
        label: 'Remember my last choice',
        description: 'New conversations start the way you last set the Orchestrate toggle.',
    },
    orchestrate: {
        label: 'Orchestrate',
        description: 'New conversations always start with Orchestrate on.',
    },
    chat: {
        label: 'Normal chat',
        description: 'New conversations always start with Orchestrate off. Turn it on when you want it.',
    },
};

export function readOrchestrationStartMode(value: unknown): OrchestrationStartMode {
    return value === 'orchestrate' || value === 'chat' || value === 'last'
        ? value : DEFAULT_ORCHESTRATION_START_MODE;
}

/** True when a conversation without its own choice should start in Orchestrate. */
export function startsOrchestrating(settings: {
    orchestrationStartMode?: unknown;
    orchestrationLastMode?: unknown;
}): boolean {
    const mode = readOrchestrationStartMode(settings.orchestrationStartMode);
    if (mode === 'last') {
        return settings.orchestrationLastMode !== 'chat';
    }
    return mode === 'orchestrate';
}

export function orchestrationLastModeUpdate(orchestrating: boolean): { orchestrationLastMode: OrchestrationLastMode } {
    return { orchestrationLastMode: orchestrating ? 'orchestrate' : 'chat' };
}
