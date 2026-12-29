// document-status.js
// Kept in parity with Python and React through document_processing_status_cases.json.

window.DocumentStatus = (() => {
    const failure = /^(?:(?:error|failed)(?:$|[\s:!]|\.(?:$|\s))|(?:processing|document processing|approval|content screening) failed(?:$|[\s:;!]|\.(?:$|\s))|video:\s*(?:blob upload|auth|upload|indexing) failed(?:$|[\s:!]|\.(?:$|\s)))/i;
    const complete = /^(?:(?:ready|complete|completed|processed|finished)[.!]?$|processing complete(?:$|[.!]$|\s+[-(]))/i;

    // A map file that declares no coordinate system waits until someone chooses one, which the modern UI offers.
    const needsInput = (status) => typeof status === "string"
        && /^coordinate system needed(?:$|[\s:]|\.(?:$|\s))/i.test(status.trim());
    const waitingReason = "This map file doesn't say which coordinate system it uses, so it can't be read yet. "
        + "You can choose one in the modern UI.";

    return Object.freeze({
        needsInput,
        // Nothing more happens to the document until someone acts, so its row is not polled.
        isStopped(status) {
            return this.isFailure(status) || needsInput(status);
        },
        stoppedLabel(status) {
            return needsInput(status) ? "Coordinate system needed" : "Error";
        },
        stoppedText(status, prefix = "") {
            return needsInput(status) ? waitingReason : `${prefix}${status}`;
        },
        isFailure(status) {
            return typeof status === "string" && failure.test(status.trim());
        },
        isComplete(status) {
            return typeof status === "string" && complete.test(status.trim());
        },
    });
})();
