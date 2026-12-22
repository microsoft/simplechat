// workspace-artifacts.js
/*
 * Maps in the classic document lists. A map is a record with no file behind it: it opens in the
 * shared map viewer and is never downloaded, extracted or read again.
 */

(function workspaceArtifacts() {
    const MAP_ID_PATTERN = /^map-[0-9a-f]{20}$/;

    function escapeAttribute(value) {
        const holder = document.createElement("span");
        holder.textContent = String(value ?? "");
        return holder.innerHTML.replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    }

    function isArtifact(doc) {
        return doc?.document_kind === "artifact";
    }

    function mapId(doc) {
        const id = String(doc?.artifact_ref?.map_id || "");
        return isArtifact(doc) && doc.artifact_type === "map" && MAP_ID_PATTERN.test(id) ? id : "";
    }

    /** `workspace` is `personal` or `group:<id>`: where the document is being browsed. */
    function viewUrl(doc, workspace) {
        const query = new URLSearchParams({ document_id: String(doc.id || ""), workspace });
        return `/maps/${mapId(doc)}?${query.toString()}`;
    }

    function viewButtonHtml(doc, workspace) {
        if (!mapId(doc)) {
            return "";
        }
        return `
            <a class="btn btn-sm btn-primary me-1 action-btn-wide text-start" href="${escapeAttribute(viewUrl(doc, workspace))}"
                aria-label="View map: ${escapeAttribute(doc.title || doc.file_name || "Untitled")}">
                <i class="bi bi-map me-1" aria-hidden="true"></i>View
            </a>`;
    }

    function iconHtml(doc) {
        return mapId(doc) ? '<i class="bi bi-map text-primary me-1" aria-hidden="true"></i><span class="visually-hidden">Map: </span>' : "";
    }

    window.WorkspaceArtifacts = { isArtifact, viewUrl, viewButtonHtml, iconHtml };
})();
