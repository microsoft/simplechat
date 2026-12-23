// documentVersionReceipt.ts
// Reading the receipt a document version carries: its SHA-256 hash, and who, when and how.
//
// The server writes a receipt once, when a version arrives. A version from before recording was
// turned on has none, and nothing here fills that gap in: it is shown as not recorded.

import type { DocumentArrival, DocumentVersionReceipt } from './types';

const ARRIVAL_LABELS: Record<DocumentArrival, string> = {
    upload: 'Uploaded',
    file_sync: 'File sync',
    chat: 'Added in a chat',
    generated: 'Generated file',
    workflow: 'Made by a workflow',
};
const SHA256 = /^[0-9a-f]{64}$/;

function text(value: unknown): string | undefined {
    return typeof value === 'string' && value.trim() ? value.trim() : undefined;
}

/** A well-formed receipt with any malformed value dropped, or null when there is none. */
export function readVersionReceipt(value: unknown): DocumentVersionReceipt | null {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
    const stored = value as Record<string, unknown>;
    if (stored.schema !== 1) return null;
    const arrival = text(stored.arrival);
    const sha256 = text(stored.sha256);
    const size = stored.size_bytes;
    return {
        schema: 1,
        arrival: arrival && Object.hasOwn(ARRIVAL_LABELS, arrival) ? arrival as DocumentArrival : undefined,
        received_at: text(stored.received_at),
        received_by_display_name: text(stored.received_by_display_name),
        sha256: sha256 && SHA256.test(sha256) ? sha256 : undefined,
        size_bytes: typeof size === 'number' && Number.isInteger(size) && size >= 0 ? size : undefined,
    };
}

export function versionArrivalLabel(receipt: DocumentVersionReceipt | null): string {
    return receipt?.arrival ? ARRIVAL_LABELS[receipt.arrival] : 'Not recorded';
}

export function versionReceivedAt(receipt: DocumentVersionReceipt | null): Date | null {
    if (!receipt?.received_at) return null;
    const parsed = new Date(receipt.received_at);
    return Number.isNaN(parsed.getTime()) ? null : parsed;
}

export function documentVersionsVisible(features: Record<string, unknown> | null | undefined): boolean {
    return features?.enable_document_version_hashes === true;
}
