// VersionsTab.tsx
// Which version everyone is reading, whether another is being built, and, for the people who run
// the workspace, the versions before it.

import {
    knowledgeGraphSourceSummary, type KnowledgeGraphClient, type KnowledgeGraphStatus, type KnowledgeGraphVersionStatus,
} from '../../lib/knowledgeGraph';
import { formatFileSize } from '../../lib/documentExplorer';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { Pill, SectionError, SectionSkeleton } from '../workspace/primitives';
import { useGraphRead } from './useKnowledgeGraph';

const VERSION_STATUS: Record<KnowledgeGraphVersionStatus, { label: string; tone: 'ok' | 'warn' | 'danger' | 'neutral' }> = {
    published: { label: 'Published', tone: 'ok' },
    building: { label: 'Building', tone: 'warn' },
    superseded: { label: 'Replaced', tone: 'neutral' },
    failed: { label: 'Failed', tone: 'danger' },
};

function when(value: string | null): string {
    return value ? new Date(value).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : 'Not recorded';
}

export function BuildProgress({ status }: { status: KnowledgeGraphStatus }) {
    if (status.building_version === null) return null;
    const { build } = status;
    const done = build ? build.completed_documents + build.failed_documents : 0;
    const percent = build && build.total_documents ? Math.min(100, Math.round((done / build.total_documents) * 100)) : 0;
    return (
        <div className="space-y-1.5">
            <p className="text-xs text-text-2">
                Building version {status.building_version}
                {build ? `: ${done.toLocaleString()} of ${build.total_documents.toLocaleString()} files read` : ''}
                {build?.failed_documents ? `, ${build.failed_documents.toLocaleString()} failed` : ''}.
                {status.published_version !== null ? ` Version ${status.published_version} stays in use until it's ready.` : ''}
            </p>
            {build ? (
                <div role="progressbar" aria-label={`Building version ${status.building_version}`} aria-valuemin={0} aria-valuemax={100}
                    aria-valuenow={percent} className="h-1.5 max-w-sm overflow-hidden rounded-full bg-surface-sunken">
                    <div className="h-full rounded-full bg-accent" style={{ width: `${percent}%` }} />
                </div>
            ) : null}
        </div>
    );
}

export function VersionsTab({ client, status, canSeeVersions }: {
    client: KnowledgeGraphClient;
    status: KnowledgeGraphStatus;
    canSeeVersions: boolean;
}) {
    const versions = useGraphRead(canSeeVersions ? client.versions : null,
        `${status.published_version}:${status.building_version}`, "The versions couldn't be loaded.");
    const heldBesideDocuments = knowledgeGraphSourceSummary(status.sources);
    return (
        <div className="space-y-5">
            <section aria-label="In use now" className="space-y-2">
                <h3 className="text-sm font-semibold text-text-1">In use now</h3>
                <GlassPanel elevation="flat" className="space-y-3 p-4">
                    {status.published_version === null ? <p className="text-sm text-text-2">No version has been published yet.</p> : (
                        <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-5">
                            {[
                                ['Version', String(status.published_version)],
                                ['Nodes', status.node_count.toLocaleString()],
                                ['Relationships', status.edge_count.toLocaleString()],
                                ...(status.size_bytes === null ? [] : [['Size', formatFileSize(status.size_bytes)]]),
                                ['Published', when(status.published_at)],
                            ].map(([term, value]) => (
                                <div key={term}><dt className="text-xs text-text-3">{term}</dt><dd className="text-text-1">{value}</dd></div>
                            ))}
                        </dl>
                    )}
                    {heldBesideDocuments ? <p className="text-xs text-text-2">Besides documents it holds {heldBesideDocuments}.</p> : null}
                    <BuildProgress status={status} />
                    {status.status === 'queued' ? <p className="text-xs text-text-2">Changes are waiting to be read into the next version.</p> : null}
                    {status.status === 'failed' ? <p className="text-xs text-warn">The last build failed. A new one starts when a file changes.</p> : null}
                </GlassPanel>
            </section>
            {canSeeVersions ? (
                <section aria-label="Version history" className="space-y-2">
                    <h3 className="text-sm font-semibold text-text-1">Version history</h3>
                    {versions.error ? <SectionError message={versions.error}
                        action={<GlassButton size="sm" onClick={versions.retry}>Retry versions</GlassButton>} /> : null}
                    {!versions.data && versions.loading ? <SectionSkeleton rows={2} /> : null}
                    {versions.data && !versions.data.length ? <p className="text-sm text-text-3">No versions yet.</p> : null}
                    <ul className="space-y-2">
                        {versions.data?.map((version) => {
                            const view = VERSION_STATUS[version.status];
                            const excluded = version.excluded_document_ids.length;
                            return (
                                <li key={version.id}>
                                    <GlassPanel elevation="flat" className="space-y-1 p-3">
                                        <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-text-1">
                                            Version {version.version}<Pill tone={view.tone}>{view.label}</Pill>
                                        </p>
                                        <p className="text-xs text-text-3">
                                            {version.status === 'building' ? `Started ${when(version.started_at)}`
                                                : version.status === 'failed' ? `Started ${when(version.started_at)} and wasn't published`
                                                    : `Published ${when(version.published_at)} · ${version.node_count.toLocaleString()} nodes · ${version.edge_count.toLocaleString()} relationships${version.size_bytes === null ? '' : ` · ${formatFileSize(version.size_bytes)}`}`}
                                        </p>
                                        {excluded ? <p className="text-xs text-warn">
                                            {excluded === 1 ? "1 item couldn't be read and was left out." : `${excluded.toLocaleString()} items couldn't be read and were left out.`}
                                        </p> : null}
                                    </GlassPanel>
                                </li>
                            );
                        })}
                    </ul>
                </section>
            ) : <p className="text-xs text-text-3">The version history is shown to the people who manage this workspace.</p>}
        </div>
    );
}
