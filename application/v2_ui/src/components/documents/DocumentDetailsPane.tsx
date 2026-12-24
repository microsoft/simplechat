// DocumentDetailsPane.tsx
// The right-hand pane: what is selected, and what can be done with it.
//
// Three states, matching a file manager's details pane. Nothing selected, one document, or
// several. The multi-selection state is the one that earns the pane: it is where a bulk
// operation can state what it is about to touch -- how many documents, how large, which tags
// they already share -- instead of a toolbar button acting on an invisible set.
//
// Metadata is presented, not previewed. There is no general document-preview endpoint, so
// promising a preview here would mean promising something the server cannot supply.

import {
    Check,
    Copy,
    Download,
    FileStack,
    Map as MapIcon,
    MessageSquare,
    PanelRightClose,
    Pencil,
    RefreshCw,
    Share2,
    Sparkles,
    Tag as TagIcon,
    Trash2,
} from 'lucide-react';
import { useEffect, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { clsx } from 'clsx';
import type { DocumentOriginSummary, DocumentUsageEntry, WorkspaceDocument } from '../../lib/types';
import { isScreeningAvailable } from '../../lib/contentScreening';
import {
    documentSelectionReason, groupDocumentOrigin, type DocumentReadAdapter,
} from '../../lib/documentReadAdapter';
import {
    isDocumentOriginKind, originFallbackLabel, originSummaryText, uploadOriginText, usageEntryDetail,
} from '../../lib/documentProvenance';
import type { DocumentOperation } from '../../lib/documentOperations';
import { buildWorkspaceImagePreviewUrl } from '../../lib/imageReferences';
import { artifactKind, canDuplicateArtifact, canViewArtifact, isArtifactDocument, isLockedTag } from '../../lib/mapArtifacts';
import { rasterMapState } from '../../lib/rasterMaps';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { ScreeningStatusBadge } from '../screening/ScreeningStatusBadge';
import {
    commonTags,
    documentDate,
    documentDisplayName,
    documentId,
    extractionMode as documentExtractionMode,
    extractionModeLabel,
    formatAbsoluteDate,
    formatFileSize,
    normalizeStringList,
    normalizeTags,
    summarizeExtraction,
    totalFileSize,
    type ExtractionMode,
} from '../../lib/documentExplorer';
import { GlassButton } from '../ui/primitives';
import { errorMessage } from '../workspace/useSectionResource';
import { CoordinateSystemSection } from './CoordinateSystemSection';
import {
    ClassificationBadge,
    DocumentIcon,
    DocumentStatusBadge,
    TagChip,
} from './documentPresentation';

function Field({ label, children }: { label: string; children: ReactNode }) {
    return (
        <div className="grid grid-cols-[7rem_1fr] gap-2 py-1 text-xs">
            <dt className="text-text-3">{label}</dt>
            <dd className="min-w-0 break-words text-text-2">{children}</dd>
        </div>
    );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
    return (
        <section className="border-t border-edge px-3 py-2.5">
            <h4 className="mb-1 text-[11px] font-semibold tracking-wide text-text-3 uppercase">
                {title}
            </h4>
            {children}
        </section>
    );
}

const SAVED_BLOCK_KIND = 'A change made in any conversation that uses it shows here and in the others.';
const ARTIFACT_WORDS = {
    map: { name: 'Map', kind: 'Live map. It changes as the assistant adds to it.' },
    chart: { name: 'Chart', kind: `Live chart. ${SAVED_BLOCK_KIND}` },
    diagram: { name: 'Diagram', kind: `Live diagram. ${SAVED_BLOCK_KIND}` },
    image: { name: 'Image', kind: `Live image. ${SAVED_BLOCK_KIND}` },
} as const;

/** A GeoTIFF's size, resolution, bands and extent, as its header states them. */
function RasterFields({ document }: { document: WorkspaceDocument }) {
    const pixel = document.raster_pixel_size;
    const named = (document.raster_bands ?? []).filter((band) => band.description);
    return (
        <>
            <Field label="Pixels">{document.raster_width} × {document.raster_height}</Field>
            {pixel?.length === 2 ? (
                <Field label="Pixel size">
                    {Number(pixel[0].toPrecision(6))} × {Number(pixel[1].toPrecision(6))}
                    {document.raster_pixel_unit ? ` ${document.raster_pixel_unit}` : ''}
                </Field>
            ) : null}
            <Field label="Bands">
                {document.raster_band_count} ({document.raster_dtype})
                {named.length > 0 ? `: ${named.map((band) => band.description).join(', ')}` : ''}
            </Field>
            {document.raster_render_low?.length === 1 && document.raster_render_high?.length === 1 ? (
                <Field label="Most values">
                    {Number(document.raster_render_low[0].toPrecision(6))} to {Number(document.raster_render_high[0].toPrecision(6))}
                </Field>
            ) : null}
            {document.raster_acquired_at ? <Field label="Acquired">{document.raster_acquired_at.replace('T', ' ')}</Field> : null}
            <Field label="Extent">
                {document.geo_bbox?.length === 4
                    ? `West ${document.geo_bbox[0]}, south ${document.geo_bbox[1]}, east ${document.geo_bbox[2]}, north ${document.geo_bbox[3]}`
                    : 'Position not known'}
            </Field>
        </>
    );
}

/** Where an uploaded raster stands for maps, or null while maps don't draw imagery. */
function useRasterMapState(document: WorkspaceDocument | null) {
    const drawn = useBootstrapStore((state) => Boolean(state.data?.features?.enable_map_raster_layers));
    return drawn && document ? rasterMapState(document) : null;
}

/** What a map file held and which coordinate system it came in. */
function MapDataSection({ document, scope }: { document: WorkspaceDocument; scope: DocumentReadAdapter['scope'] }) {
    const onMaps = useRasterMapState(document);
    const layers = document.geo_layers ?? [];
    const unlisted = (document.geo_layer_count ?? layers.length) - layers.length;
    const accuracy = document.geo_transformation_accuracy_m;
    return (
        <Section title="Map data">
            {document.raster_has_preview ? (
                <img
                    className="mb-2 max-h-64 w-full rounded-lg border border-edge bg-surface-2 object-contain"
                    src={buildWorkspaceImagePreviewUrl(documentId(document), scope.kind, scope.kind === 'personal' ? null : scope.id)}
                    alt={`Preview of ${document.file_name ?? 'the raster'}`}
                    loading="lazy"
                />
            ) : null}
            <dl>
                <Field label="Format">{document.geo_source_format}</Field>
                {document.raster_width ? (
                    <RasterFields document={document} />
                ) : (
                    <Field label="Features">{document.geo_feature_count ?? '—'}</Field>
                )}
                {document.geo_geometry_types?.length ? (
                    <Field label="Shapes">{document.geo_geometry_types.join(', ')}</Field>
                ) : null}
                <Field label="Source system">{document.geo_source_crs || '—'}</Field>
                {document.geo_reprojected ? (
                    <Field label="Converted">
                        To WGS 84 with {document.geo_transformation}
                        {typeof accuracy === 'number'
                            ? ` (stated accuracy ${accuracy} m)`
                            : ' (accuracy not stated)'}
                    </Field>
                ) : null}
                {layers.length > 0 ? (
                    <Field label="Layers">
                        <ul>
                            {layers.map((layer) => (
                                <li key={layer.name}>{layer.name} ({layer.feature_count})</li>
                            ))}
                            {unlisted > 0 ? <li>and {unlisted} more</li> : null}
                        </ul>
                    </Field>
                ) : null}
                {onMaps ? <Field label="On maps">{onMaps.text}</Field> : null}
            </dl>
        </Section>
    );
}

export interface DocumentActionAvailability {
    upload: boolean;
    tagDocuments: boolean;
    manageTags: boolean;
    editMetadata: boolean;
    deleteDocuments: boolean;
    reprocess: boolean;
    allows: (operation: DocumentOperation, documents?: readonly WorkspaceDocument[]) => boolean;
    chat: boolean;
    downloads: boolean;
    extractMetadata: boolean;
    sharing: boolean;
    classification: boolean;
    /**
     * Whether Enhanced extraction is switched on for the deployment.
     *
     * The reprocess route rejects a request for `layout` outright when it is not, so the
     * option is disabled with a reason rather than offered and refused.
     */
    enhancedExtraction: boolean;
    canReview?: (document: WorkspaceDocument) => boolean;
}

export interface DocumentPaneActions {
    onChat: (documents: WorkspaceDocument[]) => void;
    onDownload: (documents: WorkspaceDocument[]) => void;
    onEditMetadata: (document: WorkspaceDocument) => void;
    onExtractMetadata: (documents: WorkspaceDocument[]) => void;
    onReextract: (documents: WorkspaceDocument[], mode: 'read' | 'layout') => void;
    onShare: (document: WorkspaceDocument) => void;
    onManageTags: (documents: WorkspaceDocument[]) => void;
    onDelete: (documents: WorkspaceDocument[]) => void;
    onSelectTag: (tag: string) => void;
    onRemoveTag: (documents: WorkspaceDocument[], tag: string) => void;
    onReview?: (document: WorkspaceDocument) => void;
    onViewArtifact: (document: WorkspaceDocument) => void;
    /** Open a new chat with an uploaded raster attached and a request to show it on a map. */
    onShowOnMap: (document: WorkspaceDocument) => void;
    onDuplicate: (document: WorkspaceDocument) => void;
    onCoordinateSystemChosen: () => void;
}

function ActionButtons({
    documents,
    availability,
    actions,
    selectionReason,
    scope,
    disabled,
}: {
    documents: WorkspaceDocument[];
    availability: DocumentActionAvailability;
    actions: DocumentPaneActions;
    scope: DocumentReadAdapter['scope'];
    disabled: boolean;
    selectionReason: (document: WorkspaceDocument) => string | null;
}) {
    const single = documents.length === 1 ? documents[0] : null;
    // A map, chart, diagram or generated image has no file, so the controls that need one aren't shown for it at all.
    const onlyArtifacts = documents.every(isArtifactDocument);
    const viewable = single && canViewArtifact(single);
    const showable = useRasterMapState(single)?.showable;
    const review = single && actions.onReview && availability.canReview?.(single) ? (
        <GlassButton variant="subtle" size="sm" onClick={() => actions.onReview?.(single)}>
            <Share2 size={14} />Sharing and review
        </GlassButton>
    ) : null;
    if (documents.some((document) => !isScreeningAvailable(document))) {
        // A held source is never chatted with, downloaded, tagged, edited, analyzed or shared from
        // here. Only the cleanup its workspace authorizes for it remains: a group or public workspace
        // may advertise deletion, and sharing inspection where collaboration allows it.
        const removable = availability.deleteDocuments && availability.allows('delete', documents);
        return (
            <>
                <p className="px-3 py-2.5 text-xs text-text-3">
                    Held sources cannot be selected for chat, analyzed, shared, or downloaded here.
                    An authorized reviewer must resolve the hold in Content review.
                </p>
                {review || removable ? (
                    <div className="flex flex-wrap gap-1.5 px-3 pb-2.5">
                        {review}
                        {removable ? (
                            <GlassButton variant="danger" size="sm" onClick={() => actions.onDelete(documents)}>
                                <Trash2 size={14} />
                                Delete
                            </GlassButton>
                        ) : null}
                    </div>
                ) : null}
            </>
        );
    }
    const blockedReason = documents.map(selectionReason).find(Boolean);
    return (
        <>
        {blockedReason ? <p className="px-3 py-2.5 text-xs text-text-3">{blockedReason}</p> : null}
        <div className="flex flex-wrap gap-1.5 px-3 py-2.5">
            {review}
            {viewable ? (
                <GlassButton variant="primary" size="sm" disabled={disabled} onClick={() => actions.onViewArtifact(single)}>
                    <DocumentIcon document={single} size={14} className="!text-current" />
                    View
                </GlassButton>
            ) : null}
            <GlassButton variant={viewable ? 'subtle' : 'primary'} size="sm" disabled={!availability.chat || Boolean(blockedReason)} onClick={() => actions.onChat(documents)}>
                <MessageSquare size={14} />
                Chat
            </GlassButton>
            {single && showable ? (
                <GlassButton variant="subtle" size="sm" disabled={!availability.chat || Boolean(blockedReason)} onClick={() => actions.onShowOnMap(single)}>
                    <MapIcon size={14} />
                    Show on map
                </GlassButton>
            ) : null}

            {availability.downloads && !onlyArtifacts ? (
                <GlassButton variant="subtle" size="sm" disabled={!availability.allows('download', documents)} onClick={() => actions.onDownload(documents)}>
                    <Download size={14} />
                    Download
                </GlassButton>
            ) : null}

            {availability.tagDocuments ? <GlassButton variant="subtle" size="sm" disabled={!availability.allows('tag_documents', documents)} onClick={() => actions.onManageTags(documents)}>
                <TagIcon size={14} />
                Tag
            </GlassButton> : null}

            {single && availability.editMetadata ? (
                <GlassButton
                    variant="subtle"
                    size="sm"
                    disabled={!availability.allows('edit_metadata', documents)}
                    onClick={() => actions.onEditMetadata(single)}
                >
                    <Pencil size={14} />
                    Edit
                </GlassButton>
            ) : null}

            {availability.extractMetadata && !onlyArtifacts ? (
                <GlassButton
                    variant="subtle"
                    size="sm"
                    onClick={() => actions.onExtractMetadata(documents)}
                    disabled={!availability.allows('extract_metadata', documents)}
                    title="Ask the model to re-read the file and fill in title, authors, keywords and abstract"
                >
                    <Sparkles size={14} />
                    Extract
                </GlassButton>
            ) : null}

            {single && canDuplicateArtifact(scope, single) ? (
                <GlassButton variant="subtle" size="sm" disabled={disabled} onClick={() => actions.onDuplicate(single)}
                    title="Copy this into your own documents, or this group's, to change it">
                    <Copy size={14} />
                    Duplicate
                </GlassButton>
            ) : null}

            {single && availability.sharing ? (
                <GlassButton variant="subtle" size="sm" onClick={() => actions.onShare(single)}>
                    <Share2 size={14} />
                    Share
                </GlassButton>
            ) : null}

            {availability.deleteDocuments ? <GlassButton variant="danger" size="sm" disabled={!availability.allows('delete', documents)} onClick={() => actions.onDelete(documents)}>
                <Trash2 size={14} />
                Delete
            </GlassButton> : null}
        </div>
        </>
    );
}

/**
 * The re-extraction control.
 *
 * Previously two equal buttons labelled Standard and Enhanced, with nothing saying which one
 * the document was already on -- so changing it meant guessing and then checking. The current
 * mode is now stated, the button for it is inert and marked as current, and the other one is
 * the actionable choice. Documents that are neither PDFs nor images do not go through
 * Document Intelligence at all, so the control is not offered for them.
 */
function ReextractSection({
    documents,
    enhancedEnabled,
    onReextract,
    disabled = false,
    requireAll = false,
}: {
    documents: WorkspaceDocument[];
    enhancedEnabled: boolean;
    onReextract: (documents: WorkspaceDocument[], mode: ExtractionMode) => void;
    disabled?: boolean;
    requireAll?: boolean;
}) {
    const { supported, unsupported, current } = summarizeExtraction(documents.filter(isScreeningAvailable));

    if (supported.length === 0) {
        return null;
    }

    const currentLabel =
        current === 'mixed'
            ? 'Mixed'
            : current
              ? extractionModeLabel(current)
              : 'Not recorded';

    const options: { mode: ExtractionMode; label: string; hint: string }[] = [
        {
            mode: 'read',
            label: 'Standard',
            hint: 'Faster and cheaper. Best for plain text PDFs and images.',
        },
        {
            mode: 'layout',
            label: 'Enhanced',
            hint: 'Preserves tables, page structure and checkboxes. Slower and costlier.',
        },
    ];

    return (
        <Section title="Extraction">
            <p className="mb-2 text-xs text-text-2">
                Currently:{' '}
                <span className="font-medium text-text-1">{currentLabel}</span>
                {supported.length > 1 ? (
                    <span className="text-text-3">
                        {' '}
                        across {supported.length} documents
                    </span>
                ) : null}
            </p>

            <div className="flex flex-wrap gap-1.5">
                {options.map((option) => {
                    const isCurrent = current === option.mode;
                    const blocked = option.mode === 'layout' && !enhancedEnabled;

                    if (isCurrent) {
                        return (
                            <span
                                key={option.mode}
                                className="inline-flex items-center gap-1 rounded-xl border border-edge bg-surface-2 px-3 py-1.5 text-sm text-text-3"
                                title={`These documents were already extracted with ${option.label}.`}
                            >
                                <Check size={13} />
                                {option.label}
                                <span className="text-[11px]">(current)</span>
                            </span>
                        );
                    }

                    return (
                        <GlassButton
                            key={option.mode}
                            variant="subtle"
                            size="sm"
                            disabled={blocked || disabled}
                            onClick={() => onReextract(requireAll ? documents : supported, option.mode)}
                            title={
                                disabled ? 'Every selected document must permit reprocessing.' : blocked
                                    ? 'Enhanced extraction is switched off for this deployment.'
                                    : `${option.hint} Re-reads ${supported.length === 1 ? 'this document' : `these ${supported.length} documents`}.`
                            }
                        >
                            <RefreshCw size={13} />
                            {current ? `Switch to ${option.label}` : `Extract as ${option.label}`}
                        </GlassButton>
                    );
                })}
            </div>

            {unsupported.length > 0 && requireAll ? <p className="mt-1.5 text-xs text-text-3">
                Choose only documents that support reprocessing; this selection will not be silently reduced.
            </p> : unsupported.length > 0 ? (
                <p className="mt-1.5 text-[11px] text-text-3">
                    {unsupported.length} of the selected{' '}
                    {unsupported.length === 1 ? 'document is' : 'documents are'} not a PDF or
                    image, so the extraction mode does not apply and{' '}
                    {unsupported.length === 1 ? 'it will' : 'they will'} be left alone.
                </p>
            ) : null}
        </Section>
    );
}

function DocumentVersions({
    document, reader, enabled,
}: {
    document: WorkspaceDocument;
    reader: DocumentReadAdapter;
    enabled: boolean;
}) {
    const [open, setOpen] = useState(false);
    const [versions, setVersions] = useState<WorkspaceDocument[] | null>(null);
    const [error, setError] = useState('');
    const [retry, setRetry] = useState(0);
    const id = documentId(document);

    useEffect(() => {
        if (!open || !enabled) return;
        const controller = new AbortController();
        setVersions(null);
        setError('');
        void reader.versions(id, controller.signal).then((response) => {
            if (!controller.signal.aborted) setVersions(response.versions ?? []);
        }).catch((cause: unknown) => {
            if (!controller.signal.aborted) setError(errorMessage(cause, 'Could not load version history.'));
        });
        return () => controller.abort();
    }, [id, reader, open, enabled, retry]);

    return (
        <Section title="Versions">
            <GlassButton size="sm" variant="subtle" disabled={!enabled} aria-expanded={open}
                onClick={() => setOpen((value) => !value)}>
                <FileStack size={14} />{open ? 'Hide version history' : 'Version history'}
            </GlassButton>
            {open ? (
                error ? <div role="alert" className="mt-2 space-y-2 text-xs text-danger">
                    <p>{error}</p>
                    <GlassButton size="sm" disabled={!enabled} onClick={() => setRetry((value) => value + 1)}>Retry version history</GlassButton>
                </div> : versions === null ? <p role="status" className="mt-2 text-xs text-text-3">Loading version history...</p>
                    : versions.length === 0 ? <p className="mt-2 text-xs text-text-3">No accessible versions were returned.</p>
                        : <ul className="mt-2 divide-y divide-edge">
                            {versions.map((version) => (
                                <li key={documentId(version)} className="space-y-1 py-2 text-xs">
                                    <p className="break-words font-medium text-text-1">
                                        Version {version.version ?? 'not recorded'}{version.is_current_version ? ' (current)' : ''}
                                    </p>
                                    <p className="break-words text-text-2">{documentDisplayName(version).primary}</p>
                                    <p className="text-text-3">{formatAbsoluteDate(documentDate(version))}</p>
                                    {reader.scope.kind === 'group' ? <p className="text-text-3">{groupDocumentOrigin(version, reader.scope.id)}</p> : null}
                                    <DocumentStatusBadge document={version} />
                                </li>
                            ))}
                        </ul>
            ) : null}
        </Section>
    );
}

/** One named part of the Provenance section. */
function ProvenancePart({ title, children }: { title: string; children: ReactNode }) {
    return (
        <div role="group" aria-label={title} className="py-1">
            <h5 className="mb-0.5 text-xs font-medium text-text-1">{title}</h5>
            {children}
        </div>
    );
}

/**
 * Where the document came from: a workflow run, a chat, or an upload.
 *
 * The list only says which kind. The name, the run time and the link come from a detail read
 * the server resolves for this reader, so a member who cannot open the creator's workflow or
 * chat sees only "Created by a workflow" or "Created in a chat".
 */
function DocumentOrigin({
    document, reader, enabled,
}: {
    document: WorkspaceDocument;
    reader: DocumentReadAdapter;
    enabled: boolean;
}) {
    const kind = isDocumentOriginKind(document.origin_kind) ? document.origin_kind : null;
    const id = documentId(document);
    const [summary, setSummary] = useState<DocumentOriginSummary | null>(null);
    const [loading, setLoading] = useState(false);
    const [failed, setFailed] = useState(false);
    const [retry, setRetry] = useState(0);

    useEffect(() => {
        setSummary(null);
        setFailed(false);
        setLoading(false);
        if (!kind || !id || !enabled) return;
        const controller = new AbortController();
        setLoading(true);
        void reader.originSummary(id, controller.signal).then((result) => {
            if (!controller.signal.aborted) setSummary(result?.kind === kind ? result : null);
        }).catch(() => {
            if (!controller.signal.aborted) setFailed(true);
        }).finally(() => {
            if (!controller.signal.aborted) setLoading(false);
        });
        return () => controller.abort();
    }, [id, kind, reader, enabled, retry]);

    if (!kind) {
        return (
            <ProvenancePart title="Origin">
                <p className="text-xs text-text-2">{uploadOriginText(document, documentDate(document))}</p>
            </ProvenancePart>
        );
    }
    const text = summary ? originSummaryText(summary) : originFallbackLabel(kind);
    return (
        <ProvenancePart title="Origin">
            {loading ? <p role="status" className="text-xs text-text-3">Checking where this document came from...</p>
                : summary?.href ? (
                    // xss-check: ignore reviewed: every reader passes origin_summary through readDocumentOriginSummary and its strict same-origin route allowlist.
                    <Link to={summary.href} className="text-xs font-medium break-words text-accent underline underline-offset-2">
                        {text}
                    </Link>
                ) : <p className="text-xs break-words text-text-2">{text}</p>}
            {failed ? <div role="alert" className="mt-2 space-y-2 text-xs text-danger">
                <p>Could not load where this document came from.</p>
                <GlassButton size="sm" disabled={!enabled} onClick={() => setRetry((value) => value + 1)}>Retry origin</GlassButton>
            </div> : null}
        </ProvenancePart>
    );
}

/**
 * The conversations that used the document, of those this reader can open.
 *
 * The server leaves the others out without saying so. The text here must not either: no count,
 * and an empty list says only what this reader can open.
 */
function DocumentUsage({
    document, reader, enabled,
}: {
    document: WorkspaceDocument;
    reader: DocumentReadAdapter;
    enabled: boolean;
}) {
    const id = documentId(document);
    const [entries, setEntries] = useState<DocumentUsageEntry[] | null>(null);
    const [failed, setFailed] = useState(false);
    const [retry, setRetry] = useState(0);

    useEffect(() => {
        setEntries(null);
        setFailed(false);
        if (!id || !enabled) return;
        const controller = new AbortController();
        void reader.usage(id, controller.signal).then((result) => {
            if (!controller.signal.aborted) setEntries(result);
        }).catch(() => {
            if (!controller.signal.aborted) setFailed(true);
        });
        return () => controller.abort();
    }, [id, reader, enabled, retry]);

    return (
        <ProvenancePart title="Used in">
            {failed ? <div role="alert" className="space-y-2 text-xs text-danger">
                <p>Could not load the conversations that use this document.</p>
                <GlassButton size="sm" disabled={!enabled} onClick={() => setRetry((value) => value + 1)}>Retry used in</GlassButton>
            </div> : entries === null ? (
                <p role="status" className="text-xs text-text-3">Checking which conversations use this document...</p>
            ) : entries.length === 0 ? (
                <p className="text-xs text-text-3">Not used in any conversation you can open.</p>
            ) : (
                <ul className="space-y-1.5">
                    {entries.map((entry) => (
                        <li key={entry.href} className="text-xs">
                            {/* xss-check: ignore reviewed: every reader passes usage through readDocumentUsage, which keeps only same-origin chat links. */}
                            <Link to={entry.href} className="font-medium break-words text-accent underline underline-offset-2">
                                {entry.title}
                            </Link>
                            <p className="text-text-3">{usageEntryDetail(entry)}</p>
                        </li>
                    ))}
                </ul>
            )}
        </ProvenancePart>
    );
}

/** What a duplicated map was copied from, by name when this reader can open it. */
function DocumentDerivedFrom({ sourceId, reader, enabled }: { sourceId: string; reader: DocumentReadAdapter; enabled: boolean }) {
    const [title, setTitle] = useState('');
    useEffect(() => {
        setTitle('');
        if (!enabled) return;
        const controller = new AbortController();
        void reader.detail(sourceId, controller.signal).then((source) => {
            if (!controller.signal.aborted) setTitle(documentDisplayName(source).primary);
        }).catch(() => {
            // Deleted, or not shared with this reader: the copy still says it is one.
        });
        return () => controller.abort();
    }, [sourceId, reader, enabled]);
    return (
        <ProvenancePart title="Duplicated from">
            <p className="text-xs break-words text-text-2">{title || 'Another map'}</p>
        </ProvenancePart>
    );
}

export function DocumentDetailsPane({
    documents,
    availability,
    actions,
    tagColors,
    classificationColors,
    onClose,
    reader,
    selectionReason,
    onRefresh,
    loading,
    error,
    interactionDisabled,
    compact = false,
}: {
    /** The current selection, resolved to documents. */
    documents: WorkspaceDocument[];
    availability: DocumentActionAvailability;
    actions: DocumentPaneActions;
    tagColors: Record<string, string | undefined>;
    classificationColors: Record<string, string | undefined>;
    onClose: () => void;
    reader: DocumentReadAdapter;
    selectionReason: (document: WorkspaceDocument) => string | null;
    onRefresh: () => void;
    loading: boolean;
    error: string | null;
    interactionDisabled: boolean;
    compact?: boolean;
}) {
    const paneClassName = clsx('flex h-full shrink-0 flex-col overflow-hidden rounded-xl border border-edge bg-surface-1', compact ? 'w-full' : 'w-80');
    const header = (
        <div className="flex items-center justify-between gap-2 px-3 py-2">
            <h3 className="truncate text-xs font-semibold tracking-wide text-text-3 uppercase">
                Details
            </h3>
            {documents.length === 1 ? <button type="button" onClick={onRefresh}
                disabled={loading || interactionDisabled} aria-label="Refresh document details"
                className="ml-auto rounded-lg p-1 text-text-3 hover:bg-surface-2 hover:text-text-1 disabled:opacity-50">
                <RefreshCw size={15} className={loading ? 'animate-spin' : undefined} />
            </button> : null}
            <button
                type="button"
                onClick={onClose}
                aria-label="Hide details pane"
                className="rounded-lg p-1 text-text-3 transition-colors hover:bg-surface-2 hover:text-text-1"
            >
                <PanelRightClose size={15} />
            </button>
        </div>
    );

    if (error) return (
        <aside className={paneClassName}>
            {header}
            <div role="alert" className="space-y-2 px-3 py-2 text-xs text-danger">
                <p>{error}</p>
                <GlassButton size="sm" disabled={interactionDisabled || loading} onClick={onRefresh}>Retry document details</GlassButton>
            </div>
        </aside>
    );

    if (documents.length === 0) {
        return (
            <aside className={paneClassName}>
                {header}
                <p className="px-3 py-6 text-center text-xs text-text-3">
                    Select a document to see its details.
                </p>
            </aside>
        );
    }

    if (documents.length > 1) {
        const shared = commonTags(documents);
        return (
            <aside className={paneClassName}>
                {header}
                <div className="min-h-0 flex-1 overflow-y-auto">
                    <div className="flex items-center gap-2.5 px-3 pb-3">
                        <FileStack size={22} className="shrink-0 text-text-3" />
                        <div className="min-w-0">
                            <p className="text-sm font-medium text-text-1">
                                {documents.length} documents selected
                            </p>
                            <p className="text-xs text-text-3">
                                {formatFileSize(totalFileSize(documents))} total
                            </p>
                        </div>
                    </div>

                    <Section title="Tags on all selected">
                        {shared.length > 0 ? (
                            <div className="flex flex-wrap gap-1">
                                {shared.map((tag) => (
                                    <TagChip
                                        key={tag}
                                        name={tag}
                                        color={tagColors[tag]}
                                        locked={isLockedTag(documents, tag)}
                                        onRemove={availability.allows('tag_documents', documents) ? () => actions.onRemoveTag(documents, tag) : undefined}
                                    />
                                ))}
                            </div>
                        ) : (
                            <p className="text-xs text-text-3">
                                These documents have no tag in common.
                            </p>
                        )}
                    </Section>

                    {availability.reprocess && !documents.every(isArtifactDocument) ? <ReextractSection
                        documents={documents}
                        enhancedEnabled={availability.enhancedExtraction}
                        onReextract={actions.onReextract}
                        disabled={!availability.allows('reprocess', documents)}
                        requireAll={reader.scope.kind === 'group'}
                    /> : null}
                </div>

                <div className="border-t border-edge">
                    <ActionButtons
                        documents={documents}
                        availability={availability}
                        actions={actions}
                        selectionReason={selectionReason}
                        scope={reader.scope}
                        disabled={interactionDisabled || loading}
                    />
                </div>
            </aside>
        );
    }

    const document = documents[0];
    const artifact = artifactKind(document);
    const derivedFrom = String(document.derived_from?.document_id ?? '');
    const available = !documentSelectionReason(document, reader.scope);
    const { primary, secondary } = documentDisplayName(document);
    const tags = normalizeTags(document.tags);
    const authors = available ? normalizeStringList(document.authors) : [];
    const keywords = available ? normalizeStringList(document.keywords) : [];
    const classification = String(document.document_classification ?? '').trim();
    const abstract = available ? String(document.abstract ?? '').trim() : '';
    const currentExtraction = documentExtractionMode(document);
    const sharedCount = Array.isArray(document.shared_user_ids)
        ? document.shared_user_ids.length
        : 0;

    return (
        <aside className={paneClassName}>
            {header}
            <div className="min-h-0 flex-1 overflow-y-auto">
                {loading ? <p role="status" className="px-3 pb-2 text-xs text-text-3">Refreshing document details...</p> : null}
                <div className="flex items-start gap-2.5 px-3 pb-3">
                    <DocumentIcon document={document} size={22} className="mt-0.5" />
                    <div className="min-w-0">
                        <p className="text-sm font-medium break-words text-text-1">{primary}</p>
                        {secondary ? (
                            <p className="text-xs break-all text-text-3">{secondary}</p>
                        ) : null}
                        <div className="mt-1.5">
                            <DocumentStatusBadge document={document} showProgressBar />
                        </div>
                    </div>
                </div>

                {reader.scope.kind === 'group' ? <Section title="Group access">
                    <p className="text-xs text-text-2">{groupDocumentOrigin(document, reader.scope.id)}</p>
                    <p className="mt-1 text-xs text-text-3">Browsing {reader.scope.name}. Actions follow this group's current permissions.</p>
                </Section> : null}

                {Object.prototype.hasOwnProperty.call(document, 'content_screening') ? (
                    <Section title="Content screening">
                        <ScreeningStatusBadge summary={document.content_screening ?? null} detail />
                    </Section>
                ) : null}

                {available && document.metadata_extraction_status ? (
                    <Section title="Metadata analysis">
                        <p role="status" className="text-xs text-text-2">
                            {document.metadata_extraction_status === 'running' ? 'Analyzing document metadata...'
                                : document.metadata_extraction_status === 'succeeded' ? 'Metadata analysis complete.'
                                : document.metadata_extraction_status === 'disabled' ? 'Automatic metadata analysis is disabled.'
                                : document.metadata_extraction_status === 'empty' ? 'Metadata analysis returned no usable metadata. Existing metadata was kept.'
                                : 'Metadata analysis failed. Existing metadata was kept.'}
                        </p>
                        {['failed', 'empty'].includes(document.metadata_extraction_status) ? <>
                            <p className="mt-1 text-xs text-text-3">This does not change content indexing or search availability.</p>
                            {availability.extractMetadata && availability.allows('extract_metadata', [document]) ? (
                                <GlassButton variant="subtle" size="sm" className="mt-2"
                                    onClick={() => actions.onExtractMetadata([document])}>
                                    Retry metadata analysis
                                </GlassButton>
                            ) : null}
                        </> : null}
                    </Section>
                ) : null}

                <Section title="Tags">
                    {tags.length > 0 ? (
                        <div className="flex flex-wrap gap-1">
                            {tags.map((tag) => (
                                <TagChip
                                    key={tag}
                                    name={tag}
                                    color={tagColors[tag]}
                                    locked={isLockedTag([document], tag)}
                                    onClick={() => actions.onSelectTag(tag)}
                                    onRemove={available && availability.allows('tag_documents', [document]) ? () => actions.onRemoveTag([document], tag) : undefined}
                                />
                            ))}
                        </div>
                    ) : (
                        <p className="text-xs text-text-3">Not tagged.</p>
                    )}
                </Section>

                <Section title={artifact ? ARTIFACT_WORDS[artifact].name : 'File'}>
                    <dl>
                        {availability.classification && classification ? (
                            <Field label="Classification">
                                <ClassificationBadge
                                    classification={classification}
                                    color={classificationColors[classification]}
                                />
                            </Field>
                        ) : null}
                        {artifact ? (
                            <Field label="Kind">{ARTIFACT_WORDS[artifact].kind}</Field>
                        ) : <>
                            <Field label="Size">{formatFileSize(document.file_size)}</Field>
                            <Field label="Pages">{document.number_of_pages ?? '—'}</Field>
                            <Field label="Version">{document.version ?? '—'}</Field>
                            <Field label="Chunks">{document.num_chunks ?? '—'}</Field>
                        </>}
                        <Field label={artifact ? 'Added' : 'Uploaded'}>
                            {formatAbsoluteDate(documentDate(document))}
                        </Field>
                        {currentExtraction ? (
                            <Field label="Extraction">
                                {extractionModeLabel(currentExtraction)}
                            </Field>
                        ) : null}
                    </dl>
                </Section>

                {available ? <CoordinateSystemSection
                    key={`crs:${documentId(document)}:${document.status ?? ''}`}
                    document={document}
                    scope={reader.scope}
                    disabled={interactionDisabled || loading}
                    onChosen={actions.onCoordinateSystemChosen}
                /> : null}

                {available && document.geo_source_format && document.geo_crs_state !== 'needed'
                    ? <MapDataSection document={document} scope={reader.scope} /> : null}

                {available && (authors.length > 0 || keywords.length > 0 || document.publication_date) ? (
                    <Section title="Metadata">
                        <dl>
                            {authors.length > 0 ? (
                                <Field label="Authors">{authors.join(', ')}</Field>
                            ) : null}
                            {keywords.length > 0 ? (
                                <Field label="Keywords">{keywords.join(', ')}</Field>
                            ) : null}
                            {document.publication_date ? (
                                <Field label="Published">
                                    {String(document.publication_date)}
                                </Field>
                            ) : null}
                        </dl>
                    </Section>
                ) : null}

                {abstract ? (
                    <Section title={artifact ? 'What it shows' : 'Abstract'}>
                        <p className="text-xs leading-relaxed text-text-2">{abstract}</p>
                    </Section>
                ) : null}

                {availability.sharing && sharedCount > 0 ? (
                    <Section title="Sharing">
                        <p className="text-xs text-text-2">
                            Shared with {sharedCount} {sharedCount === 1 ? 'person' : 'people'}.
                        </p>
                    </Section>
                ) : null}

                <Section title="Provenance">
                    <DocumentOrigin key={`origin:${documentId(document)}`} document={document} reader={reader}
                        enabled={!interactionDisabled} />
                    {derivedFrom ? <DocumentDerivedFrom key={`derived:${documentId(document)}`} sourceId={derivedFrom}
                        reader={reader} enabled={!interactionDisabled} /> : null}
                    <DocumentUsage key={`usage:${documentId(document)}`} document={document} reader={reader}
                        enabled={!interactionDisabled} />
                    {isScreeningAvailable(document) ? (
                        <GlassButton
                            variant="subtle"
                            size="sm"
                            className="mt-1"
                            disabled={!availability.chat || Boolean(selectionReason(document))}
                            onClick={() => actions.onChat([document])}
                        >
                            <MessageSquare size={14} />
                            Use in a new chat
                        </GlassButton>
                    ) : null}
                </Section>

                {artifact ? null : <DocumentVersions key={documentId(document)} document={document} reader={reader} enabled={!interactionDisabled} />}

                {availability.reprocess && !artifact ? <ReextractSection
                    documents={[document]}
                    enhancedEnabled={availability.enhancedExtraction}
                    onReextract={actions.onReextract}
                    disabled={!availability.allows('reprocess', [document])}
                    requireAll={reader.scope.kind === 'group'}
                /> : null}
            </div>

            <div className="border-t border-edge">
                <ActionButtons
                    documents={documents}
                    availability={availability}
                    actions={actions}
                    selectionReason={selectionReason}
                    scope={reader.scope}
                    disabled={interactionDisabled || loading}
                />
            </div>
        </aside>
    );
}
