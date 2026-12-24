// shared-map-viewer.js
// The classic interface's full-page viewer for a shared map, opened from a conversation or from Documents.
//
// The map is read from SimpleChat's shared-map routes, which check that the signed-in person can
// open the conversation or the document before they reach the map server. Following the map live, the page listens
// to its change events and redraws each new version, outlining what changed for a few seconds. The
// timeline replays the map at any earlier version, and each phase can be shown or hidden.
//
// Every label, description, category and field is action output, so it is only ever written with
// textContent. Tiles come only from SimpleChat's tile route, and the map is drawn on black where a
// tile is missing.
//
// The list of changes, with undo and restore, is in shared-map-history.js.

import { createMapHistory } from "./shared-map-history.js";

const MAP_ID_PATTERN = /^map-[0-9a-f]{20}$/;
const PHASE_ID_PATTERN = /^P\d{1,3}$/;
const TILESET_PATTERN = /^[A-Za-z0-9._-]{1,64}$/;
const COLOR_PATTERN = /^#[0-9a-f]{3,8}$/i;
const DEFAULT_COLOR = "#4dabf7";
const HIGHLIGHT_COLOR = "#ffd43b";
const HIGHLIGHT_MILLISECONDS = 4000;
const LIVE_REDRAW_DELAY_MILLISECONDS = 400;
const TIMELINE_DELAY_MILLISECONDS = 250;

const root = document.getElementById("shared-map-viewer");
const mapId = root?.dataset.mapId || "";
const conversationId = root?.dataset.conversationId || "";
const documentId = root?.dataset.documentId || "";
const workspace = root?.dataset.workspace || "personal";
const FROZEN_NOTICES = {
    deleted: "This map is no longer in the workspace. You see the last version shown here.",
    unshared: "This map is no longer shared with you. You see the last version shown here.",
};
const state = {
    asOfVersion: Number(root?.dataset.asOfVersion) || null,
    snapshot: null,
    hiddenPhases: new Set(),
    highlighted: new Set(),
    fitted: false,
    eventSource: null,
    lastVersion: 0,
};

function element(id) {
    return document.getElementById(id);
}

function safeColor(value, fallback = DEFAULT_COLOR) {
    return typeof value === "string" && COLOR_PATTERN.test(value.trim()) ? value.trim() : fallback;
}

function safeText(value, fallback = "") {
    return typeof value === "string" && value.trim() ? value.trim() : fallback;
}

function finite(value) {
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
}

function showAlert(message) {
    const alertElement = element("shared-map-alert");
    alertElement.textContent = message;
    alertElement.classList.remove("d-none");
}

function hideAlert() {
    element("shared-map-alert").classList.add("d-none");
}

/** How the reader reaches the map: through its document, or through a conversation that shows it. */
function accessQuery() {
    return new URLSearchParams(documentId
        ? { document_id: documentId, workspace }
        : { conversation_id: conversationId });
}

function snapshotUrl() {
    const query = accessQuery();
    if (state.asOfVersion) {
        query.set("as_of_version", String(state.asOfVersion));
    }
    return `/api/shared-maps/${encodeURIComponent(mapId)}/snapshot?${query.toString()}`;
}

function eventsUrl(sinceVersion) {
    const query = accessQuery();
    query.set("since_version", String(Math.max(0, sinceVersion)));
    return `/api/shared-maps/${encodeURIComponent(mapId)}/events?${query.toString()}`;
}

/* ------------------------------------------------------------------------ */
/* Reading a snapshot                                                       */
/* ------------------------------------------------------------------------ */

function readFeatures(snapshot) {
    const features = [];
    const add = (kind, entry) => {
        const phaseId = safeText(entry?.phase_id);
        const id = safeText(entry?.feature_id || entry?.id);
        if (!id || !PHASE_ID_PATTERN.test(phaseId)) {
            return;
        }
        const base = {
            id,
            kind,
            phaseId,
            label: safeText(entry.label, "Map item"),
            description: safeText(entry.description),
            category: safeText(entry.category, "Uncategorized").slice(0, 60),
            fields: Array.isArray(entry.fields) ? entry.fields.slice(0, 12) : [],
            updatedVersion: finite(entry.updated_version) || finite(entry.created_version) || 0,
        };
        if (kind === "marker") {
            const longitude = finite(entry.longitude);
            const latitude = finite(entry.latitude);
            if (longitude === null || latitude === null || Math.abs(longitude) > 180 || Math.abs(latitude) > 90) {
                return;
            }
            features.push({ ...base, coordinates: [longitude, latitude], color: safeColor(entry.color) });
            return;
        }
        const coordinates = (Array.isArray(entry.coordinates) ? entry.coordinates : [])
            .map((pair) => (Array.isArray(pair) ? [finite(pair[0]), finite(pair[1])] : [null, null]))
            .filter(([longitude, latitude]) => longitude !== null && latitude !== null
                && Math.abs(longitude) <= 180 && Math.abs(latitude) <= 90);
        if (coordinates.length < (kind === "path" ? 2 : 3)) {
            return;
        }
        features.push({
            ...base,
            coordinates,
            color: safeColor(entry.stroke_color),
            fill: safeColor(entry.fill_color, "rgba(77, 171, 247, 0.2)"),
            width: Math.min(12, Math.max(1, finite(entry.line_width) || 4)),
        });
    };
    (snapshot.areas || []).forEach((entry) => add("area", entry));
    (snapshot.paths || []).forEach((entry) => add("path", entry));
    (snapshot.markers || []).forEach((entry) => add("marker", entry));
    return features;
}

function readSnapshot(raw) {
    if (!raw || raw.map_id !== mapId) {
        return null;
    }
    const tileset = safeText(raw.tileset_id, "microsoft.base.road");
    if (!TILESET_PATTERN.test(tileset)) {
        return null;
    }
    const phases = (Array.isArray(raw.phases) ? raw.phases : [])
        .filter((phase) => PHASE_ID_PATTERN.test(safeText(phase?.id)))
        .map((phase) => ({
            id: phase.id,
            name: safeText(phase.name, phase.id),
            color: safeColor(phase.color),
            status: phase.status === "closed" ? "closed" : "open",
            featureCount: finite(phase.feature_count) || 0,
        }));
    return {
        title: safeText(raw.title, "Shared map"),
        summary: safeText(raw.summary),
        tileUrlTemplate: `/api/shared-maps/tiles/${tileset}/{z}/{x}/{y}`,
        attribution: safeText(raw.tile_attribution),
        version: finite(raw.version) || 1,
        asOfVersion: finite(raw.as_of_version) || finite(raw.version) || 1,
        phases,
        features: readFeatures(raw),
        canRestore: raw.access?.live !== false && raw.archived !== true && raw.access?.can_restore === true,
        restoring: raw.restoring ? { toVersion: finite(raw.restoring.to_version) || 0, undoes: safeText(raw.restoring.undoes) } : null,
        notice: raw.access?.live === false
            ? FROZEN_NOTICES[raw.access.frozen_reason] || FROZEN_NOTICES.deleted
            : raw.archived === true ? "This map was deleted from the workspace, so it can no longer change." : "",
    };
}

/* ------------------------------------------------------------------------ */
/* The map                                                                  */
/* ------------------------------------------------------------------------ */

let olMap = null;
let vectorSource = null;
let overlay = null;
let pinned = false;

function showPopup(feature, coordinate) {
    const details = feature.get("details");
    const popup = element("shared-map-popup");
    const title = document.createElement("div");
    title.className = "fw-semibold";
    title.textContent = details.label;
    const children = [title];
    if (details.description) {
        const description = document.createElement("div");
        description.className = "text-muted";
        description.textContent = details.description;
        children.push(description);
    }
    const fields = document.createElement("dl");
    fields.className = "row mb-0 mt-1";
    const rows = [
        { label: "Phase", value: details.phaseName },
        { label: "Category", value: details.category },
        ...details.fields,
    ];
    rows.forEach((field) => {
        const label = safeText(field?.label);
        const value = typeof field?.value === "number" ? String(field.value) : safeText(field?.value);
        if (!label || !value) {
            return;
        }
        const term = document.createElement("dt");
        term.className = "col-5 fw-normal text-muted";
        term.textContent = label;
        const definition = document.createElement("dd");
        definition.className = "col-7 mb-0 text-break";
        definition.textContent = value;
        fields.append(term, definition);
    });
    children.push(fields);
    popup.replaceChildren(...children);
    popup.classList.remove("d-none");
    overlay.setPosition(details.anchor || coordinate);
}

function hidePopup() {
    element("shared-map-popup").classList.add("d-none");
    overlay?.setPosition(undefined);
}

function createMap(snapshot) {
    const ol = window.ol;
    if (!ol?.Map) {
        throw new Error("OpenLayers is not available.");
    }
    const target = element("shared-map-canvas");
    vectorSource = new ol.source.Vector();
    overlay = new ol.Overlay({
        element: element("shared-map-popup"),
        positioning: "bottom-center",
        offset: [0, -12],
        stopEvent: true,
    });
    olMap = new ol.Map({
        target,
        layers: [
            new ol.layer.Tile({
                source: new ol.source.XYZ({ url: snapshot.tileUrlTemplate, crossOrigin: "anonymous", maxZoom: 15 }),
            }),
            new ol.layer.Vector({ source: vectorSource }),
        ],
        overlays: [overlay],
        view: new ol.View({ center: ol.proj.fromLonLat([0, 20]), zoom: 2, maxZoom: 15 }),
        controls: ol.control.defaults.defaults({ attribution: false }),
    });
    olMap.on("pointermove", (event) => {
        if (event.dragging) {
            return;
        }
        const feature = olMap.forEachFeatureAtPixel(event.pixel, (found) => found);
        target.classList.toggle("cursor-pointer", Boolean(feature));
        if (pinned) {
            return;
        }
        if (feature) {
            showPopup(feature, event.coordinate);
        } else {
            hidePopup();
        }
    });
    olMap.on("click", (event) => {
        const feature = olMap.forEachFeatureAtPixel(event.pixel, (found) => found);
        pinned = Boolean(feature);
        if (feature) {
            showPopup(feature, event.coordinate);
        } else {
            hidePopup();
        }
    });
    target.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
            pinned = false;
            hidePopup();
        }
    });
}

function drawFeatures() {
    const ol = window.ol;
    const snapshot = state.snapshot;
    if (!olMap || !snapshot) {
        return;
    }
    const phaseNames = new Map(snapshot.phases.map((phase) => [phase.id, phase.name]));
    const drawn = [];
    snapshot.features
        .filter((feature) => !state.hiddenPhases.has(feature.phaseId))
        .forEach((feature) => {
            const lit = state.highlighted.has(feature.id);
            const details = {
                label: feature.label,
                description: feature.description,
                category: feature.category,
                phaseName: phaseNames.get(feature.phaseId) || feature.phaseId,
                fields: feature.fields,
            };
            let geometry;
            let style;
            if (feature.kind === "marker") {
                const position = ol.proj.fromLonLat(feature.coordinates);
                details.anchor = position;
                geometry = new ol.geom.Point(position);
                style = new ol.style.Style({
                    image: new ol.style.Circle({
                        radius: lit ? 10 : 7,
                        fill: new ol.style.Fill({ color: feature.color }),
                        stroke: new ol.style.Stroke({ color: lit ? HIGHLIGHT_COLOR : "#ffffff", width: lit ? 3 : 2 }),
                    }),
                });
            } else if (feature.kind === "path") {
                geometry = new ol.geom.LineString(feature.coordinates.map((point) => ol.proj.fromLonLat(point)));
                style = new ol.style.Style({
                    stroke: new ol.style.Stroke({ color: lit ? HIGHLIGHT_COLOR : feature.color, width: feature.width + (lit ? 3 : 0) }),
                });
            } else {
                geometry = new ol.geom.Polygon([feature.coordinates.map((point) => ol.proj.fromLonLat(point))]);
                style = new ol.style.Style({
                    stroke: new ol.style.Stroke({ color: lit ? HIGHLIGHT_COLOR : feature.color, width: lit ? 4 : 2 }),
                    fill: new ol.style.Fill({ color: feature.fill }),
                });
            }
            const olFeature = new ol.Feature({ geometry, details });
            olFeature.setStyle(style);
            drawn.push(olFeature);
        });
    vectorSource.clear();
    vectorSource.addFeatures(drawn);
    if (!state.fitted && drawn.length > 0) {
        state.fitted = true;
        olMap.getView().fit(vectorSource.getExtent(), { padding: [40, 40, 40, 40], maxZoom: 15, duration: 0 });
    }
}

/* ------------------------------------------------------------------------ */
/* The side panel                                                           */
/* ------------------------------------------------------------------------ */

function shownPhases() {
    return (state.snapshot?.phases || []).map((phase) => phase.id).filter((phaseId) => !state.hiddenPhases.has(phaseId));
}

function renderDownload() {
    element("shared-map-download").disabled = shownPhases().length === 0;
}

/** Download the version and phases on screen. The server checks access again and writes the file. */
async function downloadMap(format) {
    if (state.downloading) {
        return;
    }
    const phases = shownPhases();
    const query = accessQuery();
    query.set("format", format);
    query.set("as_of_version", String(state.snapshot.asOfVersion));
    if (phases.length !== state.snapshot.phases.length) {
        query.set("phases", phases.join(","));
    }
    // The button stays on: Bootstrap does not close the menu of one that is turned off.
    state.downloading = true;
    try {
        const response = await fetch(`/api/shared-maps/${encodeURIComponent(mapId)}/export?${query}`, { credentials: "same-origin" });
        if (!response.ok) {
            const body = await response.json().catch(() => null);
            showAlert(safeText(body?.error, "The map could not be downloaded."));
            return;
        }
        const named = /filename="([A-Za-z0-9-]{1,80})\.(?:geojson|kml)"/.exec(response.headers.get("Content-Disposition") || "");
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a");
        link.href = url;
        link.download = `${named ? named[1] : "map"}.${format}`;
        document.body.append(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(url);
    } catch {
        showAlert("The map could not be downloaded.");
    } finally {
        state.downloading = false;
    }
}

function renderPhases() {
    const container = element("shared-map-phases");
    const rows = state.snapshot.phases.map((phase) => {
        const row = document.createElement("div");
        row.className = "form-check d-flex align-items-center gap-2";
        const input = document.createElement("input");
        input.className = "form-check-input";
        input.type = "checkbox";
        input.id = `shared-map-phase-${phase.id}`;
        input.checked = !state.hiddenPhases.has(phase.id);
        input.addEventListener("change", () => {
            if (input.checked) {
                state.hiddenPhases.delete(phase.id);
            } else {
                state.hiddenPhases.add(phase.id);
            }
            drawFeatures();
            renderLegendAndList();
            renderDownload();
        });
        const label = document.createElement("label");
        label.className = "form-check-label small d-flex align-items-center gap-1 flex-grow-1 text-truncate";
        label.htmlFor = input.id;
        const dot = document.createElement("span");
        dot.className = "shared-map-phase-dot flex-shrink-0";
        dot.style.backgroundColor = phase.color;
        const name = document.createElement("span");
        name.className = "text-truncate";
        name.textContent = `${phase.id} · ${phase.name}`;
        label.append(dot, name);
        const count = document.createElement("span");
        count.className = "small text-muted";
        count.textContent = `${phase.featureCount}${phase.status === "open" ? " · open" : ""}`;
        row.append(input, label, count);
        return row;
    });
    container.replaceChildren(...rows);
}

function renderLegendAndList() {
    const snapshot = state.snapshot;
    const visible = snapshot.features.filter((feature) => !state.hiddenPhases.has(feature.phaseId));
    const counts = new Map();
    visible.forEach((feature) => counts.set(feature.category, (counts.get(feature.category) || 0) + 1));
    const legend = [...counts.entries()]
        .sort((left, right) => right[1] - left[1] || left[0].localeCompare(right[0]))
        .map(([category, count]) => {
            const chip = document.createElement("span");
            chip.className = "badge rounded-pill text-bg-light border";
            chip.textContent = `${category} ${count}`;
            return chip;
        });
    element("shared-map-legend").replaceChildren(...legend);

    const phaseNames = new Map(snapshot.phases.map((phase) => [phase.id, phase.name]));
    const items = visible.map((feature) => {
        const item = document.createElement("li");
        const label = document.createElement("span");
        label.className = "fw-semibold";
        label.textContent = feature.label;
        const meta = document.createElement("span");
        meta.className = "text-muted";
        meta.textContent = ` · ${phaseNames.get(feature.phaseId) || feature.phaseId} · ${feature.category}`;
        item.append(label, meta);
        return item;
    });
    element("shared-map-list").replaceChildren(...items);
    element("shared-map-list-summary").textContent = `List what the map shows (${visible.length})`;
}

function renderHeader() {
    const snapshot = state.snapshot;
    element("shared-map-title").textContent = snapshot.title;
    const version = state.asOfVersion
        ? `Version ${snapshot.asOfVersion} of ${snapshot.version}`
        : `Version ${snapshot.version}`;
    element("shared-map-subtitle").textContent = snapshot.summary ? `${version} · ${snapshot.summary}` : version;
    element("shared-map-attribution").textContent = snapshot.attribution ? `Azure Maps · ${snapshot.attribution}` : "Azure Maps";
    const timeline = element("shared-map-timeline");
    timeline.max = String(snapshot.version);
    timeline.value = String(snapshot.asOfVersion);
    timeline.disabled = snapshot.version < 2;
    timeline.setAttribute("aria-valuetext", `Version ${snapshot.asOfVersion} of ${snapshot.version}`);
    element("shared-map-back-to-live").classList.toggle("d-none", !state.asOfVersion);
}

function setLiveBadge(label, live) {
    const badge = element("shared-map-live");
    badge.textContent = label;
    badge.classList.toggle("text-bg-success", live);
    badge.classList.toggle("text-bg-secondary", !live);
}

/* ------------------------------------------------------------------------ */
/* Loading and live updates                                                 */
/* ------------------------------------------------------------------------ */

async function loadSnapshot({ highlightSince = null } = {}) {
    try {
        const response = await fetch(snapshotUrl(), { credentials: "same-origin", headers: { Accept: "application/json" } });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(safeText(body?.error, "The shared map could not be loaded."));
        }
        const snapshot = readSnapshot(body);
        if (!snapshot) {
            throw new Error("The map server returned a map this page cannot draw.");
        }
        state.snapshot = snapshot;
        state.lastVersion = Math.max(state.lastVersion, snapshot.version);
        state.highlighted = highlightSince === null
            ? new Set()
            : new Set(snapshot.features.filter((feature) => feature.updatedVersion > highlightSince).map((feature) => feature.id));
        if (snapshot.notice) {
            showAlert(snapshot.notice);
        } else {
            hideAlert();
        }
        if (!olMap) {
            try {
                createMap(snapshot);
            } catch (error) {
                showAlert("This map could not be drawn in this browser. Everything it shows is listed beside it.");
            }
        }
        renderHeader();
        renderPhases();
        renderDownload();
        renderLegendAndList();
        drawFeatures();
        if (historyVersion !== snapshot.version) {
            historyVersion = snapshot.version;
            mapHistory.load();
        } else {
            mapHistory.render();
        }
        if (state.highlighted.size > 0) {
            window.setTimeout(() => {
                state.highlighted = new Set();
                drawFeatures();
            }, HIGHLIGHT_MILLISECONDS);
        }
    } catch (error) {
        showAlert(error.message || "The shared map could not be loaded.");
    }
}

let redrawTimer = null;

function followLive() {
    state.eventSource?.close();
    state.eventSource = null;
    if (state.asOfVersion || state.snapshot?.notice || typeof EventSource === "undefined") {
        setLiveBadge(state.snapshot?.notice ? "No longer updated" : state.asOfVersion ? "Replay" : "Live updates off", false);
        return;
    }
    setLiveBadge("Connecting", false);
    const source = new EventSource(eventsUrl(state.lastVersion));
    source.onopen = () => setLiveBadge("Live", true);
    source.onerror = () => setLiveBadge(source.readyState === EventSource.CLOSED ? "Live updates off" : "Reconnecting", false);
    source.addEventListener("change", (event) => {
        let version = 0;
        try {
            version = finite(JSON.parse(event.data)?.version) || 0;
        } catch (error) {
            version = 0;
        }
        if (version <= state.lastVersion) {
            return;
        }
        const previous = state.snapshot?.version || 0;
        state.lastVersion = version;
        window.clearTimeout(redrawTimer);
        redrawTimer = window.setTimeout(() => loadSnapshot({ highlightSince: previous }), LIVE_REDRAW_DELAY_MILLISECONDS);
    });
    state.eventSource = source;
}

let timelineTimer = null;

const mapHistory = createMapHistory({
    mapId,
    accessQuery,
    getView: () => ({
        version: state.snapshot?.version || 0,
        shownVersion: state.snapshot?.asOfVersion || 0,
        canRestore: state.snapshot?.canRestore === true,
        restoring: state.snapshot?.restoring || null,
    }),
    showVersion: (version) => showVersion(version),
    onChanged: () => loadSnapshot(),
});
let historyVersion = 0;

function showVersion(version) {
    state.asOfVersion = version && state.snapshot && version < state.lastVersion ? version : null;
    loadSnapshot().then(followLive);
}

function start() {
    if (!root || !MAP_ID_PATTERN.test(mapId) || (!conversationId && !documentId)) {
        showAlert("This map link is not valid.");
        return;
    }
    element("shared-map-timeline").addEventListener("input", (event) => {
        const version = Number(event.target.value);
        window.clearTimeout(timelineTimer);
        timelineTimer = window.setTimeout(() => showVersion(version), TIMELINE_DELAY_MILLISECONDS);
    });
    element("shared-map-back-to-live").addEventListener("click", () => showVersion(null));
    root.querySelectorAll("[data-map-export]").forEach((item) => {
        item.addEventListener("click", () => downloadMap(item.dataset.mapExport));
    });
    loadSnapshot().then(followLive);
}

start();
