// SaveBlockControl.tsx
// The Save to workspace control on a chart or diagram in a reply, or on a generated image.
//
// It shows the same states as the one on a file. Two things are its own: an item becomes
// a live item once it is saved, and when the conversation shows one from Documents, a reply's new
// chart can be added to that item as its newest version. That is offered and never done by itself.

import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Check, Clock, FolderPlus, Loader2, MoreHorizontal, X } from 'lucide-react';
import { Link } from 'react-router-dom';
import { clsx } from 'clsx';
import { ApiError } from '../../lib/apiClient';
import { readArtifactSaveMode } from '../../lib/artifactSaveMode';
import type { BlockRevisionState } from '../../lib/blockRevisions';
import {
    cancelBlockSave, IMAGE_BLOCK_HASH, saveBlock, type BlockTarget, type SavedBlockKind,
} from '../../lib/savedBlocks';
import { fingerprintSource } from '../../lib/visualPalettes';
import { saveControl, type WorkspaceSave } from '../../lib/workspaceSaves';
import { useAttachedBlockStore } from '../../stores/attachedBlockStore';
import { blockSaveKey, useBlockSaveStore } from '../../stores/blockSaveStore';
import { useChatStore } from '../../stores/chatStore';
import { useUserSettingsStore } from '../../stores/userSettingsStore';
import { ActionPopover } from '../ui/ActionPopover';

const BUTTON = 'inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs font-medium text-text-3 transition-colors hover:bg-surface-2 hover:text-text-1';
const TONES = { ok: 'text-ok', warn: 'text-warn', muted: 'text-text-3' } as const;
const MENU_ITEM = 'block w-full rounded-lg px-3 py-2 text-left text-sm text-text-1 hover:bg-surface-2';

export function SaveBlockControl({ kind, source = '', messageId, blockIndex, name, revisions }: {
    kind: SavedBlockKind;
    /** The block's original source, which is what it is filed under. An image has none. */
    source?: string;
    messageId?: string;
    blockIndex?: number;
    name: string;
    revisions: Pick<BlockRevisionState, 'canPersist' | 'saved' | 'adopt'>;
}) {
    const conversationId = useChatStore((state) => state.activeConversationId);
    const shared = useChatStore((state) => state.activeConversationKind === 'collaborative');
    const ready = revisions.canPersist && Boolean(conversationId);
    const target = useMemo<BlockTarget | null>(() => (ready ? {
        message_id: messageId as string, block_kind: kind, block_index: blockIndex as number,
        source_hash: kind === 'image' ? IMAGE_BLOCK_HASH : fingerprintSource(source),
    } : null), [ready, messageId, kind, blockIndex, source]);
    const key = target && conversationId ? blockSaveKey(conversationId, target) : '';

    const save = useBlockSaveStore((state) => state.blocks[key]);
    const conversation = useBlockSaveStore((state) => state.conversations[conversationId ?? '']);
    const busy = useBlockSaveStore((state) => state.busy[key] === true);
    const mode = readArtifactSaveMode(useUserSettingsStore((state) => state.settings.artifactSaveMode));
    const attached = useAttachedBlockStore((state) => state.items);
    const attachedTo = useAttachedBlockStore((state) => state.conversationId);

    const [error, setError] = useState<string | null>(null);
    const [menuOpen, setMenuOpen] = useState(false);
    const menuButton = useRef<HTMLButtonElement>(null);
    const menuId = useId();
    const closeMenu = useCallback((returnFocus: boolean) => {
        setMenuOpen(false);
        if (returnFocus) menuButton.current?.focus();
    }, []);

    useEffect(() => {
        if (target && conversationId) {
            useBlockSaveStore.getState().request(conversationId, shared, target);
        }
    }, [target, conversationId, shared]);

    // Saved by the server, or in another tab, after this message was read: from here on it is
    // the item, and an edit has to be made on it.
    const liveItem = save?.live_item_id;
    const { adopt } = revisions;
    const known = Boolean(revisions.saved);
    useEffect(() => {
        if (liveItem && !known) adopt(liveItem);
    }, [liveItem, known, adopt]);

    if (!target || !conversationId || !save || !conversation) {
        return null;
    }

    const control = saveControl({
        mode, save, destination: conversation.destination, personalAvailable: conversation.personalAvailable, busy,
    });
    const versionOf = busy || attachedTo !== conversationId || (save.state !== 'not_saved' && save.state !== 'blocked')
        ? [] : attached.filter((item) => item.block_kind === kind && item.live && item.can_edit);

    const run = async (action: () => Promise<WorkspaceSave>) => {
        const store = useBlockSaveStore.getState();
        store.setBusy(key, true);
        setError(null);
        try {
            store.setBlock(key, await action());
        } catch (cause) {
            setError(cause instanceof ApiError && cause.message ? cause.message : 'This could not be saved. Try again.');
        } finally {
            store.setBusy(key, false);
        }
    };
    const store = (extra: { workspace_scope?: 'personal'; as_version_of?: string } = {}) => run(async () => {
        const answer = await saveBlock(conversationId, shared, target, {
            ...(kind === 'image' ? {} : { original_source: source }), ...extra,
        });
        if (extra.as_version_of) void useAttachedBlockStore.getState().load(conversationId, shared);
        return answer;
    });
    const act = () => {
        if (control.button?.action === 'cancel') void run(() => cancelBlockSave(conversationId, shared, target));
        else void store(control.button?.action === 'save_personal' ? { workspace_scope: 'personal' } : {});
    };
    const offersMenu = control.inMenu || versionOf.length > 0;

    return (
        <>
            {control.status && (
                <span role="status" className={clsx('inline-flex items-center gap-1.5 px-2 py-1 text-xs font-medium', TONES[control.status.tone])}>
                    {busy ? <Loader2 size={13} className="animate-spin" aria-hidden="true" />
                        : control.status.tone === 'ok' ? <Check size={13} aria-hidden="true" />
                            : save.state === 'waiting_approval' ? <Clock size={13} aria-hidden="true" /> : null}
                    {control.href ? (
                        <Link to={control.href.startsWith('/') ? control.href : '/workspace/documents'}
                            className="hover:underline" aria-label={`${control.status.text}: open ${name}`}>
                            {control.status.text}
                        </Link>
                    ) : control.status.text}
                </span>
            )}
            {control.button && (
                <button type="button" className={BUTTON} onClick={act} aria-label={`${control.button.label}: ${name}`}>
                    {control.button.action === 'cancel'
                        ? <X size={13} aria-hidden="true" /> : <FolderPlus size={13} aria-hidden="true" />}
                    {control.button.label}
                </button>
            )}
            {offersMenu && (
                <button ref={menuButton} type="button" className={BUTTON} aria-label={`Save options for ${name}`}
                    aria-expanded={menuOpen} aria-controls={menuOpen ? menuId : undefined}
                    onClick={() => setMenuOpen((open) => !open)}>
                    <MoreHorizontal size={14} aria-hidden="true" />
                </button>
            )}
            {offersMenu && menuOpen && (
                <ActionPopover id={menuId} label={`Save options for ${name}`} anchorRef={menuButton} onClose={closeMenu}>
                    {control.inMenu && conversation.destination && (
                        <button type="button" className={MENU_ITEM} onClick={() => { setMenuOpen(false); void store(); }}>
                            Save to workspace
                        </button>
                    )}
                    {versionOf.map((item) => (
                        <button key={item.document_id} type="button" className={MENU_ITEM}
                            onClick={() => { setMenuOpen(false); void store({ as_version_of: item.document_id }); }}>
                            Save as a new version of “{item.title}”
                        </button>
                    ))}
                </ActionPopover>
            )}
            {control.note && <p role="status" className="basis-full text-right text-xs text-text-3">{control.note}</p>}
            {error && <p role="alert" className="basis-full text-right text-xs text-danger">{error}</p>}
        </>
    );
}
