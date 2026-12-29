// harness_entry.tsx
//
// Test-only harness entry (NOT application source) for ui_tests/test_v2_memory_offer_card.py.
//
// Shows the memory changes of one saved answer with the real component and the real chat store,
// inside the frame an answer has. The test answers HTTP.

import { createRoot } from 'react-dom/client';
import { MemoryChangeLines } from '../../../application/v2_ui/src/components/chat/MemoryChangeLines';
import { readFollowThrough } from '../../../application/v2_ui/src/lib/followThrough';
import { useChatStore } from '../../../application/v2_ui/src/stores/chatStore';

function Answer({ id }: { id: string }) {
    const message = useChatStore((state) => state.messages.find((item) => item.id === id));
    return (
        <div className="rounded-2xl border border-edge bg-surface-1 px-4 py-3 text-sm text-text-1">
            <p>{message?.content}</p>
            <MemoryChangeLines
                changes={readFollowThrough(message?.metadata)?.memory ?? []}
                conversationId="chat-1"
                messageId={id}
            />
        </div>
    );
}

function show(memory: unknown[], content: string, theme: 'light' | 'dark' = 'light') {
    // Set on the page: the store's own setter would also save it to the person's settings.
    document.documentElement.classList.toggle('dark', theme === 'dark');
    useChatStore.setState({
        messages: [{
            id: 'answer-1', role: 'assistant', content,
            metadata: { follow_through: { version: 1, follow_ups: [], memory } },
        }] as never,
    });
    const host = document.getElementById('root')!;
    createRoot(host).render(<main className="mx-auto max-w-[780px] p-6"><Answer id="answer-1" /></main>);
}

Object.assign(window, { MemoryOfferHarness: { show } });
