// PublicWorkspacePage.tsx
//
// The V2 public workspace surface. It mirrors GroupWorkspacePage but is deliberately simpler:
// there is no activate/reconcile handshake, because every read and every operation carries the
// workspace id in its immutable path. PUBLIC_WORKSPACES.setActive is fired only as a non-blocking
// courtesy that keeps the classic surface and chat scoping in step -- it never gates a read,
// navigation, or a document operation. From M3B the explorer can mutate documents, so the page
// tracks the explorer's dirty/busy state to warn before leaving with unsaved edits, but that
// state is never allowed to gate setActive.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useBlocker, useLocation, useNavigate, useParams } from 'react-router-dom';
import { Globe, LayoutGrid, Loader2, Lock } from 'lucide-react';
import { PageHeader } from '../components/layout/PageHeader';
import { EmptyState, GlassButton, Skeleton } from '../components/ui/primitives';
import { PublicWorkspacePicker } from '../components/workspace/PublicWorkspacePicker';
import { WorkspaceLeavePrompt } from '../components/workspace/WorkspaceEditorFrame';
import { SharedWorkspaceOverview } from '../components/workspace/SharedWorkspaceOverview';
import { WorkspaceShell } from '../components/workspace/WorkspaceShell';
import { Pill } from '../components/workspace/primitives';
import {
    PUBLIC_GROUP_BLURBS, PUBLIC_SECTION_BLURBS, PUBLIC_STATUS_LABELS, publicWorkspaceDocumentPath, publicWorkspacePath,
    isPublicManageSection, isPublicWorkspaceSection, readPublicDocumentTarget,
} from '../lib/publicWorkspaceNavigation';
import { withDevKnowledgeGraphSection } from '../lib/knowledgeGraphSource';
import { PUBLIC_WORKSPACE_SECTION_IDS } from '../lib/workspaceContext';
import { usePublicWorkspaceLabels } from '../lib/publicWorkspaceLabels';
import { resolveWorkspaceSections } from '../lib/workspaceSections';
import { PUBLIC_WORKSPACES } from '../lib/workspaces';
import { useBootstrapStore } from '../stores/bootstrapStore';
import { usePublicWorkspaceStore, PublicWorkspaceRequestSuperseded } from '../stores/publicWorkspaceStore';
import { WORKSPACE_SECTIONS_BY_ID } from './workspace/sections';
import { PUBLIC_MANAGE_SECTIONS } from './workspace/publicManageSections';
import { PUBLIC_SHARING_SECTIONS } from './workspace/sharingSections';
import { PUBLIC_KNOWLEDGE_GRAPH_SECTION } from './workspace/knowledgeGraphSections';
import { KnowledgeGraphSection } from './workspace/KnowledgeGraphSection';
import { LinksSection } from './workspace/LinksSection';
import { isWorkspaceOptionalSection, isWorkspaceSharingSection } from '../lib/groupWorkspaceNavigation';
import { PublicDocumentsSection } from './workspace/DocumentsSection';
import { PublicTagsSection } from './workspace/TagsSection';
import { PublicPromptsSection } from './workspace/PromptsSection';
import { PublicIdentitiesSection } from './workspace/GroupIdentitiesSection';
import { PublicFileSourcesSection } from './workspace/GroupFileSourcesSection';
import { PublicMembersSection } from './workspace/PublicMembersSection';
import { PublicSettingsSection } from './workspace/PublicSettingsSection';
import { PublicActivitySection } from './workspace/PublicActivitySection';
import { PublicStatisticsSection } from './workspace/PublicStatisticsSection';
import { createPublicSettingsAdapter } from '../lib/publicSettings';

export function PublicWorkspacePage() {
    const { workspaceId, section, resourceId } = useParams<{ workspaceId?: string; section?: string; resourceId?: string }>();
    const navigate = useNavigate();
    const location = useLocation();
    const linkedDocument = useMemo(() => readPublicDocumentTarget(location.search), [location.search]);
    const hasDocumentLink = Boolean(linkedDocument.id || linkedDocument.error);
    const bootstrap = useBootstrapStore((state) => state.data);
    const state = usePublicWorkspaceStore();
    const viewerId = bootstrap?.user?.id;
    const enabled = Boolean(bootstrap?.features?.enable_public_workspaces);
    const labels = usePublicWorkspaceLabels();
    const activeWorkspaceId = bootstrap?.scope?.active_public_workspace_id;
    const [notice, setNotice] = useState('');
    const [retry, setRetry] = useState(0);
    const [pickerVersion, setPickerVersion] = useState(0);
    const [logoFailed, setLogoFailed] = useState(false);
    const [dirty, setDirty] = useState(false);
    const [resourceBusy, setResourceBusy] = useState(false);
    const dirtyRef = useRef(false);
    const busyRef = useRef(false);
    const initialization = useRef<{ key: string; promise: Promise<unknown> } | null>(null);
    dirtyRef.current = dirty;
    busyRef.current = resourceBusy;
    // The explorer reports busy/dirty for the M3B management operations. These gate only the
    // leave-blocker and the beforeunload warning, never setActive, reads, or the operations.
    const reportDocumentDirty = useCallback((value: boolean) => { dirtyRef.current = value; setDirty(value); }, []);
    const reportDocumentBusy = useCallback((value: boolean) => { busyRef.current = value; setResourceBusy(value); }, []);

    const blocker = useBlocker(({ currentLocation, nextLocation }) =>
        (dirtyRef.current || busyRef.current)
        && (currentLocation.pathname !== nextLocation.pathname || currentLocation.search !== nextLocation.search));

    useEffect(() => {
        if (!workspaceId && !hasDocumentLink && enabled && activeWorkspaceId) {
            navigate(`${publicWorkspacePath(activeWorkspaceId)}${location.search}`, { replace: true });
        }
        if (workspaceId && !section && hasDocumentLink && enabled) {
            navigate(`${publicWorkspacePath(workspaceId, 'documents')}${location.search}`, { replace: true });
        }
    }, [workspaceId, enabled, activeWorkspaceId, section, location.search, navigate, hasDocumentLink]);

    // No public section has an item route, so a stray trailing segment opens the section itself
    // rather than leaving the reader on a URL that renders nothing it understands.
    useEffect(() => {
        if (!workspaceId || !section || !resourceId
            || !(isPublicWorkspaceSection(section) || isPublicManageSection(section) || isWorkspaceSharingSection(section)
                || isWorkspaceOptionalSection(section))) return;
        navigate(publicWorkspacePath(workspaceId, section), { replace: true });
    }, [workspaceId, section, resourceId, navigate]);

    useEffect(() => {
        if (!workspaceId || !viewerId || !enabled) {
            initialization.current = null;
            return;
        }
        const key = JSON.stringify([workspaceId, viewerId, retry]);
        const current = usePublicWorkspaceStore.getState();
        if (initialization.current?.key !== key) {
            setNotice('');
            const sameContext = current.context?.scope.id === workspaceId && current.context.viewer_id === viewerId;
            const promise = sameContext ? current.revalidate(workspaceId) : current.load(workspaceId);
            initialization.current = { key, promise };
        }
        let mounted = true;
        void initialization.current.promise.catch((cause: unknown) => {
            if (mounted && !(cause instanceof PublicWorkspaceRequestSuperseded)) {
                setNotice(usePublicWorkspaceStore.getState().error || 'Could not load this workspace. Please retry.');
            }
        });
        return () => { mounted = false; };
    }, [workspaceId, viewerId, enabled, retry]);

    const revalidate = useCallback(() => {
        const current = usePublicWorkspaceStore.getState();
        if (!workspaceId || !enabled || document.visibilityState !== 'visible'
            || current.loading || current.refreshing || current.context?.scope.id !== workspaceId) return;
        void current.revalidate(workspaceId).then(() => {
            if (!usePublicWorkspaceStore.getState().error) setNotice('');
        }).catch((cause: unknown) => {
            if (!(cause instanceof PublicWorkspaceRequestSuperseded)) {
                setNotice(usePublicWorkspaceStore.getState().error || 'Could not refresh this workspace.');
            }
        });
    }, [workspaceId, enabled]);
    useEffect(() => {
        window.addEventListener('focus', revalidate);
        document.addEventListener('visibilitychange', revalidate);
        return () => {
            window.removeEventListener('focus', revalidate);
            document.removeEventListener('visibilitychange', revalidate);
        };
    }, [revalidate]);

    // A successful profile or logo save re-reads the context so the header and picker follow the new
    // name, colour and logo. Unlike the focus revalidate this doesn't wait for the page to be visible,
    // because it fires from inside the just-finished save; the Settings section keeps its own drafts,
    // so this refresh can never wipe an edit.
    const refreshContextNow = useCallback(() => {
        const current = usePublicWorkspaceStore.getState();
        if (!workspaceId || !enabled || current.loading || current.refreshing
            || current.context?.scope.id !== workspaceId) return;
        void current.revalidate(workspaceId).catch((cause: unknown) => {
            if (!(cause instanceof PublicWorkspaceRequestSuperseded)) {
                setNotice(usePublicWorkspaceStore.getState().error || 'Could not refresh this workspace.');
            }
        });
    }, [workspaceId, enabled]);

    const context = state.context && state.context.scope.id === workspaceId && state.context.viewer_id === viewerId ? state.context : null;
    const ready = context && !state.loading;
    const basePath = workspaceId ? publicWorkspacePath(workspaceId) : '/public';
    const sections = useMemo(() => PUBLIC_WORKSPACE_SECTION_IDS.map((id) => {
        const { label, icon, group } = WORKSPACE_SECTIONS_BY_ID[id];
        // Every public section renders natively -- documents, tags, prompts, and the connections
        // (identities and file sources) -- so none hands off to the classic surface.
        return { id, label, icon, group, blurb: PUBLIC_SECTION_BLURBS[id] };
    }), []);
    const resolved = useMemo(() => resolveWorkspaceSections(
        [...sections, PUBLIC_KNOWLEDGE_GRAPH_SECTION, ...PUBLIC_SHARING_SECTIONS, ...PUBLIC_MANAGE_SECTIONS],
        withDevKnowledgeGraphSection(context),
    ), [sections, context]);
    const selected = resolved.find((entry) => entry.section.id === section);
    // Where the document list's Create link goes, offered only to the workspace's owner and admins.
    const publicLinksPath = context?.sections.links?.enabled ? publicWorkspacePath(context.scope.id, 'links') : undefined;
    const nativeDocuments = Boolean(ready && section === 'documents' && !resourceId
        && selected?.enabled && context.document_permissions.can_view);
    const nativePrompts = Boolean(ready && section === 'prompts' && !resourceId && selected?.enabled);
    const nativeGraph = Boolean(ready && section === 'graph' && !resourceId && selected?.enabled);
    // The Manage group's Settings, Activity and Statistics sections (M10C) share one scoped client. It
    // is keyed on the workspace id ALONE, so a plain refocus (which reparses the context into a new
    // object) never rebuilds it and never discards the Settings section's open drafts; the freshest
    // settings_management hint reaches the section separately, so its controls still re-gate.
    const publicSettingsAdapter = useMemo(
        () => context ? createPublicSettingsAdapter(context.scope, context.settings_management) : null,
        // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on the workspace id only, on purpose
        [context?.scope.id],
    );

    useEffect(() => { setLogoFailed(false); }, [context?.scope.id, context?.workspace.logo_url]);
    useEffect(() => {
        setNotice('');
        setDirty(false);
        setResourceBusy(false);
    }, [viewerId]);

    useEffect(() => {
        if (!dirty && !resourceBusy) return;
        const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ''; };
        window.addEventListener('beforeunload', beforeUnload);
        return () => window.removeEventListener('beforeunload', beforeUnload);
    }, [dirty, resourceBusy]);

    const selectWorkspace = useCallback((id: string) => {
        setNotice('');
        // setActive is a courtesy for the classic surface and chat scoping. It is deliberately
        // fire-and-forget: navigation and reads target the id in the path, never this write.
        void PUBLIC_WORKSPACES.setActive(id).catch((cause: unknown) => {
            const detail = cause instanceof Error ? cause.message : 'setActive failed';
            console.warn(`${labels.singular} setActive did not complete: ${detail}`);
        });
        const params = new URLSearchParams(location.search);
        if (id !== workspaceId) {
            params.delete('document_id');
            params.delete('public_workspace_id');
            params.delete('group_id');
            params.delete('group_ids');
        }
        navigate(`${publicWorkspacePath(id, section)}${params.size ? `?${params}` : ''}`, { replace: !workspaceId });
    }, [location.search, navigate, section, workspaceId]);

    const clearDocumentLink = useCallback(() => {
        const params = new URLSearchParams(location.search);
        params.delete('document_id');
        params.delete('public_workspace_id');
        params.delete('group_id');
        params.delete('group_ids');
        navigate(`${location.pathname}${params.size ? `?${params}` : ''}`, { replace: true });
    }, [location.pathname, location.search, navigate]);

    // A deleted workspace is no longer the caller's: read the account's workspaces again so the picker
    // and the saved active workspace drop it, then return to the list. The Settings section has
    // already finished the DELETE, so the draft and busy flags are cleared first and the leave guard
    // never blocks the exit that delete caused. The picker reads its own list once, so it is remounted
    // to read it again, or the deleted workspace would stay selectable in it.
    const deletedWorkspace = useCallback(async () => {
        reportDocumentDirty(false);
        reportDocumentBusy(false);
        await useBootstrapStore.getState().refresh();
        setPickerVersion((version) => version + 1);
        navigate('/public', { replace: true });
        usePublicWorkspaceStore.getState().clear();
    }, [navigate, reportDocumentBusy, reportDocumentDirty]);

    const header = (
        <>
            <PageHeader title={labels.plural} description="Read-only shared knowledge published for everyone" leading={<Globe size={20} className="text-accent" />}
                actions={[{ id: 'directory', label: 'Public directory', icon: <LayoutGrid size={14} />,
                    variant: 'subtle', onClick: () => navigate('/public/directory') }]} />
            <div className="shrink-0 space-y-2 border-b border-edge px-2 py-2 md:space-y-3 md:px-4 md:py-3">
                <PublicWorkspacePicker key={`${viewerId}:${pickerVersion}`} value={state.pendingWorkspaceId ?? workspaceId}
                    selectedName={context?.workspace.name || bootstrap?.scope?.public_workspaces?.find((workspace) => workspace.id === workspaceId)?.name}
                    disabled={state.loading}
                    onSelect={(id) => selectWorkspace(id)} />
                {ready ? (
                    <div className="flex min-w-0 flex-wrap items-center gap-3">
                        <div className="flex h-9 w-9 shrink-0 items-center justify-center overflow-hidden rounded-lg border bg-surface-1"
                            style={{ borderColor: context.workspace.hero_color }}>
                            {context.workspace.logo_url && !logoFailed ? (
                                <img src={context.workspace.logo_url} alt="" className="h-full w-full object-contain" onError={() => setLogoFailed(true)} />
                            ) : <Globe size={18} className="text-text-2" />}
                        </div>
                        <div className="min-w-0 flex-1 basis-48">
                            <p className="break-words text-sm font-semibold text-text-1">{context.workspace.name}</p>
                            <p className="text-xs text-text-3">Read-only {labels.lower_singular}</p>
                        </div>
                        <Pill tone={context.status === 'active' ? 'neutral' : 'warn'}>Status: {PUBLIC_STATUS_LABELS[context.status]}</Pill>
                    </div>
                ) : null}
                {state.refreshing ? <p role="status" className="text-xs text-text-3">Refreshing workspace access...</p> : null}
            </div>
        </>
    );

    if (!enabled) return (
        <div className="flex h-full flex-col">
            <PageHeader title={labels.plural} />
            <div className="p-4"><EmptyState icon={<Lock size={28} />} title={`${labels.plural} are not enabled`}
                description={`Your administrator has not enabled ${labels.lower_plural} for this deployment.`} /></div>
        </div>
    );

    const error = notice || state.error;
    return (
        <WorkspaceShell header={header} basePath={basePath} sections={ready ? resolved : []} fullBleed={nativeDocuments || nativePrompts || nativeGraph}>
            {error ? <div role="alert" className="mb-4 space-y-2 rounded-xl border border-danger/30 bg-danger-soft p-3 text-sm text-danger">
                <p>{error}</p>
                <GlassButton size="sm" disabled={state.loading || state.refreshing} onClick={() => {
                    setNotice('');
                    setRetry((value) => value + 1);
                }}>Retry workspace details</GlassButton>
            </div> : null}
            {state.loading ? (
                <div role="status" className="space-y-3">
                    <p className="flex items-center gap-2 text-sm text-text-2"><Loader2 size={16} className="animate-spin" />Loading workspace details...</p>
                    <Skeleton className="h-20 w-full" /><Skeleton className="h-32 w-full" />
                </div>
            ) : !workspaceId ? (
                <EmptyState icon={<Globe size={28} />} title={`Choose a ${labels.lower_singular}`}
                    description={hasDocumentLink ? `A document link must include its explicit ${labels.lower_singular}. Choose one and open the document from that workspace.`
                        : `Select a ${labels.lower_singular} above to browse its published documents.`}
                    action={<GlassButton size="sm" variant="subtle" onClick={() => navigate('/public/directory')}><LayoutGrid size={14} />Browse the public directory</GlassButton>} />
            ) : ready ? (
                <div key={`${context.scope.id}:${section ?? 'overview'}`}
                    className={nativeDocuments || nativePrompts || nativeGraph ? 'flex min-h-0 flex-1 flex-col' : 'space-y-4'}>
                    {!section ? (
                        <>
                            <dl className="space-y-2 text-sm text-text-2">
                                <div><dt className="text-xs text-text-3">About this workspace</dt><dd className="break-words">{context.workspace.description || 'No description provided.'}</dd></div>
                                <div><dt className="text-xs text-text-3">Owner</dt><dd className="break-words">{context.workspace.owner.display_name || 'Owner information unavailable'}{context.workspace.owner.email ? ` · ${context.workspace.owner.email}` : ''}</dd></div>
                            </dl>
                            <SharedWorkspaceOverview context={context} basePath={basePath} resolved={resolved} suspended={state.refreshing}
                                groupBlurbs={PUBLIC_GROUP_BLURBS}
                                description={`Published documents and prompts for this ${labels.lower_singular}, and how it's connected and run. A locked section shows why it's unavailable to you.`} />
                        </>
                    ) : !selected ? <EmptyState icon={<LayoutGrid size={28} />} title="Section not found" description="Choose a section from this workspace's navigation." />
                        : !selected.enabled ? <EmptyState icon={<Lock size={28} />} title={`${selected.section.label} is not available`} description={selected.reason ?? undefined} />
                            : section === 'members' && !resourceId ? (
                                <PublicMembersSection workspaceId={context.scope.id} workspaceName={context.workspace.name}
                                    workspaceStatus={context.status}
                                    viewerId={context.viewer_id} interactionDisabled={false}
                                    onBusyChange={reportDocumentBusy} onAccessChanged={revalidate} />
                            )
                            : section === 'settings' && !resourceId && publicSettingsAdapter ? (
                                <PublicSettingsSection adapter={publicSettingsAdapter} management={context.settings_management}
                                    interactionDisabled={state.refreshing}
                                    onBusyChange={reportDocumentBusy} onDirtyChange={reportDocumentDirty}
                                    onAccessChanged={revalidate} onSaved={refreshContextNow}
                                    onDeleted={deletedWorkspace} />
                            )
                            : section === 'activity' && !resourceId && publicSettingsAdapter ? (
                                <PublicActivitySection adapter={publicSettingsAdapter} />
                            )
                            : section === 'statistics' && !resourceId && publicSettingsAdapter ? (
                                <PublicStatisticsSection adapter={publicSettingsAdapter} />
                            )
                            : section === 'links' && !resourceId ? (
                                <LinksSection owner={{ kind: 'public', id: context.scope.id }} />
                            )
                            : section === 'documents' && !resourceId ? (
                                context.document_permissions.can_view ? <PublicDocumentsSection context={context}
                                    interactionDisabled={false}
                                    onDirtyChange={reportDocumentDirty} onBusyChange={reportDocumentBusy}
                                    linkedDocumentId={linkedDocument.id} linkedDocumentError={linkedDocument.error}
                                    onClearLinkedDocument={clearDocumentLink} linksPath={publicLinksPath} />
                                    : <EmptyState icon={<Lock size={28} />} title="Documents are not available" description={`You do not have access to this ${labels.lower_singular}'s documents.`} />
                            ) : section === 'tags' && !resourceId ? (
                                context.document_permissions.can_view ? <PublicTagsSection context={context}
                                    interactionDisabled={state.refreshing}
                                    onDirtyChange={reportDocumentDirty} onBusyChange={reportDocumentBusy} />
                                    : <EmptyState icon={<Lock size={28} />} title="Tags are not available" description={`You do not have access to this ${labels.lower_singular}'s documents.`} />
                            ) : section === 'prompts' && !resourceId ? (
                                <div className="min-h-0 flex-1"><PublicPromptsSection context={context} /></div>
                            ) : section === 'identities' && !resourceId ? (
                                <PublicIdentitiesSection context={context} />
                            ) : section === 'sync' && !resourceId ? (
                                <PublicFileSourcesSection context={context} />
                            ) : nativeGraph ? (
                                <KnowledgeGraphSection scopeType="public" scopeId={context.scope.id}
                                    canSeeVersions={context.can_manage_workspace}
                                    documentHref={(id) => publicWorkspaceDocumentPath(context.scope.id, id)} />
                            ) : (
                                // Only a stray resource segment gets here, for the instant before the redirect
                                // above drops it and the section itself opens.
                                <div className="flex items-center justify-center gap-2 py-12 text-sm text-text-3" role="status" aria-live="polite">
                                    <Loader2 size={16} className="animate-spin" aria-hidden="true" />
                                    Opening the requested view...
                                </div>
                            )}
                </div>
            ) : !error ? <EmptyState title="Workspace details unavailable" description={`Select another ${labels.lower_singular} or refresh workspace details.`} /> : null}
            {blocker.state === 'blocked' ? <WorkspaceLeavePrompt
                saving={resourceBusy}
                onStay={() => blocker.reset()}
                onDiscard={() => {
                    setDirty(false);
                    blocker.proceed();
                }} /> : null}
        </WorkspaceShell>
    );
}
