// map-data-details.js

/**
 * The map data of a document, for the details row of the personal, group and public pages: where it
 * is, its coordinate system and, for a GeoTIFF, its size, resolution, bands and preview.
 */
(function () {
    function escapeHtml(value) {
        const holder = document.createElement('span');
        holder.textContent = String(value);
        return holder.innerHTML.replace(/"/g, '&quot;');
    }

    function rounded(value) {
        return Number(Number(value).toPrecision(6));
    }

    function line(label, value) {
        return value === null || value === undefined || value === ''
            ? ''
            : `<p class="mb-1"><strong>${label}:</strong> ${escapeHtml(value)}</p>`;
    }

    function rasterLines(doc) {
        const pixel = doc.raster_pixel_size;
        const names = (doc.raster_bands || []).map((band) => band.description).filter(Boolean);
        const low = doc.raster_render_low;
        const high = doc.raster_render_high;
        const extent = doc.geo_bbox;
        return [
            line('Pixels', `${doc.raster_width} × ${doc.raster_height}`),
            pixel ? line('Pixel size', `${rounded(pixel[0])} × ${rounded(pixel[1])} ${doc.raster_pixel_unit || ''}`.trim()) : '',
            line('Bands', `${doc.raster_band_count} (${doc.raster_dtype})${names.length ? `: ${names.join(', ')}` : ''}`),
            low?.length === 1 && high?.length === 1 ? line('Most values', `${rounded(low[0])} to ${rounded(high[0])}`) : '',
            line('Extent', extent
                ? `West ${extent[0]}, south ${extent[1]}, east ${extent[2]}, north ${extent[3]}`
                : 'Position not known'),
        ].join('');
    }

    function preview(doc, scope, scopeId) {
        if (!doc.raster_has_preview) {
            return '';
        }
        const params = new URLSearchParams({ doc_id: doc.id, scope });
        if (scope !== 'personal') {
            params.set('scope_id', scopeId || '');
        }
        const image = document.createElement('img');
        image.className = 'img-fluid rounded border mb-2';
        image.style.maxHeight = '16rem';
        image.setAttribute('loading', 'lazy');
        image.setAttribute('src', `/api/workspace_documents/image_preview?${params}`);
        image.setAttribute('alt', `Preview of ${doc.file_name || 'the raster'}`);
        return image.outerHTML;
    }

    function detailsHtml(doc, scope, scopeId) {
        if (!doc.geo_source_format) {
            return '';
        }
        return `<div class="map-data-details">
            ${preview(doc, scope, scopeId)}
            ${line('Map format', doc.geo_source_format)}
            ${line('Coordinate system', doc.geo_source_crs)}
            ${doc.raster_width ? rasterLines(doc) : line('Features', doc.geo_feature_count)}
        </div>`;
    }

    window.MapDataDetails = {
        detailsHtml,
        isRaster: (doc) => doc?.geo_source_format === 'GeoTIFF',
    };
})();
