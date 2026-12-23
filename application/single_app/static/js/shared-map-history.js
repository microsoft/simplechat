// shared-map-history.js
// The History list of the classic shared map viewer: every change to the map, who made it, and the way back.
//
// Anyone who can open the map sees the list. Undo and Restore are offered only when SimpleChat says this
// person may use them, and the route and the map server both check again. Each is a new change, so either
// can itself be undone. Text in the log was written by people and agents and is only written with textContent.

const PAGE_VERSIONS = 50;
const MAX_REWIND_CALLS = 60;
const CHANGE_ID_PATTERN = /^C-\d{6,8}$/;
const FEATURE_LISTS = [["added", "Added"], ["updated", "Changed"], ["retracted", "Removed"], ["reactivated", "Brought back"]];
const LAYER_LISTS = [
    ["layers_added", "Added"], ["layers_updated", "Changed"], ["layers_removed", "Removed"], ["layers_reactivated", "Brought back"],
];

const text = (value) => (typeof value === "string" ? value.trim() : "");
const plural = (count, noun) => `${count} ${noun}${count === 1 ? "" : "s"}`;

function describeItems(change) {
    const parts = [[FEATURE_LISTS, "feature"], [LAYER_LISTS, "imagery layer"]].flatMap(([lists, noun]) => lists
        .map(([list, verb]) => [Array.isArray(change[list]) ? change[list].length : 0, verb])
        .filter(([count]) => count > 0)
        .map(([count, verb]) => `${verb} ${plural(count, noun)}`));
    return parts.map((part, index) => (index === 0 ? part : part.charAt(0).toLowerCase() + part.slice(1))).join(", ")
        || "Changed the map";
}

function describe(change) {
    const note = text(change.note);
    switch (change.action) {
        case "create_map": return "Made the map";
        case "start_phase": return note ? `Started the phase ${note}` : "Started a phase";
        case "update_phase": return note ? `Changed the phase ${note}` : "Changed a phase";
        case "update_map": return note ? `Changed the ${note}` : "Changed the map";
        case "archive_map": return "Deleted the map";
        case "restore": return `Restored version ${Number(change.to_version) || "?"}`;
        case "undo": return `Undid the change made in version ${Number(text(change.undoes).slice(2)) || "?"}`;
        default: return describeItems(change);
    }
}

function who(change) {
    const agent = text(change.actor?.agent?.name);
    const person = text(change.actor?.display_name);
    return agent && person ? `${agent}, for ${person}` : agent || person || "Someone";
}

function when(value) {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "" : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** Newest first, with every part of one restore or undo as a single entry. */
function readEntries(items) {
    const entries = [];
    const operations = new Map();
    const changes = items.filter((item) => CHANGE_ID_PATTERN.test(text(item?.id)) && Number(item.version) > 0);
    for (const change of changes.sort((left, right) => left.version - right.version)) {
        const entry = {
            id: change.id,
            version: Number(change.version),
            summary: describe(change),
            note: change.origin === "ask_ai" || ["retract_feature", "remove_layer"].includes(change.action) ? text(change.note) : "",
            detail: [who(change), change.origin === "ask_ai" ? "Ask AI" : "", when(change.at)].filter(Boolean).join(" · "),
            undoable: change.undoable === true,
        };
        const operation = text(change.operation_id);
        if (operation && operations.has(operation)) {
            Object.assign(operations.get(operation), entry);
            continue;
        }
        if (operation) {
            operations.set(operation, entry);
        }
        entries.push(entry);
    }
    return entries.reverse();
}

function button(label, name, onClick, disabled = false) {
    const control = document.createElement("button");
    control.type = "button";
    control.className = "btn btn-link btn-sm p-0 me-3";
    control.textContent = label;
    control.setAttribute("aria-label", name);
    control.disabled = disabled;
    control.addEventListener("click", onClick);
    return control;
}

/**
 * The History section. `getView` gives the version on show and the snapshot's `version`, `canRestore` and
 * `restoring`; `showVersion` shows a version, or the latest for null; `onChanged` redraws the map.
 */
export function createMapHistory({ mapId, accessQuery, getView, showVersion, onChanged }) {
    const list = document.getElementById("shared-map-history");
    const outcome = document.getElementById("shared-map-history-outcome");
    const more = document.getElementById("shared-map-history-more");
    const dialog = document.getElementById("shared-map-confirm");
    let pages = 1;
    let entries = [];
    let working = false;
    let confirmed = null;

    const path = (rest, extra = {}) => {
        const query = accessQuery();
        Object.entries(extra).forEach(([name, value]) => query.set(name, String(value)));
        return `/api/shared-maps/${encodeURIComponent(mapId)}/${rest}?${query.toString()}`;
    };

    async function send(url, options = {}) {
        const response = await fetch(url, { credentials: "same-origin", headers: { Accept: "application/json", "Content-Type": "application/json" }, ...options });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(text(body?.error) || "The map could not be changed.");
        }
        return body;
    }

    function showOutcome(message, failed, refused = []) {
        outcome.className = `alert ${failed ? "alert-danger" : "alert-success"} small py-2`;
        const line = document.createElement("div");
        line.textContent = message;
        const left = document.createElement("ul");
        left.className = "mb-0 ps-3";
        left.replaceChildren(...refused.map((item) => {
            const entry = document.createElement("li");
            entry.textContent = `${text(item.label) || "An item"}: ${text(item.message)}`;
            return entry;
        }));
        outcome.replaceChildren(line, ...(refused.length > 0 ? [left] : []));
    }

    async function goBack(url, body, doneText) {
        working = true;
        render();
        try {
            const options = { method: "POST", ...(body ? { body: JSON.stringify(body) } : {}) };
            let result = await send(url, options);
            for (let call = 1; result.status !== "complete" && call < MAX_REWIND_CALLS; call += 1) {
                result = await send(url, options);
            }
            if (result.status !== "complete") {
                throw new Error("This is taking longer than expected. Try again to carry on.");
            }
            const refused = Array.isArray(result.refused) ? result.refused : [];
            const nothing = refused.length > 0 ? "Nothing was changed." : "The map already looks like that.";
            showOutcome(result.unchanged ? nothing : doneText, false, refused);
            showVersion(null);
        } catch (error) {
            showOutcome(error.message, true);
            onChanged();
        } finally {
            working = false;
            render();
        }
    }

    const restoreTo = (version) => goBack(
        path("restore"), { to_version: version, seen_version: getView().version }, `Restored version ${version}.`,
    );
    const undo = (changeId) => goBack(path(`changes/${encodeURIComponent(changeId)}/undo`), null, "The change was undone.");

    function ask(title, message, label, action) {
        document.getElementById("shared-map-confirm-title").textContent = title;
        document.getElementById("shared-map-confirm-text").textContent = message;
        document.getElementById("shared-map-confirm-button").textContent = label;
        confirmed = action;
        window.bootstrap.Modal.getOrCreateInstance(dialog).show();
    }

    document.getElementById("shared-map-confirm-button").addEventListener("click", () => {
        window.bootstrap.Modal.getOrCreateInstance(dialog).hide();
        confirmed?.();
        confirmed = null;
    });
    more.addEventListener("click", () => {
        pages += 1;
        load();
    });

    function row(entry) {
        const { version, shownVersion, canRestore, restoring } = getView();
        const latest = entry.version === version;
        const shown = shownVersion === entry.version;
        const locked = working || Boolean(restoring);
        const item = document.createElement("li");
        item.className = `list-group-item small px-2 py-2${shown ? " list-group-item-primary" : ""}`;
        const heading = document.createElement("div");
        heading.className = "d-flex justify-content-between gap-2";
        const summary = document.createElement("span");
        summary.className = "fw-semibold";
        summary.textContent = entry.summary;
        const number = document.createElement("span");
        number.className = "text-muted text-nowrap";
        number.textContent = `Version ${entry.version}`;
        heading.append(summary, number);
        const note = document.createElement("div");
        note.textContent = entry.note ? `“${entry.note}”` : "";
        note.classList.toggle("d-none", !entry.note);
        const detail = document.createElement("div");
        detail.className = "text-muted";
        detail.textContent = entry.detail;
        const actions = document.createElement("div");
        actions.append(button(shown ? "Showing" : "Show", `Show the map at version ${entry.version}`, () => showVersion(latest ? null : entry.version)));
        if (canRestore && !latest) {
            actions.append(button("Restore this version", `Restore version ${entry.version}`, () => ask(
                `Restore version ${entry.version}?`,
                `The map's places, routes, areas, imagery layers and basemap go back to how they were in version ${entry.version}, for everyone. Phases, titles and phase names stay as they are now. This is recorded in History as a new change, and you can undo it.`,
                "Restore", () => restoreTo(entry.version),
            ), locked));
        }
        if (canRestore && entry.undoable) {
            actions.append(button("Undo this change", `Undo the change made in version ${entry.version}`, () => ask(
                "Undo this change?",
                `“${entry.summary}” is taken back for everyone. Anything a later change also touched is left as it is. This is recorded in History as a new change, and you can undo it.`,
                "Undo", () => undo(entry.id),
            ), locked));
        }
        item.append(heading, note, detail, actions);
        return item;
    }

    function render() {
        const { version, canRestore, restoring } = getView();
        const rows = entries.map(row);
        if (restoring) {
            const item = document.createElement("li");
            item.className = "list-group-item list-group-item-warning small px-2 py-2";
            const message = document.createElement("div");
            message.textContent = "This map is being put back to an earlier version and can't be changed until that's done.";
            item.append(message);
            if (canRestore && !working) {
                item.append(button("Carry on", "Carry on putting the map back", () => (
                    restoring.undoes ? undo(restoring.undoes) : restoreTo(restoring.toVersion)
                )));
            }
            rows.unshift(item);
        }
        list.replaceChildren(...rows);
        more.classList.toggle("d-none", version - pages * PAGE_VERSIONS <= 0);
    }

    /** Read the log again, for a new version of the map or an earlier page. */
    async function load() {
        const { version } = getView();
        const ends = Array.from({ length: pages }, (_, page) => version - page * PAGE_VERSIONS).filter((end) => end > 0);
        try {
            const answers = await Promise.all(ends.map((end) => send(path("changes", {
                since_version: Math.max(0, end - PAGE_VERSIONS), limit: PAGE_VERSIONS,
            }))));
            entries = readEntries(answers.flatMap((answer) => (Array.isArray(answer.items) ? answer.items : [])));
            render();
        } catch (error) {
            showOutcome("The map's history could not be loaded.", true);
        }
    }

    return { load, render };
}
