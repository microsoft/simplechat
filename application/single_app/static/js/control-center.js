// control-center.js
// Control Center JavaScript functionality
// Handles user management, pagination, modals, and API interactions

import { showToast } from "./chat/chat-toast.js";

function parseDateKey(dateStr) {
    if (!dateStr) {
        return null;
    }

    const parts = dateStr.split("-");
    if (parts.length === 3) {
        const year = Number(parts[0]);
        const month = Number(parts[1]);
        const day = Number(parts[2]);
        if (Number.isFinite(year) && Number.isFinite(month) && Number.isFinite(day)) {
            return new Date(year, month - 1, day);
        }
    }

    const parsed = new Date(dateStr);
    return Number.isNaN(parsed.getTime()) ? null : parsed;
}

const ACTIVITY_LOGS_LAYOUT_PRESET_STORAGE_KEY = 'simplechat_activityLogsLayoutPreset';
const ACTIVITY_LOGS_LAYOUT_PRESETS = ['balanced', 'details-focus', 'compact'];
const ACTIVITY_LOGS_LAYOUT_HINTS = {
    balanced: 'Balanced view keeps the five log columns readable. Switch to Details Focus or click a row for the full raw log.',
    'details-focus': 'Details Focus widens the Details column for longer entries. Click a row for the full raw log.',
    compact: 'Compact view prioritizes faster scanning. Click a row for the full raw log when details are truncated.'
};
const ACTIVITY_LOGS_AUTO_REFRESH_ENABLED_STORAGE_KEY = 'simplechat_activityLogsAutoRefreshEnabled';
const ACTIVITY_LOGS_AUTO_REFRESH_INTERVAL_STORAGE_KEY = 'simplechat_activityLogsAutoRefreshIntervalSeconds';
const ACTIVITY_LOGS_AUTO_REFRESH_MIN_SECONDS = 1;
const ACTIVITY_LOGS_AUTO_REFRESH_MAX_SECONDS = 300;
const ACTIVITY_LOGS_AUTO_REFRESH_DEFAULT_SECONDS = 30;
const CONTROL_CENTER_MANAGEMENT_DEFAULT_PAGE_SIZE = 25;
const CONTROL_CENTER_MANAGEMENT_MAX_PAGE_SIZE = 250;

// Group Table Sorter - similar to user table but for groups
class GroupTableSorter {
    constructor(tableId) {
        this.table = document.getElementById(tableId);
        this.currentSort = { column: null, direction: 'asc' };
        this.initializeSorting();
    }

    initializeSorting() {
        if (!this.table) return;
        
        const headers = this.table.querySelectorAll('th.sortable');
        headers.forEach(header => {
            header.addEventListener('click', () => {
                const sortKey = header.getAttribute('data-sort');
                this.sortTable(sortKey, header);
            });
        });
    }

    sortTable(sortKey, headerElement) {
        const tbody = this.table.querySelector('tbody');
        const rows = Array.from(tbody.querySelectorAll('tr')).filter(row => 
            !row.querySelector('td[colspan]') // Exclude loading/empty rows
        );

        // Toggle sort direction
        if (this.currentSort.column === sortKey) {
            this.currentSort.direction = this.currentSort.direction === 'asc' ? 'desc' : 'asc';
        } else {
            this.currentSort.direction = 'asc';
        }
        this.currentSort.column = sortKey;

        // Remove sorting classes from all headers
        this.table.querySelectorAll('th.sortable').forEach(th => {
            th.classList.remove('sort-asc', 'sort-desc');
        });

        // Add sorting class to current header
        headerElement.classList.add(this.currentSort.direction === 'asc' ? 'sort-asc' : 'sort-desc');

        // Sort rows
        const sortedRows = rows.sort((a, b) => {
            let aValue = this.getCellValue(a, sortKey);
            let bValue = this.getCellValue(b, sortKey);

            // Handle different data types
            if (sortKey === 'members' || sortKey === 'documents' || sortKey === 'tokens') {
                // Numeric sorting for counts and totals
                aValue = this.parseNumericValue(aValue);
                bValue = this.parseNumericValue(bValue);
                
                if (this.currentSort.direction === 'asc') {
                    return aValue - bValue;
                } else {
                    return bValue - aValue;
                }
            } else {
                // String sorting for text values
                const result = aValue.localeCompare(bValue, undefined, { numeric: true, sensitivity: 'base' });
                return this.currentSort.direction === 'asc' ? result : -result;
            }
        });

        // Clear tbody and append sorted rows
        tbody.innerHTML = '';
        sortedRows.forEach(row => tbody.appendChild(row));
    }

    getCellValue(row, sortKey) {
        const cellIndex = this.getColumnIndex(sortKey);
        if (cellIndex === -1) return '';
        
        const cell = row.cells[cellIndex];
        if (!cell) return '';

        // Extract text content, handling different cell structures
        let value = '';
        
        switch (sortKey) {
            case 'name':
                // Extract group name
                const nameElement = cell.querySelector('.fw-bold') || cell;
                value = nameElement.textContent.trim();
                break;
            case 'owner':
                // Extract owner name
                value = cell.textContent.trim();
                break;
            case 'members':
                // Extract member count
                const memberText = cell.textContent.trim();
                const memberMatch = memberText.match(/(\d+)/);
                value = memberMatch ? memberMatch[1] : '0';
                break;
            case 'status':
                // Extract status from badge
                const statusBadge = cell.querySelector('.group-status-badge, .badge');
                value = statusBadge ? statusBadge.textContent.trim() : cell.textContent.trim();
                break;
            case 'documents':
                // Extract document count
                const docText = cell.textContent.trim();
                const docMatch = docText.match(/(\d+)/);
                value = docMatch ? docMatch[1] : '0';
                break;
            case 'tokens':
                value = cell.textContent.trim();
                break;
            default:
                value = cell.textContent.trim();
        }
        
        return value;
    }

    getColumnIndex(sortKey) {
        const headers = this.table.querySelectorAll('th');
        for (let i = 0; i < headers.length; i++) {
            if (headers[i].getAttribute('data-sort') === sortKey) {
                return i;
            }
        }
        return -1;
    }

    parseNumericValue(value) {
        if (!value || value === '' || value.toLowerCase() === 'never') return 0;
        
        // Extract numeric value from strings that may contain comma group separators.
        const normalizedValue = value.replace(/,/g, '');
        const numMatch = normalizedValue.match(/(\d+(?:\.\d+)?)/);
        return numMatch ? Number.parseFloat(numMatch[1]) : 0;
    }
}

class ControlCenter {
    constructor() {
        this.currentPage = 1;
        this.usersPerPage = CONTROL_CENTER_MANAGEMENT_DEFAULT_PAGE_SIZE;
        this.searchTerm = '';
        this.accessFilter = 'all';
        this.groupPage = 1;
        this.groupsPerPage = CONTROL_CENTER_MANAGEMENT_DEFAULT_PAGE_SIZE;
        this.groupSearchTerm = '';
        this.groupStatusFilter = 'all';
        this.publicWorkspacePage = 1;
        this.publicWorkspacesPerPage = CONTROL_CENTER_MANAGEMENT_DEFAULT_PAGE_SIZE;
        this.publicWorkspaceSearchTerm = '';
        this.publicWorkspaceStatusFilter = 'all';
        this.selectedUsers = new Set();
        this.selectedGroups = new Set();
        this.selectedPublicWorkspaces = new Set();
        this.currentUser = null;
        this.loginsChart = null;
        this.chatsChart = null;
        this.documentsChart = null;
        this.tokensChart = null;
        this.currentTrendDays = 30;
        this.tokenFilters = this.getDefaultTokenFilters();
        
        // Activity Logs state
        this.activityLogsPage = 1;
        this.activityLogsPerPage = 50;
        this.activityLogsSearch = '';
        this.activityTypeFilter = 'all';
        this.activityLogsLayoutPreset = 'balanced';
        this.currentActivityLogUserMap = {};
        this.currentRawLogJson = '';
        this.activityLogsAutoRefreshEnabled = false;
        this.activityLogsAutoRefreshIntervalSeconds = ACTIVITY_LOGS_AUTO_REFRESH_DEFAULT_SECONDS;
        this.activityLogsAutoRefreshTimerId = null;
        this.activityLogsRefreshInFlight = false;
        this.activityLogsLastRefreshAt = null;
        this.activityLogsAutoRefreshFailureCount = 0;
        this.activityLogsAutoRefreshPauseMessage = '';
        this.activityLogsRequestId = 0;
        
        this.init();
    }
    
    init() {
        this.bindEvents();
        this.loadActivityLogsLayoutPreset();
        this.loadActivityLogsAutoRefreshSettings();
        this.applyActivityLogsLayoutPreset(this.activityLogsLayoutPreset);
        this.syncActivityLogsAutoRefreshControls();
        
        // Check if user has admin role (passed from backend)
        const hasAdminRole = window.hasControlCenterAdmin === true;
        
        // Only load admin features if user has ControlCenterAdmin role
        if (hasAdminRole) {
            this.loadUsers();
            
            // Also load groups and public workspaces on initial page load
            // This ensures they get their cached metrics on first load
            setTimeout(() => {
                this.loadGroups();
                this.loadPublicWorkspaces();
            }, 500); // Small delay to ensure DOM is ready
        }
        
        // Always load activity trends (available to all Control Center users)
        this.loadTokenFilterOptions();
        this.loadActivityTrends();
    }
    
    bindEvents() {
        document.addEventListener('runtime-usage-filter', (event) => {
            this.activityUsageFilters = event.detail;
            this.activityLogsPage = 1;
            this.loadActivityLogs();
        });
        // Tab switching
        document.getElementById('users-tab')?.addEventListener('click', () => {
            setTimeout(() => this.loadUsers(), 100);
        });
        
        document.getElementById('groups-tab')?.addEventListener('click', () => {
            setTimeout(() => this.loadGroups(), 100);
        });
        
        document.getElementById('workspaces-tab')?.addEventListener('click', () => {
            setTimeout(() => this.loadPublicWorkspaces(), 100);
        });
        
        document.getElementById('activity-logs-tab')?.addEventListener('shown.bs.tab', () => {
            this.loadActivityLogs();
        });

        document.getElementById('activity-logs-tab')?.addEventListener('hidden.bs.tab', () => {
            this.clearActivityLogsAutoRefreshTimer();
            this.updateActivityLogsAutoRefreshStatus();
        });
        
        // Search and filter controls
        document.getElementById('userSearchInput')?.addEventListener('input', 
            this.debounce(() => this.handleSearchChange(), 300));
        document.getElementById('accessFilterSelect')?.addEventListener('change', 
            () => this.handleFilterChange());
        document.getElementById('userManagementPerPageSelect')?.addEventListener('change',
            (e) => this.handleUserPerPageChange(e));
        document.getElementById('groupManagementPerPageSelect')?.addEventListener('change',
            (e) => this.handleGroupPerPageChange(e));
        
        // Public workspace search and filter controls
        document.getElementById('publicWorkspaceSearchInput')?.addEventListener('input', 
            this.debounce(() => this.handlePublicWorkspaceSearchChange(), 300));
        document.getElementById('publicWorkspaceStatusFilterSelect')?.addEventListener('change', 
            () => this.handlePublicWorkspaceFilterChange());
        document.getElementById('publicWorkspaceManagementPerPageSelect')?.addEventListener('change',
            (e) => this.handlePublicWorkspacePerPageChange(e));
        
        // Export buttons
        document.getElementById('exportGroupsBtn')?.addEventListener('click', 
            () => this.exportGroupsToCSV());
        document.getElementById('exportPublicWorkspacesBtn')?.addEventListener('click', 
            () => this.exportPublicWorkspacesToCSV());
        
        // Bulk action buttons
        document.getElementById('bulkPublicWorkspaceActionBtn')?.addEventListener('click', 
            () => this.showPublicWorkspaceBulkActionModal());
        
        // Select all checkboxes
        document.getElementById('selectAllPublicWorkspaces')?.addEventListener('change', 
            (e) => this.handleSelectAllPublicWorkspaces(e));
        
        // Additional refresh buttons
        document.getElementById('refreshGroupsBtn')?.addEventListener('click', 
            () => this.loadGroups());
        document.getElementById('refreshPublicWorkspacesBtn')?.addEventListener('click', 
            () => this.refreshPublicWorkspaces());
        
        // Refresh buttons - these reload cached data, don't recalculate metrics
        document.getElementById('refreshUsersBtn')?.addEventListener('click', 
            () => this.loadUsers());
        document.getElementById('refreshStatsBtn')?.addEventListener('click', 
            () => this.refreshStats());
        
        // Export button
        document.getElementById('exportUsersBtn')?.addEventListener('click', 
            () => this.exportUsersToCSV());
        
        // User selection
        document.getElementById('selectAllUsers')?.addEventListener('change', 
            (e) => this.handleSelectAll(e));
        
        // Bulk actions
        document.getElementById('bulkActionBtn')?.addEventListener('click', 
            () => this.showBulkActionModal());
        document.getElementById('executeBulkActionBtn')?.addEventListener('click', 
            () => this.executeBulkAction());
        
        // User management modal
        document.getElementById('saveUserChangesBtn')?.addEventListener('click', 
            () => this.saveUserChanges());
        document.getElementById('deleteUserDocumentsBtn')?.addEventListener('click',
            () => this.deleteUserDocuments());
        document.getElementById('confirmDeleteUserDocumentsBtn')?.addEventListener('click',
            () => this.confirmDeleteUserDocuments());
        
        // Modal controls
        document.getElementById('accessStatusSelect')?.addEventListener('change', 
            () => this.toggleAccessDateTime());
        document.getElementById('fileUploadStatusSelect')?.addEventListener('change', 
            () => this.toggleFileUploadDateTime());
        document.getElementById('bulkActionType')?.addEventListener('change', 
            () => this.toggleBulkActionSettings());
        document.getElementById('bulkStatusSelect')?.addEventListener('change', 
            () => this.toggleBulkDateTime());
        
        // Alert action buttons
        document.querySelectorAll('[data-action]').forEach(btn => {
            btn.addEventListener('click', (e) => {
                const action = e.target.getAttribute('data-action');
                if (action === 'View Users') {
                    this.switchToUsersTab();
                }
            });
        });
        
        // Activity trends time period buttons
        document.getElementById('trend-7days')?.addEventListener('click', 
            () => this.changeTrendPeriod(7));
        document.getElementById('trend-30days')?.addEventListener('click', 
            () => this.changeTrendPeriod(30));
        document.getElementById('trend-90days')?.addEventListener('click', 
            () => this.changeTrendPeriod(90));
        document.getElementById('trend-custom')?.addEventListener('click', 
            () => this.toggleCustomDateRange());
        document.getElementById('tokenWorkspaceTypeFilter')?.addEventListener('change',
            () => this.handleTokenWorkspaceTypeChange());
        document.getElementById('tokenApplyFiltersBtn')?.addEventListener('click',
            () => this.applyTokenFilters());
        document.getElementById('tokenResetFiltersBtn')?.addEventListener('click',
            () => this.resetTokenFilters());
        
        // Custom date range handlers
        document.getElementById('applyCustomRange')?.addEventListener('click', 
            () => this.applyCustomDateRange());
        
        // Export functionality
        document.getElementById('executeExportBtn')?.addEventListener('click', 
            () => this.exportActivityTrends());
        
        // Export modal - show/hide custom date range based on radio selection
        document.querySelectorAll('input[name="exportTimeWindow"]').forEach(radio => {
            radio.addEventListener('change', () => this.toggleExportCustomDateRange());
        });
        
        // Activity Logs event handlers
        document.getElementById('activityLogsSearchInput')?.addEventListener('input', 
            this.debounce(() => this.handleActivityLogsSearchChange(), 300));
        document.getElementById('activityTypeFilterSelect')?.addEventListener('change', 
            () => this.handleActivityLogsFilterChange());
        document.getElementById('activityLogsPerPageSelect')?.addEventListener('change', 
            (e) => this.handleActivityLogsPerPageChange(e));
        document.getElementById('exportActivityLogsBtn')?.addEventListener('click', 
            () => this.exportActivityLogsToCSV());
        document.getElementById('refreshActivityLogsBtn')?.addEventListener('click', 
            () => this.loadActivityLogs());
        document.querySelectorAll('input[name="activityLogsLayoutPreset"]').forEach((presetInput) => {
            presetInput.addEventListener('change', (event) => this.handleActivityLogsLayoutPresetChange(event));
        });
        document.getElementById('activityLogsAutoRefreshToggle')?.addEventListener('change',
            (event) => this.handleActivityLogsAutoRefreshToggle(event));
        document.getElementById('activityLogsAutoRefreshIntervalRange')?.addEventListener('input',
            (event) => this.handleActivityLogsAutoRefreshIntervalChange(event.target.value));
        document.getElementById('activityLogsAutoRefreshIntervalInput')?.addEventListener('input',
            (event) => this.handleActivityLogsAutoRefreshIntervalChange(event.target.value));
        document.querySelectorAll('[data-activity-logs-refresh-preset]').forEach((presetButton) => {
            presetButton.addEventListener('click', () => {
                this.handleActivityLogsAutoRefreshIntervalChange(presetButton.dataset.activityLogsRefreshPreset);
            });
        });
        document.addEventListener('visibilitychange', () => this.handleActivityLogsVisibilityChange());
    }
    
    debounce(func, wait) {
        let timeout;
        return function executedFunction(...args) {
            const later = () => {
                clearTimeout(timeout);
                func(...args);
            };
            clearTimeout(timeout);
            timeout = setTimeout(later, wait);
        };
    }
    
    async loadUsers() {
        this.showLoading(true);
        
        try {
            const params = new URLSearchParams({
                page: this.currentPage,
                per_page: this.usersPerPage,
                search: this.searchTerm,
                access_filter: this.accessFilter
            });
            
            const response = await fetch(`/api/admin/control-center/users?${params}`);
            const data = await response.json();
            
            if (response.ok) {
                this.currentPage = Number(data.pagination?.page || this.currentPage);
                this.renderUsers(data.users);
                this.renderPagination(data.pagination);
            } else {
                this.showError('Failed to load users: ' + (data.error || 'Unknown error'));
            }
        } catch (error) {
            this.showError('Network error: ' + error.message);
        } finally {
            this.showLoading(false);
        }
    }
    
    renderUsers(users) {
        const tbody = document.getElementById('usersTableBody');
        if (!tbody) return;
        
        if (users.length === 0) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="8" class="text-center py-4">
                        <i class="bi bi-people" style="font-size: 2rem; color: var(--bs-secondary);"></i>
                        <div class="mt-2">No users found</div>
                    </td>
                </tr>
            `;
            return;
        }
        
        tbody.innerHTML = users.map(user => {
            const isSelected = this.selectedUsers.has(user.id);
            return `
                <tr>
                    <td>
                        <input type="checkbox" class="form-check-input user-checkbox" 
                               value="${user.id}" ${isSelected ? 'checked' : ''}>
                    </td>
                    <td>
                        <div class="d-flex align-items-center">
                            ${this.renderUserAvatar(user)}
                            <div>
                                <div class="fw-semibold">${this.escapeHtml(user.display_name || 'Unknown User')}</div>
                                <div class="text-muted small">${this.escapeHtml(user.email || '')}</div>
                                <div class="text-muted small">ID: ${user.id}</div>
                            </div>
                        </div>
                    </td>
                    <td>
                        ${this.renderAccessBadge(user.access_status)}
                    </td>
                    <td>
                        ${this.renderFileUploadBadge(user.file_upload_status)}
                    </td>
                    <td>
                        ${this.renderLoginActivity(user.activity.login_metrics)}
                    </td>
                    <td>
                        ${this.renderChatMetrics(user.activity.chat_metrics)}
                    </td>
                    <td>
                        ${this.renderDocumentMetrics(user.activity.document_metrics, user.activity.knowledge_graph)}
                    </td>
                    <td>
                        <button class="btn btn-sm btn-outline-primary" 
                                onclick="controlCenter.showUserModal('${user.id}')">
                            <i class="bi bi-gear"></i> Manage
                        </button>
                    </td>
                </tr>
            `;
        }).join('');
        
        // Bind checkbox events
        tbody.querySelectorAll('.user-checkbox').forEach(checkbox => {
            checkbox.addEventListener('change', (e) => this.handleUserSelection(e));
        });
        
        this.updateBulkActionButton();
    }
    
    renderAccessBadge(status) {
        if (status === 'allow') {
            return '<span class="badge access-allow">Allowed</span>';
        } else if (status === 'deny') {
            return '<span class="badge access-deny">Denied</span>';
        } else if (status.startsWith('deny_until_')) {
            const dateStr = status.substring(11);
            return `<span class="badge access-temporary" title="Until ${this.formatDate(dateStr)}">Temporary</span>`;
        }
        return '<span class="badge bg-secondary">Unknown</span>';
    }
    
    renderFileUploadBadge(status) {
        if (status === 'allow') {
            return '<span class="badge access-allow">Allowed</span>';
        } else if (status === 'deny') {
            return '<span class="badge access-deny">Denied</span>';
        } else if (status.startsWith('deny_until_')) {
            const dateStr = status.substring(11);
            return `<span class="badge access-temporary" title="Until ${this.formatDate(dateStr)}">Temporary</span>`;
        }
        return '<span class="badge bg-secondary">Unknown</span>';
    }
    
    renderUserAvatar(user) {
        if (user.profile_image) {
            return `
                <img src="${this.escapeHtml(user.profile_image)}" alt="${this.escapeHtml(user.display_name || user.email)}" 
                     class="rounded-circle me-2" style="width: 32px; height: 32px; object-fit: cover;">
            `;
        } else {
            // Fallback to initials
            const initials = (user.display_name || user.email || 'U').slice(0, 2).toUpperCase();
            return `
                <div class="bg-secondary rounded-circle d-flex align-items-center justify-content-center me-2" 
                     style="width: 32px; height: 32px;">
                    <span class="text-white fw-bold" style="font-size: 0.8rem;">
                        ${initials}
                    </span>
                </div>
            `;
        }
    }
    
    renderChatMetrics(chatMetrics) {
        const totalConversations = chatMetrics?.total_conversations || 0;
        const totalMessages = chatMetrics?.total_messages || 0;
        const messageSize = chatMetrics?.total_message_size || 0;
        
        return `
            <div class="small">
                <div><strong>Total:</strong> ${totalConversations} convos</div>
                <div><strong>Messages:</strong> ${totalMessages}</div>
                <div class="text-muted">Size: ${this.formatBytes(messageSize)}</div>
            </div>
        `;
    }
    
    // The knowledge graph's storage, and what state the graph is in. Nothing for a workspace
    // that has no graph and stores nothing for one.
    renderKnowledgeGraphMetrics(docMetrics, graph) {
        const graphSize = docMetrics?.knowledge_graph_size || 0;
        if (!graphSize && !graph?.enabled) return '';

        const statusLabels = {
            building: 'building',
            queued: 'waiting for files to be read',
            failed: 'last build failed',
            ready: 'up to date',
            not_built: 'nothing built'
        };
        const details = [graph?.enabled ? 'On' : 'Off'];
        if (graph?.published_version) {
            const publishedDate = graph.published_at ? `, ${new Date(graph.published_at).toLocaleDateString()}` : '';
            details.push(`v${graph.published_version}${publishedDate}`);
        }
        if (statusLabels[graph?.status]) details.push(statusLabels[graph.status]);
        return `
            <div><strong>Knowledge Graph:</strong> ${this.formatBytes(graphSize)}</div>
            <div class="text-muted">${this.escapeHtml(details.join(' · '))}</div>
        `;
    }

    renderDocumentMetrics(docMetrics, graph) {
        const totalDocs = docMetrics?.total_documents || 0;
        const aiSearchSize = docMetrics?.ai_search_size || 0;
        const storageSize = docMetrics?.storage_account_size || 0;
        // Always get enhanced citation setting from app settings, not user data
        const enhancedCitation = (typeof appSettings !== 'undefined' && appSettings.enable_enhanced_citations) || false;
        const personalWorkspace = docMetrics?.personal_workspace_enabled;
        
        let html = `
            <div class="small">
                <div><strong>Total Docs:</strong> ${totalDocs}</div>
                <div><strong>AI Search:</strong> ${this.formatBytes(aiSearchSize)}</div>
        `;
        
        if (enhancedCitation) {
            html += `<div><strong>Storage:</strong> ${this.formatBytes(storageSize)}</div>`;
        }
        html += this.renderKnowledgeGraphMetrics(docMetrics, graph);
        
        const features = [];
        if (personalWorkspace) features.push('Personal');
        if (enhancedCitation) features.push('Enhanced');
        
        if (features.length > 0) {
            html += `<div class="text-muted" style="font-size: 0.75rem;">(${features.join(' + ')})</div>`;
        }
        
        html += '</div>';
        return html;
    }
    
    renderGroupDocumentMetrics(docMetrics) {
        const totalDocs = docMetrics?.total_documents || 0;
        const aiSearchSize = docMetrics?.ai_search_size || 0;
        const storageSize = docMetrics?.storage_account_size || 0;
        // Always get enhanced citation setting from app settings, not user data
        const enhancedCitation = (typeof appSettings !== 'undefined' && appSettings.enable_enhanced_citations) || false;
        
        let html = `
            <div class="small">
                <div><strong>Total Docs:</strong> ${totalDocs}</div>
                <div><strong>AI Search:</strong> ${this.formatBytes(aiSearchSize)}</div>
        `;
        
        if (enhancedCitation) {
            html += `<div><strong>Storage:</strong> ${this.formatBytes(storageSize)}</div>`;
        }
        
        html += '<div class="text-muted" style="font-size: 0.75rem;">(Enhanced)</div>';
        html += '</div>';
        return html;
    }
    
    renderLoginActivity(loginMetrics) {
        const totalLogins = loginMetrics?.total_logins || 0;
        const lastLogin = loginMetrics?.last_login;
        
        let lastLoginFormatted = 'None';
        if (lastLogin) {
            try {
                const date = new Date(lastLogin);
                // Format as MM/DD/YYYY
                lastLoginFormatted = date.toLocaleDateString('en-US', {
                    month: '2-digit',
                    day: '2-digit',
                    year: 'numeric'
                });
            } catch {
                lastLoginFormatted = 'None';
            }
        }
        
        return `
            <div class="small">
                <div><strong>Last Login:</strong> ${lastLoginFormatted}</div>
                <div><strong>Total Logins:</strong> ${totalLogins}</div>
            </div>
        `;
    }
    
    renderPagination(pagination) {
        this.renderManagementPagination(pagination, {
            infoId: 'usersPaginationInfo',
            paginationId: 'usersPagination',
            itemLabel: 'users',
            onPageSelected: (page) => this.goToPage(page)
        });
    }

    renderGroupsPagination(pagination) {
        this.renderManagementPagination(pagination, {
            infoId: 'groupsPaginationInfo',
            paginationId: 'groupsPagination',
            itemLabel: 'groups',
            onPageSelected: (page) => this.goToGroupsPage(page)
        });
    }

    renderPublicWorkspacesPagination(pagination) {
        const totalItems = Number(pagination?.total_items ?? pagination?.total_count ?? 0);
        const publicWorkspaceCount = document.getElementById('publicWorkspaceCount');
        if (publicWorkspaceCount) {
            publicWorkspaceCount.textContent = `${totalItems.toLocaleString()} public workspace${totalItems === 1 ? '' : 's'}`;
        }

        this.renderManagementPagination(pagination, {
            infoId: 'publicWorkspacesPaginationInfo',
            paginationId: 'publicWorkspacesPagination',
            itemLabel: 'public workspaces',
            onPageSelected: (page) => this.goToPublicWorkspacesPage(page)
        });
    }

    renderManagementPagination(pagination, options) {
        const paginationInfo = document.getElementById(options.infoId);
        const paginationNav = document.getElementById(options.paginationId);
        const totalItems = Number(pagination?.total_items ?? pagination?.total_count ?? 0);
        const perPage = Math.max(Number(pagination?.per_page ?? CONTROL_CENTER_MANAGEMENT_DEFAULT_PAGE_SIZE), 1);
        const totalPages = Math.max(Number(pagination?.total_pages ?? 1), 1);
        const currentPage = Math.min(Math.max(Number(pagination?.page ?? 1), 1), totalPages);

        if (paginationInfo) {
            const start = totalItems === 0 ? 0 : ((currentPage - 1) * perPage) + 1;
            const end = totalItems === 0 ? 0 : Math.min(currentPage * perPage, totalItems);
            paginationInfo.textContent = `Showing ${start}-${end} of ${totalItems} ${options.itemLabel}`;
        }

        if (!paginationNav) {
            return;
        }

        paginationNav.replaceChildren();

        const appendPageButton = ({ label, page, disabled = false, active = false, iconClass = null, ariaLabel = null }) => {
            const item = document.createElement('li');
            item.className = `page-item${disabled ? ' disabled' : ''}${active ? ' active' : ''}`;

            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'page-link';
            button.disabled = disabled;
            if (ariaLabel) {
                button.setAttribute('aria-label', ariaLabel);
            }
            if (active) {
                button.setAttribute('aria-current', 'page');
            }

            if (iconClass) {
                const icon = document.createElement('i');
                icon.className = iconClass;
                button.appendChild(icon);
            } else {
                button.textContent = label;
            }

            if (!disabled && !active) {
                button.addEventListener('click', () => options.onPageSelected(page));
            }

            item.appendChild(button);
            paginationNav.appendChild(item);
        };

        const appendEllipsis = () => {
            const item = document.createElement('li');
            item.className = 'page-item disabled';
            const span = document.createElement('span');
            span.className = 'page-link';
            span.textContent = '...';
            item.appendChild(span);
            paginationNav.appendChild(item);
        };

        appendPageButton({
            label: 'Previous',
            page: currentPage - 1,
            disabled: currentPage <= 1,
            iconClass: 'bi bi-chevron-left',
            ariaLabel: 'Previous page'
        });

        const startPage = Math.max(1, currentPage - 2);
        const endPage = Math.min(totalPages, currentPage + 2);

        if (startPage > 1) {
            appendPageButton({ label: '1', page: 1 });
            if (startPage > 2) {
                appendEllipsis();
            }
        }

        for (let page = startPage; page <= endPage; page += 1) {
            appendPageButton({
                label: String(page),
                page,
                active: page === currentPage
            });
        }

        if (endPage < totalPages) {
            if (endPage < totalPages - 1) {
                appendEllipsis();
            }
            appendPageButton({ label: String(totalPages), page: totalPages });
        }

        appendPageButton({
            label: 'Next',
            page: currentPage + 1,
            disabled: currentPage >= totalPages,
            iconClass: 'bi bi-chevron-right',
            ariaLabel: 'Next page'
        });
    }
    
    goToPage(page) {
        this.currentPage = page;
        this.loadUsers();
    }

    goToGroupsPage(page) {
        this.groupPage = page;
        this.loadGroups();
    }

    goToPublicWorkspacesPage(page) {
        this.publicWorkspacePage = page;
        this.loadPublicWorkspaces();
    }
    
    handleSearchChange() {
        this.searchTerm = document.getElementById('userSearchInput')?.value || '';
        this.currentPage = 1;
        this.loadUsers();
    }
    
    handleFilterChange() {
        this.accessFilter = document.getElementById('accessFilterSelect')?.value || 'all';
        this.currentPage = 1;
        this.loadUsers();
    }

    handleUserPerPageChange(event) {
        this.usersPerPage = this.getManagementPageSize(event.target.value, this.usersPerPage);
        this.currentPage = 1;
        this.loadUsers();
    }

    handleGroupSearchChange() {
        this.groupSearchTerm = document.getElementById('groupSearchInput')?.value || '';
        this.groupPage = 1;
        clearTimeout(this.groupSearchTimeout);
        this.groupSearchTimeout = setTimeout(() => this.loadGroups(), 300);
    }

    handleGroupFilterChange() {
        this.groupStatusFilter = document.getElementById('groupStatusFilterSelect')?.value || 'all';
        this.groupPage = 1;
        this.loadGroups();
    }

    handleGroupPerPageChange(event) {
        this.groupsPerPage = this.getManagementPageSize(event.target.value, this.groupsPerPage);
        this.groupPage = 1;
        this.loadGroups();
    }

    handlePublicWorkspaceSearchChange() {
        this.publicWorkspaceSearchTerm = document.getElementById('publicWorkspaceSearchInput')?.value || '';
        this.publicWorkspacePage = 1;
        this.loadPublicWorkspaces();
    }

    handlePublicWorkspaceFilterChange() {
        this.publicWorkspaceStatusFilter = document.getElementById('publicWorkspaceStatusFilterSelect')?.value || 'all';
        this.publicWorkspacePage = 1;
        this.loadPublicWorkspaces();
    }

    handlePublicWorkspacePerPageChange(event) {
        this.publicWorkspacesPerPage = this.getManagementPageSize(event.target.value, this.publicWorkspacesPerPage);
        this.publicWorkspacePage = 1;
        this.loadPublicWorkspaces();
    }

    getManagementPageSize(value, fallback) {
        const pageSize = Number.parseInt(value, 10);
        if (!Number.isInteger(pageSize) || pageSize < 1) {
            return fallback || CONTROL_CENTER_MANAGEMENT_DEFAULT_PAGE_SIZE;
        }

        return Math.min(pageSize, CONTROL_CENTER_MANAGEMENT_MAX_PAGE_SIZE);
    }
    
    handleSelectAll(e) {
        const checkboxes = document.querySelectorAll('.user-checkbox');
        checkboxes.forEach(checkbox => {
            checkbox.checked = e.target.checked;
            if (e.target.checked) {
                this.selectedUsers.add(checkbox.value);
            } else {
                this.selectedUsers.delete(checkbox.value);
            }
        });
        this.updateBulkActionButton();
    }

    handleSelectAllGroups(e) {
        const checkboxes = document.querySelectorAll('.group-checkbox');
        checkboxes.forEach(checkbox => {
            checkbox.checked = e.target.checked;
            if (e.target.checked) {
                this.selectedGroups.add(checkbox.value);
            } else {
                this.selectedGroups.delete(checkbox.value);
            }
        });
        this.updateGroupBulkActionButton();
    }

    handleSelectAllPublicWorkspaces(e) {
        const checkboxes = document.querySelectorAll('.public-workspace-checkbox');
        checkboxes.forEach(checkbox => {
            checkbox.checked = e.target.checked;
            if (e.target.checked) {
                this.selectedPublicWorkspaces.add(checkbox.value);
            } else {
                this.selectedPublicWorkspaces.delete(checkbox.value);
            }
        });
        this.updatePublicWorkspaceBulkActionButton();
    }

    updateVisibleSelectionState(checkboxSelector, selectAllId) {
        const allCheckboxes = document.querySelectorAll(checkboxSelector);
        const checkedCheckboxes = document.querySelectorAll(`${checkboxSelector}:checked`);
        const selectAllCheckbox = document.getElementById(selectAllId);

        if (!selectAllCheckbox) {
            return;
        }

        if (checkedCheckboxes.length === 0) {
            selectAllCheckbox.indeterminate = false;
            selectAllCheckbox.checked = false;
        } else if (checkedCheckboxes.length === allCheckboxes.length) {
            selectAllCheckbox.indeterminate = false;
            selectAllCheckbox.checked = true;
        } else {
            selectAllCheckbox.indeterminate = true;
        }
    }
    
    handleUserSelection(e) {
        if (e.target.checked) {
            this.selectedUsers.add(e.target.value);
        } else {
            this.selectedUsers.delete(e.target.value);
        }
        
        // Update select all checkbox
        const allCheckboxes = document.querySelectorAll('.user-checkbox');
        const checkedCheckboxes = document.querySelectorAll('.user-checkbox:checked');
        const selectAllCheckbox = document.getElementById('selectAllUsers');
        
        if (selectAllCheckbox) {
            if (checkedCheckboxes.length === 0) {
                selectAllCheckbox.indeterminate = false;
                selectAllCheckbox.checked = false;
            } else if (checkedCheckboxes.length === allCheckboxes.length) {
                selectAllCheckbox.indeterminate = false;
                selectAllCheckbox.checked = true;
            } else {
                selectAllCheckbox.indeterminate = true;
            }
        }
        
        this.updateBulkActionButton();
    }
    
    updateBulkActionButton() {
        const bulkActionBtn = document.getElementById('bulkActionBtn');
        if (bulkActionBtn) {
            bulkActionBtn.disabled = this.selectedUsers.size === 0;
        }
        
        const selectedCount = document.getElementById('selectedUserCount');
        if (selectedCount) {
            selectedCount.textContent = this.selectedUsers.size;
        }
    }
    
    updatePublicWorkspaceBulkActionButton() {
        const bulkActionBtn = document.getElementById('bulkPublicWorkspaceActionBtn');
        if (bulkActionBtn) {
            bulkActionBtn.disabled = this.selectedPublicWorkspaces.size === 0;
        }
        
        const selectedCount = document.getElementById('selectedPublicWorkspaceCount');
        if (selectedCount) {
            selectedCount.textContent = this.selectedPublicWorkspaces.size;
        }
    }
    
    updateGroupBulkActionButton() {
        const bulkActionBtn = document.getElementById('bulkGroupActionBtn');
        if (bulkActionBtn) {
            bulkActionBtn.disabled = this.selectedGroups.size === 0;
        }
        
        const selectedCount = document.getElementById('selectedGroupCount');
        if (selectedCount) {
            selectedCount.textContent = this.selectedGroups.size;
        }
    }
    
    async showUserModal(userId) {
        try {
            // Find user data in current page
            const userCheckbox = document.querySelector(`input[value="${userId}"]`);
            if (!userCheckbox) return;
            
            const userRow = userCheckbox.closest('tr');
            const cells = userRow.querySelectorAll('td');
            
            // Extract user info from table row
            const nameCell = cells[1];
            const userName = nameCell.querySelector('.fw-semibold')?.textContent || 'Unknown User';
            const userEmail = nameCell.querySelectorAll('.text-muted')[0]?.textContent || '';
            
            // Extract document count from cell 6 (Document Metrics column)
            const docMetricsCell = cells[6];
            const totalDocsText = docMetricsCell?.querySelector('div > div:first-child')?.textContent || '';
            const docCount = totalDocsText.match(/Total Docs:\s*(\d+)/)?.[1] || '0';
            
            // Extract last login from cell 4 (Login Activity column)
            const loginActivityCell = cells[4];
            const lastLoginText = loginActivityCell?.querySelector('div > div:first-child')?.textContent || '';
            const lastLogin = lastLoginText.replace('Last Login:', '').trim() || 'None';
            
            // Populate modal
            document.getElementById('modalUserName').textContent = userName;
            document.getElementById('modalUserEmail').textContent = userEmail;
            document.getElementById('modalUserDocuments').textContent = `${docCount} docs`;
            document.getElementById('modalUserLastActivity').textContent = lastLogin;
            
            // Set current user
            this.currentUser = { id: userId, name: userName, email: userEmail };
            
            // Reset form
            document.getElementById('accessStatusSelect').value = 'allow';
            document.getElementById('fileUploadStatusSelect').value = 'allow';
            document.getElementById('accessDateTime').value = '';
            document.getElementById('fileUploadDateTime').value = '';
            this.toggleAccessDateTime();
            this.toggleFileUploadDateTime();
            
            // Show modal
            const modal = new bootstrap.Modal(document.getElementById('userManagementModal'));
            modal.show();
            
        } catch (error) {
            this.showError('Failed to load user details');
        }
    }
    
    toggleAccessDateTime() {
        const select = document.getElementById('accessStatusSelect');
        const group = document.getElementById('accessDateTimeGroup');
        if (select && group) {
            group.style.display = select.value === 'deny_until' ? 'block' : 'none';
        }
    }
    
    toggleFileUploadDateTime() {
        const select = document.getElementById('fileUploadStatusSelect');
        const group = document.getElementById('fileUploadDateTimeGroup');
        if (select && group) {
            group.style.display = select.value === 'deny_until' ? 'block' : 'none';
        }
    }
    
    deleteUserDocuments() {
        if (!this.currentUser) {
            this.showError('No user selected');
            return;
        }
        
        // Clear previous reason and show confirmation modal
        document.getElementById('deleteUserDocumentsReason').value = '';
        const deleteModal = new bootstrap.Modal(document.getElementById('deleteUserDocumentsModal'));
        deleteModal.show();
    }
    
    async confirmDeleteUserDocuments() {
        if (!this.currentUser) {
            this.showError('No user selected');
            return;
        }
        
        const reason = document.getElementById('deleteUserDocumentsReason').value.trim();
        const confirmBtn = document.getElementById('confirmDeleteUserDocumentsBtn');
        
        if (!reason) {
            this.showError('Please provide a reason for deleting this user\'s documents');
            return;
        }
        
        // Disable button during request
        confirmBtn.disabled = true;
        confirmBtn.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Submitting...';
        
        try {
            const response = await fetch(`/api/admin/control-center/users/${this.currentUser.id}/delete-documents`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ reason })
            });
            
            const data = await response.json();
            
            if (!response.ok) {
                throw new Error(data.error || 'Failed to create document deletion request');
            }
            
            // Close both modals
            bootstrap.Modal.getInstance(document.getElementById('deleteUserDocumentsModal')).hide();
            bootstrap.Modal.getInstance(document.getElementById('userManagementModal')).hide();
            
            this.showSuccess('Document deletion request created successfully. It requires approval from another admin.');
            
            // Refresh user list
            this.loadUsers();
            
        } catch (error) {
            this.showError(error.message);
        } finally {
            confirmBtn.disabled = false;
            confirmBtn.innerHTML = '<i class="bi bi-trash me-1"></i>Submit Request';
        }
    }
    
    async saveUserChanges() {
        if (!this.currentUser) return;
        
        this.showLoading(true);
        
        try {
            const accessStatus = document.getElementById('accessStatusSelect').value;
            const fileUploadStatus = document.getElementById('fileUploadStatusSelect').value;
            
            // Update access control
            let accessDateTime = null;
            if (accessStatus === 'deny_until') {
                const dateTimeInput = document.getElementById('accessDateTime').value;
                if (dateTimeInput) {
                    accessDateTime = new Date(dateTimeInput).toISOString();
                }
            }
            
            const accessResponse = await fetch(`/api/admin/control-center/users/${this.currentUser.id}/access`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    status: accessStatus === 'deny_until' ? 'deny' : accessStatus,
                    datetime_to_allow: accessDateTime
                })
            });
            
            if (!accessResponse.ok) {
                const errorData = await accessResponse.json();
                throw new Error(errorData.error || 'Failed to update access');
            }
            
            // Update file upload permissions
            let fileUploadDateTime = null;
            if (fileUploadStatus === 'deny_until') {
                const dateTimeInput = document.getElementById('fileUploadDateTime').value;
                if (dateTimeInput) {
                    fileUploadDateTime = new Date(dateTimeInput).toISOString();
                }
            }
            
            const fileUploadResponse = await fetch(`/api/admin/control-center/users/${this.currentUser.id}/file-uploads`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    status: fileUploadStatus === 'deny_until' ? 'deny' : fileUploadStatus,
                    datetime_to_allow: fileUploadDateTime
                })
            });
            
            if (!fileUploadResponse.ok) {
                const errorData = await fileUploadResponse.json();
                throw new Error(errorData.error || 'Failed to update file upload permissions');
            }
            
            // Close modal and refresh
            bootstrap.Modal.getInstance(document.getElementById('userManagementModal')).hide();
            this.showSuccess('User settings updated successfully');
            this.loadUsers();
            
        } catch (error) {
            this.showError(error.message);
        } finally {
            this.showLoading(false);
        }
    }
    
    showBulkActionModal() {
        if (this.selectedUsers.size === 0) return;
        
        // Reset form
        document.getElementById('bulkActionType').value = '';
        document.getElementById('bulkStatusSelect').value = 'allow';
        document.getElementById('bulkDateTime').value = '';
        this.toggleBulkActionSettings();
        this.toggleBulkDateTime();
        
        const modal = new bootstrap.Modal(document.getElementById('bulkActionModal'));
        modal.show();
    }
    
    toggleBulkActionSettings() {
        const actionType = document.getElementById('bulkActionType').value;
        const settingsGroup = document.getElementById('bulkActionSettings');
        if (settingsGroup) {
            settingsGroup.style.display = actionType ? 'block' : 'none';
        }
    }
    
    toggleBulkDateTime() {
        const select = document.getElementById('bulkStatusSelect');
        const group = document.getElementById('bulkDateTimeGroup');
        if (select && group) {
            group.style.display = select.value === 'deny_until' ? 'block' : 'none';
        }
    }
    
    async executeBulkAction() {
        const actionType = document.getElementById('bulkActionType').value;
        const status = document.getElementById('bulkStatusSelect').value;
        
        if (!actionType || this.selectedUsers.size === 0) return;
        
        this.showLoading(true);
        
        try {
            let datetimeToAllow = null;
            if (status === 'deny_until') {
                const dateTimeInput = document.getElementById('bulkDateTime').value;
                if (dateTimeInput) {
                    datetimeToAllow = new Date(dateTimeInput).toISOString();
                }
            }
            
            const response = await fetch('/api/admin/control-center/users/bulk-action', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    user_ids: Array.from(this.selectedUsers),
                    action_type: actionType,
                    settings: {
                        status: status === 'deny_until' ? 'deny' : status,
                        datetime_to_allow: datetimeToAllow
                    }
                })
            });
            
            const data = await response.json();
            
            if (response.ok) {
                bootstrap.Modal.getInstance(document.getElementById('bulkActionModal')).hide();
                this.showSuccess(data.message);
                this.selectedUsers.clear();
                this.loadUsers();
            } else {
                throw new Error(data.error || 'Bulk action failed');
            }
            
        } catch (error) {
            this.showError(error.message);
        } finally {
            this.showLoading(false);
        }
    }
    
    switchToUsersTab() {
        const usersTab = document.getElementById('users-tab');
        if (usersTab) {
            usersTab.click();
        }
    }
    
    async refreshStats() {
        // Reload the page to refresh statistics
        window.location.reload();
    }
    
    async exportUsersToCSV() {
        try {
            // Show loading state
            const exportBtn = document.getElementById('exportUsersBtn');
            exportBtn.disabled = true;
            exportBtn.innerHTML = '<i class="bi bi-hourglass-split me-1"></i>Exporting...';
            
            // Get all users data (not just current page)
            const response = await fetch('/api/admin/control-center/users?all=true');
            if (!response.ok) {
                throw new Error(`Failed to fetch users: ${response.status}`);
            }
            
            const data = await response.json();
            if (!data.success) {
                throw new Error(data.message || 'Failed to fetch users');
            }
            
            // Convert users data to CSV
            const csvContent = this.convertUsersToCSV(data.users);
            
            // Create and download CSV file
            const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
            const link = document.createElement('a');
            const url = URL.createObjectURL(blob);
            link.setAttribute('href', url);
            
            // Generate filename with current date
            const now = new Date();
            const dateStr = now.toISOString().split('T')[0]; // YYYY-MM-DD format
            link.setAttribute('download', `users_export_${dateStr}.csv`);
            
            // Trigger download
            link.style.visibility = 'hidden';
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            
            this.showSuccess(`Successfully exported ${data.users.length} users to CSV`);
            
        } catch (error) {
            console.error('Export error:', error);
            this.showError(`Export failed: ${error.message}`);
        } finally {
            // Restore button state
            const exportBtn = document.getElementById('exportUsersBtn');
            exportBtn.disabled = false;
            exportBtn.innerHTML = '<i class="bi bi-download me-1"></i>Export';
        }
    }
    
    convertUsersToCSV(users) {
        if (!users || users.length === 0) {
            return 'No users to export';
        }
        
        // Define CSV headers
        const headers = [
            'Name',
            'Email', 
            'Access Status',
            'File Upload Status',
            'Last Login',
            'Total Logins',
            'Total Conversations',
            'Total Messages',
            'Total Documents',
            'AI Search Size (MB)'
        ];
        
        // Add enhanced citations column if enabled
        const enhancedCitationsEnabled = (typeof appSettings !== 'undefined' && appSettings.enable_enhanced_citations) || false;
        if (enhancedCitationsEnabled) {
            headers.push('Storage Account Size (MB)');
        }
        headers.push('Knowledge Graph Size (MB)');
        
        // Convert users to CSV rows
        const csvRows = [headers.join(',')];
        
        users.forEach(user => {
            const activity = user.activity || {};
            const loginMetrics = activity.login_metrics || {};
            const chatMetrics = activity.chat_metrics || {};
            const docMetrics = activity.document_metrics || {};
            
            const row = [
                this.escapeCSVField(user.display_name || ''),
                this.escapeCSVField(user.email || user.mail || ''),
                this.escapeCSVField(user.access_status || ''),
                this.escapeCSVField(user.file_upload_status || ''),
                this.escapeCSVField(loginMetrics.last_login || 'Never'),
                loginMetrics.total_logins || 0,
                chatMetrics.total_conversations || 0,
                chatMetrics.total_messages || 0,
                docMetrics.total_documents || 0,
                this.formatBytesForCSV(docMetrics.ai_search_size || 0)
            ];
            
            // Add storage account size if enhanced citations is enabled
            if (enhancedCitationsEnabled) {
                row.push(this.formatBytesForCSV(docMetrics.storage_account_size || 0));
            }
            row.push(this.formatBytesForCSV(docMetrics.knowledge_graph_size || 0));
            
            csvRows.push(row.join(','));
        });
        
        return csvRows.join('\n');
    }
    
    escapeCSVField(field) {
        if (field === null || field === undefined) {
            return '';
        }
        
        const stringField = String(field);
        
        // If field contains comma, quote, or newline, wrap in quotes and escape quotes
        if (stringField.includes(',') || stringField.includes('"') || stringField.includes('\n')) {
            return '"' + stringField.replace(/"/g, '""') + '"';
        }
        
        return stringField;
    }
    
    formatBytesForCSV(bytes) {
        if (!bytes || bytes === 0) return '0';
        
        // Convert to MB and round to 2 decimal places
        const mb = bytes / (1024 * 1024);
        return Math.round(mb * 100) / 100;
    }

    convertGroupsToCSV(groups) {
        if (!groups || groups.length === 0) {
            return 'No groups to export';
        }
        
        // Define CSV headers
        const headers = [
            'Group Name',
            'Description',
            'Owner Name', 
            'Owner Email',
            'Member Count',
            'Status',
            'Total Documents',
            'Token Total',
            'AI Search Size (MB)',
            'Storage Account Size (MB)',
            'Knowledge Graph Size (MB)',
            'Group ID'
        ];
        
        // Convert groups to CSV rows
        const csvRows = [headers.join(',')];
        
        groups.forEach(group => {
            const activity = group.activity || {};
            const docMetrics = activity.document_metrics || {};
            const ownerName = group.owner?.displayName || group.owner?.display_name || 'Unknown';
            const ownerEmail = group.owner?.email || '';
            
            const row = [
                this.escapeCSVField(group.name || ''),
                this.escapeCSVField(group.description || ''),
                this.escapeCSVField(ownerName),
                this.escapeCSVField(ownerEmail),
                group.member_count || 0,
                'Active',
                docMetrics.total_documents || 0,
                this.getGroupTokenTotal(group),
                this.formatBytesForCSV(docMetrics.ai_search_size || 0),
                this.formatBytesForCSV(docMetrics.storage_account_size || 0),
                this.formatBytesForCSV(docMetrics.knowledge_graph_size || 0),
                this.escapeCSVField(group.id || '')
            ];
            
            csvRows.push(row.join(','));
        });
        
        return csvRows.join('\n');
    }

    convertPublicWorkspacesToCSV(workspaces) {
        if (!workspaces || workspaces.length === 0) {
            return 'No public workspaces to export';
        }
        
        // Define CSV headers
        const headers = [
            'Workspace Name',
            'Description',
            'Owner Name', 
            'Owner Email',
            'Member Count',
            'Status',
            'Total Documents',
            'AI Search Size (MB)',
            'Storage Account Size (MB)',
            'Knowledge Graph Size (MB)',
            'Workspace ID'
        ];
        
        // Convert workspaces to CSV rows
        const csvRows = [headers.join(',')];
        
        workspaces.forEach(workspace => {
            const activity = workspace.activity || {};
            const docMetrics = activity.document_metrics || {};
            const ownerName = workspace.owner?.displayName || workspace.owner?.display_name || workspace.owner_name || 'Unknown';
            const ownerEmail = workspace.owner?.email || workspace.owner_email || '';
            
            const row = [
                this.escapeCSVField(workspace.name || ''),
                this.escapeCSVField(workspace.description || ''),
                this.escapeCSVField(ownerName),
                this.escapeCSVField(ownerEmail),
                workspace.member_count || 0,
                'Active',
                docMetrics.total_documents || 0,
                this.formatBytesForCSV(docMetrics.ai_search_size || 0),
                this.formatBytesForCSV(docMetrics.storage_account_size || 0),
                this.formatBytesForCSV(docMetrics.knowledge_graph_size || 0),
                this.escapeCSVField(workspace.id || '')
            ];
            
            csvRows.push(row.join(','));
        });
        
        return csvRows.join('\n');
    }
    
    showLoading(show) {
        const overlay = document.getElementById('loadingOverlay');
        if (overlay) {
            overlay.classList.toggle('d-none', !show);
        }
    }
    
    showSuccess(message) {
        this.showToast(message, 'success');
    }
    
    showError(message) {
        this.showToast(message, 'danger');
    }
    
    showToast(message, type = 'info') {
        // Toasts always render text; callers use "\n" for line breaks instead of markup.
        const toastElement = document.createElement('div');
        toastElement.className = `toast align-items-center text-bg-${String(type).replace(/[^a-z-]/gi, '')} border-0`;
        toastElement.setAttribute('role', 'alert');
        toastElement.setAttribute('aria-live', 'assertive');
        toastElement.setAttribute('aria-atomic', 'true');

        const toastLayout = document.createElement('div');
        toastLayout.className = 'd-flex';
        const toastBody = document.createElement('div');
        toastBody.className = 'toast-body';
        toastBody.style.whiteSpace = 'pre-line';
        toastBody.textContent = String(message ?? '');
        const closeButton = document.createElement('button');
        closeButton.type = 'button';
        closeButton.className = 'btn-close btn-close-white me-2 m-auto';
        closeButton.setAttribute('data-bs-dismiss', 'toast');
        closeButton.setAttribute('aria-label', 'Close');
        toastLayout.append(toastBody, closeButton);
        toastElement.append(toastLayout);
        
        // Get or create toast container
        let toastContainer = document.getElementById('toastContainer');
        if (!toastContainer) {
            toastContainer = document.createElement('div');
            toastContainer.id = 'toastContainer';
            toastContainer.className = 'toast-container position-fixed top-0 end-0 p-3';
            toastContainer.style.zIndex = '11000';
            document.body.appendChild(toastContainer);
        }
        
        // Add and show the toast
        toastContainer.appendChild(toastElement);
        const toast = new bootstrap.Toast(toastElement);
        toast.show();
        
        // Remove toast element after it's hidden
        toastElement.addEventListener('hidden.bs.toast', () => {
            toastElement.remove();
        });
    }
    
    escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }
    
    formatDate(dateString) {
        if (!dateString) return 'Never';
        try {
            return new Date(dateString).toLocaleDateString();
        } catch {
            return 'Invalid date';
        }
    }
    
    formatBytes(bytes) {
        if (bytes === 0) return '0 B';
        const k = 1024;
        const sizes = ['B', 'KB', 'MB', 'GB'];
        const i = Math.floor(Math.log(bytes) / Math.log(k));
        return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
    }

    getDefaultTokenFilters() {
        return {
            userId: 'all',
            workspaceType: 'all',
            groupId: 'all',
            publicWorkspaceId: 'all',
            model: 'all',
            tokenType: 'all'
        };
    }

    getTokenFilterRequestPayload() {
        const tokenFilterMap = {
            user_id: this.tokenFilters.userId,
            workspace_type: this.tokenFilters.workspaceType,
            group_id: this.tokenFilters.groupId,
            public_workspace_id: this.tokenFilters.publicWorkspaceId,
            model: this.tokenFilters.model,
            token_type: this.tokenFilters.tokenType
        };

        return Object.fromEntries(
            Object.entries(tokenFilterMap).filter(([, value]) => value && value !== 'all')
        );
    }

    populateTokenFilterSelect(selectId, options, defaultLabel, valueKey = 'value', labelKey = 'label') {
        const select = document.getElementById(selectId);
        if (!select) {
            return;
        }

        const optionMarkup = (options || []).map(option => {
            const value = option[valueKey] ?? '';
            const label = option[labelKey] ?? value;
            return `<option value="${this.escapeHtml(String(value))}">${this.escapeHtml(String(label))}</option>`;
        }).join('');

        select.innerHTML = `<option value="all">${this.escapeHtml(defaultLabel)}</option>${optionMarkup}`;
    }

    setTokenFilterControlValues() {
        const controlValues = {
            tokenUserFilter: this.tokenFilters.userId,
            tokenWorkspaceTypeFilter: this.tokenFilters.workspaceType,
            tokenGroupFilter: this.tokenFilters.groupId,
            tokenPublicWorkspaceFilter: this.tokenFilters.publicWorkspaceId,
            tokenModelFilter: this.tokenFilters.model,
            tokenTypeFilter: this.tokenFilters.tokenType
        };

        Object.entries(controlValues).forEach(([controlId, value]) => {
            const select = document.getElementById(controlId);
            if (!select) {
                return;
            }

            const optionExists = Array.from(select.options).some(option => option.value === value);
            select.value = optionExists ? value : 'all';
        });

        this.handleTokenWorkspaceTypeChange(false);
    }

    async loadTokenFilterOptions() {
        try {
            const response = await fetch('/api/admin/control-center/token-filters');
            const data = await response.json();

            if (!response.ok) {
                throw new Error(data.error || 'Failed to load token filter options');
            }

            const filters = data.filters || {};
            this.populateTokenFilterSelect('tokenUserFilter', filters.users, 'All users', 'id', 'label');
            this.populateTokenFilterSelect('tokenWorkspaceTypeFilter', filters.workspace_types, 'All workspaces');
            this.populateTokenFilterSelect('tokenGroupFilter', filters.groups, 'All groups', 'id', 'name');
            this.populateTokenFilterSelect('tokenPublicWorkspaceFilter', filters.public_workspaces, 'All public workspaces', 'id', 'name');
            this.populateTokenFilterSelect('tokenModelFilter', filters.models, 'All models');
            this.populateTokenFilterSelect('tokenTypeFilter', filters.token_types, 'All token types');
            this.setTokenFilterControlValues();
        } catch (error) {
            console.error('Failed to load token filter options:', error);
            showToast('Failed to load token filter options.', 'warning');
        }
    }

    handleTokenWorkspaceTypeChange(clearDependentFilters = true) {
        const workspaceTypeSelect = document.getElementById('tokenWorkspaceTypeFilter');
        const groupContainer = document.getElementById('tokenGroupFilterContainer');
        const publicWorkspaceContainer = document.getElementById('tokenPublicWorkspaceFilterContainer');
        const groupSelect = document.getElementById('tokenGroupFilter');
        const publicWorkspaceSelect = document.getElementById('tokenPublicWorkspaceFilter');
        const workspaceType = workspaceTypeSelect ? workspaceTypeSelect.value : 'all';

        if (groupContainer) {
            groupContainer.classList.toggle('d-none', workspaceType !== 'group');
        }
        if (publicWorkspaceContainer) {
            publicWorkspaceContainer.classList.toggle('d-none', workspaceType !== 'public');
        }

        if (clearDependentFilters) {
            if (workspaceType !== 'group' && groupSelect) {
                groupSelect.value = 'all';
            }
            if (workspaceType !== 'public' && publicWorkspaceSelect) {
                publicWorkspaceSelect.value = 'all';
            }
        }
    }

    syncTokenFiltersFromControls() {
        const nextFilters = this.getDefaultTokenFilters();
        nextFilters.userId = document.getElementById('tokenUserFilter')?.value || 'all';
        nextFilters.workspaceType = document.getElementById('tokenWorkspaceTypeFilter')?.value || 'all';
        nextFilters.groupId = document.getElementById('tokenGroupFilter')?.value || 'all';
        nextFilters.publicWorkspaceId = document.getElementById('tokenPublicWorkspaceFilter')?.value || 'all';
        nextFilters.model = document.getElementById('tokenModelFilter')?.value || 'all';
        nextFilters.tokenType = document.getElementById('tokenTypeFilter')?.value || 'all';

        if (nextFilters.workspaceType !== 'group') {
            nextFilters.groupId = 'all';
        }
        if (nextFilters.workspaceType !== 'public') {
            nextFilters.publicWorkspaceId = 'all';
        }

        this.tokenFilters = nextFilters;
        this.setTokenFilterControlValues();
    }

    applyTokenFilters() {
        this.syncTokenFiltersFromControls();
        this.loadActivityTrends();
    }

    resetTokenFilters() {
        this.tokenFilters = this.getDefaultTokenFilters();
        this.setTokenFilterControlValues();
        this.loadActivityTrends();
    }
    
    // Activity Trends Methods
    async loadActivityTrends() {
        try {
            if (appSettings?.enable_debug_logging) {
                console.log('🔍 [Frontend Debug] Loading activity trends for', this.currentTrendDays, 'days');
            }
            
            const params = new URLSearchParams({
                days: this.currentTrendDays
            });

            if (this.customStartDate && this.customEndDate) {
                params.append('start_date', this.customStartDate);
                params.append('end_date', this.customEndDate);
            }

            Object.entries(this.getTokenFilterRequestPayload()).forEach(([key, value]) => {
                params.append(key, value);
            });

            const apiUrl = `/api/admin/control-center/activity-trends?${params.toString()}`;
            
            const response = await fetch(apiUrl);
            if (appSettings?.enable_debug_logging) {
                console.log('🔍 [Frontend Debug] API response status:', response.status);
            }
            
            const data = await response.json();
            if (appSettings?.enable_debug_logging) {
                console.log('🔍 [Frontend Debug] API response data:', data);
            }
            
            if (response.ok) {
                if (appSettings?.enable_debug_logging) {
                    console.log('🔍 [Frontend Debug] Activity data received:', data.activity_data);
                }
                // Render all four charts
                this.renderLoginsChart(data.activity_data);
                this.renderChatsChart(data.activity_data);
                this.renderDocumentsChart(data.activity_data);  // Now renders both personal and group
                this.renderTokensChart(data.activity_data);
                // Ensure main loading overlay is hidden after all charts are created
                this.showLoading(false);
            } else {
                console.error('❌ [Frontend Debug] API error:', data.error);
                this.showAllChartsError();
                // Ensure main loading overlay is hidden on API error
                this.showLoading(false);
            }
        } catch (error) {
            console.error('❌ [Frontend Debug] Exception loading activity trends:', error);
            this.showAllChartsError();
            // Ensure main loading overlay is hidden on error
            this.showLoading(false);
        }
    }
    
    renderLoginsChart(activityData) {
        if (appSettings?.enable_debug_logging) {
            console.log('🔍 [Frontend Debug] Rendering logins chart with data:', activityData.logins);
        }
        this.renderSingleChart('loginsChart', 'logins', activityData.logins, {
            label: 'Logins',
            backgroundColor: 'rgba(255, 193, 7, 0.2)',
            borderColor: '#ffc107'
        });
    }
    
    renderChatsChart(activityData) {
        if (appSettings?.enable_debug_logging) {
            console.log('🔍 [Frontend Debug] Rendering chats chart with data:', activityData);
        }
        
        // Check if Chart.js is available
        if (typeof Chart === 'undefined') {
            console.error(`❌ [Frontend Debug] Chart.js is not loaded. Cannot render chats chart.`);
            this.showChartError('chatsChart', 'chats');
            return;
        }
        
        const canvas = document.getElementById('chatsChart');
        if (!canvas) {
            console.error(`❌ [Frontend Debug] Chart canvas element chatsChart not found`);
            return;
        }
        
        const ctx = canvas.getContext('2d');
        if (!ctx) {
            console.error(`❌ [Frontend Debug] Could not get 2D context from chatsChart canvas`);
            return;
        }
        
        // Show canvas
        canvas.style.display = 'block';
        
        // Destroy existing chart if it exists
        if (this.chatsChart) {
            this.chatsChart.destroy();
        }
        
        // Get data for created and deleted chats
        const createdData = activityData.chats_created || {};
        const deletedData = activityData.chats_deleted || {};
        const allDates = [...new Set([...Object.keys(createdData), ...Object.keys(deletedData)])].sort();
        
        const labels = allDates.map(date => {
            const dateObj = parseDateKey(date);
            return dateObj
                ? dateObj.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
                : date;
        });
        
        const createdValues = allDates.map(date => createdData[date] || 0);
        const deletedValues = allDates.map(date => deletedData[date] || 0);
        
        const datasets = [
            {
                label: 'New Chats',
                data: createdValues,
                borderColor: '#0d6efd',
                backgroundColor: 'rgba(13, 110, 253, 0.1)',
                borderWidth: 2,
                fill: true,
                tension: 0.4,
                type: 'line'
            },
            {
                label: 'Deleted Chats',
                data: deletedValues,
                backgroundColor: 'rgba(220, 53, 69, 0.7)',
                borderColor: '#dc3545',
                borderWidth: 1,
                type: 'bar'
            }
        ];
        
        this.chatsChart = new Chart(ctx, {
            type: 'bar',
            data: {
                labels: labels,
                datasets: datasets
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: {
                        display: true,
                        position: 'top',
                        labels: {
                            usePointStyle: true,
                            padding: 15
                        }
                    }
                },
                scales: {
                    x: {
                        display: true,
                        grid: { display: false }
                    },
                    y: {
                        display: true,
                        beginAtZero: true,
                        grid: { color: 'rgba(0, 0, 0, 0.1)' },
                        ticks: { precision: 0 }
                    }
                }
            }
        });
    }
    
    renderDocumentsChart(activityData) {
        if (appSettings?.enable_debug_logging) {
            console.log('🔍 [Frontend Debug] Rendering documents chart with creation/deletion data');
            console.log('🔍 [Frontend Debug] Personal created:', activityData.personal_documents_created);
            console.log('🔍 [Frontend Debug] Personal deleted:', activityData.personal_documents_deleted);
            console.log('🔍 [Frontend Debug] Group created:', activityData.group_documents_created);
            console.log('🔍 [Frontend Debug] Group deleted:', activityData.group_documents_deleted);
            console.log('🔍 [Frontend Debug] Public created:', activityData.public_documents_created);
            console.log('🔍 [Frontend Debug] Public deleted:', activityData.public_documents_deleted);
        }
        
        // Render combined chart with creations (lines) and deletions (bars)
        this.renderCombinedDocumentsChart('documentsChart', {
            personal_created: activityData.personal_documents_created || {},
            personal_deleted: activityData.personal_documents_deleted || {},
            group_created: activityData.group_documents_created || {},
            group_deleted: activityData.group_documents_deleted || {},
            public_created: activityData.public_documents_created || {},
            public_deleted: activityData.public_documents_deleted || {}
        });
    }
    
    renderCombinedDocumentsChart(canvasId, documentsData) {
        // Check if Chart.js is available
        if (typeof Chart === 'undefined') {
            console.error(`❌ [Frontend Debug] Chart.js is not loaded. Cannot render documents chart.`);
            this.showChartError(canvasId, 'documents');
            return;
        }
        
        const canvas = document.getElementById(canvasId);
        if (!canvas) {
            console.error(`❌ [Frontend Debug] Chart canvas element ${canvasId} not found`);
            return;
        }
        
        const ctx = canvas.getContext('2d');
        if (!ctx) {
            console.error(`❌ [Frontend Debug] Could not get 2D context from ${canvasId} canvas`);
            return;
        }
        
        console.log(`✅ [Frontend Debug] Chart.js loaded, ${canvasId} canvas found, context ready`);
        
        // Show canvas
        canvas.style.display = 'block';
        console.log(`🔍 [Frontend Debug] ${canvasId} canvas displayed`);
        
        // Destroy existing chart if it exists
        if (this.documentsChart) {
            console.log(`🔍 [Frontend Debug] Destroying existing documents chart`);
            this.documentsChart.destroy();
        }
        
        // Prepare data for Chart.js - get all unique dates and sort them
        const allDates = [...new Set([
            ...Object.keys(documentsData.personal_created || {}),
            ...Object.keys(documentsData.personal_deleted || {}),
            ...Object.keys(documentsData.group_created || {}),
            ...Object.keys(documentsData.group_deleted || {}),
            ...Object.keys(documentsData.public_created || {}),
            ...Object.keys(documentsData.public_deleted || {})
        ])].sort();
        
        console.log(`🔍 [Frontend Debug] Documents date range:`, allDates);
        
        const labels = allDates.map(date => {
            const dateObj = parseDateKey(date);
            return dateObj
                ? dateObj.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
                : date;
        });
        
        // Prepare datasets - lines for creations, bars for deletions
        const personalCreated = allDates.map(date => (documentsData.personal_created || {})[date] || 0);
        const personalDeleted = allDates.map(date => (documentsData.personal_deleted || {})[date] || 0);
        const groupCreated = allDates.map(date => (documentsData.group_created || {})[date] || 0);
        const groupDeleted = allDates.map(date => (documentsData.group_deleted || {})[date] || 0);
        const publicCreated = allDates.map(date => (documentsData.public_created || {})[date] || 0);
        const publicDeleted = allDates.map(date => (documentsData.public_deleted || {})[date] || 0);
        
        console.log(`🔍 [Frontend Debug] Personal created:`, personalCreated);
        console.log(`🔍 [Frontend Debug] Personal deleted:`, personalDeleted);
        console.log(`🔍 [Frontend Debug] Group created:`, groupCreated);
        console.log(`🔍 [Frontend Debug] Group deleted:`, groupDeleted);
        console.log(`🔍 [Frontend Debug] Public created:`, publicCreated);
        console.log(`🔍 [Frontend Debug] Public deleted:`, publicDeleted);
        
        const datasets = [
            // Lines for new documents
            {
                label: 'Personal (New)',
                data: personalCreated,
                borderColor: '#90EE90',
                backgroundColor: 'rgba(144, 238, 144, 0.1)',
                borderWidth: 2,
                fill: true,
                tension: 0.4,
                type: 'line'
            },
            {
                label: 'Group (New)',
                data: groupCreated,
                borderColor: '#228B22',
                backgroundColor: 'rgba(34, 139, 34, 0.1)',
                borderWidth: 2,
                fill: true,
                tension: 0.4,
                type: 'line'
            },
            {
                label: 'Public (New)',
                data: publicCreated,
                borderColor: '#006400',
                backgroundColor: 'rgba(0, 100, 0, 0.1)',
                borderWidth: 2,
                fill: true,
                tension: 0.4,
                type: 'line'
            },
            // Bars for deleted documents
            {
                label: 'Personal (Deleted)',
                data: personalDeleted,
                backgroundColor: 'rgba(255, 182, 193, 0.7)',
                borderColor: '#FFB6C1',
                borderWidth: 1,
                type: 'bar'
            },
            {
                label: 'Group (Deleted)',
                data: groupDeleted,
                backgroundColor: 'rgba(220, 53, 69, 0.7)',
                borderColor: '#dc3545',
                borderWidth: 1,
                type: 'bar'
            },
            {
                label: 'Public (Deleted)',
                data: publicDeleted,
                backgroundColor: 'rgba(139, 0, 0, 0.7)',
                borderColor: '#8B0000',
                borderWidth: 1,
                type: 'bar'
            }
        ];
        
        console.log(`🔍 [Frontend Debug] Documents datasets prepared:`, datasets);
        
        // Create new chart
        try {
            this.documentsChart = new Chart(ctx, {
                type: 'bar',
                data: {
                    labels: labels,
                    datasets: datasets
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: {
                            display: true,
                            position: 'top',
                            labels: {
                                usePointStyle: true,
                                padding: 10,
                                font: { size: 10 }
                            }
                        },
                        tooltip: {
                            mode: 'index',
                            intersect: false,
                            callbacks: {
                                title: function(context) {
                                    const dataIndex = context[0].dataIndex;
                                    const dateStr = allDates[dataIndex];
                                    const date = parseDateKey(dateStr);
                                    if (!date) {
                                        return dateStr;
                                    }
                                    return date.toLocaleDateString('en-US', { 
                                        weekday: 'long', 
                                        year: 'numeric', 
                                        month: 'long', 
                                        day: 'numeric' 
                                    });
                                }
                            }
                        }
                    },
                    scales: {
                        x: {
                            display: true,
                            grid: {
                                display: false
                            }
                        },
                        y: {
                            display: true,
                            beginAtZero: true,
                            grid: {
                                color: 'rgba(0, 0, 0, 0.1)'
                            },
                            ticks: {
                                precision: 0
                            }
                        }
                    },
                    interaction: {
                        intersect: false,
                        mode: 'index'
                    }
                }
            });
            
            console.log(`✅ [Frontend Debug] Documents chart created successfully`);
            
        } catch (error) {
            console.error(`❌ [Frontend Debug] Error creating documents chart:`, error);
            this.showChartError(canvasId, 'documents');
        }
    }

    renderTokensChart(activityData) {
        if (appSettings?.enable_debug_logging) {
            console.log('🔍 [Frontend Debug] Rendering tokens chart with data:', activityData.tokens);
        }
        
        // Render combined chart with embedding, chat, and web search tokens
        this.renderCombinedTokensChart('tokensChart', activityData.tokens || {});
    }

    renderCombinedTokensChart(canvasId, tokensData) {
        // Check if Chart.js is available
        if (typeof Chart === 'undefined') {
            console.error(`❌ [Frontend Debug] Chart.js is not loaded. Cannot render tokens chart.`);
            this.showChartError(canvasId, 'tokens');
            return;
        }
        
        const canvas = document.getElementById(canvasId);
        if (!canvas) {
            console.error(`❌ [Frontend Debug] Chart canvas element ${canvasId} not found`);
            return;
        }
        
        const ctx = canvas.getContext('2d');
        if (!ctx) {
            console.error(`❌ [Frontend Debug] Could not get 2D context from ${canvasId} canvas`);
            return;
        }
        
        // Show canvas
        canvas.style.display = 'block';
        
        // Destroy existing chart if it exists
        if (this.tokensChart) {
            if (appSettings?.enable_debug_logging) {
                console.log('🔍 [Frontend Debug] Destroying existing tokens chart');
            }
            this.tokensChart.destroy();
        }
        
        // Prepare data from tokens object (format: { "YYYY-MM-DD": { "embedding": count, "chat": count, "web_search": count } })
        const allDates = Object.keys(tokensData).sort();
        if (appSettings?.enable_debug_logging) {
            console.log('🔍 [Frontend Debug] Token dates:', allDates);
        }
        
        // Format labels for display
        const labels = allDates.map(dateStr => {
            const date = parseDateKey(dateStr);
            return date
                ? date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
                : dateStr;
        });
        
        // Extract embedding, chat, and web search token counts
        const embeddingTokens = allDates.map(date => tokensData[date]?.embedding || 0);
        const chatTokens = allDates.map(date => tokensData[date]?.chat || 0);
        const webSearchTokens = allDates.map(date => tokensData[date]?.web_search || 0);
        
        if (appSettings?.enable_debug_logging) {
            console.log('🔍 [Frontend Debug] Embedding tokens:', embeddingTokens);
            console.log('🔍 [Frontend Debug] Chat tokens:', chatTokens);
            console.log('🔍 [Frontend Debug] Web search tokens:', webSearchTokens);
        }
        
        // Create datasets
        const datasets = [
            {
                label: 'Embedding Tokens',
                data: embeddingTokens,
                backgroundColor: 'rgba(111, 66, 193, 0.2)',
                borderColor: '#6f42c1',
                borderWidth: 2,
                fill: false,
                tension: 0.4,
                pointRadius: 3,
                pointHoverRadius: 5,
                pointBackgroundColor: '#6f42c1'
            },
            {
                label: 'Chat Tokens',
                data: chatTokens,
                backgroundColor: 'rgba(13, 202, 240, 0.2)',
                borderColor: '#0dcaf0',
                borderWidth: 2,
                fill: false,
                tension: 0.4,
                pointRadius: 3,
                pointHoverRadius: 5,
                pointBackgroundColor: '#0dcaf0'
            },
            {
                label: 'Web Search Tokens',
                data: webSearchTokens,
                backgroundColor: 'rgba(32, 201, 151, 0.2)',
                borderColor: '#20c997',
                borderWidth: 2,
                fill: false,
                tension: 0.4,
                pointRadius: 3,
                pointHoverRadius: 5,
                pointBackgroundColor: '#20c997'
            }
        ];
        
        console.log(`🔍 [Frontend Debug] Token datasets prepared:`, datasets);
        
        // Create new chart
        try {
            this.tokensChart = new Chart(ctx, {
                type: 'line',
                data: {
                    labels: labels,
                    datasets: datasets
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: {
                            display: true,
                            position: 'top',
                            labels: {
                                usePointStyle: true,
                                padding: 15
                            }
                        },
                        tooltip: {
                            mode: 'index',
                            intersect: false,
                            callbacks: {
                                title: function(context) {
                                    const dataIndex = context[0].dataIndex;
                                    const dateStr = allDates[dataIndex];
                                    const date = parseDateKey(dateStr);
                                    if (!date) {
                                        return dateStr;
                                    }
                                    return date.toLocaleDateString('en-US', { 
                                        weekday: 'long', 
                                        year: 'numeric', 
                                        month: 'long', 
                                        day: 'numeric' 
                                    });
                                },
                                label: function(context) {
                                    let label = context.dataset.label || '';
                                    if (label) {
                                        label += ': ';
                                    }
                                    label += context.parsed.y.toLocaleString() + ' tokens';
                                    return label;
                                }
                            }
                        }
                    },
                    scales: {
                        x: {
                            display: true,
                            grid: {
                                display: false
                            }
                        },
                        y: {
                            display: true,
                            beginAtZero: true,
                            grid: {
                                color: 'rgba(0, 0, 0, 0.1)'
                            },
                            ticks: {
                                precision: 0,
                                callback: function(value) {
                                    return value.toLocaleString();
                                }
                            }
                        }
                    },
                    interaction: {
                        intersect: false,
                        mode: 'index'
                    }
                }
            });
            
            console.log(`✅ [Frontend Debug] Tokens chart created successfully`);
            
        } catch (error) {
            console.error(`❌ [Frontend Debug] Error creating tokens chart:`, error);
            this.showChartError(canvasId, 'tokens');
        }
    }

    renderSingleChart(canvasId, chartType, chartData, chartConfig) {
        // Check if Chart.js is available
        if (typeof Chart === 'undefined') {
            console.error(`❌ [Frontend Debug] Chart.js is not loaded. Cannot render ${chartType} chart.`);
            this.showChartError(canvasId, chartType);
            return;
        }
        
        const canvas = document.getElementById(canvasId);
        if (!canvas) {
            console.error(`❌ [Frontend Debug] Chart canvas element ${canvasId} not found`);
            return;
        }
        
        const ctx = canvas.getContext('2d');
        if (!ctx) {
            console.error(`❌ [Frontend Debug] Could not get 2D context from ${canvasId} canvas`);
            return;
        }
        
        console.log(`✅ [Frontend Debug] Chart.js loaded, ${canvasId} canvas found, context ready`);
        
        // Show canvas
        canvas.style.display = 'block';
        console.log(`🔍 [Frontend Debug] ${canvasId} canvas displayed`);
        
        // Destroy existing chart if it exists
        const chartProperty = chartType + 'Chart';
        if (this[chartProperty]) {
            console.log(`🔍 [Frontend Debug] Destroying existing ${chartType} chart`);
            this[chartProperty].destroy();
        }
        
        // Prepare data for Chart.js - convert object format to arrays
        console.log(`🔍 [Frontend Debug] Processing ${chartType} data structure...`);
        
        // Get dates and sort them
        const dates = Object.keys(chartData || {}).sort();
        console.log(`🔍 [Frontend Debug] ${chartType} date range:`, dates);
        
        const labels = dates.map(date => {
            const dateObj = parseDateKey(date);
            return dateObj
                ? dateObj.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
                : date;
        });
        
        const data = dates.map(date => chartData[date] || 0);
        
        console.log(`🔍 [Frontend Debug] ${chartType} chart labels:`, labels);
        console.log(`🔍 [Frontend Debug] ${chartType} chart data:`, data);
        
        const dataset = {
            label: chartConfig.label,
            data: data,
            backgroundColor: chartConfig.backgroundColor,
            borderColor: chartConfig.borderColor,
            borderWidth: 2,
            fill: false,
            tension: 0.1
        };
        
        console.log(`🔍 [Frontend Debug] ${chartType} dataset prepared:`, dataset);
        
        // Create new chart
        try {
            this[chartProperty] = new Chart(ctx, {
                type: 'line',
                data: {
                    labels: labels,
                    datasets: [dataset]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: {
                            display: false // Charts have headers instead
                        },
                        tooltip: {
                            mode: 'index',
                            intersect: false,
                            callbacks: {
                                title: function(context) {
                                    const dataIndex = context[0].dataIndex;
                                    const dateStr = dates[dataIndex];
                                    const date = parseDateKey(dateStr);
                                    if (!date) {
                                        return dateStr;
                                    }
                                    return date.toLocaleDateString('en-US', { 
                                        weekday: 'long', 
                                        year: 'numeric', 
                                        month: 'long', 
                                        day: 'numeric' 
                                    });
                                }
                            }
                        }
                    },
                    scales: {
                        x: {
                            display: true,
                            grid: {
                                display: false
                            }
                        },
                        y: {
                            display: true,
                            beginAtZero: true,
                            grid: {
                                color: 'rgba(0, 0, 0, 0.1)'
                            },
                            ticks: {
                                precision: 0
                            }
                        }
                    },
                    interaction: {
                        intersect: false,
                        mode: 'index'
                    },
                    elements: {
                        point: {
                            radius: 4,
                            hoverRadius: 6
                        }
                    }
                }
            });
            
            console.log(`✅ [Frontend Debug] ${chartType} chart created successfully`);
            
        } catch (error) {
            console.error(`❌ [Frontend Debug] Error creating ${chartType} chart:`, error);
            this.showChartError(canvasId, chartType);
        }
    }
    
    changeTrendPeriod(days) {
        // Update button active states
        document.querySelectorAll('[id^="trend-"]').forEach(btn => {
            btn.classList.remove('active');
        });
        document.getElementById(`trend-${days}days`).classList.add('active');
        
        // Clear custom date range when switching to preset periods
        this.customStartDate = null;
        this.customEndDate = null;
        
        // Collapse custom date range if it's open
        const customDateRange = document.getElementById('customDateRange');
        if (customDateRange && customDateRange.classList.contains('show')) {
            const collapse = new bootstrap.Collapse(customDateRange, {toggle: false});
            collapse.hide();
        }
        
        // Update current period and reload data
        this.currentTrendDays = days;
        this.loadActivityTrends();
    }
    
    toggleCustomDateRange() {
        // Update button active states
        document.querySelectorAll('[id^="trend-"]').forEach(btn => {
            btn.classList.remove('active');
        });
        document.getElementById('trend-custom').classList.add('active');
        
        // Set default dates (last 30 days)
        const endDate = new Date();
        const startDate = new Date();
        startDate.setDate(startDate.getDate() - 29);
        
        document.getElementById('startDate').value = startDate.toISOString().split('T')[0];
        document.getElementById('endDate').value = endDate.toISOString().split('T')[0];
    }
    
    applyCustomDateRange() {
        const startDate = document.getElementById('startDate').value;
        const endDate = document.getElementById('endDate').value;
        
        if (!startDate || !endDate) {
            showToast('Please select both start and end dates.', 'warning');
            return;
        }
        
        if (new Date(startDate) > new Date(endDate)) {
            showToast('Start date must be before end date.', 'warning');
            return;
        }
        
        // Calculate days difference for API call
        const start = new Date(startDate);
        const end = new Date(endDate);
        const diffTime = Math.abs(end - start);
        const diffDays = Math.ceil(diffTime / (1000 * 60 * 60 * 24)) + 1;
        
        this.currentTrendDays = diffDays;
        this.customStartDate = startDate;
        this.customEndDate = endDate;
        
        this.loadActivityTrends();
    }
    
    toggleExportCustomDateRange() {
        const customRadio = document.getElementById('exportCustom');
        const customDateRange = document.getElementById('exportCustomDateRange');
        
        if (customRadio.checked) {
            customDateRange.style.display = 'block';
            // Set default dates
            const endDate = new Date();
            const startDate = new Date();
            startDate.setDate(startDate.getDate() - 29);
            
            document.getElementById('exportStartDate').value = startDate.toISOString().split('T')[0];
            document.getElementById('exportEndDate').value = endDate.toISOString().split('T')[0];
        } else {
            customDateRange.style.display = 'none';
        }
    }
    
    async exportActivityTrends() {
        try {
            // Get selected charts
            const selectedCharts = [];
            if (document.getElementById('exportLogins').checked) selectedCharts.push('logins');
            if (document.getElementById('exportChats').checked) selectedCharts.push('chats');
            if (document.getElementById('exportPersonalDocuments').checked) selectedCharts.push('personal_documents');
            if (document.getElementById('exportGroupDocuments').checked) selectedCharts.push('group_documents');
            if (document.getElementById('exportPublicDocuments').checked) selectedCharts.push('public_documents');
            if (document.getElementById('exportTokens').checked) selectedCharts.push('tokens');
            
            if (selectedCharts.length === 0) {
                showToast('Please select at least one chart to export.', 'warning');
                return;
            }
            
            // Get selected time window
            const timeWindowRadio = document.querySelector('input[name="exportTimeWindow"]:checked');
            const timeWindow = timeWindowRadio.value;
            
            let exportData = {
                charts: selectedCharts,
                time_window: timeWindow
            };

            const tokenFilters = this.getTokenFilterRequestPayload();
            if (Object.keys(tokenFilters).length > 0) {
                exportData.token_filters = tokenFilters;
            }
            
            // Add custom dates if selected
            if (timeWindow === 'custom') {
                const startDate = document.getElementById('exportStartDate').value;
                const endDate = document.getElementById('exportEndDate').value;
                
                if (!startDate || !endDate) {
                    showToast('Please select both start and end dates for custom range.', 'warning');
                    return;
                }
                
                if (new Date(startDate) > new Date(endDate)) {
                    showToast('Start date must be before end date.', 'warning');
                    return;
                }
                
                exportData.start_date = startDate;
                exportData.end_date = endDate;
            }
            
            // Show loading state
            const exportBtn = document.getElementById('executeExportBtn');
            exportBtn.innerHTML = '<i class="bi bi-hourglass-split me-1"></i>Exporting...';
            exportBtn.disabled = true;
            
            // Make API call
            const response = await fetch('/api/admin/control-center/activity-trends/export', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                },
                body: JSON.stringify(exportData)
            });
            
            if (response.ok) {
                // Create download link
                const blob = await response.blob();
                const url = window.URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.style.display = 'none';
                a.href = url;
                
                // Get filename from response headers or generate one
                const contentDisposition = response.headers.get('Content-Disposition');
                const filename = contentDisposition 
                    ? contentDisposition.split('filename=')[1].replace(/"/g, '')
                    : 'activity_trends_export.csv';
                
                a.download = filename;
                document.body.appendChild(a);
                a.click();
                window.URL.revokeObjectURL(url);
                document.body.removeChild(a);
                
                // Close modal
                const modal = bootstrap.Modal.getInstance(document.getElementById('exportModal'));
                modal.hide();
                
                // Show success message
                this.showAlert('success', 'Activity trends exported successfully!');
                
            } else {
                const errorData = await response.json();
                throw new Error(errorData.error || 'Export failed');
            }
            
        } catch (error) {
            console.error('Export error:', error);
            this.showAlert('danger', `Export failed: ${error.message}`);
        } finally {
            // Reset button state
            const exportBtn = document.getElementById('executeExportBtn');
            exportBtn.innerHTML = '<i class="bi bi-download me-1"></i>Export CSV';
            exportBtn.disabled = false;
        }
    }
    
    // Activity Logs Methods
    getDefaultActivityLogsLayoutPreset() {
        return 'balanced';
    }

    isValidActivityLogsLayoutPreset(preset) {
        return ACTIVITY_LOGS_LAYOUT_PRESETS.includes(preset);
    }

    loadActivityLogsLayoutPreset() {
        let storedPreset = null;

        try {
            storedPreset = window.localStorage.getItem(ACTIVITY_LOGS_LAYOUT_PRESET_STORAGE_KEY);
        } catch (error) {
            console.warn('Unable to load Activity Logs layout preset:', error);
        }

        if (this.isValidActivityLogsLayoutPreset(storedPreset)) {
            this.activityLogsLayoutPreset = storedPreset;
            return;
        }

        this.activityLogsLayoutPreset = this.getDefaultActivityLogsLayoutPreset();
    }

    saveActivityLogsLayoutPreset() {
        try {
            window.localStorage.setItem(ACTIVITY_LOGS_LAYOUT_PRESET_STORAGE_KEY, this.activityLogsLayoutPreset);
        } catch (error) {
            console.warn('Unable to save Activity Logs layout preset:', error);
        }
    }

    syncActivityLogsLayoutPresetControls() {
        document.querySelectorAll('input[name="activityLogsLayoutPreset"]').forEach((presetInput) => {
            presetInput.checked = presetInput.value === this.activityLogsLayoutPreset;
        });
    }

    updateActivityLogsLayoutHint() {
        const hintElement = document.getElementById('activityLogsLayoutHint');
        if (!hintElement) {
            return;
        }

        hintElement.textContent = ACTIVITY_LOGS_LAYOUT_HINTS[this.activityLogsLayoutPreset]
            || ACTIVITY_LOGS_LAYOUT_HINTS[this.getDefaultActivityLogsLayoutPreset()];
    }

    applyActivityLogsLayoutPreset(preset) {
        const resolvedPreset = this.isValidActivityLogsLayoutPreset(preset)
            ? preset
            : this.getDefaultActivityLogsLayoutPreset();

        this.activityLogsLayoutPreset = resolvedPreset;

        const activityLogsTable = document.getElementById('activityLogsTable');
        if (activityLogsTable) {
            activityLogsTable.setAttribute('data-layout-preset', resolvedPreset);
        }

        this.syncActivityLogsLayoutPresetControls();
        this.updateActivityLogsLayoutHint();
    }

    handleActivityLogsLayoutPresetChange(event) {
        const preset = event.target?.value;
        if (!this.isValidActivityLogsLayoutPreset(preset)) {
            return;
        }

        this.applyActivityLogsLayoutPreset(preset);
        this.saveActivityLogsLayoutPreset();
    }

    normalizeActivityLogsAutoRefreshInterval(value) {
        const parsedValue = Number.parseInt(value, 10);
        if (!Number.isFinite(parsedValue)) {
            return ACTIVITY_LOGS_AUTO_REFRESH_DEFAULT_SECONDS;
        }

        return Math.min(
            ACTIVITY_LOGS_AUTO_REFRESH_MAX_SECONDS,
            Math.max(ACTIVITY_LOGS_AUTO_REFRESH_MIN_SECONDS, parsedValue)
        );
    }

    formatActivityLogsAutoRefreshInterval(seconds = this.activityLogsAutoRefreshIntervalSeconds) {
        const normalizedSeconds = this.normalizeActivityLogsAutoRefreshInterval(seconds);
        if (normalizedSeconds === 60) {
            return '1 min';
        }
        if (normalizedSeconds > 60 && normalizedSeconds % 60 === 0) {
            return `${normalizedSeconds / 60} min`;
        }

        return `${normalizedSeconds} sec`;
    }

    loadActivityLogsAutoRefreshSettings() {
        try {
            this.activityLogsAutoRefreshEnabled = window.localStorage.getItem(ACTIVITY_LOGS_AUTO_REFRESH_ENABLED_STORAGE_KEY) === 'true';
            this.activityLogsAutoRefreshIntervalSeconds = this.normalizeActivityLogsAutoRefreshInterval(
                window.localStorage.getItem(ACTIVITY_LOGS_AUTO_REFRESH_INTERVAL_STORAGE_KEY)
            );
        } catch (error) {
            console.warn('Unable to load Activity Logs auto-refresh settings:', error);
            this.activityLogsAutoRefreshEnabled = false;
            this.activityLogsAutoRefreshIntervalSeconds = ACTIVITY_LOGS_AUTO_REFRESH_DEFAULT_SECONDS;
        }
    }

    saveActivityLogsAutoRefreshSettings() {
        try {
            window.localStorage.setItem(
                ACTIVITY_LOGS_AUTO_REFRESH_ENABLED_STORAGE_KEY,
                this.activityLogsAutoRefreshEnabled ? 'true' : 'false'
            );
            window.localStorage.setItem(
                ACTIVITY_LOGS_AUTO_REFRESH_INTERVAL_STORAGE_KEY,
                String(this.activityLogsAutoRefreshIntervalSeconds)
            );
        } catch (error) {
            console.warn('Unable to save Activity Logs auto-refresh settings:', error);
        }
    }

    syncActivityLogsAutoRefreshControls() {
        const toggle = document.getElementById('activityLogsAutoRefreshToggle');
        const rangeInput = document.getElementById('activityLogsAutoRefreshIntervalRange');
        const numberInput = document.getElementById('activityLogsAutoRefreshIntervalInput');
        const valueOutput = document.getElementById('activityLogsAutoRefreshIntervalValue');

        if (toggle) {
            toggle.checked = this.activityLogsAutoRefreshEnabled;
        }
        if (rangeInput) {
            rangeInput.value = String(this.activityLogsAutoRefreshIntervalSeconds);
        }
        if (numberInput) {
            numberInput.value = String(this.activityLogsAutoRefreshIntervalSeconds);
        }
        if (valueOutput) {
            valueOutput.textContent = this.formatActivityLogsAutoRefreshInterval();
        }

        document.querySelectorAll('[data-activity-logs-refresh-preset]').forEach((presetButton) => {
            const presetValue = this.normalizeActivityLogsAutoRefreshInterval(presetButton.dataset.activityLogsRefreshPreset);
            const isActivePreset = presetValue === this.activityLogsAutoRefreshIntervalSeconds;
            presetButton.classList.toggle('active', isActivePreset);
            presetButton.setAttribute('aria-pressed', isActivePreset ? 'true' : 'false');
        });

        this.updateActivityLogsAutoRefreshStatus();
    }

    updateActivityLogsAutoRefreshStatus(message = '') {
        const statusElement = document.getElementById('activityLogsAutoRefreshStatus');
        if (!statusElement) {
            return;
        }

        if (message) {
            statusElement.textContent = message;
            return;
        }

        if (!this.activityLogsAutoRefreshEnabled && this.activityLogsAutoRefreshPauseMessage) {
            statusElement.textContent = this.activityLogsAutoRefreshPauseMessage;
            return;
        }

        if (!this.activityLogsAutoRefreshEnabled) {
            statusElement.textContent = 'Auto-refresh off';
            return;
        }

        if (this.activityLogsRefreshInFlight) {
            statusElement.textContent = 'Refreshing...';
            return;
        }

        if (!this.isActivityLogsTabActive() || document.hidden) {
            statusElement.textContent = 'Auto-refresh paused';
            return;
        }

        const lastRefreshText = this.activityLogsLastRefreshAt
            ? ` Last updated ${this.activityLogsLastRefreshAt.toLocaleTimeString()}.`
            : '';
        statusElement.textContent = `Every ${this.formatActivityLogsAutoRefreshInterval()}.${lastRefreshText}`;
    }

    handleActivityLogsAutoRefreshToggle(event) {
        this.activityLogsAutoRefreshEnabled = Boolean(event.target?.checked);
        this.activityLogsAutoRefreshFailureCount = 0;
        this.activityLogsAutoRefreshPauseMessage = '';
        this.saveActivityLogsAutoRefreshSettings();
        this.syncActivityLogsAutoRefreshControls();

        if (this.activityLogsAutoRefreshEnabled) {
            this.loadActivityLogs();
            return;
        }

        this.clearActivityLogsAutoRefreshTimer();
        this.updateActivityLogsAutoRefreshStatus();
    }

    handleActivityLogsAutoRefreshIntervalChange(value) {
        if (String(value ?? '').trim() === '') {
            return;
        }

        this.activityLogsAutoRefreshIntervalSeconds = this.normalizeActivityLogsAutoRefreshInterval(value);
        this.saveActivityLogsAutoRefreshSettings();
        this.syncActivityLogsAutoRefreshControls();
        this.scheduleActivityLogsAutoRefresh();
    }

    isActivityLogsTabActive() {
        const activityLogsPane = document.getElementById('activity-logs');
        return activityLogsPane ? activityLogsPane.classList.contains('active') : false;
    }

    clearActivityLogsAutoRefreshTimer() {
        if (this.activityLogsAutoRefreshTimerId) {
            window.clearTimeout(this.activityLogsAutoRefreshTimerId);
            this.activityLogsAutoRefreshTimerId = null;
        }
    }

    scheduleActivityLogsAutoRefresh() {
        this.clearActivityLogsAutoRefreshTimer();

        if (this.activityLogsRefreshInFlight) {
            this.updateActivityLogsAutoRefreshStatus();
            return;
        }

        if (!this.activityLogsAutoRefreshEnabled || !this.isActivityLogsTabActive() || document.hidden) {
            this.updateActivityLogsAutoRefreshStatus();
            return;
        }

        this.activityLogsAutoRefreshTimerId = window.setTimeout(() => {
            this.activityLogsAutoRefreshTimerId = null;
            if (!this.isActivityLogsTabActive() || document.hidden) {
                this.updateActivityLogsAutoRefreshStatus();
                return;
            }
            this.loadActivityLogs();
        }, this.activityLogsAutoRefreshIntervalSeconds * 1000);
        this.updateActivityLogsAutoRefreshStatus();
    }

    pauseActivityLogsAutoRefresh(message) {
        this.activityLogsAutoRefreshEnabled = false;
        this.activityLogsAutoRefreshPauseMessage = message || '';
        this.clearActivityLogsAutoRefreshTimer();
        this.saveActivityLogsAutoRefreshSettings();
        this.syncActivityLogsAutoRefreshControls();
        this.updateActivityLogsAutoRefreshStatus(message);
    }

    handleActivityLogsVisibilityChange() {
        if (document.hidden) {
            this.clearActivityLogsAutoRefreshTimer();
            this.updateActivityLogsAutoRefreshStatus();
            return;
        }

        this.scheduleActivityLogsAutoRefresh();
    }

    async loadActivityLogs() {
        // A newer request (filter, page or manual reload) replaces one still running.
        const requestId = ++this.activityLogsRequestId;
        this.activityLogsRefreshInFlight = true;
        this.clearActivityLogsAutoRefreshTimer();
        this.updateActivityLogsAutoRefreshStatus();

        try {
            const params = new URLSearchParams({
                page: this.activityLogsPage,
                per_page: this.activityLogsPerPage,
                search: this.activityLogsSearch,
                activity_type_filter: this.activityTypeFilter
            });

            for (const [key, value] of Object.entries(this.activityUsageFilters || {})) params.set(key, value);
            const response = await fetch(`/api/admin/control-center/activity-logs?${params}`);
            let data = null;
            try {
                data = await response.json();
            } catch (parseError) {
                data = null;
            }

            if (requestId !== this.activityLogsRequestId) {
                return;
            }
            
            if (!response.ok) {
                const loadError = new Error(data?.error || 'Failed to load activity logs');
                loadError.status = response.status;
                throw loadError;
            }
            
            this.renderActivityLogs(data.logs, data.user_map);
            this.renderActivityLogsPagination(data.pagination);
            this.activityLogsLastRefreshAt = new Date();
            this.activityLogsAutoRefreshFailureCount = 0;
            this.activityLogsAutoRefreshPauseMessage = '';
            
        } catch (error) {
            if (requestId !== this.activityLogsRequestId) {
                return;
            }

            console.error('Error loading activity logs:', error);
            this.showActivityLogsError(error.message || 'Failed to load activity logs. Please try again.');
            if (this.activityLogsAutoRefreshEnabled && (error.status === 401 || error.status === 403)) {
                this.pauseActivityLogsAutoRefresh('Auto-refresh paused because access changed.');
            } else if (this.activityLogsAutoRefreshEnabled) {
                this.activityLogsAutoRefreshFailureCount += 1;
                if (this.activityLogsAutoRefreshFailureCount >= 3) {
                    this.pauseActivityLogsAutoRefresh('Auto-refresh paused after repeated refresh errors.');
                }
            }
        } finally {
            if (requestId === this.activityLogsRequestId) {
                this.activityLogsRefreshInFlight = false;
                this.scheduleActivityLogsAutoRefresh();
            }
        }
    }

    renderActivityLogs(logs, userMap = {}) {
        // Store logs for modal access
        this.currentActivityLogs = logs;
        this.currentActivityLogUserMap = userMap;
        
        const tbody = document.getElementById('activityLogsTableBody');
        if (!tbody) return;

        if (!logs || logs.length === 0) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="5" class="text-center py-4">
                        <div class="text-muted">No activity logs found</div>
                    </td>
                </tr>
            `;
            return;
        }

        tbody.innerHTML = logs.map((log, logIndex) => {
            // Handle user identification - some activities may not have user_id (system activities)
            let userName = 'System';
            if (log.user_id) {
                const user = userMap[log.user_id] || {};
                userName = user.display_name || user.email || log.user_id || 'Unknown User';
            } else if (log.admin_email) {
                userName = log.admin_email;
            } else if (log.requester_email) {
                userName = log.requester_email;
            } else if (log.added_by_email) {
                userName = log.added_by_email;
            }
            
            const timestamp = this.formatActivityLogTimestamp(log.timestamp);
            const activityType = this.formatActivityType(log.activity_type);
            const details = this.formatActivityDetails(log);
            const workspaceType = log.workspace_type || 'N/A';
            return `
                <tr class="activity-log-row" onclick="window.controlCenter.showRawLogModal(${logIndex})" title="Click to view raw log data">
                    <td><span class="activity-log-cell-text">${this.escapeHtml(timestamp)}</span></td>
                    <td><span class="activity-log-badge-wrap"><span class="badge bg-primary">${this.escapeHtml(activityType)}</span></span></td>
                    <td><span class="activity-log-cell-text">${this.escapeHtml(userName)}</span></td>
                    <td><div class="activity-log-details">${details}</div></td>
                    <td><span class="activity-log-cell-text">${this.escapeHtml(this.capitalizeFirst(workspaceType))}</span></td>
                </tr>
            `;
        }).join('');
    }

    formatActivityLogTimestamp(timestamp) {
        if (!timestamp) {
            return 'N/A';
        }

        const parsedTimestamp = new Date(timestamp);
        if (Number.isNaN(parsedTimestamp.getTime())) {
            return String(timestamp);
        }

        return parsedTimestamp.toLocaleString();
    }

    formatActivityType(activityType) {
        const typeMap = {
            'user_login': 'User Login',
            'terms_of_use_accepted': 'Terms of Use Accepted',
            'terms_of_use_declined': 'Terms of Use Declined',
            'chat_activity': 'Chat Activity',
            'conversation_creation': 'Conversation Created',
            'conversation_deletion': 'Conversation Deleted',
            'conversation_archival': 'Conversation Archived',
            'document_creation': 'Document Created',
            'document_deletion': 'Document Deleted',
            'document_metadata_update': 'Document Metadata Updated',
            'file_sync': 'File Sync',
            'data_management': 'Data Management',
            'token_usage': 'Token Usage',
            'group_status_change': 'Group Status Change',
            'group_member_deleted': 'Group Member Deleted',
            'add_member_directly': 'Add Member Directly',
            'admin_add_member_csv': 'Add Member CSV',
            'admin_take_ownership_approved': 'Admin Take Ownership (Approved)',
            'delete_group_approved': 'Delete Group (Approved)',
            'delete_all_documents_approved': 'Delete All Documents (Approved)',
            'public_workspace_status_change': 'Public Workspace Status Change',
            'admin_take_workspace_ownership_approved': 'Take Workspace Ownership (Approved)',
            'transfer_workspace_ownership_approved': 'Transfer Workspace Ownership (Approved)',
            'transfer_ownership_approved': 'Transfer Ownership (Approved)',
            'add_workspace_member_directly': 'Add Workspace Member',
            'admin_add_workspace_member_csv': 'Add Workspace Member CSV',
            'delete_workspace_documents_approved': 'Delete Workspace Documents (Approved)',
            'delete_workspace_approved': 'Delete Workspace (Approved)'
        };
        if (!activityType) {
            return 'Unknown';
        }
        return typeMap[activityType] || this.formatActivityValue(activityType);
    }

    formatActivityValue(value) {
        if (!value) {
            return 'N/A';
        }

        return String(value)
            .replace(/[_-]/g, ' ')
            .replace(/\b\w/g, letter => letter.toUpperCase());
    }

    formatActivityDetails(log) {
        const activityType = log.activity_type;
        
        switch (activityType) {
            case 'terms_of_use_accepted':
            case 'terms_of_use_declined':
                return `Terms version: ${this.escapeHtml(this.formatTermsOfUseVersion(log.terms_version))}<br><small class="text-muted">Frequency: ${this.escapeHtml(this.formatActivityValue(log.frequency))} · Source: ${this.escapeHtml(this.formatActivityValue(log.source))}</small>`;

            case 'user_login':
                return `Login method: ${log.login_method || log.details?.login_method || 'N/A'}`;

            case 'chat_activity':
                const conversationSource = log.additional_context?.conversation_source || '';
                const conversationSourceMap = {
                    'document_action_chat': 'Document Action',
                    'collaboration_chat': 'Multi-User Collaboration',
                    'standard_chat': 'Standard Chat'
                };
                const messageLabel = this.formatActivityValue(log.message_type || 'message');
                const sourceLabel = log.additional_context?.document_action_type
                    ? this.formatActivityValue(log.additional_context.document_action_type)
                    : (conversationSourceMap[conversationSource] || this.formatActivityValue(conversationSource));
                const contextLabel = this.formatActivityValue(log.chat_context || log.workspace_type || '');
                const chatSummaryParts = [messageLabel];
                const chatMetadataParts = [];

                if (sourceLabel !== 'N/A') {
                    chatSummaryParts.push(sourceLabel);
                }
                if (contextLabel !== 'N/A') {
                    chatSummaryParts.push(contextLabel);
                }
                if (log.conversation_id) {
                    chatMetadataParts.push(`Conversation: ${this.escapeHtml(log.conversation_id)}`);
                }
                if (log.additional_context?.visibility_mode) {
                    chatMetadataParts.push(`Visibility: ${this.escapeHtml(this.formatActivityValue(log.additional_context.visibility_mode))}`);
                }
                if (log.group_id) {
                    chatMetadataParts.push(`Group: ${this.escapeHtml(log.group_id)}`);
                }
                if (log.public_workspace_id) {
                    chatMetadataParts.push(`Public Workspace: ${this.escapeHtml(log.public_workspace_id)}`);
                }
                if (Number(log.message_length || 0) > 0) {
                    chatMetadataParts.push(`${Number(log.message_length).toLocaleString()} chars`);
                }

                return `${chatSummaryParts.map(part => this.escapeHtml(part)).join(' · ')}${chatMetadataParts.length ? `<br><small class="text-muted">${chatMetadataParts.join(' · ')}</small>` : ''}`;
                
            case 'conversation_creation':
                const convTitle = log.conversation?.title || 'Untitled';
                const convId = log.conversation?.conversation_id || 'N/A';
                return `Title: ${this.escapeHtml(convTitle)}<br><small class="text-muted">ID: ${convId}</small>`;
                
            case 'conversation_deletion':
                const delTitle = log.conversation?.title || 'Untitled';
                const delId = log.conversation?.conversation_id || 'N/A';
                return `Deleted: ${this.escapeHtml(delTitle)}<br><small class="text-muted">ID: ${delId}</small>`;
                
            case 'conversation_archival':
                const archTitle = log.conversation?.title || 'Untitled';
                const archId = log.conversation?.conversation_id || 'N/A';
                return `Archived: ${this.escapeHtml(archTitle)}<br><small class="text-muted">ID: ${archId}</small>`;
                
            case 'document_creation':
                const fileName = log.document?.file_name || 'Unknown';
                const fileType = log.document?.file_type || '';
                return `File: ${this.escapeHtml(fileName)}<br><small class="text-muted">Type: ${fileType}</small>`;
                
            case 'document_deletion':
                const delFileName = log.document?.file_name || 'Unknown';
                const delFileType = log.document?.file_type || '';
                return `Deleted: ${this.escapeHtml(delFileName)}<br><small class="text-muted">Type: ${delFileType}</small>`;
                
            case 'document_metadata_update':
                const updatedFileName = log.document?.file_name || 'Unknown';
                const updatedFields = Object.keys(log.updated_fields || {}).join(', ') || 'N/A';
                return `File: ${this.escapeHtml(updatedFileName)}<br><small class="text-muted">Updated: ${updatedFields}</small>`;

            case 'file_sync':
                const fileSyncContext = log.workspace_context || {};
                const fileSyncAdditionalContext = log.additional_context || {};
                const fileSyncCounts = fileSyncAdditionalContext.counts || {};
                const fileSyncAction = this.formatActivityValue(log.action || 'sync_event');
                const fileSyncSource = fileSyncContext.source_name || fileSyncAdditionalContext.source_name || 'Unknown Source';
                const fileSyncScope = this.formatActivityValue(fileSyncContext.scope_type || log.workspace_type || 'workspace');
                const fileSyncDetails = [];
                if (fileSyncAdditionalContext.run_id) {
                    fileSyncDetails.push(`Run: ${this.escapeHtml(fileSyncAdditionalContext.run_id)}`);
                }
                if (this.isActivityLogValuePresent(fileSyncCounts.scanned)) {
                    fileSyncDetails.push(`Scanned: ${this.formatActivityLogNumber(fileSyncCounts.scanned)}`);
                }
                if (this.isActivityLogValuePresent(fileSyncCounts.queued)) {
                    fileSyncDetails.push(`Queued: ${this.formatActivityLogNumber(fileSyncCounts.queued)}`);
                }
                if (this.isActivityLogValuePresent(fileSyncCounts.failed)) {
                    fileSyncDetails.push(`Failed: ${this.formatActivityLogNumber(fileSyncCounts.failed)}`);
                }
                if (fileSyncAdditionalContext.error) {
                    fileSyncDetails.push(`Error: ${this.escapeHtml(fileSyncAdditionalContext.error)}`);
                }
                return `Action: ${this.escapeHtml(fileSyncAction)}<br>Source: ${this.escapeHtml(fileSyncSource)}<br><small class="text-muted">Scope: ${this.escapeHtml(fileSyncScope)}${fileSyncDetails.length ? ' · ' + fileSyncDetails.join(' · ') : ''}</small>`;

            case 'data_management':
                const dataManagementContext = log.additional_context || {};
                const dataManagementAction = this.formatActivityValue(log.action || 'data_management_event');
                const dataManagementJobId = dataManagementContext.job_id || log.workspace_context?.job_id || 'N/A';
                const dataManagementStatus = this.formatActivityValue(dataManagementContext.status || 'unknown');
                const dataManagementOperation = this.formatActivityValue(dataManagementContext.operation || log.workspace_context?.operation || 'job');
                const dataManagementBackupType = dataManagementContext.backup_type
                    ? ` · ${this.escapeHtml(this.formatActivityValue(dataManagementContext.backup_type))}`
                    : '';
                return `Action: ${this.escapeHtml(dataManagementAction)}<br>Job: ${this.escapeHtml(dataManagementJobId)}<br><small class="text-muted">${this.escapeHtml(dataManagementOperation)}${dataManagementBackupType} · ${this.escapeHtml(dataManagementStatus)}</small>`;
                
            case 'token_usage':
                const tokenType = log.token_type || 'unknown';
                const totalTokens = log.usage?.total_tokens || 0;
                const model = log.usage?.model || 'N/A';
                const tokenScopeDetails = [];
                if (log.workspace_type) {
                    tokenScopeDetails.push(`Workspace: ${this.capitalizeFirst(log.workspace_type)}`);
                }
                if (log.workspace_context?.group_id) {
                    tokenScopeDetails.push(`Group: ${this.escapeHtml(log.workspace_context.group_id)}`);
                }
                if (log.workspace_context?.public_workspace_id) {
                    tokenScopeDetails.push(`Public Workspace: ${this.escapeHtml(log.workspace_context.public_workspace_id)}`);
                }

                const tokenScopeMarkup = tokenScopeDetails.length > 0
                    ? `<br><small class="text-muted">${tokenScopeDetails.join(' · ')}</small>`
                    : '';
                return `Type: ${this.escapeHtml(tokenType)}<br>Tokens: ${totalTokens.toLocaleString()}<br><small class="text-muted">Model: ${this.escapeHtml(model)}</small>${tokenScopeMarkup}`;
                
            case 'group_status_change':
                const groupName = log.group?.group_name || 'Unknown Group';
                const oldStatus = log.status_change?.old_status || 'N/A';
                const newStatus = log.status_change?.new_status || 'N/A';
                return `Group: ${this.escapeHtml(groupName)}<br>Status: ${oldStatus} → ${newStatus}`;
                
            case 'group_member_deleted':
                const memberName = log.removed_member?.name || log.removed_member?.email || 'Unknown';
                const memberGroupName = log.group?.group_name || 'Unknown Group';
                return `Removed: ${this.escapeHtml(memberName)}<br><small class="text-muted">From: ${this.escapeHtml(memberGroupName)}</small>`;
                
            case 'add_member_directly':
                const addedMemberName = log.member_name || log.member_email || 'Unknown';
                const addedToGroup = log.group_name || 'Unknown Group';
                const memberRole = log.member_role || 'user';
                return `Added: ${this.escapeHtml(addedMemberName)}<br><small class="text-muted">To: ${this.escapeHtml(addedToGroup)} (${memberRole})</small>`;
                
            case 'admin_take_ownership_approved':
                const ownershipGroup = log.group_name || 'Unknown Group';
                const oldOwner = log.old_owner_email || 'Unknown';
                const newOwner = log.new_owner_email || 'Unknown';
                const approver = log.approver_email || 'N/A';
                return `Group: ${this.escapeHtml(ownershipGroup)}<br>Old Owner: ${this.escapeHtml(oldOwner)}<br>New Owner: ${this.escapeHtml(newOwner)}<br><small class="text-muted">Approved by: ${this.escapeHtml(approver)}</small>`;
                
            case 'delete_group_approved':
                const deletedGroup = log.group_name || 'Unknown Group';
                const requester = log.requester_email || 'Unknown';
                const delApprover = log.approver_email || 'N/A';
                return `Group: ${this.escapeHtml(deletedGroup)}<br>Requested by: ${this.escapeHtml(requester)}<br><small class="text-muted">Approved by: ${this.escapeHtml(delApprover)}</small>`;
                
            case 'delete_all_documents_approved':
                const docsGroup = log.group_name || 'Unknown Group';
                const docsDeleted = log.documents_deleted !== undefined ? log.documents_deleted : 'N/A';
                const docsRequester = log.requester_email || 'Unknown';
                const docsApprover = log.approver_email || 'N/A';
                return `Group: ${this.escapeHtml(docsGroup)}<br>Documents Deleted: ${docsDeleted}<br>Requested by: ${this.escapeHtml(docsRequester)}<br><small class="text-muted">Approved by: ${this.escapeHtml(docsApprover)}</small>`;
                
            case 'public_workspace_status_change':
                const workspaceName = log.public_workspace?.workspace_name || log.workspace_context?.public_workspace_name || log.public_workspace_name || 'Unknown Workspace';
                const wsOldStatus = log.status_change?.old_status || 'N/A';
                const wsNewStatus = log.status_change?.new_status || 'N/A';
                return `Workspace: ${this.escapeHtml(workspaceName)}<br>Status: ${wsOldStatus} → ${wsNewStatus}`;
                
            case 'admin_take_workspace_ownership_approved':
                const wsOwnershipName = log.workspace_name || log.public_workspace_name || 'Unknown Workspace';
                const wsOldOwner = log.old_owner_email || 'Unknown';
                const wsNewOwner = log.new_owner_email || 'Unknown';
                const wsApprover = log.approver_email || 'N/A';
                return `Workspace: ${this.escapeHtml(wsOwnershipName)}<br>Old Owner: ${this.escapeHtml(wsOldOwner)}<br>New Owner: ${this.escapeHtml(wsNewOwner)}<br><small class="text-muted">Approved by: ${this.escapeHtml(wsApprover)}</small>`;
                
            case 'transfer_workspace_ownership_approved':
                const wsTransferName = log.workspace_name || log.public_workspace_name || 'Unknown Workspace';
                const wsTransferOldOwner = log.old_owner_email || 'Unknown';
                const wsTransferNewOwner = log.new_owner_email || 'Unknown';
                const wsTransferApprover = log.approver_email || 'N/A';
                return `Workspace: ${this.escapeHtml(wsTransferName)}<br>Old Owner: ${this.escapeHtml(wsTransferOldOwner)}<br>New Owner: ${this.escapeHtml(wsTransferNewOwner)}<br><small class="text-muted">Approved by: ${this.escapeHtml(wsTransferApprover)}</small>`;
                
            case 'transfer_ownership_approved':
                const transferGroup = log.group_name || 'Unknown Group';
                const transferOldOwner = log.old_owner_email || 'Unknown';
                const transferNewOwner = log.new_owner_email || 'Unknown';
                const transferApprover = log.approver_email || 'N/A';
                return `Group: ${this.escapeHtml(transferGroup)}<br>Old Owner: ${this.escapeHtml(transferOldOwner)}<br>New Owner: ${this.escapeHtml(transferNewOwner)}<br><small class="text-muted">Approved by: ${this.escapeHtml(transferApprover)}</small>`;
                
            case 'add_workspace_member_directly':
                const wsAddedMemberName = log.member_name || log.member_email || 'Unknown';
                const wsAddedTo = log.workspace_name || log.public_workspace_name || 'Unknown Workspace';
                const wsMemberRole = log.member_role || 'user';
                return `Added: ${this.escapeHtml(wsAddedMemberName)}<br><small class="text-muted">To: ${this.escapeHtml(wsAddedTo)} (${wsMemberRole})</small>`;
                
            case 'delete_workspace_documents_approved':
                const wsDocsName = log.workspace_name || log.public_workspace_name || 'Unknown Workspace';
                const wsDocsDeleted = log.documents_deleted !== undefined ? log.documents_deleted : 'N/A';
                const wsDocsRequester = log.requester_email || 'Unknown';
                const wsDocsApprover = log.approver_email || 'N/A';
                return `Workspace: ${this.escapeHtml(wsDocsName)}<br>Documents Deleted: ${wsDocsDeleted}<br>Requested by: ${this.escapeHtml(wsDocsRequester)}<br><small class="text-muted">Approved by: ${this.escapeHtml(wsDocsApprover)}</small>`;
                
            case 'delete_workspace_approved':
                const deletedWorkspace = log.workspace_name || log.public_workspace_name || 'Unknown Workspace';
                const wsDelRequester = log.requester_email || 'Unknown';
                const wsDelApprover = log.approver_email || 'N/A';
                return `Workspace: ${this.escapeHtml(deletedWorkspace)}<br>Requested by: ${this.escapeHtml(wsDelRequester)}<br><small class="text-muted">Approved by: ${this.escapeHtml(wsDelApprover)}</small>`;
                
            default:
                return this.escapeHtml(log.description || 'N/A');
        }
    }

    renderActivityLogsPagination(pagination) {
        const paginationInfo = document.getElementById('activityLogsPaginationInfo');
        const paginationNav = document.getElementById('activityLogsPagination');
        
        if (paginationInfo) {
            if (!pagination.total_items) {
                paginationInfo.textContent = 'Showing 0-0 of 0 logs';
            } else {
                const start = (pagination.page - 1) * pagination.per_page + 1;
                const end = Math.min(pagination.page * pagination.per_page, pagination.total_items);
                paginationInfo.textContent = `Showing ${start}-${end} of ${pagination.total_items} logs`;
            }
        }
        
        if (paginationNav) {
            let paginationHtml = '';
            
            // Previous button
            paginationHtml += `
                <li class="page-item ${!pagination.has_prev ? 'disabled' : ''}">
                    <a class="page-link" href="#" onclick="window.controlCenter.goToActivityLogsPage(${pagination.page - 1}); return false;">
                        <i class="bi bi-chevron-left"></i>
                    </a>
                </li>
            `;
            
            // Page numbers
            const startPage = Math.max(1, pagination.page - 2);
            const endPage = Math.min(pagination.total_pages, pagination.page + 2);
            
            if (startPage > 1) {
                paginationHtml += `
                    <li class="page-item">
                        <a class="page-link" href="#" onclick="window.controlCenter.goToActivityLogsPage(1); return false;">1</a>
                    </li>
                `;
                if (startPage > 2) {
                    paginationHtml += '<li class="page-item disabled"><span class="page-link">...</span></li>';
                }
            }
            
            for (let i = startPage; i <= endPage; i++) {
                paginationHtml += `
                    <li class="page-item ${i === pagination.page ? 'active' : ''}">
                        <a class="page-link" href="#" onclick="window.controlCenter.goToActivityLogsPage(${i}); return false;">${i}</a>
                    </li>
                `;
            }
            
            if (endPage < pagination.total_pages) {
                if (endPage < pagination.total_pages - 1) {
                    paginationHtml += '<li class="page-item disabled"><span class="page-link">...</span></li>';
                }
                paginationHtml += `
                    <li class="page-item">
                        <a class="page-link" href="#" onclick="window.controlCenter.goToActivityLogsPage(${pagination.total_pages}); return false;">${pagination.total_pages}</a>
                    </li>
                `;
            }
            
            // Next button
            paginationHtml += `
                <li class="page-item ${!pagination.has_next ? 'disabled' : ''}">
                    <a class="page-link" href="#" onclick="window.controlCenter.goToActivityLogsPage(${pagination.page + 1}); return false;">
                        <i class="bi bi-chevron-right"></i>
                    </a>
                </li>
            `;
            
            paginationNav.innerHTML = paginationHtml;
        }
    }

    goToActivityLogsPage(page) {
        if (page < 1) {
            return;
        }
        this.activityLogsPage = page;
        this.loadActivityLogs();
    }

    handleActivityLogsSearchChange() {
        const searchInput = document.getElementById('activityLogsSearchInput');
        this.activityLogsSearch = searchInput ? searchInput.value : '';
        this.activityLogsPage = 1;
        this.loadActivityLogs();
    }

    handleActivityLogsFilterChange() {
        const filterSelect = document.getElementById('activityTypeFilterSelect');
        this.activityTypeFilter = filterSelect ? filterSelect.value : 'all';
        this.activityLogsPage = 1;
        this.loadActivityLogs();
    }

    handleActivityLogsPerPageChange(event) {
        this.activityLogsPerPage = parseInt(event.target.value);
        this.activityLogsPage = 1;
        this.loadActivityLogs();
    }

    async exportActivityLogsToCSV() {
        const exportButton = document.getElementById('exportActivityLogsBtn');
        const originalButtonMarkup = exportButton ? exportButton.innerHTML : '';

        if (exportButton) {
            exportButton.disabled = true;
            exportButton.innerHTML = '<span class="spinner-border spinner-border-sm me-2" role="status" aria-hidden="true"></span>Exporting';
        }

        try {
            const params = new URLSearchParams({
                search: this.activityLogsSearch,
                activity_type_filter: this.activityTypeFilter
            });

            for (const [key, value] of Object.entries(this.activityUsageFilters || {})) params.set(key, value);
            const response = await fetch(`/api/admin/control-center/activity-logs/export?${params}`);
            
            if (!response.ok) {
                let errorMessage = 'Failed to export activity logs';
                try {
                    const errorData = await response.json();
                    errorMessage = errorData.error || errorMessage;
                } catch (parseError) {
                    // Ignore JSON parse failures and use the default message.
                }
                throw new Error(errorMessage);
            }

            const blob = await response.blob();
            const link = document.createElement('a');
            const url = URL.createObjectURL(blob);
            const disposition = response.headers.get('Content-Disposition') || '';
            const filenameMatch = disposition.match(/filename="?([^";]+)"?/i);
            const filename = filenameMatch ? filenameMatch[1] : `activity_logs_${new Date().toISOString().split('T')[0]}.csv`;

            link.setAttribute('href', url);
            link.setAttribute('download', filename);
            link.style.visibility = 'hidden';
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            window.URL.revokeObjectURL(url);
            
        } catch (error) {
            console.error('Error exporting activity logs:', error);
            showToast(error.message || 'Failed to export activity logs. Please try again.', 'danger');
        } finally {
            if (exportButton) {
                exportButton.disabled = false;
                exportButton.innerHTML = originalButtonMarkup;
            }
        }
    }

    formatTermsOfUseVersion(version) {
        return Number.isSafeInteger(version) && version > 0 ? `v${version}` : 'Legacy';
    }

    getActivityDetailsForCSV(log) {
        const activityType = log.activity_type;
        
        switch (activityType) {
            case 'terms_of_use_accepted':
            case 'terms_of_use_declined':
                return `Terms version: ${this.formatTermsOfUseVersion(log.terms_version)}, Frequency: ${log.frequency || 'Not recorded'}, Source: ${log.source || 'Not recorded'}`;

            case 'user_login':
                return `Login method: ${this.escapeHtml(log.login_method || log.details?.login_method || 'N/A')}`;
                
            case 'conversation_creation':
                return `Title: ${this.escapeHtml(log.conversation?.title || 'Untitled')}, ID: ${this.escapeHtml(log.conversation?.conversation_id || 'N/A')}`;
                
            case 'document_creation':
                return `File: ${this.escapeHtml(log.document?.file_name || 'Unknown')}, Type: ${this.escapeHtml(log.document?.file_type || '')}`;

            case 'file_sync': {
                const workspaceContext = log.workspace_context || {};
                const additionalContext = log.additional_context || {};
                const counts = additionalContext.counts || {};
                const countParts = ['scanned', 'queued', 'unchanged', 'skipped', 'deleted', 'failed']
                    .filter((key) => this.isActivityLogValuePresent(counts[key]))
                    .map((key) => `${this.formatActivityValue(key)}: ${this.formatActivityLogNumber(counts[key])}`);
                const detailParts = [
                    `Action: ${this.escapeHtml(this.formatActivityValue(log.action || 'sync_event'))}`,
                    `Source: ${this.escapeHtml(workspaceContext.source_name || additionalContext.source_name || 'Unknown Source')}`,
                    `Scope: ${this.escapeHtml(this.formatActivityValue(workspaceContext.scope_type || log.workspace_type || 'workspace'))}`
                ];
                if (additionalContext.run_id) {
                    detailParts.push(`Run: ${this.escapeHtml(additionalContext.run_id)}`);
                }
                if (countParts.length) {
                    detailParts.push(countParts.join(', '));
                }
                if (additionalContext.error) {
                    detailParts.push(`Error: ${this.escapeHtml(additionalContext.error)}`);
                }
                return detailParts.join(', ');
            }
                
            case 'token_usage':
                return `Type: ${this.escapeHtml(log.token_type || 'unknown')}, Tokens: ${log.usage?.total_tokens || 0}, Model: ${this.escapeHtml(log.usage?.model || 'N/A')}`;
                
            case 'conversation_deletion':
                return `Deleted: ${this.escapeHtml(log.conversation?.title || 'Untitled')}, ID: ${this.escapeHtml(log.conversation?.conversation_id || 'N/A')}`;
                
            case 'conversation_archival':
                return `Archived: ${this.escapeHtml(log.conversation?.title || 'Untitled')}, ID: ${this.escapeHtml(log.conversation?.conversation_id || 'N/A')}`;
                
            default:
                return 'N/A';
        }
    }

    showActivityLogsError(message) {
        const tbody = document.getElementById('activityLogsTableBody');
        const paginationInfo = document.getElementById('activityLogsPaginationInfo');
        const paginationNav = document.getElementById('activityLogsPagination');

        if (tbody) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="5" class="text-center py-4">
                        <div class="text-danger">
                            <i class="bi bi-exclamation-triangle me-2"></i>${message}
                        </div>
                    </td>
                </tr>
            `;
        }

        if (paginationInfo) {
            paginationInfo.textContent = message;
        }

        if (paginationNav) {
            paginationNav.innerHTML = '';
        }
    }

    capitalizeFirst(str) {
        if (!str) return '';
        return str.charAt(0).toUpperCase() + str.slice(1);
    }

    isActivityLogValuePresent(value) {
        return value !== undefined && value !== null && value !== '';
    }

    formatActivityLogNumber(value) {
        const parsedValue = Number(value);
        if (!Number.isFinite(parsedValue)) {
            return String(value);
        }

        return parsedValue.toLocaleString();
    }

    getActivityLogBadgeClass(activityType) {
        const badgeClassMap = {
            token_usage: 'bg-success',
            document_creation: 'bg-primary',
            document_deletion: 'bg-danger',
            document_metadata_update: 'bg-warning text-dark',
            file_sync: 'bg-info text-dark',
            conversation_creation: 'bg-info text-dark',
            conversation_deletion: 'bg-secondary',
            conversation_archival: 'bg-dark',
            user_login: 'bg-primary',
            group_status_change: 'bg-warning text-dark',
            public_workspace_status_change: 'bg-warning text-dark'
        };

        return badgeClassMap[activityType] || 'bg-primary';
    }

    renderActivityLogBooleanBadge(value, trueLabel = 'Yes', falseLabel = 'No') {
        const badgeClass = value ? 'bg-success' : 'bg-secondary';
        const label = value ? trueLabel : falseLabel;
        return `<span class="badge ${badgeClass}">${this.escapeHtml(label)}</span>`;
    }

    renderActivityLogFieldValue(field) {
        if (field.html !== undefined) {
            return field.html;
        }

        const fieldValue = field.formatter
            ? field.formatter(field.value)
            : String(field.value);
        const escapedValue = this.escapeHtml(fieldValue);

        if (field.code) {
            return `<code>${escapedValue}</code>`;
        }

        if (field.badgeClass) {
            return `<span class="badge ${field.badgeClass}">${escapedValue}</span>`;
        }

        return escapedValue;
    }

    renderActivityLogMetricGrid(fields) {
        const visibleFields = fields.filter((field) => field && this.isActivityLogValuePresent(field.value ?? field.html));

        if (!visibleFields.length) {
            return '<div class="text-muted">No additional details captured for this activity.</div>';
        }

        return `
            <div class="row g-3">
                ${visibleFields.map((field) => `
                    <div class="${field.columnClass || 'col-sm-6'}">
                        <div class="activity-log-detail-label">${this.escapeHtml(field.label)}</div>
                        <div class="activity-log-detail-value">${this.renderActivityLogFieldValue(field)}</div>
                    </div>
                `).join('')}
            </div>
        `;
    }

    renderActivityLogSection(columnClass, title, icon, headerClass, bodyHtml, headerSuffix = '') {
        if (!bodyHtml) {
            return '';
        }

        return `
            <div class="${columnClass}">
                <div class="card h-100">
                    <div class="card-header ${headerClass} d-flex justify-content-between align-items-center">
                        <h6 class="mb-0"><i class="bi ${icon} me-2"></i>${this.escapeHtml(title)}</h6>
                        ${headerSuffix}
                    </div>
                    <div class="card-body">
                        ${bodyHtml}
                    </div>
                </div>
            </div>
        `;
    }

    resolveActivityLogActor(log) {
        const actorUserId = log.user_id || log.admin_user_id || log.added_by_user_id || '';
        const resolvedUser = actorUserId ? (this.currentActivityLogUserMap?.[actorUserId] || {}) : {};
        const actorEmail = resolvedUser.email || log.admin_email || log.requester_email || log.added_by_email || log.member_email || '';
        const actorDisplayName = resolvedUser.display_name || actorEmail || actorUserId || 'System';

        return {
            userId: actorUserId,
            displayName: actorDisplayName,
            email: actorEmail
        };
    }

    renderActivityLogOverviewContent(log) {
        const actor = this.resolveActivityLogActor(log);

        return this.renderActivityLogMetricGrid([
            {
                label: 'Timestamp',
                value: this.formatActivityLogTimestamp(log.timestamp),
                columnClass: 'col-md-4'
            },
            {
                label: 'Activity',
                value: this.formatActivityType(log.activity_type),
                badgeClass: this.getActivityLogBadgeClass(log.activity_type),
                columnClass: 'col-md-4'
            },
            {
                label: 'Workspace',
                value: this.capitalizeFirst(log.workspace_type || 'N/A'),
                badgeClass: 'bg-secondary',
                columnClass: 'col-md-4'
            },
            {
                label: 'Actor',
                value: actor.displayName,
                columnClass: 'col-md-4'
            },
            {
                label: 'Actor Email',
                value: actor.email,
                columnClass: 'col-md-4'
            },
            {
                label: 'Log ID',
                value: log.id || 'N/A',
                code: true,
                columnClass: 'col-md-4'
            },
            {
                label: 'Actor ID',
                value: actor.userId,
                code: true,
                columnClass: 'col-12'
            }
        ]);
    }

    renderActivityLogSummaryContent(log) {
        const usage = log.usage || {};
        const updatedFields = Object.keys(log.updated_fields || {});
        const summaryFields = [];

        switch (log.activity_type) {
            case 'terms_of_use_accepted':
            case 'terms_of_use_declined':
                summaryFields.push(
                    {
                        label: 'Terms version',
                        value: this.formatTermsOfUseVersion(log.terms_version),
                        columnClass: 'col-12'
                    },
                    {
                        label: 'Frequency',
                        value: this.formatActivityValue(log.frequency),
                        columnClass: 'col-md-6'
                    },
                    {
                        label: 'Source',
                        value: this.formatActivityValue(log.source),
                        columnClass: 'col-md-6'
                    }
                );
                break;
            case 'token_usage':
                summaryFields.push(
                    {
                        label: 'Token Type',
                        value: log.token_type || 'unknown',
                        badgeClass: 'bg-success',
                        columnClass: 'col-md-4'
                    },
                    {
                        label: 'Total Tokens',
                        value: usage.total_tokens,
                        formatter: (value) => this.formatActivityLogNumber(value),
                        columnClass: 'col-md-4'
                    },
                    {
                        label: 'Model',
                        value: usage.model || 'N/A',
                        columnClass: 'col-md-4'
                    },
                    {
                        label: 'Prompt Tokens',
                        value: usage.prompt_tokens,
                        formatter: (value) => this.formatActivityLogNumber(value),
                        columnClass: 'col-md-6'
                    },
                    {
                        label: 'Completion Tokens',
                        value: usage.completion_tokens,
                        formatter: (value) => this.formatActivityLogNumber(value),
                        columnClass: 'col-md-6'
                    }
                );
                break;
            case 'document_creation':
            case 'document_deletion':
                summaryFields.push(
                    {
                        label: 'File Name',
                        value: log.document?.file_name || 'Unknown',
                        columnClass: 'col-12'
                    },
                    {
                        label: 'File Type',
                        value: log.document?.file_type,
                        badgeClass: 'bg-secondary',
                        columnClass: 'col-md-4'
                    }
                );
                break;
            case 'document_metadata_update':
                summaryFields.push(
                    {
                        label: 'File Name',
                        value: log.document?.file_name || 'Unknown',
                        columnClass: 'col-12'
                    },
                    {
                        label: 'Updated Fields',
                        value: updatedFields.join(', '),
                        columnClass: 'col-12'
                    }
                );
                break;
            case 'file_sync':
                summaryFields.push(
                    {
                        label: 'Action',
                        value: this.formatActivityValue(log.action || 'sync_event'),
                        badgeClass: 'bg-info text-dark',
                        columnClass: 'col-md-4'
                    },
                    {
                        label: 'Source',
                        value: log.workspace_context?.source_name || log.additional_context?.source_name || 'Unknown Source',
                        columnClass: 'col-md-4'
                    },
                    {
                        label: 'Scope',
                        value: this.formatActivityValue(log.workspace_context?.scope_type || log.workspace_type || 'workspace'),
                        columnClass: 'col-md-4'
                    },
                    {
                        label: 'Scanned',
                        value: log.additional_context?.counts?.scanned,
                        formatter: (value) => this.formatActivityLogNumber(value),
                        columnClass: 'col-md-4'
                    },
                    {
                        label: 'Queued',
                        value: log.additional_context?.counts?.queued,
                        formatter: (value) => this.formatActivityLogNumber(value),
                        columnClass: 'col-md-4'
                    },
                    {
                        label: 'Failed',
                        value: log.additional_context?.counts?.failed,
                        formatter: (value) => this.formatActivityLogNumber(value),
                        columnClass: 'col-md-4'
                    }
                );
                break;
            case 'conversation_creation':
            case 'conversation_deletion':
            case 'conversation_archival':
                summaryFields.push({
                    label: 'Conversation Title',
                    value: log.conversation?.title || 'Untitled',
                    columnClass: 'col-12'
                });
                break;
            case 'user_login':
                summaryFields.push({
                    label: 'Login Method',
                    value: log.login_method || log.details?.login_method || 'N/A',
                    columnClass: 'col-12'
                });
                break;
            case 'group_status_change':
            case 'public_workspace_status_change':
                summaryFields.push(
                    {
                        label: 'Target',
                        value: log.group?.group_name || log.public_workspace?.workspace_name || log.workspace_context?.public_workspace_name || log.group_name || log.workspace_name || log.public_workspace_name || 'Unknown',
                        columnClass: 'col-12'
                    },
                    {
                        label: 'Previous Status',
                        value: log.status_change?.old_status,
                        badgeClass: 'bg-secondary',
                        columnClass: 'col-md-6'
                    },
                    {
                        label: 'New Status',
                        value: log.status_change?.new_status,
                        badgeClass: 'bg-success',
                        columnClass: 'col-md-6'
                    }
                );
                break;
            default:
                break;
        }

        if (summaryFields.length) {
            return this.renderActivityLogMetricGrid(summaryFields);
        }

        return `<div class="activity-log-summary-text">${this.formatActivityDetails(log)}</div>`;
    }

    renderActivityLogContextContent(log) {
        const workspaceContext = log.workspace_context || {};
        const relatedFields = [
            {
                label: 'Group ID',
                value: workspaceContext.group_id,
                code: true,
                columnClass: 'col-12'
            },
            {
                label: 'Public Workspace ID',
                value: workspaceContext.public_workspace_id,
                code: true,
                columnClass: 'col-12'
            },
            {
                label: 'Group',
                value: log.group?.group_name || log.group_name,
                columnClass: 'col-12'
            },
            {
                label: 'Workspace Name',
                value: log.public_workspace?.workspace_name || workspaceContext.public_workspace_name || log.workspace_name || log.public_workspace_name,
                columnClass: 'col-12'
            },
            {
                label: 'Conversation ID',
                value: log.chat_details?.conversation_id || log.conversation?.conversation_id,
                code: true,
                columnClass: 'col-12'
            },
            {
                label: 'File Sync Source ID',
                value: workspaceContext.source_id,
                code: true,
                columnClass: 'col-12'
            },
            {
                label: 'Message ID',
                value: log.chat_details?.message_id,
                code: true,
                columnClass: 'col-12'
            },
            {
                label: 'Document ID',
                value: log.document?.document_id || log.embedding_details?.document_id,
                code: true,
                columnClass: 'col-12'
            },
            {
                label: 'Embedded File',
                value: log.embedding_details?.file_name,
                columnClass: 'col-12'
            }
        ];

        const visibleFields = relatedFields.filter((field) => field && this.isActivityLogValuePresent(field.value));
        if (!visibleFields.length) {
            return '';
        }

        return this.renderActivityLogMetricGrid(visibleFields);
    }

    renderActivityLogAdditionalContextContent(log) {
        const additionalContext = log.additional_context || {};
        const updatedFields = Object.keys(log.updated_fields || {});
        const metadataFields = [
            {
                label: 'Agent Name',
                value: additionalContext.agent_name,
                columnClass: 'col-md-6'
            },
            {
                label: 'Augmented',
                html: typeof additionalContext.augmented === 'boolean'
                    ? this.renderActivityLogBooleanBadge(additionalContext.augmented, 'Enabled', 'Disabled')
                    : undefined,
                columnClass: 'col-md-6'
            },
            {
                label: 'Reasoning Effort',
                value: additionalContext.reasoning_effort,
                columnClass: 'col-md-6'
            },
            {
                label: 'Requester',
                value: log.requester_email,
                columnClass: 'col-md-6'
            },
            {
                label: 'Approver',
                value: log.approver_email,
                columnClass: 'col-md-6'
            },
            {
                label: 'Old Owner',
                value: log.old_owner_email,
                columnClass: 'col-md-6'
            },
            {
                label: 'New Owner',
                value: log.new_owner_email,
                columnClass: 'col-md-6'
            },
            {
                label: 'Member',
                value: log.member_name || log.member_email || log.removed_member?.name || log.removed_member?.email,
                columnClass: 'col-md-6'
            },
            {
                label: 'Member Role',
                value: log.member_role ? this.capitalizeFirst(String(log.member_role).replace(/_/g, ' ')) : '',
                columnClass: 'col-md-6'
            },
            {
                label: 'Documents Deleted',
                value: log.documents_deleted,
                formatter: (value) => this.formatActivityLogNumber(value),
                columnClass: 'col-md-6'
            },
            {
                label: 'Updated Fields',
                value: updatedFields.join(', '),
                columnClass: 'col-12'
            }
        ].filter((field) => field && this.isActivityLogValuePresent(field.value ?? field.html));

        const sections = [];
        if (metadataFields.length) {
            sections.push(this.renderActivityLogMetricGrid(metadataFields));
        }

        if (this.isActivityLogValuePresent(log.description)) {
            sections.push(`
                <div class="${metadataFields.length ? 'mt-3' : ''}">
                    <div class="activity-log-detail-label">Description</div>
                    <div class="activity-log-detail-value activity-log-summary-text">${this.escapeHtml(log.description)}</div>
                </div>
            `);
        }

        return sections.join('');
    }

    renderActivityLogRawJsonAccordion(prettyJson) {
        return `
            <div class="col-12">
                <div class="accordion" id="rawLogModalAccordion">
                    <div class="accordion-item">
                        <h2 class="accordion-header" id="rawLogJsonHeading">
                            <button class="accordion-button collapsed" id="rawLogJsonToggle" type="button" data-bs-toggle="collapse" data-bs-target="#rawLogJsonCollapse" aria-expanded="false" aria-controls="rawLogJsonCollapse">
                                <i class="bi bi-braces me-2"></i>Raw JSON
                            </button>
                        </h2>
                        <div id="rawLogJsonCollapse" class="accordion-collapse collapse" aria-labelledby="rawLogJsonHeading" data-bs-parent="#rawLogModalAccordion">
                            <div class="accordion-body activity-log-raw-json">
                                <div class="d-flex justify-content-end mb-3">
                                    <button type="button" class="btn btn-sm btn-outline-primary" id="copyRawLogJsonBtn" onclick="window.controlCenter.copyRawLogToClipboard()">
                                        <i class="bi bi-clipboard me-1"></i>Copy JSON
                                    </button>
                                </div>
                                <pre id="rawLogModalJson">${this.escapeHtml(prettyJson)}</pre>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        `;
    }

    renderActivityLogModal(log, prettyJson) {
        const overviewContent = this.renderActivityLogOverviewContent(log);
        const summaryContent = this.renderActivityLogSummaryContent(log);
        const contextContent = this.renderActivityLogContextContent(log);
        const additionalContextContent = this.renderActivityLogAdditionalContextContent(log);
        const activityBadge = `<span class="badge bg-light text-dark">${this.escapeHtml(this.formatActivityType(log.activity_type))}</span>`;
        const sections = [
            this.renderActivityLogSection('col-12', 'Overview', 'bi-journal-text', 'bg-primary text-white', overviewContent, activityBadge),
            this.renderActivityLogSection('col-lg-6', 'Activity Summary', 'bi-card-checklist', 'bg-success text-white', summaryContent),
            this.renderActivityLogSection('col-lg-6', 'Context & Related IDs', 'bi-diagram-3', 'bg-info text-white', contextContent),
            this.renderActivityLogSection('col-12', 'Additional Context', 'bi-sliders2', 'bg-warning text-dark', additionalContextContent),
            this.renderActivityLogRawJsonAccordion(prettyJson)
        ].filter(Boolean);

        return `<div class="row g-3">${sections.join('')}</div>`;
    }

    showRawLogModal(logIndex) {
        if (!this.currentActivityLogs || !this.currentActivityLogs[logIndex]) {
            showToast('Log data not available', 'warning');
            return;
        }

        const log = this.currentActivityLogs[logIndex];
        const modalBody = document.getElementById('rawLogModalBody');
        const modalTitle = document.getElementById('rawLogModalTitle');
        
        if (!modalBody || !modalTitle) {
            showToast('Modal elements not found', 'danger');
            return;
        }

        const activityType = this.formatActivityType(log.activity_type);
        const timestamp = this.formatActivityLogTimestamp(log.timestamp);
        modalTitle.innerHTML = `<i class="bi bi-journal-text me-2"></i>${this.escapeHtml(activityType)}<span class="text-muted fs-6 ms-2">${this.escapeHtml(timestamp)}</span>`;

        this.currentRawLogJson = JSON.stringify(log, null, 2);
        modalBody.innerHTML = this.renderActivityLogModal(log, this.currentRawLogJson);

        const modal = new bootstrap.Modal(document.getElementById('rawLogModal'));
        modal.show();
    }

    copyRawLogToClipboard() {
        const rawLogText = this.currentRawLogJson || document.getElementById('rawLogModalJson')?.textContent;
        if (!rawLogText) {
            showToast('No log data to copy', 'warning');
            return;
        }

        navigator.clipboard.writeText(rawLogText).then(() => {
            this.showToast('Log JSON copied to clipboard', 'success');
        }).catch(err => {
            console.error('Failed to copy:', err);
            showToast('Failed to copy to clipboard', 'danger');
        });
    }

    escapeHtml(text) {
        // Handle undefined, null, or non-string values
        if (text === undefined || text === null) {
            return '';
        }
        // Convert to string if not already
        text = String(text);
        
        const map = {
            '&': '&amp;',
            '<': '&lt;',
            '>': '&gt;',
            '"': '&quot;',
            "'": '&#039;'
        };
        return text.replace(/[&<>"']/g, m => map[m]);
    }
    
    destroyAllCharts() {
        // Destroy all chart instances
        if (this.loginsChart) {
            this.loginsChart.destroy();
            this.loginsChart = null;
        }
        if (this.chatsChart) {
            this.chatsChart.destroy();
            this.chatsChart = null;
        }
        if (this.documentsChart) {
            this.documentsChart.destroy();
            this.documentsChart = null;
        }
        if (this.tokensChart) {
            this.tokensChart.destroy();
            this.tokensChart = null;
        }
        if (this.personalDocumentsChart) {
            this.personalDocumentsChart.destroy();
            this.personalDocumentsChart = null;
        }
        if (this.groupDocumentsChart) {
            this.groupDocumentsChart.destroy();
            this.groupDocumentsChart = null;
        }
        if (appSettings?.enable_debug_logging) {
            console.log('🔍 [Frontend Debug] All charts destroyed');
        }
    }
    
    showAllChartsError() {
        // Show error for all four charts
        this.showChartError('loginsChart', 'logins');
        this.showChartError('chatsChart', 'chats');
        this.showChartError('documentsChart', 'documents');
        this.showChartError('tokensChart', 'tokens');
        
        // Ensure main loading overlay is hidden when showing error
        this.showLoading(false);
        if (appSettings?.enable_debug_logging) {
            console.log('🔍 [Frontend Debug] Main loading overlay hidden after all charts error');
        }
    }
    
    showChartError(canvasId, chartType) {
        const canvas = document.getElementById(canvasId);
        const chartProperty = chartType + 'Chart';
        
        if (canvas) {
            // Hide canvas
            canvas.style.display = 'none';
            
            // Destroy existing chart if it exists
            if (this[chartProperty]) {
                this[chartProperty].destroy();
                this[chartProperty] = null;
            }
            
            // Find the chart container (parent of canvas)
            const chartContainer = canvas.parentElement;
            if (chartContainer) {
                chartContainer.innerHTML = `
                    <canvas id="${canvasId}" style="display: none;"></canvas>
                    <div class="d-flex flex-column justify-content-center align-items-center h-100 text-muted">
                        <i class="bi bi-exclamation-triangle fs-3 mb-2"></i>
                        <p class="small">Unable to load ${chartType}</p>
                        <button class="btn btn-outline-primary btn-sm" onclick="window.controlCenter.loadActivityTrends()">
                            <i class="bi bi-arrow-clockwise me-1"></i>Retry
                        </button>
                    </div>
                `;
            }
        }
    }
    
    async loadGroups() {
        console.log('🔄 ControlCenter.loadGroups() called - using direct API approach like loadUsers()');
        
        const tbody = document.getElementById('groupsTableBody');
        if (!tbody) {
            console.warn('⚠️  Groups table body not found');
            return;
        }
        
        // Show loading state like users do
        tbody.innerHTML = `
            <tr>
                <td colspan="8" class="text-center py-4">
                    <div class="spinner-border text-primary" role="status">
                        <span class="visually-hidden">Loading...</span>
                    </div>
                    <div class="mt-2">Loading groups...</div>
                </td>
            </tr>
        `;
        
        try {
            // Get current filter values like users do
            this.groupSearchTerm = document.getElementById('groupSearchInput')?.value || '';
            this.groupStatusFilter = document.getElementById('groupStatusFilterSelect')?.value || 'all';
            this.groupsPerPage = this.getManagementPageSize(
                document.getElementById('groupManagementPerPageSelect')?.value,
                this.groupsPerPage
            );
            
            // Build API URL with filters - same pattern as loadUsers
            // Use cached metrics by default (force_refresh=false) to get pre-calculated data
            const params = new URLSearchParams({
                page: this.groupPage,
                per_page: this.groupsPerPage,
                search: this.groupSearchTerm,
                status_filter: this.groupStatusFilter,
                force_refresh: 'false'  // Use cached metrics for performance
            });
            
            console.log('📡 Fetching groups from API:', `/api/admin/control-center/groups?${params}`);
            
            const response = await fetch(`/api/admin/control-center/groups?${params}`);
            
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}: ${response.statusText}`);
            }
            
            const data = await response.json();
            console.log('📊 Groups data received:', {
                groupCount: data.groups ? data.groups.length : 0,
                sampleGroup: data.groups && data.groups[0] ? {
                    id: data.groups[0].id,
                    name: data.groups[0].name,
                    hasCachedMetrics: !!data.groups[0].activity,
                    storageSize: data.groups[0].activity?.document_metrics?.storage_account_size
                } : null
            });
            
            // Render groups data directly like users
            this.groupPage = Number(data.pagination?.page || this.groupPage);
            this.renderGroups(data.groups || []);
            this.renderGroupsPagination(data.pagination);
            
            console.log('✅ Groups loaded and rendered successfully');
            
        } catch (error) {
            console.error('❌ Error loading groups:', error);
            
            // Show error state like users do
            // xss-check: ignore reviewed legacy static table shell; dynamic error text is escaped before interpolation.
            tbody.innerHTML = `
                <tr>
                    <td colspan="8" class="text-center py-4 text-danger">
                        <i class="bi bi-exclamation-triangle" style="font-size: 2rem;"></i>
                        <div class="mt-2">Error loading groups: ${this.escapeHtml(error.message)}</div>
                        <button class="btn btn-sm btn-outline-primary mt-2" onclick="window.controlCenter.loadGroups()">
                            <i class="bi bi-arrow-clockwise me-1"></i>Retry
                        </button>
                    </td>
                </tr>
            `;
        }
    }

    renderGroups(groups) {
        const tbody = document.getElementById('groupsTableBody');
        if (!tbody) return;
        
        console.log('🎨 Rendering', groups.length, 'groups');
        
        if (groups.length === 0) {
            // xss-check: ignore reviewed legacy static empty table shell with no untrusted interpolation.
            tbody.innerHTML = `
                <tr>
                    <td colspan="8" class="text-center py-4">
                        <i class="bi bi-collection" style="font-size: 2rem; color: var(--bs-secondary);"></i>
                        <div class="mt-2">No groups found</div>
                    </td>
                </tr>
            `;
            this.updateVisibleSelectionState('.group-checkbox', 'selectAllGroups');
            this.updateGroupBulkActionButton();
            return;
        }
        
        // Render groups using the same pattern as users
        tbody.innerHTML = groups.map(group => this.createGroupRow(group)).join('');
        
        // Add event listeners to checkboxes
        const checkboxes = tbody.querySelectorAll('.group-checkbox');
        checkboxes.forEach(checkbox => {
            checkbox.addEventListener('change', (e) => {
                if (e.target.checked) {
                    this.selectedGroups.add(e.target.value);
                } else {
                    this.selectedGroups.delete(e.target.value);
                }
                this.updateVisibleSelectionState('.group-checkbox', 'selectAllGroups');
                this.updateGroupBulkActionButton();
            });
        });
        
        // Update bulk action button state
        this.updateVisibleSelectionState('.group-checkbox', 'selectAllGroups');
        this.updateGroupBulkActionButton();
        
        // Initialize sorting after data is loaded
        if (!window.groupTableSorter) {
            window.groupTableSorter = new GroupTableSorter('groupsTable');
        }
    }
    
    createGroupRow(group) {
        // Format storage size
        const storageSize = group.metrics?.document_metrics?.storage_account_size || group.activity?.document_metrics?.storage_account_size || 0;
        const storageSizeFormatted = storageSize > 0 ? this.formatBytes(storageSize) : '0 B';
        
        // Format AI search size
        const aiSearchSize = group.metrics?.document_metrics?.ai_search_size || group.activity?.document_metrics?.ai_search_size || 0;
        const aiSearchSizeFormatted = aiSearchSize > 0 ? this.formatBytes(aiSearchSize) : '0 B';
        
        // Get document metrics
        const totalDocs = group.metrics?.document_metrics?.total_documents || group.activity?.document_metrics?.total_documents || 0;
        const tokenTotal = this.getGroupTokenTotal(group);
        const tokenTotalFormatted = tokenTotal.toLocaleString();
        
        // Get group info
        const memberCount = group.member_count || (group.users ? group.users.length : 0);
        const ownerName = group.owner?.displayName || group.owner?.display_name || 'Unknown';
        const ownerEmail = group.owner?.email || '';
        
        // Get status and format badge
        const status = group.status || 'active';
        const statusConfig = {
            'active': { class: 'bg-success', text: 'Active' },
            'locked': { class: 'bg-warning text-dark', text: 'Locked' },
            'upload_disabled': { class: 'bg-info text-dark', text: 'Upload Disabled' },
            'inactive': { class: 'bg-secondary', text: 'Inactive' }
        };
        const statusInfo = statusConfig[status] || statusConfig['active'];
        const isSelected = this.selectedGroups.has(group.id);
        
        return `
            <tr>
                <td>
                    <input type="checkbox" class="form-check-input group-checkbox" value="${group.id}" ${isSelected ? 'checked' : ''}>
                </td>
                <td>
                    <div class="fw-semibold">${this.escapeHtml(group.name || 'Unnamed Group')}</div>
                    <div class="text-muted small">${this.escapeHtml(group.description || 'No description')}</div>
                    <div class="text-muted small">ID: ${group.id}</div>
                </td>
                <td>
                    <div>${this.escapeHtml(ownerName)}</div>
                    <div class="text-muted small">${this.escapeHtml(ownerEmail)}</div>
                </td>
                <td>
                    <div class="small"><strong>${memberCount}</strong> member${memberCount === 1 ? '' : 's'}</div>
                </td>
                <td>
                    <span class="badge ${statusInfo.class}">${statusInfo.text}</span>
                </td>
                <td>
                    <div class="small">
                        <div><strong>Total Docs:</strong> ${totalDocs}</div>
                        <div><strong>AI Search:</strong> ${aiSearchSizeFormatted}</div>
                        <div><strong>Storage:</strong> ${storageSizeFormatted}</div>
                        ${storageSize > 0 ? '<div class="text-muted">(Enhanced)</div>' : ''}
                        ${this.renderKnowledgeGraphMetrics(group.activity?.document_metrics, group.activity?.knowledge_graph)}
                    </div>
                </td>
                <td>
                    <div class="small"><strong>${tokenTotalFormatted}</strong> token${tokenTotal === 1 ? '' : 's'}</div>
                </td>
                <td>
                    <button class="btn btn-outline-primary btn-sm" onclick="GroupManager.manageGroup('${group.id}')">
                        <i class="bi bi-gear me-1"></i>Manage
                    </button>
                </td>
            </tr>
        `;
    }

    getGroupTokenTotal(group) {
        const tokenTotal = Number(
            group.token_total
            ?? group.total_tokens
            ?? group.metrics?.token_metrics?.total_tokens
            ?? group.activity?.token_metrics?.total_tokens
            ?? 0
        );

        if (!Number.isFinite(tokenTotal) || tokenTotal < 0) {
            return 0;
        }

        return Math.trunc(tokenTotal);
    }
    
    formatBytes(bytes) {
        if (bytes === 0) return '0 B';
        const k = 1024;
        const sizes = ['B', 'KB', 'MB', 'GB', 'TB'];
        const i = Math.floor(Math.log(bytes) / Math.log(k));
        return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
    }
    
    manageGroup(groupId) {
        // Call the GroupManager's manageGroup function directly
        console.log('ControlCenter.manageGroup() redirecting to GroupManager.manageGroup()');
        if (typeof GroupManager !== 'undefined' && GroupManager.manageGroup) {
            GroupManager.manageGroup(groupId);
        } else {
            console.error('GroupManager not found or manageGroup method not available');
            showToast('Group management functionality is not available', 'danger');
        }
    }

    // Public Workspaces Management Methods
    async loadPublicWorkspaces() {
        console.log('🌐 ControlCenter.loadPublicWorkspaces() called - using same approach as loadGroups()');
        
        const tbody = document.getElementById('publicWorkspacesTableBody');
        if (!tbody) {
            console.warn('⚠️  Public workspaces table body not found');
            return;
        }
        
        // Show loading state like groups do
        tbody.innerHTML = `
            <tr>
                <td colspan="7" class="text-center py-4">
                    <div class="spinner-border text-primary" role="status">
                        <span class="visually-hidden">Loading...</span>
                    </div>
                    <div class="mt-2">Loading public workspaces...</div>
                </td>
            </tr>
        `;
        
        try {
            // Get current filter values like groups do
            this.publicWorkspaceSearchTerm = document.getElementById('publicWorkspaceSearchInput')?.value || '';
            this.publicWorkspaceStatusFilter = document.getElementById('publicWorkspaceStatusFilterSelect')?.value || 'all';
            this.publicWorkspacesPerPage = this.getManagementPageSize(
                document.getElementById('publicWorkspaceManagementPerPageSelect')?.value,
                this.publicWorkspacesPerPage
            );
            
            // Build API URL with filters - same pattern as loadGroups
            // Use cached metrics by default (force_refresh=false) to get pre-calculated data
            const params = new URLSearchParams({
                page: this.publicWorkspacePage,
                per_page: this.publicWorkspacesPerPage,
                search: this.publicWorkspaceSearchTerm,
                status_filter: this.publicWorkspaceStatusFilter,
                force_refresh: 'false'  // Use cached metrics for performance
            });
            
            console.log('📡 Fetching public workspaces from API:', `/api/admin/control-center/public-workspaces?${params}`);
            
            const response = await fetch(`/api/admin/control-center/public-workspaces?${params}`);
            
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}: ${response.statusText}`);
            }
            
            const data = await response.json();
            console.log('📊 Public workspaces data received:', {
                workspaceCount: data.workspaces ? data.workspaces.length : 0,
                sampleWorkspace: data.workspaces && data.workspaces[0] ? {
                    id: data.workspaces[0].id,
                    name: data.workspaces[0].name,
                    hasCachedMetrics: !!data.workspaces[0].activity,
                    storageSize: data.workspaces[0].activity?.document_metrics?.storage_account_size
                } : null
            });
            
            // Render workspaces data directly like groups
            this.publicWorkspacePage = Number(data.pagination?.page || this.publicWorkspacePage);
            this.renderPublicWorkspaces(data.workspaces || []);
            this.renderPublicWorkspacesPagination(data.pagination);
            
            console.log('✅ Public workspaces loaded and rendered successfully');
            
        } catch (error) {
            console.error('❌ Error loading public workspaces:', error);
            
            // Show error state like groups do
            tbody.innerHTML = `
                <tr>
                    <td colspan="7" class="text-center py-4 text-danger">
                        <i class="bi bi-exclamation-triangle" style="font-size: 2rem;"></i>
                        <div class="mt-2">Error loading public workspaces: ${error.message}</div>
                        <button class="btn btn-sm btn-outline-primary mt-2" onclick="window.controlCenter.loadPublicWorkspaces()">
                            <i class="bi bi-arrow-clockwise me-1"></i>Retry
                        </button>
                    </td>
                </tr>
            `;
        }
    }

    renderPublicWorkspaces(workspaces) {
        const tbody = document.getElementById('publicWorkspacesTableBody');
        if (!tbody) return;
        
        console.log('🎨 Rendering', workspaces.length, 'public workspaces');
        
        if (workspaces.length === 0) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="7" class="text-center py-4">
                        <i class="bi bi-globe" style="font-size: 2rem; color: var(--bs-secondary);"></i>
                        <div class="mt-2">No public workspaces found</div>
                    </td>
                </tr>
            `;
            this.updateVisibleSelectionState('.public-workspace-checkbox', 'selectAllPublicWorkspaces');
            this.updatePublicWorkspaceBulkActionButton();
            return;
        }
        
        // Render workspaces using the same pattern as groups
        tbody.innerHTML = workspaces.map(workspace => this.createPublicWorkspaceRow(workspace)).join('');
        
        // Add event listeners to checkboxes
        const checkboxes = tbody.querySelectorAll('.public-workspace-checkbox');
        checkboxes.forEach(checkbox => {
            checkbox.addEventListener('change', (e) => {
                if (e.target.checked) {
                    this.selectedPublicWorkspaces.add(e.target.value);
                } else {
                    this.selectedPublicWorkspaces.delete(e.target.value);
                }
                this.updateVisibleSelectionState('.public-workspace-checkbox', 'selectAllPublicWorkspaces');
                this.updatePublicWorkspaceBulkActionButton();
            });
        });
        
        // Update bulk action button state
        this.updateVisibleSelectionState('.public-workspace-checkbox', 'selectAllPublicWorkspaces');
        this.updatePublicWorkspaceBulkActionButton();

        // Initialize sorting after data is loaded, matching the group table behavior.
        if (!window.publicWorkspaceTableSorter) {
            window.publicWorkspaceTableSorter = new GroupTableSorter('publicWorkspacesTable');
        }
    }
    
    createPublicWorkspaceRow(workspace) {
        // Format storage size
        const storageSize = workspace.activity?.document_metrics?.storage_account_size || 0;
        const storageSizeFormatted = storageSize > 0 ? this.formatBytes(storageSize) : '0 B';
        
        // Format AI search size
        const aiSearchSize = workspace.activity?.document_metrics?.ai_search_size || 0;
        const aiSearchSizeFormatted = aiSearchSize > 0 ? this.formatBytes(aiSearchSize) : '0 B';
        
        // Get document metrics
        const totalDocs = workspace.activity?.document_metrics?.total_documents || 0;
        
        // Get workspace info
        const memberCount = workspace.member_count || 0;
        const ownerName = workspace.owner?.displayName || workspace.owner?.display_name || workspace.owner_name || 'Unknown';
        const ownerEmail = workspace.owner?.email || workspace.owner_email || '';
        
        // Get status and format badge
        const status = workspace.status || 'active';
        const statusConfig = {
            'active': { class: 'bg-success', text: 'Active' },
            'locked': { class: 'bg-warning text-dark', text: 'Locked' },
            'upload_disabled': { class: 'bg-info text-dark', text: 'Upload Disabled' },
            'inactive': { class: 'bg-secondary', text: 'Inactive' }
        };
        const statusInfo = statusConfig[status] || statusConfig['active'];
        const isSelected = this.selectedPublicWorkspaces.has(workspace.id);
        
        return `
            <tr>
                <td>
                    <input type="checkbox" class="form-check-input public-workspace-checkbox" value="${workspace.id}" ${isSelected ? 'checked' : ''}>
                </td>
                <td>
                    <div class="fw-semibold">${this.escapeHtml(workspace.name || 'Unnamed Workspace')}</div>
                    <div class="text-muted small">${this.escapeHtml(workspace.description || 'No description')}</div>
                    <div class="text-muted small">ID: ${this.escapeHtml(workspace.id)}</div>
                </td>
                <td>
                    <div>${this.escapeHtml(ownerName)}</div>
                    <div class="text-muted small">${this.escapeHtml(ownerEmail)}</div>
                </td>
                <td>
                    <div class="small"><strong>${memberCount}</strong> member${memberCount !== 1 ? 's' : ''}</div>
                </td>
                <td>
                    <span class="badge ${statusInfo.class}">${statusInfo.text}</span>
                </td>
                <td>
                    <div class="small">
                        <div><strong>Total Docs:</strong> ${totalDocs}</div>
                        <div><strong>AI Search:</strong> ${aiSearchSizeFormatted}</div>
                        <div><strong>Storage:</strong> ${storageSizeFormatted}</div>
                        ${workspace.activity?.document_metrics?.storage_account_size > 0 ? '<div class="text-muted">(Enhanced)</div>' : ''}
                        ${this.renderKnowledgeGraphMetrics(workspace.activity?.document_metrics, workspace.activity?.knowledge_graph)}
                    </div>
                </td>
                <td>
                    <button class="btn btn-outline-primary btn-sm" onclick="window.controlCenter.managePublicWorkspace('${workspace.id}')">
                        <i class="bi bi-gear me-1"></i>Manage
                    </button>
                </td>
            </tr>
        `;
    }
    
    managePublicWorkspace(workspaceId) {
        console.log('Managing workspace:', workspaceId);
        if (window.WorkspaceManager) {
            WorkspaceManager.manageWorkspace(workspaceId);
        } else {
            showToast('Workspace manager not loaded', 'danger');
        }
    }

    searchPublicWorkspaces(searchTerm) {
        this.publicWorkspaceSearchTerm = searchTerm || '';
        this.publicWorkspacePage = 1;
        clearTimeout(this.publicWorkspaceSearchTimeout);
        this.publicWorkspaceSearchTimeout = setTimeout(() => {
            this.loadPublicWorkspaces();
        }, 300);
    }

    filterPublicWorkspacesByStatus(status) {
        this.publicWorkspaceStatusFilter = status || 'all';
        this.publicWorkspacePage = 1;
        this.loadPublicWorkspaces();
    }

    refreshPublicWorkspaces() {
        console.log('🌐 Refreshing public workspaces with fresh data...');
        
        // Get current search and filter values
        const searchInput = document.getElementById('publicWorkspaceSearchInput');
        const statusSelect = document.getElementById('publicWorkspaceStatusFilterSelect');
        
        this.publicWorkspaceSearchTerm = searchInput ? searchInput.value.trim() : '';
        this.publicWorkspaceStatusFilter = statusSelect ? statusSelect.value : 'all';
        this.publicWorkspacesPerPage = this.getManagementPageSize(
            document.getElementById('publicWorkspaceManagementPerPageSelect')?.value,
            this.publicWorkspacesPerPage
        );
        
        // Build API URL with force_refresh=true
        const params = new URLSearchParams({
            page: this.publicWorkspacePage,
            per_page: this.publicWorkspacesPerPage,
            search: this.publicWorkspaceSearchTerm,
            status_filter: this.publicWorkspaceStatusFilter,
            force_refresh: 'true'  // Force fresh calculation
        });
        
        fetch(`/api/admin/control-center/public-workspaces?${params}`)
            .then(response => {
                if (!response.ok) {
                    throw new Error(`HTTP ${response.status}: ${response.statusText}`);
                }
                return response.json();
            })
            .then(data => {
                console.log('🌍 Refreshed public workspaces data received:', data);
                this.publicWorkspacePage = Number(data.pagination?.page || this.publicWorkspacePage);
                this.renderPublicWorkspaces(data.workspaces || []);
                this.renderPublicWorkspacesPagination(data.pagination);
                
                // Show success message
                this.showAlert('success', 'Public workspaces refreshed successfully');
            })
            .catch(error => {
                console.error('Error refreshing public workspaces:', error);
                this.showAlert('danger', `Error refreshing public workspaces: ${error.message}`);
            });
    }

    async exportGroupsToCSV() {
        try {
            // Show loading state
            const exportBtn = document.getElementById('exportGroupsBtn');
            exportBtn.disabled = true;
            exportBtn.innerHTML = '<i class="bi bi-hourglass-split me-1"></i>Exporting...';
            
            // Get all groups data
            const response = await fetch('/api/admin/control-center/groups?all=true&force_refresh=false');
            if (!response.ok) {
                throw new Error(`Failed to fetch groups: ${response.status}`);
            }
            
            const data = await response.json();
            if (!data.success) {
                throw new Error(data.message || 'Failed to fetch groups');
            }
            
            // Convert groups data to CSV
            const csvContent = this.convertGroupsToCSV(data.groups || []);
            
            // Create and download CSV file
            const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
            const link = document.createElement('a');
            const url = URL.createObjectURL(blob);
            link.setAttribute('href', url);
            
            // Generate filename with current date
            const now = new Date();
            const dateStr = now.toISOString().split('T')[0]; // YYYY-MM-DD format
            link.setAttribute('download', `groups_export_${dateStr}.csv`);
            
            // Trigger download
            link.style.visibility = 'hidden';
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            
            this.showAlert('success', `Successfully exported ${data.groups?.length || 0} groups to CSV`);
            
        } catch (error) {
            console.error('Export error:', error);
            this.showAlert('danger', `Export failed: ${error.message}`);
        } finally {
            // Restore button state
            const exportBtn = document.getElementById('exportGroupsBtn');
            if (exportBtn) {
                exportBtn.disabled = false;
                exportBtn.innerHTML = '<i class="bi bi-download me-1"></i>Export';
            }
        }
    }

    async exportPublicWorkspacesToCSV() {
        try {
            // Show loading state
            const exportBtn = document.getElementById('exportPublicWorkspacesBtn');
            exportBtn.disabled = true;
            exportBtn.innerHTML = '<i class="bi bi-hourglass-split me-1"></i>Exporting...';
            
            // Get all public workspaces data
            const response = await fetch('/api/admin/control-center/public-workspaces?all=true&force_refresh=false');
            if (!response.ok) {
                throw new Error(`Failed to fetch public workspaces: ${response.status}`);
            }
            
            const data = await response.json();
            if (!data.success) {
                throw new Error(data.message || 'Failed to fetch public workspaces');
            }
            
            // Convert workspaces data to CSV
            const csvContent = this.convertPublicWorkspacesToCSV(data.workspaces || []);
            
            // Create and download CSV file
            const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
            const link = document.createElement('a');
            const url = URL.createObjectURL(blob);
            link.setAttribute('href', url);
            
            // Generate filename with current date
            const now = new Date();
            const dateStr = now.toISOString().split('T')[0]; // YYYY-MM-DD format
            link.setAttribute('download', `public_workspaces_export_${dateStr}.csv`);
            
            // Trigger download
            link.style.visibility = 'hidden';
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            
            this.showAlert('success', `Successfully exported ${data.workspaces?.length || 0} public workspaces to CSV`);
            
        } catch (error) {
            console.error('Export error:', error);
            this.showAlert('danger', `Export failed: ${error.message}`);
        } finally {
            // Restore button state
            const exportBtn = document.getElementById('exportPublicWorkspacesBtn');
            if (exportBtn) {
                exportBtn.disabled = false;
                exportBtn.innerHTML = '<i class="bi bi-download me-1"></i>Export';
            }
        }
    }
    
    showAlert(type, message) {
        // Create alert element
        const alertDiv = document.createElement('div');
        alertDiv.className = `alert alert-${type} alert-dismissible fade show position-fixed`;
        alertDiv.style.cssText = 'top: 20px; right: 20px; z-index: 9999; min-width: 300px;';
        alertDiv.innerHTML = `
            ${message}
            <button type="button" class="btn-close" data-bs-dismiss="alert" aria-label="Close"></button>
        `;
        
        // Add to page
        document.body.appendChild(alertDiv);
        
        // Auto-remove after 5 seconds
        setTimeout(() => {
            if (alertDiv.parentNode) {
                alertDiv.remove();
            }
        }, 5000);
    }
}

// Global functions for refresh functionality
async function refreshControlCenterData() {
    console.log('Refresh function called');
    
    const refreshBtn = document.getElementById('refreshDataBtn');
    const refreshBtnText = document.getElementById('refreshBtnText');
    
    console.log('Elements found:', {
        refreshBtn: !!refreshBtn,
        refreshBtnText: !!refreshBtnText
    });
    
    // Check if elements exist
    if (!refreshBtn || !refreshBtnText) {
        console.error('Refresh button elements not found');
        console.log('Available elements:', {
            refreshDataBtn: document.getElementById('refreshDataBtn'),
            refreshBtnText: document.getElementById('refreshBtnText'),
            allButtons: document.querySelectorAll('button'),
            elementsWithRefresh: document.querySelectorAll('[id*="refresh"]')
        });
        showAlert('Refresh button not found. Please reload the page.', 'danger');
        return;
    }
    
    const originalText = refreshBtnText ? refreshBtnText.textContent : 'Refresh Data';
    const iconElement = refreshBtn ? refreshBtn.querySelector('i') : null;
    
    try {
        // Update button state
        refreshBtn.disabled = true;
        refreshBtnText.textContent = 'Refreshing...';
        if (iconElement) {
            iconElement.className = 'bi bi-arrow-repeat me-1 fa-spin';
        }
        
        // Call refresh API
        const response = await fetch('/api/admin/control-center/refresh', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            }
        });
        
        if (!response.ok) {
            throw new Error(`HTTP error! status: ${response.status}`);
        }
        
        const result = await response.json();
        
        if (result.success) {
            // Say how many users, groups and public workspaces were refreshed
            const usersMsg = `${result.refreshed_users} users`;
            const groupsMsg = `${result.refreshed_groups || 0} groups`;
            const workspacesMsg = `${result.refreshed_public_workspaces || 0} public workspaces`;
            showAlert(`Data refreshed successfully! Updated ${usersMsg}, ${groupsMsg} and ${workspacesMsg}.`, 'success');
            
            console.log('🎉 Data refresh completed:', {
                refreshed_users: result.refreshed_users,
                refreshed_groups: result.refreshed_groups,
                refreshed_public_workspaces: result.refreshed_public_workspaces,
                timestamp: new Date().toISOString()
            });
            
            // Update last refresh timestamp
            await loadRefreshStatus();
            
            console.log('🔄 Starting UI refresh...');
            // Refresh the currently active tab content
            await refreshActiveTabContent();
            
            console.log('✅ Data refresh and view refresh completed successfully');
        } else {
            throw new Error(result.message || 'Failed to refresh data');
        }
        
    } catch (error) {
        console.error('Error refreshing data:', error);
        showAlert(`Failed to refresh data: ${error.message}`, 'danger');
    } finally {
        // Restore button state
        if (refreshBtn) {
            refreshBtn.disabled = false;
        }
        if (refreshBtnText) {
            refreshBtnText.textContent = originalText;
        }
        if (iconElement) {
            iconElement.className = 'bi bi-arrow-clockwise me-1';
        }
    }
}

async function loadRefreshStatus() {
    // Only admins can see refresh status
    if (window.hasControlCenterAdmin !== true) {
        return;
    }
    
    try {
        const response = await fetch('/api/admin/control-center/refresh-status');
        if (!response.ok) {
            console.error('Failed to load refresh status:', response.status);
            return;
        }

        const result = await response.json();
        const resolvedViewerTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
        const viewerTimezone = resolvedViewerTimezone || 'local time';
        const timestampFormatOptions = {
            dateStyle: 'medium',
            timeStyle: 'short',
        };
        if (resolvedViewerTimezone) {
            timestampFormatOptions.timeZone = resolvedViewerTimezone;
        }
        const lastRefreshElement = document.getElementById('lastRefreshTime');
        const autoRefreshInfoElement = document.getElementById('autoRefreshInfo');
        const autoRefreshStatusElement = document.getElementById('autoRefreshStatus');

        if (lastRefreshElement) {
            if (result.last_refresh) {
                const lastRefresh = new Date(result.last_refresh);
                lastRefreshElement.textContent = Number.isNaN(lastRefresh.getTime())
                    ? 'Unavailable'
                    : `${lastRefresh.toLocaleString([], timestampFormatOptions)} (${viewerTimezone})`;
            } else {
                lastRefreshElement.textContent = 'Never';
            }
        }

        if (autoRefreshInfoElement && autoRefreshStatusElement) {
            if (result.auto_refresh_enabled) {
                let statusText = `Auto-refresh: daily at ${result.auto_refresh_time} ${result.auto_refresh_timezone}`;
                if (result.auto_refresh_next_run_utc) {
                    const nextRun = new Date(result.auto_refresh_next_run_utc);
                    if (!Number.isNaN(nextRun.getTime())) {
                        statusText += ` (next: ${nextRun.toLocaleString([], timestampFormatOptions)} ${viewerTimezone})`;
                    }
                }
                autoRefreshStatusElement.textContent = statusText;
                autoRefreshInfoElement.classList.remove('d-none');
            } else {
                autoRefreshInfoElement.classList.add('d-none');
            }
        }
    } catch (error) {
        console.error('Error loading refresh status:', error);
        const lastRefreshElement = document.getElementById('lastRefreshTime');
        if (lastRefreshElement) {
            lastRefreshElement.textContent = 'Error loading';
        }
    }
}

async function refreshActiveTabContent() {
    try {
        console.log('🔄 Refreshing active tab content...');
        
        // Check which tab is currently active
        const activeTab = document.querySelector('.nav-link.active');
        const activeTabContent = document.querySelector('.tab-pane.active');
        
        console.log('🔍 Tab detection:', {
            activeTab: activeTab ? activeTab.id : 'none',
            activeTabContent: activeTabContent ? activeTabContent.id : 'none',
            allTabs: Array.from(document.querySelectorAll('.nav-link')).map(t => ({id: t.id, active: t.classList.contains('active')})),
            windowControlCenter: !!window.controlCenter,
            groupManager: typeof GroupManager !== 'undefined'
        });
        
        if (!activeTab) {
            console.log('📝 No active tab found, checking for direct content...');
            // If no tabs (sidebar navigation), refresh both users and groups
            if (window.controlCenter && window.controlCenter.loadUsers) {
                console.log('👤 Refreshing users in sidebar mode...');
                await window.controlCenter.loadUsers();
            }
            
            if (window.controlCenter && window.controlCenter.loadGroups) {
                console.log('👥 Refreshing groups in sidebar mode...');
                await window.controlCenter.loadGroups();
            }
            return;
        }
        
        const tabId = activeTab ? activeTab.id : null;
        console.log('🎯 Active tab detected:', tabId);
        
        // Refresh content based on active tab
        switch (tabId) {
            case 'dashboard-tab':
                console.log('Refreshing dashboard content...');
                // Refresh dashboard stats if available
                if (window.controlCenter && window.controlCenter.refreshStats) {
                    await window.controlCenter.refreshStats();
                }
                break;
                
            case 'users-tab':
                console.log('Refreshing users table...');
                // Refresh users table
                if (window.controlCenter && window.controlCenter.loadUsers) {
                    await window.controlCenter.loadUsers();
                }
                break;
                
            case 'groups-tab':
                console.log('👥 Refreshing groups content...');
                // Refresh groups using ControlCenter method (same pattern as users)
                if (window.controlCenter && window.controlCenter.loadGroups) {
                    await window.controlCenter.loadGroups();
                }
                break;
                
            case 'workspaces-tab':
                console.log('Refreshing workspaces content...');
                // Refresh public workspaces if available
                if (window.controlCenter && window.controlCenter.loadPublicWorkspaces) {
                    await window.controlCenter.loadPublicWorkspaces();
                }
                break;
                
            case 'activity-tab':
                console.log('Refreshing activity trends...');
                // Refresh activity trends if available
                if (window.controlCenter && window.controlCenter.loadActivityTrends) {
                    await window.controlCenter.loadActivityTrends();
                }
                break;
                
            default:
                console.log('🤔 Unknown or no active tab, attempting to refresh all content...');
                // Default fallback - refresh both users and groups using ControlCenter methods
                if (window.controlCenter && window.controlCenter.loadUsers) {
                    console.log('👤 Fallback: Refreshing users');
                    await window.controlCenter.loadUsers();
                }
                
                if (window.controlCenter && window.controlCenter.loadGroups) {
                    console.log('👥 Fallback: Refreshing groups');
                    await window.controlCenter.loadGroups();
                }
                break;
        }
        
        console.log('Active tab content refresh completed');
        
    } catch (error) {
        console.error('Error refreshing active tab content:', error);
        // Don't throw the error to avoid breaking the main refresh flow
    }
}

function showAlert(message, type = 'info') {
    // Create alert element
    const alertDiv = document.createElement('div');
    alertDiv.className = `alert alert-${type} alert-dismissible fade show position-fixed`;
    alertDiv.style.cssText = 'top: 20px; right: 20px; z-index: 9999; min-width: 300px;';
    alertDiv.innerHTML = `
        ${message}
        <button type="button" class="btn-close" data-bs-dismiss="alert" aria-label="Close"></button>
    `;
    
    // Add to page
    document.body.appendChild(alertDiv);
    
    // Auto-remove after 5 seconds
    setTimeout(() => {
        if (alertDiv.parentNode) {
            alertDiv.remove();
        }
    }, 5000);
}

// Make refresh function globally accessible for debugging
window.refreshControlCenterData = refreshControlCenterData;
window.loadRefreshStatus = loadRefreshStatus;
window.refreshActiveTabContent = refreshActiveTabContent;
window.debugControlCenterElements = function() {
    console.log('=== Control Center Elements Debug ===');
    console.log('refreshDataBtn:', document.getElementById('refreshDataBtn'));
    console.log('refreshBtnText:', document.getElementById('refreshBtnText'));
    console.log('lastRefreshTime:', document.getElementById('lastRefreshTime'));
    console.log('lastRefreshInfo:', document.getElementById('lastRefreshInfo'));
    console.log('All buttons:', Array.from(document.querySelectorAll('button')).map(b => ({id: b.id, text: b.textContent.trim()})));
    console.log('All spans:', Array.from(document.querySelectorAll('span')).map(s => ({id: s.id, text: s.textContent.trim()})));
};

// Initialize Control Center when DOM is loaded
document.addEventListener('DOMContentLoaded', function() {
    window.controlCenter = new ControlCenter();
    
    // Export GroupTableSorter to window for global access
    window.GroupTableSorter = GroupTableSorter;
    
    // Debug: Log element availability
    console.log('Control Center Elements Check on DOM Ready:');
    window.debugControlCenterElements();
    
    // Only load admin features if user has ControlCenterAdmin role
    const hasAdminRole = window.hasControlCenterAdmin === true;
    
    if (hasAdminRole) {
        // Load initial refresh status with a slight delay to ensure elements are rendered
        setTimeout(() => {
            loadRefreshStatus();
            
        }, 100);
    }
});