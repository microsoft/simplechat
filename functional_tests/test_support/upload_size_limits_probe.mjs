// upload_size_limits_probe.mjs
// Version: 1.0.393
// Implemented in: 1.0.343
// Runs the real classic (static/js/upload-size-limits.js) and V2 (lib/uploadSizeLimits.ts) picker
// checks against the server's own limit table. test_upload_size_limits.py starts it, passing the
// table, the files and the message the server gives for each on standard input.

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import './tsResolve.mjs';

const { limits, cases } = JSON.parse(readFileSync(0, 'utf8'));

globalThis.window = { uploadSizeLimits: limits };
await import('../../application/single_app/static/js/upload-size-limits.js');
const { uploadSizeRefusal } = await import('../../application/v2_ui/src/lib/uploadSizeLimits.ts');

for (const { name, size, target, expected } of cases) {
    const file = { name, size };
    assert.equal(window.uploadSizeRefusal(file, target), expected, `classic ${target}: ${name}`);
    assert.equal(uploadSizeRefusal(file, { upload_size_limits: limits }, target), expected, `V2 ${target}: ${name}`);
}

// An older server sends the general limit without the table.
assert.match(uploadSizeRefusal({ name: 'a.png', size: 3 * 1024 * 1024 }, { settings: { max_file_size_mb: 2 } }), /limit is 2 MB/);
assert.equal(uploadSizeRefusal({ name: 'a.png', size: 1 }, undefined), null);
console.log(`ok ${cases.length} files refused or accepted as the server does`);
