// harness_entry.tsx
//
// Test-only harness entry (NOT application source) for ui_tests/test_v2_saved_blocks.py and
// ui_tests/test_v2_saved_images.py.
//
// Mounts the real message list, or the dialog Documents opens for a saved item. Nothing
// in application/v2_ui/src is replaced: the test answers HTTP and seeds the stores that say which
// conversation is open.

import { StrictMode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';

import { MessageList } from '../../../application/v2_ui/src/components/chat/MessageList';
import { SavedBlockDialog, SavedImageDialog } from '../../../application/v2_ui/src/components/chat/SavedBlockView';
import { Toaster } from '../../../application/v2_ui/src/components/ui/Toaster';
import { useBootstrapStore } from '../../../application/v2_ui/src/stores/bootstrapStore';
import { useChatStore } from '../../../application/v2_ui/src/stores/chatStore';
import { useUserSettingsStore } from '../../../application/v2_ui/src/stores/userSettingsStore';

let root: Root | null = null;

function mount(view: { dialog?: { documentId: string; workspace: string; title: string; image?: boolean } }): void {
    const Dialog = view.dialog?.image ? SavedImageDialog : SavedBlockDialog;
    root?.unmount();
    const container = document.getElementById('root');
    if (!container) {
        throw new Error('Root container #root was not found in the harness page.');
    }
    root = createRoot(container);
    root.render(
        <StrictMode>
            <MemoryRouter>
                {view.dialog
                    ? <Dialog access={view.dialog} title={view.dialog.title} onClose={() => root?.unmount()} />
                    : <MessageList />}
                <Toaster />
            </MemoryRouter>
        </StrictMode>,
    );
}

declare global {
    interface Window {
        SavedBlocksHarness: unknown;
    }
}

window.SavedBlocksHarness = { mount, bootstrap: useBootstrapStore, chat: useChatStore, settings: useUserSettingsStore };
