// chat-workspace-save.js
// The Save to workspace control on a file, chart, diagram or image a conversation made.
//
// The control saves to the workspace the conversation belongs to, without a dialog; another workspace
// is chosen from the menu beside it. How far a file got comes from the server, which records each save
// on the file itself, so the control says the same after a reload and in the modern interface.

const SAVES_URL = '/api/chat_artifacts/saves';
const SAVE_URL = '/api/chat_artifacts/promote';
// An automatic save runs after the file is ready, so it can land a little later than the card.
const AUTOMATIC_SAVE_CHECKS_MS = [3000, 8000, 20000, 60000];
const FILES_PER_REQUEST = 100;
const BLOCKS_URL = '/api/saved-blocks';
const BLOCKS_PER_REQUEST = 50;

const REASONS = {
    download_approval_pending: 'This file can be saved once it is approved for download.',
    download_not_approved: 'This file was not approved, so it cannot be saved.',
    file_type_not_allowed: 'This type of file cannot be added to a workspace.',
    workspace_uploads_closed: 'The group is not accepting files at the moment.',
    no_workspace: 'You have no workspace this file can be saved to.',
    no_file_storage: 'Images cannot be saved yet, because file storage is not set up. Ask an administrator.',
};

const ANSWER_STATES = {
    queued: 'saved',
    approved: 'saved',
    pending_approval: 'waiting_approval',
    rejected: 'rejected',
    cancelled: 'not_saved',
};

const WORKSPACE_PAGES = { personal: '/workspace', group: '/group_workspaces', public: '/public_workspaces' };

let waitingControls = new Map();
let isScheduled = false;

function text(value) {
    return String(value || '').trim();
}

async function postJson(url, body) {
    const response = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    // A 409 with a publication is an answer: a copy may exist, so it is not a failure.
    if (!response.ok && !(response.status === 409 && data?.publication)) {
        throw new Error(data?.error || 'The file could not be saved. Try again.');
    }
    return data;
}

async function readSaves(conversationId, controls) {
    const byMessage = new Map();
    controls.forEach(control => {
        byMessage.set(control.messageId, [...(byMessage.get(control.messageId) || []), control]);
    });
    const messageIds = [...byMessage.keys()];
    for (let start = 0; start < messageIds.length; start += FILES_PER_REQUEST) {
        const ids = messageIds.slice(start, start + FILES_PER_REQUEST);
        try {
            const answer = await postJson(SAVES_URL, { conversation_id: conversationId, message_ids: ids });
            ids.forEach(messageId => byMessage.get(messageId).forEach(control => control.receive(answer)));
        } catch (error) {
            // Without an answer no control is drawn. Opening the conversation again asks again.
            console.warn('The saved state of generated files could not be read.', error);
        }
    }
}

async function readBlockSaves(conversationId, controls) {
    for (let start = 0; start < controls.length; start += BLOCKS_PER_REQUEST) {
        const batch = controls.slice(start, start + BLOCKS_PER_REQUEST);
        try {
            const answer = await postJson(`${BLOCKS_URL}/state`, {
                conversation_id: conversationId,
                shared: batch[0].isShared,
                blocks: batch.map(control => control.block),
            });
            batch.forEach(control => control.receive(answer));
        } catch (error) {
            console.warn('The saved state of charts, diagrams and images could not be read.', error);
        }
    }
}

function requestState(control) {
    const conversationControls = waitingControls.get(control.conversationId) || [];
    conversationControls.push(control);
    waitingControls.set(control.conversationId, conversationControls);
    if (isScheduled) {
        return;
    }
    isScheduled = true;
    window.setTimeout(() => {
        const batch = waitingControls;
        waitingControls = new Map();
        isScheduled = false;
        batch.forEach((controls, conversationId) => {
            const files = controls.filter(item => !item.block);
            const blocks = controls.filter(item => item.block);
            if (files.length) {
                readSaves(conversationId, files);
            }
            if (blocks.length) {
                readBlockSaves(conversationId, blocks);
            }
        });
    }, 0);
}

function createButton(label, fileName, className, onClick) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = className;
    button.textContent = label;
    button.setAttribute('aria-label', `${label}: ${fileName}`);
    button.addEventListener('click', onClick);
    return button;
}

function otherDestinations(answer) {
    const destination = answer.destination || {};
    const settings = window.appSettings || {};
    const others = [];
    if (answer.personal_available && destination.workspace_scope !== 'personal') {
        others.push({ workspace_scope: 'personal', name: 'My workspace' });
    }
    if (settings.enable_group_workspaces !== false) {
        (window.userGroups || []).forEach(group => {
            if (text(group?.id) && text(group.id) !== text(destination.group_id)) {
                others.push({ workspace_scope: 'group', group_id: text(group.id), name: text(group.name) || 'Group workspace' });
            }
        });
    }
    if (settings.enable_public_workspaces !== false) {
        (window.userVisiblePublicWorkspaces || []).forEach(workspace => {
            if (text(workspace?.id)) {
                others.push({
                    workspace_scope: 'public',
                    public_workspace_id: text(workspace.id),
                    name: text(workspace.name) || 'Public workspace',
                });
            }
        });
    }
    return others;
}

class WorkspaceSaveControl {
    constructor(outputMetadata, fileName, onAction) {
        this.conversationId = text(outputMetadata?.conversation_id || window.currentConversationId);
        this.messageId = text(outputMetadata?.artifact_message_id);
        this.fileName = fileName;
        this.onAction = onAction;
        this.checksDone = 0;
        this.answer = null;
        this.save = null;
        this.element = document.createElement('span');
        this.element.className = 'generated-artifact-save-control d-none';
    }

    findSave(answer) {
        return answer?.files?.[this.messageId];
    }

    receive(answer) {
        const save = this.findSave(answer);
        if (!save) {
            return;
        }
        this.answer = answer;
        this.save = save;
        this.render();
        if (answer.mode === 'always' && save.state === 'not_saved') {
            const wait = AUTOMATIC_SAVE_CHECKS_MS[this.checksDone];
            if (wait !== undefined) {
                this.checksDone += 1;
                window.setTimeout(() => {
                    if (this.element.isConnected) {
                        requestState(this);
                    }
                }, wait);
            }
        }
    }

    async run(action) {
        this.element.replaceChildren(this.status('Saving...', 'text-muted'));
        let failure = '';
        try {
            await action();
        } catch (error) {
            failure = error.message || 'The file could not be saved. Try again.';
        }
        this.render(failure);
    }

    saveTo(destination) {
        if (typeof this.onAction === 'function') {
            this.onAction();
        }
        return this.run(async () => {
            const target = { workspace_scope: destination.workspace_scope };
            if (destination.group_id) {
                target.group_id = destination.group_id;
            }
            if (destination.public_workspace_id) {
                target.public_workspace_id = destination.public_workspace_id;
            }
            const result = await postJson(SAVE_URL, {
                conversation_id: this.conversationId,
                message_id: this.messageId,
                ...target,
            });
            this.save = { ...target, own: true, state: ANSWER_STATES[result?.publication?.state] || 'unconfirmed' };
        });
    }

    cancel() {
        return this.run(async () => {
            this.save = await postJson(`${SAVES_URL}/cancel`, {
                conversation_id: this.conversationId,
                message_id: this.messageId,
            });
        });
    }

    status(label, className) {
        const status = document.createElement('span');
        status.className = `small ${className}`;
        status.setAttribute('role', 'status');
        status.textContent = label;
        return status;
    }

    button(label, onClick) {
        return createButton(
            label, this.fileName, 'btn btn-sm btn-outline-secondary generated-artifact-save-btn', onClick,
        );
    }

    menu(includesOwn) {
        const others = otherDestinations(this.answer);
        const choices = [
            ...(includesOwn ? [{ label: 'Save to workspace', destination: this.answer.destination }] : []),
            ...others.map(destination => ({ label: `Save to ${destination.name}`, destination })),
        ];
        if (!choices.length) {
            return null;
        }
        const wrapper = document.createElement('span');
        wrapper.className = 'dropdown';
        const toggle = createButton('', this.fileName, 'btn btn-sm btn-outline-secondary', () => {});
        toggle.setAttribute('aria-label', `Save options for ${this.fileName}`);
        toggle.setAttribute('data-bs-toggle', 'dropdown');
        toggle.setAttribute('aria-expanded', 'false');
        const icon = document.createElement('i');
        icon.className = 'bi bi-three-dots';
        icon.setAttribute('aria-hidden', 'true');
        toggle.appendChild(icon);
        const list = document.createElement('ul');
        list.className = 'dropdown-menu';
        choices.forEach(choice => {
            const item = document.createElement('li');
            item.appendChild(createButton(
                choice.label, this.fileName, 'dropdown-item', () => this.saveTo(choice.destination),
            ));
            list.appendChild(item);
        });
        wrapper.append(toggle, list);
        return wrapper;
    }

    savedUrl() {
        return WORKSPACE_PAGES[this.save.workspace_scope] || WORKSPACE_PAGES.personal;
    }

    offer() {
        const isHidden = this.answer.mode === 'never';
        return [
            isHidden ? null : this.button('Save to workspace', () => this.saveTo(this.answer.destination)),
            this.menu(isHidden),
        ];
    }

    parts() {
        const { state } = this.save;
        const { destination } = this.answer;
        if (state === 'saved') {
            const saved = this.status('', 'text-success');
            const link = document.createElement('a');
            link.href = this.savedUrl();
            link.className = 'link-success';
            link.textContent = 'Saved to workspace';
            saved.appendChild(link);
            return [saved];
        }
        if (state === 'waiting_approval') {
            return [
                this.status('Waiting for approval', 'text-warning-emphasis'),
                this.save.own ? this.button('Cancel request', () => this.cancel()) : null,
            ];
        }
        if (state === 'rejected') {
            return [
                this.status('Not approved', 'text-warning-emphasis'),
                this.answer.personal_available
                    ? this.button('Save to my workspace', () => this.saveTo({ workspace_scope: 'personal' })) : null,
            ];
        }
        if (state === 'unconfirmed') {
            return [
                this.button('Check again', () => this.saveTo(this.save)),
                this.status('The save could not be confirmed. Checking again does not make a second copy.', 'text-muted'),
            ];
        }
        if (state === 'removed') {
            return [
                this.status('No longer in the workspace', 'text-muted'),
                ...(destination?.open ? this.offer() : []),
            ];
        }
        if (state === 'blocked') {
            const reason = this.answer.mode === 'never' ? '' : REASONS[this.save.reason_code];
            return [reason ? this.status(reason, 'text-muted') : null];
        }
        return destination ? this.offer() : [];
    }

    render(failure = '') {
        const parts = this.parts().filter(Boolean);
        if (failure) {
            const alert = document.createElement('span');
            alert.className = 'small text-danger';
            alert.setAttribute('role', 'alert');
            alert.textContent = failure;
            parts.push(alert);
        }
        this.element.replaceChildren(...parts);
        this.element.classList.toggle('d-none', !parts.length);
        this.element.classList.toggle('d-inline-flex', parts.length > 0);
        this.element.classList.add('flex-wrap', 'align-items-center', 'gap-2');
    }
}

/**
 * The same control for a chart or diagram inside a reply, or for a generated image.
 *
 * It saves only to the conversation's own workspace. A saved one is changed in the modern interface,
 * so its link opens it there.
 */
class BlockSaveControl extends WorkspaceSaveControl {
    constructor(messageId, block, name) {
        super({ artifact_message_id: messageId }, name);
        this.isShared = window.chatCollaboration?.isCollaborationConversation?.(this.conversationId) === true;
        this.block = { message_id: this.messageId, ...block };
        this.element.className = 'sc-block-save-control d-none';
    }

    findSave(answer) {
        return (answer?.blocks || []).find(save => save.message_id === this.messageId
            && save.block_kind === this.block.block_kind && save.block_index === this.block.block_index);
    }

    send(url, extra = {}) {
        return this.run(async () => {
            this.save = await postJson(url, {
                conversation_id: this.conversationId,
                shared: this.isShared,
                ...this.block,
                ...extra,
            });
        });
    }

    saveTo(destination) {
        // Without a place named, the server uses the conversation's workspace. Naming the person's
        // own is only needed after a group didn't approve it.
        return this.send(BLOCKS_URL, this.save.state === 'rejected' ? { workspace_scope: destination.workspace_scope } : {});
    }

    cancel() {
        return this.send(`${BLOCKS_URL}/cancel`);
    }

    menu(includesOwn) {
        return includesOwn ? this.button('Save to workspace', () => this.saveTo(this.answer.destination)) : null;
    }

    offer() {
        // "Never" keeps the control out of the way in the modern interface's menu. Classic has no menu
        // on a chart, so there it offers nothing.
        return this.answer.mode === 'never' ? [] : super.offer();
    }

    savedUrl() {
        if (!this.save.document_id) {
            return super.savedUrl();
        }
        const query = new URLSearchParams({ document_id: this.save.document_id });
        return this.save.workspace_scope === 'group'
            ? `/v2/groups/${encodeURIComponent(this.save.group_id)}/documents?${query}`
            : `/v2/workspace/documents?${query}`;
    }
}

const BLOCK_NAMES = { mermaid: 'diagram', simplechart: 'chart' };

function placeBlockControl(figure, messageId, block, name) {
    const control = new BlockSaveControl(messageId, block, name);
    if (!control.conversationId || !control.messageId) {
        return;
    }
    const previous = figure.nextElementSibling;
    if (previous?.classList.contains('sc-block-save-control')) {
        previous.remove();
    }
    figure.after(control.element);
    requestState(control);
}

/** Put the control under a generated image, which is a message of its own wherever it is drawn. */
export function attachImageSaveControl(image, messageId) {
    placeBlockControl(image, messageId, { block_kind: 'image', block_index: 0, source_hash: 'image' }, 'image');
}

/** Put the control under every chart and diagram of one stored reply, or under the image a message is. */
export function attachBlockSaveControls(messageElement) {
    const messageId = text(messageElement?.dataset?.messageId);
    if (!messageId) {
        return;
    }
    messageElement.querySelectorAll('img[data-save-message-id]').forEach(image => {
        attachImageSaveControl(image, image.dataset.saveMessageId);
    });
    messageElement.querySelectorAll('[data-block-kind][data-source-hash]').forEach(figure => {
        const index = Number(figure.dataset.blockIndex);
        placeBlockControl(figure, messageId, {
            block_kind: figure.dataset.blockKind,
            block_index: index,
            source_hash: figure.dataset.sourceHash,
        }, `${BLOCK_NAMES[figure.dataset.blockKind] || 'item'} ${index + 1}`);
    });
}

/** The control for one generated file, or null for a file that has no message of its own yet. */
export function createWorkspaceSaveControl(outputMetadata, fileName, onAction) {
    const control = new WorkspaceSaveControl(outputMetadata, fileName, onAction);
    if (!control.conversationId || !control.messageId) {
        return null;
    }
    requestState(control);
    return control.element;
}
