// documentProvenance.ts
// Reading where a document came from, and which conversations use it.
//
// The server decides what a reader may learn about where a document came from
// (functions_document_provenance.resolve_origin_summary): a reader who may open the workflow
// or chat gets its name and a link, everyone else gets plain text that names nothing. This
// module only checks the shape, keeps links inside the app, and formats the run time in the
// reader's locale.
//
// "Used in" follows the same rule (functions_document_provenance.list_document_usage). The server
// leaves out conversations the reader cannot open and never says that it did, so nothing here may
// count entries or hint at others.

import type {
    DocumentOriginKind, DocumentOriginSummary, DocumentUsageEntry, DocumentUseKind, WorkspaceDocument,
} from './types';

const ORIGIN_KINDS: readonly string[] = ['workflow', 'chat'];
const MAX_LABEL_LENGTH = 300;
const MAX_TIMESTAMP_LENGTH = 64;

/**
 * The only places an origin link may open: a personal or group workflow in the workflows
 * section, or a conversation on the chat page. Any other value is shown as plain text.
 */
const SAFE_ORIGIN_HREFS = [
    /^\/workspace\/workflows\?workflow_id=[^&#\s]+(?:&run_id=[^&#\s]+)?$/,
    /^\/groups\/[^/?#\s]+\/workflows\?workflow_id=[^&#\s]+(?:&run_id=[^&#\s]+)?$/,
    /^\/chat\?conversationId=[^&#\s]+$/,
];
// Browsers resolve `.`/`..` segments, including percent-encoded dots, and read `\` as `/`.
const DOT_SEGMENT = /\/(?:\.|%2e){1,2}(?:[/?#]|$)/i;

export function isDocumentOriginKind(value: unknown): value is DocumentOriginKind {
    return typeof value === 'string' && ORIGIN_KINDS.includes(value);
}

export function isSafeOriginHref(value: unknown): value is string {
    return typeof value === 'string'
        && !value.includes('\\')
        && !DOT_SEGMENT.test(value)
        && SAFE_ORIGIN_HREFS.some((pattern) => pattern.test(value));
}

/** A well-formed summary with any unsafe link dropped, or null. */
export function readDocumentOriginSummary(value: unknown): DocumentOriginSummary | null {
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
        return null;
    }
    const record = value as Record<string, unknown>;
    if (!isDocumentOriginKind(record.kind)) {
        return null;
    }
    const label = typeof record.label === 'string' ? record.label.trim() : '';
    if (!label || label.length > MAX_LABEL_LENGTH) {
        return null;
    }
    const summary: DocumentOriginSummary = { kind: record.kind, label };
    if (isSafeOriginHref(record.href)) {
        summary.href = record.href;
    }
    if (record.kind === 'workflow' && typeof record.run_started_at === 'string'
        && record.run_started_at.length <= MAX_TIMESTAMP_LENGTH) {
        summary.run_started_at = record.run_started_at;
    }
    return summary;
}

const USE_KIND_LABELS: Record<DocumentUseKind, string> = {
    cited: 'Cited in an answer',
    selected: 'Selected as a source',
    attached: 'Attached',
    shown: 'Shown',
    edited: 'Edited',
};
const SAFE_CONVERSATION_HREF = /^\/chat\?conversationId=[^&#\s]+$/;

function isUseKind(value: unknown): value is DocumentUseKind {
    return typeof value === 'string' && Object.prototype.hasOwnProperty.call(USE_KIND_LABELS, value);
}

/** The well-formed entries of a usage response. An entry that cannot open its conversation is dropped. */
export function readDocumentUsage(value: unknown): DocumentUsageEntry[] {
    if (!Array.isArray(value)) {
        throw new Error('The document usage response is invalid. Refresh and try again.');
    }
    return value.flatMap((item): DocumentUsageEntry[] => {
        if (!item || typeof item !== 'object' || Array.isArray(item)) {
            return [];
        }
        const record = item as Record<string, unknown>;
        const title = typeof record.title === 'string' ? record.title.trim() : '';
        if (!title || title.length > MAX_LABEL_LENGTH
            || !isSafeOriginHref(record.href) || !SAFE_CONVERSATION_HREF.test(record.href)) {
            return [];
        }
        const entry: DocumentUsageEntry = {
            title,
            href: record.href,
            use_kinds: Array.isArray(record.use_kinds) ? record.use_kinds.filter(isUseKind) : [],
        };
        if (typeof record.last_used_at === 'string' && record.last_used_at.length <= MAX_TIMESTAMP_LENGTH) {
            entry.last_used_at = record.last_used_at;
        }
        return [entry];
    });
}

/** How and when a conversation last used the document, such as "Cited in an answer \u00b7 5/2/2026, 9:00:00 AM". */
export function usageEntryDetail(entry: DocumentUsageEntry): string {
    const kinds = entry.use_kinds.map((kind) => USE_KIND_LABELS[kind]).join(', ');
    return [kinds, formatOriginRunTime(entry.last_used_at)].filter(Boolean).join(' \u00b7 ');
}

/**
 * The origin of a document that no workflow or chat created.
 *
 * A chat upload saved before origins existed names no conversation: the title stored on it was
 * never checked against this reader.
 */
export function uploadOriginText(document: WorkspaceDocument, uploadedAt: Date | null): string {
    // A map is never uploaded. One with no recorded chat, such as a duplicate, was added here.
    const label = document.document_kind === 'artifact' ? 'Added'
        : document.created_from_chat_upload ? 'Uploaded through chat' : 'Uploaded';
    return uploadedAt ? `${label} \u00b7 ${uploadedAt.toLocaleString()}` : label;
}

/** The plain text shown before the summary arrives, or when it cannot be read. */
export function originFallbackLabel(kind: DocumentOriginKind): string {
    return kind === 'workflow' ? 'Created by a workflow' : 'Created in a chat';
}

/** When the run started, in the reader's locale, or '' when it is not a readable time. */
export function formatOriginRunTime(value: string | undefined): string {
    if (!value) {
        return '';
    }
    const parsed = new Date(value);
    return Number.isNaN(parsed.valueOf()) ? '' : parsed.toLocaleString();
}

/** The full line the details pane shows: the label, plus the run time for a workflow run. */
export function originSummaryText(summary: DocumentOriginSummary): string {
    const runTime = summary.kind === 'workflow' ? formatOriginRunTime(summary.run_started_at) : '';
    return runTime ? `${summary.label} \u00b7 run ${runTime}` : summary.label;
}
