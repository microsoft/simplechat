// static/js/workspace/workspace-documents.js

import { escapeHtml, getDocumentSyncBadgeHtml, getDocumentSyncDetailsHtml, setDocumentSyncStatusElement } from "./workspace-utils.js";
import { renderTagBadges, loadWorkspaceTags, currentView } from "./workspace-tags.js";
import { getSelectedTagsArray, setSelectedTags, updateDocumentTagsDisplay, loadWorkspaceTags as loadTagManagementTags } from './workspace-tag-management.js';

// ------------- State Variables -------------
let docsCurrentPage = 1;
let docsPageSize = 10;
let docsSearchTerm = '';
let docsClassificationFilter = '';
let docsAuthorFilter = ''; // Added for Author filter
let docsKeywordsFilter = ''; // Added for Keywords filter
let docsAbstractFilter = ''; // Added for Abstract filter
let docsTagsFilter = ''; // Added for Tags filter
let docsSortBy = '_ts';    // Current sort field
let docsSortOrder = 'desc'; // Current sort order
const activePolls = new Set();
let personalWorkspaceFileDownloadsEnabled = false;

// ------------- DOM Elements (Documents Tab) -------------
const documentsTableBody = document.querySelector("#documents-table tbody");
const documentsCardView = document.getElementById("documents-card-view");
const docsPaginationContainer = document.getElementById("docs-pagination-container");
const docsPageSizeSelect = document.getElementById("docs-page-size-select");
const fileInput = document.getElementById("workspace-file-input");
const uploadStatusSpan = document.getElementById("upload-status");
const docMetadataModalEl = document.getElementById("docMetadataModal") ? new bootstrap.Modal(document.getElementById("docMetadataModal")) : null;
const docMetadataForm = document.getElementById("doc-metadata-form");
const docsSharedOnlyFilter = document.getElementById("docs-shared-only-filter");
const deleteSelectedBtn = document.getElementById("delete-selected-btn");
const downloadSelectedBtn = document.getElementById("download-selected-btn");
const chatSelectedBtn = document.getElementById("chat-selected-btn");
const extractSelectedMetadataBtn = document.getElementById("extract-selected-metadata-btn");
const clearSelectionBtn = document.getElementById("clear-selection-btn");
const documentDeleteModalElement = document.getElementById("documentDeleteModal");
const documentDeleteModal = documentDeleteModalElement ? new bootstrap.Modal(documentDeleteModalElement) : null;
const documentDeleteModalTitle = document.getElementById("documentDeleteModalLabel");
const documentDeleteModalBody = document.getElementById("documentDeleteModalBody");
const documentDeleteCurrentBtn = document.getElementById("documentDeleteCurrentBtn");
const documentDeleteAllBtn = document.getElementById("documentDeleteAllBtn");

// Selection mode variables
let selectionModeActive = false;
let selectedDocuments = new Set();
let lastCardSelectionAnchorId = null;

function getDocumentConversationUrl(doc) {
    if (doc && doc.conversation_url) {
        return doc.conversation_url;
    }
    if (doc && doc.conversation_id) {
        return `/chats?conversation_id=${encodeURIComponent(doc.conversation_id)}`;
    }
    return "";
}

function isWorkspaceMetadataExtractionEnabled() {
    return window.enable_extract_meta_data === true || window.enable_extract_meta_data === "true";
}

function setDocumentConversationStatusElement(element, doc) {
    if (!element) {
        return;
    }

    const isChatUpload = Boolean(doc && doc.created_from_chat_upload && doc.conversation_id);
    element.classList.toggle("d-none", !isChatUpload);
    element.replaceChildren();

    if (!isChatUpload) {
        return;
    }

    const wrapper = document.createElement("div");
    wrapper.className = "d-flex align-items-center gap-2 flex-wrap";

    const label = document.createElement("strong");
    label.textContent = "Conversation:";
    wrapper.appendChild(label);

    const link = document.createElement("a");
    link.href = getDocumentConversationUrl(doc);
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = doc.conversation_title_at_upload || doc.conversation_id || "Open conversation";
    wrapper.appendChild(link);

    const badge = document.createElement("span");
    badge.className = "badge bg-info text-dark";
    badge.textContent = "chat upload";
    wrapper.appendChild(badge);

    element.appendChild(wrapper);
}

function getDocumentSelectionTables() {
    return [
        document.getElementById("documents-table"),
        document.getElementById("folder-docs-table"),
    ].filter(Boolean);
}

function getVisibleDocumentCheckboxes() {
    return Array.from(document.querySelectorAll("#documents-table .document-checkbox, #folder-docs-table .document-checkbox, #documents-card-view .document-checkbox, #folder-documents-card-view .document-checkbox"))
        .filter(checkbox => checkbox.offsetParent !== null);
}

function getDocumentSelectAllCheckboxes() {
    return Array.from(document.querySelectorAll("#documents-table .document-select-all-checkbox, #folder-docs-table .document-select-all-checkbox"));
}

function syncDocumentCheckboxesWithSelection() {
    const visibleCheckboxes = getVisibleDocumentCheckboxes();
    const expandContainers = document.querySelectorAll('#documents-table .expand-collapse-container, #folder-docs-table .expand-collapse-container');
    const selectedVisibleCount = visibleCheckboxes.reduce((count, checkbox) => {
        const documentId = checkbox.getAttribute("data-document-id");
        const isSelected = selectedDocuments.has(documentId);
        checkbox.checked = isSelected;
        return count + (isSelected ? 1 : 0);
    }, 0);

    getDocumentSelectionTables().forEach((table) => {
        table.classList.toggle("selection-mode", selectionModeActive);
    });

    expandContainers.forEach((container) => {
        container.classList.toggle('d-none', selectionModeActive);
        container.classList.toggle('d-inline-block', !selectionModeActive);
    });

    getDocumentSelectAllCheckboxes().forEach((checkbox) => {
        const hasVisibleDocuments = visibleCheckboxes.length > 0;
        checkbox.checked = hasVisibleDocuments && selectedVisibleCount === visibleCheckboxes.length;
        checkbox.indeterminate = selectedVisibleCount > 0 && selectedVisibleCount < visibleCheckboxes.length;
        checkbox.disabled = !selectionModeActive || !hasVisibleDocuments;
    });
}

window.syncDocumentSelectionUI = function() {
    syncDocumentSelectionModeUI();
};

window.isDocumentSelectionModeActive = function() {
    return selectionModeActive;
};

window.toggleSelectAllDocuments = function(isSelected) {
    if (isSelected && !selectionModeActive) {
        selectionModeActive = true;
        syncDocumentSelectionModeUI();
    }

    getVisibleDocumentCheckboxes().forEach((checkbox) => {
        const documentId = checkbox.getAttribute("data-document-id");
        checkbox.checked = isSelected;
        if (isSelected) {
            selectedDocuments.add(documentId);
        } else {
            selectedDocuments.delete(documentId);
        }
    });

    window.syncDocumentSelectionUI();
};

function getVisibleDocumentCards() {
    return Array.from(document.querySelectorAll('#documents-card-view .document-item-card, #folder-documents-card-view .document-item-card'))
        .filter(card => card.offsetParent !== null);
}

function isDocumentCardActionTarget(target) {
    return Boolean(target.closest('a, button, input, label, select, textarea, .dropdown-menu, .tag-badge'));
}

function openDocumentCardDropdown(card) {
    const dropdownToggle = card.querySelector('.action-dropdown [data-bs-toggle="dropdown"]');
    if (!dropdownToggle || !window.bootstrap?.Dropdown) {
        return;
    }

    window.bootstrap.Dropdown.getOrCreateInstance(dropdownToggle).show();
}

function setDocumentSelectionModeActive(isActive) {
    if (selectionModeActive === isActive) {
        return;
    }

    selectionModeActive = isActive;
    if (!selectionModeActive) {
        selectedDocuments.clear();
        lastCardSelectionAnchorId = null;
    }
    syncDocumentSelectionModeUI();
}

function selectDocumentCardRange(documentId) {
    const documentIds = getVisibleDocumentCards()
        .map(card => card.getAttribute('data-document-id'))
        .filter(Boolean);
    const currentIndex = documentIds.indexOf(documentId);
    const anchorIndex = documentIds.indexOf(lastCardSelectionAnchorId);

    if (currentIndex === -1) {
        return;
    }

    if (anchorIndex === -1) {
        selectedDocuments.add(documentId);
        lastCardSelectionAnchorId = documentId;
        return;
    }

    const startIndex = Math.min(anchorIndex, currentIndex);
    const endIndex = Math.max(anchorIndex, currentIndex);
    documentIds.slice(startIndex, endIndex + 1).forEach(id => selectedDocuments.add(id));
}

function handleDocumentCardClick(event) {
    const card = event.target.closest('.document-item-card');
    if (!card || isDocumentCardActionTarget(event.target)) {
        return;
    }

    const documentId = card.getAttribute('data-document-id');
    if (!documentId) {
        return;
    }

    if (event.shiftKey || event.ctrlKey || event.metaKey || selectionModeActive) {
        event.preventDefault();
        if (!selectionModeActive) {
            setDocumentSelectionModeActive(true);
        }

        if (event.shiftKey) {
            selectDocumentCardRange(documentId);
        } else {
            if (selectedDocuments.has(documentId)) {
                selectedDocuments.delete(documentId);
            } else {
                selectedDocuments.add(documentId);
            }
            lastCardSelectionAnchorId = documentId;
        }

        syncDocumentSelectionModeUI();
        return;
    }

    openDocumentCardDropdown(card);
}

// --- Filter elements ---
const docsSearchInput = document.getElementById('docs-search-input');
// Conditionally get elements based on flags passed from template
const docsClassificationFilterSelect = (window.enable_document_classification === true || window.enable_document_classification === "true")
    ? document.getElementById('docs-classification-filter')
    : null;
const docsAuthorFilterInput = document.getElementById('docs-author-filter');
const docsKeywordsFilterInput = document.getElementById('docs-keywords-filter');
const docsAbstractFilterInput = document.getElementById('docs-abstract-filter');
const docsTagsFilterSelect = document.getElementById('docs-tags-filter');
// Buttons (get them regardless, they might be rendered in different places)
const docsApplyFiltersBtn = document.getElementById('docs-apply-filters-btn');
const docsClearFiltersBtn = document.getElementById('docs-clear-filters-btn');

// Expose state variables globally for workspace-tags.js
window.docsCurrentPage = docsCurrentPage;
window.docsTagsFilter = docsTagsFilter;
window.selectedDocuments = selectedDocuments;
window.fetchUserDocuments = fetchUserDocuments;
window.lastFetchedDocs = window.lastFetchedDocs || [];
window.lastFetchedDocsError = null;
window.hasFetchedUserDocuments = window.hasFetchedUserDocuments || false;

// ------------- Helper Functions -------------
function isColorLight(hexColor) {
    if (!hexColor) return true; // Default to light if no color
    const cleanHex = hexColor.startsWith('#') ? hexColor.substring(1) : hexColor;
    if (cleanHex.length < 3) return true;

    let r, g, b;
    try {
        if (cleanHex.length === 3) {
            r = parseInt(cleanHex[0] + cleanHex[0], 16);
            g = parseInt(cleanHex[1] + cleanHex[1], 16);
            b = parseInt(cleanHex[2] + cleanHex[2], 16);
        } else if (cleanHex.length >= 6) {
            r = parseInt(cleanHex.substring(0, 2), 16);
            g = parseInt(cleanHex.substring(2, 4), 16);
            b = parseInt(cleanHex.substring(4, 6), 16);
        } else {
            return true; // Invalid hex length
        }
    } catch (e) {
        console.warn("Could not parse hex color:", hexColor, e);
        return true; // Default to light on parsing error
    }

    if (isNaN(r) || isNaN(g) || isNaN(b)) return true; // Parsing failed

    const luminance = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
    return luminance > 0.5;
}

function truncateDocumentText(text, maxLength = 150) {
    if (!text) {
        return "";
    }

    return text.length > maxLength ? `${text.slice(0, maxLength).trimEnd()}…` : text;
}

function getDocumentProcessingState(doc) {
    const pctString = String(doc?.percentage_complete ?? "");
    const pct = /^\d+(\.\d+)?$/.test(pctString) ? parseFloat(pctString) : 0;
    const docStatus = doc?.status || "";
    const hasError = window.DocumentStatus.isStopped(docStatus);
    const isComplete = pct >= 100 || window.DocumentStatus.isComplete(docStatus) || hasError;

    return { pct, docStatus, hasError, isComplete };
}

function getPersonalDocumentAccess(doc) {
    const currentUserId = window.current_user_id;
    const isOwner = doc.user_id === currentUserId;
    let sharedUserEntry = null;

    if (!isOwner) {
        sharedUserEntry = (doc.shared_user_ids || []).find(
            entry => entry.startsWith(`${currentUserId},`)
        ) || null;
    }

    return {
        isOwner,
        sharedUserEntry,
        requiresApproval: Boolean(!isOwner && sharedUserEntry && sharedUserEntry.endsWith(",not_approved")),
        hasApprovedAccess: isOwner || (!sharedUserEntry || sharedUserEntry.endsWith(",approved"))
    };
}

function getDocumentCardIcon(fileName = "") {
    const extension = (fileName.split('.').pop() || '').toLowerCase();
    const iconMap = {
        pdf: 'bi-filetype-pdf',
        doc: 'bi-file-earmark-word',
        docx: 'bi-file-earmark-word',
        ppt: 'bi-file-earmark-slides',
        pptx: 'bi-file-earmark-slides',
        xls: 'bi-file-earmark-spreadsheet',
        xlsx: 'bi-file-earmark-spreadsheet',
        xlsm: 'bi-file-earmark-spreadsheet',
        csv: 'bi-filetype-csv',
        png: 'bi-file-earmark-image',
        jpg: 'bi-file-earmark-image',
        jpeg: 'bi-file-earmark-image',
        gif: 'bi-file-earmark-image',
        txt: 'bi-file-earmark-text',
        md: 'bi-file-earmark-richtext',
        html: 'bi-filetype-html',
        json: 'bi-filetype-json',
        geojson: 'bi-geo-alt',
        kml: 'bi-geo-alt',
        kmz: 'bi-geo-alt',
        gpx: 'bi-geo-alt',
        gpkg: 'bi-geo-alt',
        zip: 'bi-geo-alt',
        xml: 'bi-filetype-xml'
    };

    return iconMap[extension] || 'bi-file-earmark-text';
}

function getDocumentClassificationBadge(doc) {
    if (!(window.enable_document_classification === true || window.enable_document_classification === "true")) {
        return '';
    }

    const currentLabel = doc.document_classification || null;
    const categories = window.classification_categories || [];
    const category = categories.find(cat => cat.label === currentLabel);

    if (category) {
        const bgColor = category.color || '#6c757d';
        const textColorClass = isColorLight(bgColor) ? 'text-dark' : '';
        return `<span class="classification-badge ${textColorClass}" style="background-color: ${escapeHtml(bgColor)};">${escapeHtml(category.label)}</span>`;
    }

    if (currentLabel) {
        return `<span class="badge bg-warning text-dark">${escapeHtml(currentLabel)}</span>`;
    }

    return '<span class="badge bg-secondary">None</span>';
}

const EXTRACTION_MODE_CHANGE_IMAGE_EXTENSIONS = ['.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif', '.heif', '.heic'];

function isPdfDocument(doc) {
    return String(doc?.file_name || '').toLowerCase().endsWith('.pdf');
}

function isImageDocument(doc) {
    const fileName = String(doc?.file_name || '').toLowerCase();
    return EXTRACTION_MODE_CHANGE_IMAGE_EXTENSIONS.some((extension) => fileName.endsWith(extension));
}

function supportsExtractionModeChange(doc) {
    return isPdfDocument(doc) || isImageDocument(doc);
}

const DOCUMENT_EXTRACTION_STANDARD_TOOLTIP = 'Standard extraction uses Document Intelligence Read for faster, lower-cost text extraction. Best for plain text PDFs and images.';
const DOCUMENT_EXTRACTION_ENHANCED_CONTENT_UNDERSTANDING_TOOLTIP = 'Enhanced extraction uses Azure AI Content Understanding to preserve tables, page structure, and checkbox states, and to describe figures, charts, and images. Adds latency and higher cost.';
const DOCUMENT_EXTRACTION_ENHANCED_DOCUMENT_INTELLIGENCE_TOOLTIP = 'Enhanced extraction uses Document Intelligence Layout to preserve tables, page structure, forms, and checkbox states. Adds latency and higher cost.';

function getDocumentExtractionEngine(doc) {
    return String(doc?.extraction_engine || '').trim().toLowerCase();
}

function getDocumentExtractionEngineReason(doc) {
    return String(doc?.extraction_engine_reason || '').trim();
}

function getDocumentEnhancedTooltipForEngine(engine) {
    return engine === 'content_understanding'
        ? DOCUMENT_EXTRACTION_ENHANCED_CONTENT_UNDERSTANDING_TOOLTIP
        : DOCUMENT_EXTRACTION_ENHANCED_DOCUMENT_INTELLIGENCE_TOOLTIP;
}

const DOCUMENT_CITATION_STANDARD_TOOLTIP = 'Standard citations reference indexed text chunks.';
const DOCUMENT_CITATION_ENHANCED_TOOLTIP = 'Enhanced citations preserve source-file context for richer citation previews and supported file workflows.';

function getDocumentExtractionModeLabelFromMode(mode) {
    return mode === 'layout' ? 'Enhanced' : 'Standard';
}

function getDocumentExtractionModeTooltipFromMode(mode, engine) {
    return mode === 'layout'
        ? getDocumentEnhancedTooltipForEngine(engine)
        : DOCUMENT_EXTRACTION_STANDARD_TOOLTIP;
}

function getDocumentExtractionModeIcon(mode) {
    return mode === 'layout' ? 'bi-layout-text-window-reverse' : 'bi-file-earmark-text';
}

function getDocumentTargetExtractionMode(doc) {
    const currentMode = String(doc?.document_intelligence_extraction_mode || '').trim().toLowerCase();
    return currentMode === 'layout' ? 'read' : 'layout';
}

function getDocumentExtractionChangeTooltip(targetMode, engine) {
    return targetMode === 'layout'
        ? `Extract again with Enhanced extraction. ${getDocumentEnhancedTooltipForEngine(engine)}`
        : `Extract again with Standard extraction. ${DOCUMENT_EXTRACTION_STANDARD_TOOLTIP}`;
}

function getDocumentExtractionModeLabel(doc) {
    const mode = String(doc?.document_intelligence_extraction_mode || '').trim().toLowerCase();
    return getDocumentExtractionModeLabelFromMode(mode);
}

function getDocumentExtractionModeTooltip(doc) {
    const mode = String(doc?.document_intelligence_extraction_mode || '').trim().toLowerCase();
    const tooltip = getDocumentExtractionModeTooltipFromMode(mode, getDocumentExtractionEngine(doc));
    const reason = getDocumentExtractionEngineReason(doc);
    return reason ? `${tooltip} ${reason}.` : tooltip;
}

function getDocumentCitationTooltip(doc) {
    return doc?.enhanced_citations ? DOCUMENT_CITATION_ENHANCED_TOOLTIP : DOCUMENT_CITATION_STANDARD_TOOLTIP;
}

function getDocumentExtractionModeBadge(doc) {
    if (!supportsExtractionModeChange(doc)) {
        return '';
    }

    const label = getDocumentExtractionModeLabel(doc);
    const badgeClass = label === 'Enhanced' ? 'bg-primary' : 'bg-secondary';
    const tooltip = getDocumentExtractionModeTooltip(doc);
    return `<span class="badge ${badgeClass}" title="${escapeHtml(tooltip)}"><i class="bi bi-file-earmark-text me-1"></i>${label}</span>`;
}

function getDocumentReprocessDropdownItems(doc) {
    if (!supportsExtractionModeChange(doc)) {
        return window.DocumentCoordinateSystem?.menuItemHtml(doc, 'personal', '') || '';
    }

    const docId = escapeHtml(String(doc.id || ''));
    const targetMode = getDocumentTargetExtractionMode(doc);
    const targetLabel = getDocumentExtractionModeLabelFromMode(targetMode);
    const targetIcon = getDocumentExtractionModeIcon(targetMode);
    const targetTooltip = getDocumentExtractionChangeTooltip(targetMode, getDocumentExtractionEngine(doc));

    return `
        <li><hr class="dropdown-divider"></li>
        <li><h6 class="dropdown-header">Change Extraction</h6></li>
        <li><a class="dropdown-item" href="#" title="${escapeHtml(targetTooltip)}" onclick="window.reprocessDocumentExtraction('${docId}', '${targetMode}', event); return false;">
            <i class="bi ${targetIcon} me-2"></i>Change to ${targetLabel}
        </a></li>`;
}

    window.isWorkspacePdfDocument = isPdfDocument;
    window.getWorkspaceDocumentExtractionModeLabel = getDocumentExtractionModeLabel;
    window.getWorkspaceDocumentExtractionModeBadge = getDocumentExtractionModeBadge;
    window.getWorkspaceDocumentReprocessDropdownItems = getDocumentReprocessDropdownItems;

function getDocumentMetaPills(doc) {
    const pills = [];
    const authors = Array.isArray(doc.authors)
        ? doc.authors.filter(Boolean)
        : (doc.authors ? [doc.authors] : []);

    if (doc.version) {
        pills.push(`<span class="document-meta-pill"><i class="bi bi-layers"></i>v${escapeHtml(String(doc.version))}</span>`);
    }
    if (doc.number_of_pages) {
        pills.push(`<span class="document-meta-pill"><i class="bi bi-file-earmark-text"></i>${escapeHtml(String(doc.number_of_pages))} pages</span>`);
    }
    if (supportsExtractionModeChange(doc)) {
        pills.push(`<span class="document-meta-pill"><i class="bi bi-file-earmark-richtext"></i>${getDocumentExtractionModeLabel(doc)}</span>`);
    }
    if (authors.length) {
        const authorLabel = authors.length > 2
            ? `${authors.slice(0, 2).join(', ')} +${authors.length - 2}`
            : authors.join(', ');
        pills.push(`<span class="document-meta-pill"><i class="bi bi-people"></i>${escapeHtml(authorLabel)}</span>`);
    }
    if (doc.publication_date) {
        pills.push(`<span class="document-meta-pill"><i class="bi bi-calendar-event"></i>${escapeHtml(String(doc.publication_date))}</span>`);
    }

    return pills.join('');
}

function getDocumentSummaryText(doc) {
    const abstractText = truncateDocumentText((doc.abstract || '').trim(), 165);
    if (abstractText) {
        return abstractText;
    }

    const keywords = Array.isArray(doc.keywords)
        ? doc.keywords.filter(Boolean).join(', ')
        : (doc.keywords || '');

    if (keywords) {
        return `Keywords: ${truncateDocumentText(keywords, 165)}`;
    }

    return 'Use chat, metadata tools, and sharing actions directly from this document card.';
}

function renderDocumentsEmptyState(filtersActive) {
    const message = filtersActive
        ? 'No documents found matching the current filters.'
        : 'No documents found. Upload a document to get started.';
    const resetHtml = filtersActive
        ? '<br /><button class="btn btn-link btn-sm p-0 docs-reset-filter-msg-btn" type="button">Clear filters</button> to see all documents.'
        : '';

    documentsTableBody.innerHTML = `
        <tr>
            <td colspan="4" class="text-center p-4 text-muted">${message}${resetHtml}</td>
        </tr>`;

    if (documentsCardView) {
        documentsCardView.innerHTML = `
            <div class="col-12 text-center text-muted py-5">
                <i class="bi bi-folder2-open display-6 mb-2 d-block"></i>
                <p class="mb-2">${message}</p>
                ${filtersActive ? '<button class="btn btn-link btn-sm p-0 docs-reset-filter-msg-btn" type="button">Clear filters</button>' : ''}
            </div>`;
    }

    document.querySelectorAll('.docs-reset-filter-msg-btn').forEach(button => {
        if (button.dataset.bound === 'true') {
            return;
        }

        button.dataset.bound = 'true';
        button.addEventListener('click', () => {
            docsClearFiltersBtn?.click();
        });
    });
}

function renderDocumentsErrorState(message) {
    documentsTableBody.innerHTML = `<tr><td colspan="4" class="text-center text-danger p-4">${message}</td></tr>`;

    if (documentsCardView) {
        documentsCardView.innerHTML = `
            <div class="col-12 text-center text-danger py-5">
                <i class="bi bi-exclamation-triangle display-6 mb-2 d-block"></i>
                <p class="mb-0">${message}</p>
            </div>`;
    }
}

function createDocumentCard(doc) {
    if (window.ContentScreening?.isHeld(doc)) {
        return window.ContentScreening.createHeldDocument(doc, { scopeType: "personal", scopeId: "" }, "card");
    }
    const docId = doc.id;
    const { pct, docStatus, hasError, isComplete } = getDocumentProcessingState(doc);
    const access = getPersonalDocumentAccess(doc);
    const displayTitle = doc.title && doc.title !== doc.file_name ? doc.title : (doc.file_name || 'Untitled');
    const subtitle = doc.title && doc.title !== doc.file_name ? (doc.file_name || '') : '';
    const selected = selectedDocuments.has(docId);
    const checkboxClass = selectionModeActive ? '' : ' d-none';

    let statusBadge = '<span class="badge bg-success">Ready</span>';
    if (access.requiresApproval) {
        statusBadge = '<span class="badge bg-warning text-dark">Pending Approval</span>';
    } else if (hasError) {
        statusBadge = window.DocumentCoordinateSystem?.badgeHtml(doc) || '<span class="badge bg-danger">Error</span>';
    } else if (!isComplete) {
        statusBadge = `<span class="badge bg-info text-dark">Processing ${pct.toFixed(0)}%</span>`;
    }

    let primaryButtonsHtml = '';
    if (access.requiresApproval) {
        primaryButtonsHtml += `
            <button class="btn btn-sm btn-success me-1" onclick="window.approveSharedDocument('${docId}', this, '${escapeHtml(doc.owner_id || doc.user_id)}')">
                <i class="bi bi-check-circle me-1"></i>Approve
            </button>`;
    } else if (isComplete && !hasError && access.hasApprovedAccess) {
        primaryButtonsHtml += window.WorkspaceArtifacts?.viewButtonHtml(doc, "personal") || '';
        primaryButtonsHtml += `
            <button class="btn btn-sm btn-primary me-1" onclick="window.redirectToChat('${docId}')">
                <i class="bi bi-chat-dots me-1"></i>Chat
            </button>
            <button class="btn btn-sm btn-outline-secondary me-1" onclick="window.onEditDocument('${docId}')">
                <i class="bi bi-pencil me-1"></i>Edit
            </button>`;
    }

    let dropdownItems = '';
    if (isComplete && !hasError) {
        dropdownItems += `
            <li><a class="dropdown-item select-btn" href="#" onclick="window.toggleSelectionMode(); return false;">
                <i class="bi bi-check-square me-2"></i>Select
            </a></li>`;

        if (access.hasApprovedAccess) {
            dropdownItems += `
                <li><a class="dropdown-item" href="#" onclick="window.redirectToChat('${docId}'); return false;">
                    <i class="bi bi-chat-dots-fill me-2"></i>Chat
                </a></li>
                <li><a class="dropdown-item" href="#" onclick="window.onEditDocument('${docId}'); return false;">
                    <i class="bi bi-pencil-fill me-2"></i>Edit Metadata
                </a></li>`;
            dropdownItems += window.WorkspaceArtifacts?.duplicateItemHtml(doc, "personal") || '';
            if (personalWorkspaceFileDownloadsEnabled && !window.WorkspaceArtifacts?.isArtifact(doc)) {
                dropdownItems += `
                <li><a class="dropdown-item" href="#" onclick="window.downloadDocumentFile('${docId}', event); return false;">
                    <i class="bi bi-download me-2"></i>Download file
                </a></li>`;
            }
        }

        if (!window.WorkspaceArtifacts?.isArtifact(doc) && (window.enable_extract_meta_data === true || window.enable_extract_meta_data === "true")) {
            dropdownItems += `
                <li><a class="dropdown-item" href="#" onclick="window.onExtractMetadata('${docId}', event); return false;">
                    <i class="bi bi-magic me-2"></i>Extract Metadata
                </a></li>`;
        }

        if (access.isOwner) {
            dropdownItems += getDocumentReprocessDropdownItems(doc);
        }

        if (access.isOwner && (window.enable_file_sharing === true || window.enable_file_sharing === "true")) {
            const shareCount = Array.isArray(doc.shared_user_ids) ? doc.shared_user_ids.length : 0;
            dropdownItems += `
                <li><a class="dropdown-item" href="#" onclick="window.shareDocument('${docId}', '${escapeHtml(doc.file_name || '')}'); return false;">
                    <i class="bi bi-share-fill me-2"></i>Share
                    <span class="badge bg-secondary ms-1">${shareCount}</span>
                </a></li>`;
        }

        if (access.isOwner) {
            dropdownItems += `
                <li><hr class="dropdown-divider"></li>
                <li><a class="dropdown-item text-danger" href="#" onclick="window.deleteDocument('${docId}', event); return false;">
                    <i class="bi bi-trash-fill me-2"></i>Delete
                </a></li>`;
        } else if (access.sharedUserEntry && !access.requiresApproval) {
            dropdownItems += `
                <li><hr class="dropdown-divider"></li>
                <li><a class="dropdown-item text-danger" href="#" onclick="window.removeSelfFromDocument('${docId}', event); return false;">
                    <i class="bi bi-x-circle-fill me-2"></i>Remove
                </a></li>`;
        }
    } else if (access.isOwner) {
        dropdownItems += `
            <li><a class="dropdown-item text-danger" href="#" onclick="window.deleteDocument('${docId}', event); return false;">
                <i class="bi bi-trash-fill me-2"></i>Delete
            </a></li>`;
    }

    const dropdownHtml = dropdownItems
        ? `
            <div class="dropdown action-dropdown d-inline-block ms-auto">
                <button class="btn btn-sm btn-outline-secondary dropdown-toggle" type="button" data-bs-toggle="dropdown" aria-expanded="false">
                    <i class="bi bi-three-dots-vertical"></i>
                </button>
                <ul class="dropdown-menu dropdown-menu-end">${dropdownItems}</ul>
            </div>`
        : '';

    const progressHtml = hasError
        ? window.DocumentCoordinateSystem?.noticeHtml(doc, 'personal', '', access.isOwner) || `<div class="alert alert-danger py-2 px-3 small mb-0"><i class="bi bi-exclamation-triangle-fill me-1"></i>${escapeHtml(docStatus || 'Processing error')}</div>`
        : (!isComplete
            ? `<div class="document-item-card__progress"><div class="progress" style="height: 10px;"><div class="progress-bar progress-bar-striped progress-bar-animated bg-info" role="progressbar" style="width: ${pct}%" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100"></div></div><span class="document-item-card__progress-label">${escapeHtml(docStatus)} (${pct.toFixed(0)}%)</span></div>`
            : '');

    const cardColumn = document.createElement('div');
    cardColumn.className = 'col-12 col-md-6 col-xl-4';
    cardColumn.innerHTML = `
        <div class="card item-card document-item-card h-100${selected ? ' is-selected' : ''}" data-document-id="${docId}">
            <div class="card-body d-flex flex-column">
                <div class="document-item-card__header">
                    <div class="document-item-card__check">
                        <input type="checkbox" class="form-check-input document-checkbox${checkboxClass}" data-document-id="${docId}" ${selected ? 'checked' : ''} />
                    </div>
                    <div class="item-card-icon"><i class="bi ${window.WorkspaceArtifacts?.iconClass(doc) || getDocumentCardIcon(doc.file_name || '')}" style="font-size: 1.75rem;"></i></div>
                    <div class="document-item-card__title-wrap">
                        <div class="document-item-card__eyebrow">Personal document</div>
                        <h6 class="card-title mb-1" title="${escapeHtml(displayTitle)}">${escapeHtml(truncateDocumentText(displayTitle, 60))}</h6>
                        ${subtitle ? `<div class="document-item-card__subtitle" title="${escapeHtml(subtitle)}">${escapeHtml(subtitle)}</div>` : ''}
                    </div>
                    <div class="document-item-card__status">${statusBadge}</div>
                </div>
                <div class="document-item-card__summary">${escapeHtml(getDocumentSummaryText(doc))}</div>
                <div class="document-item-card__meta">${getDocumentMetaPills(doc)}</div>
                <div class="document-item-card__badges">
                    ${getDocumentClassificationBadge(doc)}
                    <span class="badge ${doc.enhanced_citations ? 'bg-success' : 'bg-secondary'}" title="${escapeHtml(getDocumentCitationTooltip(doc))}">${doc.enhanced_citations ? 'Enhanced citations' : 'Standard citations'}</span>
                    ${getDocumentSyncBadgeHtml(doc)}
                </div>
                <div class="document-item-card__tags">${renderTagBadges(doc.tags || [], 4)}</div>
                ${progressHtml}
                <div class="item-card-buttons mt-auto d-flex flex-wrap gap-1">
                    ${primaryButtonsHtml}
                    ${dropdownHtml}
                </div>
            </div>
        </div>`;

    window.ContentScreening?.decorateDocument(cardColumn, doc, { scopeType: "personal", scopeId: "" });
    return cardColumn;
}

function renderDocumentCards(docs) {
    if (!documentsCardView) {
        return;
    }

    documentsCardView.innerHTML = '';
    docs.forEach(doc => {
        documentsCardView.appendChild(createDocumentCard(doc));
    });
}

window.createWorkspaceDocumentCard = createDocumentCard;
window.renderWorkspaceDocumentCardsInto = function(docs, target) {
    if (!target) {
        return;
    }

    target.innerHTML = '';
    docs.forEach(doc => {
        target.appendChild(createDocumentCard(doc));
    });
    syncDocumentSelectionModeUI();
};

function renderWorkspaceDocumentView() {
    const loadedDocs = Array.isArray(window.lastFetchedDocs) ? window.lastFetchedDocs : [];
    const docs = window.ContentScreening
        ? window.ContentScreening.filterDocuments(loadedDocs, { scopeType: "personal", scopeId: "" })
        : loadedDocs;
    const filtersActive = docsSearchTerm || docsClassificationFilter || docsAuthorFilter || docsKeywordsFilter || docsAbstractFilter || docsTagsFilter;

    if (!window.hasFetchedUserDocuments && !window.lastFetchedDocsError) {
        return;
    }

    if (window.lastFetchedDocsError) {
        renderDocumentsErrorState(window.lastFetchedDocsError);
        return;
    }

    documentsTableBody.innerHTML = '';
    if (documentsCardView) {
        documentsCardView.innerHTML = '';
    }

    if (!docs.length) {
        renderDocumentsEmptyState(filtersActive);
        return;
    }

    if (currentView === 'cards') {
        renderDocumentCards(docs);
    } else {
        docs.forEach(doc => renderDocumentRow(doc));
    }

    syncDocumentSelectionModeUI();
}

window.renderWorkspaceDocumentView = renderWorkspaceDocumentView;

function getDocumentDeleteModalContent(documentCount) {
    if (documentCount === 1) {
        return {
            title: "Delete Document",
            body: `
                <p class="mb-2">Choose how to delete this document revision.</p>
                <p class="mb-2"><strong>Delete Current Version</strong> removes the visible revision and keeps older revisions for later comparison.</p>
                <p class="mb-0"><strong>Delete All Versions</strong> permanently removes every stored revision for this document.</p>
            `,
        };
    }

    return {
        title: "Delete Selected Documents",
        body: `
            <p class="mb-2">Choose how to delete ${documentCount} selected current document revision(s).</p>
            <p class="mb-2"><strong>Delete Current Version</strong> removes only the visible revision for each selected document and keeps older revisions.</p>
            <p class="mb-0"><strong>Delete All Versions</strong> permanently removes every stored revision for each selected document.</p>
        `,
    };
}

function showDocumentDeleteFeedback(message, variant = "danger") {
    if (typeof window.showToast === "function") {
        window.showToast(message, variant);
        return;
    }

    let container = document.getElementById("documentDeleteFeedbackContainer");
    if (!container) {
        container = document.createElement("div");
        container.id = "documentDeleteFeedbackContainer";
        container.className = "toast-container position-fixed top-0 end-0 p-3";
        document.body.appendChild(container);
    }

    if (window.bootstrap && typeof window.bootstrap.Toast === "function") {
        const toastElement = document.createElement("div");
        toastElement.className = `toast align-items-center text-white bg-${variant} border-0`;
        toastElement.setAttribute("role", "alert");
        toastElement.setAttribute("aria-live", "assertive");
        toastElement.setAttribute("aria-atomic", "true");

        const wrapper = document.createElement("div");
        wrapper.className = "d-flex";

        const body = document.createElement("div");
        body.className = "toast-body";
        body.textContent = message;

        const closeButton = document.createElement("button");
        closeButton.type = "button";
        closeButton.className = "btn-close btn-close-white me-2 m-auto";
        closeButton.setAttribute("data-bs-dismiss", "toast");
        closeButton.setAttribute("aria-label", "Close");

        wrapper.appendChild(body);
        wrapper.appendChild(closeButton);
        toastElement.appendChild(wrapper);
        container.appendChild(toastElement);

        const toast = new window.bootstrap.Toast(toastElement);
        toast.show();
        toastElement.addEventListener("hidden.bs.toast", () => {
            toastElement.remove();
        });
        return;
    }

    const alertElement = document.createElement("div");
    alertElement.className = `alert alert-${variant} alert-dismissible fade show mb-2`;
    alertElement.setAttribute("role", "alert");

    const body = document.createElement("span");
    body.textContent = message;

    const closeButton = document.createElement("button");
    closeButton.type = "button";
    closeButton.className = "btn-close";
    closeButton.setAttribute("data-bs-dismiss", "alert");
    closeButton.setAttribute("aria-label", "Close");

    alertElement.appendChild(body);
    alertElement.appendChild(closeButton);
    container.appendChild(alertElement);
}

function getDownloadFileNameFromResponse(response, fallbackFileName) {
    const disposition = response.headers.get("Content-Disposition") || response.headers.get("content-disposition") || "";
    const encodedMatch = disposition.match(/filename\*=UTF-8''([^;]+)/i);
    if (encodedMatch && encodedMatch[1]) {
        try {
            return decodeURIComponent(encodedMatch[1].replace(/"/g, ""));
        } catch (error) {
            console.warn("Unable to decode download filename", error);
        }
    }

    const plainMatch = disposition.match(/filename="?([^";]+)"?/i);
    if (plainMatch && plainMatch[1]) {
        return plainMatch[1];
    }

    return fallbackFileName;
}

async function downloadWorkspaceFile(endpoint, options = {}, fallbackFileName = "document") {
    const response = await fetch(endpoint, options);
    if (!response.ok) {
        let message = "Unable to download document";
        try {
            const errorData = await response.json();
            message = errorData.error || message;
        } catch (error) {
            message = response.statusText || message;
        }
        throw new Error(message);
    }

    const blob = await response.blob();
    const fileName = getDownloadFileNameFromResponse(response, fallbackFileName);
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = fileName;
    link.classList.add("d-none");
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(objectUrl);
}

window.downloadDocumentFile = async function(documentId, event) {
    if (window.ContentScreening && !window.ContentScreening.checkUsable([documentId])) return;
    if (event) {
        event.preventDefault();
        event.stopPropagation();
    }
    if (!personalWorkspaceFileDownloadsEnabled) {
        showDocumentDeleteFeedback("File downloads are disabled for personal workspaces.", "warning");
        return;
    }

    try {
        await downloadWorkspaceFile(`/api/documents/${encodeURIComponent(documentId)}/download`);
    } catch (error) {
        console.error("Error downloading document:", error);
        showDocumentDeleteFeedback(error.message || "Unable to download document", "danger");
    }
};

window.downloadSelectedDocuments = async function() {
    if (window.ContentScreening && !window.ContentScreening.checkUsable(selectedDocuments)) return;
    if (selectedDocuments.size === 0) {
        return;
    }
    if (!personalWorkspaceFileDownloadsEnabled) {
        showDocumentDeleteFeedback("File downloads are disabled for personal workspaces.", "warning");
        return;
    }

    if (downloadSelectedBtn) {
        downloadSelectedBtn.disabled = true;
        downloadSelectedBtn.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>Downloading...';
    }

    try {
        await downloadWorkspaceFile(
            "/api/documents/download",
            {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ document_ids: Array.from(selectedDocuments) })
            },
            selectedDocuments.size === 1 ? "document" : "personal_documents.zip"
        );
    } catch (error) {
        console.error("Error downloading selected documents:", error);
        showDocumentDeleteFeedback(error.message || "Unable to download selected documents", "danger");
    } finally {
        if (downloadSelectedBtn) {
            downloadSelectedBtn.disabled = false;
            downloadSelectedBtn.innerHTML = '<i class="bi bi-download me-1"></i>Download Selected';
        }
    }
};

function isDocumentDeleteModalReady() {
    return Boolean(
        documentDeleteModal &&
        documentDeleteModalElement &&
        documentDeleteModalElement.isConnected &&
        documentDeleteModalBody &&
        documentDeleteModalBody.isConnected &&
        documentDeleteCurrentBtn &&
        documentDeleteCurrentBtn.isConnected &&
        documentDeleteAllBtn &&
        documentDeleteAllBtn.isConnected
    );
}

function releaseDocumentDeleteModalFocus() {
    const activeElement = document.activeElement;
    if (activeElement && documentDeleteModalElement && documentDeleteModalElement.contains(activeElement) && typeof activeElement.blur === "function") {
        activeElement.blur();
    }
}

function hideDocumentDeleteModal() {
    releaseDocumentDeleteModalFocus();
    documentDeleteModal.hide();
}

function promptDocumentDeleteMode(documentCount = 1) {
    if (!isDocumentDeleteModalReady()) {
        showDocumentDeleteFeedback("Delete confirmation dialog is unavailable. Refresh the page and try again.");
        return Promise.resolve(null);
    }

    const modalContent = getDocumentDeleteModalContent(documentCount);
    if (documentDeleteModalTitle) {
        documentDeleteModalTitle.textContent = modalContent.title;
    }
    documentDeleteModalBody.innerHTML = modalContent.body;

    return new Promise((resolve) => {
        let settled = false;
        let selectedValue = null;

        const cleanup = () => {
            documentDeleteModalElement.removeEventListener("hidden.bs.modal", handleHidden);
            documentDeleteCurrentBtn.removeEventListener("click", handleCurrentOnly);
            documentDeleteAllBtn.removeEventListener("click", handleAllVersions);
        };

        const finalize = () => {
            if (settled) {
                return;
            }
            settled = true;
            cleanup();
            resolve(selectedValue);
        };

        const hideWithValue = (value) => {
            if (selectedValue) {
                return;
            }
            selectedValue = value;
            hideDocumentDeleteModal();
        };

        const handleHidden = () => finalize();
        const handleCurrentOnly = () => hideWithValue("current_only");
        const handleAllVersions = () => hideWithValue("all_versions");

        documentDeleteModalElement.addEventListener("hidden.bs.modal", handleHidden);
        documentDeleteCurrentBtn.addEventListener("click", handleCurrentOnly);
        documentDeleteAllBtn.addEventListener("click", handleAllVersions);
        documentDeleteModal.show();
    });
}

function promptSyncedDocumentDeleteAction(deleteInfo) {
    if (!isDocumentDeleteModalReady()) {
        showDocumentDeleteFeedback("Delete confirmation dialog is unavailable. Refresh the page and try again.");
        return Promise.resolve(null);
    }

    if (documentDeleteModalTitle) {
        documentDeleteModalTitle.textContent = "Delete Synced Document";
    }

    const body = document.createElement("div");
    const intro = document.createElement("p");
    intro.className = "mb-2";
    intro.textContent = deleteInfo.message || "This document was created by File Sync.";
    body.appendChild(intro);

    if (deleteInfo.file_sync && deleteInfo.file_sync.relative_path) {
        const path = document.createElement("p");
        path.className = "mb-2 small text-muted";
        path.textContent = deleteInfo.file_sync.relative_path;
        body.appendChild(path);
    }

    const choice = document.createElement("p");
    choice.className = "mb-0";
    choice.textContent = "Choose whether this remote file should be ignored by future sync runs.";
    body.appendChild(choice);
    documentDeleteModalBody.replaceChildren(body);

    const currentLabel = documentDeleteCurrentBtn.textContent;
    const allLabel = documentDeleteAllBtn.textContent;
    documentDeleteCurrentBtn.textContent = "Delete Only";
    documentDeleteAllBtn.textContent = "Delete and Ignore Remote";

    return new Promise((resolve) => {
        let settled = false;
        let selectedValue = null;

        const cleanup = () => {
            documentDeleteModalElement.removeEventListener("hidden.bs.modal", handleHidden);
            documentDeleteCurrentBtn.removeEventListener("click", handleDeleteOnly);
            documentDeleteAllBtn.removeEventListener("click", handleIgnoreRemote);
            documentDeleteCurrentBtn.textContent = currentLabel;
            documentDeleteAllBtn.textContent = allLabel;
        };

        const finalize = () => {
            if (settled) {
                return;
            }
            settled = true;
            cleanup();
            resolve(selectedValue);
        };

        const hideWithValue = (value) => {
            if (selectedValue) {
                return;
            }
            selectedValue = value;
            hideDocumentDeleteModal();
        };

        const handleHidden = () => finalize();
        const handleDeleteOnly = () => hideWithValue("delete_only");
        const handleIgnoreRemote = () => hideWithValue("ignore_remote");

        documentDeleteModalElement.addEventListener("hidden.bs.modal", handleHidden);
        documentDeleteCurrentBtn.addEventListener("click", handleDeleteOnly);
        documentDeleteAllBtn.addEventListener("click", handleIgnoreRemote);
        documentDeleteModal.show();
    });
}

function promptConversationLinkedDocumentDeleteAction(deleteInfo) {
    if (!isDocumentDeleteModalReady()) {
        showDocumentDeleteFeedback("Delete confirmation dialog is unavailable. Refresh the page and try again.");
        return Promise.resolve(false);
    }

    if (documentDeleteModalTitle) {
        documentDeleteModalTitle.textContent = "Delete Conversation Document";
    }

    const conversation = deleteInfo.conversation || {};
    const conversationUrl = conversation.url || (conversation.id ? `/chats?conversation_id=${encodeURIComponent(conversation.id)}` : "/chats");
    const body = document.createElement("div");
    const intro = document.createElement("p");
    intro.className = "mb-2";
    intro.textContent = deleteInfo.message || "This document is part of a conversation.";
    body.appendChild(intro);

    const linkParagraph = document.createElement("p");
    linkParagraph.className = "mb-2";
    linkParagraph.appendChild(document.createTextNode("Conversation: "));
    const link = document.createElement("a");
    link.href = conversationUrl;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = conversation.title || conversation.id || "Open conversation";
    linkParagraph.appendChild(link);
    body.appendChild(linkParagraph);

    const choice = document.createElement("p");
    choice.className = "mb-0";
    choice.textContent = "Deleting this workspace document will remove the saved workspace copy, but the conversation will remain.";
    body.appendChild(choice);
    documentDeleteModalBody.replaceChildren(body);

    const currentLabel = documentDeleteCurrentBtn.textContent;
    const allLabel = documentDeleteAllBtn.textContent;
    documentDeleteCurrentBtn.textContent = "Open Conversation";
    documentDeleteAllBtn.textContent = "Delete Workspace Copy";

    return new Promise((resolve) => {
        let settled = false;
        let selectedValue = false;

        const cleanup = () => {
            documentDeleteModalElement.removeEventListener("hidden.bs.modal", handleHidden);
            documentDeleteCurrentBtn.removeEventListener("click", handleOpenConversation);
            documentDeleteAllBtn.removeEventListener("click", handleDeleteWorkspaceCopy);
            documentDeleteCurrentBtn.textContent = currentLabel;
            documentDeleteAllBtn.textContent = allLabel;
        };

        const finalize = () => {
            if (settled) {
                return;
            }
            settled = true;
            cleanup();
            resolve(selectedValue);
        };

        const handleHidden = () => finalize();
        const handleOpenConversation = () => {
            window.open(conversationUrl, "_blank", "noopener");
            selectedValue = false;
            hideDocumentDeleteModal();
        };
        const handleDeleteWorkspaceCopy = () => {
            selectedValue = true;
            hideDocumentDeleteModal();
        };

        documentDeleteModalElement.addEventListener("hidden.bs.modal", handleHidden);
        documentDeleteCurrentBtn.addEventListener("click", handleOpenConversation);
        documentDeleteAllBtn.addEventListener("click", handleDeleteWorkspaceCopy);
        documentDeleteModal.show();
    });
}

async function requestDocumentDeletion(documentId, deleteMode, fileSyncDeleteAction = null, conversationLinkedDeleteConfirmed = false) {
    const query = new URLSearchParams({ delete_mode: deleteMode });
    if (fileSyncDeleteAction) {
        query.set("file_sync_delete_action", fileSyncDeleteAction);
    }
    if (conversationLinkedDeleteConfirmed) {
        query.set("conversation_linked_delete_confirmed", "true");
    }
    const response = await fetch(`/api/documents/${documentId}?${query.toString()}`, { method: "DELETE" });

    let responseData = {};
    try {
        responseData = await response.json();
    } catch (error) {
        responseData = {};
    }

    if (!response.ok) {
        if (response.status === 409 && responseData.error === "synced_document_delete_requires_action" && !fileSyncDeleteAction) {
            const syncAction = await promptSyncedDocumentDeleteAction(responseData);
            if (!syncAction) {
                throw { error: "Deletion canceled" };
            }
            return requestDocumentDeletion(documentId, deleteMode, syncAction, conversationLinkedDeleteConfirmed);
        }
        if (response.status === 409 && responseData.error === "conversation_linked_document_delete_requires_confirmation" && !conversationLinkedDeleteConfirmed) {
            const deleteConfirmed = await promptConversationLinkedDocumentDeleteAction(responseData);
            if (!deleteConfirmed) {
                throw { error: "Deletion canceled" };
            }
            return requestDocumentDeletion(documentId, deleteMode, fileSyncDeleteAction, true);
        }
        throw responseData.error ? responseData : { error: `Server responded with status ${response.status}` };
    }

    return responseData;
}

// ------------- Event Listeners -------------

// Page Size
if (docsPageSizeSelect) {
    docsPageSizeSelect.addEventListener("change", (e) => {
        docsPageSize = parseInt(e.target.value, 10);
        docsCurrentPage = 1; // Reset to first page
        fetchUserDocuments();
    });
}

// Filters - Apply Button
if (docsApplyFiltersBtn) {
    docsApplyFiltersBtn.addEventListener('click', () => {
        // Read values from all potentially available filter inputs
        docsSearchTerm = docsSearchInput ? docsSearchInput.value.trim() : '';
        docsClassificationFilter = docsClassificationFilterSelect ? docsClassificationFilterSelect.value : '';
        docsAuthorFilter = docsAuthorFilterInput ? docsAuthorFilterInput.value.trim() : '';
        docsKeywordsFilter = docsKeywordsFilterInput ? docsKeywordsFilterInput.value.trim() : '';
        docsAbstractFilter = docsAbstractFilterInput ? docsAbstractFilterInput.value.trim() : '';
        
        // Get selected tags
        if (docsTagsFilterSelect) {
            const selectedOptions = Array.from(docsTagsFilterSelect.selectedOptions);
            docsTagsFilter = selectedOptions.map(opt => opt.value).join(',');
        } else {
            docsTagsFilter = '';
        }

        docsCurrentPage = 1; // Reset to first page
        fetchUserDocuments();
    });
}

// Listen for shared only filter change (optional: auto-apply on change)
if (docsSharedOnlyFilter) {
    docsSharedOnlyFilter.addEventListener('change', () => {
        docsCurrentPage = 1;
        fetchUserDocuments();
    });
}

// Filters - Clear Button
if (docsClearFiltersBtn) {
    // Remove any existing event listeners to prevent duplicates
    docsClearFiltersBtn.removeEventListener('click', clearDocsFilters);
    
    // Define the clear filters function
    function clearDocsFilters() {
        console.log("Clearing document filters...");
        // Clear all potentially available filter inputs and state variables
        if (docsSearchInput) docsSearchInput.value = '';
        if (docsClassificationFilterSelect) docsClassificationFilterSelect.value = '';
        if (docsAuthorFilterInput) docsAuthorFilterInput.value = '';
        if (docsKeywordsFilterInput) docsKeywordsFilterInput.value = '';
        if (docsAbstractFilterInput) docsAbstractFilterInput.value = '';
        if (docsTagsFilterSelect) {
            Array.from(docsTagsFilterSelect.options).forEach(opt => opt.selected = false);
        }

        docsSearchTerm = '';
        docsClassificationFilter = '';
        docsAuthorFilter = '';
        docsKeywordsFilter = '';
        docsAbstractFilter = '';
        docsTagsFilter = '';
        docsSortBy = '_ts';
        docsSortOrder = 'desc';
        updateListSortIcons();

        docsCurrentPage = 1; // Reset to first page
        fetchUserDocuments();
    }
    
    // Add the event listener
    docsClearFiltersBtn.addEventListener('click', clearDocsFilters);
    
    // Make the function globally available for other components to use
    window.clearDocsFilters = clearDocsFilters;
}

// Optional: Trigger search on Enter key in primary search input
if (docsSearchInput) {
    docsSearchInput.addEventListener('keypress', (e) => {
        if (e.key === 'Enter') {
            e.preventDefault(); // Prevent default form submission if it's in a form
            if (docsApplyFiltersBtn) docsApplyFiltersBtn.click(); // Trigger the apply button click
        }
    });
}
// Add similar listeners for metadata inputs if desired
[docsAuthorFilterInput, docsKeywordsFilterInput, docsAbstractFilterInput].forEach(input => {
    if (input) {
         input.addEventListener('keypress', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                if (docsApplyFiltersBtn) docsApplyFiltersBtn.click();
            }
        });
    }
});

// Sortable column headers in list view
document.querySelectorAll('#documents-table .sortable-header').forEach(th => {
    th.addEventListener('click', () => {
        const field = th.getAttribute('data-sort-field');
        if (docsSortBy === field) {
            docsSortOrder = docsSortOrder === 'asc' ? 'desc' : 'asc';
        } else {
            docsSortBy = field;
            docsSortOrder = 'asc';
        }
        docsCurrentPage = 1;
        updateListSortIcons();
        fetchUserDocuments();
    });
});

function updateListSortIcons() {
    document.querySelectorAll('#documents-table .sortable-header').forEach(th => {
        const field = th.getAttribute('data-sort-field');
        const icon = th.querySelector('.sort-icon');
        if (!icon) return;
        if (field === docsSortBy) {
            icon.className = docsSortOrder === 'asc'
                ? 'bi bi-sort-alpha-down small sort-icon'
                : 'bi bi-sort-alpha-up small sort-icon';
        } else {
            icon.className = 'bi bi-arrow-down-up text-muted small sort-icon';
        }
    });
}


// Metadata Modal Form Submission
if (docMetadataForm && docMetadataModalEl) { // Check both exist
    docMetadataForm.addEventListener("submit", (e) => {
        e.preventDefault();
        const docSaveBtn = document.getElementById("doc-save-btn");
        if (!docSaveBtn) return;
        docSaveBtn.disabled = true;
        docSaveBtn.innerHTML = `<span class="spinner-border spinner-border-sm me-2" role="status" aria-hidden="true"></span>Saving...`;

        const docId = document.getElementById("doc-id").value;
        const payload = {
            title: document.getElementById("doc-title")?.value.trim() || null,
            abstract: document.getElementById("doc-abstract")?.value.trim() || null,
            keywords: document.getElementById("doc-keywords")?.value.trim() || null,
            publication_date: document.getElementById("doc-publication-date")?.value.trim() || null,
            authors: document.getElementById("doc-authors")?.value.trim() || null,
        };

        if (payload.keywords) {
            payload.keywords = payload.keywords.split(",").map(kw => kw.trim()).filter(Boolean);
        } else { payload.keywords = []; }
        if (payload.authors) {
            payload.authors = payload.authors.split(",").map(a => a.trim()).filter(Boolean);
        } else { payload.authors = []; }
        
        // Get selected tags from the tag management system
        payload.tags = getSelectedTagsArray();

        // Add classification if enabled AND selected (handle 'none' value)
        // Use the window flag to check if classification is enabled
        if (window.enable_document_classification === true || window.enable_document_classification === "true") {
            const classificationSelect = document.getElementById("doc-classification");
            let selectedClassification = classificationSelect?.value || null;
            // Treat 'none' selection as null/empty on the backend
            if (selectedClassification === 'none') {
                selectedClassification = null;
            }
             payload.document_classification = selectedClassification;
        }

        fetch(`/api/documents/${docId}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
        })
            .then(r => r.ok ? r.json() : r.json().then(err => Promise.reject(err)))
            .then(updatedDoc => {
                if (docMetadataModalEl) docMetadataModalEl.hide();
                if (updatedDoc?.search_sync?.status === "pending" && typeof window.showToast === "function") {
                    window.showToast("Metadata saved. Search and chat results will reflect the change once the search index finishes updating.", "info");
                }
                fetchUserDocuments(); // Refresh the table
                loadWorkspaceTags(); // Refresh tag counts and grid view
            })
            .catch(err => {
                console.error("Error updating document:", err);
                showToast("Error updating document: " + (err.error || err.message || "Unknown error"), 'danger');
            })
            .finally(() => {
                docSaveBtn.disabled = false;
                docSaveBtn.textContent = "Save Metadata";
            });
    });
}

/**
* Upload files utility for workspace.
* @param {FileList|File[]} files - The files to upload.
*/
async function uploadWorkspaceFiles(files) {
   if (!files || files.length === 0) {
       showToast("Please select at least one file to upload.", 'warning');
       return;
   }

   // Client-side file size validation
   for (const file of files) {
       const refusal = window.uploadSizeRefusal(file);
       if (refusal) {
           showToast(refusal, 'warning');
           return;
       }
   }

   uploadStatusSpan.textContent = `Preparing ${files.length} file(s)...`;

   // Per-file progress container
   const progressContainer = document.getElementById("workspace-upload-progress-container");
   if (progressContainer) progressContainer.innerHTML = "";

   let completed = 0;
   let failed = 0;

   function updateWorkspaceUploadRequestSummary() {
       uploadStatusSpan.textContent = `Queued ${completed}/${files.length}${failed ? `, Upload requests not confirmed: ${failed}` : ''}`;
   }

   function finishWorkspaceUploadRequests() {
       fileInput.value = '';
       docsCurrentPage = 1;
       fetchUserDocuments();
       uploadStatusSpan.textContent = failed
           ? `Upload requests complete. Queued ${completed}/${files.length}; ${failed} request(s) did not confirm. Check the document list below for final processing status.`
           : `Queued ${completed}/${files.length} file(s). Check the document list below for processing status.`;
       if (progressContainer) progressContainer.innerHTML = '';
   }

   // Helper to create a unique ID for each file
   function makeId(file) {
       return 'progress-' + Math.random().toString(36).slice(2, 10) + '-' + encodeURIComponent(file.name.replace(/\W+/g, ''));
   }

   // Helper to create progress bar/status for a file
   function createProgressBar(file, id) {
       const wrapper = document.createElement('div');
       wrapper.className = 'mb-2';
       wrapper.id = id + '-wrapper';
       wrapper.innerHTML = `
         <div class="progress" style="height: 10px;" title="Status: Uploading ${escapeHtml(file.name)} (0%)">
           <div id="${id}" class="progress-bar progress-bar-striped progress-bar-animated bg-info" role="progressbar" style="width: 0%;" aria-valuenow="0" aria-valuemin="0" aria-valuemax="100"></div>
         </div>
         <div class="text-muted text-end small" id="${id}-text">Uploading ${escapeHtml(file.name)} (0%)</div>
       `;
       return wrapper;
   }

   // Upload each file individually with progress
   Array.from(files).forEach(file => {
       const id = makeId(file);
       if (progressContainer) progressContainer.appendChild(createProgressBar(file, id));

       const progressBar = document.getElementById(id);
       const statusText = document.getElementById(id + '-text');

       const formData = new FormData();
       formData.append("file", file, file.name);

       const xhr = new XMLHttpRequest();
       xhr.open("POST", "/api/documents/upload", true);

       xhr.upload.onprogress = function (e) {
           if (e.lengthComputable) {
               const percent = Math.round((e.loaded / e.total) * 100);
               if (progressBar) {
                   progressBar.style.width = percent + '%';
                   progressBar.setAttribute('aria-valuenow', percent);
               }
               if (statusText) {
                   statusText.textContent = `Uploading ${file.name} (${percent}%)`;
               }
           }
       };

       xhr.onload = function () {
           if (xhr.status >= 200 && xhr.status < 300) {
               if (progressBar) {
                   progressBar.classList.remove('bg-info');
                   progressBar.classList.add('bg-success');
                   progressBar.classList.remove('progress-bar-animated');
               }
               if (statusText) {
                   statusText.textContent = `Queued ${file.name} (100%)`;
               }
               completed++;
           } else {
               if (progressBar) {
                   progressBar.classList.remove('bg-info');
                   progressBar.classList.add('bg-danger');
                   progressBar.classList.remove('progress-bar-animated');
               }
               if (statusText) {
                   statusText.textContent = `Upload request did not confirm for ${file.name}`;
               }
               failed++;
           }
           updateWorkspaceUploadRequestSummary();
           if (completed + failed === files.length) {
               finishWorkspaceUploadRequests();
           }
       };

       xhr.onerror = function () {
           if (progressBar) {
               progressBar.classList.remove('bg-info');
               progressBar.classList.add('bg-danger');
               progressBar.classList.remove('progress-bar-animated');
           }
           if (statusText) {
               statusText.textContent = `Upload request did not confirm for ${file.name}`;
           }
           failed++;
           updateWorkspaceUploadRequestSummary();
           if (completed + failed === files.length) {
               finishWorkspaceUploadRequests();
           }
       };

       xhr.send(formData);
   });
}

// Upload Button Handler
const uploadArea = document.getElementById("upload-area");
if (fileInput && uploadArea && uploadStatusSpan) {
    // Auto-upload on file selection (with user agreement check)
    fileInput.addEventListener("change", () => {
        if (fileInput.files && fileInput.files.length > 0) {
            // Check for user agreement before uploading
            if (window.UserAgreementManager) {
                window.UserAgreementManager.checkBeforeUpload(
                    fileInput.files,
                    'personal',
                    'default',
                    function(files) {
                        uploadWorkspaceFiles(files);
                    }
                );
            } else {
                uploadWorkspaceFiles(fileInput.files);
            }
        }
    });

    // Click on area triggers file input
    uploadArea.addEventListener("click", (e) => {
        // Only trigger if not clicking the hidden input itself
        if (e.target !== fileInput && !e.target.closest(".workspace-upload-supported-types-trigger")) {
            fileInput.click();
        }
    });

    // Drag-and-drop support
    uploadArea.addEventListener("dragover", (e) => {
        e.preventDefault();
        uploadArea.classList.add("dragover");
        uploadArea.style.borderColor = "#0d6efd";
    });
    uploadArea.addEventListener("dragleave", (e) => {
        e.preventDefault();
        uploadArea.classList.remove("dragover");
        uploadArea.style.borderColor = "";
    });
    uploadArea.addEventListener("drop", (e) => {
        e.preventDefault();
        uploadArea.classList.remove("dragover");
        uploadArea.style.borderColor = "";
        if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
            // Check for user agreement before uploading (drag-and-drop)
            if (window.UserAgreementManager) {
                window.UserAgreementManager.checkBeforeUpload(
                    e.dataTransfer.files,
                    'personal',
                    'default',
                    function(files) {
                        uploadWorkspaceFiles(files);
                    }
                );
            } else {
                uploadWorkspaceFiles(e.dataTransfer.files);
            }
        }
    });
}

// ------------- Document Functions -------------

document.addEventListener("coordinate-system-chosen", () => fetchUserDocuments());
document.addEventListener("workspace-artifact-duplicated", () => fetchUserDocuments());

function fetchUserDocuments() {
    if (!documentsTableBody) return; // Don't proceed if table body isn't found

    // Show loading state
    documentsTableBody.innerHTML = `
        <tr class="table-loading-row">
            <td colspan="4">
                <div class="spinner-border spinner-border-sm me-2" role="status"><span class="visually-hidden">Loading...</span></div>
                Loading documents...
            </td>
        </tr>`;
    if (documentsCardView) {
        documentsCardView.innerHTML = `
            <div class="col-12 text-center text-muted py-5">
                <div class="spinner-border spinner-border-sm me-2" role="status"><span class="visually-hidden">Loading...</span></div>
                Loading documents...
            </div>`;
    }
    if (docsPaginationContainer) docsPaginationContainer.innerHTML = ''; // Clear pagination

    // Build query parameters - Include all active filters
    const params = new URLSearchParams({
        page: docsCurrentPage,
        page_size: docsPageSize,
    });
    if (docsSearchTerm) {
        params.append('search', docsSearchTerm); // File Name / Title search
    }
    if (docsClassificationFilter) {
        params.append('classification', docsClassificationFilter);
    }
    // Add new metadata filters if they have values
    if (docsAuthorFilter) {
        params.append('author', docsAuthorFilter); // Assumes backend uses 'author'
    }
    if (docsKeywordsFilter) {
        params.append('keywords', docsKeywordsFilter); // Assumes backend uses 'keywords'
    }
    if (docsAbstractFilter) {
        params.append('abstract', docsAbstractFilter); // Assumes backend uses 'abstract'
    }
    // Add tags filter if selected
    if (docsTagsFilter) {
        params.append('tags', docsTagsFilter); // Comma-separated tags
    }
    // Add shared only filter
    if (docsSharedOnlyFilter && docsSharedOnlyFilter.checked) {
        params.append('shared_only', 'true');
    }
    // Add sort parameters
    if (docsSortBy !== '_ts') {
        params.append('sort_by', docsSortBy);
    }
    if (docsSortOrder !== 'desc') {
        params.append('sort_order', docsSortOrder);
    }

    console.log("Fetching documents with params:", params.toString()); // Debugging: Check params

    fetch(`/api/documents?${params.toString()}`)
        .then(response => response.ok ? response.json() : response.json().then(err => Promise.reject(err)))
        .then(data => {
            if (data.needs_legacy_update_check) {
                showLegacyUpdatePrompt();
              }

            let docs = data.documents || [];
            if (docsSharedOnlyFilter && docsSharedOnlyFilter.checked) {
                docs = docs.filter(doc =>
                    Array.isArray(doc.shared_user_ids) && doc.shared_user_ids.length > 0
                );
            }
            if (docsSortBy !== '_ts') {
                docs.sort((a, b) => {
                    const valA = String(a[docsSortBy] || '').toLowerCase();
                    const valB = String(b[docsSortBy] || '').toLowerCase();
                    const cmp = valA.localeCompare(valB);
                    return docsSortOrder === 'asc' ? cmp : -cmp;
                });
            }

            window.lastFetchedDocs = docs;
            window.ContentScreening?.registerWorkspace({
                scopeType: "personal", scopeId: "", documents: docs,
                getSelectedIds: () => Array.from(selectedDocuments),
                refresh: fetchUserDocuments, render: renderWorkspaceDocumentView
            });
            window.lastFetchedDocsError = null;
            window.hasFetchedUserDocuments = true;
            personalWorkspaceFileDownloadsEnabled = Boolean(data.file_downloads_enabled);
            renderWorkspaceDocumentView();
            renderDocsPaginationControls(data.page, data.page_size, data.total_count);
        })
        .catch(error => {
            console.error("Error fetching documents:", error);
            // Check for embedding/vector error keywords
            const errMsg = (error.error || error.message || '').toLowerCase();
            let displayMsg;
            if (errMsg.includes('embedding') || errMsg.includes('vector')) {
                displayMsg = "There was an issue with the embedding process. Please check with an admin on embedding configuration.";
            } else {
                displayMsg = `Error loading documents: ${escapeHtml(error.error || error.message || 'Unknown error')}`;
            }
            window.lastFetchedDocs = [];
            window.lastFetchedDocsError = displayMsg;
            window.hasFetchedUserDocuments = true;
            renderDocumentsErrorState(displayMsg);
            renderDocsPaginationControls(1, docsPageSize, 0); // Show empty pagination on error
        });
}


function renderDocumentRow(doc) {
    if (!documentsTableBody) return;
    if (window.ContentScreening?.isHeld(doc)) {
        documentsTableBody.appendChild(window.ContentScreening.createHeldDocument(doc, { scopeType: "personal", scopeId: "" }));
        return;
    }
    const docId = doc.id;
    // Ensure percentage_complete is treated as a number, default to 0 if invalid/null
    const pctString = String(doc.percentage_complete);
    const pct = /^\d+(\.\d+)?$/.test(pctString) ? parseFloat(pctString) : 0;
    const docStatus = doc.status || "";
    const hasError = window.DocumentStatus.isStopped(docStatus);
    const isComplete = pct >= 100 || window.DocumentStatus.isComplete(docStatus) || hasError;

    const docRow = document.createElement("tr");
    docRow.id = `doc-row-${docId}`;
    docRow.classList.add("document-row");
    
    // Check if current user is the owner of the document
    const currentUserId = window.current_user_id; // This should be set in the template
    const isOwner = doc.user_id === currentUserId;
    
    let sharedUserEntry = null;
    if (!isOwner) {
        // Non-owner with shared access: check approval status
        sharedUserEntry = (doc.shared_user_ids || []).find(
            entry => entry.startsWith(currentUserId + ",")
        );
    }
    const pendingSharedApproval = !isOwner && Boolean(sharedUserEntry && sharedUserEntry.endsWith(",not_approved"));
    
    // First column with checkbox and expand/collapse
    let firstColumnHtml = `
        <td class="align-middle">
            <input type="checkbox" class="form-check-input document-checkbox${selectionModeActive ? '' : ' d-none'}" data-document-id="${docId}" ${selectedDocuments.has(docId) ? 'checked' : ''}>
            <span class="expand-collapse-container">
            ${isComplete && !hasError ?
                `<button class="btn btn-link p-0" onclick="window.toggleDetails('${docId}')" title="Show/Hide Details">
                    <span id="arrow-icon-${docId}" class="bi bi-chevron-right"></span>
                    </button>` :
                    (hasError ? `<span class="text-danger" title="${escapeHtml(docStatus)}"><i class="bi bi-exclamation-triangle-fill"></i></span>`
                             : `<span class="text-muted" title="Processing: ${escapeHtml(docStatus)} (${pct.toFixed(0)}%)"><i class="bi bi-hourglass-split"></i></span>`)
            }
            </span>
        </td>
    `;
    
    // Create the actions dropdown menu
    let actionsDropdown = '';
    let chatButton = '';
    
    // Chat button for everyone with access (outside dropdown)
    if (isComplete && !hasError && !pendingSharedApproval && (isOwner || (!sharedUserEntry || sharedUserEntry.endsWith(",approved")))) {
        chatButton = `
            <button class="btn btn-sm btn-primary me-1 action-btn-wide text-start"
                onclick="window.redirectToChat('${docId}')"
                title="Open Chat for Document"
                aria-label="Open Chat for Document: ${escapeHtml(doc.file_name || 'Untitled')}"
            >
                <i class="bi bi-chat-dots-fill me-1" aria-hidden="true"></i>
                Chat
            </button>
        `;
    }
    
    if (isComplete && !hasError && !pendingSharedApproval) {
        actionsDropdown = `
        <div class="dropdown action-dropdown d-inline-block">
            <button class="btn btn-sm btn-outline-secondary dropdown-toggle" type="button" data-bs-toggle="dropdown" aria-expanded="false">
                <i class="bi bi-three-dots-vertical"></i>
            </button>
            <ul class="dropdown-menu dropdown-menu-end">
                <li><a class="dropdown-item select-btn" href="#" onclick="window.toggleSelectionMode(); return false;">
                    <i class="bi bi-check-square me-2"></i>Select
                </a></li>
                <li><hr class="dropdown-divider"></li>
                <li><a class="dropdown-item" href="#" onclick="window.onEditDocument('${docId}'); return false;">
                    <i class="bi bi-pencil-fill me-2"></i>Edit Metadata
                </a></li>
        `;
        
        // Add Extract Metadata option if enabled
        if (!window.WorkspaceArtifacts?.isArtifact(doc) && (window.enable_extract_meta_data === true || window.enable_extract_meta_data === "true")) {
            actionsDropdown += `
                <li><a class="dropdown-item" href="#" onclick="window.onExtractMetadata('${docId}', event); return false;">
                    <i class="bi bi-magic me-2"></i>Extract Metadata
                </a></li>
            `;
        }

        if (isOwner) {
            actionsDropdown += getDocumentReprocessDropdownItems(doc);
        }
        
        // Add Chat option
        actionsDropdown += `
            <li><a class="dropdown-item" href="#" onclick="window.redirectToChat('${docId}'); return false;">
                <i class="bi bi-chat-dots-fill me-2"></i>Chat
            </a></li>
        `;
        actionsDropdown += window.WorkspaceArtifacts?.duplicateItemHtml(doc, "personal") || '';
        if (personalWorkspaceFileDownloadsEnabled && !window.WorkspaceArtifacts?.isArtifact(doc)) {
            actionsDropdown += `
                <li><a class="dropdown-item" href="#" onclick="window.downloadDocumentFile('${docId}', event); return false;">
                    <i class="bi bi-download me-2"></i>Download file
                </a></li>
            `;
        }
        
        if (isOwner) {
            // Owner actions
            if (window.enable_file_sharing === true || window.enable_file_sharing === "true") {
                const shareCount = doc.shared_user_ids && doc.shared_user_ids.length > 0 ? doc.shared_user_ids.length : 0;
                actionsDropdown += `
                <li><hr class="dropdown-divider"></li>
                <li><a class="dropdown-item" href="#" onclick="window.shareDocument('${docId}', '${escapeHtml(doc.file_name || '')}'); return false;">
                    <i class="bi bi-share-fill me-2"></i>Share
                    <span class="badge bg-secondary ms-1">${shareCount}</span>
                </a></li>
                `;
            }
            
            actionsDropdown += `
                <li><hr class="dropdown-divider"></li>
                <li><a class="dropdown-item text-danger" href="#" onclick="window.deleteDocument('${docId}', event); return false;">
                    <i class="bi bi-trash-fill me-2"></i>Delete
                </a></li>
            `;
        } else if (sharedUserEntry && !sharedUserEntry.endsWith(",not_approved")) {
            // Non-owner with approved access: show Remove option
            actionsDropdown += `
                <li><hr class="dropdown-divider"></li>
                <li><a class="dropdown-item text-danger" href="#" onclick="window.removeSelfFromDocument('${docId}', event); return false;">
                    <i class="bi bi-x-circle-fill me-2"></i>Remove
                </a></li>
            `;
        }
        
        actionsDropdown += `
            </ul>
        </div>
        `;
    } else if (isComplete && !hasError && pendingSharedApproval) {
        actionsDropdown = `
        <div class="dropdown action-dropdown d-inline-block">
            <button class="btn btn-sm btn-outline-secondary dropdown-toggle" type="button" data-bs-toggle="dropdown" aria-expanded="false" aria-label="More shared document actions">
                <i class="bi bi-three-dots-vertical"></i>
            </button>
            <ul class="dropdown-menu dropdown-menu-end">
                <li><a class="dropdown-item select-btn" href="#" onclick="window.toggleSelectionMode(); return false;">
                    <i class="bi bi-check-square me-2"></i>Select
                </a></li>
            </ul>
        </div>
        `;
    } else if (isOwner) {
        // Only owners can delete incomplete/error documents
        actionsDropdown = `
        <div class="dropdown action-dropdown">
            <button class="btn btn-sm btn-outline-secondary dropdown-toggle" type="button" data-bs-toggle="dropdown" aria-expanded="false">
                <i class="bi bi-three-dots-vertical"></i>
            </button>
            <ul class="dropdown-menu dropdown-menu-end">
                <li><a class="dropdown-item text-danger" href="#" onclick="window.deleteDocument('${docId}', event); return false;">
                    <i class="bi bi-trash-fill me-2"></i>Delete
                </a></li>
            </ul>
        </div>
        `;
    }
    
    // Approval button for shared documents that need approval
    let approvalButton = '';
    if (!isOwner && sharedUserEntry && sharedUserEntry.endsWith(",not_approved")) {
        approvalButton = `
            <button type="button" class="btn btn-sm btn-success me-1"
                onclick="window.approveSharedDocument('${docId}', '${escapeHtml(doc.owner_id || doc.user_id)}')"
                title="Approve access to this shared document"
                aria-label="Approve access to shared document: ${escapeHtml(doc.file_name || 'Untitled')}"
            >
                <i class="bi bi-check-circle me-1" aria-hidden="true"></i>
                Approve
            </button>
        `;
    }
    
    // Complete row HTML
    // xss-check: ignore reviewed legacy document row shell; document fields are escaped and action fragments are built by local helpers.
    docRow.innerHTML = `
        ${firstColumnHtml}
        <td class="align-middle document-file-cell" title="${escapeHtml(doc.file_name || "")}">${getDocumentSyncBadgeHtml(doc, true)}${window.WorkspaceArtifacts?.iconHtml(doc) || ''}${escapeHtml(doc.file_name || "")}</td>
        <td class="align-middle document-title-cell" title="${escapeHtml(doc.title || "")}">${escapeHtml(doc.title || "N/A")}</td>
        <td class="align-middle document-actions-cell">
            ${approvalButton}
            ${chatButton ? window.WorkspaceArtifacts?.viewButtonHtml(doc, "personal") || '' : ''}${chatButton}
            ${actionsDropdown}
        </td>
    `;
    docRow.__docData = doc; // Attach the full doc object for modal use
    window.ContentScreening?.decorateDocument(docRow, doc, { scopeType: "personal", scopeId: "" });
    documentsTableBody.appendChild(docRow);

    // Only add details row if complete and no error
    if (isComplete && !hasError) {
        const detailsRow = document.createElement("tr");
        detailsRow.id = `details-row-${docId}`;
        detailsRow.classList.add("document-details-row");
        detailsRow.style.display = "none"; // Initially hidden

        let classificationDisplayHTML = '';
        // Check window flag before rendering classification - CORRECTED CHECK
        if (window.enable_document_classification === true || window.enable_document_classification === "true") {
                classificationDisplayHTML += `<p class="mb-1"><strong>Classification:</strong> `;
                const currentLabel = doc.document_classification || null; // Treat empty string or null as no classification
                const categories = window.classification_categories || [];
                const category = categories.find(cat => cat.label === currentLabel);

                if (category) {
                    const bgColor = category.color || '#6c757d'; // Default to secondary color
                    const useDarkText = isColorLight(bgColor);
                    const textColorClass = useDarkText ? 'text-dark' : '';
                    classificationDisplayHTML += `<span class="classification-badge ${textColorClass}" style="background-color: ${escapeHtml(bgColor)};">${escapeHtml(category.label)}</span>`;
                } else if (currentLabel) { // Has a label, but no matching category found
                    classificationDisplayHTML += `<span class="badge bg-warning text-dark" title="Category config not found">${escapeHtml(currentLabel)} (?)</span>`;
                } else { // No classification label (null or empty string)
                     classificationDisplayHTML += `<span class="badge bg-secondary">None</span>`;
                }
                classificationDisplayHTML += `</p>`;
            }

        let detailsHtml = `
            <td colspan="4">
                <div class="bg-light p-3 border rounded small">
                    ${classificationDisplayHTML}
                    ${getDocumentSyncDetailsHtml(doc)}
                    <p class="mb-1"><strong>Version:</strong> ${escapeHtml(doc.version || "N/A")}</p>
                    <p class="mb-1"><strong>Authors:</strong> ${escapeHtml(Array.isArray(doc.authors) ? doc.authors.join(", ") : doc.authors || "N/A")}</p>
                    <p class="mb-1"><strong>Pages:</strong> ${escapeHtml(doc.number_of_pages || "N/A")}</p>
                    ${supportsExtractionModeChange(doc) ? `<p class="mb-1"><strong>Extraction:</strong> ${getDocumentExtractionModeBadge(doc)}</p>` : ''}
                    <p class="mb-1"><strong>Citations:</strong> ${doc.enhanced_citations ? `<span class="badge bg-success" title="${escapeHtml(getDocumentCitationTooltip(doc))}">Enhanced</span>` : `<span class="badge bg-secondary" title="${escapeHtml(getDocumentCitationTooltip(doc))}">Standard</span>`}</p>
                    <p class="mb-1"><strong>Publication Date:</strong> ${escapeHtml(doc.publication_date || "N/A")}</p>
                    <p class="mb-1"><strong>Keywords:</strong> ${escapeHtml(Array.isArray(doc.keywords) ? doc.keywords.join(", ") : doc.keywords || "N/A")}</p>
                    <p class="mb-1"><strong>Tags:</strong> ${renderTagBadges(doc.tags || [])}</p>
                    <p class="mb-0"><strong>Abstract:</strong> ${escapeHtml(doc.abstract || "N/A")}</p>
                    <hr class="my-2">
                    <div class="d-flex flex-wrap gap-2">
                         <button class="btn btn-sm btn-info" onclick="window.onEditDocument('${docId}')" title="Edit Metadata">
                            <i class="bi bi-pencil-fill"></i> Edit Metadata
                         </button>
            `;

        // Check window flag before rendering extract button - CORRECTED CHECK
        if (!window.WorkspaceArtifacts?.isArtifact(doc) && (window.enable_extract_meta_data === true || window.enable_extract_meta_data === "true")) {
            detailsHtml += `
                <button class="btn btn-sm btn-warning" onclick="window.onExtractMetadata('${docId}', event)" title="Re-run Metadata Extraction">
                    <i class="bi bi-magic"></i> Extract Metadata
                </button>
            `;
        }

        if (isOwner && supportsExtractionModeChange(doc)) {
            const reprocessDocId = escapeHtml(String(docId || ''));
            const extractionActionMode = getDocumentTargetExtractionMode(doc);
            const extractionActionLabel = getDocumentExtractionModeLabelFromMode(extractionActionMode);
            const extractionActionIcon = getDocumentExtractionModeIcon(extractionActionMode);
            const extractionActionTooltip = getDocumentExtractionChangeTooltip(extractionActionMode, getDocumentExtractionEngine(doc));
            detailsHtml += `
                <button class="btn btn-sm btn-outline-secondary" onclick="window.reprocessDocumentExtraction('${reprocessDocId}', '${extractionActionMode}', event)" title="${escapeHtml(extractionActionTooltip)}">
                    <i class="bi ${extractionActionIcon}"></i> Change to ${extractionActionLabel}
                </button>
            `;
        }

        detailsHtml += `</div></div></td>`;
        detailsRow.innerHTML = detailsHtml;
        documentsTableBody.appendChild(detailsRow);
    }

    // Add status row if not complete OR if there's an error
    if (!isComplete || hasError) {
        const statusRow = document.createElement("tr");
        statusRow.id = `status-row-${docId}`;
        statusRow.classList.add("document-status-row");
        if (hasError) {
             // xss-check: ignore - text from the document is escaped, by escapeHtml() or by textContent in DocumentCoordinateSystem.
             statusRow.innerHTML = `
                <td colspan="4">
                    ${window.DocumentCoordinateSystem?.noticeHtml(doc, 'personal', '', isOwner) || `<div class="alert alert-danger alert-sm py-1 px-2 mb-0 small" role="alert">
                        <i class="bi bi-exclamation-triangle-fill me-1"></i> Error: ${escapeHtml(docStatus)}
                    </div>`}
                </td>`;
        } else if (pct < 100) { // Still processing
             statusRow.innerHTML = `
                <td colspan="4">
                    <div class="progress" style="height: 10px;" title="Status: ${escapeHtml(docStatus)} (${pct.toFixed(0)}%)">
                        <div id="progress-bar-${docId}" class="progress-bar progress-bar-striped progress-bar-animated bg-info" role="progressbar" style="width: ${pct}%;" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100"></div>
                    </div>
                    <div class="text-muted text-end small" id="status-text-${docId}">${escapeHtml(docStatus)} (${pct.toFixed(0)}%)</div>
                </td>`;
        } else { // Should technically be complete now, but edge case?
             statusRow.innerHTML = `
                <td colspan="4">
                    <small class="text-muted">Status: Finalizing...</small>
                </td>`;
        }

        documentsTableBody.appendChild(statusRow);

        // Start polling only if it's still processing (not if it's already errored)
        if (!isComplete && !hasError) {
            pollDocumentStatus(docId);
        }
    }
}


function renderDocsPaginationControls(page, pageSize, totalCount) {
    if (!docsPaginationContainer) return;
    docsPaginationContainer.innerHTML = ""; // clear old
    const totalPages = Math.ceil(totalCount / pageSize);

    if (totalPages <= 1) return; // Don't show pagination if only one page

    // Previous Button
    const prevLi = document.createElement('li');
    prevLi.classList.add('page-item');
    if (page <= 1) prevLi.classList.add('disabled');
    const prevA = document.createElement('a');
    prevA.classList.add('page-link');
    prevA.href = '#';
    prevA.innerHTML = '«';
    prevA.addEventListener('click', (e) => {
        e.preventDefault();
        if (docsCurrentPage > 1) {
            docsCurrentPage -= 1;
            fetchUserDocuments(); // Call the correct fetch function
        }
    });
    prevLi.appendChild(prevA);

    // Next Button
    const nextLi = document.createElement('li');
    nextLi.classList.add('page-item');
    if (page >= totalPages) nextLi.classList.add('disabled');
    const nextA = document.createElement('a');
    nextA.classList.add('page-link');
    nextA.href = '#';
    nextA.innerHTML = '»';
    nextA.addEventListener('click', (e) => {
        e.preventDefault();
        if (docsCurrentPage < totalPages) {
            docsCurrentPage += 1;
            fetchUserDocuments(); // Call the correct fetch function
        }
    });
    nextLi.appendChild(nextA);

    // Determine page numbers to display
    const maxPagesToShow = 5; // Max number of page links shown (e.g., 1 ... 4 5 6 ... 10)
    let startPage = 1;
    let endPage = totalPages;
    if (totalPages > maxPagesToShow) {
        let maxPagesBeforeCurrent = Math.floor(maxPagesToShow / 2);
        let maxPagesAfterCurrent = Math.ceil(maxPagesToShow / 2) - 1;
        if (page <= maxPagesBeforeCurrent) { startPage = 1; endPage = maxPagesToShow; }
        else if (page + maxPagesAfterCurrent >= totalPages) { startPage = totalPages - maxPagesToShow + 1; endPage = totalPages; }
        else { startPage = page - maxPagesBeforeCurrent; endPage = page + maxPagesAfterCurrent; }
    }

    const ul = document.createElement('ul');
    ul.classList.add('pagination', 'pagination-sm', 'mb-0');
    ul.appendChild(prevLi);

    // Add first page and ellipsis if needed
    if (startPage > 1) {
        const firstLi = document.createElement('li'); firstLi.classList.add('page-item');
        const firstA = document.createElement('a'); firstA.classList.add('page-link'); firstA.href = '#'; firstA.textContent = '1';
        firstA.addEventListener('click', (e) => { e.preventDefault(); docsCurrentPage = 1; fetchUserDocuments(); });
        firstLi.appendChild(firstA); ul.appendChild(firstLi);
        if (startPage > 2) {
             const ellipsisLi = document.createElement('li'); ellipsisLi.classList.add('page-item', 'disabled');
             ellipsisLi.innerHTML = `<span class="page-link">...</span>`; ul.appendChild(ellipsisLi);
        }
    }

    // Add page number links
    for (let p = startPage; p <= endPage; p++) {
        const li = document.createElement('li'); li.classList.add('page-item');
        if (p === page) { li.classList.add('active'); li.setAttribute('aria-current', 'page'); }
        const a = document.createElement('a'); a.classList.add('page-link'); a.href = '#'; a.textContent = p;
        a.addEventListener('click', (e) => {
            e.preventDefault();
            if (docsCurrentPage !== p) {
                docsCurrentPage = p;
                fetchUserDocuments(); // Call the correct fetch function
            }
        });
        li.appendChild(a); ul.appendChild(li);
    }

    // Add last page and ellipsis if needed
    if (endPage < totalPages) {
         if (endPage < totalPages - 1) {
             const ellipsisLi = document.createElement('li'); ellipsisLi.classList.add('page-item', 'disabled');
             ellipsisLi.innerHTML = `<span class="page-link">...</span>`; ul.appendChild(ellipsisLi);
         }
        const lastLi = document.createElement('li'); lastLi.classList.add('page-item');
        const lastA = document.createElement('a'); lastA.classList.add('page-link'); lastA.href = '#'; lastA.textContent = totalPages;
        lastA.addEventListener('click', (e) => { e.preventDefault(); docsCurrentPage = totalPages; fetchUserDocuments(); });
        lastLi.appendChild(lastA); ul.appendChild(lastLi);
    }

    ul.appendChild(nextLi);
    docsPaginationContainer.appendChild(ul); // Append to the correct container
}


window.toggleDetails = function (docId) {
    const detailsRow = document.getElementById(`details-row-${docId}`);
    const arrowIcon = document.getElementById(`arrow-icon-${docId}`);
    if (!detailsRow || !arrowIcon) return;

    if (detailsRow.style.display === "none") {
        detailsRow.style.display = ""; // Use "" to revert to default table row display
        arrowIcon.classList.remove("bi-chevron-right");
        arrowIcon.classList.add("bi-chevron-down");
    } else {
        detailsRow.style.display = "none";
        arrowIcon.classList.remove("bi-chevron-down");
        arrowIcon.classList.add("bi-chevron-right");
    }
};


function pollDocumentStatus(documentId) {
    if (activePolls.has(documentId)) {
        // console.log(`Polling already active for ${documentId}`);
        return; // Already polling this document
    }
    activePolls.add(documentId);
    // console.log(`Started polling for ${documentId}`);

    const intervalId = setInterval(() => {
        // Check if the document elements still exist in the DOM
        const docRow = document.getElementById(`doc-row-${documentId}`);
        const statusRow = document.getElementById(`status-row-${documentId}`);
        if (!docRow && !statusRow) { // Row likely removed (e.g., deleted, or page changed)
            // console.log(`Stopping polling for ${documentId} - elements not found.`);
            clearInterval(intervalId);
            activePolls.delete(documentId);
            return;
        }

        fetch(`/api/documents/${documentId}`)
            .then(r => {
                if (r.status === 404) { return Promise.reject(new Error('Document not found (likely deleted).')); }
                return r.ok ? r.json() : r.json().then(err => Promise.reject(err));
             })
            .then(doc => {
                 // Recalculate completion status based on latest data
                 const pctString = String(doc.percentage_complete);
                 const pct = /^\d+(\.\d+)?$/.test(pctString) ? parseFloat(pctString) : 0;
                 const docStatus = doc.status || "";
                 const hasError = window.DocumentStatus.isStopped(docStatus);
                 const isComplete = pct >= 100 || window.DocumentStatus.isComplete(docStatus) || hasError;

                if (!isComplete && statusRow) {
                     // Update progress bar and status text if still processing
                     const progressBar = statusRow.querySelector(`#progress-bar-${documentId}`);
                     const statusText = statusRow.querySelector(`#status-text-${documentId}`);
                     if (progressBar) {
                        progressBar.style.width = pct + "%";
                        progressBar.setAttribute("aria-valuenow", pct);
                        progressBar.parentNode.setAttribute('title', `Status: ${escapeHtml(docStatus)} (${pct.toFixed(0)}%)`);
                     }
                     if (statusText) { statusText.textContent = `${escapeHtml(docStatus)} (${pct.toFixed(0)}%)`; }
                     // console.log(`Polling ${documentId}: Status ${docStatus}, ${pct}%`);
                }
                else { // Processing is complete (or errored)
                    // console.log(`Polling ${documentId}: Completed/Errored. Status: ${docStatus}, ${pct}%`);
                    clearInterval(intervalId);
                    activePolls.delete(documentId);
                    if (statusRow) { statusRow.remove(); } // Remove the progress/status row
                    // Wait 5 seconds, then reload the table to show the detail button
                    setTimeout(() => {
                        const docRow = document.getElementById(`doc-row-${documentId}`);
                        if (docRow) fetchUserDocuments();
                    }, 5000);

                     if (docRow) { // Found the main row, let's replace it with the final version
                        const detailsRow = document.getElementById(`details-row-${documentId}`); // Check if details row exists from a previous render
                        docRow.remove(); // Remove old main row
                        if (detailsRow) detailsRow.remove(); // Remove old details row if it existed

                        // Re-render using the latest doc data which now indicates completion/error
                        renderDocumentRow(doc);
                     } else {
                         // Should not happen often, but if the row vanished unexpectedly, refresh list
                         console.warn(`Doc row ${documentId} not found after completion, refreshing full list.`);
                         fetchUserDocuments();
                     }
                }
            })
            .catch(err => {
                console.error(`Error polling document ${documentId}:`, err);
                clearInterval(intervalId);
                activePolls.delete(documentId);
                // Update UI to show polling failed
                if (statusRow) {
                    statusRow.innerHTML = `<td colspan="4"><div class="alert alert-warning alert-sm py-1 px-2 mb-0 small" role="alert"><i class="bi bi-exclamation-triangle-fill me-1"></i>Could not retrieve status: ${escapeHtml(err.message || 'Polling failed')}</div></td>`;
                }
                 // Maybe update the icon in the main row too if status row isn't visible
                 if (docRow && docRow.cells[0]) {
                    const currentIcon = docRow.cells[0].querySelector('span i'); // Find any icon
                     // Only change if it's not already an error icon
                     if (currentIcon && !currentIcon.classList.contains('bi-exclamation-triangle-fill')) {
                         docRow.cells[0].innerHTML = '<span class="text-warning" title="Status Unavailable"><i class="bi bi-question-circle-fill"></i></span>';
                     }
                 }
            });
    }, 5000); // Poll every 5 seconds
}

// --- show the upgrade alert into your placeholder ---
function showLegacyUpdatePrompt() {
    // don’t re‑show if it’s already there
    if (document.getElementById('legacy-update-alert')) return;
  
    const placeholder = document.getElementById('legacy-update-prompt-placeholder');
    if (!placeholder) return;
  
    placeholder.innerHTML = `
      <div
        id="legacy-update-alert"
        class="alert alert-info alert-dismissible fade show mt-3"
        role="alert"
      >
        <h5 class="alert-heading">
          <i class="bi bi-info-circle-fill me-2"></i>
          Update Older Documents
        </h5>
        <p class="mb-2 small">
          Some of your documents were uploaded with an older version.
          Updating them now will restore full compatibility
          (including metadata display, search, etc.).
        </p>
        <button
          type="button"
          class="btn btn-primary btn-sm me-2"
          id="confirm-legacy-update-btn"
        >
          Update Now
        </button>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          data-bs-dismiss="alert"
          aria-label="Close"
        >
          Maybe Later
        </button>
      </div>
    `;
  
    document
      .getElementById('confirm-legacy-update-btn')
      .addEventListener('click', handleLegacyUpdateConfirm);
  }
  
  // --- call the upgrade_legacy endpoint on confirmation ---
  async function handleLegacyUpdateConfirm() {
    const btn = document.getElementById('confirm-legacy-update-btn');
    if (!btn) return;
  
    btn.disabled = true;
    btn.innerHTML = `
      <span
        class="spinner-border spinner-border-sm me-2"
        role="status"
        aria-hidden="true"
      ></span>Updating...
    `;
  
    try {
      const res = await fetch('/api/documents/upgrade_legacy', { method: 'POST' });
      const json = await res.json();
      if (!res.ok) throw new Error(json.error || res.statusText);
  
      // if your endpoint returns { updated_count, failed_count }, you can use those
      showToast(json.message || 'All done!', 'info');
  
      // hide the prompt & reload
      document.getElementById('legacy-update-alert')?.remove();
      fetchUserDocuments();
    } catch (err) {
      console.error('Legacy update failed', err);
      showToast('Failed to upgrade documents: ' + err.message, 'danger');
      btn.disabled = false;
      btn.textContent = 'Update Now';
    }
  }
  

window.onEditDocument = function(docId) {
    if (!docMetadataModalEl) {
        console.error("Metadata modal element not found.");
        return;
    }
    fetch(`/api/documents/${docId}`)
        .then(r => r.ok ? r.json() : r.json().then(err => Promise.reject(err)))
        .then(doc => {
            const docIdInput = document.getElementById("doc-id");
            const docTitleInput = document.getElementById("doc-title");
            const docAbstractInput = document.getElementById("doc-abstract");
            const docKeywordsInput = document.getElementById("doc-keywords");
            const docPubDateInput = document.getElementById("doc-publication-date");
            const docAuthorsInput = document.getElementById("doc-authors");
            const classificationSelect = document.getElementById("doc-classification");

            if (docIdInput) docIdInput.value = doc.id;
            if (docTitleInput) docTitleInput.value = doc.title || "";
            if (docAbstractInput) docAbstractInput.value = doc.abstract || "";
            if (docKeywordsInput) docKeywordsInput.value = Array.isArray(doc.keywords) ? doc.keywords.join(", ") : (doc.keywords || "");
            if (docPubDateInput) docPubDateInput.value = doc.publication_date || "";
            if (docAuthorsInput) docAuthorsInput.value = Array.isArray(doc.authors) ? doc.authors.join(", ") : (doc.authors || "");
            setDocumentSyncStatusElement(document.getElementById("doc-sync-status"), doc);
            setDocumentConversationStatusElement(document.getElementById("doc-conversation-link-status"), doc);
            
            // Set selected tags in the new tag management system
            const docTags = doc.tags || [];
            setSelectedTags(docTags);

            // Load workspace tags (for color info) then update the display
            loadTagManagementTags().then(() => {
                updateDocumentTagsDisplay();
            });

            // Handle classification dropdown visibility and value based on the window flag - CORRECTED CHECK
            if ((window.enable_document_classification === true || window.enable_document_classification === "true") && classificationSelect) {
                 // Set value to 'none' if classification is null/empty/undefined, otherwise set to the label
                 const currentClassification = doc.document_classification || 'none';
                 classificationSelect.value = currentClassification;
                 // Double-check if the value actually exists in the options, otherwise default to "" (All) or 'none'
                 if (![...classificationSelect.options].some(option => option.value === classificationSelect.value)) {
                      console.warn(`Classification value "${currentClassification}" not found in dropdown, defaulting.`);
                      classificationSelect.value = "none"; // Default to 'none' if value is invalid
                 }
                classificationSelect.closest('.mb-3').style.display = ''; // Ensure container is visible
            } else if (classificationSelect) {
                 // Hide classification if the feature flag is false
                 classificationSelect.closest('.mb-3').style.display = 'none';
            }

            docMetadataModalEl.show();
        })
        .catch(err => {
            console.error("Error retrieving document for edit:", err);
            showToast("Error retrieving document details: " + (err.error || err.message || "Unknown error"), 'danger');
        });
};


window.onExtractMetadata = function (docId, event) {
    if (window.ContentScreening && !window.ContentScreening.checkUsable([docId])) return;
    // Check window flag - CORRECTED CHECK
    if (!(window.enable_extract_meta_data === true || window.enable_extract_meta_data === "true")) {
        showToast("Metadata extraction is not enabled.", 'info'); return;
    }
    if (!confirm("Run metadata extraction for this document? This may overwrite existing metadata.")) return;

    const extractBtn = event ? event.target.closest('button') : null;
    if (extractBtn) {
        extractBtn.disabled = true;
        extractBtn.innerHTML = `<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>Extracting...`;
    }

    fetch(`/api/documents/${docId}/extract_metadata`, { method: "POST", headers: { "Content-Type": "application/json" } })
        .then(r => r.ok ? r.json() : r.json().then(err => Promise.reject(err)))
        .then(data => {
            console.log("Metadata extraction started/completed:", data);
            // Refresh the list after a short delay to allow backend processing
            setTimeout(fetchUserDocuments, 1500);
            // Optionally close the details view if open
            const detailsRow = document.getElementById(`details-row-${docId}`);
            if (detailsRow && detailsRow.style.display !== "none") {
                 window.toggleDetails(docId); // Close details to show updated summary row first
            }
        })
        .catch(err => {
            console.error("Error calling extract metadata:", err);
            showToast("Error extracting metadata: " + (err.error || err.message || "Unknown error"), 'danger');
        })
        .finally(() => {
            if (extractBtn) {
                 // Check if button still exists before re-enabling
                 if (document.body.contains(extractBtn)) {
                    extractBtn.disabled = false;
                    extractBtn.innerHTML = '<i class="bi bi-magic"></i> Extract Metadata';
                 }
            }
        });
};


window.deleteDocument = async function(documentId, event) {
    const deleteMode = await promptDocumentDeleteMode(1);
    if (!deleteMode) {
        return;
    }

    const deleteTrigger = event ? event.target.closest('a, button') : null;
    const originalDeleteTriggerHtml = deleteTrigger ? deleteTrigger.innerHTML : null;
    if (deleteTrigger) {
        deleteTrigger.classList.add('disabled');
        deleteTrigger.setAttribute('aria-disabled', 'true');
        deleteTrigger.innerHTML = `<span class="spinner-border spinner-border-sm" role="status" aria-hidden="true"></span>`;
    }

    if (activePolls.has(documentId)) {
        activePolls.delete(documentId);
    }

    try {
        const responseData = await requestDocumentDeletion(documentId, deleteMode);
        console.log("Document deleted successfully:", responseData);
        fetchUserDocuments();
    } catch (error) {
        console.error("Error deleting document:", error);
        showToast("Error deleting document: " + (error.error || error.message || "Unknown error"), 'danger');
        if (deleteTrigger && document.body.contains(deleteTrigger)) {
            deleteTrigger.classList.remove('disabled');
            deleteTrigger.removeAttribute('aria-disabled');
            deleteTrigger.innerHTML = originalDeleteTriggerHtml;
        }
    }
};

window.removeSelfFromDocument = function(documentId, event) {
    if (!confirm("Are you sure you want to remove yourself from this shared document? You will no longer have access to it.")) return;

    const removeBtn = event ? event.target.closest('button') : null;
    if (removeBtn) {
        removeBtn.disabled = true;
        removeBtn.innerHTML = `<span class="spinner-border spinner-border-sm" role="status" aria-hidden="true"></span>`;
    }

    fetch(`/api/documents/${documentId}/remove-self`, { method: "DELETE" })
        .then(response => {
            if (!response.ok) {
                return response.json().then(data => Promise.reject(data)).catch(() => Promise.reject({ error: `Server responded with status ${response.status}` }));
            }
            return response.json();
        })
        .then(data => {
            console.log("Successfully removed from document:", data);
            // Remove the document row from the table since user no longer has access
            const docRow = document.getElementById(`doc-row-${documentId}`);
            const detailsRow = document.getElementById(`details-row-${documentId}`);
            const statusRow = document.getElementById(`status-row-${documentId}`);
            if (docRow) docRow.remove();
            if (detailsRow) detailsRow.remove();
            if (statusRow) statusRow.remove();

            // Refresh if the table body becomes empty OR to update pagination total count
            if (documentsTableBody && documentsTableBody.childElementCount === 0) {
                fetchUserDocuments(); // Refresh to show 'No documents' message and correct pagination
            } else {
                fetchUserDocuments(); // Refresh to update pagination potentially
            }

            // Show success message
            if (window.showToast) {
                window.showToast('Successfully removed from shared document', 'success');
            }
        })
        .catch(error => {
            console.error("Error removing self from document:", error);
            showToast("Error removing yourself from document: " + (error.error || error.message || "Unknown error"), 'danger');
            // Re-enable button only if it still exists
            if (removeBtn && document.body.contains(removeBtn)) {
                removeBtn.disabled = false;
                removeBtn.innerHTML = '<i class="bi bi-x-circle"></i>';
            }
        });
};

window.redirectToChat = function(documentId) {
    if (window.ContentScreening && !window.ContentScreening.checkUsable([documentId])) return;
    window.location.href = `/chats?search_documents=true&doc_scope=personal&document_id=${documentId}`;
};

window.chatWithSelected = function() {
    if (window.ContentScreening && !window.ContentScreening.checkUsable(selectedDocuments)) return;
    const docIds = Array.from(window.selectedDocuments);
    if (docIds.length === 0) return;
    const idsParam = encodeURIComponent(docIds.join(','));
    window.location.href = `/chats?search_documents=true&doc_scope=personal&document_ids=${idsParam}`;
};

async function requestDocumentExtractionReprocess(documentIds, extractionMode) {
    const response = await fetch('/api/documents/reprocess_extraction', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            document_ids: documentIds,
            extraction_mode: extractionMode,
        }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok && !(Array.isArray(data.queued) && data.queued.length > 0)) {
        throw new Error(data.error || data.message || 'Unable to queue PDF extraction change.');
    }
    return data;
}

function showDocumentReprocessResult(data, extractionMode) {
    const queuedCount = Array.isArray(data.queued) ? data.queued.length : 0;
    const errorCount = Array.isArray(data.errors) ? data.errors.length : 0;
    const modeLabel = extractionMode === 'layout' ? 'Enhanced' : 'Standard';
    const message = errorCount > 0
        ? `Queued ${queuedCount} PDF(s) to extract again with ${modeLabel}; ${errorCount} item(s) were skipped.`
        : (data.message || `Queued ${queuedCount} PDF(s) to extract again with ${modeLabel}.`);

    showToast(message, errorCount > 0 ? 'warning' : 'success');
}

window.reprocessDocumentExtraction = async function(documentId, extractionMode, event) {
    if (event) {
        event.preventDefault();
    }
    const modeLabel = extractionMode === 'layout' ? 'Enhanced' : 'Standard';
    if (!confirm(`Queue this PDF to extract again with ${modeLabel}?`)) {
        return;
    }

    try {
        const data = await requestDocumentExtractionReprocess([documentId], extractionMode);
        showDocumentReprocessResult(data, extractionMode);
        fetchUserDocuments();
    } catch (error) {
        showToast(error.message, 'danger');
    }
};

window.reprocessSelectedDocumentExtraction = async function(extractionMode) {
    const documentIds = Array.from(selectedDocuments);
    if (documentIds.length === 0) {
        return;
    }
    const modeLabel = extractionMode === 'layout' ? 'Enhanced' : 'Standard';
    if (!confirm(`Queue ${documentIds.length} selected document(s) to extract again with ${modeLabel}?`)) {
        return;
    }

    try {
        const data = await requestDocumentExtractionReprocess(documentIds, extractionMode);
        showDocumentReprocessResult(data, extractionMode);
        selectedDocuments.clear();
        syncDocumentSelectionModeUI();
        fetchUserDocuments();
    } catch (error) {
        showToast(error.message, 'danger');
    }
};

async function requestSelectedDocumentMetadataExtraction(documentIds) {
    const response = await fetch('/api/documents/extract_metadata', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ document_ids: documentIds }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok && !(Array.isArray(data.queued) && data.queued.length > 0)) {
        throw new Error(data.error || data.message || 'Unable to queue metadata extraction.');
    }
    return data;
}

function showSelectedDocumentMetadataExtractionResult(data) {
    const queuedCount = Array.isArray(data.queued) ? data.queued.length : 0;
    const errorCount = Array.isArray(data.errors) ? data.errors.length : 0;
    const message = errorCount > 0
        ? `Queued metadata extraction for ${queuedCount} document(s); ${errorCount} item(s) were skipped.`
        : (data.message || `Queued metadata extraction for ${queuedCount} document(s).`);

    showToast(message, errorCount > 0 ? 'warning' : 'success');
}

window.extractSelectedMetadata = async function() {
    if (window.ContentScreening && !window.ContentScreening.checkUsable(selectedDocuments)) return;
    const documentIds = Array.from(selectedDocuments);
    if (documentIds.length === 0) {
        return;
    }
    if (!isWorkspaceMetadataExtractionEnabled()) {
        showToast("Metadata extraction is not enabled.", 'info');
        return;
    }

    if (extractSelectedMetadataBtn) {
        extractSelectedMetadataBtn.disabled = true;
        extractSelectedMetadataBtn.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>Extracting...';
    }

    try {
        const data = await requestSelectedDocumentMetadataExtraction(documentIds);
        showSelectedDocumentMetadataExtractionResult(data);
        selectedDocuments.clear();
        syncDocumentSelectionModeUI();
        fetchUserDocuments();
    } catch (error) {
        showToast(error.message, 'danger');
    } finally {
        if (extractSelectedMetadataBtn) {
            extractSelectedMetadataBtn.disabled = false;
            extractSelectedMetadataBtn.innerHTML = '<i class="bi bi-magic me-1"></i>Extract Metadata';
        }
    }
};

// Make fetchUserDocuments globally available for workspace-init.js
window.fetchUserDocuments = fetchUserDocuments;

// ------------- Document Selection Functions -------------

// Toggle selection mode
window.toggleSelectionMode = function() {
    setDocumentSelectionModeActive(!selectionModeActive);
};

// Update selected documents
window.updateSelectedDocuments = function(documentId, isSelected) {
    if (isSelected) {
        selectedDocuments.add(documentId);
        lastCardSelectionAnchorId = documentId;
    } else {
        selectedDocuments.delete(documentId);
    }

    document.querySelectorAll(`.document-checkbox[data-document-id="${documentId}"]`).forEach(checkbox => {
        checkbox.checked = isSelected;
    });
    document.querySelectorAll(`.document-item-card[data-document-id="${documentId}"]`).forEach(card => {
        card.classList.toggle('is-selected', isSelected);
    });

    updateBulkActionButtons();
    window.syncDocumentSelectionUI();
};

// Update bulk action buttons visibility
function updateBulkActionButtons() {
    const bulkActionsBar = document.getElementById('bulkActionsBar');
    const selectedCountSpan = document.getElementById('selectedCount');
    const downloadBtn = document.getElementById('download-selected-btn');
    const extractMetadataBtn = document.getElementById('extract-selected-metadata-btn');
    
    if (selectedDocuments.size > 0) {
        // Show bulk actions bar with count
        if (bulkActionsBar) {
            bulkActionsBar.classList.remove('d-none');
            bulkActionsBar.classList.add('d-block');
        }
        if (selectedCountSpan) {
            selectedCountSpan.textContent = selectedDocuments.size;
        }
        if (downloadBtn) {
            downloadBtn.classList.toggle('d-none', !personalWorkspaceFileDownloadsEnabled);
        }
        if (extractMetadataBtn) {
            extractMetadataBtn.classList.toggle('d-none', !isWorkspaceMetadataExtractionEnabled());
        }

    } else {
        // Hide bulk actions bar
        if (bulkActionsBar) {
            bulkActionsBar.classList.remove('d-block');
            bulkActionsBar.classList.add('d-none');
        }
        if (downloadBtn) {
            downloadBtn.classList.add('d-none');
        }
        if (extractMetadataBtn) {
            extractMetadataBtn.classList.add('d-none');
        }
    }
}

function syncDocumentSelectionModeUI() {
    const bulkActionsBar = document.getElementById('bulkActionsBar');
    const toggleSelectionBtn = document.getElementById('workspace-toggle-selection-btn');
    const folderCardView = document.getElementById('folder-documents-card-view');

    getDocumentSelectionTables().forEach((table) => {
        table.classList.toggle('selection-mode', selectionModeActive);
    });
    documentsCardView?.classList.toggle('selection-mode', selectionModeActive);
    folderCardView?.classList.toggle('selection-mode', selectionModeActive);

    document.querySelectorAll('.document-checkbox').forEach(checkbox => {
        checkbox.classList.toggle('d-none', !selectionModeActive);
        checkbox.checked = selectionModeActive && selectedDocuments.has(checkbox.getAttribute('data-document-id'));
    });

    document.querySelectorAll('.expand-collapse-container').forEach(container => {
        container.classList.toggle('d-none', selectionModeActive);
        container.classList.toggle('d-inline-block', !selectionModeActive);
    });

    document.querySelectorAll('.document-item-card').forEach(card => {
        const documentId = card.getAttribute('data-document-id');
        card.classList.toggle('is-selected', selectedDocuments.has(documentId));
    });

    if (!selectionModeActive && bulkActionsBar) {
        bulkActionsBar.classList.remove('d-block');
        bulkActionsBar.classList.add('d-none');
    }

    if (toggleSelectionBtn) {
        toggleSelectionBtn.classList.toggle('active', selectionModeActive);
        toggleSelectionBtn.setAttribute('aria-pressed', String(selectionModeActive));
    }

    syncDocumentCheckboxesWithSelection();
    updateBulkActionButtons();
}

// Delete selected documents
window.deleteSelectedDocuments = async function() {
    if (selectedDocuments.size === 0) return;

    const deleteMode = await promptDocumentDeleteMode(selectedDocuments.size);
    if (!deleteMode) {
        return;
    }

    const documentIds = Array.from(selectedDocuments);
    if (deleteSelectedBtn) {
        deleteSelectedBtn.disabled = true;
        deleteSelectedBtn.innerHTML = `<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>Deleting...`;
    }

    documentIds.forEach((docId) => activePolls.delete(docId));

    const results = await Promise.allSettled(documentIds.map((docId) => requestDocumentDeletion(docId, deleteMode)));
    const completed = results.filter((result) => result.status === 'fulfilled').length;
    const failed = results.filter((result) => result.status === 'rejected').length;

    if (failed > 0) {
        showToast(`Deleted ${completed} document(s), but failed to delete ${failed} document(s).`, 'danger');
    }

    if (selectionModeActive) {
        window.toggleSelectionMode();
    } else {
        selectedDocuments.clear();
        updateBulkActionButtons();
    }

    fetchUserDocuments();

    if (deleteSelectedBtn) {
        deleteSelectedBtn.disabled = false;
        deleteSelectedBtn.innerHTML = '<i class="bi bi-trash me-1"></i>Delete Selected';
    }
};

// Remove self from selected shared documents
window.removeSelectedDocuments = function() {
    if (selectedDocuments.size === 0) return;
    
    if (!confirm(`Are you sure you want to remove yourself from ${selectedDocuments.size} shared document(s)? You will no longer have access to them.`)) {
        return;
    }
    
    const documentIds = Array.from(selectedDocuments);
    let completed = 0;
    let failed = 0;
    
    // Process each document removal sequentially
    documentIds.forEach(docId => {
        const docRow = document.getElementById(`doc-row-${docId}`);
        if (docRow && docRow.__docData && docRow.__docData.user_id !== window.current_user_id) {
            // This is a shared document, remove self
            fetch(`/api/documents/${docId}/remove-self`, { method: "DELETE" })
                .then(response => {
                    if (response.ok) {
                        completed++;
                        const detailsRow = document.getElementById(`details-row-${docId}`);
                        const statusRow = document.getElementById(`status-row-${docId}`);
                        if (docRow) docRow.remove();
                        if (detailsRow) detailsRow.remove();
                        if (statusRow) statusRow.remove();
                    } else {
                        failed++;
                    }
                    
                    checkCompletion();
                })
                .catch(error => {
                    failed++;
                    console.error("Error removing from document:", error);
                    checkCompletion();
                });
        } else {
            // Skip documents that aren't shared
            completed++;
            checkCompletion();
        }
    });
    
    function checkCompletion() {
        // Update status when all operations complete
        if (completed + failed === documentIds.length) {
            if (failed > 0) {
                showToast(`Removed yourself from ${completed} document(s), but failed for ${failed} document(s).`, 'danger');
            } else {
                showToast(`Successfully removed yourself from ${completed} document(s).`, 'success');
            }
            
            // Refresh the documents list
            fetchUserDocuments();
            
            // Exit selection mode
            window.toggleSelectionMode();
        }
    }
};

// Clear selection handler
window.clearDocumentSelection = function() {
    selectedDocuments.clear();
    lastCardSelectionAnchorId = null;
    syncDocumentSelectionModeUI();
};

// Add event listeners for selection functionality
document.addEventListener('DOMContentLoaded', function() {
    // Delete selected button
    if (deleteSelectedBtn) {
        deleteSelectedBtn.addEventListener('click', window.deleteSelectedDocuments);
    }

    if (downloadSelectedBtn) {
        downloadSelectedBtn.addEventListener('click', window.downloadSelectedDocuments);
    }

    if (chatSelectedBtn) {
        chatSelectedBtn.addEventListener('click', window.chatWithSelected);
    }

    if (extractSelectedMetadataBtn) {
        extractSelectedMetadataBtn.addEventListener('click', window.extractSelectedMetadata);
    }

    // Clear selection button
    if (clearSelectionBtn) {
        clearSelectionBtn.addEventListener('click', window.clearDocumentSelection);
    }

    document.getElementById('workspace-toggle-selection-btn')?.addEventListener('click', window.toggleSelectionMode);
    
    document.addEventListener('change', function(event) {
        if (event.target.classList.contains('document-checkbox')) {
            const documentId = event.target.getAttribute('data-document-id');
            window.updateSelectedDocuments(documentId, event.target.checked);
        }

        if (event.target.classList.contains('document-select-all-checkbox')) {
            window.toggleSelectAllDocuments(event.target.checked);
        }
    });

    document.addEventListener('click', handleDocumentCardClick);
});

// Approve shared document handler
window.approveSharedDocument = async function(documentId, ownerOid) {
    let ownerInfo = { display_name: "the owner", email: "" };
    if (ownerOid) {
        try {
            const resp = await fetch(`/api/user/info/${ownerOid}`);
            if (resp.ok) {
                const data = await resp.json();
                ownerInfo.display_name = data.display_name || data.displayName || "the owner";
                ownerInfo.email = data.email || "";
            }
        } catch (e) {}
    }
    // Populate and show the modal
    const modalEl = document.getElementById("approveSharedModal");
    const ownerNameEl = document.getElementById("approveSharedModalOwnerName");
    const ownerEmailEl = document.getElementById("approveSharedModalOwnerEmail");
    const ownerEmailWrapperEl = document.getElementById("approveSharedModalOwnerEmailWrapper");
    const approveBtn = document.getElementById("approveSharedModalApproveBtn");
    const cancelBtn = document.getElementById("approveSharedModalCancelBtn");
    const denyBtn = document.getElementById("approveSharedModalDenyBtn");
    if (!modalEl || !ownerNameEl || !ownerEmailEl || !ownerEmailWrapperEl || !approveBtn || !cancelBtn || !denyBtn) {
        if (window.showToast) {
            window.showToast('Approval modal is unavailable on this page.', 'danger');
        } else {
            console.error('Approval modal not found in the page.');
        }
        return;
    }
    ownerNameEl.textContent = ownerInfo.display_name || 'the owner';
    ownerEmailEl.textContent = ownerInfo.email || '';
    ownerEmailWrapperEl.classList.toggle('d-none', !ownerInfo.email);
    approveBtn.disabled = false;
    approveBtn.innerHTML = "Approve";
    denyBtn.disabled = false;
    denyBtn.innerHTML = "Deny";
    // Remove previous event listeners
    approveBtn.onclick = null;
    cancelBtn.onclick = null;
    denyBtn.onclick = null;

    // Approve action
    approveBtn.onclick = async function() {
        approveBtn.disabled = true;
        approveBtn.innerHTML = `<span class="spinner-border spinner-border-sm" role="status" aria-hidden="true"></span> Approving...`;
        try {
            const response = await fetch(`/api/documents/${documentId}/approve-share`, { method: "POST" });
            const data = await response.json();
            if (response.ok) {
                if (window.showToast) window.showToast('Document access approved', 'success');
                // Hide modal
                bootstrap.Modal.getOrCreateInstance(modalEl).hide();
                fetchUserDocuments();
            } else {
                if (window.showToast) {
                    window.showToast(data.error || 'Failed to approve document', 'danger');
                }
                approveBtn.disabled = false;
                approveBtn.innerHTML = "Approve";
            }
        } catch (err) {
            if (window.showToast) {
                window.showToast(`Error approving document: ${err.error || err.message || 'Unknown error'}`, 'danger');
            }
            approveBtn.disabled = false;
            approveBtn.innerHTML = "Approve";
        }
    };

    // Deny action
    denyBtn.onclick = async function() {
        denyBtn.disabled = true;
        denyBtn.innerHTML = `<span class="spinner-border spinner-border-sm" role="status" aria-hidden="true"></span> Denying...`;
        try {
            const response = await fetch(`/api/documents/${documentId}/remove-self`, { method: "DELETE" });
            const data = await response.json();
            if (response.ok) {
                if (window.showToast) window.showToast('You denied access to this shared document', 'info');
                bootstrap.Modal.getOrCreateInstance(modalEl).hide();
                fetchUserDocuments();
            } else {
                if (window.showToast) {
                    window.showToast(data.error || 'Failed to deny access', 'danger');
                }
                denyBtn.disabled = false;
                denyBtn.innerHTML = "Deny";
            }
        } catch (err) {
            if (window.showToast) {
                window.showToast(`Error denying access: ${err.error || err.message || 'Unknown error'}`, 'danger');
            }
            denyBtn.disabled = false;
            denyBtn.innerHTML = "Deny";
        }
    };

    // Cancel just closes the modal
    cancelBtn.onclick = function() {
        bootstrap.Modal.getOrCreateInstance(modalEl).hide();
    };
    // Show the modal
    bootstrap.Modal.getOrCreateInstance(modalEl).show();
};