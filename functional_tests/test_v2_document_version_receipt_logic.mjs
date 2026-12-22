// test_v2_document_version_receipt_logic.mjs
// Version: 1.0.358
// Implemented in: 1.0.358
// Reads document version receipts as the documents list does: nothing missing is filled in.

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const {
    documentVersionsVisible, readVersionReceipt, versionArrivalLabel, versionReceivedAt,
} = await import('../application/v2_ui/src/lib/documentVersionReceipt.ts');

const sha256 = 'a1'.repeat(32);
const stored = {
    schema: 1, arrival: 'file_sync', received_at: '2026-12-22T10:00:00Z', received_by_user_id: 'user-1',
    received_by_display_name: ' Avery Example ', sha256, size_bytes: 0,
};

const receipt = readVersionReceipt(stored);
assert.deepEqual(receipt, {
    schema: 1, arrival: 'file_sync', received_at: '2026-12-22T10:00:00Z',
    received_by_display_name: 'Avery Example', sha256, size_bytes: 0,
});
assert.equal(versionReceivedAt(receipt).toISOString(), '2026-12-22T10:00:00.000Z');

for (const missing of [undefined, null, 'text', [], {}, { ...stored, schema: 2 }]) {
    assert.equal(readVersionReceipt(missing), null);
}
const malformed = readVersionReceipt({
    schema: 1, arrival: 'toString', received_at: 'soon', sha256: sha256.toUpperCase(), size_bytes: -1,
});
assert.equal(malformed.sha256, undefined);
assert.equal(malformed.size_bytes, undefined);
assert.equal(malformed.received_by_display_name, undefined);
assert.equal(versionArrivalLabel(malformed), 'Not recorded');
assert.equal(versionReceivedAt(malformed), null);
assert.equal(versionReceivedAt(null), null);

assert.deepEqual(
    ['upload', 'file_sync', 'chat', 'generated', 'workflow'].map((arrival) => versionArrivalLabel(readVersionReceipt({ ...stored, arrival }))),
    ['Uploaded', 'File sync', 'Added in a chat', 'Generated file', 'Made by a workflow'],
);
assert.equal(versionArrivalLabel(null), 'Not recorded');

for (const features of [undefined, null, {}, { enable_document_version_hashes: false }, { enable_document_version_hashes: 'true' }]) {
    assert.equal(documentVersionsVisible(features), false);
}
assert.equal(documentVersionsVisible({ enable_document_version_hashes: true }), true);

console.log('Document version receipt checks passed.');
