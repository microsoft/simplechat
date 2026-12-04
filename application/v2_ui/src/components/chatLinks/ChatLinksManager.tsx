// ChatLinksManager.tsx
// The Links section of a workspace: the chat links one owner holds, with New link, Copy, Open
// and Revoke.
//
// The same component serves a personal workspace, a group, a public workspace and the global
// links in Control Center; only the owner differs, and the server decides what each owner's
// links may use (see ChatLinkBuilder).

import { useCallback, useEffect, useMemo, useState } from 'react';
import { Bot, Check, Copy, Cpu, ExternalLink, Link2, Loader2, Plus, Trash2 } from 'lucide-react';
import {
    chatLinkAudienceNote,
    chatLinkDocumentLabel,
    chatLinkExpiryLabel,
    chatLinkReasoningLabel,
    fetchChatLinkOptions,
    listChatLinks,
    revokeChatLink,
    safeChatLinkUrl,
    type ChatLinkDraft,
    type ChatLinkOptions,
    type ChatLinkOwner,
    type ChatLinkSummary,
} from '../../lib/chatLinks';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { Pill, RowAction, SectionIntro, SectionList } from '../workspace/primitives';
import { ChatLinkBuilder } from './ChatLinkBuilder';

export function ChatLinksManager({
    owner,
    title = 'Links',
    description,
    draft,
    onDraftConsumed,
    showCreator = owner.kind !== 'personal',
}: {
    owner: ChatLinkOwner;
    title?: string;
    description: string;
    /** Choices handed over from an agent card or a document list, which open the builder. */
    draft?: ChatLinkDraft | null;
    onDraftConsumed?: () => void;
    showCreator?: boolean;
}) {
    const ownerKey = owner.kind === 'group' || owner.kind === 'public' ? `${owner.kind}:${owner.id}` : owner.kind;
    const [options, setOptions] = useState<ChatLinkOptions | null>(null);
    const [optionsError, setOptionsError] = useState<string | null>(null);
    const [links, setLinks] = useState<ChatLinkSummary[]>([]);
    const [continuationToken, setContinuationToken] = useState<string | null>(null);
    const [loading, setLoading] = useState(true);
    const [loadFailed, setLoadFailed] = useState(false);
    const [loadingMore, setLoadingMore] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [builder, setBuilder] = useState<{ draft: ChatLinkDraft | null } | null>(null);
    const [revokeTarget, setRevokeTarget] = useState<ChatLinkSummary | null>(null);
    const [revoking, setRevoking] = useState(false);
    const [copiedReference, setCopiedReference] = useState<string | null>(null);

    const load = useCallback(async () => {
        setLoading(true);
        setError(null);
        setLoadFailed(false);
        try {
            const page = await listChatLinks(owner);
            setLinks(page.links);
            setContinuationToken(page.continuation_token);
        } catch (failure) {
            setError(failure instanceof Error ? failure.message : 'Could not load links.');
            setLoadFailed(true);
        } finally {
            setLoading(false);
        }
        // The owner is identified by ownerKey; the object itself is rebuilt on every render.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [ownerKey]);

    useEffect(() => {
        void load();
        let active = true;
        setOptions(null);
        setOptionsError(null);
        fetchChatLinkOptions(owner)
            .then((value) => { if (active) setOptions(value); })
            .catch((failure: unknown) => {
                if (active) setOptionsError(failure instanceof Error ? failure.message : 'Could not load what links can use.');
            });
        return () => { active = false; };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [ownerKey]);

    // A draft from an agent card or the document list opens the builder once the options arrive.
    // The caller clears it when told it was consumed, so it opens the builder only once.
    useEffect(() => {
        if (draft && options) {
            setBuilder({ draft });
            onDraftConsumed?.();
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [draft, options]);

    const names = useMemo(() => {
        const map = new Map<string, string>();
        options?.agents.forEach((agent) => map.set(`agent:${agent.selection_key}`, agent.display_name));
        options?.models.forEach((model) => map.set(`model:${model.selection_key}`, model.display_name));
        return map;
    }, [options]);
    const workspaceName = (link: ChatLinkSummary) => {
        if (!link.workspace) return null;
        if (link.workspace.kind === 'personal') return 'My workspace';
        if (options && options.owner.id === link.workspace.id) return options.owner.display_name;
        return options?.workspaces.find((item) => item.kind === link.workspace?.kind && item.id === link.workspace?.id)?.display_name
            ?? (link.workspace.kind === 'group' ? 'A group' : 'A public workspace');
    };

    const loadMore = async () => {
        if (!continuationToken) return;
        setLoadingMore(true);
        try {
            const page = await listChatLinks(owner, continuationToken);
            setLinks((current) => [...current, ...page.links.filter((link) => !current.some((item) => item.reference === link.reference))]);
            setContinuationToken(page.continuation_token);
        } catch (failure) {
            setError(failure instanceof Error ? failure.message : 'Could not load more links.');
        } finally {
            setLoadingMore(false);
        }
    };

    const copy = async (link: ChatLinkSummary) => {
        try {
            if (!navigator.clipboard?.writeText) throw new Error('Clipboard unavailable.');
            await navigator.clipboard.writeText(safeChatLinkUrl(link.path));
            setCopiedReference(link.reference);
            window.setTimeout(() => setCopiedReference((current) => current === link.reference ? null : current), 1500);
        } catch {
            setError('Clipboard access is unavailable. Open the link, then copy its address yourself.');
        }
    };

    const revoke = async () => {
        if (!revokeTarget) return;
        setRevoking(true);
        setError(null);
        try {
            await revokeChatLink(owner, revokeTarget.reference);
            setLinks((current) => current.filter((item) => item.reference !== revokeTarget.reference));
            setRevokeTarget(null);
        } catch (failure) {
            setError(failure instanceof Error ? failure.message : 'Could not revoke the link.');
        } finally {
            setRevoking(false);
        }
    };

    const newLink = (
        <GlassButton variant="primary" size="sm" disabled={!options} onClick={() => setBuilder({ draft: null })}
            title={optionsError ?? undefined}>
            {options || optionsError ? <Plus size={14} /> : <Loader2 size={14} className="animate-spin" />}
            New link
        </GlassButton>
    );

    return (
        <div className="space-y-4">
            <SectionIntro title={title} description={description} actions={newLink} />
            {optionsError ? <p role="alert" className="text-sm text-danger">{optionsError}</p> : null}

            <SectionList
                items={links}
                loading={loading}
                error={error}
                loadFailed={loadFailed}
                onRetry={() => void load()}
                retryLabel="Retry links"
                emptyIcon={<Link2 size={26} />}
                emptyTitle="No links yet"
                emptyDescription="A link opens a new chat with an agent or model, and optionally documents, already chosen."
                emptyAction={options ? newLink : undefined}
                getKey={(link) => link.reference}
                renderItem={(link) => {
                    const name = names.get(`${link.routing.kind}:${link.routing.selection_key}`);
                    const where = workspaceName(link);
                    const note = owner.kind === 'personal' ? chatLinkAudienceNote(link.audience) : null;
                    const url = safeChatLinkUrl(link.path);
                    return (
                        <GlassPanel elevation="flat" className="flex flex-wrap items-start gap-3 p-3">
                            <span className="mt-0.5 shrink-0 text-text-3">
                                {link.routing.kind === 'agent' ? <Bot size={16} /> : <Cpu size={16} />}
                            </span>
                            <div className="min-w-0 flex-1 basis-60">
                                <p className="break-words text-sm text-text-1">
                                    <span className="font-medium">{name ?? (link.routing.kind === 'agent' ? 'An agent you can no longer use' : 'A model you can no longer use')}</span>
                                    {where ? <> with {chatLinkDocumentLabel(link).toLowerCase()} in {where}</> : <> with no documents</>}
                                </p>
                                <p className="mt-0.5 break-words text-xs text-text-3">
                                    {link.routing.kind === 'model' ? `${chatLinkReasoningLabel(link.routing, link.reasoning_effort)} reasoning · ` : ''}
                                    {link.expires_at ? `Expires ${chatLinkExpiryLabel(link.expires_at)}` : 'Never expires'}
                                    {showCreator && link.created_by_display_name ? ` · Made by ${link.created_by_display_name}` : ''}
                                </p>
                                {note ? <div className="mt-1.5"><Pill tone="warn">{note}</Pill></div> : null}
                            </div>
                            <div className="flex shrink-0 items-center gap-1">
                                <RowAction icon={copiedReference === link.reference ? <Check size={15} /> : <Copy size={15} />}
                                    label={copiedReference === link.reference ? 'Copied' : 'Copy link'} onClick={() => void copy(link)} />
                                <a href={url} target="_blank" rel="noreferrer" aria-label="Open link in a new tab" title="Open link in a new tab"
                                    className="rounded-lg p-1.5 text-text-3 transition-colors hover:bg-surface-2 hover:text-text-1">
                                    <ExternalLink size={15} aria-hidden="true" />
                                </a>
                                <RowAction icon={<Trash2 size={15} />} label="Revoke link" danger onClick={() => setRevokeTarget(link)} />
                            </div>
                        </GlassPanel>
                    );
                }}
            />

            {continuationToken ? (
                <GlassButton variant="ghost" size="sm" disabled={loadingMore} onClick={() => void loadMore()}>
                    {loadingMore ? <Loader2 size={14} className="animate-spin" /> : null}
                    Load more
                </GlassButton>
            ) : null}

            {builder && options ? (
                <ChatLinkBuilder owner={owner} options={options} draft={builder.draft}
                    onClose={() => setBuilder(null)}
                    onCreated={(link) => setLinks((current) => [link, ...current.filter((item) => item.reference !== link.reference)])} />
            ) : null}

            {revokeTarget ? (
                <ConfirmDialog
                    title="Revoke this link?"
                    description="It stops working at once for everyone who has it. Chats already started from it are not changed."
                    confirmLabel="Revoke link"
                    confirmIcon={<Trash2 size={14} />}
                    busy={revoking}
                    onClose={() => setRevokeTarget(null)}
                    onConfirm={() => void revoke()}
                />
            ) : null}
        </div>
    );
}
