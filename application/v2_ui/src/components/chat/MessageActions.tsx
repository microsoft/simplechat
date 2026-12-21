// MessageActions.tsx
// Per-message action row, differing by role.
//
// User messages can be edited; assistant messages can be rated and forked. Both can be
// copied, retried, deleted, exported, copied into the composer and saved as a reusable prompt.
// Attempt navigation appears only once more than one attempt exists.

import { createContext, useContext, useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import {
    BookmarkPlus,
    BookOpen,
    Brain,
    CalendarClock,
    ChevronLeft,
    ChevronRight,
    Clipboard,
    ClipboardCheck,
    Copy,
    Ellipsis,
    Eye,
    EyeOff,
    FileDown,
    Info,
    Loader2,
    Mail,
    Pencil,
    RefreshCw,
    Reply,
    Split,
    ThumbsDown,
    ThumbsUp,
    Trash2,
    Volume2,
    VolumeX,
} from 'lucide-react';
import { useChatStore } from '../../stores/chatStore';
import { useCollaborationStore } from '../../stores/collaborationStore';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { toast } from '../../stores/toastStore';
import { ApiError } from '../../lib/apiClient';
import { attemptState } from '../../lib/threads';
import { readSources } from '../../lib/messageDetails';
import { messageToPlainText } from '../../lib/messageText';
import { canMask, readMaskState } from '../../lib/masking';
import { buildReplyPreview, messageAuthorName } from '../../lib/sharedMessage';
import { isWorkflowDeliveryMessage } from '../../lib/workflowDelivery';
import type { InspectorSection } from './MessageInspector';
import type { ChatMessage, Json } from '../../lib/types';
import {
    downloadMessageExport,
    emailDraftMailtoUrl,
    fetchMessageEmailDraft,
    saveEmailDraftAttachments,
    type MessageExportFormat,
} from '../../lib/endpoints';
import { buildMessageVisualAssets } from '../../lib/exportVisuals';
import { speak, stopSpeech, useSpeechState } from '../../lib/speechPlayback';
import { SpeechCapsule } from './SpeechCapsule';
import { suggestPromptName } from '../../lib/promptSlash';
import { createPrompt } from '../../lib/workspaceApi';
import {
    EMPTY_PROMPT_DRAFT,
    PromptEditorDialog,
    type PromptDraft,
} from '../prompts/PromptEditorDialog';

/**
 * Set while the actions are drawn in the touch action sheet (MessageActionSheet).
 *
 * Holds what closes the sheet. The controls read it to lay themselves out for a finger and to
 * close the sheet once they have run, so the row and the sheet share every entry and handler.
 */
const SheetLayoutContext = createContext<(() => void) | null>(null);

/** A compact icon control, shared so message rows of every kind look and behave alike. */
export function IconButton({
    label,
    onClick,
    children,
    active = false,
    disabled = false,
    expanded,
    controls,
    buttonRef,
}: {
    label: string;
    onClick: () => void;
    children: React.ReactNode;
    active?: boolean;
    disabled?: boolean;
    expanded?: boolean;
    controls?: string;
    buttonRef?: React.Ref<HTMLButtonElement>;
}) {
    const closeSheet = useContext(SheetLayoutContext);
    if (closeSheet) {
        return (
            <button
                ref={buttonRef}
                type="button"
                onClick={() => {
                    onClick();
                    closeSheet();
                }}
                disabled={disabled}
                aria-pressed={active || undefined}
                aria-expanded={expanded}
                aria-controls={controls}
                className={clsx(
                    'flex min-h-16 flex-col items-center justify-center gap-1 rounded-xl px-1 py-2 text-xs transition-colors',
                    'disabled:cursor-not-allowed disabled:opacity-40 [&_svg]:size-5',
                    active ? 'bg-accent-soft text-accent' : 'text-text-2 active:bg-surface-2',
                )}
            >
                {children}
                <span className="text-center leading-tight">{label}</span>
            </button>
        );
    }
    return (
        <button
            ref={buttonRef}
            type="button"
            onClick={onClick}
            disabled={disabled}
            title={label}
            aria-label={label}
            aria-expanded={expanded}
            aria-controls={controls}
            className={clsx(
                'rounded-md p-1.5 transition-colors disabled:cursor-not-allowed disabled:opacity-40',
                active
                    ? 'bg-accent-soft text-accent'
                    : 'text-text-3 hover:bg-surface-2 hover:text-text-1',
            )}
        >
            {children}
        </button>
    );
}

/**
 * Read a message aloud.
 *
 * Playback lives in the shared reader (lib/speechPlayback), so only one message is read at a
 * time and a message auto-play started shows its capsule here: Pause, Stop and the quality.
 * The text is the same conversion the clipboard uses: citation markers and masked spans are
 * no more spoken than they are pasted. In the touch action sheet it stays a single toggle,
 * because the sheet closes once a control has run.
 */
function SpeakButton({ message }: { message: ChatMessage }) {
    const inSheet = Boolean(useContext(SheetLayoutContext));
    const state = useSpeechState(message.id);
    const text = messageToPlainText(message);

    if (inSheet) {
        return (
            <IconButton
                label={state === 'idle' ? 'Read aloud' : 'Stop reading'}
                onClick={() => (state === 'idle'
                    ? void speak(message.id, text).catch(() => undefined)
                    : stopSpeech())}
                active={state !== 'idle'}
            >
                {state === 'idle' ? <Volume2 size={15} /> : <VolumeX size={15} />}
            </IconButton>
        );
    }
    return (
        <SpeechCapsule
            speechKey={message.id}
            text={text}
            renderIdle={(start, disabled) => (
                <IconButton label="Read aloud" onClick={start} disabled={disabled}>
                    <Volume2 size={15} />
                </IconButton>
            )}
        />
    );
}

/** What the pending toast says while each export is being built. */
const EXPORT_PENDING_MESSAGE: Record<MessageExportFormat, string> = {
    word: 'Building your Word document… diagrams can make this take a while.',
    powerpoint: 'Building your PowerPoint… planning the slides can take a minute.',
    'email-draft': 'Preparing your email draft…',
};

const EXPORT_LABEL: Record<MessageExportFormat, string> = {
    word: 'Word',
    powerpoint: 'PowerPoint',
    'email-draft': 'email',
};

/**
 * Run a server-rendered export, reporting progress and the outcome.
 *
 * Word and PowerPoint stream a file. Email is not a download at all: it returns a JSON
 * draft, whose images are saved separately because a `mailto:` URL cannot carry
 * attachments, before the mail client is opened.
 *
 * A pending toast goes up first. All three run entirely on the server, a PowerPoint also
 * waits on a model planning its slides, and none of them change the page while they work — so
 * without one the only visible response to the click is the menu closing.
 */
async function runExport(format: MessageExportFormat, message: ChatMessage) {
    const pendingId = toast.pending(EXPORT_PENDING_MESSAGE[format]);

    try {
        // Sending the diagrams already on screen saves the server starting a browser to
        // redraw them, and keeps the colours the reader chose. Anything missing here is
        // still rendered server-side, so a failure to rasterize only costs the shortcut.
        const body = {
            message_id: message.id,
            conversation_id: message.conversation_id,
            visual_assets: await buildMessageVisualAssets(message.id),
        };

        if (format === 'email-draft') {
            const draft = await fetchMessageEmailDraft(body);
            const saved = saveEmailDraftAttachments(draft.attachments);
            window.location.href = emailDraftMailtoUrl(draft);
            toast.settle(
                pendingId,
                'success',
                saved > 0
                    ? `Email draft opened. ${saved} image${saved === 1 ? '' : 's'} downloaded to attach.`
                    : 'Email draft opened.',
            );
            return;
        }

        await downloadMessageExport(format, body);
        toast.settle(
            pendingId,
            'success',
            format === 'word' ? 'Exported as a Word document.' : 'Exported as a PowerPoint.',
        );
    } catch (error) {
        const label = EXPORT_LABEL[format];
        toast.settle(
            pendingId,
            'error',
            error instanceof ApiError && error.message
                ? `${label} export failed: ${error.message}`
                : `${label} export failed.`,
        );
    }
}

function downloadMarkdown(message: ChatMessage) {
    // No server endpoint exists for markdown; the content is already markdown, so it is
    // written client-side. Sources are kept as a reference list, since a saved file is more
    // likely to be read later by someone who wants to check where a claim came from.
    const blob = new Blob([messageToPlainText(message, { includeSources: true })], {
        type: 'text/markdown;charset=utf-8',
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `message-${message.id}.md`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
}

function OverflowMenu({
    message,
    onEdit,
    onSaveAsPrompt,
}: {
    message: ChatMessage;
    onEdit?: () => void;
    onSaveAsPrompt: (text: string) => void;
}) {
    const [open, setOpen] = useState(false);
    // The menu opens upward by default so it does not cover the next message, but near
    // the top of the scroll area there is no room above and it would render off-screen.
    const [placement, setPlacement] = useState<'up' | 'down'>('up');
    // Which export is running, so its entry can show a spinner and the menu can refuse a
    // second click. An export takes long enough that an impatient double-click would
    // otherwise start two of them.
    const [busyExport, setBusyExport] = useState<MessageExportFormat | null>(null);
    const containerRef = useRef<HTMLDivElement>(null);
    const { removeMessage } = useChatStore();
    // Editing resends the message as a new thread attempt, which only the personal
    // conversation API can do. In a shared conversation the entry is left out rather than
    // offered and then failing.
    const shared = useChatStore((state) => state.activeConversationKind === 'collaborative');
    const isUser = message.role === 'user';
    // In the touch sheet the entries are listed in place rather than behind the ellipsis.
    const closeSheet = useContext(SheetLayoutContext);
    const listed = open || Boolean(closeSheet);

    const toggle = () => {
        if (!open && containerRef.current) {
            const { top } = containerRef.current.getBoundingClientRect();
            // Roughly the tallest the menu gets; flipping on this is cheaper and steadier
            // than measuring the menu after it renders.
            setPlacement(top < 320 ? 'down' : 'up');
        }
        setOpen((isOpen) => !isOpen);
    };

    useEffect(() => {
        if (!open) {
            return;
        }
        const onPointerDown = (event: MouseEvent) => {
            if (!containerRef.current?.contains(event.target as Node)) {
                setOpen(false);
            }
        };
        const onKeyDown = (event: KeyboardEvent) => {
            if (event.key === 'Escape') {
                setOpen(false);
            }
        };
        document.addEventListener('mousedown', onPointerDown);
        document.addEventListener('keydown', onKeyDown);
        return () => {
            document.removeEventListener('mousedown', onPointerDown);
            document.removeEventListener('keydown', onKeyDown);
        };
    }, [open]);

    const entryClass = closeSheet
        ? 'flex min-h-11 w-full items-center gap-3 rounded-lg px-2 py-2 text-left text-[15px] [&_svg]:size-[18px]'
        : 'flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm';

    const item = (
        label: string,
        icon: React.ReactNode,
        action: () => void,
        danger = false,
        // Save as prompt opens a dialog that belongs to the sheet's copy of the actions, so
        // the sheet stays until that dialog is done with.
        keepSheet = false,
    ) => (
        <button
            key={label}
            type="button"
            onClick={() => {
                setOpen(false);
                action();
                if (!keepSheet) closeSheet?.();
            }}
            className={clsx(
                entryClass,
                danger ? 'text-danger hover:bg-danger-soft' : 'text-text-1 hover:bg-surface-2',
            )}
        >
            {icon}
            {label}
        </button>
    );

    /**
     * An export entry, which stays put and spins rather than closing the menu.
     *
     * Closing on click would take the spinner away with it, leaving the toast as the only
     * sign anything is happening. While one export runs every entry is disabled, because
     * they all contend for the same server-side rendering.
     */
    const exportItem = (label: string, icon: React.ReactNode, format: MessageExportFormat) => {
        const busy = busyExport === format;
        return (
            <button
                key={label}
                type="button"
                disabled={busyExport !== null}
                onClick={() => {
                    setBusyExport(format);
                    void runExport(format, message).finally(() => setBusyExport(null));
                    // The export's toast reports progress, so the sheet need not stay open.
                    closeSheet?.();
                }}
                className={clsx(
                    entryClass,
                    'text-text-1 hover:bg-surface-2',
                    'disabled:cursor-not-allowed disabled:hover:bg-transparent',
                    busyExport !== null && !busy && 'opacity-40',
                )}
            >
                {busy ? <Loader2 size={14} className="animate-spin text-accent" /> : icon}
                {busy ? 'Working…' : label}
            </button>
        );
    };

    return (
        <div className={closeSheet ? 'col-span-full' : 'relative'} ref={containerRef}>
            {!closeSheet && (
                <IconButton label="More actions" onClick={toggle}>
                    <Ellipsis size={15} />
                </IconButton>
            )}

            {listed && (
                <div
                    className={clsx(
                        closeSheet
                            ? 'mt-1 flex flex-col border-t border-edge pt-1'
                            : 'glass-modal absolute right-0 z-50 w-52 rounded-xl p-1',
                        !closeSheet && (placement === 'up' ? 'bottom-full mb-1' : 'top-full mt-1'),
                    )}
                >
                    {isUser && !shared && onEdit && item('Edit', <Pencil size={14} />, onEdit)}
                    {item('Copy with sources', <Copy size={14} />, () => {
                        // The plain Copy button drops citations entirely. This keeps the
                        // attribution, as a reference list under the answer rather than
                        // interleaved with it.
                        void navigator.clipboard
                            .writeText(messageToPlainText(message, { includeSources: true }))
                            .then(() => toast.success('Copied with sources'))
                            .catch(() => {
                                /* Clipboard access can be denied. */
                            });
                    })}
                    {item('Copy to composer', <Clipboard size={14} />, () => {
                        const composer = document.getElementById(
                            'composer-input',
                        ) as HTMLTextAreaElement | null;
                        if (composer) {
                            // Citation markers are noise to the model as well as to a
                            // reader, so the cleaned text is what gets reused.
                            const text = messageToPlainText(message);
                            composer.value = text;
                            // React controlled inputs ignore direct value writes, so the
                            // change is dispatched through the native setter.
                            const setter = Object.getOwnPropertyDescriptor(
                                window.HTMLTextAreaElement.prototype,
                                'value',
                            )?.set;
                            setter?.call(composer, text);
                            composer.dispatchEvent(new Event('input', { bubbles: true }));
                            composer.focus();
                        }
                    })}
                    {/* Distinct from the entry above, which only fills the composer. This one
                        keeps the wording, and was the thing "Use as prompt" sounded like it
                        did but never has. */}
                    {item('Save as prompt', <BookmarkPlus size={14} />, () => {
                        const text = messageToPlainText(message);
                        onSaveAsPrompt(text);
                    }, false, true)}
                    {item('Download Markdown', <FileDown size={14} />, () =>
                        downloadMarkdown(message),
                    )}
                    {exportItem('Export to Word', <FileDown size={14} />, 'word')}
                    {exportItem('Export to PowerPoint', <FileDown size={14} />, 'powerpoint')}
                    {exportItem('Open as email', <Mail size={14} />, 'email-draft')}
                    {item(
                        'Delete',
                        <Trash2 size={14} />,
                        () => void removeMessage(message.id, isUser),
                        true,
                    )}
                </div>
            )}
        </div>
    );
}

export function MessageActions({
    message,
    onEdit,
    inspector,
    onInspect,
    alignRight,
    planReplay,
    onSheetDone,
}: {
    message: ChatMessage;
    onEdit?: () => void;
    /** Section currently open below the message, or null when the panel is closed. */
    inspector?: InspectorSection | null;
    onInspect?: (section: InspectorSection | null) => void;
    planReplay?: {
        expanded: boolean;
        panelId: string;
        buttonRef: React.Ref<HTMLButtonElement>;
        onToggle: () => void;
    };
    /**
     * Which side the message bubble sits on.
     *
     * Passed in rather than derived from the role, because in a shared conversation another
     * participant's message is also `role: 'user'` but belongs on the left. Deriving it here
     * would put the action row on the opposite side from the bubble it belongs to.
     */
    alignRight?: boolean;
    /**
     * Draws the actions for the touch action sheet, and closes it once one has run.
     *
     * Left out for the ordinary hover-revealed row, which is unchanged.
     */
    onSheetDone?: () => void;
}) {
    const { retryMessage, changeAttempt, sendFeedback, forkFromMessage, streaming, attemptsByThread, applyMask } =
        useChatStore();
    /**
     * Whether this message is in a shared conversation.
     *
     * Retry, edit, attempt navigation and fork are all thread operations, and threads are a
     * property of the personal conversation API — `/api/message/<id>/retry` and its siblings
     * read from the personal messages container and have no collaboration counterpart. The
     * classic interface leaves them out of a shared conversation for the same reason, so
     * hiding them here is the parity rather than a reduction.
     */
    const shared = useChatStore((state) => state.activeConversationKind === 'collaborative');
    const activeConversationId = useChatStore((state) => state.activeConversationId);
    const loadedCollaboration = useCollaborationStore((state) => state.conversation);
    // Guarded on the id, and deny-by-default, for the same reasons as the composer: the
    // participants panel keeps its own slot now, but a membership that has not loaded must
    // not be read as permission.
    const canPost =
        loadedCollaboration?.id === activeConversationId &&
        loadedCollaboration?.can_post_messages === true;
    const setReplyTo = useCollaborationStore((state) => state.setReplyTo);
    const feedbackEnabled = useBootstrapStore((state) =>
        Boolean(state.data?.features?.enable_user_feedback),
    );
    const ttsEnabled = useBootstrapStore((state) =>
        Boolean(state.data?.features?.enable_text_to_speech),
    );
    const currentUserId = useBootstrapStore((state) => state.data?.user?.id);

    const [copied, setCopied] = useState(false);
    const isUser = message.role === 'user';
    // A workflow run posted this message: the server refuses to retry it, so it isn't offered.
    // The message's own footer offers Retry workflow run when the run can still be resumed.
    const workflowDelivery = isWorkflowDeliveryMessage(message);
    const attempts = attemptState(message, attemptsByThread);
    const sources = readSources(message as unknown as Json);
    const masks = readMaskState(message);
    const maskingAllowed = canMask(message, currentUserId);

    /**
     * Saving a message as a reusable prompt.
     *
     * Opened prefilled rather than saved outright: the message is a starting point, and the
     * two things worth changing before it becomes a prompt -- a name that will read well in a
     * list, and turning the specifics into `{{variables}}` -- are exactly what the editor is
     * for. The classic interface has no equivalent, so this is new rather than parity.
     */
    const [promptDraft, setPromptDraft] = useState<PromptDraft | null>(null);
    const [savingPrompt, setSavingPrompt] = useState(false);
    // In the sheet, the prompt dialog was the sheet's last open task: once it closes, so does
    // the sheet.
    const hadPromptDraft = useRef(false);
    useEffect(() => {
        if (hadPromptDraft.current && !promptDraft) onSheetDone?.();
        hadPromptDraft.current = Boolean(promptDraft);
    }, [promptDraft, onSheetDone]);
    const [promptError, setPromptError] = useState<string | null>(null);
    const upsertPromptInCatalog = useBootstrapStore((state) => state.upsertPromptInCatalog);
    const refreshBootstrap = useBootstrapStore((state) => state.refresh);

    const savePromptDraft = async () => {
        if (!promptDraft) {
            return;
        }
        setSavingPrompt(true);
        setPromptError(null);
        try {
            const created = await createPrompt(promptDraft.name.trim(), promptDraft.content, {
                description: promptDraft.description.trim(),
            });
            // Applied locally as well as refetched, so the prompt is selectable in the composer
            // straight away rather than after the bootstrap round trip lands.
            upsertPromptInCatalog({
                id: created?.id,
                name: promptDraft.name.trim(),
                content: promptDraft.content,
                description: promptDraft.description.trim(),
                scope_type: 'personal',
            });
            void refreshBootstrap();
            setPromptDraft(null);
            toast.success('Saved to your prompts');
        } catch (error) {
            setPromptError(
                error instanceof Error ? error.message : 'Could not save the prompt.',
            );
        } finally {
            setSavingPrompt(false);
        }
    };

    const copy = async () => {
        try {
            // Not `message.content`: that still carries the citation markers, which are
            // unreadable when pasted, and none of the redactions the reader can see.
            await navigator.clipboard.writeText(messageToPlainText(message));
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1500);
        } catch {
            /* Clipboard access can be denied; the copy simply does not happen. */
        }
    };

    /** Toggle a section, closing the panel when the open one is clicked again. */
    const inspect = (section: InspectorSection) =>
        onInspect?.(inspector === section ? null : section);

    const sheet = Boolean(onSheetDone);
    // Each set of related buttons is its own cluster in the row; in the sheet they all join
    // one grid of tiles.
    const cluster = sheet ? 'contents' : 'flex items-center gap-0.5';

    return (
        <SheetLayoutContext.Provider value={onSheetDone ?? null}>
        <div
            role="group"
            aria-label="Message actions"
            className={clsx(
                sheet
                    ? 'grid grid-cols-4 gap-1'
                    // Groups are separated by a wider gap than the buttons within them, so the
                    // row reads as related sets rather than one long undifferentiated strip.
                    : 'mt-1 flex flex-wrap items-center gap-x-3 gap-y-1',
                !sheet && ((alignRight ?? isUser) ? 'justify-end' : 'justify-start'),
            )}
        >
            {attempts.show && !shared && (
                <div className={cluster}>
                    <IconButton
                        label="Previous attempt"
                        onClick={() => void changeAttempt(message.id, 'prev')}
                        disabled={streaming}
                    >
                        <ChevronLeft size={15} />
                    </IconButton>
                    <span
                        className={clsx('font-mono text-[11px] text-text-3', sheet && 'self-center text-center')}
                        title={
                            attempts.total === null
                                ? 'Use the arrows to move between attempts'
                                : `Attempt ${attempts.current} of ${attempts.total}`
                        }
                    >
                        {attempts.total === null
                            ? attempts.current
                            : `${attempts.current}/${attempts.total}`}
                    </span>
                    <IconButton
                        label="Next attempt"
                        onClick={() => void changeAttempt(message.id, 'next')}
                        disabled={streaming}
                    >
                        <ChevronRight size={15} />
                    </IconButton>
                </div>
            )}

            {/* Working with the message itself. */}
            <div className={cluster}>
                <IconButton label={copied ? 'Copied' : 'Copy'} onClick={() => void copy()}>
                    {copied ? (
                        <ClipboardCheck size={15} className="text-ok" />
                    ) : (
                        <Copy size={15} />
                    )}
                </IconButton>

                {shared ? (
                    canPost && (
                        <IconButton
                            label="Reply to this message"
                            onClick={() =>
                                setReplyTo({
                                    message_id: message.id,
                                    display_name:
                                        messageAuthorName(message, currentUserId) ||
                                        (message.role === 'assistant' ? 'Assistant' : ''),
                                    preview: buildReplyPreview(message),
                                })
                            }
                        >
                            <Reply size={15} />
                        </IconButton>
                    )
                ) : workflowDelivery ? null : (
                    <IconButton
                        label="Retry"
                        onClick={() => void retryMessage(message.id)}
                        disabled={streaming}
                    >
                        <RefreshCw size={15} />
                    </IconButton>
                )}

                {!isUser && ttsEnabled && <SpeakButton message={message} />}
                {!isUser && planReplay && (
                    <IconButton
                        label="Repeat on a schedule"
                        active={planReplay.expanded}
                        expanded={planReplay.expanded}
                        controls={planReplay.panelId}
                        buttonRef={planReplay.buttonRef}
                        onClick={planReplay.onToggle}
                    >
                        <CalendarClock size={15} aria-hidden="true" />
                    </IconButton>
                )}
            </div>

            {!isUser && feedbackEnabled && (
                <div className={cluster}>
                    <IconButton
                        label="Good response"
                        active={message.feedbackType === 'positive'}
                        onClick={() => void sendFeedback(message.id, 'positive')}
                    >
                        <ThumbsUp size={15} />
                    </IconButton>
                    <IconButton
                        label="Poor response"
                        active={message.feedbackType === 'negative'}
                        onClick={() => {
                            const reason =
                                window.prompt('What was wrong with this response? (optional)') ??
                                '';
                            void sendFeedback(message.id, 'negative', reason);
                        }}
                    >
                        <ThumbsDown size={15} />
                    </IconButton>
                </div>
            )}

            {/* Looking into how the message was produced. */}
            {onInspect && (
                <div className={cluster}>
                    {!isUser && (
                        <IconButton
                            label={
                                sources.total > 0
                                    ? `Show sources (${sources.total})`
                                    : 'Show sources'
                            }
                            active={inspector === 'sources'}
                            expanded={inspector === 'sources'}
                            controls={`message-inspector-${message.id}`}
                            onClick={() => inspect('sources')}
                        >
                            <BookOpen size={15} />
                        </IconButton>
                    )}
                    {!isUser && (
                        <IconButton
                            label="Show reasoning"
                            active={inspector === 'reasoning'}
                            onClick={() => inspect('reasoning')}
                        >
                            <Brain size={15} />
                        </IconButton>
                    )}
                    <IconButton
                        label="Message details"
                        active={inspector === 'details'}
                        onClick={() => inspect('details')}
                    >
                        <Info size={15} />
                    </IconButton>
                </div>
            )}

            {/* Masking, when the user may change it. */}
            {onInspect && maskingAllowed && (
                <div className={cluster}>
                    {!masks.hasAnyMask && (
                        <IconButton
                            label="Mask this message"
                            onClick={() => void applyMask(message.id, 'mask_all')}
                        >
                            <EyeOff size={15} />
                        </IconButton>
                    )}
                    {masks.hasAnyMask && (
                        <IconButton
                            label={
                                masks.fullyMasked
                                    ? 'Remove the mask from this message'
                                    : 'Clear all masks on this message'
                            }
                            active
                            onClick={() =>
                                void applyMask(
                                    message.id,
                                    masks.fullyMasked ? 'unmask_message' : 'clear_all_masks',
                                )
                            }
                        >
                            <Eye size={15} />
                        </IconButton>
                    )}
                </div>
            )}

            {/* Branching and everything else. */}
            <div className={cluster}>
                {!isUser && !shared && (
                    <IconButton
                        label="Fork conversation from here"
                        onClick={() => void forkFromMessage(message.id)}
                        disabled={streaming}
                    >
                        <Split size={15} />
                    </IconButton>
                )}

                <OverflowMenu
                    message={message}
                    onEdit={onEdit}
                    onSaveAsPrompt={(text) => {
                        setPromptError(null);
                        setPromptDraft({
                            ...EMPTY_PROMPT_DRAFT,
                            name: suggestPromptName(text),
                            content: text,
                        });
                    }}
                />
            </div>

            {promptDraft ? (
                <PromptEditorDialog
                    draft={promptDraft}
                    saving={savingPrompt}
                    error={promptError}
                    onChange={setPromptDraft}
                    onSave={() => void savePromptDraft()}
                    onCancel={() => {
                        setPromptDraft(null);
                        setPromptError(null);
                    }}
                />
            ) : null}
        </div>
        </SheetLayoutContext.Provider>
    );
}
