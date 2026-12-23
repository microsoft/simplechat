// uploadSizeLimits.ts

/**
 * Refuses an oversized file before it is sent, with the message the server would give.
 * The table is the server's own (`build_upload_size_limits` in functions_upload_limits.py),
 * delivered in the bootstrap. The server applies the same limits to every upload.
 */

const BYTES_PER_MB = 1024 * 1024;

export interface UploadSizeLimits {
    max_file_size_mb: number;
    categories: UploadSizeCategory[];
}

interface UploadSizeCategory {
    id: string;
    label: string;
    extensions: string[];
    limit_mb: number;
    reason: string;
    /** A chat holds the file to the next category that lists it. */
    workspace_only?: boolean;
}

/** The part of the bootstrap this reads. An older server sends the general limit without the table. */
export interface UploadLimitSource {
    settings?: { max_file_size_mb?: unknown };
    upload_size_limits?: UploadSizeLimits;
}

/** Rounded up so a file just over a limit never reads as equal to it. */
function formatMegabytes(sizeBytes: number): string {
    const tenths = Math.ceil((sizeBytes * 10) / BYTES_PER_MB);
    return tenths % 10 === 0 ? `${tenths / 10} MB` : `${(tenths / 10).toFixed(1)} MB`;
}

export function uploadSizeRefusal(
    file: { name: string; size: number },
    bootstrap: UploadLimitSource | null | undefined,
    target: 'workspace' | 'chat' = 'workspace',
): string | null {
    const limits = bootstrap?.upload_size_limits;
    const generalMb = Number(limits?.max_file_size_mb ?? bootstrap?.settings?.max_file_size_mb);
    if (!(generalMb > 0)) {
        return null;
    }
    const dot = file.name.lastIndexOf('.');
    const extension = dot > 0 ? file.name.slice(dot + 1).toLowerCase() : '';
    const category = limits?.categories.find((item) => (
        item.extensions.includes(extension) && !(target === 'chat' && item.workspace_only)
    ));
    const applied = category && category.limit_mb < generalMb ? category : null;
    const limitMb = applied ? applied.limit_mb : generalMb;
    if (file.size <= limitMb * BYTES_PER_MB) {
        return null;
    }
    const size = `"${file.name}" is ${formatMegabytes(file.size)}.`;
    return applied
        ? `${size} ${applied.label} over ${limitMb} MB ${applied.reason}.`
        : `${size} The upload limit is ${limitMb} MB.`;
}
