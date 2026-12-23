// view-utils.js
// Shared utilities for list/grid view toggle, name humanization, and view modal
// Used by personal and group agents/actions workspace modules

export const MCP_STDIO_REMOVED_MESSAGE = 'This action uses stdio, which is no longer supported. Reconfigure it to use a supported remote MCP server, or delete it.';

export function isMcpActionType(type) {
    return typeof type === 'string'
        && ['mcp', 'mcpplugin', 'modelcontextprotocol', 'modelcontextprotocolplugin']
            .includes(type.replace(/[\s_-]/g, '').toLowerCase());
}

export function getMcpRetirementStatus(action) {
    if (!action || typeof action !== 'object') {
        return null;
    }
    const serverStatus = action.execution_status;
    const fields = action.additionalFields || action.additional_fields || {};
    const declaredType = action.type;
    const effectiveType = declaredType == null || (typeof declaredType === 'string' && !declaredType.trim())
        ? action.metadata?.type
        : declaredType;
    const retiredTransport = typeof fields.transport === 'string' && fields.transport.trim().toLowerCase() === 'stdio';
    const retiredEndpoint = typeof action.endpoint === 'string' && action.endpoint.trim().toLowerCase().startsWith('stdio:');
    if ((serverStatus?.state === 'unsupported' && serverStatus.code === 'mcp_stdio_removed')
        || (isMcpActionType(effectiveType) && (retiredTransport || retiredEndpoint))) {
        return {
            state: 'unsupported',
            code: 'mcp_stdio_removed',
            message: MCP_STDIO_REMOVED_MESSAGE
        };
    }
    return null;
}

export function createMcpRetirementNotice(action) {
    const status = getMcpRetirementStatus(action);
    if (!status) {
        return null;
    }
    const notice = document.createElement('div');
    notice.className = 'alert alert-warning small mcp-retirement-notice';
    notice.setAttribute('role', 'status');
    notice.textContent = status.message;
    return notice;
}

/**
 * Convert a technical name to a human-readable display name.
 * Handles underscores, camelCase, PascalCase, and consecutive uppercase.
 * Examples:
 *   "sql_query" → "Sql Query"
 *   "myAgentName" → "My Agent Name"
 *   "OpenAPIPlugin" → "Open API Plugin"
 *   "log_analytics" → "Log Analytics"
 */
export function humanizeName(name) {
    if (!name) return "";
    // Replace underscores and hyphens with spaces
    let result = name.replace(/[_-]/g, " ");
    // Insert space before uppercase letters that follow lowercase letters (camelCase)
    result = result.replace(/([a-z])([A-Z])/g, "$1 $2");
    // Insert space between consecutive uppercase followed by lowercase (e.g., "APIPlugin" → "API Plugin")
    result = result.replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2");
    // Capitalize first letter of each word
    result = result.replace(/\b\w/g, (c) => c.toUpperCase());
    // Collapse multiple spaces
    result = result.replace(/\s+/g, " ").trim();
    return result;
}

/**
 * Truncate a description string to maxLen characters, appending "…" if truncated.
 */
export function truncateDescription(text, maxLen = 100) {
    if (!text) return "";
    if (text.length <= maxLen) return text;
    return text.substring(0, maxLen).trimEnd() + "…";
}

/**
 * Escape HTML entities to prevent XSS.
 */
export function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str).replace(/[&<>"']/g, (character) =>
        ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[character])
    );
}

/**
 * Get an appropriate Bootstrap icon class for an action/plugin type.
 */
export function getTypeIcon(type) {
    if (!type) return "bi-lightning-charge";
    const t = type.toLowerCase();
    if (t.includes("sql")) return "bi-database";
    if (t.includes("cosmos")) return "bi-database-fill-gear";
    if (t.includes("rocksdb")) return "bi-hdd-stack";
    if (t.includes("chart")) return "bi-bar-chart-line";
    if (t.includes("simplechat")) return "bi-chat-square-dots";
    if (t === "control_center") return "bi-speedometer2";
    if (t === "mcp" || t.includes("model_context_protocol")) return "bi-diagram-3";
    if (t.includes("openapi")) return "bi-globe";
    if (t.includes("log_analytics")) return "bi-graph-up";
    if (t.includes("msgraph")) return "bi-microsoft";
    if (t.includes("azure_maps") || t.includes("openlayers")) return "bi-geo-alt";
    if (t === "databricks" || t === "databricks_table") return "bi-bricks";
    if (t.includes("snowflake")) return "bi-snow2";
    if (t.includes("tableau")) return "bi-bar-chart";
    if (t === "planetary_computer") return "bi-globe-americas";
    if (t === "geospatial") return "bi-rulers";
    if (t.includes("yamcs")) return "bi-broadcast-pin";
    if (t.includes("http") || t.includes("smart_http")) return "bi-cloud-arrow-up";
    if (t.includes("azure_function")) return "bi-lightning";
    if (t.includes("blob")) return "bi-file-earmark";
    if (t.includes("queue")) return "bi-inbox";
    if (t.includes("embedding")) return "bi-vector-pen";
    if (t.includes("fact_memory")) return "bi-brain";
    if (t.includes("math")) return "bi-calculator";
    if (t.includes("text")) return "bi-fonts";
    if (t.includes("time")) return "bi-clock";
    return "bi-lightning-charge";
}

/**
 * Create the HTML string for a list/grid view toggle button group.
 * @param {string} prefix - Unique prefix for element IDs (e.g., "agents", "plugins", "group-agents")
 * @returns {string} HTML string
 */
export function createViewToggleHtml(prefix) {
    return `
        <div class="btn-group btn-group-sm" role="group" aria-label="View mode">
            <input type="radio" class="btn-check" name="${prefix}-view-mode" id="${prefix}-view-list" autocomplete="off" checked>
            <label class="btn btn-outline-secondary" for="${prefix}-view-list">
                <i class="bi bi-list-ul"></i>
            </label>
            <input type="radio" class="btn-check" name="${prefix}-view-mode" id="${prefix}-view-grid" autocomplete="off">
            <label class="btn btn-outline-secondary" for="${prefix}-view-grid">
                <i class="bi bi-grid-3x3-gap"></i>
            </label>
        </div>`;
}

/**
 * Set up view toggle event listeners and restore saved preference.
 * @param {string} prefix - Unique prefix matching createViewToggleHtml
 * @param {string} storageKey - localStorage key for persistence
 * @param {function} onSwitch - Callback receiving 'list' or 'grid'
 */
export function setupViewToggle(prefix, storageKey, onSwitch, options = {}) {
    const listRadio = document.getElementById(`${prefix}-view-list`);
    const gridRadio = document.getElementById(`${prefix}-view-grid`);
    if (!listRadio || !gridRadio) return;

    const mobileQuery = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
        ? window.matchMedia(options.mobileQuery || '(max-width: 991.98px)')
        : null;

    function getPreferredMode() {
        const saved = localStorage.getItem(storageKey);
        if (options.mobileDefault && mobileQuery && mobileQuery.matches) {
            return options.mobileDefault;
        }

        return saved === 'grid' ? 'grid' : 'list';
    }

    function applyMode(mode, persistPreference) {
        const resolvedMode = mode === 'grid' ? 'grid' : 'list';
        listRadio.checked = resolvedMode === 'list';
        gridRadio.checked = resolvedMode === 'grid';

        if (persistPreference) {
            localStorage.setItem(storageKey, resolvedMode);
        }

        onSwitch(resolvedMode);
    }

    if (listRadio.dataset.viewToggleBound === 'true' && gridRadio.dataset.viewToggleBound === 'true') {
        applyMode(getPreferredMode(), false);
        return;
    }

    listRadio.dataset.viewToggleBound = 'true';
    gridRadio.dataset.viewToggleBound = 'true';

    listRadio.addEventListener("change", () => {
        if (listRadio.checked) {
            applyMode('list', true);
        }
    });

    gridRadio.addEventListener("change", () => {
        if (gridRadio.checked) {
            applyMode('grid', true);
        }
    });

    const syncPreferredMode = () => {
        applyMode(getPreferredMode(), false);
    };

    if (mobileQuery) {
        if (typeof mobileQuery.addEventListener === 'function') {
            mobileQuery.addEventListener('change', syncPreferredMode);
        } else if (typeof mobileQuery.addListener === 'function') {
            mobileQuery.addListener(syncPreferredMode);
        }
    }

    syncPreferredMode();
}

/**
 * Toggle visibility of list and grid containers.
 * @param {string} mode - 'list' or 'grid'
 * @param {HTMLElement} listContainer - The list/table container element
 * @param {HTMLElement} gridContainer - The grid container element
 */
export function switchViewContainers(mode, listContainer, gridContainer) {
    if (listContainer) {
        listContainer.classList.toggle("d-none", mode !== "list");
    }
    if (gridContainer) {
        gridContainer.classList.toggle("d-none", mode !== "grid");
    }
}

// ============================================================================
// VIEW MODAL — Lightweight read-only detail view
// ============================================================================

/**
 * Open a read-only view modal for an agent, action, or prompt.
 * @param {object} item - The agent or action data object
 * @param {'agent'|'action'|'prompt'} type - What kind of item this is
 * @param {object} [callbacks] - Optional action callbacks { onChat, onEdit, onDelete }
 */
export function openViewModal(item, type, callbacks = {}) {
    const modalEl = document.getElementById("item-view-modal");
    if (!modalEl) return;

    const dialogEl = modalEl.querySelector(".modal-dialog");
    const titleEl = modalEl.querySelector(".modal-title");
    const bodyEl = modalEl.querySelector(".modal-body");
    const footerEl = modalEl.querySelector(".modal-footer");
    if (!titleEl || !bodyEl || !footerEl) return;

    if (dialogEl) {
        dialogEl.className = type === "prompt"
            ? "modal-dialog modal-dialog-scrollable"
            : "modal-dialog modal-lg modal-dialog-scrollable";
    }

    if (type === "agent") {
        titleEl.textContent = "Agent Details";
        bodyEl.innerHTML = buildAgentViewHtml(item, {
            showInstructions: callbacks.showInstructions !== false,
        });
        hydrateAgentViewIcons(bodyEl, item);
    } else if (type === "prompt") {
        titleEl.textContent = "Prompt Details";
        bodyEl.innerHTML = buildPromptViewHtml(item);
    } else {
        titleEl.textContent = "Action Details";
        bodyEl.innerHTML = buildActionViewHtml(item);
        const retirementNotice = createMcpRetirementNotice(item);
        if (retirementNotice) {
            bodyEl.prepend(retirementNotice);
        }
    }

    // Build footer buttons dynamically
    footerEl.innerHTML = '';
    const { onChat, onEdit, onDelete } = callbacks;

    if (onChat && typeof onChat === 'function') {
        const chatBtn = document.createElement('button');
        chatBtn.type = 'button';
        chatBtn.className = 'btn btn-primary';
        chatBtn.innerHTML = '<i class="bi bi-chat-dots-fill me-1"></i>Chat';
        chatBtn.addEventListener('click', () => {
            bootstrap.Modal.getInstance(modalEl)?.hide();
            onChat(item);
        });
        footerEl.appendChild(chatBtn);
    }

    if (onEdit && typeof onEdit === 'function') {
        const editBtn = document.createElement('button');
        editBtn.type = 'button';
        editBtn.className = 'btn btn-outline-secondary';
        editBtn.innerHTML = '<i class="bi bi-pencil me-1"></i>Edit';
        if (type === 'action' && getMcpRetirementStatus(item)) {
            editBtn.textContent = 'Reconfigure';
        }
        editBtn.addEventListener('click', () => {
            bootstrap.Modal.getInstance(modalEl)?.hide();
            onEdit(item);
        });
        footerEl.appendChild(editBtn);
    }

    if (onDelete && typeof onDelete === 'function') {
        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'btn btn-outline-danger';
        delBtn.innerHTML = '<i class="bi bi-trash me-1"></i>Delete';
        delBtn.addEventListener('click', () => {
            bootstrap.Modal.getInstance(modalEl)?.hide();
            onDelete(item);
        });
        footerEl.appendChild(delBtn);
    }

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'btn btn-secondary';
    closeBtn.textContent = 'Close';
    closeBtn.setAttribute('data-bs-dismiss', 'modal');
    footerEl.appendChild(closeBtn);

    const modal = new bootstrap.Modal(modalEl);
    modal.show();
}

function normalizeDetailText(value) {
    return String(value ?? "").replace(/\s+/g, " ").trim();
}

function normalizeDetailList(value) {
    if (!Array.isArray(value)) return [];
    return value
        .map(item => {
            if (item && typeof item === "object") {
                return normalizeDetailText(item.display_name || item.displayName || item.name || item.label);
            }
            return normalizeDetailText(item);
        })
        .filter(Boolean);
}

function hasAgentValue(agent, propertyName) {
    return Object.prototype.hasOwnProperty.call(agent, propertyName)
        && agent[propertyName] !== null
        && agent[propertyName] !== undefined
        && agent[propertyName] !== "";
}

function getAgentModelLabel(agent) {
    return normalizeDetailText(
        agent.azure_openai_gpt_deployment
        || agent.model_label
        || agent.model
        || agent.model_id
        || agent.azure_openai_gpt_model
        || "Default"
    );
}

function formatAgentType(agent) {
    const rawType = normalizeDetailText(agent.agent_type || agent.type).toLowerCase();
    const typeLabels = {
        aifoundry: "Foundry (classic)",
        foundry_workflow: "Foundry Workflow",
        local: "Local (Semantic Kernel)",
        new_foundry: "New Foundry",
    };
    return typeLabels[rawType] || (rawType ? humanizeName(rawType) : "Local (Semantic Kernel)");
}

function getAgentScopeBadgeHtml(agent) {
    const scopeType = normalizeDetailText(agent.scope_type || agent.scopeType).toLowerCase();
    if (agent.is_group || scopeType === "group") {
        const groupLabel = normalizeDetailText(agent.scope_label || agent.group_name || agent.scope_name || "Group");
        return `<span class="badge bg-primary">${escapeHtml(groupLabel)}</span>`;
    }

    if (agent.is_global || scopeType === "global" || scopeType === "enterprise") {
        const defaultGlobalLabel = scopeType === "enterprise" ? "Enterprise" : "Global";
        const globalLabel = normalizeDetailText(agent.scope_label || agent.scope_name || defaultGlobalLabel);
        return `<span class="badge bg-info text-dark">${escapeHtml(globalLabel)}</span>`;
    }

    const personalLabel = normalizeDetailText(agent.scope_label || agent.scope_name || "Personal");
    return `<span class="badge bg-secondary">${escapeHtml(personalLabel)}</span>`;
}

function getAgentActionLabels(agent) {
    const actionLabels = normalizeDetailList(agent.action_labels);
    if (actionLabels.length || Array.isArray(agent.action_labels)) {
        return actionLabels;
    }

    return normalizeDetailList(agent.actions_to_load || agent.actions || agent.plugins);
}

function buildBadgeListHtml(values, fallbackText) {
    if (!values.length) {
        return `<span class="text-muted">${escapeHtml(fallbackText)}</span>`;
    }

    return values
        .map(value => `<span class="badge bg-light text-dark border me-1 mb-1">${escapeHtml(value)}</span>`)
        .join("");
}

function normalizeAgentIconPayload(iconPayload) {
    if (!iconPayload || typeof iconPayload !== "object" || Array.isArray(iconPayload)) {
        return null;
    }

    const kind = normalizeDetailText(iconPayload.kind).toLowerCase();
    const value = normalizeDetailText(iconPayload.value);
    if (kind === "bootstrap" && /^bi-[a-z0-9][a-z0-9-]{0,80}$/.test(value)) {
        return { kind, value };
    }
    if (kind === "image" && /^data:image\/(png|jpeg);base64,[A-Za-z0-9+/=]+$/.test(value) && value.length <= 350000) {
        return { kind, value };
    }
    return null;
}

function appendAgentIconContent(container, agent, className = "agent-view-icon") {
    if (!container) return;

    container.textContent = "";
    container.className = className;
    const icon = normalizeAgentIconPayload(agent?.icon);
    if (icon?.kind === "image") {
        const image = document.createElement("img");
        image.src = icon.value;
        image.alt = "";
        container.appendChild(image);
        return;
    }

    const iconElement = document.createElement("i");
    iconElement.className = `bi ${icon?.kind === "bootstrap" ? icon.value : "bi-robot"}`;
    iconElement.setAttribute("aria-hidden", "true");
    container.appendChild(iconElement);
}

function hydrateAgentViewIcons(container, agent) {
    container
        ?.querySelectorAll("[data-agent-view-icon]")
        .forEach(iconContainer => appendAgentIconContent(iconContainer, agent, "agent-view-icon"));
}

function buildAgentCapabilitiesHtml(agent) {
    const hasDetailedUsage = hasAgentValue(agent, "usage_count_all_time") || hasAgentValue(agent, "usage_count_30_days");
    const hasUsage = hasDetailedUsage || hasAgentValue(agent, "usage_count");
    const hasActions = Array.isArray(agent.action_labels)
        || Array.isArray(agent.actions_to_load)
        || Array.isArray(agent.actions)
        || Array.isArray(agent.plugins);
    const hasTags = Array.isArray(agent.tags);
    if (!hasUsage && !hasActions && !hasTags) {
        return "";
    }

    const actionLabels = getAgentActionLabels(agent);
    const tagLabels = normalizeDetailList(agent.tags);
    const usageAllTimeNumber = Number(agent.usage_count_all_time ?? agent.usage_count ?? 0);
    const usageRecentNumber = Number(agent.usage_count_30_days ?? agent.usage_count ?? 0);
    const usageLegacyNumber = Number(agent.usage_count || 0);
    const usageAllTimeText = Number.isFinite(usageAllTimeNumber) ? String(usageAllTimeNumber) : normalizeDetailText(agent.usage_count_all_time);
    const usageRecentText = Number.isFinite(usageRecentNumber) ? String(usageRecentNumber) : normalizeDetailText(agent.usage_count_30_days);
    const usageLegacyText = Number.isFinite(usageLegacyNumber) ? String(usageLegacyNumber) : normalizeDetailText(agent.usage_count);
    const actionsColumnClass = hasDetailedUsage ? "col-md-4" : "col-md-8";

    const usageHtml = hasDetailedUsage ? `
                    <div class="col-md-4">
                        <label class="text-muted small mb-1 d-block">Times Used All Time</label>
                        <span class="fw-medium">${escapeHtml(usageAllTimeText || "0")}</span>
                    </div>
                    <div class="col-md-4">
                        <label class="text-muted small mb-1 d-block">Times Used Last 30 Days</label>
                        <span class="fw-medium">${escapeHtml(usageRecentText || "0")}</span>
                    </div>` : hasUsage ? `
                    <div class="col-md-4">
                        <label class="text-muted small mb-1 d-block">Times Used</label>
                        <span class="fw-medium">${escapeHtml(usageLegacyText || "0")}</span>
                    </div>` : "";
    const actionsHtml = hasActions ? `
                    <div class="${actionsColumnClass}">
                        <label class="text-muted small mb-1 d-block">Actions</label>
                        <div>${buildBadgeListHtml(actionLabels, "No actions assigned")}</div>
                    </div>` : "";
    const tagsHtml = hasTags ? `
                    <div class="col-12">
                        <label class="text-muted small mb-1 d-block">Tags</label>
                        <div>${buildBadgeListHtml(tagLabels, "No tags assigned")}</div>
                    </div>` : "";

    return `
        <div class="card mb-3 border-0 shadow-sm">
            <div class="card-header text-white py-2" style="background: linear-gradient(135deg, #6f42c1 0%, #4c2c92 100%);">
                <i class="bi bi-lightning-charge me-2"></i><strong>Capabilities</strong>
            </div>
            <div class="card-body">
                <div class="row g-3">
${usageHtml}${actionsHtml}${tagsHtml}
                </div>
            </div>
        </div>`;
}

function buildAgentViewHtml(agent, options = {}) {
    const displayName = escapeHtml(agent.display_name || agent.displayName || agent.name || "");
    const name = escapeHtml(agent.name || "");
    const description = escapeHtml(agent.description || "No description available.");
    const model = escapeHtml(getAgentModelLabel(agent));
    const agentType = escapeHtml(formatAgentType(agent));
    const showInstructions = options.showInstructions !== false;
    const instructionsHtml = showInstructions ? buildAgentInstructionsHtml(agent) : "";
    const scopeBadge = getAgentScopeBadgeHtml(agent);

    return `
        <div class="card mb-3 border-0 shadow-sm">
            <div class="card-header text-white py-2" style="background: linear-gradient(135deg, #007bff 0%, #0056b3 100%);">
                <i class="bi bi-info-circle me-2"></i><strong>Basic Information</strong>
            </div>
            <div class="card-body">
                <div class="row g-3">
                    <div class="col-md-2">
                        <label class="text-muted small mb-1 d-block">Icon</label>
                        <div class="agent-view-icon" data-agent-view-icon aria-hidden="true"></div>
                    </div>
                    <div class="col-md-5">
                        <label class="text-muted small mb-1 d-block">Display Name</label>
                        <span class="fw-medium">${displayName}</span>
                    </div>
                    <div class="col-md-5">
                        <label class="text-muted small mb-1 d-block">Generated Name</label>
                        <span class="fw-medium font-monospace">${name}</span>
                    </div>
                    <div class="col-md-6">
                        <label class="text-muted small mb-1 d-block">Scope</label>
                        ${scopeBadge}
                    </div>
                    <div class="col-md-6">
                        <label class="text-muted small mb-1 d-block">Agent Type</label>
                        <span class="badge bg-info text-dark">${agentType}</span>
                    </div>
                    <div class="col-12">
                        <label class="text-muted small mb-1 d-block">Description</label>
                        <span class="fw-medium">${description}</span>
                    </div>
                </div>
            </div>
        </div>
        <div class="card mb-3 border-0 shadow-sm">
            <div class="card-header text-white py-2" style="background: linear-gradient(135deg, #ffc107 0%, #e0a800 100%);">
                <i class="bi bi-gear me-2"></i><strong>Model Configuration</strong>
            </div>
            <div class="card-body">
                <div class="row g-3">
                    <div class="col-md-6">
                        <label class="text-muted small mb-1 d-block">Model / Deployment</label>
                        <span class="fw-medium font-monospace">${model}</span>
                    </div>
                </div>
            </div>
        </div>
        ${buildAgentCapabilitiesHtml(agent)}
        ${instructionsHtml}`;
}

function buildAgentInstructionsHtml(agent) {
    const rawInstructions = String(agent.instructions || "No instructions defined.");
    const renderedInstructions = (typeof marked !== 'undefined' && typeof DOMPurify !== 'undefined')
        ? DOMPurify.sanitize(marked.parse(rawInstructions))
        : escapeHtml(rawInstructions);

    return `
        <div class="card mb-3 border-0 shadow-sm">
            <div class="card-header text-white py-2" style="background: linear-gradient(135deg, #28a745 0%, #1e7e34 100%);">
                <i class="bi bi-file-text me-2"></i><strong>Instructions</strong>
            </div>
            <div class="card-body">
                <div class="p-3 bg-light border rounded rendered-markdown" style="max-height: 300px; overflow-y: auto; font-size: 0.9rem;">
${renderedInstructions}
                </div>
            </div>
        </div>`;
}

function buildActionViewHtml(action) {
    const displayName = escapeHtml(action.display_name || action.displayName || action.name || "");
    const name = escapeHtml(action.name || "");
    const description = escapeHtml(action.description || "No description available.");
    const type = escapeHtml(action.type || "unknown");
    const typeIcon = getTypeIcon(action.type);
    const authType = escapeHtml(formatAuthType(action.auth?.type || action.auth_type || ""));
    const endpoint = escapeHtml(action.endpoint || action.base_url || "");
    const isGlobal = action.is_global;
    const scopeBadge = isGlobal
        ? '<span class="badge bg-info text-dark">Global</span>'
        : '<span class="badge bg-secondary">Personal</span>';

    let configHtml = "";
    if (endpoint) {
        configHtml = `
        <div class="card mb-3 border-0 shadow-sm">
            <div class="card-header text-white py-2" style="background: linear-gradient(135deg, #28a745 0%, #1e7e34 100%);">
                <i class="bi bi-gear me-2"></i><strong>Configuration</strong>
            </div>
            <div class="card-body">
                <div class="row g-3">
                    <div class="col-12">
                        <label class="text-muted small mb-1 d-block">Endpoint</label>
                        <span class="fw-medium font-monospace text-break">${endpoint}</span>
                    </div>
                    <div class="col-md-6">
                        <label class="text-muted small mb-1 d-block">Authentication</label>
                        <span class="fw-medium">${authType || "None"}</span>
                    </div>
                </div>
            </div>
        </div>`;
    }

    return `
        <div class="card mb-3 border-0 shadow-sm">
            <div class="card-header text-white py-2" style="background: linear-gradient(135deg, #007bff 0%, #0056b3 100%);">
                <i class="bi bi-info-circle me-2"></i><strong>Basic Information</strong>
            </div>
            <div class="card-body">
                <div class="row g-3">
                    <div class="col-md-6">
                        <label class="text-muted small mb-1 d-block">Display Name</label>
                        <span class="fw-medium">${displayName}</span>
                    </div>
                    <div class="col-md-6">
                        <label class="text-muted small mb-1 d-block">Generated Name</label>
                        <span class="fw-medium font-monospace">${name}</span>
                    </div>
                    <div class="col-md-6">
                        <label class="text-muted small mb-1 d-block">Type</label>
                        <span class="fw-medium"><i class="bi ${typeIcon} me-1"></i>${humanizeName(type)}</span>
                    </div>
                    <div class="col-md-6">
                        <label class="text-muted small mb-1 d-block">Scope</label>
                        ${scopeBadge}
                    </div>
                    <div class="col-12">
                        <label class="text-muted small mb-1 d-block">Description</label>
                        <span class="fw-medium">${description}</span>
                    </div>
                </div>
            </div>
        </div>
        ${configHtml}`;
}

function buildPromptViewHtml(prompt) {
    const promptName = escapeHtml(prompt.name || "Untitled Prompt");
    const promptContent = escapeHtml(prompt.content || "No prompt content available.");

    return `
        <div class="card mb-3 border-0 shadow-sm">
            <div class="card-header text-white py-2" style="background: linear-gradient(135deg, #007bff 0%, #0056b3 100%);">
                <i class="bi bi-file-earmark-text me-2"></i><strong>Prompt</strong>
            </div>
            <div class="card-body">
                <label class="text-muted small mb-1 d-block">Prompt Name</label>
                <span class="fw-medium">${promptName}</span>
            </div>
        </div>
        <div class="card border-0 shadow-sm">
            <div class="card-header text-white py-2" style="background: linear-gradient(135deg, #28a745 0%, #1e7e34 100%);">
                <i class="bi bi-card-text me-2"></i><strong>Prompt Content</strong>
            </div>
            <div class="card-body">
                <pre class="mb-0 p-3 bg-body-tertiary border rounded" style="white-space: pre-wrap; word-break: break-word; max-height: 360px; overflow-y: auto; font-size: 0.9rem;">${promptContent}</pre>
            </div>
        </div>`;
}

function formatAuthType(type) {
    if (!type) return "";
    const map = {
        "key": "API Key",
        "identity": "Managed Identity",
        "user": "User (Delegated)",
        "servicePrincipal": "Service Principal",
        "connection_string": "Connection String",
        "basic": "Basic Auth",
        "username_password": "Username / Password",
        "NoAuth": "No Authentication"
    };
    return map[type] || type;
}

// ============================================================================
// GRID CARD RENDERERS
// ============================================================================

/**
 * Create a grid card element for an agent.
 * @param {object} agent - Agent data object
 * @param {object} options - { onChat, onView, onEdit, onDelete, canManage, isGroup }
 * @returns {HTMLElement}
 */
export function createAgentCard(agent, options = {}) {
    const { onChat, onView, onEdit, onDelete, canManage = false } = options;
    const col = document.createElement("div");
    col.className = "col-sm-6 col-md-4 col-lg-3";

    const displayName = humanizeName(agent.display_name || agent.displayName || agent.name || "");
    const description = agent.description || "No description available.";
    const isGlobal = agent.is_global;

    let badgeHtml = "";
    if (isGlobal) {
        badgeHtml = '<span class="badge bg-info text-dark ms-1" style="font-size: 0.65rem;">Global</span>';
    }

    let buttonsHtml = `
        <button class="btn btn-sm btn-primary item-card-chat-btn me-1" title="Chat with this agent">
            <i class="bi bi-chat-dots-fill me-1"></i>Chat
        </button>
        <button class="btn btn-sm btn-outline-info item-card-view-btn me-1" title="View details">
            <i class="bi bi-eye"></i>
        </button>`;

    if (canManage && !isGlobal) {
        buttonsHtml += `
        <button class="btn btn-sm btn-outline-secondary item-card-edit-btn me-1" title="Edit">
            <i class="bi bi-pencil"></i>
        </button>
        <button class="btn btn-sm btn-outline-danger item-card-delete-btn" title="Delete">
            <i class="bi bi-trash"></i>
        </button>`;
    }

    col.innerHTML = `
        <div class="card item-card h-100">
            <div class="card-body d-flex flex-column">
                <div class="item-card-icon mb-2" data-agent-card-icon></div>
                <h6 class="card-title mb-1">${escapeHtml(displayName)}${badgeHtml}</h6>
                <p class="card-text small text-muted flex-grow-1">${escapeHtml(truncateDescription(description, 120))}</p>
                <div class="item-card-buttons mt-2 d-flex flex-wrap gap-1">
                    ${buttonsHtml}
                </div>
            </div>
        </div>`;

    appendAgentIconContent(col.querySelector("[data-agent-card-icon]"), agent, "item-card-icon mb-2");

    // Bind button events
    const chatBtn = col.querySelector(".item-card-chat-btn");
    const viewBtn = col.querySelector(".item-card-view-btn");
    const editBtn = col.querySelector(".item-card-edit-btn");
    const deleteBtn = col.querySelector(".item-card-delete-btn");

    if (chatBtn && onChat) chatBtn.addEventListener("click", (e) => { e.stopPropagation(); onChat(agent); });
    if (viewBtn && onView) viewBtn.addEventListener("click", (e) => { e.stopPropagation(); onView(agent); });
    if (editBtn && onEdit) editBtn.addEventListener("click", (e) => { e.stopPropagation(); onEdit(agent); });
    if (deleteBtn && onDelete) deleteBtn.addEventListener("click", (e) => { e.stopPropagation(); onDelete(agent); });

    // Clicking anywhere on the card opens the detail view
    const cardEl = col.querySelector(".item-card");
    if (cardEl && onView) {
        cardEl.style.cursor = "pointer";
        cardEl.addEventListener("click", () => onView(agent));
    }

    return col;
}

/**
 * Create a grid card element for an action/plugin.
 * @param {object} plugin - Action/plugin data object
 * @param {object} options - { onView, onEdit, onDelete, canManage, isAdmin }
 * @returns {HTMLElement}
 */
export function createActionCard(plugin, options = {}) {
    const { onView, onEdit, onDelete, canManage = true, isAdmin = false } = options;
    const col = document.createElement("div");
    col.className = "col-sm-6 col-md-4 col-lg-3";

    const displayName = humanizeName(plugin.display_name || plugin.displayName || plugin.name || "");
    const description = plugin.description || "No description available.";
    const type = plugin.type || "";
    const typeIcon = getTypeIcon(type);
    const isGlobal = plugin.is_global;

    let badgeHtml = "";
    if (isGlobal) {
        badgeHtml = '<span class="badge bg-info text-dark ms-1" style="font-size: 0.65rem;">Global</span>';
    }

    const typeBadge = type
        ? `<span class="badge bg-light text-dark border me-1" style="font-size: 0.65rem;"><i class="bi ${typeIcon} me-1"></i>${escapeHtml(humanizeName(type))}</span>`
        : "";

    let buttonsHtml = `
        <button class="btn btn-sm btn-outline-info item-card-view-btn me-1" title="View details">
            <i class="bi bi-eye"></i>
        </button>`;

    if ((isAdmin || (canManage && !isGlobal))) {
        buttonsHtml += `
        <button class="btn btn-sm btn-outline-secondary item-card-edit-btn me-1" title="Edit">
            <i class="bi bi-pencil"></i>
        </button>
        <button class="btn btn-sm btn-outline-danger item-card-delete-btn" title="Delete">
            <i class="bi bi-trash"></i>
        </button>`;
    }

    col.innerHTML = `
        <div class="card item-card h-100">
            <div class="card-body d-flex flex-column">
                <div class="item-card-icon mb-2">
                    <i class="bi ${typeIcon}" style="font-size: 1.75rem;"></i>
                </div>
                <h6 class="card-title mb-1">${escapeHtml(displayName)}${badgeHtml}</h6>
                <div class="mb-2">${typeBadge}</div>
                <p class="card-text small text-muted flex-grow-1">${escapeHtml(truncateDescription(description, 120))}</p>
                <div class="item-card-buttons mt-2 d-flex flex-wrap gap-1">
                    ${buttonsHtml}
                </div>
            </div>
        </div>`;

    // Bind button events
    const viewBtn = col.querySelector(".item-card-view-btn");
    const editBtn = col.querySelector(".item-card-edit-btn");
    const deleteBtn = col.querySelector(".item-card-delete-btn");

    const retirementNotice = createMcpRetirementNotice(plugin);
    if (retirementNotice) {
        const badge = document.createElement('span');
        badge.className = 'badge bg-warning text-dark ms-1';
        badge.textContent = 'Unsupported';
        col.querySelector('.card-title').appendChild(badge);
        col.querySelector('.item-card-buttons').before(retirementNotice);
        if (editBtn) {
            editBtn.title = 'Reconfigure action';
        }
    }

    if (viewBtn && onView) viewBtn.addEventListener("click", (e) => { e.stopPropagation(); onView(plugin); });
    if (editBtn && onEdit) editBtn.addEventListener("click", (e) => { e.stopPropagation(); onEdit(plugin); });
    if (deleteBtn && onDelete) deleteBtn.addEventListener("click", (e) => { e.stopPropagation(); onDelete(plugin); });

    // Clicking anywhere on the card opens the detail view
    const cardEl = col.querySelector(".item-card");
    if (cardEl && onView) {
        cardEl.style.cursor = "pointer";
        cardEl.addEventListener("click", () => onView(plugin));
    }

    return col;
}
