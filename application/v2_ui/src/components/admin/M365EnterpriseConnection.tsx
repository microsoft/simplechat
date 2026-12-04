// M365EnterpriseConnection.tsx
// Admin Settings > Enterprise Connections > Microsoft 365: one switch per source, with the
// operations and sharing limits it allows underneath.
//
// Mirrors the classic pane (static/js/admin/admin_enterprise_connections.js) against the same
// /api/admin/enterprise-connections/m365 routes. Each change saves on its own, as the global
// agents and actions do, because the switch writes the global action behind it rather than a
// setting in the draft.

import { useCallback, useEffect, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { ApiError, api } from '../../lib/apiClient';
import { isRecord } from '../../lib/workspaceAuthoring';
import { toast } from '../../stores/toastStore';
import { Toggle } from '../ui/primitives';

type Sharing = 'request' | 'today' | 'always';
type DeliveryMode = 'draft_manual' | 'draft_delayed' | 'auto_send';

export interface EnterpriseCapability {
    key: string;
    label: string;
    description: string;
    enabled: boolean;
}

export interface EnterpriseSource {
    source: string;
    label: string;
    description: string;
    enabled: boolean;
    capabilities: EnterpriseCapability[];
    maximum_sharing_acknowledgement: Sharing;
    delivery?: { mode: DeliveryMode; delay_seconds: number };
    other_actions: { id: string; name: string }[];
}

const ENDPOINT = '/api/admin/enterprise-connections/m365';

const SHARING_LABELS: Record<Sharing, string> = {
    request: 'For this request only',
    today: 'Until the end of today',
    always: 'Always',
};

const DELIVERY_LABELS: Record<DeliveryMode, string> = {
    draft_manual: 'Draft with manual send',
    draft_delayed: 'Draft with delayed send',
    auto_send: 'Auto send',
};

const SELECT_CLASS =
    'mt-1.5 w-full rounded-lg border border-edge bg-surface-solid px-2.5 py-2 text-sm text-text-1';
const PRIMARY_BUTTON =
    'inline-flex items-center gap-1.5 rounded-lg bg-accent px-3 py-1.5 text-sm font-medium text-on-accent hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50';

/** The server's description of each source; a malformed answer is refused, not guessed at. */
export function readEnterpriseSources(value: unknown): EnterpriseSource[] {
    const sources = isRecord(value) ? value.sources : undefined;
    if (!Array.isArray(sources) || !sources.every((source) => (
        isRecord(source)
        && typeof source.source === 'string'
        && typeof source.label === 'string'
        && typeof source.enabled === 'boolean'
        && Array.isArray(source.capabilities)
        && source.capabilities.every((item) => isRecord(item) && typeof item.key === 'string' && typeof item.enabled === 'boolean')
        && typeof source.maximum_sharing_acknowledgement === 'string'
        && source.maximum_sharing_acknowledgement in SHARING_LABELS
        && Array.isArray(source.other_actions)
    ))) {
        throw new Error('The Microsoft 365 sources could not be read. Refresh before changing them.');
    }
    return sources as unknown as EnterpriseSource[];
}

function errorText(error: unknown): string {
    if (error instanceof ApiError || error instanceof Error) return error.message;
    return 'The Microsoft 365 source could not be saved.';
}

function SourceEditor({
    source,
    saving,
    onSave,
}: {
    source: EnterpriseSource;
    saving: boolean;
    onSave: (change: Record<string, unknown>) => void;
}) {
    const [capabilities, setCapabilities] = useState<Record<string, boolean>>({});
    const [sharing, setSharing] = useState<Sharing>(source.maximum_sharing_acknowledgement);
    const [mode, setMode] = useState<DeliveryMode | undefined>(source.delivery?.mode);
    const [delay, setDelay] = useState<number | undefined>(source.delivery?.delay_seconds);

    useEffect(() => {
        setCapabilities(Object.fromEntries(source.capabilities.map((item) => [item.key, item.enabled])));
        setSharing(source.maximum_sharing_acknowledgement);
        setMode(source.delivery?.mode);
        setDelay(source.delivery?.delay_seconds);
    }, [source]);

    const options = () => ({
        capabilities,
        maximum_sharing_acknowledgement: sharing,
        ...(source.delivery && mode && delay !== undefined ? { delivery: { mode, delay_seconds: delay } } : {}),
    });

    return (
        <div className="rounded-xl border border-edge p-3" data-testid={`m365-enterprise-${source.source}`}>
            <Toggle
                checked={source.enabled}
                disabled={saving}
                label={source.label}
                description={source.description}
                onChange={(enabled) => onSave(enabled ? { enabled, ...options() } : { enabled })}
            />
            {source.enabled ? (
                <div className="mt-2 space-y-4 border-t border-edge pt-3">
                    <fieldset disabled={saving}>
                        <legend className="text-sm font-medium text-text-1">Operations people can use</legend>
                        <div className="mt-2 space-y-2">
                            {source.capabilities.map((item) => (
                                <label key={item.key} className="flex items-start gap-2 text-sm text-text-1">
                                    <input
                                        type="checkbox"
                                        className="mt-1"
                                        checked={Boolean(capabilities[item.key])}
                                        onChange={(event) => setCapabilities({ ...capabilities, [item.key]: event.target.checked })}
                                    />
                                    <span>
                                        <span className="block">{item.label}</span>
                                        <span className="block text-xs text-text-3">{item.description}</span>
                                    </span>
                                </label>
                            ))}
                        </div>
                    </fieldset>
                    <div className="grid gap-3 sm:grid-cols-2">
                        <label className="block text-sm text-text-1">
                            Longest sharing approval people may give
                            <select
                                value={sharing}
                                disabled={saving}
                                onChange={(event) => setSharing(event.target.value as Sharing)}
                                className={SELECT_CLASS}
                            >
                                {(Object.keys(SHARING_LABELS) as Sharing[]).map((value) => (
                                    <option key={value} value={value}>{SHARING_LABELS[value]}</option>
                                ))}
                            </select>
                        </label>
                        {source.delivery && mode ? (
                            <>
                                <label className="block text-sm text-text-1">
                                    {source.source === 'email' ? 'How mail is delivered' : 'How invitations are delivered'}
                                    <select
                                        value={mode}
                                        disabled={saving}
                                        onChange={(event) => setMode(event.target.value as DeliveryMode)}
                                        className={SELECT_CLASS}
                                    >
                                        {(Object.keys(DELIVERY_LABELS) as DeliveryMode[]).map((value) => (
                                            <option key={value} value={value}>{DELIVERY_LABELS[value]}</option>
                                        ))}
                                    </select>
                                </label>
                                <label className="block text-sm text-text-1">
                                    Delay before sending (seconds, 5 to 600)
                                    <input
                                        type="number"
                                        min={5}
                                        max={600}
                                        value={delay ?? ''}
                                        disabled={saving}
                                        onChange={(event) => setDelay(Number.parseInt(event.target.value, 10))}
                                        className={SELECT_CLASS}
                                    />
                                </label>
                            </>
                        ) : null}
                    </div>
                    {source.other_actions.length ? (
                        <p className="rounded-lg border border-warn/30 bg-warn-soft px-3 py-2 text-xs text-text-2">
                            Other global actions also allow {source.label}:{' '}
                            {source.other_actions.map((action) => action.name).join(', ')}. Disable or delete them on
                            the Actions tab so this switch is the only one.
                        </p>
                    ) : null}
                    <button
                        type="button"
                        className={PRIMARY_BUTTON}
                        disabled={saving}
                        onClick={() => onSave({ enabled: true, ...options() })}
                    >
                        {saving ? <Loader2 size={14} className="animate-spin" /> : null}
                        Save {source.label} options
                    </button>
                </div>
            ) : null}
        </div>
    );
}

export function M365EnterpriseConnection({ help }: { help?: string }) {
    const [sources, setSources] = useState<EnterpriseSource[] | null>(null);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [saving, setSaving] = useState<string | null>(null);

    const load = useCallback(async (signal?: AbortSignal) => {
        try {
            setSources(readEnterpriseSources(await api.get<unknown>(ENDPOINT, signal)));
            setLoadError(null);
        } catch (error) {
            if (!signal?.aborted) setLoadError(errorText(error));
        }
    }, []);

    useEffect(() => {
        const controller = new AbortController();
        void load(controller.signal);
        return () => controller.abort();
    }, [load]);

    const save = async (source: EnterpriseSource, change: Record<string, unknown>) => {
        setSaving(source.source);
        try {
            setSources(readEnterpriseSources(
                await api.put<unknown>(`${ENDPOINT}/${encodeURIComponent(source.source)}`, change),
            ));
            toast.success(`${source.label} saved.`);
        } catch (error) {
            toast.error(errorText(error));
            await load();
        } finally {
            setSaving(null);
        }
    };

    const enabled = (sources ?? []).filter((source) => source.enabled).map((source) => source.label);
    return (
        <div className="min-w-0 space-y-3 py-3" data-testid="m365-enterprise-connection">
            {help ? <p className="text-sm text-text-2">{help}</p> : null}
            {loadError ? (
                <p role="alert" className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger">{loadError}</p>
            ) : !sources ? (
                <p className="text-xs text-text-3">Loading Microsoft 365 sources…</p>
            ) : (
                <>
                    <p role="status" className="text-xs text-text-2">
                        {enabled.length
                            ? `On: ${enabled.join(', ')}. People can connect only these sources from their Profile.`
                            : 'No Microsoft 365 source is on. People cannot connect Microsoft 365 until you turn one on.'}
                    </p>
                    {sources.map((source) => (
                        <SourceEditor
                            key={source.source}
                            source={source}
                            saving={saving === source.source}
                            onSave={(change) => void save(source, change)}
                        />
                    ))}
                </>
            )}
        </div>
    );
}
