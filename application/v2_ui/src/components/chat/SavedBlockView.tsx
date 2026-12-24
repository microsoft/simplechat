// SavedBlockView.tsx
// A saved chart, diagram or image shown by itself: opened from Documents or a citation, or as a card in a
// conversation that uses it.
//
// It is drawn and edited by the components a reply uses. Only where a change goes is different.

import { useMemo, useState } from 'react';
import { BarChart3, Image as ImageIcon, PenLine, Workflow } from 'lucide-react';
import { savedBlockReadOnlyReason, type AttachedBlock, type SavedBlockAccess } from '../../lib/savedBlocks';
import { useImageEditCapability } from '../../lib/imageRevisions';
import { effectiveReferenceImageLimit, toImageReferenceRequest } from '../../lib/imageReferences';
import { useSavedBlockItem } from '../../lib/useSavedBlockItem';
import { useSavedImageItem } from '../../lib/useSavedImageItem';
import { useFeature } from '../../stores/bootstrapStore';
import { useChatStore } from '../../stores/chatStore';
import { ChartBlockEditor, ChartFigure } from './InlineChart';
import { DiagramBlockEditor, DiagramFigure } from './MermaidDiagram';
import { ImageEditor } from './ImageEditor';
import { Modal } from '../ui/Modal';

/** View from Documents or a citation: the editor, which someone who can't change the item gets read-only. */
export function SavedBlockDialog({ access, title, onClose }: {
    access: SavedBlockAccess;
    title: string;
    onClose: () => void;
}) {
    const { item, problem, revisions } = useSavedBlockItem(access);
    if (!item) {
        return (
            <Modal title={title} onClose={onClose}>
                <p role={problem ? 'alert' : 'status'} className="text-sm text-text-2">{problem ?? 'Opening…'}</p>
            </Modal>
        );
    }
    const Editor = item.block_kind === 'mermaid' ? DiagramBlockEditor : ChartBlockEditor;
    return <Editor title={revisions.saved?.title || item.title} source={item.original_source} revisions={revisions} onClose={onClose} />;
}

/** The same for an image. */
export function SavedImageDialog({ access, title, onClose }: {
    access: SavedBlockAccess;
    title: string;
    onClose: () => void;
}) {
    const { item, problem, revisions, imageSrc, downloadHref } = useSavedImageItem(access);
    const capability = useImageEditCapability();
    if (!item) {
        return (
            <Modal title={title} onClose={onClose}>
                <p role={problem ? 'alert' : 'status'} className="text-sm text-text-2">{problem ?? 'Opening…'}</p>
            </Modal>
        );
    }
    return (
        <ImageEditor title={revisions.saved?.title || item.title} imageSrc={imageSrc} downloadHref={downloadHref}
            revisions={revisions} capability={capability} onClose={onClose} />
    );
}

interface AttachedCardProps {
    item: AttachedBlock;
    conversationId: string;
    shared: boolean;
    onChanged: () => void;
}

const IMAGE_ACTION = 'inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs font-medium text-text-3 transition-colors hover:bg-surface-2 hover:text-text-1';

function AttachedImageCard({ item, conversationId, shared, onChanged }: AttachedCardProps) {
    const [editorOpen, setEditorOpen] = useState(false);
    const access = useMemo<SavedBlockAccess>(
        () => ({ documentId: item.document_id, conversationId, shared }), [item.document_id, conversationId, shared],
    );
    const { revisions, imageSrc, downloadHref } = useSavedImageItem(
        access, { readItem: item.live, refreshKey: item.version, shown: item, onChanged },
    );
    const capability = useImageEditCapability();
    const generation = useFeature('enable_image_generation');
    const readOnly = savedBlockReadOnlyReason(revisions.saved, revisions.noun);
    // A reference is read from Documents, so only someone who can open the image there can use it as one.
    const groupId = item.workspace.startsWith('group:') ? item.workspace.slice('group:'.length) : null;
    const reference = !shared && item.live && item.can_open && generation && effectiveReferenceImageLimit(capability) > 0
        ? toImageReferenceRequest({
            type: 'document', document_id: item.document_id, scope: groupId ? 'group' : 'personal', scope_id: groupId,
        }) : null;
    const open = item.live && revisions.canPersist;
    return (
        <section aria-label={`${item.title} from Documents`} className="my-2">
            <p className="flex items-center gap-1.5 px-1 text-xs text-text-3">
                <ImageIcon size={13} aria-hidden="true" />
                <span className="font-medium text-text-2">{item.title}</span> from Documents
            </p>
            <img src={imageSrc} alt={revisions.prompt || item.title}
                className="mt-1 max-h-[28rem] max-w-full rounded-xl object-contain sm:max-w-md" />
            <div className="flex flex-wrap items-center gap-1">
                {open && (
                    <button type="button" className={IMAGE_ACTION} aria-haspopup="dialog" onClick={() => setEditorOpen(true)}>
                        <PenLine size={13} aria-hidden="true" />
                        {readOnly ? 'View' : 'Edit'}
                    </button>
                )}
                {reference && (
                    <button type="button" className={IMAGE_ACTION}
                        onClick={() => useChatStore.getState().addComposerImageReference(reference)}>
                        <ImageIcon size={13} aria-hidden="true" />
                        Use as reference
                    </button>
                )}
            </div>
            {readOnly && !item.live && <p className="px-1 text-xs text-text-3">{readOnly}</p>}
            {editorOpen && (
                <ImageEditor title={item.title} imageSrc={imageSrc} downloadHref={downloadHref} revisions={revisions}
                    capability={capability} onClose={() => setEditorOpen(false)} />
            )}
        </section>
    );
}

/** An item from Documents, shown with the question it was added to. */
export function AttachedBlockCard(props: AttachedCardProps) {
    return props.item.block_kind === 'image' ? <AttachedImageCard {...props} /> : <AttachedFigureCard {...props} />;
}

function AttachedFigureCard({ item, conversationId, shared, onChanged }: AttachedCardProps) {
    const access = useMemo<SavedBlockAccess | null>(
        () => (item.live ? { documentId: item.document_id, conversationId, shared } : null),
        [item.live, item.document_id, conversationId, shared],
    );
    const { revisions } = useSavedBlockItem(access, { refreshKey: item.version, shown: item, onChanged });
    const Icon = item.block_kind === 'mermaid' ? Workflow : BarChart3;
    const Figure = item.block_kind === 'mermaid' ? DiagramFigure : ChartFigure;
    const readOnly = savedBlockReadOnlyReason(revisions.saved, revisions.noun);
    return (
        <section aria-label={`${item.title} from Documents`} className="my-2">
            <p className="flex items-center gap-1.5 px-1 text-xs text-text-3">
                <Icon size={13} aria-hidden="true" />
                <span className="font-medium text-text-2">{item.title}</span> from Documents
            </p>
            <Figure source={revisions.source} revisions={revisions} standalone />
            {readOnly && !item.live && <p className="px-1 text-xs text-text-3">{readOnly}</p>}
        </section>
    );
}
