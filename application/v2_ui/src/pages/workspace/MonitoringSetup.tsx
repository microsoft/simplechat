// MonitoringSetup.tsx
// Where a group's Owner sets up its monitoring: what a run checks, when it runs and how much it
// may use, with one sentence at the top that says it all.
//
// The form holds the Owner's changes until they save. Only what they changed is sent, so a change
// someone else saved meanwhile is kept, and one that collides is explained with the form as it was.

import { useEffect, useId, useMemo, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { ArrowLeft, CalendarClock, Check, FileSearch, Globe, Info, Loader2, Pause, Play, Power, UserRound } from 'lucide-react';
import { ConfirmDialog } from '../../components/ui/ConfirmDialog';
import { GlassButton, GlassPanel, Toggle } from '../../components/ui/primitives';
import { SectionCard } from '../../components/ui/SectionCard';
import { Pill, SectionError, SectionIntro } from '../../components/workspace/primitives';
import { errorMessage } from '../../components/workspace/useSectionResource';
import { browserTimeZone } from '../../components/workflows/WorkflowScheduleFields';
import { followUpsApi } from '../../lib/followUps';
import {
    LIMIT_LABELS, WEB_SEARCH_OFTEN, changedSetup, counted, isMonitoringConflict, lookBackSentence, monitoringApi,
    monitoringSetup, monitoringState, setupProblem, setupSentence, timeZones, typicalTokens, withFrequency,
    type LookBack, type Monitoring, type MonitoringChange, type MonitoringLimitName, type MonitoringRun,
    type MonitoringSetup as Setup, type WebSearchSetup,
} from '../../lib/workspaceMonitoring';
import { WORKFLOW_SCHEDULE_DAYS, type WorkflowScheduleFrequency } from '../../lib/workflowSettings';

const FIELD = 'h-9 rounded-xl border border-edge bg-surface-1 px-3 text-sm text-text-1 focus:border-accent focus:outline-none disabled:opacity-60';
const FREQUENCY_LABELS: Record<WorkflowScheduleFrequency, string> = {
    daily: 'Every day', weekdays: 'Weekdays', weekly: 'Weekly', monthly: 'Monthly',
};
const LOOK_BACK: readonly [number, string][] = [
    [0, 'Today'], [7, '7 days back'], [30, '30 days back'], [90, '90 days back'], [365, 'A year back'],
];
const LIMIT_HINTS: Record<MonitoringLimitName, string> = {
    max_tokens_per_run: '', max_documents_per_run: 'The rest wait for the next run.',
    max_run_minutes: 'A run that takes longer continues next time.',
    max_outside_checks_per_run: 'The rest wait for the next run.',
};

const RUN_LIMITS: readonly MonitoringLimitName[] = ['max_tokens_per_run', 'max_documents_per_run', 'max_run_minutes'];
const COVERAGE: readonly [WebSearchSetup['follow_ups'], string][] = [['chosen', 'Only the ones you turn on'], ['all', 'All open follow-ups']];

/** A labelled field. The label is tied to one control by id, so help beside it isn't read as its name. */
function Field({ label, hint, htmlFor, children }: { label: string; hint?: string; htmlFor?: string; children: ReactNode }) {
    const Label = htmlFor ? 'label' : 'span';
    return (
        <div className="min-w-0">
            <Label htmlFor={htmlFor} className="block text-sm font-medium text-text-1">{label}</Label>
            {hint ? <p id={htmlFor ? `${htmlFor}-hint` : undefined} className="mt-0.5 text-xs text-text-3">{hint}</p> : null}
            <div className="mt-1.5">{children}</div>
        </div>
    );
}

export function MonitoringSetup({ groupId, monitoring, runs, interactionDisabled, onChanged, onBack, onDirtyChange, onBusyChange }: {
    groupId: string;
    monitoring: Monitoring;
    runs: readonly MonitoringRun[];
    interactionDisabled: boolean;
    onChanged: (monitoring: Monitoring) => void;
    onBack: () => void;
    onDirtyChange: (dirty: boolean) => void;
    onBusyChange: (busy: boolean) => void;
}) {
    const ids = useId();
    const [saved, setSaved] = useState(() => monitoringSetup(monitoring, browserTimeZone() || 'UTC'));
    const [draft, setDraft] = useState(saved);
    const [lookBackDays, setLookBackDays] = useState(0);
    const [lookBack, setLookBack] = useState<LookBack | null>(null);
    const [openFollowUps, setOpenFollowUps] = useState<number | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [notice, setNotice] = useState('');
    const [turningOff, setTurningOff] = useState(false);

    const changes = changedSetup(saved, draft);
    const dirty = Object.keys(changes).length > 0;
    const off = monitoring.state === 'off';
    const locked = busy || interactionDisabled || !monitoring.can_set_up;
    const problem = setupProblem(draft, monitoring.highest_limits);
    const state = monitoringState(monitoring);
    const usual = typicalTokens(runs);
    const zones = useMemo(() => timeZones(saved.schedule.timezone), [saved.schedule.timezone]);

    useEffect(() => { onDirtyChange(dirty); }, [dirty, onDirtyChange]);
    useEffect(() => () => { onDirtyChange(false); onBusyChange(false); }, [onDirtyChange, onBusyChange]);

    useEffect(() => {
        const controller = new AbortController();
        // Only a number beside the follow-ups. Without it the page says the rest.
        void followUpsApi.list(groupId, 'open', '', 1, controller.signal)
            .then((page) => { if (!controller.signal.aborted) setOpenFollowUps(page.counts.open); })
            .catch(() => undefined);
        return () => controller.abort();
    }, [groupId]);

    useEffect(() => {
        setLookBack(null);
        if (!off || !lookBackDays || !monitoring.can_set_up) return undefined;
        const controller = new AbortController();
        void monitoringApi.lookBack(groupId, lookBackDays, controller.signal)
            .then((result) => { if (!controller.signal.aborted) setLookBack(result); })
            .catch(() => { if (!controller.signal.aborted) setLookBack({ days: lookBackDays, documents: null, more: false }); });
        return () => controller.abort();
    }, [groupId, lookBackDays, off, monitoring.can_set_up]);

    const set = (fields: Partial<Setup>) => { setNotice(''); setDraft((current) => ({ ...current, ...fields })); };
    const schedule = (fields: Partial<Setup['schedule']>) => set({ schedule: { ...draft.schedule, ...fields } });
    const web = (fields: Partial<WebSearchSetup>) => set({ web_search: { ...draft.web_search, ...fields } });
    const { allowed: webAllowed, open_follow_ups: open, covered_follow_ups: covered } = monitoring.web_search;
    const limit = (name: MonitoringLimitName, value: string) => {
        const limits = { ...draft.limits };
        if (value.trim()) limits[name] = Number(value);
        else delete limits[name];
        set({ limits });
    };

    /** Take what the server saved as the form's starting point, with ``keep`` still to be saved. */
    const accept = (next: Monitoring, keep: Partial<Setup> = {}) => {
        const base = monitoringSetup(next, draft.schedule.timezone);
        setSaved(base);
        setDraft({ ...base, ...keep });
        onChanged(next);
    };

    const work = async (steps: () => Promise<string>) => {
        setBusy(true);
        onBusyChange(true);
        setError('');
        setNotice('');
        try {
            setNotice(await steps());
        } catch (cause) {
            if (isMonitoringConflict(cause)) {
                // Show what is true now. What the Owner typed stays, ready to be saved over it.
                const latest = await monitoringApi.read(groupId).catch(() => null);
                if (latest) accept(latest, changes);
            }
            setError(errorMessage(cause, 'Your change couldn\'t be saved. Try again.'));
        } finally {
            setBusy(false);
            onBusyChange(false);
        }
    };
    /** Save the form when it holds something new. The first save sends all of it. */
    const saveForm = async (): Promise<Monitoring> => {
        if (monitoring.revision && !dirty) return monitoring;
        const next = await monitoringApi.save(groupId, monitoring.revision ? changes : draft, monitoring.revision);
        accept(next);
        return next;
    };
    const save = () => work(async () => { await saveForm(); return 'Saved.'; });
    const turnOn = () => work(async () => {
        await saveForm();
        accept(await monitoringApi.turnOn(groupId, lookBackDays));
        return 'Monitoring is on.';
    });
    const change = (action: MonitoringChange, done: string) => work(async () => {
        accept(await monitoringApi.change(groupId, action), changes);
        return done;
    });

    const limitField = (name: MonitoringLimitName) => (
        <Field key={name} label={LIMIT_LABELS[name]} htmlFor={`${ids}-${name}`}
            hint={`Your administrator allows up to ${monitoring.highest_limits[name].toLocaleString()}. ${LIMIT_HINTS[name]}`.trim()}>
            <input id={`${ids}-${name}`} type="number" min={1} max={monitoring.highest_limits[name]} aria-describedby={`${ids}-${name}-hint`}
                value={draft.limits[name] ?? ''} placeholder={String(monitoring.highest_limits[name])}
                onChange={(event) => limit(name, event.target.value)} className={clsx(FIELD, 'w-40')} />
        </Field>
    );

    return (
        <div className="mx-auto w-full max-w-4xl space-y-4 p-4 lg:px-6" data-testid="monitoring-setup">
            <GlassButton size="sm" onClick={onBack}><ArrowLeft size={14} aria-hidden="true" />Back to findings</GlassButton>
            <SectionIntro title="Monitoring setup" description="What a run checks, when it runs and how much it may use."
                actions={<Pill tone={state.tone}>{state.label}</Pill>} />
            <GlassPanel className="p-4 text-base leading-relaxed text-text-1 sm:p-5">
                <p data-testid="monitoring-summary" className="break-words">{setupSentence(draft, monitoring.highest_limits)}</p>
            </GlassPanel>
            {!monitoring.can_set_up ? (
                <p role="status" className="rounded-xl border border-warn/30 bg-warn-soft px-3 py-2 text-sm text-text-1">
                    {monitoring.blocked?.message ?? 'This group is read-only right now.'} You can still see the setup, but you can&apos;t change it.
                </p>
            ) : null}

            <fieldset disabled={locked} className="min-w-0 space-y-4">
                <legend className="sr-only">Monitoring setup</legend>
                <SectionCard id={`${ids}-check`} title="What a run checks" icon={FileSearch} meta="New documents since the last run">
                    <div className="space-y-3">
                        <div className="flex items-start gap-3 py-2">
                            <Check size={18} aria-hidden="true" className="mx-3 mt-0.5 shrink-0 text-ok" />
                            <div>
                                <p className="text-sm font-medium text-text-1">Compare with open follow-ups</p>
                                <p className="mt-0.5 text-xs text-text-3">
                                    {openFollowUps === null ? 'Every run does this.' : `Every run does this. There ${openFollowUps === 1 ? 'is' : 'are'} ${counted(openFollowUps, 'open follow-up', 'open follow-ups')} right now.`}
                                </p>
                            </div>
                        </div>
                        <Toggle checked={draft.compare_earlier} disabled={locked} onChange={(value) => set({ compare_earlier: value })}
                            label="Compare with earlier material"
                            description="Uses the beginning of each new document to look for conflicts and connections with documents that are already here." />
                        <Field label="What matters to this team" hint="Describe it in your own words. Every check uses this." htmlFor={`${ids}-matters`}>
                            <textarea id={`${ids}-matters`} aria-describedby={`${ids}-matters-hint`} rows={3} value={draft.what_matters}
                                onChange={(event) => set({ what_matters: event.target.value })}
                                className="block w-full resize-y rounded-xl border border-edge bg-surface-1 p-3 text-sm text-text-1 focus:border-accent focus:outline-none disabled:opacity-60" />
                        </Field>
                        <div className="flex gap-2 rounded-xl bg-surface-2 p-3 text-xs leading-relaxed text-text-2" data-testid="monitoring-limits-note">
                            <Info size={14} aria-hidden="true" className="mt-0.5 shrink-0 text-text-3" />
                            <div className="space-y-1">
                                <p>Monitoring checks documents added after you turn it on. To include older ones, choose an earlier start when you turn it on.</p>
                                <p>A new follow-up is compared with documents added from then on. Older documents aren&apos;t searched for it.</p>
                            </div>
                        </div>
                    </div>
                </SectionCard>

                {webAllowed || draft.web_search.on || draft.limits.max_outside_checks_per_run !== undefined ? (
                    <SectionCard id={`${ids}-web`} title="Outside sources" icon={Globe}>
                        <div className="space-y-4">
                            <Toggle checked={draft.web_search.on} disabled={locked || (!webAllowed && !draft.web_search.on)} onChange={(on) => web({ on })}
                                label="Search the web for follow-ups"
                                description={webAllowed ? undefined : 'Your administrator doesn\'t currently allow monitoring to search the web.'} />
                            {draft.web_search.on ? (
                                <>
                                    <fieldset>
                                        <legend className="text-sm font-medium text-text-1">Which follow-ups should be searched?</legend>
                                        <p id={`${ids}-covers-hint`} className="mt-0.5 text-xs text-text-3">
                                            Searches use each follow-up&apos;s search terms, or its title if there aren&apos;t any. You can see every search in the run&apos;s details.
                                        </p>
                                        <div className="mt-2 grid gap-2 sm:grid-cols-2">
                                            {COVERAGE.map(([value, label]) => (
                                                <label key={value} className={clsx('flex items-start gap-2 rounded-xl border p-3 text-sm text-text-1',
                                                    draft.web_search.follow_ups === value ? 'border-accent bg-accent-soft' : 'border-edge-strong')}>
                                                    <input type="radio" name={`${ids}-covers`} value={value} className="mt-1" aria-describedby={`${ids}-covers-hint`}
                                                        checked={draft.web_search.follow_ups === value} onChange={() => web({ follow_ups: value })} />
                                                    <span>{label}
                                                        {covered && open !== null ? <span className="mt-0.5 block text-xs text-text-2">{covered[value].toLocaleString()} of {counted(open, 'follow-up', 'follow-ups')} right now</span> : null}
                                                    </span>
                                                </label>
                                            ))}
                                        </div>
                                    </fieldset>
                                    <div className="grid gap-5 sm:grid-cols-2">
                                        <Field label="How often to search for each follow-up" htmlFor={`${ids}-often`}>
                                            <select id={`${ids}-often`} value={draft.web_search.how_often} className={FIELD}
                                                onChange={(event) => web({ how_often: event.target.value as WebSearchSetup['how_often'] })}>
                                                {Object.entries(WEB_SEARCH_OFTEN).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                                            </select>
                                        </Field>
                                        {limitField('max_outside_checks_per_run')}
                                    </div>
                                </>
                            ) : null}
                        </div>
                    </SectionCard>
                ) : null}

                <SectionCard id={`${ids}-when`} title="Schedule and limits" icon={CalendarClock}
                    meta={usual === null ? 'No run has read anything here yet.' : `A typical run here uses about ${usual.toLocaleString()} tokens.`}>
                    <div className="grid gap-5 sm:grid-cols-2">
                        <Field label="Runs">
                            <div className="flex flex-wrap gap-2">
                                <select aria-label="How often" value={draft.schedule.frequency} className={FIELD}
                                    onChange={(event) => set({ schedule: withFrequency(draft.schedule, event.target.value as WorkflowScheduleFrequency) })}>
                                    {[...new Set([...monitoring.allowed_frequencies, draft.schedule.frequency])].map((value) => (
                                        <option key={value} value={value}>{FREQUENCY_LABELS[value]}</option>
                                    ))}
                                </select>
                                {draft.schedule.frequency === 'monthly' ? (
                                    <input type="number" min={1} max={31} aria-label="Day of the month" value={draft.schedule.day_of_month ?? ''}
                                        onChange={(event) => schedule({ day_of_month: Math.min(31, Math.max(1, Math.trunc(Number(event.target.value) || 1))) })}
                                        className={clsx(FIELD, 'w-20')} />
                                ) : null}
                                <input type="time" aria-label="Time" step={60} value={draft.schedule.time_of_day}
                                    onChange={(event) => schedule({ time_of_day: event.target.value })} className={FIELD} />
                                <select aria-label="Time zone" value={draft.schedule.timezone} onChange={(event) => schedule({ timezone: event.target.value })}
                                    className={clsx(FIELD, 'max-w-full min-w-0')}>
                                    {[...new Set([...zones, draft.schedule.timezone])].map((zone) => <option key={zone} value={zone}>{zone.replace(/_/g, ' ')}</option>)}
                                </select>
                            </div>
                            {draft.schedule.frequency === 'weekly' ? (
                                <WeekDays schedule={draft.schedule} single={!monitoring.allowed_frequencies.includes('daily')}
                                    onChange={(days) => schedule({ days_of_week: days })} />
                            ) : null}
                            {!monitoring.allowed_frequencies.includes('daily') ? (
                                <p className="mt-1.5 text-xs text-text-3">Your administrator allows one run a week at most.</p>
                            ) : null}
                        </Field>
                        {off ? (
                            <Field label="Start from" htmlFor={`${ids}-from`}
                                hint={lookBackDays ? 'The first runs also check documents added since then.' : 'The first run only checks documents added from now on.'}>
                                <select id={`${ids}-from`} aria-describedby={`${ids}-from-hint`} value={lookBackDays} className={FIELD}
                                    onChange={(event) => setLookBackDays(Number(event.target.value))}>
                                    {LOOK_BACK.map(([days, label]) => <option key={days} value={days}>{label}</option>)}
                                </select>
                                {lookBackDays ? (
                                    <p role="status" className="mt-1.5 text-xs text-text-2">
                                        {lookBack ? lookBackSentence(lookBack, draft.limits.max_documents_per_run || monitoring.highest_limits.max_documents_per_run)
                                            : 'Counting the documents...'}
                                    </p>
                                ) : null}
                            </Field>
                        ) : (
                            <Field label="Start from"><p className="text-sm text-text-2">Continues from the last run.</p></Field>
                        )}
                        {RUN_LIMITS.map(limitField)}
                    </div>
                </SectionCard>
            </fieldset>

            <p className="flex items-start gap-2 text-xs text-text-3">
                <UserRound size={13} aria-hidden="true" className="mt-0.5 shrink-0" />
                Monitoring runs with the access of the group&apos;s Owner{monitoring.runs_as.display_name ? `, currently ${monitoring.runs_as.display_name}` : ''}.
                It can only read this workspace{draft.web_search.on ? ' and search the web' : ''}, and it only treats this group&apos;s own documents as new.
            </p>
            {error ? <SectionError message={error} /> : null}
            {dirty && problem ? <p role="alert" className="text-sm text-danger">{problem}</p> : null}
            <div className="flex flex-wrap items-center gap-2">
                {off ? (
                    <GlassButton variant="success" disabled={locked || Boolean(problem)} onClick={() => void turnOn()}>
                        {busy ? <Loader2 size={15} className="animate-spin" aria-hidden="true" /> : <Play size={15} aria-hidden="true" />}
                        {dirty || !monitoring.revision ? 'Save and turn on' : 'Turn on'}
                    </GlassButton>
                ) : (
                    <>
                        {monitoring.state === 'on' ? (
                            <GlassButton variant="subtle" disabled={locked} onClick={() => void change('pause', 'Monitoring is paused. Documents added in the meantime will be checked when you resume it.')}>
                                <Pause size={15} aria-hidden="true" />Pause monitoring</GlassButton>
                        ) : (
                            <GlassButton variant="subtle" disabled={locked} onClick={() => void change('resume', 'Monitoring has resumed from where it was paused.')}>
                                <Play size={15} aria-hidden="true" />Resume monitoring</GlassButton>
                        )}
                        <GlassButton variant="ghost" disabled={locked} onClick={() => setTurningOff(true)}><Power size={15} aria-hidden="true" />Turn off</GlassButton>
                    </>
                )}
                <GlassButton variant="primary" disabled={locked || Boolean(problem) || (Boolean(monitoring.revision) && !dirty)} onClick={() => void save()}>Save</GlassButton>
                {notice ? <p role="status" className="text-sm text-text-2">{notice}</p> : null}
            </div>
            {turningOff ? (
                <ConfirmDialog title="Turn off monitoring?" confirmLabel="Turn off" busy={busy} onClose={() => setTurningOff(false)}
                    onConfirm={() => { setTurningOff(false); void change('turn-off', 'Monitoring is off.'); }}>
                    <p className="text-sm text-text-2">
                        No more runs will start, but the setup, findings and past runs stay here. Documents added while monitoring is
                        off are only checked if you choose an earlier start when you turn it back on. If you want it to continue from
                        where it stopped, pause it instead.
                    </p>
                </ConfirmDialog>
            ) : null}
        </div>
    );
}

function WeekDays({ schedule, single, onChange }: {
    schedule: Setup['schedule'];
    /** One day at most, because the administrator allows one run a week. */
    single: boolean;
    onChange: (days: Setup['schedule']['days_of_week']) => void;
}) {
    return (
        <div role="group" aria-label="Days of the week" className="mt-2 flex flex-wrap gap-1.5">
            {WORKFLOW_SCHEDULE_DAYS.map((day) => {
                const chosen = schedule.days_of_week.includes(day);
                return (
                    <button key={day} type="button" aria-pressed={chosen} aria-label={`${day[0].toUpperCase()}${day.slice(1)}`}
                        onClick={() => onChange(single ? [day] : WORKFLOW_SCHEDULE_DAYS.filter((item) => (item === day ? !chosen : schedule.days_of_week.includes(item))))}
                        className={clsx('rounded-full px-2.5 py-1 text-xs capitalize transition-colors focus-visible:outline-2 focus-visible:outline-accent',
                            chosen ? 'bg-accent-soft font-medium text-accent' : 'bg-surface-2 text-text-2 hover:text-text-1')}>
                        {day.slice(0, 3)}
                    </button>
                );
            })}
        </div>
    );
}
