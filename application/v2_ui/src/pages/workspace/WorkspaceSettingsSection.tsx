// WorkspaceSettingsSection.tsx
// The shared native Settings section: a workspace's profile, logo, download and retention policy, and
// the delete danger zone. The group workspace (M7C, GroupSettingsSection) and the public workspace
// (M10C, PublicSettingsSection) each wrap it with their own scope: their client, their reason texts,
// their wording and their test ids. A difference between the two is a value on the scope, never a
// code path, so both run the same editor, the same conflict handling and the same gating.
//
// Every control comes from the server's settings_management hint, with no fallback: a withheld edit
// is disabled and explained by the server's own reason, never guessed. Nothing is kept optimistically
// -- each write answers with the fresh settings read, which the section replaces its state from
// wholesale, so a field, a revision and the offered controls always show what the server holds. A
// stale section revision (the settings-changed 409) reloads that section and rebases the draft over
// it; a write-guard exhaustion (the write-conflict 409) keeps the draft for a plain retry; a 400 shows
// the server's verbatim message. The downloads, retention and knowledge graph cards render only when the server
// includes their block, so an unavailable capability is absent rather than shown disabled.
//
// The danger zone deletes the workspace natively, as classic's manage page does: the document count is
// read again, a workspace that still holds documents is not deleted, a confirmation names what the
// delete does and leaves, and only then is the owner's DELETE sent. The server decides who may delete
// and answers at once, so every refusal is shown in its own words and a repeated click can never send
// a second DELETE. A 404 means the workspace is already gone, which is where the user was headed, so
// it leaves the page as a success does. Unsaved edits hold the delete back instead of being dropped.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Image as ImageIcon, Loader2, Trash2, Upload, type LucideIcon } from 'lucide-react';
import { EmptyState, GlassButton, GlassPanel, Skeleton } from '../../components/ui/primitives';
import { ConfirmDialog } from '../../components/ui/ConfirmDialog';
import { SectionIntro } from '../../components/workspace/primitives';
import { SourceSwitches } from '../../components/knowledgeGraph/SourceSwitches';
import { codePointLength } from '../../lib/groupDirectory';
import { rebaseDraft, rebaseNotice, type RebaseField } from '../../lib/rebaseDraft';
import { ApiError } from '../../lib/apiClient';
import { isRecord } from '../../lib/workspaceAuthoring';
import {
    GroupLogoMissingError, GroupSettingsChangedError, GroupSettingsWriteConflictError,
    type GroupProfileChanges, type GroupRetentionBounds, type GroupRetentionValue,
    type GroupSettingsManagement, type WorkspaceSettings, type WorkspaceSettingsAdapter,
    type WorkspaceKnowledgeGraphChanges,
} from '../../lib/groupSettings';
import { toast } from '../../stores/toastStore';

const NAME_MAX = 80;
const DESCRIPTION_MAX = 500;
const HERO_COLOR_FALLBACK = '#4f46e5';
const LOGO_TYPES = ['image/png', 'image/jpeg'];

/**
 * Everything that differs between the group's Settings section and the public workspace's: the
 * reason texts, the wording and the test-id prefix. Every data-testid is `${testIdPrefix}-<control>`.
 */
export interface WorkspaceSettingsSectionScope {
    testIdPrefix: string;
    /** The reviewed text for a withheld operation's reason code. */
    reasonText: (code: string | undefined) => string | undefined;
    /** The reason code of a status refusal: the workspace's status keeps its profile and logo read-only. */
    statusReason: string;
    /**
     * That refusal's sentence when the workspace's status isn't one the server recognizes. The hint
     * carries only the code, which alone reads as locked or inactive; the server swaps this sentence in
     * when it refuses the write, so the section does too.
     */
    statusUnrecognized: string;
    introTitle: string;
    introDescription: string;
    /** The load error when a read fails without a message of its own. */
    loadFailed: string;
    /** The unavailable state's description when a read produced nothing to show. */
    unavailable: string;
    /** The client-side refusal of a name longer than the server accepts, in the server's words. */
    nameTooLong: string;
    profileSaved: string;
    logoUpdated: string;
    logoRemoved: string;
    colourLabel: string;
    previewLabel: string;
    previewPlaceholder: string;
    /** The header preview's icon when there is no logo, matching the workspace page's header. */
    PreviewIcon: LucideIcon;
    /** Shown beside the logo to a viewer who cannot change it. */
    logoReadOnlyHint: string;
    downloadsToggleLabel: string;
    downloadsHint: string;
    knowledgeGraphToggleLabel: string;
    knowledgeGraphHint: string;
    /**
     * The owner-only danger zone: the native delete and the wording each scope owes the user. `count`
     * words the document count; a count above zero is also why the delete is held, so it names the
     * prerequisite. Every other text is shown once, where its name says.
     */
    danger: {
        title: string;
        /** What deleting does, and what it leaves behind, above the count. */
        body: string;
        counting: string;
        count: (count: number) => string;
        button: string;
        confirmTitle: string;
        confirmDescription: (workspaceName: string) => string;
        /** The dialog's consequences, below its description. */
        confirmDetail: string;
        confirmLabel: string;
        /** The count could not be read, so nothing was deleted. */
        checkFailed: string;
        /** The count is above zero, so nothing was deleted; the count line above says how many. */
        held: string;
        /** The DELETE could not be completed: a server fault or a failure to reach it. */
        failed: string;
        /** A 404: the workspace was already deleted, so the user leaves it as after a delete. */
        gone: string;
        /** The toast after a delete. */
        deleted: (workspaceName: string) => string;
        /** The line in the danger zone while the page leaves after a delete or a 404. */
        leaving: string;
        /** Why Delete waits, while profile or retention edits are unsaved. */
        unsaved: string;
    };
}

const PROFILE_REBASE_FIELDS: RebaseField[] = [
    { path: 'name', label: 'Name' },
    { path: 'description', label: 'Description' },
    { path: 'hero_color', label: 'Colour' },
];

const RETENTION_REBASE_FIELDS: RebaseField[] = [
    { path: 'conversation', label: 'Conversation retention' },
    { path: 'document', label: 'Document retention' },
];

interface ProfileDraft {
    name: string;
    description: string;
    hero_color: string;
}

interface Notice {
    tone: 'status' | 'alert';
    text: string;
}

function profileDraftOf(settings: WorkspaceSettings): ProfileDraft {
    return {
        name: settings.profile.name,
        description: settings.profile.description,
        hero_color: settings.profile.hero_color || HERO_COLOR_FALLBACK,
    };
}

/** A retention value shown in a select: a number of days, or the words the server accepts. */
function retentionToInput(value: GroupRetentionValue): string {
    if (value === 'none' || value === 'default') {
        return value;
    }
    return String(value);
}

/** The retention draft for a settings read, or null when the workspace has no retention card. */
function retentionDraftOf(settings: WorkspaceSettings): { conversation: string; document: string } | null {
    return settings.retention ? {
        conversation: retentionToInput(settings.retention.conversation_retention_days),
        document: retentionToInput(settings.retention.document_retention_days),
    } : null;
}

/** Turn a chosen select value back into the value the server stores. */
function retentionFromSelect(raw: string): GroupRetentionValue {
    if (raw === 'none' || raw === 'default') {
        return raw;
    }
    return Number(raw);
}

// The classic day choices (group_workspaces.html, and the identical list on manage_public_workspace.html),
// so the native control offers exactly the same periods rather than a free-text field the server would
// then reject.
const RETENTION_DAY_OPTIONS = [7, 14, 30, 60, 90, 180, 365, 730, 1095, 3650] as const;
const RETENTION_DAY_LABELS: Record<number, string> = {
    7: '7 days (1 week)',
    14: '14 days (2 weeks)',
    30: '30 days (1 month)',
    60: '60 days (2 months)',
    90: '90 days (3 months)',
    180: '180 days (6 months)',
    365: '365 days (1 year)',
    730: '730 days (2 years)',
    1095: '1095 days (3 years)',
    3650: '3650 days (10 years)',
};

/** The label for one day choice, reusing the classic wording where it exists. */
function retentionDayLabel(days: number): string {
    return RETENTION_DAY_LABELS[days] || `${days} days`;
}

/** The label for an organization default, which the server reports as days or "none". */
function orgDefaultLabel(value: number | 'none'): string {
    return value === 'none' ? 'no automatic deletion' : retentionDayLabel(value);
}

/**
 * The choices one retention select offers: the two policy words, then the classic day options that
 * fall within the server's bounds. The currently stored value is always kept selectable, even when
 * it now sits outside the bounds, so opening the editor never silently rewrites it.
 */
function retentionChoices(current: string, stored: string, bounds: GroupRetentionBounds): { value: string; label: string }[] {
    const choices = [
        { value: 'default', label: 'Using organization default' },
        { value: 'none', label: 'No automatic deletion' },
    ];
    const days = RETENTION_DAY_OPTIONS.filter((option) => option >= bounds.min_days && option <= bounds.max_days) as number[];
    // Keep both the open draft value and the stored value selectable, even when either now sits
    // outside the bounds, so editing the other field never drops a value the server still holds.
    for (const value of [current, stored]) {
        const numeric = Number(value);
        if (value !== 'default' && value !== 'none' && Number.isInteger(numeric) && !days.includes(numeric)) {
            days.push(numeric);
        }
    }
    days.sort((left, right) => left - right);
    for (const option of days) {
        choices.push({ value: String(option), label: retentionDayLabel(option) });
    }
    return choices;
}

const FIELD_CLASS =
    'mt-1 w-full rounded-lg border border-edge bg-surface-1 px-3 py-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-60';

/**
 * What a refused or failed delete says. A 5xx and a failure to reach the server are never shown raw:
 * they get the scope's own sentence. A refusal carries the server's words -- for a role gate those are
 * in `message`, beside a bare `Forbidden` -- and a body that isn't JSON is never echoed.
 */
function deleteFailureText(cause: unknown, fallback: string): string {
    if (!(cause instanceof ApiError) || cause.status >= 500 || !isRecord(cause.payload)) return fallback;
    const sentence = typeof cause.payload.message === 'string' ? cause.payload.message.trim() : '';
    return (cause.status === 403 && sentence) || cause.message || fallback;
}

export function WorkspaceSettingsSection({
    scope, adapter, management, interactionDisabled, onBusyChange, onDirtyChange, onAccessChanged, onSaved, onDeleted,
}: {
    scope: WorkspaceSettingsSectionScope;
    adapter: WorkspaceSettingsAdapter;
    /**
     * The latest `settings_management` hint from the workspace context. The section gates its controls
     * from the freshest hint it holds -- the last read or write when one has landed, otherwise this --
     * so a refused or re-read context re-gates without the adapter (kept stable per workspace)
     * rebuilding and discarding the open drafts.
     */
    management: GroupSettingsManagement | undefined;
    /** True while the workspace context is being re-confirmed; every write waits for it. */
    interactionDisabled: boolean;
    onBusyChange: (busy: boolean) => void;
    onDirtyChange: (dirty: boolean) => void;
    /** Re-read the workspace context after a refusal that means the caller's own standing changed. */
    onAccessChanged: () => void;
    /** Re-read the workspace context after a successful profile or logo save, so the header follows. */
    onSaved: () => void;
    /**
     * Leave the workspace once it is gone, whether this section deleted it or found it already deleted.
     * The page reads the account's workspaces again and goes back to the list. The section stays
     * disabled until the page has left, so nothing it offers can be used on a workspace that is gone.
     */
    onDeleted: () => void | Promise<void>;
}) {
    const [settings, setSettings] = useState<WorkspaceSettings | null>(null);
    // The freshest settings_management hint the section holds: the last read or write when one has
    // landed, otherwise the context's, adopted whenever the context revalidates. Gating reads this,
    // never the adapter (which stays stable per workspace), so a re-read re-gates without touching drafts.
    const [gate, setGate] = useState<GroupSettingsManagement | undefined>(management);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState('');
    const [reloadToken, setReloadToken] = useState(0);

    const [draft, setDraft] = useState<ProfileDraft | null>(null);
    const [profileBusy, setProfileBusy] = useState(false);
    const [profileError, setProfileError] = useState('');
    const [notice, setNotice] = useState<Notice | null>(null);

    const [logoBusy, setLogoBusy] = useState(false);
    const [logoError, setLogoError] = useState('');
    // A logo write is never auto-retried: a stale-revision or write-guard conflict keeps the chosen
    // file here so the user can retry explicitly after seeing the fresh logo, rather than the editor
    // silently overwriting a change it hasn't shown them.
    const [pendingLogo, setPendingLogo] = useState<File | null>(null);

    const [downloadsBusy, setDownloadsBusy] = useState(false);
    const [downloadsError, setDownloadsError] = useState('');

    const [retentionDraft, setRetentionDraft] = useState<{ conversation: string; document: string } | null>(null);
    const [retentionBusy, setRetentionBusy] = useState(false);
    const [retentionError, setRetentionError] = useState('');

    const [knowledgeGraphBusy, setKnowledgeGraphBusy] = useState(false);
    const [knowledgeGraphError, setKnowledgeGraphError] = useState('');

    const [fileCount, setFileCount] = useState<number | null>(null);
    const [fileCountError, setFileCountError] = useState('');
    // The delete flow: `checking` while the count is re-read before the confirmation, `deleteOpen` for
    // the confirmation, `deleteBusy` from the confirm click until the page has left (or the delete was
    // refused), and `deleted` once the workspace is gone, which keeps every control disabled.
    const [deleteChecking, setDeleteChecking] = useState(false);
    const [deleteOpen, setDeleteOpen] = useState(false);
    const [deleteBusy, setDeleteBusy] = useState(false);
    const [dangerError, setDangerError] = useState('');
    const [deleteError, setDeleteError] = useState('');
    // The in-flight guard is a ref, not state, because a second click can land before a re-render.
    const deleteInFlight = useRef(false);
    // Set once the workspace is gone: the text that says the page is leaving. Every control stays disabled.
    const [deleted, setDeleted] = useState('');

    const fileInputRef = useRef<HTMLInputElement>(null);
    const onBusyChangeRef = useRef(onBusyChange);
    onBusyChangeRef.current = onBusyChange;
    const onDirtyChangeRef = useRef(onDirtyChange);
    onDirtyChangeRef.current = onDirtyChange;
    const onAccessChangedRef = useRef(onAccessChanged);
    onAccessChangedRef.current = onAccessChanged;
    const onSavedRef = useRef(onSaved);
    onSavedRef.current = onSaved;
    const onDeletedRef = useRef(onDeleted);
    onDeletedRef.current = onDeleted;
    // The load effect keeps its original dependencies (adapter and reload), so it reads the scope's
    // fallback text through a ref rather than re-running when a wrapper re-renders.
    const loadFailedRef = useRef(scope.loadFailed);
    loadFailedRef.current = scope.loadFailed;

    // Adopt the context's hint whenever it revalidates. On a plain refocus the new hint is content-equal
    // and this is a no-op for the controls; after a refused write re-reads the context it carries the
    // caller's changed standing, which re-gates the controls read-only. Either way the drafts are untouched.
    useEffect(() => { if (management) setGate(management); }, [management]);

    // Replace the section's settings and adopt the fresher hint that every read and write carries.
    const applySettings = useCallback((next: WorkspaceSettings) => {
        setSettings(next);
        setGate(next.settings_management);
    }, []);

    const gateOperations = useMemo(() => new Set(gate?.operations ?? []), [gate]);
    const allows = useCallback((operation: string) => gateOperations.has(operation), [gateOperations]);
    const reason = useCallback((operation: string) => (gate?.reasons ?? {})[operation], [gate]);

    const busy = profileBusy || logoBusy || downloadsBusy || retentionBusy || knowledgeGraphBusy || deleteBusy;
    useEffect(() => { onBusyChangeRef.current(busy); }, [busy]);
    useEffect(() => () => { onBusyChangeRef.current(false); onDirtyChangeRef.current(false); }, []);

    useEffect(() => {
        const controller = new AbortController();
        setLoading(true);
        setLoadError('');
        void adapter.readSettings(controller.signal)
            .then((next) => {
                if (controller.signal.aborted) return;
                setSettings(next);
                setGate(next.settings_management);
                setDraft(profileDraftOf(next));
                setRetentionDraft(retentionDraftOf(next));
            })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setSettings(null);
                setLoadError(cause instanceof Error ? cause.message : loadFailedRef.current);
            })
            .finally(() => { if (!controller.signal.aborted) setLoading(false); });
        return () => controller.abort();
    }, [adapter, reloadToken]);

    // The document count for the danger zone is read on its own so a slow or unavailable count never
    // blocks the settings from rendering. It is offered only when the viewer may see it.
    useEffect(() => {
        if (!settings || !allows('view_file_count')) {
            setFileCount(null);
            setFileCountError('');
            return undefined;
        }
        const controller = new AbortController();
        setFileCountError('');
        void adapter.readFileCount(controller.signal)
            .then((count) => { if (!controller.signal.aborted) setFileCount(count); })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setFileCount(null);
                setFileCountError(cause instanceof Error ? cause.message : 'The document count could not be loaded.');
            });
        return () => controller.abort();
    }, [adapter, settings, allows]);

    const profileDirty = useMemo(() => {
        if (!settings || !draft) return false;
        const base = profileDraftOf(settings);
        return draft.name !== base.name || draft.description !== base.description || draft.hero_color !== base.hero_color;
    }, [settings, draft]);
    const retentionDirty = useMemo(() => {
        if (!settings || !retentionDraft) return false;
        const base = retentionDraftOf(settings);
        return !!base && (retentionDraft.conversation !== base.conversation || retentionDraft.document !== base.document);
    }, [settings, retentionDraft]);

    const reload = useCallback(() => setReloadToken((value) => value + 1), []);

    const canEditName = allows('edit_name');
    const canEditDescription = allows('edit_description');
    const canEditColor = allows('edit_color');
    const canEditLogo = allows('edit_logo');
    const canEditProfile = canEditName || canEditDescription || canEditColor;
    const canEditDownloads = allows('edit_downloads');
    const canEditRetention = allows('edit_retention');
    const canEditKnowledgeGraph = allows('edit_knowledge_graph');

    // Only a draft the viewer can still save counts toward the leave guard and the downloads freeze.
    // When a lock or a demotion withdraws an editor's operations its now read-only draft is dropped
    // from the guard, so the picker frees and the downloads switch follows only its own gate; a Discard
    // control stays available to clear the stranded draft.
    const editorDirty = (canEditProfile && profileDirty) || (canEditRetention && retentionDirty);
    useEffect(() => { onDirtyChangeRef.current(editorDirty); }, [editorDirty]);

    // A status refusal names what caused it, as the server's refusal() does: a status the server doesn't
    // recognize gets its own sentence rather than the locked-or-inactive one the code alone implies.
    const explain = (code: string | undefined) => (
        code === scope.statusReason && settings?.status === 'unknown' ? scope.statusUnrecognized : scope.reasonText(code)
    );
    const profileReason = explain(
        reason('edit_name') || reason('edit_description') || reason('edit_color'),
    );
    const logoReason = explain(reason('edit_logo'));
    const downloadsReason = explain(reason('edit_downloads'));
    const retentionReason = explain(reason('edit_retention'));
    const knowledgeGraphReason = explain(reason('edit_knowledge_graph'));

    /**
     * Bring a refusal or conflict to the state the server holds, per the code it carries, and report
     * whether the caller must re-read the workspace context. A write-guard exhaustion keeps the draft
     * for a plain retry; a stale section revision rebases the draft over a fresh read; a 400 validation
     * error, a 5xx or a network failure keeps every field and just shows the message; only a 403 (the
     * caller's standing changed) or a 404 (the workspace is gone) asks for a context re-read, and even then
     * the open section's drafts are kept so a re-gate disables the controls without discarding edits.
     */
    const settleWrite = useCallback(async (
        cause: unknown, setError: (message: string) => void, baseline: WorkspaceSettings,
    ): Promise<boolean> => {
        const message = cause instanceof Error ? cause.message : 'The change could not be saved. Please retry.';
        setError(message);
        if (cause instanceof GroupSettingsWriteConflictError) {
            // Nothing changed: the state is kept so the same action can simply be retried.
            return false;
        }
        if (cause instanceof GroupSettingsChangedError) {
            // A stale section revision: reload the settings and rebase the drafts over the fresh copy,
            // so a concurrent change to another field never discards the user's in-progress edits.
            try {
                const fresh = await adapter.readSettings();
                applySettings(fresh);
                setRetentionDraft((current) => {
                    const freshDraft = retentionDraftOf(fresh);
                    if (!current || !freshDraft) return freshDraft;
                    const baseDraft = retentionDraftOf(baseline) ?? freshDraft;
                    return rebaseDraft(baseDraft, freshDraft, current, RETENTION_REBASE_FIELDS).draft;
                });
                setDraft((current) => {
                    if (!current) return profileDraftOf(fresh);
                    const result = rebaseDraft(profileDraftOf(baseline), profileDraftOf(fresh), current, PROFILE_REBASE_FIELDS);
                    const rebased = rebaseNotice(result.conflicts);
                    if (rebased) setNotice({ tone: 'alert', text: rebased });
                    return result.draft;
                });
            } catch {
                reload();
            }
            return false;
        }
        // A 403 (standing changed) or 404 (workspace gone) re-reads the context; every other failure --
        // a 400 validation error, a 5xx, or a network error -- keeps all state and only shows the message.
        const status = cause instanceof ApiError ? cause.status : 0;
        return status === 403 || status === 404;
    }, [adapter, applySettings, reload]);

    /**
     * Settle a logo write, which is never auto-retried, and report whether the context must be re-read.
     * A stale-revision or already-gone conflict reloads the settings so the fresh logo shows, and a
     * write-guard exhaustion keeps the state as it is; a 400, 5xx or network error keeps everything and
     * shows the message; only a 403 or 404 asks for a context re-read. The chosen file is kept for an
     * explicit retry except when access is refused. The profile draft is untouched throughout, because
     * a logo write carries none of its fields.
     */
    const settleLogoWrite = useCallback(async (cause: unknown, file: File | null): Promise<boolean> => {
        const message = cause instanceof Error ? cause.message : 'The logo could not be saved. Please retry.';
        setLogoError(message);
        if (cause instanceof GroupSettingsWriteConflictError) {
            setPendingLogo(file);
            return false;
        }
        if (cause instanceof GroupSettingsChangedError || cause instanceof GroupLogoMissingError) {
            setPendingLogo(file);
            try {
                applySettings(await adapter.readSettings());
            } catch {
                reload();
            }
            return false;
        }
        const status = cause instanceof ApiError ? cause.status : 0;
        if (status === 403 || status === 404) {
            setPendingLogo(null);
            return true;
        }
        // A 400, 5xx or network error: keep the chosen file so the upload can be retried explicitly.
        setPendingLogo(file);
        return false;
    }, [adapter, applySettings, reload]);

    // Re-read the workspace context after a refusal, clearing the page-facing busy flag first. The
    // busy state only reaches the page through an effect a render later, and the page gates its
    // revalidate on that flag; clearing it synchronously here (as the Members section does before it
    // refuses) is what lets the re-read actually run so the controls re-gate.
    const reReadContext = useCallback(() => {
        onBusyChangeRef.current(false);
        onAccessChangedRef.current();
    }, []);

    const saveProfile = async () => {
        if (!settings || !draft) return;
        const base = profileDraftOf(settings);
        const changes: GroupProfileChanges = {};
        if (canEditName && draft.name !== base.name) changes.name = draft.name;
        if (canEditDescription && draft.description !== base.description) changes.description = draft.description;
        if (canEditColor && draft.hero_color !== base.hero_color) changes.hero_color = draft.hero_color;
        if (Object.keys(changes).length === 0) return;
        if (changes.name !== undefined && codePointLength(changes.name.trim()) > NAME_MAX) {
            setProfileError(scope.nameTooLong);
            return;
        }
        if (changes.description !== undefined && codePointLength(changes.description) > DESCRIPTION_MAX) {
            setProfileError(`Descriptions can be at most ${DESCRIPTION_MAX} characters.`);
            return;
        }
        setProfileBusy(true);
        setProfileError('');
        setNotice(null);
        let refused = false;
        try {
            const next = await adapter.updateProfile(changes, settings.profile.revision);
            applySettings(next);
            setDraft(profileDraftOf(next));
            setNotice({ tone: 'status', text: scope.profileSaved });
            onSavedRef.current();
        } catch (cause) {
            refused = await settleWrite(cause, setProfileError, settings);
        } finally {
            setProfileBusy(false);
        }
        if (refused) reReadContext();
    };

    const uploadLogo = async (file: File) => {
        if (!settings) return;
        if (!LOGO_TYPES.includes(file.type)) {
            setLogoError('Choose a PNG or JPEG image.');
            return;
        }
        setLogoBusy(true);
        setLogoError('');
        setNotice(null);
        let refused = false;
        try {
            const next = await adapter.replaceLogo(file, settings.logo.revision);
            applySettings(next);
            setPendingLogo(null);
            setNotice({ tone: 'status', text: scope.logoUpdated });
            onSavedRef.current();
        } catch (cause) {
            refused = await settleLogoWrite(cause, file);
        } finally {
            setLogoBusy(false);
        }
        if (refused) reReadContext();
    };

    const removeLogo = async () => {
        if (!settings) return;
        setLogoBusy(true);
        setLogoError('');
        setNotice(null);
        let refused = false;
        try {
            const next = await adapter.removeLogo(settings.logo.revision);
            applySettings(next);
            setPendingLogo(null);
            setNotice({ tone: 'status', text: scope.logoRemoved });
            onSavedRef.current();
        } catch (cause) {
            refused = await settleLogoWrite(cause, null);
        } finally {
            setLogoBusy(false);
        }
        if (refused) reReadContext();
    };

    const saveDownloads = async (disable: boolean) => {
        if (!settings?.downloads) return;
        setDownloadsBusy(true);
        setDownloadsError('');
        setNotice(null);
        let refused = false;
        try {
            const next = await adapter.updateDownloads(disable, settings.downloads.revision);
            applySettings(next);
            setNotice({ tone: 'status', text: 'File download policy saved.' });
            onSavedRef.current();
        } catch (cause) {
            refused = await settleWrite(cause, setDownloadsError, settings);
        } finally {
            setDownloadsBusy(false);
        }
        if (refused) reReadContext();
    };

    const saveKnowledgeGraph = async (changes: WorkspaceKnowledgeGraphChanges, saved: string) => {
        if (!settings?.knowledge_graph) return;
        setKnowledgeGraphBusy(true);
        setKnowledgeGraphError('');
        setNotice(null);
        let refused = false;
        try {
            const next = await adapter.updateKnowledgeGraph(changes, settings.knowledge_graph.revision);
            applySettings(next);
            setNotice({ tone: 'status', text: saved });
            onSavedRef.current();
        } catch (cause) {
            refused = await settleWrite(cause, setKnowledgeGraphError, settings);
        } finally {
            setKnowledgeGraphBusy(false);
        }
        if (refused) reReadContext();
    };

    const saveRetention = async () => {
        if (!settings?.retention || !retentionDraft) return;
        const base = retentionDraftOf(settings);
        if (!base) return;
        // Only the changed period is sent: the other field may hold a stored value now outside the
        // bounds, which the server would reject if it were echoed back on an unrelated save.
        const changes: { conversation_retention_days?: GroupRetentionValue; document_retention_days?: GroupRetentionValue } = {};
        if (retentionDraft.conversation !== base.conversation) {
            changes.conversation_retention_days = retentionFromSelect(retentionDraft.conversation);
        }
        if (retentionDraft.document !== base.document) {
            changes.document_retention_days = retentionFromSelect(retentionDraft.document);
        }
        if (Object.keys(changes).length === 0) return;
        setRetentionBusy(true);
        setRetentionError('');
        setNotice(null);
        let refused = false;
        try {
            const next = await adapter.updateRetention(changes, settings.retention.revision);
            applySettings(next);
            setRetentionDraft(retentionDraftOf(next));
            setNotice({ tone: 'status', text: 'Retention policy saved.' });
        } catch (cause) {
            refused = await settleWrite(cause, setRetentionError, settings);
        } finally {
            setRetentionBusy(false);
        }
        if (refused) reReadContext();
    };

    // --- Deleting the workspace -----------------------------------------------------------------

    /**
     * The workspace is gone, by this delete or one before it. Say so, keep every control disabled and
     * hand the page the exit. The in-flight guard stays set so no later click can send another DELETE.
     */
    const leaveDeleted = async (message: string, tone: 'success' | 'info', inline: string) => {
        deleteInFlight.current = true;
        setDeleted(inline);
        setDeleteOpen(false);
        setDangerError('');
        setDeleteError('');
        if (tone === 'success') toast.success(message); else toast.info(message);
        await onDeletedRef.current();
    };

    /**
     * Read the document count again, as classic does at the click, and open the confirmation only when
     * nothing is left to remove. A count that cannot be read holds the delete rather than guessing.
     */
    const startDelete = async () => {
        if (deleteInFlight.current || !allows('view_file_count')) return;
        deleteInFlight.current = true;
        setDeleteChecking(true);
        setDangerError('');
        let gone = false;
        let refused = false;
        try {
            const count = await adapter.readFileCount();
            setFileCount(count);
            if (count > 0) {
                setDangerError(scope.danger.held);
            } else {
                setDeleteError('');
                setDeleteOpen(true);
            }
        } catch (cause) {
            gone = cause instanceof ApiError && cause.status === 404;
            refused = cause instanceof ApiError && cause.status === 403;
            if (!gone) setDangerError(refused ? deleteFailureText(cause, scope.danger.checkFailed) : scope.danger.checkFailed);
        } finally {
            if (!gone) deleteInFlight.current = false;
            setDeleteChecking(false);
        }
        if (gone) await leaveDeleted(scope.danger.gone, 'info', scope.danger.leaving);
        else if (refused) reReadContext();
    };

    /**
     * Send the owner's DELETE. The count is read once more first, because a document can arrive while the
     * confirmation is open, and the server checks nothing about it. A 404 means the workspace is already
     * gone; every other refusal is shown in the dialog in the server's words, the dialog stays open, and
     * the flow can be retried. After a delete the section stays busy until the page has left.
     */
    const confirmDelete = async () => {
        if (deleteInFlight.current || !settings) return;
        deleteInFlight.current = true;
        const name = settings.profile.name;
        setDeleteBusy(true);
        setDeleteError('');
        let outcome: 'deleted' | 'gone' | 'held' | 'failed' = 'failed';
        let refused = false;
        try {
            const count = await adapter.readFileCount();
            setFileCount(count);
            if (count > 0) {
                outcome = 'held';
                setDeleteOpen(false);
                setDangerError(scope.danger.held);
            } else {
                await adapter.deleteWorkspace();
                outcome = 'deleted';
            }
        } catch (cause) {
            if (cause instanceof ApiError && cause.status === 404) {
                outcome = 'gone';
            } else {
                setDeleteError(deleteFailureText(cause, scope.danger.failed));
                refused = cause instanceof ApiError && cause.status === 403;
            }
        }
        if (outcome === 'deleted' || outcome === 'gone') {
            await leaveDeleted(
                outcome === 'deleted' ? scope.danger.deleted(name) : scope.danger.gone,
                outcome === 'deleted' ? 'success' : 'info', scope.danger.leaving,
            );
            return;
        }
        deleteInFlight.current = false;
        setDeleteBusy(false);
        if (refused) reReadContext();
    };

    if (loading) {
        return (
            <div className="space-y-3" aria-busy="true">
                <Skeleton className="h-8 w-56" />
                <Skeleton className="h-40 w-full" />
                <Skeleton className="h-32 w-full" />
            </div>
        );
    }

    if (loadError || !settings || !draft) {
        return (
            <EmptyState icon={<ImageIcon size={28} />} title="Settings unavailable"
                description={loadError || scope.unavailable}
                action={<GlassButton size="sm" onClick={reload}>Retry</GlassButton>} />
        );
    }

    const disabled = interactionDisabled || busy;
    const logo = settings.logo;
    const retentionStored = retentionDraftOf(settings);
    // Discard clears a stranded draft -- including one a lock or demotion has just re-gated read-only,
    // where Save is no longer rendered -- by resetting the editor to the stored settings.
    const discardProfile = () => { setProfileError(''); setDraft(profileDraftOf(settings)); };
    const discardRetention = () => { setRetentionError(''); setRetentionDraft(retentionDraftOf(settings)); };
    const testId = (control: string) => `${scope.testIdPrefix}-${control}`;
    const { PreviewIcon, danger } = scope;

    return (
        <div className="space-y-4" data-testid={testId('section')}>
            <SectionIntro title={scope.introTitle}
                description={scope.introDescription} />

            {notice ? (
                <p role={notice.tone === 'alert' ? 'alert' : 'status'}
                    className={notice.tone === 'alert' ? 'text-xs text-danger' : 'text-xs text-ok'}>
                    {notice.text}
                </p>
            ) : null}

            <GlassPanel className="space-y-4 p-4">
                <div className="flex items-baseline justify-between gap-3">
                    <h3 className="text-sm font-semibold text-text-1">Profile</h3>
                    {!canEditProfile && profileReason ? <span className="text-xs text-text-3">{profileReason}</span> : null}
                </div>
                <fieldset disabled={disabled} className="min-w-0 space-y-3">
                    <label className="block text-xs font-medium text-text-2">
                        Name
                        <input type="text" value={draft.name} disabled={!canEditName} maxLength={NAME_MAX * 2}
                            className={FIELD_CLASS} data-testid={testId('name')}
                            onChange={(event) => { setProfileError(''); setDraft((current) => current && { ...current, name: event.target.value }); }} />
                    </label>
                    <label className="block text-xs font-medium text-text-2">
                        Description
                        <textarea value={draft.description} disabled={!canEditDescription} rows={3}
                            className={FIELD_CLASS} data-testid={testId('description')}
                            onChange={(event) => { setProfileError(''); setDraft((current) => current && { ...current, description: event.target.value }); }} />
                    </label>
                    <div className="flex flex-wrap items-center gap-3">
                        <label className="flex items-center gap-2 text-xs font-medium text-text-2">
                            Colour
                            <input type="color" value={draft.hero_color} disabled={!canEditColor} aria-label={scope.colourLabel}
                                className="h-8 w-12 cursor-pointer rounded border border-edge bg-surface-1 disabled:opacity-60"
                                data-testid={testId('color')}
                                onChange={(event) => { setProfileError(''); setDraft((current) => current && { ...current, hero_color: event.target.value }); }} />
                        </label>
                    </div>
                    <div className="rounded-lg border border-edge bg-surface-1 p-3" data-testid={testId('preview')}
                        aria-label={scope.previewLabel}>
                        <p className="mb-2 text-[0.65rem] font-medium uppercase tracking-wide text-text-3">Header preview</p>
                        <div className="flex min-w-0 items-center gap-3">
                            <span className="flex h-9 w-9 shrink-0 items-center justify-center overflow-hidden rounded-lg border bg-surface-1"
                                style={{ borderColor: draft.hero_color }}>
                                {logo.has_logo && logo.logo_url ? (
                                    <img src={logo.logo_url} alt="" className="h-full w-full object-contain" />
                                ) : <PreviewIcon size={18} className="text-text-2" />}
                            </span>
                            <div className="min-w-0 flex-1">
                                <p className="break-words text-sm font-semibold text-text-1" data-testid={testId('preview-name')}>
                                    {draft.name || scope.previewPlaceholder}
                                </p>
                                {draft.description.trim()
                                    ? <p className="mt-0.5 line-clamp-2 break-words text-xs text-text-3">{draft.description}</p>
                                    : null}
                            </div>
                        </div>
                    </div>
                    {profileError ? <p role="alert" className="text-xs text-danger">{profileError}</p> : null}
                    {(canEditProfile || profileDirty) ? (
                        <div className="flex justify-end gap-2">
                            {profileDirty ? (
                                <GlassButton variant="ghost" size="sm" disabled={disabled}
                                    onClick={discardProfile} data-testid={testId('discard-profile')}>
                                    Discard changes
                                </GlassButton>
                            ) : null}
                            {canEditProfile ? (
                                <GlassButton variant="primary" size="sm" disabled={disabled || !profileDirty}
                                    onClick={() => void saveProfile()} data-testid={testId('save-profile')}>
                                    {profileBusy ? <Loader2 size={14} className="animate-spin" /> : null}
                                    Save profile
                                </GlassButton>
                            ) : null}
                        </div>
                    ) : null}
                </fieldset>
            </GlassPanel>

            <GlassPanel className="space-y-3 p-4">
                <div className="flex items-baseline justify-between gap-3">
                    <h3 className="text-sm font-semibold text-text-1">Logo</h3>
                    {!canEditLogo && logoReason ? <span className="text-xs text-text-3">{logoReason}</span> : null}
                </div>
                <div className="flex flex-wrap items-center gap-3">
                    <span className="flex h-12 w-12 shrink-0 items-center justify-center overflow-hidden rounded-lg border bg-surface-1"
                        style={{ borderColor: draft.hero_color }}>
                        {logo.has_logo && logo.logo_url ? (
                            <img src={logo.logo_url} alt="" className="h-full w-full object-contain" />
                        ) : <ImageIcon size={20} className="text-text-2" />}
                    </span>
                    {canEditLogo ? (
                        <div className="flex flex-wrap items-center gap-2">
                            <input ref={fileInputRef} type="file" accept="image/png,image/jpeg" className="hidden"
                                data-testid={testId('logo-input')}
                                onChange={(event) => {
                                    const file = event.target.files?.[0];
                                    if (file) void uploadLogo(file);
                                    event.target.value = '';
                                }} />
                            <GlassButton size="sm" disabled={disabled} onClick={() => fileInputRef.current?.click()}
                                data-testid={testId('logo-upload')}>
                                {logoBusy ? <Loader2 size={14} className="animate-spin" /> : <Upload size={14} />}
                                {logo.has_logo ? 'Replace logo' : 'Upload logo'}
                            </GlassButton>
                            {logo.has_logo ? (
                                <GlassButton size="sm" variant="ghost" disabled={disabled} onClick={() => void removeLogo()}
                                    data-testid={testId('logo-remove')}>
                                    <Trash2 size={14} />Remove
                                </GlassButton>
                            ) : null}
                            {pendingLogo ? (
                                <GlassButton size="sm" variant="primary" disabled={disabled}
                                    onClick={() => void uploadLogo(pendingLogo)}
                                    data-testid={testId('logo-retry')}>
                                    Retry upload
                                </GlassButton>
                            ) : null}
                        </div>
                    ) : <span className="text-xs text-text-3">{scope.logoReadOnlyHint}</span>}
                </div>
                {logoError ? <p role="alert" className="text-xs text-danger">{logoError}</p> : null}
            </GlassPanel>

            {settings.downloads ? (
                <GlassPanel className="space-y-3 p-4" data-testid={testId('downloads')}>
                    <h3 className="text-sm font-semibold text-text-1">File downloads</h3>
                    <label className="flex items-start gap-2.5">
                        <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--accent)]"
                            checked={settings.downloads.disable_file_downloads} disabled={disabled || !canEditDownloads || editorDirty}
                            data-testid={testId('downloads-toggle')}
                            onChange={(event) => void saveDownloads(event.target.checked)} />
                        <span className="min-w-0">
                            <span className="block text-sm text-text-1">{scope.downloadsToggleLabel}</span>
                            <span className="block text-xs text-text-3">{scope.downloadsHint}</span>
                        </span>
                    </label>
                    {!canEditDownloads && downloadsReason ? <p className="text-xs text-text-3">{downloadsReason}</p> : null}
                    {downloadsBusy ? <p role="status" className="text-xs text-text-3">Saving...</p> : null}
                    {downloadsError ? <p role="alert" className="text-xs text-danger">{downloadsError}</p> : null}
                </GlassPanel>
            ) : null}

            {settings.knowledge_graph ? (
                <GlassPanel className="space-y-3 p-4" data-testid={testId('knowledge-graph')}>
                    <h3 className="text-sm font-semibold text-text-1">Knowledge graph</h3>
                    <label className="flex items-start gap-2.5">
                        <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--accent)]"
                            checked={settings.knowledge_graph.enabled}
                            disabled={disabled || !canEditKnowledgeGraph || editorDirty}
                            data-testid={testId('knowledge-graph-toggle')}
                            onChange={(event) => void saveKnowledgeGraph(
                                { enabled: event.target.checked },
                                event.target.checked ? 'Knowledge graph turned on.' : 'Knowledge graph turned off.',
                            )} />
                        <span className="min-w-0">
                            <span className="block text-sm text-text-1">{scope.knowledgeGraphToggleLabel}</span>
                            <span className="block text-xs text-text-3">{scope.knowledgeGraphHint}</span>
                        </span>
                    </label>
                    {settings.knowledge_graph.enabled ? (
                        <SourceSwitches allowed={settings.knowledge_graph.allowed_sources ?? []} values={settings.knowledge_graph}
                            disabled={disabled || !canEditKnowledgeGraph || editorDirty}
                            onChange={(field, included, label) => void saveKnowledgeGraph(
                                { [field]: included },
                                `${label} ${included ? 'are part of' : 'are left out of'} the knowledge graph from its next version.`,
                            )} />
                    ) : null}
                    {!canEditKnowledgeGraph && knowledgeGraphReason
                        ? <p className="text-xs text-text-3">{knowledgeGraphReason}</p> : null}
                    {knowledgeGraphBusy ? <p role="status" className="text-xs text-text-3">Saving...</p> : null}
                    {knowledgeGraphError ? <p role="alert" className="text-xs text-danger">{knowledgeGraphError}</p> : null}
                </GlassPanel>
            ) : null}

            {settings.retention && retentionDraft ? (
                <GlassPanel className="space-y-3 p-4" data-testid={testId('retention')}>
                    <div className="flex items-baseline justify-between gap-3">
                        <h3 className="text-sm font-semibold text-text-1">Retention</h3>
                        {!canEditRetention && retentionReason ? <span className="text-xs text-text-3">{retentionReason}</span> : null}
                    </div>
                    <p className="text-xs text-text-3">
                        Choose how long conversations and documents are kept. "Using organization default" follows the
                        organization policy ({orgDefaultLabel(settings.retention.organization_defaults.conversation_retention_days)} /
                        {' '}{orgDefaultLabel(settings.retention.organization_defaults.document_retention_days)}); "No automatic
                        deletion" keeps them indefinitely.
                    </p>
                    <fieldset disabled={disabled || !canEditRetention} className="min-w-0 grid gap-3 sm:grid-cols-2">
                        <label className="block text-xs font-medium text-text-2">
                            Conversations
                            <select value={retentionDraft.conversation} className={FIELD_CLASS}
                                data-testid={testId('retention-conversation')}
                                onChange={(event) => { setRetentionError(''); setRetentionDraft((current) => current && { ...current, conversation: event.target.value }); }}>
                                {retentionChoices(retentionDraft.conversation, retentionStored?.conversation ?? retentionDraft.conversation, settings.retention.bounds.conversation).map((choice) => (
                                    <option key={choice.value} value={choice.value}>{choice.label}</option>
                                ))}
                            </select>
                        </label>
                        <label className="block text-xs font-medium text-text-2">
                            Documents
                            <select value={retentionDraft.document} className={FIELD_CLASS}
                                data-testid={testId('retention-document')}
                                onChange={(event) => { setRetentionError(''); setRetentionDraft((current) => current && { ...current, document: event.target.value }); }}>
                                {retentionChoices(retentionDraft.document, retentionStored?.document ?? retentionDraft.document, settings.retention.bounds.document).map((choice) => (
                                    <option key={choice.value} value={choice.value}>{choice.label}</option>
                                ))}
                            </select>
                        </label>
                    </fieldset>
                    {retentionError ? <p role="alert" className="text-xs text-danger">{retentionError}</p> : null}
                    {(canEditRetention || retentionDirty) ? (
                        <div className="flex justify-end gap-2">
                            {retentionDirty ? (
                                <GlassButton variant="ghost" size="sm" disabled={disabled}
                                    onClick={discardRetention} data-testid={testId('discard-retention')}>
                                    Discard changes
                                </GlassButton>
                            ) : null}
                            {canEditRetention ? (
                                <GlassButton variant="primary" size="sm" disabled={disabled}
                                    onClick={() => void saveRetention()} data-testid={testId('save-retention')}>
                                    {retentionBusy ? <Loader2 size={14} className="animate-spin" /> : null}
                                    Save retention
                                </GlassButton>
                            ) : null}
                        </div>
                    ) : null}
                </GlassPanel>
            ) : null}

            {allows('view_file_count') ? (
                <GlassPanel elevation="flat" className="space-y-3 border border-danger/30 p-4" data-testid={testId('danger')}>
                    <h3 className="text-sm font-semibold text-danger">{danger.title}</h3>
                    <p className="text-xs text-text-3">{danger.body}</p>
                    <p className="text-xs text-text-2" data-testid={testId('file-count')}>
                        {fileCountError
                            ? fileCountError
                            : fileCount === null
                                ? danger.counting
                                : danger.count(fileCount)}
                    </p>
                    {editorDirty ? (
                        <p className="text-xs text-text-3" data-testid={testId('delete-unsaved')}>{danger.unsaved}</p>
                    ) : null}
                    {dangerError ? (
                        <p role="alert" className="text-xs text-danger" data-testid={testId('danger-error')}>{dangerError}</p>
                    ) : null}
                    {deleted ? (
                        <p role="status" className="flex items-center gap-2 text-xs text-text-2" data-testid={testId('deleted')}>
                            <Loader2 size={14} className="animate-spin" aria-hidden="true" />{deleted}
                        </p>
                    ) : null}
                    <GlassButton size="sm" variant="ghost"
                        disabled={disabled || editorDirty || deleteChecking || Boolean(deleted)}
                        onClick={() => void startDelete()} data-testid={testId('delete')}>
                        {deleteChecking ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}
                        {danger.button}
                    </GlassButton>
                </GlassPanel>
            ) : null}

            {deleteOpen ? (
                <ConfirmDialog title={danger.confirmTitle}
                    description={danger.confirmDescription(settings.profile.name)}
                    confirmLabel={danger.confirmLabel} tone="danger" busy={deleteBusy}
                    onConfirm={() => void confirmDelete()}
                    onClose={() => { if (!deleteBusy) { setDeleteOpen(false); setDeleteError(''); } }}>
                    <p className="text-xs text-text-2">{danger.confirmDetail}</p>
                    {deleteError ? (
                        <p role="alert" className="mt-2 text-xs text-danger" data-testid={testId('delete-error')}>{deleteError}</p>
                    ) : null}
                </ConfirmDialog>
            ) : null}
        </div>
    );
}
