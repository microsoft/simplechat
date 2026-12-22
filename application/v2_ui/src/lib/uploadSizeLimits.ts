// uploadSizeLimits.ts

/**
 * Refuses an oversized file before it is sent, with the message the server would give.
 * The table is the server's own (`build_upload_size_limits` in functions_upload_limits.py),
 * delivered in the bootstrap settings. The server applies the same limits to every upload.
 */

const BYTES_PER_MB = 1024 * 1024;

interface UploadSizeCategory {
    id: string;
    label: string;
    extensions: string[];
    limit_mb: number;
    reason: string;
}

interface UploadLimitSettings {
    max_file_size_mb?: number;
    upload_size_limits?: { max_file_size_mb: number; categories: UploadSizeCategory[] };
}

/** Rounded up so a file just over a limit never reads as equal to it. */
function formatMegabytes(sizeBytes: number): string {
    const tenths = Math.ceil((sizeBytes * 10) / BYTES_PER_MB);
    return tenths % 10 === 0 ? `${tenths / 10} MB` : `${(tenths / 10).toFixed(1)} MB`;
}

export function uploadSizeRefusal(file: { name: string; size: number }, settings: unknown): string | null {
    const { max_file_size_mb: savedMb, upload_size_limits: limits } = (settings ?? {}) as UploadLimitSettings;
    const generalMb = Number(limits?.max_file_size_mb ?? savedMb);
    if (!(generalMb > 0)) {
        return null;
    }
    const dot = file.name.lastIndexOf('.');
    const extension = dot > 0 ? file.name.slice(dot + 1).toLowerCase() : '';
    const category = limits?.categories.find((item) => item.extensions.includes(extension));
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
