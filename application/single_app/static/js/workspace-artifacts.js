// workspace-artifacts.js
/*
 * Maps, charts, diagrams and generated images in the classic document lists. Each is a record with no file behind it,
 * so it is never downloaded, extracted or read again. A map opens in the shared map viewer. The rest
 * open in the modern interface, which is where they can be changed.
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

    const KINDS = {
        map: { label: "Map", icon: "bi-map" },
        chart: { label: "Chart", icon: "bi-bar-chart-line" },
        diagram: { label: "Diagram", icon: "bi-diagram-3" },
        image: { label: "Image", icon: "bi-image" },
    };

    function kind(doc) {
        if (!isArtifact(doc) || (doc.artifact_type === "map" && !mapId(doc))) {
            return null;
        }
        return Object.hasOwn(KINDS, doc.artifact_type) ? KINDS[doc.artifact_type] : null;
    }

    /** `workspace` is `personal` or `group:<id>`: where the document is being browsed. */
    function viewUrl(doc, workspace) {
        const documentId = String(doc.id || "");
        if (doc.artifact_type !== "map") {
            const page = workspace.startsWith("group:")
                ? `/v2/groups/${encodeURIComponent(workspace.slice("group:".length))}/documents` : "/v2/workspace/documents";
            return `${page}?${new URLSearchParams({ document_id: documentId }).toString()}`;
        }
        const query = new URLSearchParams({ document_id: documentId, workspace });
        return `/maps/${mapId(doc)}?${query.toString()}`;
    }

    function viewButtonHtml(doc, workspace) {
        const found = kind(doc);
        if (!found) {
            return "";
        }
        // Built as an element, so the browser does the escaping when the row takes its HTML.
        const link = document.createElement("a");
        link.className = "btn btn-sm btn-primary me-1 action-btn-wide text-start";
        link.setAttribute("href", viewUrl(doc, workspace));
        link.setAttribute("aria-label", `View ${found.label.toLowerCase()}: ${doc.title || doc.file_name || "Untitled"}`);
        const icon = document.createElement("i");
        icon.className = `bi ${found.icon} me-1`;
        icon.setAttribute("aria-hidden", "true");
        link.append(icon, "View");
        return link.outerHTML;
    }

    function iconHtml(doc) {
        const found = kind(doc);
        return found
            ? `<i class="bi ${found.icon} text-primary me-1" aria-hidden="true"></i><span class="visually-hidden">${found.label}: </span>`
            : "";
    }

    /** The icon class for a card, or an empty string for an ordinary file. */
    function iconClass(doc) {
        return isArtifact(doc) ? kind(doc)?.icon || KINDS.map.icon : "";
    }

    /** The Duplicate entry of a row's menu. `canAdd` is whether this person may add to the workspace. */
    function duplicateItemHtml(doc, workspace, canAdd = true) {
        if (!canAdd || !kind(doc)) {
            return "";
        }
        const item = document.createElement("li");
        const button = document.createElement("button");
        button.type = "button";
        button.className = "dropdown-item";
        button.dataset.artifactDuplicate = String(doc.id || "");
        button.dataset.artifactWorkspace = workspace;
        const icon = document.createElement("i");
        icon.className = "bi bi-copy me-2";
        icon.setAttribute("aria-hidden", "true");
        button.append(icon, "Duplicate");
        item.append(button);
        return item.outerHTML;
    }

    async function duplicate(button) {
        const id = encodeURIComponent(button.dataset.artifactDuplicate);
        const workspace = button.dataset.artifactWorkspace;
        const url = workspace.startsWith("group:")
            ? `/api/group_documents/${id}/duplicate?${new URLSearchParams({ group_id: workspace.slice("group:".length) })}`
            : `/api/documents/${id}/duplicate`;
        button.disabled = true;
        try {
            const response = await fetch(url, {
                method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: "{}",
            });
            const answer = await response.json().catch(() => ({}));
            if (!response.ok || !answer.document_id) {
                throw new Error(answer.error || "The copy could not be made. Try again.");
            }
            window.showToast?.(`Created "${answer.title || "the copy"}".`, "success");
            document.dispatchEvent(new CustomEvent("workspace-artifact-duplicated", { detail: { workspace } }));
        } catch (error) {
            window.showToast?.(error.message, "danger");
        } finally {
            button.disabled = false;
        }
    }

    document.addEventListener("click", event => {
        const button = event.target.closest?.("[data-artifact-duplicate]");
        if (button) {
            duplicate(button);
        }
    });

    window.WorkspaceArtifacts = { isArtifact, viewUrl, viewButtonHtml, duplicateItemHtml, iconHtml, iconClass };
})();
