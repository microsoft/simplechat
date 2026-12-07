// DocumentReadinessCard.tsx
// Whether workspace documents can be used, shown on every Admin Settings section they need.
//
// Documents need a workspace, Azure AI Search, an embedding model and Document Intelligence.
// Each lives in its own section, so turning one on says nothing about the other three. The
// server answers with one checklist (`GET /api/v2/admin/document-readiness`, built by
// functions_document_readiness.py); this card draws it at the top of each of those sections,
// once any part has been set up, with a jump to every part still missing. Until then the chat
// Documents control and workspace uploads stay hidden.

import { CheckCircle2, FileSearch } from 'lucide-react';
import { ReadinessRequirementRow, type ReadinessRequirement } from '../ui/ReadinessRequirementRow';

export type DocumentReadiness = {
    ready: boolean;
    /** Any one part is on or configured: someone has begun setting documents up. */
    started: boolean;
    requirements: ReadinessRequirement[];
    /** The Admin Settings sections that show this card. */
    sections: string[];
};

export function DocumentReadinessCard({
    readiness,
    onNavigate,
}: {
    readiness: DocumentReadiness;
    onNavigate?: (sectionId: string) => void;
}) {
    if (!readiness.started) {
        return null;
    }
    if (readiness.ready) {
        return (
            <p role="status" className="mb-3 flex items-start gap-2 rounded-lg border border-ok/40 bg-ok/5 px-3 py-2 text-xs text-text-2">
                <CheckCircle2 size={13} aria-hidden="true" className="mt-0.5 shrink-0 text-ok" />
                Documents are ready: a workspace is on, and Azure AI Search, an embedding model and
                Document Intelligence are configured.
            </p>
        );
    }
    const unmet = readiness.requirements.filter((requirement) => !requirement.met).length;
    return (
        <section aria-label="Documents readiness" className="mb-3 rounded-lg border border-warn/40 bg-warn/5 px-3 py-2">
            <p className="flex items-start gap-2 text-sm font-medium text-text-1">
                <FileSearch size={15} aria-hidden="true" className="mt-0.5 shrink-0 text-warn" />
                Documents need {unmet} more {unmet === 1 ? 'part' : 'parts'} before people can use them
            </p>
            <p className="mt-1 text-xs text-text-3">
                Until every part below is set up, chat does not offer Documents and workspace
                uploads are refused. Chat attachments keep working.
            </p>
            <ul aria-label="Documents requirements" className="divide-y divide-edge">
                {readiness.requirements.map((requirement) => (
                    <ReadinessRequirementRow key={requirement.id} requirement={requirement} onNavigate={onNavigate} />
                ))}
            </ul>
        </section>
    );
}
