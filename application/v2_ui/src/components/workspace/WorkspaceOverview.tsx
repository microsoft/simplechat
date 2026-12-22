// WorkspaceOverview.tsx

import { Link } from 'react-router-dom';
import { ArrowRight, CircleX, Lock } from 'lucide-react';
import { GlassPanel } from '../ui/primitives';
import { Pill, SectionIntro } from './primitives';
import type { WorkspaceNavigationSection } from './WorkspaceShell';
import { groupWorkspaceSections, type ResolvedWorkspaceSection } from '../../lib/workspaceSections';
import type { WorkspaceSectionGroup } from '../../lib/types';

export interface WorkspaceOverviewSection extends WorkspaceNavigationSection {
    blurb: string;
    availabilityLabel?: string;
}

export interface WorkspaceOverviewBadge {
    label: string;
    tone: 'neutral' | 'ok' | 'warn' | 'danger' | 'accent';
}

export function WorkspaceOverview({
    resolved, basePath, description, counts = {}, failedCounts, badges = {}, showRelationships = true, groupBlurbs = {},
}: {
    resolved: ResolvedWorkspaceSection<WorkspaceOverviewSection>[];
    basePath: string;
    description: string;
    counts?: Record<string, number | undefined>;
    failedCounts?: ReadonlySet<string>;
    /** A section's own state in a word or two, such as whether the knowledge graph is on. */
    badges?: Partial<Record<string, WorkspaceOverviewBadge>>;
    showRelationships?: boolean;
    /** A scope's own wording for a group's blurb; a group not named here keeps the shared one. */
    groupBlurbs?: Partial<Record<WorkspaceSectionGroup, string>>;
}) {
    return (
        <div className="space-y-6">
            <SectionIntro title="Overview" description={description} />
            {groupWorkspaceSections(resolved).map(({ group, sections }) => (
                <section key={group.id} className="space-y-2">
                    <div>
                        <h3 className="text-sm font-semibold text-text-1">{group.label}</h3>
                        <p className="text-xs text-text-3">{groupBlurbs[group.id] ?? group.blurb}</p>
                    </div>
                    <div className="grid gap-2 sm:grid-cols-2">
                        {sections.map(({ section, enabled, reason }) => {
                            const Icon = section.icon;
                            // An unavailable section reads as unavailable through its dashed outline, its lock
                            // and its reason, never through fading: dimmed with opacity, its text fell to
                            // 2.8:1 in dark, too faint to read the reason it's there to give.
                            if (!enabled) return (
                                <GlassPanel key={section.id} elevation="flat" className="flex gap-3 border-dashed border-edge-strong p-3"
                                    aria-label={`${section.label} (unavailable)`}>
                                    <Icon size={17} className="mt-0.5 shrink-0 text-text-3" />
                                    <div className="min-w-0">
                                        <p className="flex items-center gap-1.5 text-sm font-medium text-text-2">
                                            {section.label}<Lock size={11} className="text-text-3" />
                                        </p>
                                        <p className="mt-0.5 text-xs text-text-3">{section.blurb}</p>
                                        <p className="mt-1 text-xs text-text-3 italic">{reason}</p>
                                    </div>
                                </GlassPanel>
                            );
                            const count = counts[section.id];
                            const badge = badges[section.id];
                            return (
                                // xss-check: ignore reviewed: basePath comes from the fixed workspace router and section.id from its local section catalog.
                                <Link key={section.id} to={`${basePath}/${section.id}`} className="block">
                                    <GlassPanel elevation="flat" className="flex h-full gap-3 p-3 transition-colors hover:bg-surface-2">
                                        <Icon size={17} className="mt-0.5 shrink-0 text-accent" />
                                        <div className="min-w-0 flex-1">
                                            <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-text-1">
                                                {section.label}
                                                {typeof count === 'number' ? <span aria-label={`${section.label} count: ${count}`} className="rounded-full bg-surface-2 px-1.5 py-0.5 text-[11px] leading-none text-text-3">{count}</span> : null}
                                                {failedCounts?.has(section.id) ? (
                                                    <span role="img" aria-label={`${section.label} count unavailable`} title={`${section.label} count unavailable`}>
                                                        <CircleX size={13} className="text-danger" aria-hidden="true" />
                                                    </span>
                                                ) : null}
                                                {badge ? <Pill tone={badge.tone}>{badge.label}</Pill> : null}
                                                {section.availabilityLabel ? <span className="text-xs font-normal text-text-3">{section.availabilityLabel}</span> : null}
                                            </p>
                                            <p className="mt-0.5 text-xs text-text-3">{section.blurb}</p>
                                        </div>
                                    </GlassPanel>
                                </Link>
                            );
                        })}
                    </div>
                </section>
            ))}
            {showRelationships ? (
                <GlassPanel elevation="flat" className="space-y-2 p-4">
                    <h3 className="text-sm font-semibold text-text-1">How these fit together</h3>
                    <ul className="space-y-1.5">
                        {[
                            ['Identities', 'File sources', 'Documents'], ['Documents', 'Agents'],
                            ['Actions', 'Agents'], ['Endpoints', 'Agents'], ['Agents', 'Workflows'],
                        ].map((parts) => (
                            <li key={parts.join(':')} className="flex flex-wrap items-center gap-1.5 text-xs text-text-3">
                                {parts.map((part, index) => (
                                    <span key={part} className="flex items-center gap-1.5">
                                        {index > 0 ? <ArrowRight size={11} className="text-text-3" /> : null}
                                        <span className="rounded-md bg-surface-2 px-1.5 py-0.5 text-text-2">{part}</span>
                                    </span>
                                ))}
                            </li>
                        ))}
                    </ul>
                    <p className="text-xs text-text-3">
                        Read left to right: the thing on the left is used by the thing on its
                        right. Identities and endpoints exist to be reused, so they rarely need
                        attention once set up.
                    </p>
                </GlassPanel>
            ) : null}
        </div>
    );
}
