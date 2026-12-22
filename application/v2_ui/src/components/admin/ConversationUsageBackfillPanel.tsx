// ConversationUsageBackfillPanel.tsx
// Progress of adding past conversations to the workspace conversation lists, and a button that
// asks for all history to be read again. The work itself runs in the background on the server.

import { useCallback, useEffect, useRef, useState } from 'react';
import { RotateCcw } from 'lucide-react';
import { ApiError, api } from '../../lib/apiClient';
import type { AdminField } from '../../lib/adminFields';
import { formatCount, formatTimestamp, humanizeStatus, type ToneText } from '../../lib/scaleFormat';
import { useFirstVisible } from '../../lib/useFirstVisible';
import { OpsButton, OpsHeading, OpsMessage, OpsPanel, OpsToolbar, Readout, ReadoutGrid, ReadoutSkeleton } from './OperationalReadouts';

const PATH = '/api/v2/admin/conversation-usage/backfill';

interface BackfillStatus {
    status: string;
    current_source?: string;
    started_at?: string | null;
    completed_at?: string | null;
    full_completed_at?: string | null;
    counts?: Record<string, number>;
}

export function ConversationUsageBackfillPanel({ field }: { field: AdminField }) {
    const containerRef = useRef<HTMLDivElement>(null);
    const seen = useFirstVisible(containerRef);
    const [status, setStatus] = useState<BackfillStatus | null>(null);
    const [loadedAt, setLoadedAt] = useState<number | null>(null);
    const [busy, setBusy] = useState<'read' | 'request' | null>(null);
    const [message, setMessage] = useState<ToneText | null>(null);

    const load = useCallback(async (request: boolean) => {
        setBusy(request ? 'request' : 'read');
        setMessage(null);
        try {
            setStatus(await (request ? api.post<BackfillStatus>(PATH) : api.get<BackfillStatus>(PATH)));
            setLoadedAt(Date.now());
            if (request) setMessage({ tone: 'ok', text: 'Requested. The background task starts within a few minutes.' });
        } catch (error) {
            setMessage(error instanceof ApiError && error.status === 404
                ? { tone: 'info', text: 'Save the setting above first. Progress appears here afterwards.' }
                : { tone: 'danger', text: error instanceof Error ? error.message : 'The progress could not be read.' });
        } finally {
            setBusy(null);
        }
    }, []);

    useEffect(() => { if (seen) void load(false); }, [seen, load]);

    return (
        <div ref={containerRef}>
            <OpsPanel testId="conversation-usage-backfill-panel">
                <OpsHeading label={field.label} help={field.help} />
                <OpsToolbar label="Past conversation actions" loadedAt={loadedAt} loading={busy === 'read'}
                    onRefresh={() => void load(false)} refreshLabel="Refresh progress">
                    <OpsButton icon={RotateCcw} busy={busy === 'request'}
                        disabled={busy !== null || !status || status.status === 'requested'}
                        onClick={() => void load(true)}>
                        Read all history again
                    </OpsButton>
                </OpsToolbar>
                <OpsMessage message={message} />
                {!status && busy === 'read' ? <ReadoutSkeleton rows={4} /> : null}
                {status ? (
                    <ReadoutGrid>
                        <Readout label="Status" value={humanizeStatus(status.status)} />
                        {status.current_source ? <Readout label="Reading" value={humanizeStatus(status.current_source)} /> : null}
                        <Readout label="Started" value={formatTimestamp(status.started_at)} />
                        <Readout label="All history last read" value={formatTimestamp(status.full_completed_at)} />
                        {Object.entries(status.counts ?? {}).map(([key, value]) => (
                            <Readout key={key} label={humanizeStatus(key)} value={formatCount(value)} />
                        ))}
                    </ReadoutGrid>
                ) : null}
            </OpsPanel>
        </div>
    );
}
