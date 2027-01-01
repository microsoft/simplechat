// ConversationTranscript.tsx
// The messages of a conversation somebody else had, laid out like the chat and only to be read.

import { Fragment, useState } from 'react';
import { clsx } from 'clsx';
import { EyeOff, FileText, Image, ShieldAlert } from 'lucide-react';
import { Link } from 'react-router-dom';
import {
    describeWithheld, maskedPlaces, shortDate, summarizeCitations, type CitationSummary, type GrantedMessage,
} from '../../lib/conversationAccess';
import { groupWorkspaceDocumentPath } from '../../lib/groupWorkspaceNavigation';
import { safeWebSourceUrl } from '../../lib/webCitations';
import { AssistantMarkdown } from '../chat/AssistantMarkdown';
import { MaskedSpan } from '../chat/MaskedSpan';

const SOURCES_SHOWN = 6;
// Marks a message whose text is all hidden, so it can't be taken for an empty one.
const HATCH = { backgroundImage: 'repeating-linear-gradient(135deg, var(--surface-2) 0 6px, transparent 6px 12px)' };

export function count(value: number, one: string, many: string): string {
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
    const place = citation.location_value ? `, ${citation.location_label.toLowerCase()} ${citation.location_value}` : '';
    return citation.document_id
        ? <Link to={groupWorkspaceDocumentPath(groupId, citation.document_id)} className="text-accent underline">{name}{place}</Link>
        : <>{name}{place}</>;
}

function Sources({ groupId, message }: { groupId: string; message: GrantedMessage }) {
    const [all, setAll] = useState(false);
    const { citations, otherWorkspaceDocuments, m365Items, otherConversations } = summarizeCitations(message.citations);
    const unnamed = [
        otherWorkspaceDocuments ? `${count(otherWorkspaceDocuments, 'document', 'documents')} from another workspace` : '',
        m365Items ? count(m365Items, 'Microsoft 365 item', 'Microsoft 365 items') : '',
        otherConversations
            ? count(otherConversations, 'message from another conversation', 'messages from other conversations') : '',
    ].filter(Boolean).join(' and ');
    if (!citations.length && !unnamed) return null;
    return (
        <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs text-text-3">
            <span>Sources</span>
            {citations.slice(0, all ? undefined : SOURCES_SHOWN).map((citation, index) => (
                <span key={index} className="min-w-0 rounded-full border border-edge bg-surface-1 px-2 py-0.5 break-words text-text-2">
                    <Citation groupId={groupId} citation={citation} />
                </span>
            ))}
            {citations.length > SOURCES_SHOWN ? (
                <button type="button" className="text-accent underline" aria-expanded={all} onClick={() => setAll((value) => !value)}>
                    {all ? 'Show fewer sources' : `Show all ${citations.length} sources`}
                </button>
            ) : null}
            {unnamed ? <span>{citations.length ? 'and ' : ''}{unnamed}</span> : null}
        </div>
    );
}

/** A question as it was typed, with each masked passage labelled where it was. */
function PlainText({ message }: { message: GrantedMessage }) {
    const content = message.content ?? '';
    const places = maskedPlaces(message);
    return (
        <p className="whitespace-pre-wrap break-words">
            {places.map((place, index) => (
                <Fragment key={place.start}>
                    {content.slice(index ? places[index - 1].end : 0, place.start)}<MaskedSpan range={undefined} />
                </Fragment>
            ))}
            {content.slice(places.length ? places[places.length - 1].end : 0)}
        </p>
    );
}

/** Something that is named in the conversation and not shown: an upload, an image or a blocked message. */
function Placeholder({ message }: { message: GrantedMessage }) {
    const Icon = message.role === 'file' ? FileText : message.role === 'image' ? Image : ShieldAlert;
    return (
        <li className={clsx('flex', message.uploaded ? 'justify-end' : 'justify-start')}>
            <span className="inline-flex max-w-[85%] min-w-0 items-center gap-2 rounded-2xl border border-dashed border-edge-strong px-4 py-2 text-xs text-text-3">
                <Icon size={14} className="shrink-0" aria-hidden="true" />
                <span className="min-w-0 break-words">{describeWithheld(message) ?? message.content}</span>
            </span>
        </li>
    );
}

/** One message, read only. Used inside an ordered list. */
export function TranscriptMessage({ groupId, message }: { groupId: string; message: GrantedMessage }) {
    if (message.role !== 'user' && message.role !== 'assistant') return <Placeholder message={message} />;
    const asked = message.role === 'user';
    const author = message.author || (asked ? 'Unknown person' : 'Assistant');
    return (
        <li className={clsx('flex flex-col', asked ? 'items-end' : 'items-start')}>
            <p className="mb-1 max-w-full px-1 text-[11px] break-words text-text-3">
                {[author, asked ? '' : message.model, shortDate(message.timestamp)].filter(Boolean).join(' \u00b7 ')}
            </p>
            {message.masked === 'all' ? (
                <div style={HATCH} className="flex w-[min(26rem,85%)] items-center justify-center rounded-2xl border border-edge-strong px-4 py-5">
                    <span className="inline-flex items-center gap-1.5 rounded-full bg-surface-solid px-2.5 py-1 text-xs font-medium text-text-2">
                        <EyeOff size={12} aria-hidden="true" />{describeWithheld(message)}
                    </span>
                </div>
            ) : (
                <div className={clsx('max-w-[min(46rem,85%)] min-w-0 rounded-2xl px-4 py-3 text-sm text-text-1',
                    asked ? 'bg-accent-soft' : 'glass-flat chat-assistant-bubble')}>
                    {message.content && !asked && !message.unavailable
                        ? <AssistantMarkdown content={message.content} masks={maskedPlaces(message)} />
                        : <PlainText message={message} />}
                    <Sources groupId={groupId} message={message} />
                </div>
            )}
        </li>
    );
}
