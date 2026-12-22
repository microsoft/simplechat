// GrantedConversationViewer.tsx
// One of a group's conversations, opened through approved access. It can only be read.
//
// It keeps its own copy and never touches the chat store, so nothing that acts on the open
// conversation can act on this one. Opening it is one recorded read: it is fetched once, and
// again only when the reader chooses Retry.

import { Fragment, useEffect, useState } from 'react';
import { Lock } from 'lucide-react';
import { Link } from 'react-router-dom';
import {
    describeWithheld, fetchGrantedConversation, maskedPlaces, summarizeCitations,
    type CitationSummary, type GrantedConversation, type GrantedMessage,
} from '../../lib/conversationAccess';
import { groupWorkspaceDocumentPath } from '../../lib/groupWorkspaceNavigation';
import { safeWebSourceUrl } from '../../lib/webCitations';
import { AssistantMarkdown } from '../chat/AssistantMarkdown';
import { MaskedSpan } from '../chat/MaskedSpan';
import { ReadOnlyMessageProvider } from '../chat/readOnlyMessage';
import { Modal } from '../ui/Modal';
import { GlassButton } from '../ui/primitives';
import { SectionError, SectionSkeleton } from './primitives';

// The longest delay a browser timer keeps; a longer one fires at once.
const MAX_TIMER_MS = 2 ** 31 - 1;

function when(value: string | null): string {
    const date = value ? new Date(value) : null;
    return date && !Number.isNaN(date.getTime()) ? date.toLocaleString() : '';
}

function count(value: number, one: string, many: string): string {
    return `${value.toLocaleString()} ${value === 1 ? one : many}`;
}

function Citation({ groupId, citation }: { groupId: string; citation: CitationSummary['citations'][number] }) {
    if (citation.type === 'web') {
        const url = safeWebSourceUrl(citation.url);
        return url
            ? <a href={url} target="_blank" rel="noopener noreferrer" className="text-accent underline">{citation.title}</a>
            : <>{citation.title}</>;
    }
    if (citation.type === 'tool') {
        return <>Tool: {citation.title}{citation.success === false ? ' (did not succeed)' : ''}</>;
    }
    const name = citation.title || citation.file_name || 'Unnamed document';
    const place = citation.location_value ? `, ${citation.location_label} ${citation.location_value}` : '';
    return citation.document_id
        ? <><Link to={groupWorkspaceDocumentPath(groupId, citation.document_id)} className="text-accent underline">{name}</Link>{place}</>
        : <>{name}{place}</>;
}

function Sources({ groupId, message }: { groupId: string; message: GrantedMessage }) {
    const { citations, otherWorkspaceDocuments, m365Items } = summarizeCitations(message.citations);
    const total = citations.length + otherWorkspaceDocuments + m365Items;
    return total ? (
        <details className="mt-2 text-xs text-text-2">
            <summary className="cursor-pointer text-text-3">{count(total, 'source', 'sources')}</summary>
            <ul className="mt-1 space-y-1">
                {citations.map((citation, index) => (
                    <li key={index} className="break-words"><Citation groupId={groupId} citation={citation} /></li>
                ))}
                {otherWorkspaceDocuments ? (
                    <li>{count(otherWorkspaceDocuments, 'document from another workspace', 'documents from other workspaces')}</li>
                ) : null}
                {m365Items ? <li>{count(m365Items, 'Microsoft 365 item', 'Microsoft 365 items')}</li> : null}
            </ul>
        </details>
    ) : null;
}

/** A question as it was typed, with each masked passage labelled where it was. */
function PlainText({ message }: { message: GrantedMessage }) {
    const content = message.content ?? '';
    const places = maskedPlaces(message);
    return (
        <p className="whitespace-pre-wrap break-words text-sm text-text-1">
            {places.map((place, index) => (
                <Fragment key={place.start}>
                    {content.slice(index ? places[index - 1].end : 0, place.start)}<MaskedSpan range={undefined} />
                </Fragment>
            ))}
            {content.slice(places.length ? places[places.length - 1].end : 0)}
        </p>
    );
}

function Message({ groupId, message }: { groupId: string; message: GrantedMessage }) {
    const withheld = describeWithheld(message);
    const author = message.role === 'assistant' ? (message.author || 'Assistant')
        : message.role === 'user' ? (message.author || 'Unknown person') : '';
    return (
        <li className={`rounded-xl border border-edge px-3 py-2 ${message.role === 'user' ? 'bg-accent-soft' : 'bg-surface-1'}`}>
            <p className="mb-1 break-words text-xs text-text-3">
                {[author, message.role === 'assistant' ? message.model : '', when(message.timestamp)].filter(Boolean).join(' \u00b7 ')}
            </p>
            {message.content ? (
                message.role === 'assistant' && !message.unavailable
                    ? <AssistantMarkdown content={message.content} masks={maskedPlaces(message)} />
                    : <PlainText message={message} />
            ) : null}
            {withheld ? <p className="break-words text-xs italic text-text-3">{withheld}</p> : null}
            <Sources groupId={groupId} message={message} />
        </li>
    );
}

function Transcript({ groupId, value }: { groupId: string; value: GrantedConversation }) {
    return (
        <div className="space-y-3">
            <div role="note" className="flex items-start gap-2 rounded-xl border border-edge bg-info-soft px-3 py-2 text-xs leading-relaxed text-text-2">
                <Lock size={15} className="mt-0.5 shrink-0 text-info" aria-hidden="true" />
                <div className="min-w-0 space-y-1">
                    <p>You can read this conversation, but not change, export or join it. Your access ends {when(value.access.expires_at)}. Opening it was recorded in the activity log.</p>
                    {value.content_scope === 'workspace_turns' ? (
                        <p>Only turns that used this group's documents are shown. {count(value.hidden_turn_count, 'other turn is', 'other turns are')} left out.</p>
                    ) : null}
                    {value.truncated ? <p>This conversation is very long. Only its first part is shown.</p> : null}
                </div>
            </div>
            {value.messages.length ? (
                <ReadOnlyMessageProvider value>
                    <ol className="space-y-2" aria-label="Messages">
                        {value.messages.map((message) => <Message key={message.id} groupId={groupId} message={message} />)}
                    </ol>
                </ReadOnlyMessageProvider>
            ) : <p className="text-sm text-text-3">There are no messages to show.</p>}
        </div>
    );
}

export function GrantedConversationViewer({ groupId, conversationId, title, onClose, onRefused }: {
    groupId: string;
    conversationId: string;
    title: string;
    onClose: () => void;
    /** The server refused, so what this person can read may have changed. */
    onRefused: () => void;
}) {
    const [value, setValue] = useState<GrantedConversation | null>(null);
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);

    useEffect(() => {
        const controller = new AbortController();
        setError('');
        void fetchGrantedConversation(groupId, conversationId, controller.signal)
            .then((loaded) => { if (!controller.signal.aborted) setValue(loaded); })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setError(cause instanceof Error ? cause.message : 'The conversation could not be opened.');
                onRefused();
            });
        return () => controller.abort();
    }, [groupId, conversationId, attempt, onRefused]);

    // What is on screen goes when the access does.
    const expiresAt = value?.access.expires_at;
    useEffect(() => {
        const remaining = Date.parse(expiresAt ?? '') - Date.now();
        if (Number.isNaN(remaining) || remaining > MAX_TIMER_MS) return undefined;
        const timer = window.setTimeout(() => {
            setValue(null);
            setError('Your access to this conversation has ended.');
            onRefused();
        }, Math.max(0, remaining));
        return () => window.clearTimeout(timer);
    }, [expiresAt, onRefused]);

    const owner = value?.conversation.owner;
    return (
        <Modal
            title={value?.conversation.title || title}
            description={owner ? [owner.display_name || owner.id, owner.email].filter(Boolean).join(' \u00b7 ') : undefined}
            onClose={onClose} size="xl" tall
        >
            {error ? (
                <SectionError message={error} action={<GlassButton size="sm"
                    onClick={() => setAttempt((current) => current + 1)}>Retry</GlassButton>} />
            ) : value ? <Transcript groupId={groupId} value={value} /> : <SectionSkeleton rows={5} />}
        </Modal>
    );
}
