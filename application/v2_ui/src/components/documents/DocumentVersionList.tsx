// DocumentVersionList.tsx
// Every version of one document, newest first.
//
// The documents list opens it under a row, and the details pane opens it in its Versions
// section. With receipts on, each version also shows who brought it in, how, its size and
// its SHA-256 hash.

import { useEffect, useState } from 'react';
import type { WorkspaceDocument } from '../../lib/types';
import {
    documentSelectionReason, groupDocumentOrigin, type DocumentReadAdapter,
} from '../../lib/documentReadAdapter';
import {
    documentDate, documentDisplayName, documentId, formatAbsoluteDate, formatFileSize,
} from '../../lib/documentExplorer';
import {
    readVersionReceipt, versionArrivalLabel, versionReceivedAt,
} from '../../lib/documentVersionReceipt';
import { CopyButton } from '../admin/CopyValue';
import { GlassButton } from '../ui/primitives';
import { errorMessage } from '../workspace/useSectionResource';
import { DocumentStatusBadge } from './documentPresentation';

function VersionReceipt({ version, reader }: { version: WorkspaceDocument; reader: DocumentReadAdapter }) {
    const receipt = readVersionReceipt(version.version_receipt);
    if (!receipt && documentSelectionReason(version, reader.scope)) {
        return <p className="text-text-3">The hash is hidden until this version is available.</p>;
    }
    const size = receipt?.size_bytes ?? version.file_size;
    return (
        <dl className="grid grid-cols-[5.5rem_1fr] gap-x-2 gap-y-0.5 text-text-3">
            <dt>Added by</dt>
            <dd className="min-w-0 break-words text-text-2">{receipt?.received_by_display_name ?? 'Not recorded'}</dd>
            <dt>How</dt>
            <dd className="text-text-2">{versionArrivalLabel(receipt)}</dd>
            <dt>Size</dt>
            <dd className="text-text-2">{size === 0 ? '0 B' : formatFileSize(size)}</dd>
            <dt>SHA-256</dt>
            <dd className="flex min-w-0 items-start gap-1 text-text-2">
                {receipt?.sha256 ? <>
                    <code className="min-w-0 font-mono break-all select-all">{receipt.sha256}</code>
                    <CopyButton value={receipt.sha256} label={`SHA-256 hash of version ${version.version ?? ''}`.trim()} />
                </> : 'Not recorded'}
            </dd>
        </dl>
    );
}

export function DocumentVersionList({
    document, reader, enabled = true, showReceipts,
}: {
    document: WorkspaceDocument;
    reader: DocumentReadAdapter;
    enabled?: boolean;
    showReceipts: boolean;
}) {
    const [versions, setVersions] = useState<WorkspaceDocument[] | null>(null);
    const [error, setError] = useState('');
    const [retry, setRetry] = useState(0);
    const id = documentId(document);

    useEffect(() => {
        if (!enabled) return;
        const controller = new AbortController();
        setVersions(null);
        setError('');
        void reader.versions(id, controller.signal).then((response) => {
            if (!controller.signal.aborted) setVersions(response.versions ?? []);
        }).catch((cause: unknown) => {
            if (!controller.signal.aborted) setError(errorMessage(cause, 'Could not load version history.'));
        });
        return () => controller.abort();
    }, [id, reader, enabled, retry]);

    if (error) {
        return (
            <div role="alert" className="mt-2 space-y-2 text-xs text-danger">
                <p>{error}</p>
                <GlassButton size="sm" disabled={!enabled} onClick={() => setRetry((value) => value + 1)}>Retry version history</GlassButton>
            </div>
        );
    }
    if (versions === null) {
        return <p role="status" className="mt-2 text-xs text-text-3">Loading version history...</p>;
    }
    if (versions.length === 0) {
        return <p className="mt-2 text-xs text-text-3">No accessible versions were returned.</p>;
    }
    return (
        <ul className="mt-2 divide-y divide-edge">
            {versions.map((version) => {
                const received = showReceipts ? versionReceivedAt(readVersionReceipt(version.version_receipt)) : null;
                return (
                    <li key={documentId(version)} className="space-y-1 py-2 text-xs">
                        <p className="break-words font-medium text-text-1">
                            Version {version.version ?? 'not recorded'}{version.is_current_version ? ' (current)' : ''}
                        </p>
                        <p className="break-words text-text-2">{documentDisplayName(version).primary}</p>
                        <p className="text-text-3">{formatAbsoluteDate(received ?? documentDate(version))}</p>
                        {reader.scope.kind === 'group' ? <p className="text-text-3">{groupDocumentOrigin(version, reader.scope.id)}</p> : null}
                        <DocumentStatusBadge document={version} />
                        {showReceipts ? <VersionReceipt version={version} reader={reader} /> : null}
                    </li>
                );
            })}
        </ul>
    );
}
