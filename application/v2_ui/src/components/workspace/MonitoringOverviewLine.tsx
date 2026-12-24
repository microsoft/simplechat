// MonitoringOverviewLine.tsx
// One line on a group's Overview while monitoring findings wait for a review.

import { useEffect, useState } from 'react';
import { Radar } from 'lucide-react';
import { Link } from 'react-router-dom';
import { counted, monitoringApi } from '../../lib/workspaceMonitoring';

export function MonitoringOverviewLine({ groupId }: { groupId: string }) {
    const [count, setCount] = useState(0);
    useEffect(() => {
        setCount(0);
        const controller = new AbortController();
        // Nothing is shown when it can't be read: the Monitoring page says so.
        void monitoringApi.summary(groupId, 'new', controller.signal)
            .then((summary) => { if (!controller.signal.aborted) setCount(summary.total); })
            .catch(() => undefined);
        return () => controller.abort();
    }, [groupId]);
    if (!count) return null;
    return (
        <Link to={`/groups/${encodeURIComponent(groupId)}/monitoring`} data-testid="monitoring-overview-line"
            className="flex items-center gap-2 rounded-xl border border-edge bg-surface-1 px-3 py-2 text-sm text-text-1 hover:border-accent">
            <Radar size={15} aria-hidden="true" className="shrink-0 text-accent" />
            <span>Monitoring found {counted(count, 'thing', 'things')} for a person to review.</span>
        </Link>
    );
}
