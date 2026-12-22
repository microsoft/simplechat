// workspace-artifacts.js
/*
 * Maps in the classic document lists. A map is a record with no file behind it: it opens in the
 * shared map viewer and is never downloaded, extracted or read again.
 */

(function workspaceArtifacts() {
    const MAP_ID_PATTERN = /^map-[0-9a-f]{20}$/;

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
        // Built as an element, so the browser does the escaping when the row takes its HTML.
        const link = document.createElement("a");
        link.className = "btn btn-sm btn-primary me-1 action-btn-wide text-start";
        link.setAttribute("href", viewUrl(doc, workspace));
        link.setAttribute("aria-label", `View map: ${doc.title || doc.file_name || "Untitled"}`);
        const icon = document.createElement("i");
        icon.className = "bi bi-map me-1";
        icon.setAttribute("aria-hidden", "true");
        link.append(icon, "View");
        return link.outerHTML;
    }

    function iconHtml(doc) {
        return mapId(doc) ? '<i class="bi bi-map text-primary me-1" aria-hidden="true"></i><span class="visually-hidden">Map: </span>' : "";
    }

    window.WorkspaceArtifacts = { isArtifact, viewUrl, viewButtonHtml, iconHtml };
})();
