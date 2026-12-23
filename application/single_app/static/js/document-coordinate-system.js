// document-coordinate-system.js
/*
 * Choosing the coordinate system of a map file that names none, in the classic document lists.
 * The server holds such a file until a person chooses. It checks every request: what these helpers
 * offer is only a guide.
 */

(function documentCoordinateSystem() {
    const SEARCH_DELAY_MS = 250;
    const CHANGE_STATES = new Set(["needed", "assigned"]);
    // Documents whose button or menu item is on the page, by id, with the workspace they were listed in.
    const listed = new Map();
    let dialog = null;

    function isWaiting(doc) {
        return window.DocumentStatus.needsInput(doc?.status || "");
    }

    function canChange(doc) {
        return CHANGE_STATES.has(doc?.geo_crs_state) && doc.document_kind !== "artifact" && doc.is_current_version !== false;
    }

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text) node.textContent = text;
        return node;
    }

    function icon(name) {
        const node = element("i", `bi ${name} me-1`);
        node.setAttribute("aria-hidden", "true");
        return node;
    }

    function control(tag, className, text, doc, scopeType, scopeId) {
        const id = String(doc.id || "");
        listed.set(id, { doc, scopeType, scopeId: String(scopeId || "") });
        const node = element(tag, className);
        node.dataset.coordinateSystemDocument = id;
        node.append(icon("bi-globe"), text);
        return node;
    }

    function button(doc, scopeType, scopeId) {
        const node = control("button", "btn btn-sm btn-warning", "Choose coordinate system", doc, scopeType, scopeId);
        node.setAttribute("type", "button");
        node.setAttribute("aria-label", `Choose coordinate system for ${doc.file_name || "this file"}`);
        return node;
    }

    function buttonHtml(doc, scopeType, scopeId, canChoose) {
        return isWaiting(doc) && canChange(doc) && canChoose ? button(doc, scopeType, scopeId).outerHTML : "";
    }

    function notice(doc, scopeType, scopeId, canChoose) {
        if (!isWaiting(doc)) return null;
        const alert = element("div", "alert alert-warning py-1 px-2 mb-0 small d-flex flex-wrap align-items-center gap-2");
        alert.setAttribute("role", "status");
        const offered = canChoose && canChange(doc);
        alert.append(element("span", "", `${doc.geo_crs_note
            || "This file doesn't say which coordinate system it uses, so it can't be placed on a map yet."}${
            offered ? "" : " Someone who manages this document has to choose one."}`));
        if (offered) alert.append(button(doc, scopeType, scopeId));
        return alert;
    }

    function badgeHtml(doc) {
        return isWaiting(doc) ? '<span class="badge bg-warning text-dark">Coordinate system needed</span>' : "";
    }

    function menuItem(doc, scopeType, scopeId) {
        if (isWaiting(doc) || !canChange(doc)) return null;
        const item = element("li");
        const link = control("button", "dropdown-item", "Change coordinate system", doc, scopeType, scopeId);
        link.setAttribute("type", "button");
        item.append(link);
        return item;
    }

    // The lists build most rows as HTML. These return the element's own markup, so the browser does
    // the escaping, and "" when there is nothing to show.
    const noticeHtml = (...args) => notice(...args)?.outerHTML || "";
    const menuItemHtml = (...args) => menuItem(...args)?.outerHTML || "";

    async function requestJson(url, options) {
        const response = await fetch(url, { credentials: "same-origin", ...options });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(payload.error || "The request could not be completed. Try again.");
        return payload;
    }

    function postJson(url, body) {
        return requestJson(url, {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
        });
    }

    function documentUrl({ doc, scopeType, scopeId }) {
        const id = encodeURIComponent(doc.id);
        if (scopeType === "group") return `/api/groups/${encodeURIComponent(scopeId)}/documents/${id}/coordinate-system`;
        if (scopeType === "public") return `/api/public-workspaces/${encodeURIComponent(scopeId)}/documents/${id}/coordinate-system`;
        return `/api/documents/${id}/coordinate-system`;
    }

    function extentOf(doc) {
        const extent = doc.geo_crs_extent;
        return Array.isArray(extent) && extent.length === 4 && extent.every(Number.isFinite) ? extent : null;
    }

    function degrees(value, positive, negative) {
        return `${Math.abs(value).toFixed(3)}° ${value < 0 ? negative : positive}`;
    }

    function placementText({ bounds, inside_area: insideArea }) {
        if (!Array.isArray(bounds)) return "The file's coordinates have no position in this system. Choose another one.";
        const [west, south, east, north] = bounds;
        const place = `Puts the file between ${degrees(south, "N", "S")} and ${degrees(north, "N", "S")}, ${
            degrees(west, "E", "W")} and ${degrees(east, "E", "W")}.`;
        return insideArea === false ? `${place} That is outside the area this system is meant for.` : place;
    }

    function buildDialog() {
        const root = element("div", "modal fade");
        root.id = "coordinate-system-modal";
        root.tabIndex = -1;
        root.setAttribute("aria-labelledby", "coordinate-system-title");
        root.setAttribute("aria-hidden", "true");
        const frame = element("div", "modal-dialog modal-dialog-scrollable");
        const content = element("div", "modal-content");

        const header = element("div", "modal-header");
        const title = element("h5", "modal-title", "Choose a coordinate system");
        title.id = "coordinate-system-title";
        const close = element("button", "btn-close");
        close.type = "button";
        close.dataset.bsDismiss = "modal";
        close.setAttribute("aria-label", "Close");
        header.append(title, close);

        const body = element("div", "modal-body");
        const about = element("p", "mb-2");
        const range = element("p", "small text-muted mb-2");
        const label = element("label", "form-label", "Coordinate system");
        label.htmlFor = "coordinate-system-search";
        const search = element("input", "form-control mb-2");
        search.id = "coordinate-system-search";
        search.type = "search";
        search.maxLength = 100;
        search.placeholder = "Name, area or EPSG code";
        search.autocomplete = "off";
        const results = element("div", "list-group mb-2");
        results.setAttribute("role", "radiogroup");
        results.setAttribute("aria-label", "Matching coordinate systems");
        const placement = element("p", "small mb-2");
        placement.setAttribute("role", "status");
        const error = element("div", "alert alert-danger py-2 small d-none");
        error.setAttribute("role", "alert");
        body.append(about, range, label, search, results, placement, error);

        const footer = element("div", "modal-footer");
        const cancel = element("button", "btn btn-secondary", "Cancel");
        cancel.type = "button";
        cancel.dataset.bsDismiss = "modal";
        const save = element("button", "btn btn-primary", "Use this system");
        save.type = "button";
        footer.append(cancel, save);

        content.append(header, body, footer);
        frame.append(content);
        root.append(frame);
        document.body.append(root);

        const state = { entry: null, chosen: null, search: 0, timer: 0 };
        dialog = { root, about, range, search, results, placement, error, save, state, modal: new bootstrap.Modal(root) };
        search.addEventListener("input", () => {
            window.clearTimeout(state.timer);
            state.timer = window.setTimeout(loadResults, SEARCH_DELAY_MS);
        });
        save.addEventListener("click", saveChoice);
        root.addEventListener("shown.bs.modal", () => search.focus());
        return dialog;
    }

    function showError(message) {
        dialog.error.textContent = message;
        dialog.error.classList.toggle("d-none", !message);
    }

    async function loadResults() {
        const { state, search, results } = dialog;
        state.search += 1;
        const current = state.search;
        try {
            const payload = await requestJson(`/api/coordinate-systems?q=${encodeURIComponent(search.value.trim())}`);
            if (current !== state.search) return;
            const systems = Array.isArray(payload.coordinate_systems) ? payload.coordinate_systems : [];
            // A chosen system stays in the list when a new search no longer finds it.
            if (state.chosen && !systems.some((system) => system.code === state.chosen.code)) systems.unshift(state.chosen);
            results.replaceChildren(...(systems.length ? systems.map(resultRow) : [element("p", "small text-muted mb-0", "No coordinate system matches.")]));
            showError("");
        } catch (cause) {
            if (current === state.search) showError(cause.message);
        }
    }

    function resultRow(system) {
        const row = element("label", "list-group-item d-flex gap-2");
        const input = element("input", "form-check-input flex-shrink-0");
        input.type = "radio";
        input.name = "coordinate-system";
        input.value = system.code;
        input.checked = dialog.state.chosen?.code === system.code;
        input.addEventListener("change", () => choose(system));
        const text = element("span");
        text.append(element("span", "d-block", `${system.name} (${system.code})`), element("span", "d-block small text-muted", system.area));
        row.append(input, text);
        return row;
    }

    async function choose(system) {
        const { state, placement, save } = dialog;
        state.chosen = system;
        save.disabled = false;
        placement.textContent = "";
        const extent = extentOf(state.entry.doc);
        if (!extent) return;
        try {
            const placed = await postJson("/api/coordinate-systems/placement", { code: system.code, extent });
            if (state.chosen === system) placement.textContent = placementText(placed);
        } catch (cause) {
            // The position is a help, not a condition: without it the choice can still be made.
            console.warn("The position could not be worked out.", cause);
        }
    }

    async function saveChoice() {
        const { state, save, modal } = dialog;
        if (!state.chosen) return;
        const { entry, chosen } = state;
        save.disabled = true;
        showError("");
        try {
            await postJson(documentUrl(entry), { code: chosen.code });
            modal.hide();
            window.showToast?.(`Reading the file again in ${chosen.name}.`, "success");
            document.dispatchEvent(new CustomEvent("coordinate-system-chosen", { detail: { documentId: entry.doc.id, scopeType: entry.scopeType } }));
        } catch (cause) {
            showError(cause.message);
        } finally {
            save.disabled = false;
        }
    }

    function open(entry) {
        const { doc } = entry;
        const { state, about, range, search, results, placement, save, modal } = dialog || buildDialog();
        Object.assign(state, { entry, chosen: null });
        const layers = Array.isArray(doc.geo_crs_layers) ? doc.geo_crs_layers : [];
        about.textContent = isWaiting(doc)
            ? `${doc.file_name || "This file"} doesn't name its coordinate system.${layers.length ? ` Layers without one: ${layers.join(", ")}.` : ""}`
            : `${doc.file_name || "This file"} names no coordinate system. ${doc.geo_assigned_crs || "One"} was chosen for it.`;
        const extent = extentOf(doc);
        range.textContent = extent ? `The file's coordinates run from ${extent[0]}, ${extent[1]} to ${extent[2]}, ${extent[3]}.` : "";
        search.value = "";
        placement.textContent = "";
        results.replaceChildren();
        save.disabled = true;
        showError("");
        modal.show();
        void loadResults();
    }

    document.addEventListener("click", (event) => {
        const trigger = event.target.closest?.("[data-coordinate-system-document]");
        const entry = trigger && listed.get(trigger.dataset.coordinateSystemDocument);
        if (entry) open(entry);
    });

    window.DocumentCoordinateSystem = { badgeHtml, buttonHtml, menuItem, menuItemHtml, notice, noticeHtml };
})();
