// CaseSourcesDialog.tsx
// Asks, when Send is pressed, whether the Owner and Admins of a legal workspace may read what the
// conversation takes from other sources. Closing it sends nothing and keeps what was typed.

import { useEffect, useRef, useState } from 'react';
import { Scale, X } from 'lucide-react';
import { caseSourcesQuestion, type CaseCombination } from '../../lib/caseSources';
import { GlassButton } from '../ui/primitives';
import { Modal } from '../ui/Modal';

export function CaseSourcesDialog({ combination, onAnswer, onClose }: {
    combination: CaseCombination;
    /** Stores the answer and sends the message. Resolves to what went wrong, if anything did. */
    onAnswer: (agreed: boolean) => Promise<string | null>;
    onClose: () => void;
}) {
    const text = caseSourcesQuestion(combination);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const mounted = useRef(true);
    useEffect(() => {
        mounted.current = true;
        return () => { mounted.current = false; };
    }, []);
    const answer = async (agreed: boolean) => {
        setBusy(true);
        setError(null);
        const problem = await onAnswer(agreed);
        if (!mounted.current) return;
        setBusy(false);
        setError(problem);
    };
    const close = () => { if (!busy) onClose(); };

    return (
        <Modal title={text.title} onClose={close}
            banner={(
                <div className="flex min-h-14 items-center gap-3 border-b border-edge px-5 py-2">
                    <Scale size={16} className="shrink-0 text-info" aria-hidden="true" />
                    <h2 className="min-w-0 flex-1 text-[15px] font-semibold text-text-1">{text.title}</h2>
                    <GlassButton size="icon" variant="ghost" aria-label="Close" disabled={busy} onClick={close}><X size={16} /></GlassButton>
                </div>
            )}
            bodyClassName="space-y-3 overflow-y-auto break-words px-5 py-4 text-sm"
            footer={(
                <div className="flex flex-wrap justify-end gap-2">
                    <GlassButton size="sm" variant="ghost" disabled={busy} onClick={close}>Go back</GlassButton>
                    <GlassButton size="sm" variant="subtle" disabled={busy} onClick={() => void answer(false)}>Send without agreeing</GlassButton>
                    <GlassButton size="sm" variant="primary" disabled={busy} onClick={() => void answer(true)}>Agree and send</GlassButton>
                </div>
            )}>
            <p className="text-text-1">{text.using}</p>
            <p className="text-text-2">{text.without}</p>
            {error && <p role="alert" className="text-danger">{error}</p>}
        </Modal>
    );
}
