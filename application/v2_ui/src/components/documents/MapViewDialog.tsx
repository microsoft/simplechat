// MapViewDialog.tsx
// The live map behind a document, opened from Documents or from a citation.
//
// It is the same view the chat docks beside a conversation (SharedMapView), reached through the
// document instead. Someone the map is shared with sees it live but can't change it.

import { useState } from 'react';
import type { MapAccessRef } from '../../lib/sharedMaps';
import { SharedMapView } from '../chat/SharedMapPanel';
import { Modal } from '../ui/Modal';

export function MapViewDialog({ mapId, access, title, onClose }: {
    mapId: string;
    access: MapAccessRef;
    title: string;
    onClose: () => void;
}) {
    const [asOfVersion, setAsOfVersion] = useState<number | null>(null);
    return (
        <Modal title={title} onClose={onClose} size="full" bodyClassName="min-h-0 flex-1 overflow-hidden p-0">
            <SharedMapView key={mapId} mapId={mapId} access={access} layout="dialog"
                asOfVersion={asOfVersion} onShowVersion={setAsOfVersion} />
        </Modal>
    );
}
