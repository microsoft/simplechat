// DocumentsSection.tsx
// Hosts the documents explorer inside the personal workspace.
//
// Thin on purpose: the explorer owns its own command bar, rail, status bar and internal
// scrolling, so the only thing left for this section is the sentence explaining where these
// files can come from.
//
// The group section also offers the content screening controls personal documents have, to the
// members the context's `screening_management` hint names: the screening routes' own authorization.
//
// Older documents are updated in the explorer itself (its notice offers the update to the viewers the
// server allows), so no section sends anyone to the classic interface for it.

import { useCallback, useMemo, useState } from 'react';
import { FolderSync } from 'lucide-react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { DocumentExplorer } from '../../components/documents/DocumentExplorer';
import { GroupSaveRequestsPanel } from '../../components/documents/GroupSaveRequestsPanel';
import { ArtifactSaveModeSelect } from '../../components/settings/ArtifactSaveModeChoice';
import { ScreeningWorkspaceControls } from '../../components/screening/ScreeningWorkspaceControls';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { createGroupDocumentReader, createPublicDocumentReader } from '../../lib/documentReadAdapter';
import { createGroupDocumentOperations, createPublicDocumentOperations } from '../../lib/documentOperations';
import { createDocumentCollaboration, createPublicDocumentCollaboration } from '../../lib/documentCollaboration';
import type { GroupWorkspaceContext, PublicWorkspaceContext } from '../../lib/workspaceContext';
import type { DocumentSourceScope } from '../../lib/documentSourceSelection';
import { documentDisplayName, documentId } from '../../lib/documentExplorer';
import type { WorkspaceDocument } from '../../lib/types';
import { readGroupDocumentTarget } from '../../lib/groupWorkspaceNavigation';
import { chatLinkDraftState } from './LinksSection';

/** Create link on the document list: open this workspace's Links section with the selection chosen. */
function useCreateLinkHandler(linksPath: string | undefined, scope: DocumentSourceScope) {
    const navigate = useNavigate();
    const scopeKey = scope.kind === 'personal' ? 'personal' : `${scope.kind}:${scope.id}`;
    const handler = useCallback((documents: WorkspaceDocument[]) => {
        if (!linksPath) return;
        navigate(linksPath, {
            state: chatLinkDraftState({
                documents: {
                    scope,
                    items: documents.map((document) => ({
                        id: documentId(document),
                        title: documentDisplayName(document).primary,
                    })).filter((item) => item.id),
                },
            }),
        });
        // The scope is identified by scopeKey; the object is rebuilt on every render.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [linksPath, navigate, scopeKey]);
    return linksPath ? handler : undefined;
}

export function GroupDocumentsSection({
    context, interactionDisabled, onDirtyChange, onBusyChange,
    linkedDocumentId, linkedDocumentError, onClearLinkedDocument, linksPath,
}: {
    context: GroupWorkspaceContext;
    interactionDisabled: boolean;
    onDirtyChange: (dirty: boolean) => void;
    onBusyChange: (busy: boolean) => void;
    linkedDocumentId?: string | null;
    linkedDocumentError?: string | null;
    onClearLinkedDocument?: () => void;
    /** This group's Links section, when the viewer may create links; enables Create link. */
    linksPath?: string;
}) {
    const onCreateLink = useCreateLinkHandler(linksPath, { kind: 'group', id: context.scope.id });
    const reader = useMemo(() => createGroupDocumentReader(
        context.scope.id, context.workspace.name, context.document_queries,
    ), [context.scope.id, context.workspace.name, context.document_queries]);
    const operations = useMemo(() => createGroupDocumentOperations(
        { kind: 'group', id: context.scope.id, name: context.workspace.name }, context.document_management,
    ), [context.scope.id, context.workspace.name, context.document_management]);
    const collaboration = useMemo(() => createDocumentCollaboration(
        { kind: 'group', id: context.scope.id, name: context.workspace.name }, context.document_collaboration,
    ), [context.scope.id, context.workspace.name, context.document_collaboration]);
    const canChange = [...operations.supported].some((operation) => operation !== 'download');
    // The screening routes' own authorization, published with the context, so the controls are
    // offered to exactly the members the server accepts -- as personal offers them to the owner.
    const screeningOperations = context.screening_management?.operations;
    // A decision made above the list changes what the list holds, so the list is read again.
    const [decisions, setDecisions] = useState(0);
    const onDecided = useCallback(() => setDecisions((count) => count + 1), []);
    const canManageScreening = Array.isArray(screeningOperations) && screeningOperations.includes('manage');

    return (
        <div className="flex h-full min-h-0 flex-col gap-2">
            <div className="shrink-0">
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <h2 className="text-base font-semibold text-text-1">Documents</h2>
                    {canManageScreening ? (
                        <ScreeningWorkspaceControls scope={{ scope_type: 'group', scope_id: context.scope.id }}
                            disabled={interactionDisabled} compact />
                    ) : null}
                </div>
                <p className="mt-0.5 text-sm text-text-3">{canChange
                    ? 'Manage group files. Each action follows current document permissions.'
                    : 'Read-only browsing for this group.'}</p>
            </div>
            <GroupSaveRequestsPanel groupId={context.scope.id} disabled={interactionDisabled} onDecided={onDecided} />
            <div className="min-h-0 flex-1">
                <DocumentExplorer key={decisions} reader={reader} operations={operations} collaboration={collaboration}
                    canChat={context.document_permissions.can_chat}
                    interactionDisabled={interactionDisabled} workspaceStatus={context.status}
                    onDirtyChange={onDirtyChange} onBusyChange={onBusyChange}
                    linkedDocumentId={linkedDocumentId} linkedDocumentError={linkedDocumentError}
                    onClearLinkedDocument={onClearLinkedDocument} onCreateLink={onCreateLink} />
            </div>
        </div>
    );
}

export function PublicDocumentsSection({
    context, interactionDisabled, onDirtyChange, onBusyChange,
    linkedDocumentId, linkedDocumentError, onClearLinkedDocument, linksPath,
}: {
    context: PublicWorkspaceContext;
    interactionDisabled: boolean;
    onDirtyChange: (dirty: boolean) => void;
    onBusyChange: (busy: boolean) => void;
    linkedDocumentId?: string | null;
    linkedDocumentError?: string | null;
    onClearLinkedDocument?: () => void;
    /** This public workspace's Links section, when the viewer may create links; enables Create link. */
    linksPath?: string;
}) {
    const onCreateLink = useCreateLinkHandler(linksPath, { kind: 'public', id: context.scope.id });
    const reader = useMemo(() => createPublicDocumentReader(
        context.scope.id, context.workspace.name, context.document_queries,
    ), [context.scope.id, context.workspace.name, context.document_queries]);
    const operations = useMemo(() => createPublicDocumentOperations(
        { kind: 'public', id: context.scope.id, name: context.workspace.name }, context.document_management,
    ), [context.scope.id, context.workspace.name, context.document_management]);
    const collaboration = useMemo(() => createPublicDocumentCollaboration(
        { kind: 'public', id: context.scope.id, name: context.workspace.name }, context.document_collaboration,
    ), [context.scope.id, context.workspace.name, context.document_collaboration]);
    const canChange = [...operations.supported].some((operation) => operation !== 'download');

    return (
        <div className="flex h-full min-h-0 flex-col gap-2">
            <div className="shrink-0">
                <h2 className="text-base font-semibold text-text-1">Documents</h2>
                <p className="mt-0.5 text-sm text-text-3">{canChange
                    ? 'Manage public files. Each action follows current document permissions.'
                    : 'Read-only browsing for this public workspace.'}</p>
            </div>
            <div className="min-h-0 flex-1">
                <DocumentExplorer reader={reader} operations={operations} collaboration={collaboration}
                    canChat={context.document_permissions.can_chat}
                    interactionDisabled={interactionDisabled} workspaceStatus={context.status}
                    onDirtyChange={onDirtyChange} onBusyChange={onBusyChange}
                    linkedDocumentId={linkedDocumentId} linkedDocumentError={linkedDocumentError}
                    onClearLinkedDocument={onClearLinkedDocument} onCreateLink={onCreateLink} />
            </div>
        </div>
    );
}

export function DocumentsSection({ syncEnabled, linksPath }: { syncEnabled: boolean; linksPath?: string }) {
    const userId = useBootstrapStore((state) => state.data?.user.id);
    const onCreateLink = useCreateLinkHandler(linksPath, { kind: 'personal' });
    const navigate = useNavigate();
    const location = useLocation();
    // "Saved to workspace" on a file in chat opens the document here.
    const linked = useMemo(() => readGroupDocumentTarget(location.search), [location.search]);
    const clearLinked = useCallback(() => {
        const params = new URLSearchParams(location.search);
        params.delete('document_id');
        navigate(`${location.pathname}${params.size ? `?${params}` : ''}`, { replace: true });
    }, [location.pathname, location.search, navigate]);
    return (
        <div className="flex h-full min-h-0 flex-col gap-2">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
                <div className="min-w-0">
                    <h2 className="text-base font-semibold text-text-1">Documents</h2>
                    <p className="mt-0.5 text-sm text-text-3">
                        Your files and the charts, diagrams, images and maps you saved, ready to use in chat.
                        They are private to you unless you share them.
                    </p>
                </div>

                <ArtifactSaveModeSelect />

                {userId ? <ScreeningWorkspaceControls scope={{ scope_type: 'personal', scope_id: userId }} /> : null}

                {syncEnabled ? (
                    <p className="text-xs text-text-3">
                        Documents can also arrive automatically from a{' '}
                        <Link to="/workspace/sync" className="text-accent hover:underline">
                            file source
                        </Link>
                        .
                    </p>
                ) : (
                    <p className="flex items-center gap-1.5 text-xs text-text-3">
                        <FolderSync size={13} />
                        File sync is not enabled for your account, so documents can only be
                        added by uploading them.
                    </p>
                )}
            </div>

            <div className="min-h-0 flex-1">
                <DocumentExplorer onCreateLink={onCreateLink} linkedDocumentId={linked.id}
                    linkedDocumentError={linked.error} onClearLinkedDocument={clearLinked} />
            </div>
        </div>
    );
}
