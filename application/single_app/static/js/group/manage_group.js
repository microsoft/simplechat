// manage_group.js
import { showToast } from "../chat/chat-toast.js";

let currentUserRole = null;
let currentStatsWindow = { days: 30, startDate: "", endDate: "" };
let currentStatsData = null;
const defaultWorkspaceHeroColor = '#0078d4';
const workspaceHeroColorPattern = /^#[0-9a-fA-F]{6}$/;

function normalizeWorkspaceHeroColor(color) {
  const candidate = String(color || '').trim();
  return workspaceHeroColorPattern.test(candidate) ? candidate : defaultWorkspaceHeroColor;
}

function getDateInputValueDaysAgo(daysAgo) {
  const dateValue = new Date();
  dateValue.setDate(dateValue.getDate() - daysAgo);
  return dateValue.toISOString().split("T")[0];
}

function formatDateInputForDisplay(dateValue) {
  const parts = String(dateValue || "").split("-");
  if (parts.length !== 3) {
    return dateValue;
  }

  return `${Number(parts[1])}/${Number(parts[2])}/${parts[0]}`;
}

function setDateInputDefaults(startInputId, endInputId) {
  const startInput = document.getElementById(startInputId);
  const endInput = document.getElementById(endInputId);

  if (startInput && !startInput.value) {
    startInput.value = getDateInputValueDaysAgo(29);
  }

  if (endInput && !endInput.value) {
    endInput.value = getDateInputValueDaysAgo(0);
  }
}

function getStatsWindowLabel(windowConfig = currentStatsWindow) {
  if (windowConfig.startDate && windowConfig.endDate) {
    return `${formatDateInputForDisplay(windowConfig.startDate)} - ${formatDateInputForDisplay(windowConfig.endDate)}`;
  }

  return `Last ${windowConfig.days || 30} Days`;
}

function updateStatsWindowLabels(label) {
  $(".stats-window-label").text(label);
}

function getStatsQueryString(windowConfig = currentStatsWindow) {
  const params = new URLSearchParams();
  if (windowConfig.startDate && windowConfig.endDate) {
    params.set("start_date", windowConfig.startDate);
    params.set("end_date", windowConfig.endDate);
  } else {
    params.set("days", windowConfig.days || 30);
  }
  return params.toString();
}

function setStatsWindow(days) {
  currentStatsWindow = { days, startDate: "", endDate: "" };
  $("[data-stats-days]").removeClass("active");
  $(`[data-stats-days="${days}"]`).addClass("active");
  $("#groupStatsWindowCustom").removeClass("active");
  updateStatsWindowLabels(getStatsWindowLabel());
  loadGroupStats();
}

function applyStatsCustomRange() {
  const startDate = $("#groupStatsStartDate").val();
  const endDate = $("#groupStatsEndDate").val();

  if (!startDate || !endDate) {
    showToast("Please select both start and end dates.", "warning");
    return;
  }

  if (new Date(startDate) > new Date(endDate)) {
    showToast("Start date must be before end date.", "warning");
    return;
  }

  const diffMs = Math.abs(new Date(endDate) - new Date(startDate));
  currentStatsWindow = {
    days: Math.ceil(diffMs / 86400000) + 1,
    startDate,
    endDate
  };
  $("[data-stats-days]").removeClass("active");
  $("#groupStatsWindowCustom").addClass("active");
  updateStatsWindowLabels(getStatsWindowLabel());
  loadGroupStats();
}

function getExportStatsWindowSelection() {
  const selectedValue = $('input[name="groupExportTimeWindow"]:checked').val() || "30";
  if (selectedValue === "custom") {
    const startDate = $("#groupExportStartDate").val();
    const endDate = $("#groupExportEndDate").val();
    if (!startDate || !endDate) {
      throw new Error("Please select both start and end dates for the custom export range.");
    }
    if (new Date(startDate) > new Date(endDate)) {
      throw new Error("Export start date must be before end date.");
    }
    const diffMs = Math.abs(new Date(endDate) - new Date(startDate));
    return {
      days: Math.ceil(diffMs / 86400000) + 1,
      startDate,
      endDate
    };
  }

  return { days: Number(selectedValue) || 30, startDate: "", endDate: "" };
}

function toggleExportCustomDateRange() {
  const isCustom = $("#groupExportCustom").prop("checked");
  $("#groupExportCustomDateRange").toggleClass("d-none", !isCustom);
  if (isCustom) {
    setDateInputDefaults("groupExportStartDate", "groupExportEndDate");
  }
}

function initializeStatsWindowControls() {
  setDateInputDefaults("groupStatsStartDate", "groupStatsEndDate");
  updateStatsWindowLabels(getStatsWindowLabel());
  $("[data-stats-days]").on("click", function () {
    setStatsWindow(Number($(this).data("stats-days")) || 30);
  });
  $("#groupStatsApplyCustomRange").on("click", applyStatsCustomRange);
  $('input[name="groupExportTimeWindow"]').on("change", toggleExportCustomDateRange);
  $("#executeGroupStatsExportBtn").on("click", exportGroupStats);
}

function escapeCsvValue(value) {
  const stringValue = value === null || typeof value === "undefined" ? "" : String(value);
  if (/[",\n\r]/.test(stringValue)) {
    return `"${stringValue.replace(/"/g, '""')}"`;
  }
  return stringValue;
}

function appendCsvRow(rows, values) {
  rows.push(values.map(escapeCsvValue).join(","));
}

function appendCsvSectionBreak(rows) {
  rows.push("");
}

function downloadCsvFile(csvContent, filename) {
  const blob = new Blob([csvContent], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.classList.add("d-none");
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

// Formats the storage export's byte sizes: "0 B", then B to TB to two decimals.
function formatBytes(bytes) {
  if (!bytes) {
    return "0 B";
  }
  const k = 1024;
  const sizes = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(Math.floor(Math.log(bytes) / Math.log(k)), sizes.length - 1);
  return `${Math.round((bytes / Math.pow(k, i)) * 100) / 100} ${sizes[i]}`;
}

$(document).ready(function () {
  initializeColorPicker();
  initializeStatsWindowControls();

  loadGroupInfo(function () {
    loadMembers();
  });

  $("#leaveGroupBtn").on("click", function () {
    leaveGroup();
  });

  $("#editGroupForm").on("submit", function (e) {
    e.preventDefault();
    updateGroupInfo();
  });

  $("#addMemberBtn").on("click", function () {
    $("#userSearchTerm").val("");
    $("#userSearchResultsTable tbody").empty();
    $("#newUserId").val("");
    $("#newUserDisplayName").val("");
    $("#newUserEmail").val("");
    $("#searchStatus").text("");

    $("#addMemberModal").modal("show");
  });

  $("#addMemberForm").on("submit", function (e) {
    e.preventDefault();
    addMemberDirectly();
  });

  $("#changeRoleForm").on("submit", function (e) {
    e.preventDefault();
    const memberUserId = $("#roleChangeUserId").val();
    const newRole = $("#roleSelect").val();
    setRole(memberUserId, newRole);
  });

  $("#memberSearchBtn").on("click", function () {
    const searchTerm = $("#memberSearchInput").val().trim();
    const roleFilter = $("#memberRoleFilter").val().trim();
    loadMembers(searchTerm, roleFilter);
  });

  loadMembers("", "");

  $("#searchUsersBtn").on("click", function () {
    searchUsers();
  });

  $("#userSearchTerm").on("keydown", function (e) {
    if (e.key === "Enter" || e.keyCode === 13) {
      e.preventDefault(); // prevent form submission
      searchUsers(); // fire the search
    }
  });

  // Add event delegation for select user button in search results
  $(document).on("click", ".select-user-btn", function () {
    const id = $(this).data("user-id");
    const name = $(this).data("user-name");
    const email = $(this).data("user-email");
    selectUserForAdd(id, name, email);
  });

  // Add event delegation for remove member button
  $(document).on("click", ".remove-member-btn", function () {
    const userId = $(this).data("user-id");
    removeMember(userId);
  });

  // Add event delegation for change role button
  $(document).on("click", ".change-role-btn", function () {
    const userId = $(this).data("user-id");
    const currentRole = $(this).data("user-role");
    openChangeRoleModal(userId, currentRole);
    $("#changeRoleModal").modal("show");
  });

  $(document).on("click", ".approve-request-btn", function () {
    const requestId = $(this).data("request-id");
    approveRequest(requestId);
  });

  $(document).on("click", ".reject-request-btn", function () {
    const requestId = $(this).data("request-id");
    rejectRequest(requestId);
  });

  // CSV Bulk Upload Events
  $("#addBulkMemberBtn").on("click", function () {
    $("#csvBulkUploadModal").modal("show");
  });

  $("#csvExampleBtn").on("click", downloadCsvExample);
  $("#csvConfigBtn").on("click", showCsvConfig);
  $("#csvFileInput").on("change", handleCsvFileSelect);
  $("#csvNextBtn").on("click", startCsvUpload);
  $("#csvDoneBtn").on("click", function () {
    resetCsvModal();
    loadMembers();
  });

  // Reset CSV modal when closed
  $("#csvBulkUploadModal").on("hidden.bs.modal", function () {
    resetCsvModal();
  });

  // Activity timeline pagination
  $('input[name="activityLimit"]').on('change', function() {
    const limit = parseInt($(this).val());
    loadActivityTimeline(limit);
  });

  $(document).on("click", "#activityTimeline .activity-item", function () {
    showRawActivity($(this).data("activity"));
  });

  $(document).on("keydown", "#activityTimeline .activity-item", function (e) {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      showRawActivity($(this).data("activity"));
    }
  });

  // Retention policy settings
  $("#saveRetentionBtn").on("click", function () {
    saveGroupRetentionSettings();
  });
  $("#saveGroupDownloadSettingsBtn").on("click", function () {
    saveGroupDownloadSettings();
  });
  $('#settings-tab').on('shown.bs.tab', function () {
    loadGroupDownloadSettings();
    loadGroupRetentionSettings();
  });

  // Bulk Actions Events
  $("#selectAllMembers").on("change", function () {
    const isChecked = $(this).prop("checked");
    $(".member-checkbox").prop("checked", isChecked);
    updateBulkActionsBar();
  });

  $(document).on("change", ".member-checkbox", function () {
    updateBulkActionsBar();
    updateSelectAllCheckbox();
  });

  $("#clearSelectionBtn").on("click", function () {
    $(".member-checkbox").prop("checked", false);
    $("#selectAllMembers").prop("checked", false);
    updateBulkActionsBar();
  });

  $("#bulkAssignRoleBtn").on("click", function () {
    const selectedMembers = getSelectedMembers();
    if (selectedMembers.length === 0) {
      showToast("Please select at least one member", 'warning');
      return;
    }
    $("#bulkRoleCount").text(selectedMembers.length);
    $("#bulkAssignRoleModal").modal("show");
  });

  $("#bulkAssignRoleForm").on("submit", function (e) {
    e.preventDefault();
    bulkAssignRole();
  });

  $("#bulkRemoveMembersBtn").on("click", function () {
    const selectedMembers = getSelectedMembers();
    if (selectedMembers.length === 0) {
      showToast("Please select at least one member", 'warning');
      return;
    }
    
    // Populate the list of members to be removed
    let membersList = "<ul class='list-unstyled'>";
    selectedMembers.forEach(member => {
      const safeName = escapeHtml(member.name || "");
      const safeEmail = escapeHtml(member.email || "");
      membersList += `<li>&bull; ${safeName} (${safeEmail})</li>`;
    });
    membersList += "</ul>";
    
    $("#bulkRemoveCount").text(selectedMembers.length);
    $("#bulkRemoveMembersList").html(membersList);
    $("#bulkRemoveMembersModal").modal("show");
  });

  $("#bulkRemoveMembersForm").on("submit", function (e) {
    e.preventDefault();
    bulkRemoveMembers();
  });

  $("#transferOwnershipBtn").on("click", function () {
    $.get(`/api/groups/${groupId}/members`, function (members) {
      let options = "";
      members.forEach((m) => {
        if (m.role === "Owner") return;
        const safeUserId = escapeHtml(m.userId || "");
        const safeDisplayName = escapeHtml(m.displayName || "(no name)");
        const safeEmail = escapeHtml(m.email || "");
        options += `<option value="${safeUserId}">${safeDisplayName} (${safeEmail})</option>`;
      });
      $("#newOwnerSelect").html(options);
      $("#transferOwnershipModal").modal("show");
    });
  });

  $("#transferOwnershipForm").on("submit", function (e) {
    e.preventDefault();
    const newOwnerId = $("#newOwnerSelect").val();
    if (!newOwnerId) {
      showToast("Please select a member.", "warning");
      return;
    }

    $.ajax({
      url: `/api/groups/${groupId}/transferOwnership`,
      method: "PATCH",
      contentType: "application/json",
      data: JSON.stringify({ newOwnerId }),
      success: function (resp) {
        $("#transferOwnershipModal").modal("hide");
        showToast("Ownership transferred successfully.", "success");
        setTimeout(function() {
          window.location.reload();
        }, 1000);
      },
      error: function (err) {
        console.error(err);
        $("#transferOwnershipModal").modal("hide");
        if (err.responseJSON && err.responseJSON.error) {
          showToast("Error: " + err.responseJSON.error, "danger");
        } else {
          showToast("Failed to transfer ownership.", "danger");
        }
      },
    });
  });

  $("#deleteGroupBtn").on("click", function () {
    $.get(`/api/groups/${groupId}/fileCount`, function (res) {
      const fileCount = res.fileCount || 0;
      if (fileCount > 0) {
        $("#deleteGroupWarningBody").html(`
      <p>This group has <strong>${fileCount}</strong> document(s).</p>
      <p>You must remove or delete these documents before the group can be deleted.</p>
    `);
        $("#deleteGroupWarningModal").modal("show");
        return;
      } else {
        if (
          !confirm("Are you sure you want to permanently delete this group?")
        ) {
          return;
        }
        $.ajax({
          url: `/api/groups/${groupId}`,
          method: "DELETE",
          success: function (resp) {
            showToast("Group deleted successfully!", 'success', { persist: true });
            window.location.href = "/profile?tab=groups";
          },
          error: function (err) {
            console.error(err);
            if (err.responseJSON && err.responseJSON.error) {
              showToast("Error: " + err.responseJSON.error, 'danger');
            } else {
              showToast("Failed to delete group.", 'danger');
            }
          },
        });
      }
    }).fail(function (err) {
      console.error(err);
      showToast("Unable to check file count. Cannot proceed with deletion.", 'danger');
    });
  });
});

function loadGroupInfo(doneCallback) {
  $.get(`/api/groups/${groupId}`, function (group) {
    const ownerName = group.owner?.displayName || "N/A";
    const ownerEmail = group.owner?.email || "N/A";
    const heroColor = group.heroColor || '#0078d4';

    // Update hero section
    const initial = group.name ? group.name.charAt(0).toUpperCase() : 'G';
    $('#groupInitial').text(initial);
    $('#groupHeroName').text(group.name);
    $('#groupOwnerName').text(ownerName);
    $('#groupOwnerEmail').text(ownerEmail);
    $('#groupHeroDescription').text(group.description || 'No description provided');
    setSelectedGroupHeroColor(heroColor);
    updateGroupHeroMedia(group);

    // Update group status alert if not active
    updateGroupStatusAlert(group.status || 'active');

    const admins = group.admins || [];
    const docManagers = group.documentManagers || [];
    const groupStatus = group.status || 'active';
    const isGroupLocked = (groupStatus === 'locked' || groupStatus === 'inactive');

    if (userId === group.owner?.id) {
      currentUserRole = "Owner";
    } else if (admins.includes(userId)) {
      currentUserRole = "Admin";
    } else if (docManagers.includes(userId)) {
      currentUserRole = "DocumentManager";
    } else {
      currentUserRole = "User";
    }

    if (currentUserRole === "Owner") {
      $("#editGroupContainer").show();
      $("#editGroupName").val(group.name);
      $("#editGroupDescription").val(group.description);
      $("#groupLogoFile").val('');
      $("#ownerActionsContainer").show();
      
      // Disable editing for locked/inactive groups
      if (isGroupLocked) {
        $("#editGroupName").prop('readonly', true);
        $("#editGroupDescription").prop('readonly', true);
        $("#groupLogoFile").prop('disabled', true);
        $("#editGroupForm button[type='submit']").hide();
      } else {
        $("#editGroupName").prop('readonly', false);
        $("#editGroupDescription").prop('readonly', false);
        $("#groupLogoFile").prop('disabled', false);
        $("#editGroupForm button[type='submit']").show();
      }
      window.SimpleChatVoiceInput?.refreshButtons?.();
    } else {
      $("#leaveGroupContainer").show();
    }

    if (currentUserRole === "Admin" || currentUserRole === "Owner") {
      // Show/hide member management buttons based on group status
      if (isGroupLocked) {
        $("#addMemberBtn").hide();
        $("#addBulkMemberBtn").hide();
      } else {
        $("#addMemberBtn").show();
        $("#addBulkMemberBtn").show();
      }

      $("#pendingRequestsSection").show();
      $("#activityTimelineSection").show();
      $("#stats-tab-item").show();
      $("#settings-tab-item").removeClass("d-none");
      $("#settings").removeClass("d-none");

      loadPendingRequests();
      loadGroupStats();
      loadActivityTimeline(50);
      loadGroupDownloadSettings(group);
      loadGroupRetentionSettings();
    } else {
      $("#settings-tab-item").addClass("d-none");
      $("#settings").addClass("d-none");
    }

    if (typeof doneCallback === "function") {
      doneCallback();
    }
  }).fail(function (err) {
    console.error(err);
    showToast("Failed to load group info.", 'danger');
  });
}

function leaveGroup() {
  if (!confirm("Are you sure you want to leave this group?")) return;

  $.ajax({
    url: `/api/groups/${groupId}/members/${userId}`,
    method: "DELETE",
    success: function (resp) {
      showToast("You have left the group.", 'success', { persist: true });
      window.location.href = "/profile?tab=groups";
    },
    error: function (err) {
      console.error(err);
      if (err.responseJSON && err.responseJSON.error) {
        showToast("Error: " + err.responseJSON.error, 'danger');
      } else {
        showToast("Unable to leave group.", 'danger');
      }
    },
  });
}

async function updateGroupInfo() {
  const data = {
    name: $("#editGroupName").val(),
    description: $("#editGroupDescription").val(),
    heroColor: $("#selectedColor").val() || '#0078d4',
  };

  try {
    const updateResponse = await fetch(`/api/groups/${groupId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    const updatePayload = await updateResponse.json().catch(() => ({}));
    if (!updateResponse.ok) {
      throw new Error(updatePayload.error || 'Failed to update group info.');
    }

    const logoInput = document.getElementById('groupLogoFile');
    const logoFile = logoInput?.files?.[0] || null;

    if (logoFile) {
      try {
        await uploadGroupLogo(logoFile);
        showToast('Group updated successfully and logo uploaded.', 'success');
      } catch (error) {
        console.error(error);
        loadGroupInfo();
        showToast(`Group details saved, but logo upload failed: ${error.message}`, 'danger');
        return;
      }
    } else {
      showToast('Group updated successfully!', 'success');
    }

    loadGroupInfo();
  } catch (error) {
    console.error(error);
    showToast(error.message || 'Failed to update group info.', 'danger');
  }
}

async function uploadGroupLogo(file) {
  const formData = new FormData();
  formData.append('logo_file', file);

  const response = await fetch(`/api/groups/${groupId}/logo`, {
    method: 'POST',
    body: formData,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.error || 'Failed to upload group logo.');
  }

  const logoInput = document.getElementById('groupLogoFile');
  if (logoInput) {
    logoInput.value = '';
  }

  return payload;
}

function updateGroupHeroMedia(group) {
  const logoImage = document.getElementById('groupLogoImage');
  const initialBadge = document.getElementById('groupInitial');
  if (!logoImage || !initialBadge) {
    return;
  }

  const hasLogo = Boolean(group?.hasLogo);
  if (!hasLogo) {
    logoImage.src = '';
    logoImage.classList.add('d-none');
    initialBadge.classList.remove('d-none');
    return;
  }

  logoImage.onerror = function () {
    logoImage.src = '';
    logoImage.classList.add('d-none');
    initialBadge.classList.remove('d-none');
  };
  logoImage.src = `/api/groups/${groupId}/logo?v=${encodeURIComponent(group.logoVersion || 1)}`;
  logoImage.classList.remove('d-none');
  initialBadge.classList.add('d-none');
}

function setSelectedGroupHeroColor(color) {
  const normalizedColor = normalizeWorkspaceHeroColor(color);
  const matchingPreset = $('.color-option').filter(function () {
    return String($(this).data('color') || '').toLowerCase() === normalizedColor.toLowerCase();
  });
  const customColorInput = $('#customHeroColor');

  $('#selectedColor').val(normalizedColor);
  $('.color-option').removeClass('selected');
  customColorInput.removeClass('selected').val(normalizedColor);
  if (matchingPreset.length > 0) {
    matchingPreset.addClass('selected');
  } else {
    customColorInput.addClass('selected');
  }
  updateGroupHeroColor(normalizedColor);
}

function updateGroupHeroColor(color) {
  const heroElement = document.getElementById('groupHero');
  if (!heroElement) {
    return;
  }

  const normalizedColor = normalizeWorkspaceHeroColor(color);
  heroElement.style.setProperty('--hero-color', normalizedColor);
  heroElement.style.setProperty('--hero-color-dark', adjustColorBrightness(normalizedColor, -30));
}

function initializeColorPicker() {
  $('.color-option').on('click', function () {
    const color = $(this).data('color');
    setSelectedGroupHeroColor(color);
  });
  $('#customHeroColor').on('input change', function () {
    setSelectedGroupHeroColor(this.value);
  });
}

function adjustColorBrightness(color, percent) {
  const normalizedColor = normalizeWorkspaceHeroColor(color);
  const numericColor = parseInt(String(normalizedColor).replace('#', ''), 16);
  const amount = Math.round(2.55 * percent);
  const red = (numericColor >> 16) + amount;
  const green = ((numericColor >> 8) & 0x00FF) + amount;
  const blue = (numericColor & 0x0000FF) + amount;

  return `#${(
    0x1000000 +
    (red < 255 ? (red < 1 ? 0 : red) : 255) * 0x10000 +
    (green < 255 ? (green < 1 ? 0 : green) : 255) * 0x100 +
    (blue < 255 ? (blue < 1 ? 0 : blue) : 255)
  ).toString(16).slice(1)}`;
}

function loadMembers(searchTerm, roleFilter) {
  let url = `/api/groups/${groupId}/members`;

  const params = [];
  if (searchTerm) {
    params.push(`search=${encodeURIComponent(searchTerm)}`);
  }
  if (roleFilter) {
    params.push(`role=${encodeURIComponent(roleFilter)}`);
  }
  if (params.length > 0) {
    url += "?" + params.join("&");
  }

  $.get(url, function (members) {
    let rows = "";
    members.forEach((m) => {
      const isOwner = m.role === "Owner";
      const safeUserId = escapeHtml(m.userId || "");
      const safeDisplayName = escapeHtml(m.displayName || "(no name)");
      const safeEmail = escapeHtml(m.email || "");
      const safeRole = escapeHtml(m.role || "");
      const checkboxHtml = isOwner || (currentUserRole !== "Owner" && currentUserRole !== "Admin") 
        ? '<input type="checkbox" class="form-check-input" disabled>' 
        : `<input type="checkbox" class="form-check-input member-checkbox" 
                   data-user-id="${safeUserId}" 
                   data-user-name="${safeDisplayName}"
                   data-user-email="${safeEmail}"
                   data-user-role="${safeRole}">`;
      
      rows += `
      <tr>
        <td>${checkboxHtml}</td>
        <td>
          ${safeDisplayName}<br/>
          <small>${safeEmail}</small>
        </td>
        <td>${safeRole}</td>
        <td>${renderMemberActions(m)}</td>
      </tr>
    `;
    });
    $("#membersTable tbody").html(rows);
    
    // Reset selection UI
    $("#selectAllMembers").prop("checked", false);
    updateBulkActionsBar();
  }).fail(function (err) {
    console.error(err);
    $("#membersTable tbody").html(
      "<tr><td colspan='4' class='text-danger'>Failed to load members</td></tr>"
    );
  });
}

function renderMemberActions(member) {
  if (currentUserRole === "Owner" || currentUserRole === "Admin") {
    if (member.role === "Owner") {
      return `<span class="text-muted">Group Owner</span>`;
    } else {
      return `
        <button
          class="btn btn-sm btn-danger me-1 remove-member-btn"
          data-user-id="${member.userId}">
          Remove
        </button>
        <button
          type="button"
          class="btn btn-sm btn-outline-secondary change-role-btn"
          data-user-id="${member.userId}"
          data-user-role="${member.role}">
          Change Role
        </button>
      `;
    }
  } else {
    return ``;
  }
}

function openChangeRoleModal(userId, currentRole) {
  $("#roleChangeUserId").val(userId);
  $("#roleSelect").val(currentRole);
}

function setRole(userId, newRole) {
  $.ajax({
    url: `/api/groups/${groupId}/members/${userId}`,
    method: "PATCH",
    contentType: "application/json",
    data: JSON.stringify({ role: newRole }),
    success: function () {
      $("#changeRoleModal").modal("hide");
      showToast("success", "Role updated successfully");
      loadMembers();
    },
    error: function (err) {
      console.error("Error updating role:", err);
      let errorMsg = "Failed to update role.";
      if (err.status === 404) {
        errorMsg = "Member not found. They may have been removed.";
        loadMembers(); // Refresh the member list
      } else if (err.status === 403) {
        errorMsg = "You don't have permission to change this member's role.";
      } else if (err.responseJSON && err.responseJSON.message) {
        errorMsg = err.responseJSON.message;
      }
      showToast("error", errorMsg);
    },
  });
}

function removeMember(userId) {
  if (!confirm("Are you sure you want to remove this member?")) return;
  $.ajax({
    url: `/api/groups/${groupId}/members/${userId}`,
    method: "DELETE",
    success: function () {
      showToast("success", "Member removed successfully");
      loadMembers();
    },
    error: function (err) {
      console.error("Error removing member:", err);
      let errorMsg = "Failed to remove member.";
      if (err.status === 404) {
        errorMsg = "Member not found. They may have already been removed.";
        loadMembers(); // Refresh the member list
      } else if (err.status === 403) {
        errorMsg = "You don't have permission to remove this member.";
      } else if (err.responseJSON && err.responseJSON.message) {
        errorMsg = err.responseJSON.message;
      }
      showToast("error", errorMsg);
    },
  });
}

function loadPendingRequests() {
  $.get(`/api/groups/${groupId}/requests`, function (pending) {
    let rows = "";
    pending.forEach((u) => {
      const safeDisplayName = escapeHtml(u.displayName || "(no name)");
      const safeEmail = escapeHtml(u.email || "");
      rows += `
        <tr>
          <td>${safeDisplayName}</td>
          <td>${safeEmail}</td>
          <td>
            <button class="btn btn-sm btn-success approve-request-btn" 
                    data-request-id="${u.userId}">Approve</button>
            <button class="btn btn-sm btn-danger reject-request-btn" 
                    data-request-id="${u.userId}">Reject</button>
          </td>
        </tr>
      `;
    });
    $("#pendingRequestsTable tbody").html(rows);
  }).fail(function (err) {
    if (err.status === 403) {
      $("#pendingRequestsSection").hide();
    } else {
      console.error(err);
    }
  });
}

function approveRequest(requestId) {
  $.ajax({
    url: `/api/groups/${groupId}/requests/${requestId}`,
    method: "PATCH",
    contentType: "application/json",
    data: JSON.stringify({ action: "approve" }),
    success: function () {
      loadMembers();
      loadPendingRequests();
    },
    error: function (err) {
      console.error(err);
      showToast("Failed to approve request.", 'danger');
    },
  });
}

function rejectRequest(requestId) {
  $.ajax({
    url: `/api/groups/${groupId}/requests/${requestId}`,
    method: "PATCH",
    contentType: "application/json",
    data: JSON.stringify({ action: "reject" }),
    success: function () {
      loadPendingRequests();
    },
    error: function (err) {
      console.error(err);
      showToast("Failed to reject request.", 'danger');
    },
  });
}

// Search users for manual add
function searchUsers() {
  const term = $("#userSearchTerm").val().trim();
  if (!term) {
    // Show inline validation error
    $("#searchStatus").text("⚠️ Please enter a name or email to search");
    $("#searchStatus").removeClass("text-muted text-success").addClass("text-warning");
    $("#userSearchTerm").addClass("is-invalid");
    return;
  }
  
  // Clear any previous validation states
  $("#userSearchTerm").removeClass("is-invalid");
  $("#searchStatus").removeClass("text-warning text-danger text-success").addClass("text-muted");
  $("#searchStatus").text("Searching...");
  $("#searchUsersBtn").prop("disabled", true);

  $.get("/api/userSearch", { query: term })
    .done(function(users) {
      renderUserSearchResults(users);
      // Show success status
      if (users && users.length > 0) {
        $("#searchStatus").text(`✓ Found ${users.length} user(s)`);
        $("#searchStatus").removeClass("text-muted text-warning text-danger").addClass("text-success");
      } else {
        $("#searchStatus").text("No users found");
        $("#searchStatus").removeClass("text-muted text-warning text-success").addClass("text-muted");
      }
    })
    .fail(function (jq) {
      const err = jq.responseJSON?.error || jq.statusText;
      // Show inline error
      $("#searchStatus").text(`❌ Search failed: ${err}`);
      $("#searchStatus").removeClass("text-muted text-warning text-success").addClass("text-danger");
      // Also show toast for critical errors
      showToast("User search failed: " + err, "danger");
    })
    .always(function () {
      $("#searchUsersBtn").prop("disabled", false);
    });
}

// Render user-search results in add-member modal
function renderUserSearchResults(users) {
  let html = "";
  if (!users || !users.length) {
    html = `<tr><td colspan="3" class="text-center text-muted">No results.</td></tr>`;
  } else {
    users.forEach(u => {
      const safeUserId = escapeHtml(u.id || "");
      const safeDisplayName = escapeHtml(u.displayName || "(no name)");
      const safeEmail = escapeHtml(u.email || "");
      html += `
        <tr>
          <td>${safeDisplayName}</td>
          <td>${safeEmail}</td>
          <td>
            <button class="btn btn-sm btn-primary select-user-btn"
                    data-user-id="${safeUserId}"
                    data-user-name="${safeDisplayName}"
                    data-user-email="${safeEmail}">
              Select
            </button>
          </td>
        </tr>
      `;
    });
  }
  $("#userSearchResultsTable tbody").html(html);
}

// Populate manual-add fields from search result
function selectUserForAdd(id, name, email) {
  $("#newUserId").val(id);
  $("#newUserDisplayName").val(name);
  $("#newUserEmail").val(email);
}

function addMemberDirectly() {
  const userId = $("#newUserId").val().trim();
  const displayName = $("#newUserDisplayName").val().trim();
  const email = $("#newUserEmail").val().trim();

  if (!userId) {
    showToast("Please select or enter a valid user ID.", 'warning');
    return;
  }

  $.ajax({
    url: `/api/groups/${groupId}/members`,
    method: "POST",
    contentType: "application/json",
    data: JSON.stringify({ userId, displayName, email }),
    success: function () {
      $("#addMemberModal").modal("hide");
      loadMembers();
    },
    error: function (err) {
      console.error(err);
      showToast("Failed to add member directly.", 'danger');
    },
  });
}

// Function to update group status alert box
function updateGroupStatusAlert(status) {
  const alertBox = $("#group-status-alert");
  const contentDiv = $("#group-status-content");
  
  if (!status || status === 'active') {
    alertBox.addClass('d-none');
    alertBox.removeClass('alert-warning alert-info alert-danger');
    return;
  }
  
  const statusMessages = {
    'locked': {
      type: 'warning',
      icon: 'bi-lock-fill',
      title: '🔒 Locked (Read-Only)',
      message: 'Group is in read-only mode',
      details: [
        '❌ New document uploads',
        '❌ Document deletions',
        '❌ Creating, editing, or deleting prompts',
        '❌ Creating, editing, or deleting agents',
        '❌ Creating, editing, or deleting actions',
        '✅ Viewing existing documents',
        '✅ Chat and search with existing documents',
        '✅ Using existing prompts, agents, and actions'
      ]
    },
    'upload_disabled': {
      type: 'info',
      icon: 'bi-cloud-slash-fill',
      title: '📁 Upload Disabled',
      message: 'Restrict new content but allow other operations',
      details: [
        '❌ New document uploads',
        '✅ Document deletions (cleanup)',
        '✅ Full chat and search functionality',
        '✅ Creating, editing, and deleting prompts',
        '✅ Creating, editing, and deleting agents',
        '✅ Creating, editing, and deleting actions'
      ]
    },
    'inactive': {
      type: 'danger',
      icon: 'bi-exclamation-triangle-fill',
      title: '⭕ Inactive',
      message: 'Group is disabled',
      details: [
        '❌ ALL operations (uploads, chat, document access)',
        '❌ Creating, editing, or deleting prompts, agents, and actions',
        '✅ Only admin viewing of group information',
        'Use case: Decommissioned projects, suspended groups, compliance holds'
      ]
    }
  };
  
  const config = statusMessages[status];
  if (config) {
    alertBox.removeClass('d-none alert-warning alert-info alert-danger');
    alertBox.addClass(`alert-${config.type}`);
    
    const detailsList = config.details.map(d => `<li class="mb-1">${d}</li>`).join('');
    
    contentDiv.html(`
      <div class="d-flex align-items-start">
        <i class="bi ${config.icon} me-2 flex-shrink-0" style="font-size: 1.2rem;"></i>
        <div>
          <strong>${config.title}</strong> - ${config.message}
          <ul class="mb-0 mt-2 small">
            ${detailsList}
          </ul>
        </div>
      </div>
    `);
  } else {
    alertBox.addClass('d-none');
  }
}

// ============================================================================
// CSV Bulk Member Upload Functions
// ============================================================================

let csvParsedData = [];

function downloadCsvExample() {
  const csvContent = `userId,displayName,email,role
00000000-0000-0000-0000-000000000001,John Smith,john.smith@contoso.com,user
00000000-0000-0000-0000-000000000002,Jane Doe,jane.doe@contoso.com,admin
00000000-0000-0000-0000-000000000003,Bob Johnson,bob.johnson@contoso.com,document_manager`;
  
  const blob = new Blob([csvContent], { type: 'text/csv' });
  const url = window.URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = 'bulk_members_example.csv';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.URL.revokeObjectURL(url);
}

function showCsvConfig() {
  const modal = new bootstrap.Modal(document.getElementById('csvFormatInfoModal'));
  modal.show();
}

function validateGuid(guid) {
  return ValidationUtils.validateGuid(guid);
}

function validateEmail(email) {
  const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
  return emailRegex.test(email);
}

function handleCsvFileSelect(event) {
  const file = event.target.files[0];
  if (!file) {
    $("#csvNextBtn").prop("disabled", true);
    $("#csvValidationResults").hide();
    $("#csvErrorDetails").hide();
    return;
  }

  const reader = new FileReader();
  reader.onload = function (e) {
    const text = e.target.result;
    const lines = text.split(/\r?\n/).filter(line => line.trim());

    $("#csvErrorDetails").hide();
    $("#csvValidationResults").hide();

    // Validate header
    if (lines.length < 2) {
      showCsvError("CSV must contain at least a header row and one data row");
      return;
    }

    const header = lines[0].toLowerCase().trim();
    if (header !== "userid,displayname,email,role") {
      showCsvError("Invalid header. Expected: userId,displayName,email,role");
      return;
    }

    // Validate row count
    const dataRows = lines.slice(1);
    if (dataRows.length > 1000) {
      showCsvError(`Too many rows. Maximum 1,000 members allowed (found ${dataRows.length})`);
      return;
    }

    // Parse and validate rows
    csvParsedData = [];
    const errors = [];
    const validRoles = ['user', 'admin', 'document_manager'];
    
    for (let i = 0; i < dataRows.length; i++) {
      const rowNum = i + 2; // +2 because header is row 1
      const row = dataRows[i].split(',');
      
      if (row.length !== 4) {
        errors.push(`Row ${rowNum}: Expected 4 columns, found ${row.length}`);
        continue;
      }

      const userId = row[0].trim();
      const displayName = row[1].trim();
      const email = row[2].trim();
      const role = row[3].trim().toLowerCase();

      if (!userId || !displayName || !email || !role) {
        errors.push(`Row ${rowNum}: All fields are required`);
        continue;
      }

      if (!validateGuid(userId)) {
        errors.push(`Row ${rowNum}: Invalid GUID format for userId`);
        continue;
      }

      if (!validateEmail(email)) {
        errors.push(`Row ${rowNum}: Invalid email format`);
        continue;
      }

      if (!validRoles.includes(role)) {
        errors.push(`Row ${rowNum}: Invalid role '${role}'. Must be: user, admin, or document_manager`);
        continue;
      }

      csvParsedData.push({ userId, displayName, email, role });
    }

    if (errors.length > 0) {
      showCsvError(`Found ${errors.length} validation error(s):\n` + errors.slice(0, 10).join('\n') + 
                   (errors.length > 10 ? `\n... and ${errors.length - 10} more` : ''));
      return;
    }

    // Show validation success
    const sampleRows = csvParsedData.slice(0, 3);
    $("#csvValidationDetails").html(`
      <p><strong>✓ Valid CSV file detected</strong></p>
      <p>Total members to add: <strong>${csvParsedData.length}</strong></p>
      <p>Sample data (first 3):</p>
      <ul class="mb-0">
        ${sampleRows.map(row => `<li>${escapeHtml(row.displayName || '')} (${escapeHtml(row.email || '')})</li>`).join('')}
      </ul>
    `);
    $("#csvValidationResults").show();
    $("#csvNextBtn").prop("disabled", false);
  };

  reader.readAsText(file);
}

// Stats and Charts Functions
let documentChart, storageChart, tokenChart;

function loadGroupStats() {
  $.get(`/api/groups/${groupId}/stats?${getStatsQueryString()}`)
    .done(function(data) {
      currentStatsData = data;
      updateStatsWindowLabels(data.window?.label || getStatsWindowLabel());

      // Update stat cards
      $('#stat-documents').text(data.totalDocuments || 0);
      
      // Format storage
      const storageMB = Math.round(data.storageUsed / (1024 * 1024));
      $('#stat-storage').text(storageMB + ' MB');
      
      // Format tokens
      const tokensK = Math.round(data.totalTokens / 1000);
      $('#stat-tokens').text(tokensK + 'K');
      
      $('#stat-members').text(data.totalMembers || 0);

      // Create charts
      createDocumentChart(data.documentActivity || { labels: [], uploads: [], deletes: [] });
      createStorageChart(data.storage || {});
      createTokenChart(data.tokenUsage || { labels: [], data: [] });
    })
    .fail(function(xhr) {
      console.error('Failed to load group stats:', xhr);
      $('#stat-documents').text('Error');
      $('#stat-storage').text('Error');
      $('#stat-tokens').text('Error');
      $('#stat-members').text('Error');
    });
}

async function exportGroupStats() {
  const includeSummary = $("#groupExportSummary").prop("checked");
  const includeDocuments = $("#groupExportDocuments").prop("checked");
  const includeTokens = $("#groupExportTokens").prop("checked");
  const includeStorage = $("#groupExportStorage").prop("checked");

  if (!includeSummary && !includeDocuments && !includeTokens && !includeStorage) {
    showToast("Please select at least one data type to export.", "warning");
    return;
  }

  let exportWindow;
  try {
    exportWindow = getExportStatsWindowSelection();
  } catch (error) {
    showToast(error.message, "warning");
    return;
  }

  const exportButton = document.getElementById("executeGroupStatsExportBtn");
  const originalHtml = exportButton ? exportButton.innerHTML : "";
  if (exportButton) {
    exportButton.disabled = true;
    exportButton.innerHTML = '<i class="bi bi-hourglass-split me-1"></i>Exporting...';
  }

  try {
    const response = await fetch(`/api/groups/${groupId}/stats?${getStatsQueryString(exportWindow)}`);
    if (!response.ok) {
      throw new Error("Unable to load stats for export.");
    }

    const stats = await response.json();
    const windowLabel = stats.window?.label || getStatsWindowLabel(exportWindow);
    const rows = [];

    rows.push("Group Stats Export");
    appendCsvRow(rows, ["Export Date", new Date().toLocaleString()]);
    appendCsvRow(rows, ["Data Period", windowLabel]);
    appendCsvSectionBreak(rows);

    if (includeSummary) {
      rows.push("SUMMARY METRICS");
      appendCsvRow(rows, ["Metric", "Value"]);
      appendCsvRow(rows, ["Total Documents", stats.totalDocuments || 0]);
      appendCsvRow(rows, ["Storage Used (bytes)", stats.storageUsed || 0]);
      appendCsvRow(rows, ["Total Tokens", stats.totalTokens || 0]);
      appendCsvRow(rows, ["Total Members", stats.totalMembers || 0]);
      appendCsvSectionBreak(rows);
    }

    if (includeDocuments) {
      rows.push(`DOCUMENT ACTIVITY (${windowLabel})`);
      appendCsvRow(rows, ["Date", "Uploads", "Deletes"]);
      const labels = stats.documentActivity?.labels || [];
      const uploads = stats.documentActivity?.uploads || [];
      const deletes = stats.documentActivity?.deletes || [];
      labels.forEach((label, index) => {
        appendCsvRow(rows, [label, uploads[index] || 0, deletes[index] || 0]);
      });
      appendCsvSectionBreak(rows);
    }

    if (includeTokens) {
      rows.push(`TOKEN USAGE (${windowLabel})`);
      appendCsvRow(rows, ["Date", "Total Tokens"]);
      const labels = stats.tokenUsage?.labels || [];
      const tokenValues = stats.tokenUsage?.data || [];
      labels.forEach((label, index) => {
        appendCsvRow(rows, [label, tokenValues[index] || 0]);
      });
      appendCsvSectionBreak(rows);
    }

    if (includeStorage) {
      rows.push("STORAGE USAGE");
      appendCsvRow(rows, ["Metric", "Bytes", "Formatted"]);
      appendCsvRow(rows, ["AI Search", stats.storage?.ai_search_size || 0, formatBytes(stats.storage?.ai_search_size || 0)]);
      appendCsvRow(rows, ["Blob Storage", stats.storage?.storage_account_size || 0, formatBytes(stats.storage?.storage_account_size || 0)]);
      appendCsvRow(rows, ["Knowledge Graph", stats.storage?.knowledge_graph_size || 0, formatBytes(stats.storage?.knowledge_graph_size || 0)]);
      appendCsvSectionBreak(rows);
    }

    downloadCsvFile(rows.join("\n"), `group_stats_export_${new Date().toISOString().split("T")[0]}.csv`);

    const modal = bootstrap.Modal.getInstance(document.getElementById("groupStatsExportModal"));
    if (modal) {
      modal.hide();
    }
    showToast("Group stats exported successfully.", "success");
  } catch (error) {
    console.error("Failed to export group stats:", error);
    showToast("Failed to export group stats.", "danger");
  } finally {
    if (exportButton) {
      exportButton.disabled = false;
      exportButton.innerHTML = originalHtml;
    }
  }
}

function createDocumentChart(activityData) {
  const ctx = document.getElementById('documentChart');
  if (!ctx) return;

  if (documentChart) {
    documentChart.destroy();
  }

  documentChart = new Chart(ctx, {
    type: 'bar',
    data: {
      labels: activityData.labels,
      datasets: [
        {
          label: 'Uploads',
          data: activityData.uploads,
          backgroundColor: 'rgba(13, 202, 240, 0.8)',
          borderColor: 'rgba(13, 202, 240, 1)',
          borderWidth: 1
        },
        {
          label: 'Deletes',
          data: activityData.deletes,
          backgroundColor: 'rgba(220, 53, 69, 0.8)',
          borderColor: 'rgba(220, 53, 69, 1)',
          borderWidth: 1
        }
      ]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: {
          display: true,
          position: 'top'
        }
      },
      scales: {
        y: {
          beginAtZero: true,
          ticks: {
            stepSize: 1
          }
        }
      }
    }
  });
}

function createStorageChart(storageData) {
  const ctx = document.getElementById('storageChart');
  if (!ctx) return;

  if (storageChart) {
    storageChart.destroy();
  }

  const aiSearchMB = Math.round(storageData.ai_search_size / (1024 * 1024));
  const blobStorageMB = Math.round(storageData.storage_account_size / (1024 * 1024));
  // Two decimals, because a graph is often smaller than a megabyte.
  const knowledgeGraphMB = Math.round((storageData.knowledge_graph_size || 0) / (1024 * 1024) * 100) / 100;
  const hasKnowledgeGraph = knowledgeGraphMB > 0;

  storageChart = new Chart(ctx, {
    type: 'doughnut',
    data: {
      labels: ['AI Search', 'Blob Storage', ...(hasKnowledgeGraph ? ['Knowledge Graph'] : [])],
      datasets: [{
        data: [aiSearchMB, blobStorageMB, ...(hasKnowledgeGraph ? [knowledgeGraphMB] : [])],
        backgroundColor: [
          'rgba(13, 110, 253, 0.8)',
          'rgba(13, 202, 240, 0.8)',
          'rgba(111, 66, 193, 0.8)'
        ],
        borderColor: [
          'rgba(13, 110, 253, 1)',
          'rgba(13, 202, 240, 1)',
          'rgba(111, 66, 193, 1)'
        ],
        borderWidth: 1
      }]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: {
          display: true,
          position: 'bottom'
        },
        tooltip: {
          callbacks: {
            label: function(context) {
              return context.label + ': ' + context.parsed + ' MB';
            }
          }
        }
      }
    }
  });
}

function createTokenChart(tokenData) {
  const ctx = document.getElementById('tokenChart');
  if (!ctx) return;

  if (tokenChart) {
    tokenChart.destroy();
  }

  tokenChart = new Chart(ctx, {
    type: 'bar',
    data: {
      labels: tokenData.labels,
      datasets: [{
        label: 'Tokens',
        data: tokenData.data,
        backgroundColor: 'rgba(255, 193, 7, 0.8)',
        borderColor: 'rgba(255, 193, 7, 1)',
        borderWidth: 1
      }]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: {
          display: false
        }
      },
      scales: {
        y: {
          beginAtZero: true
        }
      }
    }
  });
}

// Activity Timeline Functions
function loadActivityTimeline(limit = 50) {
  $.get(`/api/groups/${groupId}/activity?limit=${limit}`)
    .done(function(activities) {
      if (!activities || activities.length === 0) {
        $('#activityTimeline').html('<p class="text-muted">No recent activity</p>');
        return;
      }
      
      const html = activities.map(activity => renderActivityItem(activity)).join('');
      const activityTimeline = $('#activityTimeline');
      activityTimeline.html(html);
      activityTimeline.find('.activity-item').each(function(index) {
        $(this).data('activity', activities[index]);
      });
    })
    .fail(function(xhr) {
      if (xhr.status === 403) {
        $('#activityTimeline').html('<p class="text-danger">Access denied - Only group owners and admins can view activity timeline</p>');
      } else {
        $('#activityTimeline').html('<p class="text-danger">Failed to load activity</p>');
      }
    });
}

function renderActivityItem(activity) {
  const icons = {
    'document_creation': 'file-earmark-arrow-up',
    'document_deletion': 'file-earmark-x',
    'token_usage': 'cpu',
    'user_login': 'box-arrow-in-right',
    'conversation_creation': 'chat-dots',
    'conversation_deletion': 'chat-dots-fill'
  };
  
  const colors = {
    'document_creation': 'success',
    'document_deletion': 'danger',
    'token_usage': 'primary',
    'user_login': 'info',
    'conversation_creation': 'primary',
    'conversation_deletion': 'danger'
  };
  
  const activityType = activity.activity_type || 'unknown';
  const icon = icons[activityType] || 'circle';
  const color = colors[activityType] || 'secondary';
  const time = formatRelativeTime(activity.timestamp || activity.created_at);
  
  // Generate description based on activity type
  let description = '';
  let title = activityType.replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase());
  
  if (activityType === 'document_creation' && activity.document) {
    description = `File: ${activity.document.file_name || 'Unknown'}`;
  } else if (activityType === 'document_deletion' && activity.document_metadata) {
    description = `File: ${activity.document_metadata.file_name || 'Unknown'}`;
  } else if (activityType === 'token_usage' && activity.usage) {
    description = `Tokens: ${formatNumber(activity.usage.total_tokens || 0)}`;
  } else if (activityType === 'user_login') {
    description = 'User logged in';
  } else if (activityType === 'conversation_creation') {
    description = 'New conversation started';
  } else if (activityType === 'conversation_deletion') {
    description = 'Conversation deleted';
  }

  const safeTitle = escapeHtml(title);
  const safeTime = escapeHtml(time);
  const safeDescription = escapeHtml(description);
  
  return `
    <div class="activity-item" role="button" tabindex="0">
      <div class="d-flex align-items-start gap-3">
        <div class="activity-icon">
          <i class="bi bi-${icon} text-${color}" style="font-size: 1.5rem;"></i>
        </div>
        <div class="flex-grow-1">
          <div class="d-flex justify-content-between align-items-start mb-1">
            <h6 class="mb-0">${safeTitle}</h6>
            <small class="text-muted">${safeTime}</small>
          </div>
          <p class="mb-0 text-muted small">${safeDescription}</p>
        </div>
      </div>
    </div>
  `;
}

function formatRelativeTime(timestamp) {
  if (!timestamp) return 'Unknown';
  
  const date = new Date(timestamp);
  const now = new Date();
  const diffMs = now - date;
  const diffMins = Math.floor(diffMs / 60000);
  const diffHours = Math.floor(diffMs / 3600000);
  const diffDays = Math.floor(diffMs / 86400000);
  
  if (diffMins < 1) return 'Just now';
  if (diffMins < 60) return `${diffMins}m ago`;
  if (diffHours < 24) return `${diffHours}h ago`;
  if (diffDays < 7) return `${diffDays}d ago`;
  if (diffDays < 30) return `${Math.floor(diffDays / 7)}w ago`;
  if (diffDays < 365) return `${Math.floor(diffDays / 30)}mo ago`;
  return `${Math.floor(diffDays / 365)}y ago`;
}

function formatNumber(num) {
  return num.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

function showRawActivity(activity) {
  try {
    const modalBody = document.getElementById('rawActivityModalBody');
    if (!modalBody) {
      return;
    }

    const pre = document.createElement('pre');
    const code = document.createElement('code');
    code.textContent = JSON.stringify(activity ?? {}, null, 2) || '{}';
    pre.appendChild(code);
    modalBody.replaceChildren(pre);
    $('#rawActivityModal').modal('show');
  } catch (error) {
    console.error('Error showing raw activity:', error);
  }
}

function copyRawActivityToClipboard() {
  const modalBody = document.getElementById('rawActivityModalBody');
  const text = modalBody.textContent;
  
  navigator.clipboard.writeText(text).then(() => {
    showToast('Activity data copied to clipboard', 'success');
  }).catch(err => {
    console.error('Failed to copy:', err);
    showToast('Failed to copy to clipboard', 'danger');
  });
}

// Make functions globally available for onclick handlers
window.showRawActivity = showRawActivity;
window.copyRawActivityToClipboard = copyRawActivityToClipboard;

function showCsvError(message) {
  $("#csvErrorList").html(`<pre class="mb-0">${escapeHtml(message)}</pre>`);
  $("#csvErrorDetails").show();
  $("#csvNextBtn").prop("disabled", true);
  csvParsedData = [];
}

function startCsvUpload() {
  if (csvParsedData.length === 0) {
    showToast("No valid data to upload", 'info');
    return;
  }

  // Switch to stage 2
  $("#csvStage1").hide();
  $("#csvStage2").show();
  $("#csvNextBtn").hide();
  $("#csvCancelBtn").hide();
  $("#csvModalClose").hide();

  // Upload members
  uploadCsvMembers();
}

async function uploadCsvMembers() {
  let successCount = 0;
  let failedCount = 0;
  let skippedCount = 0;
  const failures = [];

  for (let i = 0; i < csvParsedData.length; i++) {
    const member = csvParsedData[i];
    const progress = Math.round(((i + 1) / csvParsedData.length) * 100);
    
    updateCsvProgress(progress, `Processing ${i + 1} of ${csvParsedData.length}: ${member.displayName}`);

    try {
      const response = await fetch(`/api/groups/${groupId}/members`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          userId: member.userId,
          displayName: member.displayName,
          email: member.email,
          role: member.role
        })
      });

      const data = await response.json();
      
      if (response.ok && data.success) {
        successCount++;
      } else if (data.error && data.error.includes('already a member')) {
        skippedCount++;
      } else {
        failedCount++;
        failures.push(`${member.displayName}: ${data.error || 'Unknown error'}`);
      }
    } catch (error) {
      failedCount++;
      failures.push(`${member.displayName}: ${error.message}`);
    }
  }

  // Show summary
  showCsvSummary(successCount, failedCount, skippedCount, failures);
}

function updateCsvProgress(percentage, statusText) {
  $("#csvProgressBar").css("width", percentage + "%");
  $("#csvProgressBar").attr("aria-valuenow", percentage);
  $("#csvProgressText").text(percentage + "%");
  $("#csvStatusText").text(statusText);
}

function showCsvSummary(successCount, failedCount, skippedCount, failures) {
  $("#csvStage2").hide();
  $("#csvStage3").show();
  $("#csvDoneBtn").show();

  let summaryHtml = `
    <p><strong>Upload Summary:</strong></p>
    <ul>
      <li>✅ Successfully added: <strong>${successCount}</strong></li>
      <li>⏭️ Skipped (already members): <strong>${skippedCount}</strong></li>
      <li>❌ Failed: <strong>${failedCount}</strong></li>
    </ul>
  `;

  if (failures.length > 0) {
    summaryHtml += `
      <hr>
      <p><strong>Failed Members:</strong></p>
      <ul class="text-danger">
        ${failures.slice(0, 10).map(f => `<li>${escapeHtml(f)}</li>`).join('')}
        ${failures.length > 10 ? `<li><em>... and ${failures.length - 10} more</em></li>` : ''}
      </ul>
    `;
  }

  $("#csvSummary").html(summaryHtml);
}

function resetCsvModal() {
  // Reset to stage 1
  $("#csvStage1").show();
  $("#csvStage2").hide();
  $("#csvStage3").hide();
  $("#csvNextBtn").show();
  $("#csvNextBtn").prop("disabled", true);
  $("#csvCancelBtn").show();
  $("#csvDoneBtn").hide();
  $("#csvModalClose").show();
  $("#csvValidationResults").hide();
  $("#csvErrorDetails").hide();
  $("#csvFileInput").val('');
  csvParsedData = [];
  
  // Reset progress
  updateCsvProgress(0, 'Ready');
}

function escapeHtml(text) {
  const div = document.createElement('div');
  div.textContent = text;
  return div.innerHTML;
}

// ============================================================================
// Bulk Actions Functions
// ============================================================================

function getSelectedMembers() {
  const selected = [];
  $(".member-checkbox:checked").each(function () {
    selected.push({
      userId: $(this).data("user-id"),
      name: $(this).data("user-name"),
      email: $(this).data("user-email"),
      role: $(this).data("user-role")
    });
  });
  return selected;
}

function updateBulkActionsBar() {
  const selectedCount = $(".member-checkbox:checked").length;
  if (selectedCount > 0) {
    $("#selectedCount").text(selectedCount);
    $("#bulkActionsBar").show();
  } else {
    $("#bulkActionsBar").hide();
  }
}

function updateSelectAllCheckbox() {
  const totalCheckboxes = $(".member-checkbox").length;
  const checkedCheckboxes = $(".member-checkbox:checked").length;
  
  if (totalCheckboxes > 0 && checkedCheckboxes === totalCheckboxes) {
    $("#selectAllMembers").prop("checked", true);
    $("#selectAllMembers").prop("indeterminate", false);
  } else if (checkedCheckboxes > 0) {
    $("#selectAllMembers").prop("checked", false);
    $("#selectAllMembers").prop("indeterminate", true);
  } else {
    $("#selectAllMembers").prop("checked", false);
    $("#selectAllMembers").prop("indeterminate", false);
  }
}

async function bulkAssignRole() {
  const selectedMembers = getSelectedMembers();
  const newRole = $("#bulkRoleSelect").val();
  
  if (selectedMembers.length === 0) {
    showToast("No members selected", 'warning');
    return;
  }

  // Close modal and show progress
  $("#bulkAssignRoleModal").modal("hide");
  
  let successCount = 0;
  let failedCount = 0;
  const failures = [];

  for (let i = 0; i < selectedMembers.length; i++) {
    const member = selectedMembers[i];
    
    try {
      const response = await fetch(`/api/groups/${groupId}/members/${member.userId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ role: newRole })
      });

      const data = await response.json();
      
      if (response.ok) {
        successCount++;
      } else {
        failedCount++;
        failures.push(`${member.name}: ${data.error || 'Unknown error'}`);
      }
    } catch (error) {
      failedCount++;
      failures.push(`${member.name}: ${error.message}`);
    }
  }

  // Show summary
  let message = `Role assignment complete:\n✅ Success: ${successCount}\n❌ Failed: ${failedCount}`;
  if (failures.length > 0) {
    message += "\n\nFailed members:\n" + failures.slice(0, 5).join("\n");
    if (failures.length > 5) {
      message += `\n... and ${failures.length - 5} more`;
    }
  }
  showToast(message, 'info');

  // Reload members and clear selection
  loadMembers();
}

async function bulkRemoveMembers() {
  const selectedMembers = getSelectedMembers();

  if (selectedMembers.length === 0) {
    showToast("No members selected", 'warning');
    return;
  }

  // Close modal
  $("#bulkRemoveMembersModal").modal("hide");

  let successCount = 0;
  let failedCount = 0;
  const failures = [];

  for (let i = 0; i < selectedMembers.length; i++) {
    const member = selectedMembers[i];

    try {
      const response = await fetch(`/api/groups/${groupId}/members/${member.userId}`, {
        method: 'DELETE'
      });

      const data = await response.json();

      if (response.ok && data.success) {
        successCount++;
      } else {
        failedCount++;
        failures.push(`${member.name}: ${data.error || 'Unknown error'}`);
      }
    } catch (error) {
      failedCount++;
      failures.push(`${member.name}: ${error.message}`);
    }
  }

  // Show summary
  let message = `Member removal complete:\n✅ Success: ${successCount}\n❌ Failed: ${failedCount}`;
  if (failures.length > 0) {
    message += "\n\nFailed removals:\n" + failures.slice(0, 5).join("\n");
    if (failures.length > 5) {
      message += `\n... and ${failures.length - 5} more`;
    }
  }
  showToast(message, 'info');

  // Reload members and clear selection
  loadMembers();
}

/* ===================== GROUP SETTINGS ===================== */

function setGroupDownloadStatus(messageHtml, clearAfterMs = 0) {
  const statusSpan = document.getElementById('group-download-settings-save-status');
  if (!statusSpan) {
    return;
  }

  statusSpan.innerHTML = messageHtml;
  if (clearAfterMs) {
    setTimeout(() => { statusSpan.innerHTML = ''; }, clearAfterMs);
  }
}

function setGroupDownloadSettingsVisibility(isAvailable) {
  const settingsSection = document.getElementById('group-file-download-settings-section');
  if (!settingsSection) {
    return;
  }

  settingsSection.classList.toggle('d-none', !isAvailable);
  if (!isAvailable) {
    setGroupDownloadStatus('');
  }
}

async function loadGroupDownloadSettings(groupData = null) {
  const disableDownloadsInput = document.getElementById('group-disable-file-downloads');
  if (!disableDownloadsInput) {
    return;
  }

  try {
    let group = groupData;
    if (!group) {
      const response = await fetch(`/api/groups/${groupId}`);
      if (!response.ok) {
        throw new Error(`Failed to fetch group: ${response.status}`);
      }
      group = await response.json();
    }

    const downloadsAdminEnabled = Boolean(group.file_downloads_admin_enabled);
    setGroupDownloadSettingsVisibility(downloadsAdminEnabled);
    if (!downloadsAdminEnabled) {
      disableDownloadsInput.checked = false;
      return;
    }

    disableDownloadsInput.checked = Boolean(group.disable_file_downloads);
  } catch (error) {
    console.error('Error loading group download settings:', error);
    setGroupDownloadSettingsVisibility(false);
    setGroupDownloadStatus(`<span class="text-danger"><i class="bi bi-exclamation-circle-fill"></i> ${error.message}</span>`);
  }
}

async function saveGroupDownloadSettings() {
  const disableDownloadsInput = document.getElementById('group-disable-file-downloads');
  if (!disableDownloadsInput) {
    return;
  }
  const settingsSection = document.getElementById('group-file-download-settings-section');
  if (settingsSection && settingsSection.classList.contains('d-none')) {
    return;
  }

  setGroupDownloadStatus('<span class="text-info"><i class="bi bi-hourglass-split"></i> Saving...</span>');

  try {
    const response = await fetch(`/api/groups/${groupId}/download-settings`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ disable_file_downloads: disableDownloadsInput.checked })
    });
    const data = await response.json();

    if (response.ok && data.success) {
      disableDownloadsInput.checked = Boolean(data.disable_file_downloads);
      setGroupDownloadStatus('<span class="text-success"><i class="bi bi-check-circle-fill"></i> Saved successfully!</span>', 3000);
      return;
    }

    throw new Error(data.error || 'Failed to save download settings');
  } catch (error) {
    console.error('Error saving group download settings:', error);
    setGroupDownloadStatus(`<span class="text-danger"><i class="bi bi-exclamation-circle-fill"></i> Error: ${error.message}</span>`);
    showToast(`Error saving download settings: ${error.message}`, 'danger');
  }
}

async function loadGroupRetentionSettings() {
    const convSelect = document.getElementById('group-conversation-retention-days');
    const docSelect = document.getElementById('group-document-retention-days');

    if (!convSelect || !docSelect) return;

    try {
        const orgDefaultsResp = await fetch('/api/retention-policy/defaults/group');
        const orgData = await orgDefaultsResp.json();

        if (orgData.success) {
            const convDefaultOption = convSelect.querySelector('option[value="default"]');
            const docDefaultOption = docSelect.querySelector('option[value="default"]');

            if (convDefaultOption) {
                convDefaultOption.textContent = `Using organization default (${orgData.default_conversation_label})`;
            }
            if (docDefaultOption) {
                docDefaultOption.textContent = `Using organization default (${orgData.default_document_label})`;
            }
        }
    } catch (error) {
        console.error('Error loading group retention defaults:', error);
    }

    try {
        const groupResp = await fetch(`/api/groups/${groupId}`);

        if (!groupResp.ok) {
            throw new Error(`Failed to fetch group: ${groupResp.status}`);
        }

        const groupData = await groupResp.json();

        if (groupData && groupData.retention_policy) {
            const retentionPolicy = groupData.retention_policy;
            let convRetention = retentionPolicy.conversation_retention_days;
            let docRetention = retentionPolicy.document_retention_days;

            if (convRetention === undefined || convRetention === null) convRetention = 'default';
            if (docRetention === undefined || docRetention === null) docRetention = 'default';

            convSelect.value = convRetention;
            docSelect.value = docRetention;
        } else {
            convSelect.value = 'default';
            docSelect.value = 'default';
        }
    } catch (error) {
        console.error('Error loading group retention settings:', error);
        convSelect.value = 'default';
        docSelect.value = 'default';
    }
}

async function saveGroupRetentionSettings() {
    const convSelect = document.getElementById('group-conversation-retention-days');
    const docSelect = document.getElementById('group-document-retention-days');
    const statusSpan = document.getElementById('group-retention-save-status');

    if (!convSelect || !docSelect) return;

    const retentionData = {
        conversation_retention_days: convSelect.value,
        document_retention_days: docSelect.value
    };

    if (statusSpan) {
        statusSpan.innerHTML = '<span class="text-info"><i class="bi bi-hourglass-split"></i> Saving...</span>';
    }

    try {
        const response = await fetch(`/api/retention-policy/group/${groupId}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(retentionData)
        });

        const data = await response.json();

        if (response.ok && data.success) {
            if (statusSpan) {
                statusSpan.innerHTML = '<span class="text-success"><i class="bi bi-check-circle-fill"></i> Saved successfully!</span>';
                setTimeout(() => { statusSpan.innerHTML = ''; }, 3000);
            }
        } else {
            throw new Error(data.error || 'Failed to save retention settings');
        }
    } catch (error) {
        console.error('Error saving group retention settings:', error);
        if (statusSpan) {
            statusSpan.innerHTML = `<span class="text-danger"><i class="bi bi-exclamation-circle-fill"></i> Error: ${error.message}</span>`;
        }
        showToast(`Error saving retention settings: ${error.message}`, 'danger');
    }
}
