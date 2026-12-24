// upload-size-limits.js

/**
 * Refuses an oversized file before it is sent, with the message the server would give.
 * The table comes from the server (build_upload_size_limits in functions_upload_limits.py)
 * through window.uploadSizeLimits. The server applies the same limits to every upload.
 */
(function () {
    const BYTES_PER_MB = 1024 * 1024;

    function formatMegabytes(sizeBytes) {
        // Rounded up so a file just over a limit never reads as equal to it.
        const tenths = Math.ceil((sizeBytes * 10) / BYTES_PER_MB);
        return tenths % 10 === 0 ? `${tenths / 10} MB` : `${(tenths / 10).toFixed(1)} MB`;
    }

    function uploadSizeRefusal(file, target = 'workspace', limits = window.uploadSizeLimits) {
        const generalMb = Number(limits?.max_file_size_mb);
        if (!(generalMb > 0)) {
            return null;
        }
        const dot = file.name.lastIndexOf('.');
        const extension = dot > 0 ? file.name.slice(dot + 1).toLowerCase() : '';
        const category = (limits.categories || []).find((item) => (
            item.extensions.includes(extension) && !(target === 'chat' && item.workspace_only)
        ));
        const isCategoryLimit = Boolean(category) && category.limit_mb < generalMb;
        const limitMb = isCategoryLimit ? category.limit_mb : generalMb;
        if (file.size <= limitMb * BYTES_PER_MB) {
            return null;
        }
        const size = `"${file.name}" is ${formatMegabytes(file.size)}.`;
        return isCategoryLimit
            ? `${size} ${category.label} over ${limitMb} MB ${category.reason}.`
            : `${size} The upload limit is ${limitMb} MB.`;
    }

    window.uploadSizeRefusal = uploadSizeRefusal;
})();
