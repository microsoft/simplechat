// GeneratedArtifactActions.tsx
// "Save to workspace" and "Create PowerPoint" on a generated file's card.
//
// The save control is its own component, because an orchestrated file's card draws it too. A
// PowerPoint is built and downloaded, which can take a minute, so it reports a pending toast and a
// failure leaves the button available again. When each applies is in `lib/generatedArtifactActions.ts`.

import { useState } from 'react';
import { Loader2, Presentation } from 'lucide-react';
import { downloadMessageExport } from '../../lib/endpoints';
import { ApiError } from '../../lib/apiClient';
import { buildMessageVisualAssets } from '../../lib/exportVisuals';
import {
    POWERPOINT_PENDING_MESSAGE,
    POWERPOINT_SUCCESS_MESSAGE,
    artifactConversationId,
    canCreatePowerPoint,
    powerPointArtifactBody,
} from '../../lib/generatedArtifactActions';
import { artifactFileName, type GeneratedArtifact } from '../../lib/generatedArtifacts';
import { useChatStore } from '../../stores/chatStore';
import { toast } from '../../stores/toastStore';
import { GlassButton } from '../ui/primitives';
import { SaveToWorkspaceControl } from './SaveToWorkspaceControl';

export function GeneratedArtifactActions({
    artifact,
    conversationId,
    messageId,
}: {
    artifact: GeneratedArtifact;
    /** The conversation the card is drawn in, for a file that does not name its own. */
    conversationId?: string;
    /** The reply carrying the file; a PowerPoint is built beside it. */
    messageId?: string;
}) {
    const storedIn = artifactConversationId(artifact, conversationId);
    const fileName = artifactFileName(artifact);
    const shared = useChatStore((state) => state.activeConversationKind === 'collaborative');
    const [exporting, setExporting] = useState(false);
    const mayPowerPoint = canCreatePowerPoint(artifact, storedIn, {
        shared,
        messageId: messageId ?? '',
    });

    const createPowerPoint = async () => {
        if (exporting || !messageId) {
            return;
        }
        setExporting(true);
        const pendingId = toast.pending(POWERPOINT_PENDING_MESSAGE);
        try {
            // Diagrams already drawn in the reply save the server a browser launch. It draws any
            // the file holds that were not sent, so a missing picture costs only the shortcut.
            const body = powerPointArtifactBody(
                artifact,
                storedIn,
                messageId,
                await buildMessageVisualAssets(messageId),
            );
            await downloadMessageExport('powerpoint', body);
            toast.settle(pendingId, 'success', POWERPOINT_SUCCESS_MESSAGE);
        } catch (error) {
            toast.settle(
                pendingId,
                'error',
                error instanceof ApiError && error.message
                    ? `PowerPoint export failed: ${error.message}`
                    : 'PowerPoint export failed.',
            );
        } finally {
            setExporting(false);
        }
    };

    return (
        <>
            {mayPowerPoint && (
                <GlassButton
                    size="sm"
                    variant="subtle"
                    onClick={() => void createPowerPoint()}
                    disabled={exporting}
                    aria-busy={exporting || undefined}
                    aria-label={`Create PowerPoint from ${fileName}`}
                >
                    {exporting ? (
                        <Loader2 size={13} className="animate-spin" aria-hidden="true" />
                    ) : (
                        <Presentation size={13} aria-hidden="true" />
                    )}
                    {exporting ? 'Creating' : 'Create PowerPoint'}
                </GlassButton>
            )}
            <SaveToWorkspaceControl artifact={artifact} conversationId={conversationId} />
        </>
    );
}
