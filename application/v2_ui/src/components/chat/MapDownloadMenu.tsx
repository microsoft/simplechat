// MapDownloadMenu.tsx
// Downloads a shared map's places, routes and areas as GeoJSON or KML, at the version and with
// the phases that are on screen. The file comes from SimpleChat, which checks access again.

import { useCallback, useId, useRef, useState } from 'react';
import { Download } from 'lucide-react';
import { apiUrl, CREDENTIALS_MODE } from '../../lib/apiClient';
import { saveMapFile, sharedMapExportFileName, type MapExportFormat } from '../../lib/mapDownload';
import { ActionPopover } from '../ui/ActionPopover';

const FORMATS: { format: MapExportFormat; label: string; hint: string }[] = [
    { format: 'geojson', label: 'GeoJSON', hint: 'For GIS tools and other apps' },
    { format: 'kml', label: 'KML', hint: 'For Google Earth' },
];

export function MapDownloadMenu({ exportPath, disabled = false, disabledReason, onError }: {
    exportPath: (format: MapExportFormat) => string;
    disabled?: boolean;
    disabledReason?: string;
    onError: (message: string | null) => void;
}) {
    const id = useId();
    const triggerRef = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(false);
    const [busy, setBusy] = useState(false);
    const close = useCallback((returnFocus: boolean) => {
        setOpen(false);
        if (returnFocus) triggerRef.current?.focus();
    }, []);

    const download = async (format: MapExportFormat) => {
        close(true);
        setBusy(true);
        onError(null);
        try {
            const response = await fetch(apiUrl(exportPath(format)), { credentials: CREDENTIALS_MODE });
            if (!response.ok) {
                const body: unknown = await response.json().catch(() => null);
                const said = body && typeof body === 'object' && 'error' in body ? body.error : null;
                throw new Error(typeof said === 'string' && said ? said : 'The map could not be downloaded.');
            }
            saveMapFile(
                await response.blob(), sharedMapExportFileName(response.headers.get('Content-Disposition'), format),
            );
        } catch (error) {
            onError(error instanceof Error && error.name !== 'TypeError' ? error.message : 'The map could not be downloaded.');
        } finally {
            setBusy(false);
        }
    };

    return (
        <>
            <button
                ref={triggerRef}
                type="button"
                onClick={() => setOpen((current) => !current)}
                disabled={disabled || busy}
                aria-label="Download the map"
                aria-haspopup="true"
                aria-expanded={open}
                aria-controls={open ? id : undefined}
                title={disabled && disabledReason ? disabledReason : 'Download'}
                className="rounded-lg p-1.5 text-text-3 hover:bg-surface-2 hover:text-text-1 disabled:opacity-50"
            >
                <Download size={16} />
            </button>
            {open && (
                <ActionPopover id={id} label="Download the map" anchorRef={triggerRef} onClose={close}>
                    {FORMATS.map(({ format, label, hint }) => (
                        <button
                            key={format}
                            type="button"
                            onClick={() => void download(format)}
                            className="block w-full rounded-lg px-3 py-2 text-left hover:bg-surface-2"
                        >
                            <span className="block text-sm font-medium text-text-1">{label}</span>
                            <span className="block text-xs text-text-3">{hint}</span>
                        </button>
                    ))}
                    <p className="border-t border-edge px-3 py-2 text-xs text-text-3">
                        The version and phases on screen. Imagery and photos are not included.
                    </p>
                </ActionPopover>
            )}
        </>
    );
}
