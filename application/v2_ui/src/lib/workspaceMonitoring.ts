// workspaceMonitoring.ts
// A group's monitoring: its setup, its runs and the findings people review.
//
// The server decides who may do what and says why a run can't start (`blocked`) or what happened to
// the last one (`attention`). This file only puts those facts into words, so the page never says
// that monitoring is on without saying what stops it.

import { api, ApiError } from './apiClient';
import {
    WORKFLOW_SCHEDULE_DAYS, workflowScheduleLabel, type WorkflowCalendarSchedule, type WorkflowScheduleFrequency,
} from './workflowSettings';

export const MONITORING_LABEL = 'Monitoring';
export const MONITORING_SECTION_ID = 'monitoring';
export const FINDINGS_PAGE_SIZE = 25;
export const MAX_REVIEWED_TOGETHER = 50;
export const WHAT_MATTERS_MAX = 2000;
export const REVIEW_NOTE_MAX = 2000;

export type FindingState = 'new' | 'accepted' | 'dismissed';
export type FindingRelation = 'answers_follow_up' | 'adds_to_follow_up' | 'conflicts_with_earlier' | 'connects_to_earlier';
export type FindingSubjectKind = 'follow_up' | 'document';
/** Where a finding came from: a new document that matches a follow-up or an earlier document, a web page, or an agent. */
export type FindingSource = FindingSubjectKind | 'web' | 'agent';
export type DismissReason = 'not_relevant' | 'already_known' | 'wrong' | 'other';

export const DISMISS_REASON_LABELS: Record<DismissReason, string> = {
    not_relevant: 'Not relevant',
    already_known: 'We already knew this',
    wrong: 'It\'s wrong',
    other: 'Another reason',
};
export const RELATION_LABELS: Record<FindingRelation, string> = {
    answers_follow_up: 'May answer the follow-up',
    adds_to_follow_up: 'Adds to the follow-up',
    conflicts_with_earlier: 'Conflicts with an earlier document',
    connects_to_earlier: 'Connects to an earlier document',
};
/** Where a finding came from, as the filter says it. */
export const SOURCE_LABELS: Record<FindingSource, string> = {
    follow_up: 'New document', document: 'Earlier material', web: 'Web', agent: 'Agents',
};

export interface MonitoringPerson {
    user_id: string;
    display_name: string;
}

export interface MonitoringLimits {
    max_tokens_per_run: number;
    max_documents_per_run: number;
    max_run_minutes: number;
    max_outside_checks_per_run: number;
    /** Lookups an agent may make for one follow-up. */
    max_tool_calls_per_request: number;
}
export type MonitoringLimitName = keyof MonitoringLimits;

/** How often an outside source is asked about each follow-up, and about which ones. */
export interface OutsideSetup {
    how_often: 'every_run' | 'weekly' | 'monthly';
    /** Only the follow-ups someone turned it on for, or all but those someone turned it off for. */
    follow_ups: 'chosen' | 'all';
}
/** What the Owner chose about searching the web. */
export interface WebSearchSetup extends OutsideSetup {
    on: boolean;
}
/** What the Owner chose about asking the group's agents. With none chosen, no agent is asked. */
export interface AgentsSetup extends OutsideSetup {
    agent_ids: string[];
}
/** What the server adds to a source's setup. */
export interface OutsideCoverage {
    /** Whether the administrator allows it. The counts are null when they don't. */
    allowed: boolean;
    open_follow_ups: number | null;
    covered_follow_ups: Record<OutsideSetup['follow_ups'], number> | null;
}

/** One of an agent's actions, with why monitoring leaves it out. */
export interface MonitoringAction {
    id: string;
    name: string;
    left_out: string | null;
    message: string | null;
    /** Functions it can use and functions it can't. Known only after the action was opened. */
    lookups?: number | null;
    held_back?: number | null;
}

/** One of the group's agents, with whether monitoring can ask it. */
export interface MonitoringAgent {
    id: string;
    /** Empty when the agent was removed from the group. */
    name: string;
    description: string;
    refused: { code: string; message: string } | null;
    actions: MonitoringAction[];
}

export interface Monitoring {
    state: 'on' | 'paused' | 'off';
    schedule: WorkflowCalendarSchedule | null;
    compare_earlier: boolean;
    what_matters: string;
    web_search: WebSearchSetup & OutsideCoverage;
    /** ``selected`` is empty while the administrator doesn't allow it. ``most`` is how many can be chosen. */
    agents: AgentsSetup & OutsideCoverage & { selected: MonitoringAgent[]; most: number };
    limits: Partial<MonitoringLimits>;
    effective_limits: MonitoringLimits;
    highest_limits: MonitoringLimits;
    allowed_frequencies: WorkflowScheduleFrequency[];
    runs_as: { user_id: string | null; display_name: string | null };
    /** What happened at the last scheduled time, until a run ends well. */
    attention: { code: string; since: string; run_id: string | null; message: string } | null;
    /** Why a run could not start right now. */
    blocked: { code: string; message: string } | null;
    next_run_at: string | null;
    active_run_id: string | null;
    run_is_waiting: boolean;
    /** Null until the Owner saved a setup. */
    revision: string | null;
    can_set_up: boolean;
    can_review: boolean;
}

/** What a run did on the web. There is none while the Owner has it turned off. */
export interface MonitoringRunWeb {
    allowed: boolean;
    /** Follow-ups whose search was finished, and those whose search or reading failed. */
    checked: number;
    failed: number;
    searches: number;
    failed_searches: number;
    waiting: number;
}

/** What one agent did in a run. */
export interface MonitoringRunAgent {
    id: string;
    name: string;
    /** Why it couldn't be asked at all. */
    refused: string | null;
    checked: number;
    failed: number;
    waiting: number;
}

/** What a run asked the group's agents. There is none while the Owner has none chosen. */
export interface MonitoringRunAgents {
    allowed: boolean;
    each: MonitoringRunAgent[];
    /** Requests that were answered, that failed, and that wait for the next run. */
    checked: number;
    failed: number;
    waiting: number;
}

/** One text a run sent to the web search, or one request to an agent. */
export interface MonitoringSearch {
    id: string;
    /** ``web``, or the agent it was sent to. */
    source: string;
    agent_id?: string;
    agent_name?: string;
    tool_calls?: number | null;
    /** The functions monitoring stopped because they may change something. */
    refused_calls?: string[] | null;
    left_out?: { id: string; name: string; reason: string }[] | null;
    without_reference?: number | null;
    without_source?: number | null;
    follow_up_id: string;
    follow_up_title: string;
    text: string;
    at: string;
    /** ``sent`` until the answer is back, and for good when the run stopped before that. */
    state: 'sent' | 'answered' | 'failed';
    results: number | null;
}

export interface MonitoringRunWork {
    saved?: number;
    known?: number;
    refused?: number;
    new_documents?: number;
    follow_ups_checked?: number;
    stopped_by?: string | null;
    tokens?: { follow_ups: number; earlier: number; web?: number; agents?: number; total: number };
    web?: MonitoringRunWeb;
    agents?: MonitoringRunAgents;
    window?: { more?: boolean; remaining?: number; remaining_exact?: boolean; passed_over?: number };
    limits?: MonitoringLimits;
}

export interface MonitoringRun {
    id: string;
    status: string;
    started_at: string | null;
    completed_at: string | null;
    trigger_source: string | null;
    response_preview: string | null;
    error: string | null;
    monitoring: MonitoringRunWork | null;
}

/** Words from a document, or what the web search or an agent returned. An agent's ``address`` is its reference. */
export type FindingQuote =
    | { document_id: string; file_name: string; page_number: number | null; text: string }
    | { address: string; title: string; source_date: string; text: string };

export type FindingTrigger =
    | { kind: 'document'; document_id: string; file_name: string; added_at: string }
    | { kind: 'web'; address: string; title: string; source_date: string }
    | {
        kind: 'agent'; agent_id: string; agent_name: string; address: string; title: string; source_date: string;
        /** False when the agent answered without a lookup, so nothing backs its reference. */
        looked_up: boolean;
    };

export interface FindingReview {
    id: string;
    action: 'accept' | 'dismiss' | 'reopen';
    reason: string;
    note: string;
    by: MonitoringPerson;
    at: string;
}

export interface Finding {
    id: string;
    relation: FindingRelation;
    statement: string;
    quotes: FindingQuote[];
    trigger: FindingTrigger;
    subject: { kind: FindingSubjectKind; id: string; title: string };
    follow_up_id: string | null;
    state: FindingState;
    reviews: FindingReview[];
    /** The dismissed finding an earlier version of the document, or the same web page or record, made. */
    follows: string | null;
    found_at: string;
    first_run_id: string;
    revision: string;
    operations: ('accept' | 'dismiss' | 'reopen')[];
}

export interface FindingFilters {
    state: FindingState;
    source: FindingSource | '';
    followUpId: string;
    runId: string;
    page: number;
}

export interface FindingPage {
    findings: Finding[];
    page: number;
    page_size: number;
    total: number;
    counts: Record<FindingState, number>;
}

export interface FindingSummary {
    state: FindingState;
    total: number;
    web: number;
    agents: number;
    follow_ups: { id: string; title: string; count: number }[];
}

export interface LookBack {
    days: number;
    /** Null when the documents can't be counted now. */
    documents: number | null;
    more: boolean;
}

export type MonitoringChange = 'pause' | 'resume' | 'turn-off';

function monitoringPath(groupId: string, rest = ''): string {
    return `/api/groups/${encodeURIComponent(groupId)}/monitoring${rest}`;
}

export function findingsPath(groupId: string, filters: FindingFilters): string {
    const params = new URLSearchParams({
        state: filters.state, page: String(filters.page), page_size: String(FINDINGS_PAGE_SIZE),
    });
    if (filters.source === 'web' || filters.source === 'agent') params.set('source', filters.source);
    else if (filters.source) params.set('about', filters.source);
    if (filters.source === 'follow_up') params.set('source', 'document');
    if (filters.followUpId) params.set('follow_up_id', filters.followUpId);
    if (filters.runId) params.set('run_id', filters.runId);
    return monitoringPath(groupId, `/findings?${params}`);
}

export const monitoringApi = {
    read: (groupId: string, signal?: AbortSignal) => api.get<Monitoring>(monitoringPath(groupId), signal),
    save: (groupId: string, fields: Partial<MonitoringSetup>, revision: string | null) =>
        api.put<Monitoring>(monitoringPath(groupId), { ...fields, ...(revision ? { revision } : {}) }),
    turnOn: (groupId: string, lookBackDays: number) =>
        api.post<Monitoring>(monitoringPath(groupId, '/turn-on'), { look_back_days: lookBackDays }),
    change: (groupId: string, change: MonitoringChange) =>
        api.post<Monitoring>(monitoringPath(groupId, `/${change}`), {}),
    run: (groupId: string) => api.post<{ run: MonitoringRun }>(monitoringPath(groupId, '/run'), {}),
    lookBack: (groupId: string, days: number, signal?: AbortSignal) =>
        api.get<LookBack>(monitoringPath(groupId, `/look-back?days=${days}`), signal),
    agents: (groupId: string, signal?: AbortSignal) =>
        api.get<{ allowed: boolean; agents: MonitoringAgent[] }>(monitoringPath(groupId, '/agents'), signal),
    /** One agent, with how many lookups each of its actions has. The server opens the actions for this. */
    agent: (groupId: string, id: string, signal?: AbortSignal) =>
        api.get<{ agent: MonitoringAgent }>(monitoringPath(groupId, `/agents/${encodeURIComponent(id)}`), signal),
    runs: (groupId: string, signal?: AbortSignal) =>
        api.get<{ runs: MonitoringRun[] }>(monitoringPath(groupId, '/runs'), signal),
    searches: (groupId: string, runId: string, signal?: AbortSignal) =>
        api.get<{ searches: MonitoringSearch[] }>(monitoringPath(groupId, `/runs/${encodeURIComponent(runId)}`), signal),
    findings: (groupId: string, filters: FindingFilters, signal?: AbortSignal) =>
        api.get<FindingPage>(findingsPath(groupId, filters), signal),
    summary: (groupId: string, state: FindingState, signal?: AbortSignal) =>
        api.get<FindingSummary>(monitoringPath(groupId, `/findings/summary?state=${state}`), signal),
    finding: (groupId: string, id: string, signal?: AbortSignal) =>
        api.get<{ finding: Finding }>(monitoringPath(groupId, `/findings/${encodeURIComponent(id)}`), signal),
    review: (groupId: string, finding: Finding, decision: FindingDecision) =>
        api.post<{ finding: Finding }>(monitoringPath(groupId, `/findings/${encodeURIComponent(finding.id)}/review`),
            { ...decision, revision: finding.revision }),
    reviewSeveral: (groupId: string, ids: readonly string[], decision: FindingDecision) =>
        api.post<{ reviewed: Finding[]; failed: { id: string; error: string }[] }>(
            monitoringPath(groupId, '/findings/review'), { ...decision, ids }),
    reopen: (groupId: string, finding: Finding) =>
        api.post<{ finding: Finding }>(monitoringPath(groupId, `/findings/${encodeURIComponent(finding.id)}/reopen`),
            { revision: finding.revision }),
};

export type FindingDecision = { decision: 'accept' } | { decision: 'dismiss'; reason: DismissReason; note: string };

export function isMonitoringConflict(cause: unknown): boolean {
    return cause instanceof ApiError && cause.status === 409;
}

// ---------------------------------------------------------------------------
// The setup form
// ---------------------------------------------------------------------------

/** What the Owner's form holds, in the shape the server saves. */
export interface MonitoringSetup {
    schedule: WorkflowCalendarSchedule;
    compare_earlier: boolean;
    what_matters: string;
    web_search: WebSearchSetup;
    agents: AgentsSetup;
    limits: Partial<MonitoringLimits>;
}

export function defaultSchedule(allowed: readonly WorkflowScheduleFrequency[], timezone: string): WorkflowCalendarSchedule {
    const frequency = allowed.includes('weekdays') ? 'weekdays' : 'weekly';
    return withFrequency({
        kind: 'calendar', frequency, days_of_week: [], day_of_month: null, time_of_day: '06:00', timezone,
    }, frequency);
}

/** The same time on another cadence, with a day chosen when the cadence needs one. */
export function withFrequency(schedule: WorkflowCalendarSchedule, frequency: WorkflowScheduleFrequency): WorkflowCalendarSchedule {
    return {
        ...schedule, frequency,
        days_of_week: frequency === 'weekly' ? (schedule.days_of_week.length ? schedule.days_of_week : ['monday']) : [],
        day_of_month: frequency === 'monthly' ? schedule.day_of_month ?? 1 : null,
    };
}

export function monitoringSetup(monitoring: Monitoring, timezone: string): MonitoringSetup {
    const { web_search: web, agents } = monitoring;
    return {
        schedule: monitoring.schedule ?? defaultSchedule(monitoring.allowed_frequencies, timezone),
        compare_earlier: monitoring.compare_earlier,
        what_matters: monitoring.what_matters,
        web_search: { on: web.on, how_often: web.how_often, follow_ups: web.follow_ups },
        agents: { agent_ids: [...agents.agent_ids], how_often: agents.how_often, follow_ups: agents.follow_ups },
        limits: { ...monitoring.limits },
    };
}

/** Compared without regard to the order of keys, which the server may change. */
function sameValue(left: unknown, right: unknown): boolean {
    const ordered = (value: unknown): unknown => (value && typeof value === 'object' && !Array.isArray(value)
        ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => (a < b ? -1 : 1)))
        : value);
    return JSON.stringify(ordered(left)) === JSON.stringify(ordered(right));
}

/** Only what the Owner changed, so saving after someone else's edit keeps theirs. */
export function changedSetup(before: MonitoringSetup, after: MonitoringSetup): Partial<MonitoringSetup> {
    const names = Object.keys(before) as (keyof MonitoringSetup)[];
    return Object.fromEntries(names.filter((name) => !sameValue(before[name], after[name])).map((name) => [name, after[name]]));
}

/** What has to be put right before the form can be saved, or ''. */
export function setupProblem(setup: MonitoringSetup, highest: MonitoringLimits): string {
    const { schedule } = setup;
    if (schedule.frequency === 'weekly' && !schedule.days_of_week.length) return 'Choose at least one day of the week.';
    if (!schedule.time_of_day) return 'Choose the time monitoring runs.';
    if (!schedule.timezone.trim()) return 'Choose a time zone.';
    if ([...setup.what_matters.trim()].length > WHAT_MATTERS_MAX) {
        return `What matters to this team can have up to ${WHAT_MATTERS_MAX.toLocaleString()} characters.`;
    }
    for (const name of Object.keys(highest) as MonitoringLimitName[]) {
        const value = setup.limits[name];
        if (value !== undefined && (!Number.isInteger(value) || value < 1 || value > highest[name])) {
            return `${LIMIT_LABELS[name]} must be a whole number from 1 to ${highest[name].toLocaleString()}.`;
        }
    }
    return '';
}

export const LIMIT_LABELS: Record<MonitoringLimitName, string> = {
    max_tokens_per_run: 'Most tokens per run',
    max_documents_per_run: 'Most new documents per run',
    max_run_minutes: 'Most minutes per run',
    max_outside_checks_per_run: 'Most outside checks per run',
    max_tool_calls_per_request: 'Most lookups per request',
};

export const OUTSIDE_OFTEN: Record<OutsideSetup['how_often'], string> = {
    every_run: 'Every run', weekly: 'Once a week', monthly: 'Once a month',
};

/** The time zones to offer. The one in use stays in the list, even when the browser doesn't know it. */
export function timeZones(current: string): string[] {
    const known = typeof Intl.supportedValuesOf === 'function' ? Intl.supportedValuesOf('timeZone') : [];
    return [...new Set(['UTC', ...known, ...(current ? [current] : [])])].sort();
}

/** The setup in one sentence, as the page shows it above the cards. */
export function setupSentence(setup: MonitoringSetup, highest: MonitoringLimits): string {
    const limit = (name: MonitoringLimitName) => (setup.limits[name] ?? highest[name]).toLocaleString();
    const earlier = setup.compare_earlier ? ' and earlier material' : '';
    const often = (source: OutsideSetup) => (source.how_often === 'every_run' ? 'on every run' : OUTSIDE_OFTEN[source.how_often].toLowerCase());
    const which = (source: OutsideSetup) => (source.follow_ups === 'all' ? 'all open follow-ups' : 'the follow-ups you turn on');
    const { web_search: searching, agents } = setup;
    const web = searching.on ? ` Search the web ${often(searching)} for ${which(searching)}.` : '';
    const asking = agents.agent_ids.length ? ` Ask ${counted(agents.agent_ids.length, 'agent', 'agents')} ${often(agents)} about ${which(agents)}.` : '';
    const matters = setup.what_matters.trim().replace(/\s+/g, ' ');
    return `${scheduleSentence(setup.schedule)}, check new documents against the open follow-ups${earlier}`
        + `${matters ? `, looking for: ${matters}${/[.!?]$/.test(matters) ? '' : '.'}` : '.'}`
        + `${web}${asking} Stop a run at ${limit('max_tokens_per_run')} tokens, ${limit('max_documents_per_run')} new documents`
        + ` or ${limit('max_run_minutes')} minutes.`;
}

function scheduleSentence(schedule: WorkflowCalendarSchedule): string {
    const at = `at ${schedule.time_of_day || '--:--'} (${schedule.timezone})`;
    if (schedule.frequency === 'daily') return `Every day ${at}`;
    if (schedule.frequency === 'weekdays') return `Every weekday ${at}`;
    if (schedule.frequency === 'monthly') return `On day ${schedule.day_of_month ?? 1} of every month ${at}`;
    const days = WORKFLOW_SCHEDULE_DAYS.filter((day) => schedule.days_of_week.includes(day))
        .map((day) => `${day[0].toUpperCase()}${day.slice(1)}`);
    return `Every ${new Intl.ListFormat('en', { type: 'conjunction' }).format(days) || 'week'} ${at}`;
}

export function scheduleLabel(schedule: WorkflowCalendarSchedule | null): string {
    return schedule ? workflowScheduleLabel('interval', schedule) : '';
}

const REMOVED_AGENT = 'An agent that was removed';

export function agentName(agent: { name?: string | null }): string {
    return agent.name || REMOVED_AGENT;
}

/** What a chosen agent's badge says, so an action that is left out isn't found out later. */
export function agentState(agent: MonitoringAgent): { label: string; tone: 'ok' | 'warn' | 'neutral' } {
    const leftOut = agent.actions.filter((action) => action.left_out).length;
    if (agent.refused) return { label: 'Can\'t be asked', tone: 'warn' };
    if (leftOut) return { label: `${counted(leftOut, 'action', 'actions')} left out`, tone: 'warn' };
    if (!agent.actions.length) return { label: 'No actions', tone: 'neutral' };
    return { label: agent.actions.length === 1 ? 'Can use its action' : 'Can use its actions', tone: 'ok' };
}

/** What a run can do with one action, or '' before that is known. */
export function actionUse(action: MonitoringAction): string {
    if (action.left_out) return action.message ?? '';
    if (typeof action.lookups !== 'number') return '';
    const held = action.held_back
        ? ` ${counted(action.held_back, 'function that may change something is', 'functions that may change something are')} left out.` : '';
    return `${counted(action.lookups, 'lookup', 'lookups')}.${held}`;
}

/** The outside sources a group can use, as a follow-up's form needs them. */
export interface OutsideSources {
    /** Null when the administrator doesn't allow it. */
    web: WebSearchSetup | null;
    agents: (OutsideSetup & { names: string[] }) | null;
}

export function outsideSources({ web_search: web, agents }: Pick<Monitoring, 'web_search' | 'agents'>): OutsideSources | null {
    if (!web.allowed && !agents.allowed) return null;
    return {
        web: web.allowed ? web : null,
        agents: agents.allowed ? {
            how_often: agents.how_often, follow_ups: agents.follow_ups,
            names: agents.selected.filter((agent) => !agent.refused).map(agentName),
        } : null,
    };
}

export interface FollowUpCoverage {
    web: boolean;
    agents: boolean;
    /** Sources that are in use for other follow-ups, but not for this one. */
    left: ('web' | 'agents')[];
}

/** Which of the sources in use look for a follow-up. Its own choice counts for all, else each source's setup does. */
export function followUpCoverage(own: boolean | null, sources: OutsideSources | null): FollowUpCoverage {
    const used = { web: Boolean(sources?.web?.on), agents: Boolean(sources?.agents?.names.length) };
    const looks = (name: 'web' | 'agents') => used[name] && (own ?? sources?.[name]?.follow_ups === 'all');
    const names = ['web', 'agents'] as const;
    return { web: looks('web'), agents: looks('agents'), left: names.filter((name) => used[name] && !looks(name)) };
}

/** How much looking back would read, and over how many runs the documents limit spreads it. */
export function lookBackSentence(lookBack: LookBack, documentsPerRun: number): string {
    if (lookBack.documents === null) return 'The documents couldn\'t be counted right now.';
    if (!lookBack.documents) return 'No documents were added in that time.';
    const runs = Math.ceil(lookBack.documents / documentsPerRun);
    const count = `${lookBack.more ? 'More than' : 'About'} ${counted(lookBack.documents, 'document', 'documents')}`;
    return runs === 1 && !lookBack.more ? `${count}, which fits in one run.`
        : `${count}. At ${documentsPerRun.toLocaleString()} per run, that takes ${lookBack.more ? 'more than' : 'about'} ${counted(runs, 'run', 'runs')}.`;
}

// ---------------------------------------------------------------------------
// What monitoring is doing, in words
// ---------------------------------------------------------------------------

export function counted(number: number, singular: string, plural: string): string {
    return `${number.toLocaleString()} ${number === 1 ? singular : plural}`;
}

export function monitoringTime(at: string | null): string {
    const date = at ? new Date(at) : null;
    return date && !Number.isNaN(date.getTime())
        ? date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : 'Not recorded';
}

export type MonitoringTone = 'ok' | 'warn' | 'danger' | 'neutral' | 'accent';

/** The one or two words at the start of the status strip. "On" is said only when a run would start. */
export function monitoringState(monitoring: Monitoring): { label: string; tone: MonitoringTone } {
    if (monitoring.blocked?.code === 'workspace_archived') return { label: 'Stopped: archived', tone: 'neutral' };
    if (!monitoring.revision) return { label: 'Not set up', tone: 'neutral' };
    if (monitoring.state === 'off') return { label: 'Off', tone: 'neutral' };
    if (monitoring.state === 'paused') return { label: 'Paused', tone: 'warn' };
    if (monitoring.blocked) return { label: 'On, but it can\'t run', tone: 'warn' };
    if (monitoring.active_run_id && !monitoring.run_is_waiting) return { label: 'Running now', tone: 'accent' };
    if (monitoring.attention) return { label: 'On, needs attention', tone: 'warn' };
    return { label: 'On', tone: 'ok' };
}

export interface MonitoringNotice {
    tone: 'info' | 'warn' | 'danger';
    text: string;
    /** The run it is about, to open its details. */
    runId?: string | null;
}

function runEnded(run: MonitoringRun): boolean {
    return Boolean(run.completed_at);
}

export function lastRun(runs: readonly MonitoringRun[]): MonitoringRun | null {
    return runs.find(runEnded) ?? null;
}

/** Why a run ended before its work was done, or ''. The next run continues from there. */
export function stoppedEarly(run: MonitoringRun): string {
    const work = run.monitoring;
    const limits = work?.limits;
    if (work?.stopped_by === 'tokens') {
        return `It reached its limit of ${limits?.max_tokens_per_run.toLocaleString() ?? ''} tokens, so the next run will continue from there.`;
    }
    if (work?.stopped_by === 'time') {
        return `It reached its limit of ${counted(limits?.max_run_minutes ?? 0, 'minute', 'minutes')}, so the next run will continue from there.`;
    }
    if (work?.stopped_by === 'workspace_read_only') {
        return 'It stopped because the group became read-only. Monitoring will continue from there once the group can be changed again.';
    }
    return '';
}

/** Everything that keeps monitoring from doing its work, most important first. Empty when nothing does. */
export function monitoringNotices(monitoring: Monitoring, runs: readonly MonitoringRun[], when: (at: string) => string): MonitoringNotice[] {
    const notices: MonitoringNotice[] = [];
    const { blocked, attention } = monitoring;
    const last = lastRun(runs);
    const archived = blocked?.code === 'workspace_archived' || blocked?.code === 'workspace_archiving';
    if (blocked && (monitoring.state !== 'off' || archived)) {
        notices.push({
            tone: archived ? 'info' : 'warn',
            text: archived ? blocked.message : `${blocked.message} Monitoring will start again on its own once that is fixed.`,
        });
    }
    if (monitoring.state !== 'on' || archived) return notices;
    if (monitoring.run_is_waiting) {
        notices.push({ tone: 'warn', text: 'A run stopped partway and is still waiting. The next run will replace it.', runId: monitoring.active_run_id });
    }
    if (attention?.code === 'run_failed') {
        notices.push({ tone: 'danger', text: `The run on ${when(attention.since)} failed. The next run will check the same documents again.`, runId: attention.run_id });
    } else if (attention?.code === 'web_search_failed') {
        if (!blocked) {
            notices.push({ tone: 'warn', text: `The web search failed in the run on ${when(attention.since)}. The next run will try again.`, runId: attention.run_id });
        }
    } else if (attention?.code === 'agents_failed') {
        if (!blocked) {
            notices.push({ tone: 'warn', text: `An agent couldn't answer in the run on ${when(attention.since)}. The next run will ask it again.`, runId: attention.run_id });
        }
    } else if (attention && !blocked) {
        // The Owner is the only reason `blocked` can't see for certain. The others are over when it is null.
        notices.push({ tone: 'warn', text: attention.code === 'owner_unavailable'
            ? `The run on ${when(attention.since)} didn't start. ${attention.message}`
            : `The run on ${when(attention.since)} didn't start. The problem has been fixed, so the next run will go ahead.` });
    }
    if (last && attention?.code !== 'run_failed') {
        const stopped = stoppedEarly(last);
        if (stopped) notices.push({ tone: 'warn', text: `The last run didn't finish. ${stopped}`, runId: last.id });
    }
    return notices;
}

/** What a run did, in one line. */
export function runOutcome(run: MonitoringRun, statusLabel: (status: string) => string): string {
    const work = run.monitoring;
    if (!runEnded(run)) return statusLabel(run.status);
    if (run.status === 'failed' || run.status === 'cancelled') return statusLabel(run.status);
    if (!work || work.new_documents === undefined) return run.response_preview || statusLabel(run.status);
    const answered = work.agents?.each.filter((agent) => agent.checked).length ?? 0;
    const from = [
        ...(work.new_documents ? [counted(work.new_documents, 'new document', 'new documents')] : []),
        ...(work.web?.checked ? ['the web'] : []), ...(answered ? [counted(answered, 'agent', 'agents')] : []),
    ];
    if (!from.length) {
        if (work.web?.failed) return 'The web search didn\'t finish';
        return work.agents?.failed ? 'The agents couldn\'t answer' : 'Nothing new';
    }
    return `${counted(work.saved ?? 0, 'finding', 'findings')} from ${new Intl.ListFormat('en', { type: 'conjunction' }).format(from)}`;
}

/** The rest of what a run did: what it used, what it left out and what waits. */
export function runDetails(run: MonitoringRun): string[] {
    const work = run.monitoring;
    const lines: string[] = [];
    const stopped = stoppedEarly(run);
    if (stopped) lines.push(stopped);
    if (usedTokens(run) && work?.tokens && work.limits) {
        const uses = [`${work.tokens.follow_ups.toLocaleString()} on follow-ups`, `${work.tokens.earlier.toLocaleString()} on earlier material`,
            ...(work.tokens.web === undefined ? [] : [`${work.tokens.web.toLocaleString()} on the web search`]),
            ...(work.tokens.agents === undefined ? [] : [`${work.tokens.agents.toLocaleString()} on the agents`])];
        lines.push(`Used ${work.tokens.total.toLocaleString()} of ${work.limits.max_tokens_per_run.toLocaleString()} tokens: `
            + `${new Intl.ListFormat('en', { type: 'conjunction' }).format(uses)}.`);
    }
    if (work?.follow_ups_checked) lines.push(`Checked ${counted(work.follow_ups_checked, 'open follow-up', 'open follow-ups')}.`);
    if (work?.known) lines.push(`${counted(work.known, 'finding was', 'findings were')} already known from an earlier run.`);
    if (work?.refused) lines.push(`${counted(work.refused, 'finding was', 'findings were')} left out because the source didn't support ${work.refused === 1 ? 'it' : 'them'}.`);
    if (work?.window?.remaining) {
        lines.push(`${work.window.remaining_exact === false ? 'At least ' : ''}${counted(work.window.remaining, 'more document is', 'more documents are')} waiting for the next run.`);
    } else if (work?.window?.more) {
        lines.push('More documents are waiting for the next run.');
    }
    if (work?.window?.passed_over) {
        lines.push(`${counted(work.window.passed_over, 'document was', 'documents were')} skipped because processing ${work.window.passed_over === 1 ? 'it' : 'them'} failed or didn't finish.`);
    }
    if (work?.web) lines.push(...webDetails(work.web));
    if (work?.agents) lines.push(...agentDetails(work.agents));
    if (run.error) lines.push(run.error);
    return lines;
}

function webDetails(web: MonitoringRunWeb): string[] {
    if (!web.allowed) return ['The web wasn\'t searched because your administrator doesn\'t currently allow it.'];
    const unread = web.failed - web.failed_searches;
    return [
        ...(unread > 0 ? [`The pages found for ${counted(unread, 'follow-up', 'follow-ups')} couldn't be read, so the next run will try again.`] : []),
        ...(web.waiting ? [`The next run will search the web for ${counted(web.waiting, 'more follow-up', 'more follow-ups')}.`] : []),
    ];
}

const CANT_BE_ASKED: Record<string, string> = {
    agent_missing: 'it is no longer in the group', agent_runs_elsewhere: 'it runs in another service',
};
const LEFT_OUT: Record<string, string> = {
    action_needs_sign_in: 'it needs someone to sign in', action_not_supported: 'monitoring can\'t use this kind of action',
    action_has_no_reads: 'it has no function that is known to only look things up', action_not_available: 'it couldn\'t be loaded',
};

function agentDetails(agents: MonitoringRunAgents): string[] {
    if (!agents.allowed) return ['No agent was asked because your administrator doesn\'t currently allow it.'];
    return [
        ...agents.each.filter((agent) => agent.refused).map((agent) => (
            `${agentName(agent)} wasn't asked because ${CANT_BE_ASKED[agent.refused ?? ''] ?? 'it couldn\'t be started'}.`)),
        ...(agents.waiting ? [`The next run will send ${counted(agents.waiting, 'more request', 'more requests')} to agents.`] : []),
    ];
}

/** What the button that opens a run's requests to agents says. */
export function requestsLabel(agents: MonitoringRunAgents): string {
    return `${counted(agents.checked + agents.failed, 'request', 'requests')} to ${
        counted(agents.each.filter((agent) => agent.checked + agent.failed).length, 'agent', 'agents')}`;
}

/** What a run sent to agents, one part for each agent, in the order they were first asked. */
export function requestsByAgent(searches: readonly MonitoringSearch[]): { id: string; name: string; leftOut: string[]; requests: MonitoringSearch[] }[] {
    const parts = new Map<string, MonitoringSearch[]>();
    for (const search of searches) {
        if (search.source !== 'web') parts.set(search.source, [...(parts.get(search.source) ?? []), search]);
    }
    return [...parts].map(([id, requests]) => ({
        id, name: agentName({ name: requests[0].agent_name }), requests,
        leftOut: [...new Set(requests.flatMap((request) => (request.left_out ?? []).map((action) => (
            `${action.name || 'An action'} was left out because ${LEFT_OUT[action.reason] ?? 'it couldn\'t be used'}.`))))],
    }));
}

/** What the button that opens a run's searches says. */
export function searchesLabel(web: MonitoringRunWeb): string {
    return `${counted(web.searches, 'web search', 'web searches')} for ${counted(web.checked + web.failed, 'follow-up', 'follow-ups')}`;
}

/** What came back from one search, or from one request to an agent. */
export function searchOutcome(search: MonitoringSearch, running: boolean): string {
    if (search.state === 'failed') return 'Failed. The next run tries again.';
    if (search.state === 'sent') return running ? 'Waiting for the answer' : 'The run stopped before the answer came back';
    if (!search.results) return 'Nothing found';
    if (search.source === 'web') return counted(search.results, 'page', 'pages');
    const unusable = (search.without_reference ?? 0) + (search.without_source ?? 0);
    return `${counted(search.results, 'record', 'records')}${unusable ? `, ${unusable.toLocaleString()} without a source that could be checked` : ''}`;
}

/** Whether a run read something, so that what it used says something about the next ones. */
export function usedTokens(run: MonitoringRun): boolean {
    return Boolean(run.monitoring?.tokens && (run.monitoring.new_documents || run.monitoring.web?.checked || run.monitoring.agents?.checked));
}

/** The middle of what the runs that read something used, or null before there is one. */
export function typicalTokens(runs: readonly MonitoringRun[]): number | null {
    const used = runs.filter(usedTokens)
        .map((run) => run.monitoring?.tokens?.total ?? 0).sort((left, right) => left - right);
    return used.length ? used[Math.floor((used.length - 1) / 2)] : null;
}

// ---------------------------------------------------------------------------
// Findings
// ---------------------------------------------------------------------------

export function findingSource(finding: Pick<Finding, 'trigger' | 'subject'>): FindingSource {
    return finding.trigger.kind === 'document' ? finding.subject.kind : finding.trigger.kind;
}

/** A web page's link, or null for an address that isn't a web address. */
export function safeWebPageUrl(address: string): string | null {
    try {
        const url = new URL(address);
        return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : null;
    } catch {
        return null;
    }
}

/** The site a web page is on. An address that can't be a link is shown as it is. */
export function webPageSite(address: string): string {
    const link = safeWebPageUrl(address);
    return link ? new URL(link).hostname : address;
}

/** Who decided last and why, or '' while nobody has. */
export function reviewSentence(review: FindingReview): string {
    const reason = DISMISS_REASON_LABELS[review.reason as DismissReason] ?? '';
    if (review.action === 'accept') return `Accepted by ${review.by.display_name}.`;
    if (review.action === 'reopen') return `Moved back to review by ${review.by.display_name}.`;
    return `Dismissed by ${review.by.display_name}${reason ? `: ${reason.toLowerCase()}` : ''}.`;
}

/** Which finding to show after these were reviewed: the next one in the list, else the one before. */
export function nextFinding(rows: readonly Finding[], reviewed: readonly string[], selected: string | null): string | null {
    if (!selected || !reviewed.includes(selected)) return selected;
    const at = rows.findIndex((row) => row.id === selected);
    const left = (row: Finding) => !reviewed.includes(row.id);
    return rows.slice(at + 1).find(left)?.id ?? [...rows.slice(0, Math.max(at, 0))].reverse().find(left)?.id ?? null;
}
