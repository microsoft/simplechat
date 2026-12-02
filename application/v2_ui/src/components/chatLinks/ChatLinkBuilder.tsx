// ChatLinkBuilder.tsx
// The dialog that builds one chat link: an agent or model, optionally a workspace's documents,
// and how long the link lasts.
//
// What it offers comes from the server's options for the link's owner, so a group's builder
// offers only that group's and global agents and models, and a global builder only global ones
// plus public workspaces and whole groups. The server checks every choice again on create.

import { useEffect, useMemo, useRef, useState } from 'react';
import { Check, Copy, ExternalLink, Link2, Loader2, Search } from 'lucide-react';
import {
    CHAT_LINK_DEFAULT_LIFETIME,
    CHAT_LINK_LIFETIMES,
    chatLinkWorkspaceKey,
    createChatLink,
    findDraftAgent,
    safeChatLinkUrl,
    searchChatLinkGroups,
    type ChatLinkCreatePayload,
    type ChatLinkDraft,
    type ChatLinkOptions,
    type ChatLinkOwner,
    type ChatLinkWorkspaceOption,
    type ResolvedChatLink,
} from '../../lib/chatLinks';
import type { DocumentSource, DocumentSourceScope } from '../../lib/documentSourceSelection';
import { fetchDocumentSources } from '../../lib/endpoints';
import { Modal } from '../ui/Modal';
import { GlassButton } from '../ui/primitives';

type Knowledge = 'none' | 'all' | 'documents';

const MAX_DOCUMENTS = 500;
const FIELD_CLASS = 'mt-1 block w-full rounded-xl border border-edge bg-surface-1 px-3 py-2 text-sm text-text-1 focus:border-accent focus:outline-none';
const LABEL_CLASS = 'block text-xs font-medium text-text-2';

const SCOPE_LABELS: Record<string, string> = { personal: 'Personal', group: 'Group', global: 'Global' };

function scopeOf(workspace: ChatLinkWorkspaceOption): DocumentSourceScope {
    return workspace.kind === 'personal' ? { kind: 'personal' } : { kind: workspace.kind, id: workspace.id ?? '' };
}

function capitalize(value: string): string {
    return value.charAt(0).toUpperCase() + value.slice(1);
}

export function ChatLinkBuilder({
    owner,
    options,
    draft,
    onClose,
    onCreated,
}: {
    owner: ChatLinkOwner;
    options: ChatLinkOptions;
    draft?: ChatLinkDraft | null;
    onClose: () => void;
    onCreated: (link: ResolvedChatLink) => void;
}) {
    const draftAgent = findDraftAgent(options.agents, draft?.agent);
    const draftWorkspace = draft?.documents
        ? options.workspaces.find((workspace) => chatLinkWorkspaceKey(workspace)
            === chatLinkWorkspaceKey({ kind: draft.documents!.scope.kind, id: 'id' in draft.documents!.scope ? draft.documents!.scope.id : null }))
        : undefined;

    const [runner, setRunner] = useState<'agent' | 'model'>(
        draftAgent || options.agents.length > 0 ? 'agent' : 'model',
    );
    const [agentKey, setAgentKey] = useState(draftAgent?.selection_key ?? options.agents[0]?.selection_key ?? '');
    const [modelKey, setModelKey] = useState(options.models[0]?.selection_key ?? '');
    const [reasoning, setReasoning] = useState('');
    const [knowledge, setKnowledge] = useState<Knowledge>(draftWorkspace ? 'documents' : 'none');
    const [extraWorkspaces, setExtraWorkspaces] = useState<ChatLinkWorkspaceOption[]>([]);
    const workspaces = useMemo(() => {
        const seen = new Set(options.workspaces.map(chatLinkWorkspaceKey));
        return [...options.workspaces, ...extraWorkspaces.filter((item) => !seen.has(chatLinkWorkspaceKey(item)))];
    }, [options.workspaces, extraWorkspaces]);
    const [workspaceKey, setWorkspaceKey] = useState(
        draftWorkspace ? chatLinkWorkspaceKey(draftWorkspace) : options.workspaces[0] ? chatLinkWorkspaceKey(options.workspaces[0]) : '',
    );
    const [selected, setSelected] = useState<Map<string, string>>(() => new Map(
        draftWorkspace ? (draft?.documents?.items ?? []).map((item) => [item.id, item.title]) : [],
    ));
    const [lifetime, setLifetime] = useState<number | null>(CHAT_LINK_DEFAULT_LIFETIME);
    const [creating, setCreating] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [created, setCreated] = useState<ResolvedChatLink | null>(null);
    const [copied, setCopied] = useState(false);
    const urlRef = useRef<HTMLInputElement>(null);

    const agent = options.agents.find((item) => item.selection_key === agentKey);
    const model = options.models.find((item) => item.selection_key === modelKey);
    const workspace = workspaces.find((item) => chatLinkWorkspaceKey(item) === workspaceKey);
    // An agent with its own assigned knowledge may refuse workspace documents; its link has none.
    const documentsAllowed = runner === 'model' || agent?.allows_workspace !== false;
    const effectiveKnowledge: Knowledge = documentsAllowed && workspace ? knowledge : 'none';

    useEffect(() => {
        // A model's reasoning choices are its own; a choice the new model lacks goes back to its default.
        if (reasoning && !model?.reasoning_efforts.includes(reasoning)) setReasoning('');
    }, [model, reasoning]);
    useEffect(() => {
        if (knowledge === 'documents' && workspace && !workspace.documents) setKnowledge('all');
    }, [knowledge, workspace]);

    const routingKey = runner === 'agent' ? agentKey : modelKey;
    const payload = useMemo<ChatLinkCreatePayload | null>(() => {
        if (!routingKey) return null;
        const base = {
            routing: { kind: runner, selection_key: routingKey },
            reasoning_effort: runner === 'model' && reasoning ? reasoning : null,
            lifetime_days: lifetime,
        };
        if (effectiveKnowledge === 'none' || !workspace) {
            return { ...base, workspace: null, document_source_selection: null };
        }
        const scope = scopeOf(workspace);
        const sources: DocumentSource[] = effectiveKnowledge === 'all'
            ? [{ kind: 'workspace', scope }]
            : [...selected.keys()].map((id) => ({ kind: 'document', id, scope }));
        if (!sources.length || sources.length > MAX_DOCUMENTS) return null;
        return {
            ...base,
            workspace: workspace.kind === 'personal' ? { kind: 'personal' } : { kind: workspace.kind, id: workspace.id },
            document_source_selection: { version: 1, mode: 'selected', sources },
        };
    }, [routingKey, runner, reasoning, lifetime, effectiveKnowledge, workspace, selected]);

    const audienceNote = (() => {
        if (owner.kind !== 'personal') return null;
        const scope = runner === 'agent' ? agent?.scope_type : model?.scope_type;
        if (scope === 'personal') {
            return `Only you can open this link, because it uses your personal ${runner}.`;
        }
        if (effectiveKnowledge === 'documents' && workspace?.kind === 'personal') {
            return 'Only you, and people you have shared these documents with, can open this link.';
        }
        if (effectiveKnowledge === 'all' && workspace?.kind === 'personal') {
            return 'Everyone who opens this link chats with the documents in their own workspace, not yours.';
        }
        return null;
    })();

    const create = async () => {
        if (!payload) return;
        setCreating(true);
        setError(null);
        try {
            const link = await createChatLink(owner, payload);
            setCreated(link);
            onCreated(link);
        } catch (failure) {
            setError(failure instanceof Error ? failure.message : 'Could not create the link.');
        } finally {
            setCreating(false);
        }
    };

    const createdUrl = created ? safeChatLinkUrl(created.path) : '';
    const copy = async () => {
        if (!createdUrl) return;
        try {
            if (!navigator.clipboard?.writeText) throw new Error('Clipboard unavailable.');
            await navigator.clipboard.writeText(createdUrl);
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1800);
        } catch {
            urlRef.current?.focus();
            urlRef.current?.select();
            setError('Clipboard access is unavailable. The link is selected so you can copy it yourself.');
        }
    };

    if (created) {
        return (
            <Modal title="Link created" description="Anyone who opens it gets a new chat set up this way, if they already have access to everything it uses."
                size="md" onClose={onClose}
                footer={<GlassButton variant="primary" size="sm" onClick={onClose}>Done</GlassButton>}>
                <div className="space-y-3">
                    <label htmlFor="chat-link-created-url" className={LABEL_CLASS}>Link</label>
                    <div className="flex gap-2">
                        <input ref={urlRef} id="chat-link-created-url" value={createdUrl} readOnly
                            onFocus={(event) => event.currentTarget.select()}
                            className="min-w-0 flex-1 rounded-xl border border-edge bg-surface-1 px-3 py-2 font-mono text-xs text-text-1" />
                        <GlassButton variant="subtle" size="sm" onClick={() => void copy()}>
                            {copied ? <Check size={14} /> : <Copy size={14} />}
                            {copied ? 'Copied' : 'Copy'}
                        </GlassButton>
                        <a href={createdUrl} target="_blank" rel="noreferrer" aria-label="Open link in a new tab"
                            className="inline-flex h-8 items-center rounded-xl px-2 text-text-2 hover:bg-surface-2 hover:text-text-1">
                            <ExternalLink size={14} aria-hidden="true" />
                        </a>
                    </div>
                    {error ? <p role="alert" className="text-sm text-danger">{error}</p> : null}
                </div>
            </Modal>
        );
    }

    const nothingToRun = options.agents.length === 0 && options.models.length === 0;
    return (
        <Modal title="New link" size="lg" onClose={onClose}
            description="Make a link that opens a new chat with these choices already made. It never gives anyone access they don't already have."
            footer={<>
                <GlassButton size="sm" onClick={onClose}>Cancel</GlassButton>
                <GlassButton variant="primary" size="sm" disabled={!payload || creating} onClick={() => void create()}>
                    {creating ? <Loader2 size={14} className="animate-spin" /> : <Link2 size={14} />}
                    Create link
                </GlassButton>
            </>}>
            <div className="space-y-5">
                {nothingToRun ? (
                    <p role="alert" className="text-sm text-danger">
                        There are no agents or models this link can use.
                    </p>
                ) : null}

                <fieldset className="space-y-2">
                    <legend className={LABEL_CLASS}>Opens a chat with</legend>
                    <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Opens a chat with">
                        {(['agent', 'model'] as const).map((kind) => {
                            const count = kind === 'agent' ? options.agents.length : options.models.length;
                            return (
                                <label key={kind} className={`inline-flex items-center gap-2 rounded-xl border px-3 py-1.5 text-sm ${runner === kind ? 'border-accent bg-accent-soft text-text-1' : 'border-edge text-text-2'} ${count ? 'cursor-pointer' : 'opacity-50'}`}>
                                    <input type="radio" name="chat-link-runner" value={kind} checked={runner === kind}
                                        disabled={!count} onChange={() => setRunner(kind)} className="accent-[var(--accent)]" />
                                    {kind === 'agent' ? 'An agent' : 'A model'}
                                </label>
                            );
                        })}
                    </div>
                    {runner === 'agent' ? (
                        <div>
                            <label htmlFor="chat-link-agent" className="sr-only">Agent</label>
                            <select id="chat-link-agent" className={FIELD_CLASS} value={agentKey} onChange={(event) => setAgentKey(event.target.value)}>
                                {options.agents.map((item) => (
                                    <option key={item.selection_key} value={item.selection_key}>
                                        {item.display_name} · {SCOPE_LABELS[item.scope_type] ?? capitalize(item.scope_type)}
                                    </option>
                                ))}
                            </select>
                        </div>
                    ) : (
                        <div className="grid gap-3 sm:grid-cols-2">
                            <div>
                                <label htmlFor="chat-link-model" className="sr-only">Model</label>
                                <select id="chat-link-model" className={FIELD_CLASS} value={modelKey} onChange={(event) => setModelKey(event.target.value)}>
                                    {options.models.map((item) => (
                                        <option key={item.selection_key} value={item.selection_key}>
                                            {item.display_name} · {SCOPE_LABELS[item.scope_type] ?? capitalize(item.scope_type)}
                                        </option>
                                    ))}
                                </select>
                            </div>
                            {model?.reasoning_efforts.length ? (
                                <div>
                                    <label htmlFor="chat-link-reasoning" className="sr-only">Reasoning</label>
                                    <select id="chat-link-reasoning" className={FIELD_CLASS} value={reasoning} onChange={(event) => setReasoning(event.target.value)}>
                                        <option value="">Reasoning: model default</option>
                                        {model.reasoning_efforts.map((effort) => (
                                            <option key={effort} value={effort}>Reasoning: {capitalize(effort)}</option>
                                        ))}
                                    </select>
                                </div>
                            ) : null}
                        </div>
                    )}
                </fieldset>

                <fieldset className="space-y-2">
                    <legend className={LABEL_CLASS}>Documents</legend>
                    {!documentsAllowed ? (
                        <p className="text-sm text-text-3">This agent uses its own knowledge, so its link opens without documents.</p>
                    ) : workspaces.length === 0 && owner.kind !== 'global' ? (
                        <p className="text-sm text-text-3">There is no workspace this link can use, so it opens without documents.</p>
                    ) : (
                        <>
                            <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Documents">
                                {([
                                    ['none', 'No documents', true],
                                    ['all', 'All documents in a workspace', workspaces.length > 0],
                                    ['documents', 'Choose documents', Boolean(workspace?.documents)],
                                ] as const).map(([value, label, enabled]) => (
                                    <label key={value} className={`inline-flex items-center gap-2 rounded-xl border px-3 py-1.5 text-sm ${knowledge === value ? 'border-accent bg-accent-soft text-text-1' : 'border-edge text-text-2'} ${enabled ? 'cursor-pointer' : 'opacity-50'}`}>
                                        <input type="radio" name="chat-link-knowledge" value={value} checked={knowledge === value}
                                            disabled={!enabled} onChange={() => setKnowledge(value)} className="accent-[var(--accent)]" />
                                        {label}
                                    </label>
                                ))}
                            </div>
                            {knowledge !== 'none' ? (
                                <WorkspacePicker owner={owner} workspaces={workspaces} value={workspaceKey}
                                    onChange={(key) => {
                                        setWorkspaceKey(key);
                                        setSelected(new Map());
                                    }}
                                    onFoundGroups={(groups) => setExtraWorkspaces((current) => [...current, ...groups])} />
                            ) : null}
                            {knowledge === 'documents' && workspace?.documents ? (
                                <DocumentPicker workspaceKey={workspaceKey} selected={selected}
                                    onToggle={(id, title) => setSelected((current) => {
                                        const next = new Map(current);
                                        if (next.has(id)) next.delete(id);
                                        else next.set(id, title);
                                        return next;
                                    })} />
                            ) : null}
                        </>
                    )}
                </fieldset>

                <div>
                    <label htmlFor="chat-link-lifetime" className={LABEL_CLASS}>Expires after</label>
                    <select id="chat-link-lifetime" className={FIELD_CLASS}
                        value={lifetime === null ? 'never' : String(lifetime)}
                        onChange={(event) => setLifetime(event.target.value === 'never' ? null : Number(event.target.value))}>
                        {CHAT_LINK_LIFETIMES.map((item) => (
                            <option key={item.label} value={item.value === null ? 'never' : item.value}>{item.label}</option>
                        ))}
                    </select>
                </div>

                {audienceNote ? (
                    <p className="rounded-xl bg-warn-soft p-3 text-sm text-text-1">{audienceNote}</p>
                ) : null}
                {error ? (
                    <div role="alert" className="rounded-xl border border-danger/30 bg-danger-soft p-3 text-sm text-danger">{error}</div>
                ) : null}
            </div>
        </Modal>
    );
}

function WorkspacePicker({
    owner,
    workspaces,
    value,
    onChange,
    onFoundGroups,
}: {
    owner: ChatLinkOwner;
    workspaces: ChatLinkWorkspaceOption[];
    value: string;
    onChange: (key: string) => void;
    onFoundGroups: (groups: ChatLinkWorkspaceOption[]) => void;
}) {
    const [query, setQuery] = useState('');
    const [searching, setSearching] = useState(false);
    const [notice, setNotice] = useState<string | null>(null);

    const findGroups = async () => {
        const text = query.trim();
        if (!text) return;
        setSearching(true);
        setNotice(null);
        try {
            const { groups } = await searchChatLinkGroups(text);
            onFoundGroups(groups);
            if (groups[0]) onChange(chatLinkWorkspaceKey(groups[0]));
            setNotice(groups.length ? null : 'No group has that name.');
        } catch (failure) {
            setNotice(failure instanceof Error ? failure.message : 'Could not search groups.');
        } finally {
            setSearching(false);
        }
    };

    return (
        <div className="space-y-2">
            {workspaces.length === 1 && owner.kind !== 'global' ? (
                <p className="text-sm text-text-2">Workspace: <span className="font-medium text-text-1">{workspaces[0].display_name}</span></p>
            ) : workspaces.length > 0 ? (
                <div>
                    <label htmlFor="chat-link-workspace" className={LABEL_CLASS}>Workspace</label>
                    <select id="chat-link-workspace" className={FIELD_CLASS} value={value} onChange={(event) => onChange(event.target.value)}>
                        {!workspaces.some((item) => chatLinkWorkspaceKey(item) === value) ? <option value="">Choose a workspace</option> : null}
                        {workspaces.map((item) => (
                            <option key={chatLinkWorkspaceKey(item)} value={chatLinkWorkspaceKey(item)}>
                                {item.display_name} · {item.kind === 'group' ? 'Group (whole group)' : capitalize(item.kind)}
                            </option>
                        ))}
                    </select>
                </div>
            ) : null}
            {owner.kind === 'global' ? (
                <div>
                    <label htmlFor="chat-link-group-search" className={LABEL_CLASS}>Or find a group</label>
                    <div className="mt-1 flex gap-2">
                        <input id="chat-link-group-search" type="search" value={query} placeholder="Group name"
                            onChange={(event) => setQuery(event.target.value)}
                            onKeyDown={(event) => {
                                if (event.key === 'Enter') {
                                    event.preventDefault();
                                    void findGroups();
                                }
                            }}
                            className="min-w-0 flex-1 rounded-xl border border-edge bg-surface-1 px-3 py-2 text-sm text-text-1 focus:border-accent focus:outline-none" />
                        <GlassButton size="sm" variant="subtle" disabled={searching || !query.trim()} onClick={() => void findGroups()}>
                            {searching ? <Loader2 size={14} className="animate-spin" /> : <Search size={14} />}
                            Find
                        </GlassButton>
                    </div>
                    <p className="mt-1 text-xs text-text-3">
                        A global link uses a whole group, since you may not see its documents. Only the group's members can open it.
                    </p>
                    {notice ? <p role="status" className="mt-1 text-xs text-text-2">{notice}</p> : null}
                </div>
            ) : null}
        </div>
    );
}

function DocumentPicker({
    workspaceKey,
    selected,
    onToggle,
}: {
    workspaceKey: string;
    selected: Map<string, string>;
    onToggle: (id: string, title: string) => void;
}) {
    const [query, setQuery] = useState('');
    const [items, setItems] = useState<{ id: string; title: string }[]>([]);
    const [next, setNext] = useState<number | null>(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        if (!workspaceKey) return;
        const controller = new AbortController();
        const timer = window.setTimeout(() => {
            setLoading(true);
            setError(null);
            fetchDocumentSources({ workspace: workspaceKey, query: query.trim() || undefined, source_offset: 0 }, controller.signal)
                .then((page) => {
                    setItems(page.documents.map(({ document }) => ({
                        id: String(document.id ?? document.document_id ?? ''),
                        title: String(document.title || document.file_name || 'Untitled'),
                    })).filter((item) => item.id));
                    setNext(page.source_next);
                })
                .catch((failure: unknown) => {
                    if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load documents.');
                })
                .finally(() => {
                    if (!controller.signal.aborted) setLoading(false);
                });
        }, query ? 300 : 0);
        return () => {
            controller.abort();
            window.clearTimeout(timer);
        };
    }, [workspaceKey, query]);

    const loadMore = async () => {
        if (next === null) return;
        setLoading(true);
        try {
            const page = await fetchDocumentSources({ workspace: workspaceKey, query: query.trim() || undefined, source_offset: next });
            setItems((current) => [...current, ...page.documents.map(({ document }) => ({
                id: String(document.id ?? document.document_id ?? ''),
                title: String(document.title || document.file_name || 'Untitled'),
            })).filter((item) => item.id && !current.some((existing) => existing.id === item.id))]);
            setNext(page.source_next);
        } catch (failure) {
            setError(failure instanceof Error ? failure.message : 'Could not load more documents.');
        } finally {
            setLoading(false);
        }
    };

    // Documents chosen elsewhere (from the document list) stay listed even when a search hides them.
    const chosenOutsideResults = [...selected.entries()]
        .filter(([id]) => !items.some((item) => item.id === id))
        .map(([id, title]) => ({ id, title }));
    const rows = [...chosenOutsideResults, ...items];

    return (
        <div className="space-y-2">
            <div className="relative">
                <Search size={14} className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-text-3" />
                <input type="search" value={query} onChange={(event) => setQuery(event.target.value)}
                    placeholder="Search documents" aria-label="Search documents"
                    className="w-full rounded-xl border border-edge bg-surface-1 py-2 pr-3 pl-8 text-sm text-text-1 focus:border-accent focus:outline-none" />
            </div>
            <div className="max-h-64 overflow-y-auto rounded-xl border border-edge">
                {rows.length === 0 && !loading ? (
                    <p className="p-3 text-sm text-text-3">{query ? 'No documents match.' : 'This workspace has no documents.'}</p>
                ) : (
                    <ul className="divide-y divide-edge">
                        {rows.map((item) => (
                            <li key={item.id}>
                                <label className="flex cursor-pointer items-center gap-2 px-3 py-2 text-sm text-text-1 hover:bg-surface-2">
                                    <input type="checkbox" checked={selected.has(item.id)}
                                        disabled={!selected.has(item.id) && selected.size >= MAX_DOCUMENTS}
                                        onChange={() => onToggle(item.id, item.title)} className="accent-[var(--accent)]" />
                                    <span className="min-w-0 truncate">{item.title}</span>
                                </label>
                            </li>
                        ))}
                    </ul>
                )}
                {loading ? (
                    <p className="flex items-center gap-2 p-3 text-xs text-text-3"><Loader2 size={13} className="animate-spin" />Loading documents</p>
                ) : null}
            </div>
            <div className="flex items-center justify-between text-xs text-text-3">
                <span>{selected.size} of up to {MAX_DOCUMENTS} chosen</span>
                {next !== null && !loading ? (
                    <button type="button" onClick={() => void loadMore()} className="text-accent hover:underline">Load more</button>
                ) : null}
            </div>
            {error ? <p role="alert" className="text-xs text-danger">{error}</p> : null}
        </div>
    );
}
