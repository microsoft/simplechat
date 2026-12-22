// chat-scene-results.js
import { fetchAgentCitationArtifact } from "./chat-citations.js";

/**
 * The scenes a Planetary Computer action found, listed under the reply.
 *
 * Every word on the card comes from an outside catalog, so it is written only with textContent.
 */

const SCENE_RESULTS_RENDER_TYPE = "imagery_search_results";
const SCENE_SEARCH_FUNCTION_NAME = "search_scenes";
const MAX_SCENES = 50;

const DATE_FORMAT = new Intl.DateTimeFormat(undefined, { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });

function parseJsonValue(value) {
    if (typeof value !== "string") {
        return value && typeof value === "object" ? value : null;
    }
    try {
        return JSON.parse(value);
    } catch (error) {
        return null;
    }
}

function readSceneResults(citation) {
    const result = parseJsonValue(citation?.function_result);
    if (!result || result.success === false || result.render_type !== SCENE_RESULTS_RENDER_TYPE || !Array.isArray(result.scenes)) {
        return null;
    }
    return result;
}

// A long result is stored apart from its message, which keeps only the first rows of the list.
async function resolveSceneResults(citation, conversationId) {
    const local = readSceneResults(citation);
    if (!local && citation?.function_name !== SCENE_SEARCH_FUNCTION_NAME) {
        return null;
    }
    if (citation?.artifact_id && conversationId) {
        try {
            const stored = readSceneResults(await fetchAgentCitationArtifact(conversationId, citation.artifact_id));
            if (stored) {
                return stored;
            }
        } catch (error) {
            console.warn("Failed to load the stored scene list", error);
        }
    }
    return local;
}

function formatDate(value) {
    const moment = typeof value === "string" ? new Date(value) : null;
    return moment && !Number.isNaN(moment.getTime()) ? DATE_FORMAT.format(moment) : "";
}

export function formatSceneDate(scene) {
    const acquired = formatDate(scene.acquired_at);
    if (acquired) {
        return acquired;
    }
    const range = [formatDate(scene.acquired_from), formatDate(scene.acquired_to)].filter(Boolean);
    return range.length ? range.join(" to ") : "Date not given";
}

export function formatSceneCloudCover(scene) {
    const cover = scene.cloud_cover;
    if (typeof cover !== "number" || !Number.isFinite(cover)) {
        return "–";
    }
    return cover > 0 && cover < 1 ? "<1%" : `${Math.round(cover)}%`;
}

export function formatSceneArea(scene) {
    const box = scene.bbox;
    if (!Array.isArray(box) || box.length !== 4 || !box.every((part) => typeof part === "number" && Number.isFinite(part))) {
        return "–";
    }
    return box.map((part) => part.toFixed(2)).join(", ");
}

function appendCell(row, tagName, text, className = "") {
    const cell = document.createElement(tagName);
    cell.className = className;
    cell.textContent = text;
    if (tagName === "th") {
        cell.scope = "col";
    }
    row.append(cell);
}

function createSceneResultsCard(result) {
    const scenes = result.scenes
        .filter((scene) => scene && typeof scene === "object" && typeof scene.item_id === "string" && scene.item_id)
        .slice(0, MAX_SCENES);
    const collectionTitle = String(result.collection_title || result.collection_id || "Imagery");

    const card = document.createElement("section");
    card.className = "scene-results-card card border-0 shadow-sm p-2 mt-2";
    card.setAttribute("aria-label", `Scenes found in ${collectionTitle}`);

    const header = document.createElement("div");
    header.className = "d-flex align-items-start gap-2";
    const icon = document.createElement("i");
    icon.className = "bi bi-globe-americas text-primary mt-1";
    icon.setAttribute("aria-hidden", "true");
    const copy = document.createElement("div");
    copy.className = "flex-grow-1 text-truncate";
    const title = document.createElement("div");
    title.className = "fw-semibold text-truncate";
    title.textContent = collectionTitle;
    const headline = document.createElement("div");
    headline.className = "small text-muted";
    const count = scenes.length === 0 ? "No scenes found" : `${scenes.length} scene${scenes.length === 1 ? "" : "s"}`;
    headline.textContent = result.more_available === true && scenes.length ? `${count}, more in the catalog` : count;
    copy.append(title, headline);
    header.append(icon, copy);
    card.append(header);

    if (scenes.length) {
        const wrapper = document.createElement("div");
        wrapper.className = "table-responsive mt-2";
        wrapper.style.maxHeight = "18rem";
        wrapper.tabIndex = 0;
        wrapper.setAttribute("role", "region");
        wrapper.setAttribute("aria-label", "Scene list");
        const table = document.createElement("table");
        table.className = "table table-sm small mb-0 align-middle";
        const head = document.createElement("thead");
        const headRow = document.createElement("tr");
        ["Date (UTC)", "Cloud", "West, south, east, north", "Scene"].forEach((label) => appendCell(headRow, "th", label));
        head.append(headRow);
        const body = document.createElement("tbody");
        scenes.forEach((scene) => {
            const row = document.createElement("tr");
            appendCell(row, "td", formatSceneDate(scene), "text-nowrap");
            appendCell(row, "td", formatSceneCloudCover(scene));
            appendCell(row, "td", formatSceneArea(scene), "text-nowrap");
            appendCell(row, "td", scene.item_id, "font-monospace text-break");
            body.append(row);
        });
        table.append(head, body);
        wrapper.append(table);
        card.append(wrapper);
    }

    const providers = Array.isArray(result.providers) ? result.providers.map((name) => String(name || "").trim()).filter(Boolean) : [];
    const credit = [
        providers.length ? `Data: ${providers.join(", ")}` : "",
        result.licence ? `Licence: ${result.licence}` : "",
        String(result.source_action_name || ""),
    ].filter(Boolean);
    if (credit.length) {
        const footer = document.createElement("div");
        footer.className = "small text-muted mt-1";
        footer.textContent = credit.join(" · ");
        card.append(footer);
    }
    return card;
}

export async function renderSceneResults(messageElement, agentCitations = [], conversationId = "") {
    const container = messageElement?.querySelector(".inline-visualizations-container");
    if (!container) {
        return;
    }
    container.querySelectorAll(".scene-results-card").forEach((card) => card.remove());
    const citations = Array.isArray(agentCitations) ? agentCitations : [];
    const results = await Promise.all(citations.map((citation) => resolveSceneResults(citation, conversationId)));
    const seen = new Set();
    results.filter(Boolean).forEach((result) => {
        const fingerprint = JSON.stringify(result);
        if (!seen.has(fingerprint)) {
            seen.add(fingerprint);
            container.append(createSceneResultsCard(result));
        }
    });
    container.classList.toggle("d-none", container.children.length === 0);
}
