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
    /** Only a document has these. */
    file_name?: string | null;
    version?: number | null;
}

export interface ArchiveGapReason {
    kind: string;
    reason: string;
    count: number;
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
    /** How many gaps there are for each reason. `gaps` holds only the first ones. */
    gap_reasons?: ArchiveGapReason[];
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
    will_be_placed: 'The group is placed on legal hold when it is approved. Releasing it needs its own request and a second person.',
    turned_off: 'Legal hold is turned off, so no hold is placed.',
};

export function holdPlanText(plan: unknown): string {
    return HOLD_PLAN_TEXT[plan as HoldPlan] ?? '';
}

const plural = (count: number, one: string, many: string) => `${count.toLocaleString()} ${count === 1 ? one : many}`;

interface GapReasonText {
    title: (count: number) => string;
    detail: string;
}

const RECORD_ONLY = 'The package has the record of each document, but not the file.';
const FILE_DIFFERS = 'The package has the file as it is stored now.';

/** Every reason the server gives for a gap, and what the package has instead. */
const GAP_REASONS: Record<string, GapReasonText> = {
    case_record_incomplete: {
        title: (count) => plural(count, 'removed conversation was not kept in full', 'removed conversations were not kept in full'),
        detail: 'The package has what the group\'s own record of the conversation holds.',
    },
    changed_while_archiving: {
        title: (count) => plural(count, 'part changed after the archive started', 'parts changed after the archive started'),
        detail: 'The package has the changed copy, which is not what was approved.',
    },
    conversation_missing: {
        title: (count) => plural(count, 'conversation could not be found', 'conversations could not be found'),
        detail: 'The package only has the record that this group\'s documents were used.',
    },
    group_missing: {
        title: () => 'The group\'s own record could not be found',
        detail: 'The package does not have the group\'s details or members.',
    },
    original_changed_by_screening_review: {
        title: (count) => plural(count, 'file was changed in a content review', 'files were changed in a content review'),
        detail: FILE_DIFFERS,
    },
    original_differs_from_recorded_hash: {
        title: (count) => plural(count, 'file differs from the one that was uploaded', 'files differ from the ones that were uploaded'),
        detail: FILE_DIFFERS,
    },
    original_held_by_screening: {
        title: (count) => plural(count, 'file is waiting for a content review', 'files are waiting for a content review'),
        detail: RECORD_ONLY,
    },
    original_location_missing: {
        title: (count) => plural(count, 'document does not say where its file is', 'documents do not say where their files are'),
        detail: RECORD_ONLY,
    },
    original_missing: {
        title: (count) => plural(count, 'file could not be found', 'files could not be found'),
        detail: RECORD_ONLY,
    },
    original_not_stored_yet: {
        title: (count) => plural(count, 'document was still being processed', 'documents were still being processed'),
        detail: RECORD_ONLY,
    },
    original_replaced_by_another_version: {
        title: (count) => plural(count, 'file was replaced by another version', 'files were replaced by another version'),
        detail: RECORD_ONLY,
    },
    original_shared_with_another_version: {
        title: (count) => plural(count, 'document shares its file with another version', 'documents share a file with another version'),
        detail: `Whose file it is could not be confirmed. ${RECORD_ONLY}`,
    },
    record_missing: {
        title: (count) => plural(count, 'document could not be found', 'documents could not be found'),
        detail: 'The package has neither the record nor the file.',
    },
    source_conversation_missing: {
        title: (count) => plural(count, 'conversation is missing the one it was made from', 'conversations are missing the ones they were made from'),
        detail: 'The package has the conversation itself.',
    },
    usage_record_missing: {
        title: (count) => plural(count, 'conversation has no record of the documents it used', 'conversations have no record of the documents they used'),
        detail: 'The package does not have the conversation.',
    },
    workflow_run_missing: {
        title: (count) => plural(count, 'workflow run could not be found', 'workflow runs could not be found'),
        detail: 'The package only has the record that this group\'s documents were used.',
    },
};

export function gapReasonText(reason: string): GapReasonText {
    return GAP_REASONS[reason] ?? {
        title: (count) => plural(count, 'item could not be copied in full', 'items could not be copied in full'),
        detail: 'The package lists each one.',
    };
}

const GAP_KINDS: Record<string, string> = {
    agent_memory: 'Agent memory', conversations: 'Conversation', documents: 'Document', follow_ups: 'Follow-ups',
    monitoring: 'Monitoring', prompts: 'Prompts', workspace: 'Group',
};

/** How one gap is named. A conversation has no title here, because its title belongs to its people. */
export function gapName(gap: ArchiveGap): string {
    if (['prompts', 'agent_memory', 'follow_ups', 'monitoring', 'workspace'].includes(gap.kind)) return GAP_KINDS[gap.kind];
    if (gap.file_name) return gap.version ? `${gap.file_name}, version ${gap.version}` : gap.file_name;
    return `${GAP_KINDS[gap.kind] ?? 'Item'} ${gap.id}`;
}

/** What members read about an archived group. It says only what they can do there. */
export function archivedGroupText({ can_view: view, can_download: download, can_chat: chat }: {
    can_view: boolean; can_download: boolean; can_chat: boolean;
}): string {
    const can = [view ? (download ? 'read and download its documents' : 'read its documents') : '', chat ? 'use them in chat' : '']
        .filter(Boolean).join(' and ');
    return [
        can ? `You can ${can}.` : '', 'Nothing can be added, changed or deleted.',
        chat ? 'New conversations are not part of the archive.' : '',
    ].filter(Boolean).join(' ');
}
