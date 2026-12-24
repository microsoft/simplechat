# functions_raster_tiles.py
"""Draws and reads parts of a georeferenced raster: map tiles, values at points and statistics of an area.

Everything here reads a bounded number of pixels whatever the size of the file. A tile is drawn from the
overview nearest its own resolution, chosen here because a warped read always starts from full resolution
otherwise. That needs a raster stored in blocks with overviews, so ``map_layout`` says whether a file can
be drawn as it is, and ``write_map_copy`` makes a copy that can.

``name`` is a path, or a label when ``opener`` is given (``functions_blob_ranges``).
"""

import io
import math
from collections import namedtuple

import numpy as np
import rasterio
import rasterio.shutil
from PIL import Image
from pyproj import CRS, Transformer
from pyproj.exceptions import ProjError
from rasterio.crs import CRS as RasterCRS
from rasterio.enums import ColorInterp, Resampling
from rasterio.errors import RasterioError
from rasterio.features import geometry_mask
from rasterio.transform import from_bounds
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window
from shapely import transform as transform_shape

from functions_geotiff import GDAL_OPTIONS, MAX_BLOCK_BYTES, STRETCH_PERCENTILES, GeoTiffError

TILE_PIXELS = 256
NATURAL = "natural"
# Each ramp's colours, evenly spaced from the lowest value to the highest.
RAMPS = {
    "grey": ("#000000", "#ffffff"),
    "viridis": ("#440154", "#3b528b", "#21918c", "#5ec962", "#fde725"),
    "magma": ("#000004", "#51127c", "#b73779", "#fc8961", "#fcfdbf"),
    "terrain": ("#1a6b3c", "#8fbf5a", "#f2e6a2", "#a8744a", "#ffffff"),
}
RENDERS = (NATURAL, *RAMPS)

# A raster this small can be read whole for one tile, so how it is stored doesn't matter.
SMALL_RASTER_BYTES = 32 * 1024 * 1024
_MAX_BLOCK_SIDE = 1024
_MAX_TILE_BLOCK_BYTES = 32 * 1024 * 1024
_MAX_COARSEST_SIDE = 1024
_SCALE_EDGE = 512

_COPY_BLOCK = 512
_COPY_CACHE_MB = (256, 512)
_WARP_MEMORY_MB = 64
_WEBP_QUALITY = 85

MAX_VALUE_POINTS = 50
MAX_VALUE_BANDS = 20
MAX_STATISTICS_PIXELS = 4_000_000
MAX_STATISTICS_CLASSES = 20

_MERCATOR = "EPSG:3857"
_WORLD = 20037508.342789244
_WGS84 = CRS.from_epsg(4326)

RasterLayout = namedtuple("RasterLayout", "drawable raw_bytes")


def _open(name, opener=None, **options):
    return rasterio.open(name, driver="GTiff", opener=opener, **options)


def _raw_bytes(dataset):
    return dataset.width * dataset.height * dataset.count * np.dtype(dataset.dtypes[0]).itemsize


def _block_bytes(dataset):
    height, width = dataset.block_shapes[0]
    interleaved = dataset.count if dataset.tags(ns="IMAGE_STRUCTURE").get("INTERLEAVE") == "PIXEL" else 1
    return height * width * np.dtype(dataset.dtypes[0]).itemsize * interleaved


def _is_palette(dataset):
    return dataset.colorinterp[0] == ColorInterp.palette


def _value_bands(dataset):
    return [index for index, colour in enumerate(dataset.colorinterp, start=1) if colour != ColorInterp.alpha]


# --- Whether a raster can be drawn, and a copy that can --------------------------------------------


def map_layout(name, opener=None):
    """Whether tiles can be cut from this file as it is, and its size once unpacked.

    Raises GeoTiffError when it can't be placed on a map at all.
    """
    with rasterio.Env(**GDAL_OPTIONS), _open(name, opener) as dataset:
        if dataset.crs is None:
            raise GeoTiffError("Its coordinate system can't be read.")
        if dataset.transform.is_identity:
            raise GeoTiffError("It is placed only by ground control points. Warp it to a coordinate system first.")
        if np.dtype(dataset.dtypes[0]).kind not in "uif":
            raise GeoTiffError(f"Its values are {dataset.dtypes[0]}, which can't be drawn.")
        raw_bytes = _raw_bytes(dataset)
        height, width = dataset.block_shapes[0]
        overviews = dataset.overviews(1)
        tiled = max(height, width) <= _MAX_BLOCK_SIDE and _block_bytes(dataset) <= _MAX_TILE_BLOCK_BYTES
        coarsest = max(dataset.width, dataset.height) / (overviews[-1] if overviews else 1)
        return RasterLayout(
            raw_bytes <= SMALL_RASTER_BYTES or (tiled and coarsest <= _MAX_COARSEST_SIDE), raw_bytes,
        )


def write_map_copy(name, destination, opener=None):
    """Write a copy in blocks with overviews (a cloud-optimized GeoTIFF). Memory doesn't grow with the file.

    Raises GeoTiffError when the file is stored in a way that would need too much memory to rearrange.
    """
    with rasterio.Env(**GDAL_OPTIONS), _open(name, opener) as dataset:
        # A row of blocks in the copy is read from every strip it crosses. When those don't fit in the
        # cache together each strip is read again for each block.
        row_megabytes = _COPY_BLOCK * _raw_bytes(dataset) / dataset.height / 1024 ** 2
        if row_megabytes > _COPY_CACHE_MB[1] or _block_bytes(dataset) > MAX_BLOCK_BYTES:
            raise GeoTiffError("It is stored in rows too large to prepare here. Save it as a cloud-optimized GeoTIFF.")
        cache = int(min(max(row_megabytes * 1.25, _COPY_CACHE_MB[0]), _COPY_CACHE_MB[1]))
        with rasterio.Env(**{**GDAL_OPTIONS, "GDAL_CACHEMAX": cache}):
            rasterio.shutil.copy(
                dataset, destination, driver="COG", COMPRESS="DEFLATE", PREDICTOR="YES", BLOCKSIZE=_COPY_BLOCK,
                # Averaging class numbers would make up classes.
                RESAMPLING="NEAREST" if _is_palette(dataset) else "AVERAGE",
                BIGTIFF="IF_SAFER", NUM_THREADS=2,
            )


# --- Drawing ---------------------------------------------------------------------------------------


def _colour(text):
    return tuple(int(text[index:index + 2], 16) for index in (1, 3, 5))


def _ramp_table(render):
    colours = np.array([_colour(text) for text in RAMPS[render]], dtype="float64")
    places = np.linspace(0, len(colours) - 1, 256)
    return np.stack([np.interp(places, range(len(colours)), colours[:, part]) for part in range(3)], axis=1).astype("uint8")


_RAMP_TABLES = {render: _ramp_table(render) for render in RAMPS}


def ramp_legend(render, low, high):
    """The legend of a ramp in the map layer contract's form."""
    colours = RAMPS[render]
    values = [float(f"{low + (high - low) * index / (len(colours) - 1):.6g}") for index in range(len(colours))]
    return {
        "type": "ramp", "min": values[0], "max": values[-1], "unit": "",
        "stops": [{"value": value, "color": colour} for value, colour in zip(values, colours)],
    }


def check_view(details, render, bands):
    """The preset and bands to draw a raster with, checked against its bands. Empty ones are chosen.

    ``details`` holds ``raster_bands``, ``raster_band_count`` and ``raster_render_bands``, as a document does.
    """
    colours = {band["colour"]: band["band"] for band in reversed(details.get("raster_bands") or [])}
    count = int(details.get("raster_band_count") or 1)
    palette = "palette" in colours
    preview = [int(band) for band in details.get("raster_render_bands") or []]
    if bands in (None, "", []):
        bands = preview if not render or (len(preview) == 3) == (render == NATURAL and not palette) else None
        if bands is None or not bands:
            if render == NATURAL and not palette:
                if count < 3:
                    raise GeoTiffError(f"natural needs three bands and this file has {count}. Use {', '.join(RAMPS)}.")
                bands = [1, 2, 3]
            else:
                bands = [preview[0] if preview else 1]
    if not isinstance(bands, list) or any(isinstance(band, bool) or not isinstance(band, int) for band in bands):
        raise GeoTiffError("bands must be a list of band numbers.")
    if len(bands) not in (1, 3) or any(not 1 <= band <= count for band in bands):
        raise GeoTiffError(f"bands takes one band for a colour ramp or three for red, green and blue, from 1 to {count}.")
    if not render:
        render = NATURAL if len(bands) == 3 or palette else "grey"
    if render not in RENDERS:
        raise GeoTiffError(f"render must be one of {', '.join(RENDERS)}.")
    if render == NATURAL and len(bands) != 3 and not palette:
        raise GeoTiffError("natural takes three bands, for red, green and blue.")
    if render != NATURAL and len(bands) != 1:
        raise GeoTiffError(f"{render} takes one band.")
    return render, bands


def value_scale(name, opener, bands):
    """[(low, high)] for each band: the values drawn darkest and brightest, from a sample of the whole raster."""
    with rasterio.Env(**GDAL_OPTIONS), _open(name, opener) as dataset:
        if len(bands) == 3 and dataset.dtypes[0] == "uint8":
            return [(0.0, 255.0)] * 3
        shrink = min(1, _SCALE_EDGE / max(dataset.width, dataset.height))
        shape = (max(1, round(dataset.height * shrink)), max(1, round(dataset.width * shrink)))
        pixels = dataset.read(bands, out_shape=(len(bands), *shape)).astype("float64")
        shown = (dataset.dataset_mask(out_shape=shape) > 0) & np.isfinite(pixels).all(axis=0)
    if not shown.any():
        return [(0.0, 1.0)] * len(bands)
    return [tuple(map(float, np.percentile(layer[shown], STRETCH_PERCENTILES))) for layer in pixels]


def widened(low, high):
    """A range with some width, so a flat raster still has a scale."""
    return (low, high) if high > low else (low - 0.5, high + 0.5)


def _overview_level(dataset, bounds, tile_west, tile_north, span):
    """The overview nearest a tile's own resolution, or None for full resolution.

    ``bounds`` is the raster's extent in Web Mercator. Only the part of the tile over the raster is
    compared: positions far outside a coordinate system's own area can't be converted.
    """
    west, east = max(bounds[0], tile_west), min(bounds[2], tile_west + span)
    south, north = max(bounds[1], tile_north - span), min(bounds[3], tile_north)
    if west >= east or south >= north:
        return None
    transformer = Transformer.from_crs(CRS.from_epsg(3857), CRS.from_wkt(dataset.crs.to_wkt()), always_xy=True)
    left, bottom, right, top = transformer.transform_bounds(west, south, east, north, densify_pts=5)
    if not all(map(math.isfinite, (left, bottom, right, top))):
        return None
    pixel = abs(dataset.transform.determinant)
    ratio = math.sqrt((right - left) * (top - bottom) / pixel / ((east - west) * (north - south)) * (span / TILE_PIXELS) ** 2)
    level = None
    for index, factor in enumerate(dataset.overviews(1)):
        if factor <= ratio * 1.01:
            level = index
    return level


def _mercator_bounds(dataset):
    transformer = Transformer.from_crs(CRS.from_wkt(dataset.crs.to_wkt()), _WGS84, always_xy=True)
    west, south, east, north = transformer.transform_bounds(*dataset.bounds, densify_pts=21)
    forward = Transformer.from_crs(_WGS84, CRS.from_epsg(3857), always_xy=True)
    limit = 85.05
    low = forward.transform(max(west, -180), max(min(south, limit), -limit))
    high = forward.transform(min(east, 180), max(min(north, limit), -limit))
    return low[0], low[1], high[0], high[1]


def _shown(warped):
    """Where a warped raster has something to draw.

    Its alpha band is read as a band: the mask rasterio works out leaves that band out, and would call
    everything around the raster valid.
    """
    shown = warped.dataset_mask() > 0
    for band, colour in enumerate(warped.colorinterp, start=1):
        if colour == ColorInterp.alpha:
            shown &= warped.read(band) > 0
    return shown


def render_tile(name, opener, z, x, y, render, bands, scale):
    """One Web Mercator tile as WebP, transparent where the raster has no data, or None when it has none here."""
    span = 2 * _WORLD / 2 ** z
    west, north = -_WORLD + x * span, _WORLD - y * span
    with rasterio.Env(**GDAL_OPTIONS):
        with _open(name, opener) as dataset:
            level = _overview_level(dataset, _mercator_bounds(dataset), west, north, span)
            palette = _palette(dataset) if render == NATURAL and _is_palette(dataset) else None
        options = {} if level is None else {"overview_level": level}
        with _open(name, opener, **options) as dataset:
            has_alpha = ColorInterp.alpha in dataset.colorinterp
            with WarpedVRT(
                dataset, crs=RasterCRS.from_string(_MERCATOR), width=TILE_PIXELS, height=TILE_PIXELS,
                transform=from_bounds(west, north - span, west + span, north, TILE_PIXELS, TILE_PIXELS),
                resampling=Resampling.nearest if _is_palette(dataset) else Resampling.bilinear,
                # Without one of these the area outside the raster would count as values of zero.
                add_alpha=dataset.nodata is None and not has_alpha, warp_mem_limit=_WARP_MEMORY_MB,
            ) as warped:
                shown = _shown(warped)
                if not shown.any():
                    return None
                pixels = warped.read(bands)
    if palette is not None:
        picture = palette[np.clip(pixels[0], 0, len(palette) - 1).astype("int64")]
        picture[~shown, 3] = 0
        return _webp(picture, lossless=True)
    pixels = pixels.astype("float64")
    shown &= np.isfinite(pixels).all(axis=0)
    if not shown.any():
        return None
    levels = []
    for layer, (low, high) in zip(pixels, scale):
        low, high = widened(low, high)
        levels.append(np.clip(np.where(shown, (layer - low) / (high - low), 0) * 255, 0, 255).astype("uint8"))
    colours = np.dstack(levels) if render == NATURAL else _RAMP_TABLES[render][levels[0]]
    return _webp(np.dstack([colours, np.where(shown, 255, 0).astype("uint8")]))


def _palette(dataset):
    colours = dataset.colormap(1)
    table = np.zeros((max(colours) + 1, 4), dtype="uint8")
    for number, colour in colours.items():
        table[number] = colour
    return table


def _webp(rgba, lossless=False):
    output = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(output, "WEBP", quality=_WEBP_QUALITY, lossless=lossless)
    return output.getvalue()


# --- Reading values --------------------------------------------------------------------------------


def _plain(value):
    number = float(value)
    return float(f"{number:.7g}") if math.isfinite(number) else None


def _check_blocks(dataset):
    if _block_bytes(dataset) > MAX_BLOCK_BYTES:
        raise GeoTiffError("It is stored in rows too large to read a part of. Save it as a cloud-optimized GeoTIFF.")


def values_at(name, opener, positions):
    """The value of each band at [longitude, latitude] positions. A value is None where there is no data."""
    with rasterio.Env(**GDAL_OPTIONS), _open(name, opener) as dataset:
        _check_blocks(dataset)
        bands = _value_bands(dataset)[:MAX_VALUE_BANDS]
        transformer = Transformer.from_crs(_WGS84, CRS.from_wkt(dataset.crs.to_wkt()), always_xy=True)
        answers = []
        for longitude, latitude in positions:
            column, row = ~dataset.transform @ transformer.transform(longitude, latitude)
            answer = {"position": [longitude, latitude]}
            inside = math.isfinite(column) and math.isfinite(row) and 0 <= column < dataset.width and 0 <= row < dataset.height
            if not inside:
                answers.append({**answer, "in_raster": False, "values": []})
                continue
            window = Window(int(column), int(row), 1, 1)
            pixels = dataset.read(bands, window=window)[:, 0, 0]
            masks = dataset.read_masks(bands, window=window)[:, 0, 0]
            answers.append({**answer, "in_raster": True, "values": [
                {"band": band, "value": _plain(value) if mask else None} for band, value, mask in zip(bands, pixels, masks)
            ]})
        return answers


def area_statistics(name, opener, area, band):
    """Statistics of one band over ``area``, a shapely polygon in WGS 84, or over the whole raster when it is None.

    Reads at most MAX_STATISTICS_PIXELS, from a coarser overview when the area has more, and says how coarse.
    """
    with rasterio.Env(**GDAL_OPTIONS), _open(name, opener) as dataset:
        if band not in _value_bands(dataset):
            raise GeoTiffError(f"band must be from 1 to {dataset.count}, and not a transparency band.")
        _check_blocks(dataset)
        whole = Window(0, 0, dataset.width, dataset.height)
        window, shape_there = whole, None
        if area is not None:
            shape_there = _in_raster_system(area, dataset)
            window = _covered_window(dataset, shape_there)
        step = max(1.0, math.sqrt(window.width * window.height / MAX_STATISTICS_PIXELS))
        size = (max(1, int(window.height / step)), max(1, int(window.width / step)))
        pixels = dataset.read(band, window=window, out_shape=size)
        used = dataset.read_masks(band, window=window, out_shape=size) > 0
        if pixels.dtype.kind == "f":
            used &= np.isfinite(pixels)
        covered = size[0] * size[1]
        if shape_there is not None:
            place = dataset.window_transform(window) @ dataset.transform.scale(window.width / size[1], window.height / size[0])
            inside = geometry_mask([shape_there], out_shape=size, transform=place, invert=True, all_touched=covered < 10_000)
            covered = int(inside.sum())
            used &= inside
        palette = _is_palette(dataset)
    values = pixels[used]
    result = {
        "band": band, "pixels_used": int(values.size), "share_with_data": round(values.size / covered, 4) if covered else 0.0,
        "every_pixel_read": step == 1.0, "pixels_per_sample": round(step, 2),
    }
    if not values.size:
        return result
    if palette:
        numbers, counts = np.unique(values, return_counts=True)
        order = np.argsort(-counts)[:MAX_STATISTICS_CLASSES]
        return {**result, "class_count": len(numbers), "classes": [
            {"value": int(numbers[index]), "share": round(float(counts[index] / values.size), 5)} for index in order
        ]}
    values = values.astype("float64")
    low, middle, high = np.percentile(values, (5, 50, 95))
    return {
        **result, "minimum": _plain(values.min()), "maximum": _plain(values.max()), "mean": _plain(values.mean()),
        "standard_deviation": _plain(values.std()), "median": _plain(middle),
        "percentile_5": _plain(low), "percentile_95": _plain(high),
    }


def _in_raster_system(area, dataset):
    """An area in the raster's own system, with points along its edges, which curve between systems."""
    west, south, east, north = area.bounds
    dense = area.segmentize(max(east - west, north - south) / 100 or 1)
    transformer = Transformer.from_crs(_WGS84, CRS.from_wkt(dataset.crs.to_wkt()), always_xy=True)
    try:
        return transform_shape(dense, lambda xs, ys: transformer.transform(xs, ys, errcheck=True), interleaved=False)
    except ProjError as exc:
        raise GeoTiffError("The area is outside the raster.") from exc


def _covered_window(dataset, shape_there):
    corners = shape_there.bounds
    place = dataset.transform
    columns, rows = zip(*(
        ~place @ (across, up) for across in (corners[0], corners[2]) for up in (corners[1], corners[3])
    ))
    left, right = max(0, math.floor(min(columns))), min(dataset.width, math.ceil(max(columns)))
    top, bottom = max(0, math.floor(min(rows))), min(dataset.height, math.ceil(max(rows)))
    if left >= right or top >= bottom:
        raise GeoTiffError("The area is outside the raster.")
    return Window(left, top, right - left, bottom - top)


__all__ = [
    "MAX_VALUE_POINTS", "NATURAL", "RAMPS", "RENDERS", "RasterioError", "area_statistics", "check_view", "map_layout",
    "ramp_legend", "render_tile", "value_scale", "values_at", "widened", "write_map_copy",
]
