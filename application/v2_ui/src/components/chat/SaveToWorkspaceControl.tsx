// SaveToWorkspaceControl.tsx
// The small Save to workspace control on a file a conversation made.
//
// It never opens a dialog on its own: pressing it saves to the workspace the conversation belongs
// to. A different workspace is chosen from the menu beside it. What it shows comes from
// `lib/workspaceSaves.ts` and the server's record of the save, so it says the same after a reload.

import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { Check, Clock, FolderPlus, Loader2, MoreHorizontal, X } from 'lucide-react';
import { Link } from 'react-router-dom';
import { clsx } from 'clsx';
import { cancelWorkspaceSave, promoteGeneratedArtifact } from '../../lib/endpoints';
import { readArtifactSaveMode } from '../../lib/artifactSaveMode';
import {
    artifactConversationId,
    isActionableArtifact,
    otherSaveTargets,
    promotionConflict,
    promotionErrorMessage,
    promotionRequestBody,
    PERSONAL_TARGET,
    saveTarget,
    type PromotionTarget,
} from '../../lib/generatedArtifactActions';
import { artifactFileName, type GeneratedArtifact } from '../../lib/generatedArtifacts';
import { saveControl, saveFromAnswer } from '../../lib/workspaceSaves';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { useUserSettingsStore } from '../../stores/userSettingsStore';
import { saveKey, useWorkspaceSaveStore } from '../../stores/workspaceSaveStore';
import { ActionPopover } from '../ui/ActionPopover';
import { GlassButton } from '../ui/primitives';
import { ArtifactPromotionDialog } from './ArtifactPromotionDialog';

const TONES = {
    ok: 'bg-ok-soft text-ok',
    warn: 'bg-warn-soft text-warn',
    muted: 'bg-surface-3 text-text-2',
} as const;

const MENU_ITEM = 'block w-full rounded-lg px-3 py-2 text-left text-sm text-text-1 hover:bg-surface-2';

export function SaveToWorkspaceControl({ artifact, conversationId }: {
    artifact: GeneratedArtifact;
    /** The conversation the card is drawn in, for a file that does not name its own. */
    conversationId?: string;
}) {
    const storedIn = artifactConversationId(artifact, conversationId);
    const messageId = String(artifact.artifact_message_id ?? '').trim();
    const fileName = artifactFileName(artifact);
    const actionable = isActionableArtifact(artifact, storedIn);
    const key = saveKey(storedIn, messageId);

    const save = useWorkspaceSaveStore((state) => state.files[key]);
    const conversation = useWorkspaceSaveStore((state) => state.conversations[storedIn]);
    const busy = useWorkspaceSaveStore((state) => state.busy[key] === true);
    const mode = readArtifactSaveMode(useUserSettingsStore((state) => state.settings.artifactSaveMode));
    const features = useBootstrapStore((state) => state.data?.features);
    const groups = useBootstrapStore((state) => state.data?.scope?.groups);
    const publicWorkspaces = useBootstrapStore((state) => state.data?.scope?.public_workspaces);

    const [error, setError] = useState<string | null>(null);
    const [menuOpen, setMenuOpen] = useState(false);
    const [choosing, setChoosing] = useState(false);
    const menuButton = useRef<HTMLButtonElement>(null);
    const menuId = useId();
    // The popover places itself again whenever this changes, so it has to stay the same function.
    const closeMenu = useCallback((returnFocus: boolean) => {
        setMenuOpen(false);
        if (returnFocus) menuButton.current?.focus();
    }, []);

    useEffect(() => {
        if (actionable) {
            useWorkspaceSaveStore.getState().request(storedIn, messageId);
        }
    }, [actionable, storedIn, messageId]);

    if (!actionable || !save || !conversation) {
        return null;
    }

    const destination = conversation.destination;
    const control = saveControl({
        mode, save, destination, personalAvailable: conversation.personalAvailable, busy,
    });
    const others = otherSaveTargets({
        destination,
        groups: groups ?? [],
        publicWorkspaces: publicWorkspaces ?? [],
        available: {
            personal: conversation.personalAvailable,
            group: Boolean(features?.enable_group_workspaces),
            public: Boolean(features?.enable_public_workspaces),
        },
    });
    // A finished or waiting save needs no second destination offered beside it.
    const offersOthers = !busy && others.length > 0
        && (control.inMenu || control.button?.action === 'save') && save.state !== 'unconfirmed';
    const offersMenu = control.inMenu || offersOthers;

    const run = async (action: () => Promise<void>) => {
        const store = useWorkspaceSaveStore.getState();
        store.setBusy(key, true);
        setError(null);
        try {
            await action();
        } catch (cause) {
            setError(promotionErrorMessage(cause));
        } finally {
            store.setBusy(key, false);
        }
    };

    const saveTo = (target: PromotionTarget) => run(async () => {
        const store = useWorkspaceSaveStore.getState();
        try {
            const answer = await promoteGeneratedArtifact(promotionRequestBody(storedIn, messageId, target));
            store.setFile(key, saveFromAnswer(answer, target));
        } catch (cause) {
            // A 409 carries the usual answer: a copy may exist, so it is not a failure.
            const unconfirmed = promotionConflict(cause);
            if (!unconfirmed) {
                throw cause;
            }
            store.setFile(key, saveFromAnswer(unconfirmed, target));
        }
        setChoosing(false);
    });

    const act = () => {
        if (control.button?.action === 'cancel') {
            void run(async () => {
                useWorkspaceSaveStore.getState().setFile(key, await cancelWorkspaceSave(storedIn, messageId));
            });
        } else if (control.button?.action === 'save_personal') {
            void saveTo(PERSONAL_TARGET);
        } else if (save.state === 'unconfirmed') {
            // Checking again repeats the same request, so it goes where that save was going.
            void saveTo(saveTarget({
                workspace_scope: save.workspace_scope ?? 'personal',
                group_id: save.group_id, public_workspace_id: save.public_workspace_id, name: '',
            }));
        } else if (destination) {
            void saveTo(saveTarget(destination));
        }
    };

    const chip = control.status && (
        <span
            role="status"
            className={clsx('inline-flex h-8 items-center gap-1.5 rounded-xl px-3 text-sm font-medium', TONES[control.status.tone])}
        >
            {busy ? <Loader2 size={13} className="animate-spin" aria-hidden="true" />
                : control.status.tone === 'ok' ? <Check size={13} aria-hidden="true" />
                    : save.state === 'waiting_approval' ? <Clock size={13} aria-hidden="true" /> : null}
            {control.href ? (
                <Link to={control.href.startsWith('/') ? control.href : '/workspace/documents'} className="hover:underline" aria-label={`${control.status.text}: open ${fileName}`}>
                    {control.status.text}
                </Link>
            ) : control.status.text}
        </span>
    );

    return (
        <>
            {chip}
            {control.button && (
                <GlassButton size="sm" variant="subtle" onClick={act} aria-label={`${control.button.label}: ${fileName}`}>
                    {control.button.action === 'cancel'
                        ? <X size={13} aria-hidden="true" /> : <FolderPlus size={13} aria-hidden="true" />}
                    {control.button.label}
                </GlassButton>
            )}
            {offersMenu && (
                <button
                    ref={menuButton}
                    type="button"
                    className="inline-flex h-8 w-8 items-center justify-center rounded-xl text-text-2 hover:bg-surface-3"
                    aria-label={`Save options for ${fileName}`}
                    aria-expanded={menuOpen}
                    aria-controls={menuOpen ? menuId : undefined}
                    onClick={() => setMenuOpen((open) => !open)}
                >
                    <MoreHorizontal size={15} aria-hidden="true" />
                </button>
            )}
            {offersMenu && menuOpen && (
                <ActionPopover
                    id={menuId}
                    label={`Save options for ${fileName}`}
                    anchorRef={menuButton}
                    onClose={closeMenu}
                >
                    {control.inMenu && destination && (
                        <button type="button" className={MENU_ITEM}
                            onClick={() => { setMenuOpen(false); void saveTo(saveTarget(destination)); }}>
                            Save to workspace
                        </button>
                    )}
                    {offersOthers && (
                        <button type="button" className={MENU_ITEM}
                            onClick={() => { setMenuOpen(false); setError(null); setChoosing(true); }}>
                            Save to another workspace…
                        </button>
                    )}
                </ActionPopover>
            )}
            {control.note && <p role="status" className="basis-full text-xs text-text-3">{control.note}</p>}
            {error && !choosing && <p role="alert" className="basis-full text-xs text-danger">{error}</p>}
            {choosing && (
                <ArtifactPromotionDialog
                    fileName={fileName}
                    targets={others}
                    busy={busy}
                    error={error}
                    onConfirm={(target) => void saveTo(target)}
                    onClose={() => setChoosing(false)}
                />
            )}
        </>
    );
}
