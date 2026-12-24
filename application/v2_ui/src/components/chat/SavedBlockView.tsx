// SavedBlockView.tsx
// A saved chart or diagram shown by itself: opened from Documents or a citation, or as a card in a
// conversation that uses it.
//
// It is drawn and edited by the components a reply uses. Only where a change goes is different.

import { useMemo } from 'react';
import { BarChart3, Workflow } from 'lucide-react';
import { savedBlockReadOnlyReason, type AttachedBlock, type SavedBlockAccess } from '../../lib/savedBlocks';
import { useSavedBlockItem } from '../../lib/useSavedBlockItem';
import { ChartBlockEditor, ChartFigure } from './InlineChart';
import { DiagramBlockEditor, DiagramFigure } from './MermaidDiagram';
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

/** An item from Documents, shown with the question it was added to. */
export function AttachedBlockCard({ item, conversationId, shared, onChanged }: {
    item: AttachedBlock;
    conversationId: string;
    shared: boolean;
    onChanged: () => void;
}) {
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
