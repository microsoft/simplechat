// SavedBlockNotice.tsx
// What an editor says about a saved chart, diagram or image: which version it is, whether the reader may
// change it, and what to do when someone else changed it first.
//
// A conflict never discards what the reader wrote. Their draft stays in the editor while they look
// at the other version, and nothing is stored until they choose.

import { GlassButton } from '../ui/primitives';
import type { BlockRevisionState } from '../../lib/blockRevisions';
import {
    describePlace, savedBlockReadOnlyReason, type SavedBlockInfo, type SavedItemConflict,
} from '../../lib/savedBlocks';

export type SavedBlockEditing = Pick<
    BlockRevisionState, 'saved' | 'conflict' | 'saveOver' | 'useTheirs' | 'loadHistory' | 'noun'
>;

/** What the notice needs, which an image has too, except a draft it could save over the other version. */
export interface SavedItemEditing {
    saved: SavedBlockInfo | null;
    conflict: SavedItemConflict | null;
    useTheirs: () => void;
    noun: string;
    saveOver?: (draft: string) => Promise<boolean>;
}

const LINE = 'shrink-0 border-b border-edge bg-surface-sunken px-5 py-2 text-xs text-text-3';

export function SavedBlockNotice({ editing, draft, hasDraft, busy, reviewing, onReview }: {
    editing: SavedItemEditing;
    draft: string;
    /** Whether the reader has changes that aren't stored. */
    hasDraft: boolean;
    busy: boolean;
    /** Whether the preview shows the other person's version. */
    reviewing: boolean;
    onReview: (reviewing: boolean) => void;
}) {
    const { saved, conflict, noun } = editing;
    if (!saved && !conflict) {
        return null;
    }
    const readOnly = savedBlockReadOnlyReason(saved, noun);
    return (
        <>
            {saved?.live && (
                <p className={LINE}>
                    Saved to workspace · version {saved.version}
                    {readOnly ? null : '. A change here shows in every conversation that uses it.'}
                </p>
            )}
            {readOnly && <p className={LINE}>{readOnly}</p>}
            {conflict && (
                <div role="alert" className="flex shrink-0 flex-wrap items-center gap-2 border-b border-edge bg-warn-soft px-5 py-2">
                    <p className="min-w-0 flex-1 text-xs text-text-1">
                        {conflict.changedBy} changed this {noun} while you were editing
                        {conflict.changedIn ? `, ${describePlace(conflict.changedIn)}` : ''}.
                        {hasDraft ? ' Your changes are still here and have not been saved.' : ''}
                    </p>
                    <GlassButton size="sm" variant="subtle" aria-pressed={reviewing} onClick={() => onReview(!reviewing)}>
                        {reviewing && hasDraft ? 'Back to mine' : 'Review their version'}
                    </GlassButton>
                    <GlassButton size="sm" variant="subtle" disabled={busy}
                        onClick={() => { onReview(false); editing.useTheirs(); }}>
                        {hasDraft ? 'Discard mine and use theirs' : 'Use their version'}
                    </GlassButton>
                    {hasDraft && editing.saveOver && (
                        <GlassButton size="sm" variant="primary" disabled={busy}
                            onClick={() => { onReview(false); void editing.saveOver?.(draft); }}>
                            Save mine as the newest version
                        </GlassButton>
                    )}
                </div>
            )}
        </>
    );
}
