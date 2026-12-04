// GlassOpacityPreview.tsx
// Live preview for the glass opacity slider in Admin Settings > Appearance.
//
// Opacity is judged by eye, so the unsaved value shows on this page while the section is open:
// the two knobs theme.css reads are set inline on the document, which outranks the saved value
// in the generated color stylesheet. The rail, the header and the cards around the slider follow
// it, and the sample puts a panel and a menu over busy content, where the difference is easiest
// to see. Leaving the section hands the page back to the saved value; saving makes the draft the
// saved value for everyone.

import { useEffect } from 'react';
import { GLASS_OPACITY_KNOBS, glassOpacityKnobs } from '../../lib/glassOpacity';

const SAMPLE_TEXT =
    'Q3 planning notes. Confirm the vendor shortlist before Friday and share the budget ' +
    'questions with finance. Travel limits rise 10% from October, approvals move to each ' +
    "person's manager, and expense reports are due 14 days after a trip. Offsite agenda: " +
    'budget review, hiring plan, customer roadmap, and the open questions from last quarter. ' +
    'Remote work approvals now follow the same path as travel.';

const SAMPLE_CHIPS = ['bg-accent', 'bg-ok', 'bg-warn', 'bg-danger', 'bg-info'];

export function GlassOpacityPreview({ value }: { value: unknown }) {
    useEffect(() => {
        const style = document.documentElement.style;
        const knobs = glassOpacityKnobs(value);
        for (const knob of GLASS_OPACITY_KNOBS) {
            style.setProperty(knob, knobs[knob]);
        }
        return () => {
            for (const knob of GLASS_OPACITY_KNOBS) {
                style.removeProperty(knob);
            }
        };
    }, [value]);

    return (
        <div className="py-3" data-testid="glass-opacity-preview">
            <span className="mb-1.5 block text-sm font-medium text-text-1">Preview</span>
            <div
                aria-hidden="true"
                className="relative h-44 overflow-hidden rounded-xl border border-edge-strong bg-backdrop-base"
            >
                <div className="flex gap-2 px-3 pt-3">
                    {SAMPLE_CHIPS.map((chip) => (
                        <span key={chip} className={`h-5 flex-1 rounded-md ${chip}`} />
                    ))}
                </div>
                <p className="px-3 pt-2 text-sm leading-snug text-text-1">{SAMPLE_TEXT}</p>
                <div
                    className="glass absolute inset-y-3 right-3 w-[45%] rounded-xl p-3 text-sm text-text-1"
                    data-sample="panel"
                >
                    <p className="font-semibold">Panel</p>
                    <p className="mt-1 text-xs text-text-2">The rail, header, composer and cards.</p>
                </div>
                <div
                    className="glass-modal absolute bottom-3 left-3 w-48 rounded-lg p-2.5 text-sm text-text-1"
                    data-sample="menu"
                >
                    <p className="font-semibold">Menu</p>
                    <p className="mt-0.5 text-xs text-text-2">Never clearer than standard.</p>
                </div>
            </div>
            <p className="mt-1.5 text-xs text-text-3">
                This page shows the opacity as you move the slider. Save to apply it for everyone.
            </p>
        </div>
    );
}
