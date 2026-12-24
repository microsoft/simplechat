// document-status.js
// Kept in parity with Python and React through document_processing_status_cases.json.

window.DocumentStatus = (() => {
    const failure = /^(?:(?:error|failed)(?:$|[\s:!]|\.(?:$|\s))|(?:processing|document processing|approval|content screening) failed(?:$|[\s:;!]|\.(?:$|\s))|video:\s*(?:blob upload|auth|upload|indexing) failed(?:$|[\s:!]|\.(?:$|\s)))/i;
    const complete = /^(?:(?:ready|complete|completed|processed|finished)[.!]?$|processing complete(?:$|[.!]$|\s+[-(]))/i;
    const needsInput = /^coordinate system needed(?:$|[\s:]|\.(?:$|\s))/i;

    // Nothing more happens to the document until someone acts, so its row is not polled.
    const isStopped = (status) => typeof status === "string"
        && (failure.test(status.trim()) || needsInput.test(status.trim()));

    return Object.freeze({
        isStopped,
        isFailure(status) {
            return typeof status === "string" && failure.test(status.trim());
        },
        isComplete(status) {
            return typeof status === "string" && complete.test(status.trim());
        },
        // The document waits for a person, so it is neither failed nor still processing.
        needsInput(status) {
            return typeof status === "string" && needsInput.test(status.trim());
        },
    });
})();
