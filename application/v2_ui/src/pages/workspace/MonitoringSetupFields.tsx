// MonitoringSetupFields.tsx
// The parts of the monitoring setup that the web search and the group's agents have in common:
// a labelled field, which follow-ups a source looks for, and how often.

import { type ReactNode } from 'react';
import { clsx } from 'clsx';
import { OUTSIDE_OFTEN, counted, type OutsideCoverage, type OutsideSetup } from '../../lib/workspaceMonitoring';

export const FIELD = 'h-9 rounded-xl border border-edge bg-surface-1 px-3 text-sm text-text-1 focus:border-accent focus:outline-none disabled:opacity-60';
const COVERAGE: readonly [OutsideSetup['follow_ups'], string][] = [['chosen', 'Only the ones you turn on'], ['all', 'All open follow-ups']];

/** A labelled field. The label is tied to one control by id, so help beside it isn't read as its name. */
export function Field({ label, hint, htmlFor, children }: { label: string; hint?: string; htmlFor?: string; children: ReactNode }) {
    const Label = htmlFor ? 'label' : 'span';
    return (
        <div className="min-w-0">
            <Label htmlFor={htmlFor} className="block text-sm font-medium text-text-1">{label}</Label>
            {hint ? <p id={htmlFor ? `${htmlFor}-hint` : undefined} className="mt-0.5 text-xs text-text-3">{hint}</p> : null}
            <div className="mt-1.5">{children}</div>
        </div>
    );
}

/** Which follow-ups an outside source looks for, with how many each choice covers. */
export function CoverageField({ id, legend, hint, value, coverage, onChange }: {
    id: string;
    legend: string;
    hint: string;
    value: OutsideSetup['follow_ups'];
    coverage: OutsideCoverage;
    onChange: (value: OutsideSetup['follow_ups']) => void;
}) {
    const { open_follow_ups: open, covered_follow_ups: covered } = coverage;
    return (
        <fieldset>
            <legend className="text-sm font-medium text-text-1">{legend}</legend>
            <p id={`${id}-hint`} className="mt-0.5 text-xs text-text-3">{hint}</p>
            <div className="mt-2 grid gap-2 sm:grid-cols-2">
                {COVERAGE.map(([choice, label]) => (
                    <label key={choice} className={clsx('flex items-start gap-2 rounded-xl border p-3 text-sm text-text-1',
                        value === choice ? 'border-accent bg-accent-soft' : 'border-edge-strong')}>
                        <input type="radio" name={id} value={choice} className="mt-1" aria-describedby={`${id}-hint`}
                            checked={value === choice} onChange={() => onChange(choice)} />
                        <span>{label}
                            {covered && open !== null ? <span className="mt-0.5 block text-xs text-text-2">{covered[choice].toLocaleString()} of {counted(open, 'follow-up', 'follow-ups')} right now</span> : null}
                        </span>
                    </label>
                ))}
            </div>
        </fieldset>
    );
}

export function OftenField({ id, label, value, onChange }: {
    id: string;
    label: string;
    value: OutsideSetup['how_often'];
    onChange: (value: OutsideSetup['how_often']) => void;
}) {
    return (
        <Field label={label} htmlFor={id}>
            <select id={id} value={value} className={FIELD} onChange={(event) => onChange(event.target.value as OutsideSetup['how_often'])}>
                {Object.entries(OUTSIDE_OFTEN).map(([often, words]) => <option key={often} value={often}>{words}</option>)}
            </select>
        </Field>
    );
}
