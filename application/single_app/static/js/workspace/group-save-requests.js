// group-save-requests.js
// Files from conversations that wait for a group's approval, grouped by conversation.
//
// Each file is decided on its own through the route the modern interface uses, so "Approve all" is one
// decision per file and a file that changed meanwhile does not stop the others. The conversation is
// not named, because an approver may not be able to open it.

const DONE_LABELS = { approve: 'approved', reject: 'not approved', cancel: 'cancelled' };

let latestLoad = 0;

function countFiles(count) {
    return `${count} ${count === 1 ? 'file' : 'files'}`;
}

function groupDocumentsUrl(groupId) {
    return `/api/groups/${encodeURIComponent(groupId)}/documents`;
}

async function decideFile(groupId, file, decision) {
    const response = await fetch(
        `${groupDocumentsUrl(groupId)}/${encodeURIComponent(file.document_id)}/artifact/${decision}`,
        {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'same-origin',
            body: JSON.stringify({ expected_etag: file.etag }),
        },
    );
    return response.ok;
}

function createDecisionButton(label, name, className, onClick) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = `btn btn-sm ${className}`;
    button.textContent = label;
    button.setAttribute('aria-label', `${label}: ${name}`);
    button.addEventListener('click', onClick);
    return button;
}

/** Show the group's waiting files in `container`; hide it when there are none. */
export async function loadGroupSaveRequests(container, groupId, { onDecided, showMessage }) {
    latestLoad += 1;
    const load = latestLoad;
    let requests = null;
    try {
        const response = await fetch(`${groupDocumentsUrl(groupId)}/save-requests`, { credentials: 'same-origin' });
        requests = response.ok ? await response.json() : null;
    } catch (error) {
        // The same requests are on their document rows, so a failed read costs only the grouping.
        console.warn('The files waiting for approval could not be listed.', error);
    }
    if (load !== latestLoad) {
        return;
    }
    const groups = requests?.groups || [];
    container.classList.toggle('d-none', !groups.length);
    container.replaceChildren();
    if (!groups.length) {
        return;
    }

    const decide = async (files, decision) => {
        container.querySelectorAll('button').forEach(button => { button.disabled = true; });
        const failedNames = [];
        for (const file of files) {
            const isDecided = await decideFile(groupId, file, decision).catch(() => false);
            if (!isDecided) {
                failedNames.push(file.file_name);
            }
        }
        const summary = `${countFiles(files.length - failedNames.length)} ${DONE_LABELS[decision]}.`;
        showMessage(
            failedNames.length ? `${summary} Not confirmed: ${failedNames.join(', ')}. Review them again.` : summary,
            failedNames.length ? 'warning' : 'success',
        );
        onDecided();
    };

    const createButtons = (files, isRequester, name, isGroup) => {
        const wrapper = document.createElement('div');
        wrapper.className = 'd-flex flex-wrap gap-2';
        if (requests.can_decide) {
            wrapper.append(
                createDecisionButton(isGroup ? 'Approve all' : 'Approve', name, 'btn-outline-success', () => decide(files, 'approve')),
                createDecisionButton(isGroup ? 'Reject all' : 'Reject', name, 'btn-outline-danger', () => decide(files, 'reject')),
            );
        } else if (isRequester) {
            wrapper.append(createDecisionButton(
                isGroup ? 'Cancel all' : 'Cancel request', name, 'btn-outline-secondary', () => decide(files, 'cancel'),
            ));
        }
        return wrapper;
    };

    const heading = document.createElement('h6');
    heading.className = 'mb-2';
    heading.textContent = 'Waiting for approval';
    container.appendChild(heading);
    groups.forEach(group => {
        const block = document.createElement('div');
        block.className = 'border rounded p-2 mb-2';
        const header = document.createElement('div');
        header.className = 'd-flex flex-wrap align-items-center justify-content-between gap-2';
        const label = document.createElement('span');
        label.className = 'small text-muted';
        label.textContent = `${countFiles(group.files.length)} from one conversation, asked for by ${group.is_requester ? 'you' : group.requested_by}`;
        header.appendChild(label);
        if (group.files.length > 1) {
            header.appendChild(createButtons(group.files, group.is_requester, label.textContent, true));
        }
        block.appendChild(header);
        group.files.forEach(file => {
            const row = document.createElement('div');
            row.className = 'd-flex flex-wrap align-items-center justify-content-between gap-2 py-1';
            const name = document.createElement('span');
            name.className = 'text-break';
            name.textContent = file.file_name;
            row.append(name, createButtons([file], group.is_requester, file.file_name, false));
            block.appendChild(row);
        });
        container.appendChild(block);
    });
    if (requests.truncated) {
        const note = document.createElement('p');
        note.className = 'small text-muted mb-0';
        note.textContent = 'Only the first requests are shown. Decide these to see the rest.';
        container.appendChild(note);
    }
}
