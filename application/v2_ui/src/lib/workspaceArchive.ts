// workspaceArchive.ts
// Archiving a group: reading where its archive stands, asking for one, and retrying it, stopping it
// or accepting its gaps.
//
// The group's Owner and Admins and Control Center administrators use different routes, because
// each route checks a different permission.

import { api } from './apiClient';

export interface ArchivePerson {
    user_id?: string;
    display_name?: string;
    email?: string;
}

export interface ArchiveGap {
    kind: string;
    id: string;
    reason: string;
}

export interface ArchivePackage {
    status: string;
    phase?: string | null;
    cancel_requested?: boolean;
    /** The worker stopped without saying so. It can be retried or stopped like one that failed. */
    stalled?: boolean;
    progress?: { percent_complete?: number } | null;
    completeness?: string | null;
    gaps?: ArchiveGap[];
    gap_count?: number;
    item_counts?: Record<string, Record<string, number>>;
    file_count?: number | null;
    reason?: string;
    case_number?: string;
    location?: { container: string; folder: string };
}

export interface GroupArchive {
    archive_id: string;
    state: 'archiving' | 'gaps' | 'archived';
    started_at?: string;
    finished_at?: string;
    manifest_sha256?: string;
    requested_by?: ArchivePerson | null;
    approved_by?: ArchivePerson | null;
    gaps_accepted_by?: ArchivePerson | null;
    gaps_accepted_at?: string;
    can_accept_gaps: boolean;
}

export type HoldPlan = 'already_placed' | 'will_be_placed' | 'turned_off';

export interface GroupArchiveState {
    archive: GroupArchive | null;
    package: ArchivePackage | null;
    request: {
        id: string;
        reason?: string;
        case_number?: string;
        requested_by?: string;
        expires_at?: string;
    } | null;
    legal_hold: HoldPlan;
}

export interface GroupArchiveSource {
    groupId: string;
    controlCenter?: boolean;
}

export type ArchiveChange = 'retry' | 'stop' | 'accept-gaps';

export const ARCHIVE_REASON_MAX_LENGTH = 1000;
export const ARCHIVE_CASE_NUMBER_MAX_LENGTH = 100;
/** The group roles that can archive a group, as the server's routes check them. */
export const ARCHIVE_ROLES: readonly string[] = ['Owner', 'Admin'];

function archivePath({ groupId, controlCenter }: GroupArchiveSource): string {
    return `${controlCenter ? '/api/v2/control-center' : '/api'}/groups/${encodeURIComponent(groupId)}/archive`;
}

export function workspaceArchiveAvailable(features: Record<string, unknown> | null | undefined): boolean {
    // A package's list of conversations comes from the record of which ones used the group's documents.
    return features?.enable_workspace_archive === true && features?.enable_workspace_conversation_usage_index === true;
}

export const readGroupArchive = (source: GroupArchiveSource, signal?: AbortSignal) =>
    api.get<GroupArchiveState>(archivePath(source), signal);

export const askToArchiveGroup = (source: GroupArchiveSource, reason: string, caseNumber: string) =>
    api.post<GroupArchiveState>(`${archivePath(source)}/request`, { reason, case_number: caseNumber });

/** The archive is named, so a page that is out of date can't change a newer one. */
export const changeGroupArchive = (source: GroupArchiveSource, change: ArchiveChange, archiveId: string) =>
    api.post<GroupArchiveState>(`${archivePath(source)}/${change}`, { archive_id: archiveId });

export const ARCHIVE_APPROVAL_TEXT = 'The group becomes read-only, and everything it holds is copied into one package and checked. The package has what the group held when it was approved: later conversations about its documents are still recorded, but they are not in the package.';

const HOLD_PLAN_TEXT: Record<HoldPlan, string> = {
    already_placed: 'The group is on legal hold already.',
    will_be_placed: 'The group is placed on legal hold when it is approved.',
    turned_off: 'Legal hold is turned off, so no hold is placed.',
};

export function holdPlanText(plan: unknown): string {
    return HOLD_PLAN_TEXT[plan as HoldPlan] ?? '';
}

const GAP_TEXT: Record<string, string> = {
    changed_while_archiving: 'It changed after the archive started. The package has the changed copy.',
    conversation_missing: 'The conversation could not be found.',
    group_missing: 'The group could not be found.',
    original_changed_by_screening_review: 'The file was changed in a content review.',
    original_differs_from_recorded_hash: 'The file differs from the one that was uploaded.',
    original_held_by_screening: 'The file is waiting for a content review.',
    original_location_missing: 'The record does not say where the file is.',
    original_missing: 'The file could not be found.',
    original_not_stored_yet: 'The document was still being processed.',
    original_replaced_by_another_version: 'Another version replaced the file.',
    original_shared_with_another_version: 'Two versions share one file, so whose it is could not be confirmed.',
    record_missing: 'The document\'s record could not be found.',
    source_conversation_missing: 'The conversation this one was made from could not be found.',
    usage_record_missing: 'The record of how the documents were used could not be found.',
    workflow_run_missing: 'The workflow run could not be found.',
};

export function gapText(reason: string): string {
    return GAP_TEXT[reason] ?? 'It could not be copied in full.';
}

/** What one kind of item is called in the list of gaps. */
export function gapKind(kind: string): string {
    return kind === 'documents' ? 'Document' : kind === 'conversations' ? 'Conversation' : 'Group';
}
