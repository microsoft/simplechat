// chat-task-lists.js
//
// Makes the checkboxes that markdown task lists (`- [ ]` / `- [x]`) render in an assistant
// reply clickable, and saves each click to the message.
//
// The server writes the state into the stored markdown (POST /api/message/<id>/task-item), so a
// reload, the copy button and every export read the same text. A checkbox is identified by its
// position among the reply's task checkboxes, its label and how many the reply shows; the
// server matches those to one marker or refuses, and a refused click is undone here.

import { showToast } from "./chat-toast.js";

const TASK_CHECKBOX_CLASS = "chat-task-checkbox";
const TASK_ITEM_CLASS = "chat-task-item";
const TASK_CHECKBOX_SELECTOR = 'li > input[type="checkbox"], li > p:first-child > input[type="checkbox"]';

// Mirrors functions_markdown_task_lists.py so the copy button's markdown follows the click.
const TASK_ITEM_PATTERN = /^([ \t]*(?:>[ \t]*)*(?:[-*+]|\d{1,9}[.)])[ \t]+)\[([ xX])\]([ \t]+\S.*)$/;
const FENCE_PATTERN = /^[ \t]*(?:>[ \t]*)*(`{3,}|~{3,})/;

// Replaces each [text](target) with its text in one left-to-right pass. A scan rather than a
// regular expression, because a link pattern backtracks over a long run of brackets.
function stripMarkdownLinks(text) {
    const pieces = [];
    let cursor = 0;
    while (true) {
        const openBracket = text.indexOf("[", cursor);
        if (openBracket < 0) {
            break;
        }
        const closeBracket = text.indexOf("]", openBracket + 1);
        if (closeBracket < 0) {
            break;
        }
        if (text[closeBracket + 1] === "(") {
            const closeParen = text.indexOf(")", closeBracket + 2);
            if (closeParen < 0) {
                break;
            }
            pieces.push(text.slice(cursor, openBracket), text.slice(openBracket + 1, closeBracket));
            cursor = closeParen + 1;
        } else {
            pieces.push(text.slice(cursor, closeBracket + 1));
            cursor = closeBracket + 1;
        }
    }
    pieces.push(text.slice(cursor));
    return pieces.join("");
}

export function normalizeTaskLabel(label) {
    return stripMarkdownLinks(String(label || ""))
        .replace(/[^\p{L}\p{N}]+/gu, "")
        .toLowerCase();
}

export function findTaskListItems(markdown) {
    const text = String(markdown || "");
    const items = [];
    let openFence = null;
    let offset = 0;
    const lines = text.split(/(?<=\n)/);
    for (const line of lines) {
        const bareLine = line.replace(/\r?\n$/, "");
        const fenceMatch = bareLine.match(FENCE_PATTERN);
        if (fenceMatch) {
            const fence = fenceMatch[1];
            if (openFence === null) {
                openFence = fence;
            } else if (fence[0] === openFence[0] && fence.length >= openFence.length) {
                openFence = null;
            }
        } else if (openFence === null) {
            const itemMatch = bareLine.match(TASK_ITEM_PATTERN);
            if (itemMatch) {
                items.push({
                    stateOffset: offset + itemMatch[1].length + 1,
                    checked: itemMatch[2] === "x" || itemMatch[2] === "X",
                    label: itemMatch[3].trim(),
                });
            }
        }
        offset += line.length;
    }
    return items;
}

// Returns the markdown with one item set, or null when no item matches.
export function setTaskListItemInMarkdown(markdown, index, checked, label, total) {
    const text = String(markdown || "");
    const items = findTaskListItems(text);
    if (!items.length) {
        return null;
    }

    const normalizedLabel = normalizeTaskLabel(label);
    let target = null;
    const candidate = items[index];
    if (candidate && normalizedLabel && normalizeTaskLabel(candidate.label) === normalizedLabel) {
        target = candidate;
    }
    if (!target && normalizedLabel) {
        const matches = items
            .map((item, position) => ({ item, position }))
            .filter(({ item }) => normalizeTaskLabel(item.label) === normalizedLabel);
        if (matches.length) {
            matches.sort((a, b) => Math.abs(a.position - index) - Math.abs(b.position - index));
            target = matches[0].item;
        }
    }
    if (!target && total === items.length && candidate) {
        target = candidate;
    }
    if (!target) {
        return null;
    }

    const state = checked ? "x" : " ";
    return text.slice(0, target.stateOffset) + state + text.slice(target.stateOffset + 1);
}

function getTaskCheckboxes(container) {
    if (!container) {
        return [];
    }
    return Array.from(container.querySelectorAll(TASK_CHECKBOX_SELECTOR));
}

function getTaskLabel(checkbox) {
    const listItem = checkbox.closest("li");
    if (!listItem) {
        return "";
    }
    const clone = listItem.cloneNode(true);
    clone.querySelectorAll("ul, ol").forEach((nestedList) => nestedList.remove());
    return (clone.textContent || "").trim();
}

function isPersistedMessageId(messageId) {
    const value = String(messageId || "").trim();
    return Boolean(value) && !value.startsWith("msg-") && !value.startsWith("temp_");
}

function canSaveTaskState(messageDiv) {
    const messageId = messageDiv?.getAttribute("data-message-id");
    const conversationId = String(messageDiv?.dataset?.conversationId || window.currentConversationId || "").trim();
    if (!isPersistedMessageId(messageId) || !conversationId) {
        return false;
    }
    // The save route covers conversations a user owns or takes part in through the personal
    // container. A shared conversation keeps its messages elsewhere, so its boxes stay read-only.
    if (window.chatCollaboration?.isCollaborationConversation?.(conversationId)) {
        return false;
    }
    return true;
}

function setCheckboxState(checkbox, checked) {
    checkbox.checked = checked;
    // The attribute is what node clones carry, and the masking feature restores clones.
    checkbox.toggleAttribute("checked", checked);
}

function updateMaskingSnapshot(messageDiv, index, checked) {
    const snapshotNodes = messageDiv._maskingOriginalNodes;
    if (!Array.isArray(snapshotNodes) || !snapshotNodes.length) {
        return;
    }
    const holder = document.createElement("div");
    // Moving the stored nodes into a holder lets the same selector find the boxes; they are
    // moved back into a fresh array right after, so the snapshot keeps the same nodes.
    snapshotNodes.forEach((node) => holder.appendChild(node));
    const snapshotCheckbox = getTaskCheckboxes(holder)[index];
    if (snapshotCheckbox) {
        snapshotCheckbox.toggleAttribute("checked", checked);
    }
    messageDiv._maskingOriginalNodes = Array.from(holder.childNodes);
}

function updateCopyMarkdown(messageDiv, index, checked, label, total) {
    const copyButton = messageDiv.querySelector(".copy-btn[data-hidden-text-id]");
    const hiddenTextId = copyButton?.getAttribute("data-hidden-text-id");
    const hiddenText = hiddenTextId ? document.getElementById(hiddenTextId) : null;
    if (!hiddenText) {
        return;
    }
    const updated = setTaskListItemInMarkdown(hiddenText.value, index, checked, label, total);
    if (updated !== null) {
        hiddenText.value = updated;
    }
}

function enqueueSave(messageDiv, save) {
    // One request at a time per message: each save reads and replaces the whole message, so
    // two at once would conflict.
    const previous = messageDiv._taskSaveQueue || Promise.resolve();
    const next = previous.catch(() => {}).then(save);
    messageDiv._taskSaveQueue = next;
    return next;
}

async function saveTaskState(messageDiv, checkbox) {
    const messageText = messageDiv.querySelector(".message-text");
    const checkboxes = getTaskCheckboxes(messageText);
    const index = checkboxes.indexOf(checkbox);
    if (index < 0) {
        return;
    }

    const checked = checkbox.checked;
    const label = getTaskLabel(checkbox);
    const total = checkboxes.length;
    const messageId = messageDiv.getAttribute("data-message-id");
    const conversationId = String(messageDiv.dataset.conversationId || window.currentConversationId || "").trim();

    setCheckboxState(checkbox, checked);
    checkbox.setAttribute("aria-busy", "true");

    try {
        await enqueueSave(messageDiv, async () => {
            const response = await fetch(`/api/message/${encodeURIComponent(messageId)}/task-item`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    conversation_id: conversationId,
                    index,
                    checked,
                    label,
                    total,
                }),
            });
            if (!response.ok) {
                const payload = await response.json().catch(() => ({}));
                throw new Error(payload.error || "The checklist item could not be saved.");
            }
        });
        updateMaskingSnapshot(messageDiv, index, checked);
        updateCopyMarkdown(messageDiv, index, checked, label, total);
    } catch (error) {
        setCheckboxState(checkbox, !checked);
        showToast(error.message || "The checklist item could not be saved.", "danger");
    } finally {
        checkbox.removeAttribute("aria-busy");
    }
}

/**
 * Turn the read-only task checkboxes in an assistant reply into saved, clickable ones.
 * Safe to call again after the reply's content is re-rendered.
 */
export function enableTaskListCheckboxes(messageDiv) {
    const messageText = messageDiv?.querySelector(".message-text");
    const checkboxes = getTaskCheckboxes(messageText);
    if (!checkboxes.length) {
        return;
    }

    const editable = canSaveTaskState(messageDiv);
    checkboxes.forEach((checkbox) => {
        checkbox.classList.add("form-check-input", TASK_CHECKBOX_CLASS);
        checkbox.closest("li")?.classList.add(TASK_ITEM_CLASS);
        checkbox.disabled = !editable;
        checkbox.setAttribute("aria-label", getTaskLabel(checkbox) || "Checklist item");
    });

    if (editable && !messageDiv._taskListListenerAttached) {
        messageDiv._taskListListenerAttached = true;
        messageDiv.addEventListener("change", (event) => {
            const checkbox = event.target;
            if (!(checkbox instanceof HTMLInputElement) || !checkbox.classList.contains(TASK_CHECKBOX_CLASS)) {
                return;
            }
            void saveTaskState(messageDiv, checkbox);
        });
    }
}
