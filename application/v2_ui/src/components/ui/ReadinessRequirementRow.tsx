// ReadinessRequirementRow.tsx
// One requirement of a readiness checklist: met or not, why, and how to meet it.
//
// Shared by "Chat with this dashboard" and the Documents readiness card in Admin Settings, which
// both read the same server shape (`id`, `label`, `met`, `detail`, `remedy`, `settings_link`).
// A caller on the Admin Settings page passes `onNavigate` so the link moves within the page;
// elsewhere the link opens the Admin Settings route.

import { Link } from 'react-router-dom';
import { CheckCircle2, XCircle } from 'lucide-react';

export type ReadinessRequirement = {
    id: string;
    label: string;
    met: boolean;
    detail: string;
    remedy: string;
    settings_link: string | null;
};

const ADMIN_SETTINGS_PATH = /^\/admin\/(?:settings\/[a-z0-9-]+|actions(?:\/new\?type=[a-z_]+)?)$/;

/** Admin Settings paths from a readiness answer; anything else is dropped rather than linked. */
export function safeAdminSettingsUrl(value: string | null): string | undefined {
    return value && ADMIN_SETTINGS_PATH.test(value) ? value : undefined;
}

/** The section id an `/admin/settings/<section>` link names, for an in-page jump. */
export function adminSettingsSectionId(value: string | null): string | undefined {
    const url = safeAdminSettingsUrl(value);
    const match = url?.match(/^\/admin\/settings\/([a-z0-9-]+)$/);
    return match ? match[1] : undefined;
}

export function ReadinessRequirementRow({
    requirement,
    onNavigate,
}: {
    requirement: ReadinessRequirement;
    /** Move within the Admin Settings page instead of following the link. */
    onNavigate?: (sectionId: string) => void;
}) {
    const Icon = requirement.met ? CheckCircle2 : XCircle;
    const settingsUrl = safeAdminSettingsUrl(requirement.settings_link);
    const sectionId = adminSettingsSectionId(requirement.settings_link);
    const linkClass = 'mt-2 inline-flex text-sm font-medium text-accent underline-offset-2 hover:underline';
    return (
        <li className="flex gap-3 py-3">
            <Icon size={18} aria-hidden="true"
                className={requirement.met ? 'mt-0.5 shrink-0 text-ok' : 'mt-0.5 shrink-0 text-danger'} />
            <div className="min-w-0 flex-1">
                <p className="text-sm font-medium text-text-1">
                    {requirement.label}
                    <span className={requirement.met ? 'ml-2 text-xs font-normal text-ok' : 'ml-2 text-xs font-normal text-danger'}>
                        {requirement.met ? 'Ready' : 'Needs set-up'}
                    </span>
                </p>
                {!requirement.met && requirement.detail ? <p className="mt-1 text-sm text-text-2">{requirement.detail}</p> : null}
                {!requirement.met && requirement.remedy ? <p className="mt-1 text-sm text-text-2">{requirement.remedy}</p> : null}
                {!requirement.met && onNavigate && sectionId ? (
                    <button type="button" className={linkClass} onClick={() => onNavigate(sectionId)}>
                        Go to the setting
                    </button>
                ) : !requirement.met && settingsUrl ? (
                    <Link to={settingsUrl} className={linkClass}>
                        Open the setting
                    </Link>
                ) : null}
            </div>
        </li>
    );
}
