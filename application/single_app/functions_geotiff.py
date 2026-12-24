# functions_geotiff.py
"""Tells a georeferenced TIFF from a picture, and reads what it is without reading its pixels.

The bytes decide, never the file name, in two steps. ``scan_tiff_header`` reads the first image
directory in plain Python: a TIFF without GeoTIFF tags stops there, stays a picture and never
reaches the native library. A TIFF with them is opened by rasterio, with the TIFF driver only, and
``read_geotiff`` returns its coordinate system, extent, resolution and bands.

The header is the uploader's claim. Its dimensions are checked before the native library opens the
file. ``render_preview`` is the only thing here that decodes pixels: it reads the raster at the size of
the picture it makes, so memory doesn't grow with the file.
Files beside the TIFF (.tfw, .aux.xml, .ovr) are not looked for, and coordinates are not logged.
"""

import io
import math
import struct
from collections import namedtuple
from datetime import datetime

import numpy as np
import rasterio
from PIL import Image
from pyproj import CRS, Transformer
from pyproj.exceptions import ProjError
from rasterio.errors import RasterioError

from functions_geospatial_convert import crs_label, horizontal_crs
from public_errors import PublicValueError

GEOTIFF_SOURCE_FORMAT = "GeoTIFF"
TIFF_EXTENSIONS = frozenset({"tif", "tiff"})

MAX_RASTER_SIDE = 2_000_000
MAX_RASTER_BANDS = 1024
MAX_LISTED_BANDS = 50
_MAX_TEXT = 200

PREVIEW_FILE_NAME = "preview.png"
PREVIEW_MAX_EDGE = 1280
# A compressed block is decoded whole to read any of it.
MAX_BLOCK_BYTES = 256 * 1024 * 1024
# The share of values left out at each end of the scale, so a few outliers don't flatten the rest.
_STRETCH_PERCENTILES = (2, 98)

# TIFF tags. A GeoTIFF has the key directory and at least one way to place its pixels.
_TAG_WIDTH, _TAG_HEIGHT, _TAG_SAMPLES = 256, 257, 277
_TAG_PIXEL_SCALE, _TAG_TIE_POINTS, _TAG_TRANSFORMATION, _TAG_GEO_KEYS = 33550, 33922, 34264, 34735
_PLACEMENT_TAGS = {_TAG_PIXEL_SCALE, _TAG_TIE_POINTS, _TAG_TRANSFORMATION}
_INTEGER_TYPES = {3: "H", 4: "I", 16: "Q"}
_MAX_DIRECTORY_ENTRIES = 4096

# No neighbouring files, and a bounded block cache whatever the size of the file.
_GDAL_OPTIONS = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "GDAL_CACHEMAX": 128}

_WGS84 = CRS.from_epsg(4326)

# png: the picture. bands, low and high: which bands it shows, and the value drawn darkest and
# brightest in each. low and high are None where the values are colours already.
RasterPreview = namedtuple("RasterPreview", "png bands low high")
TiffHeader = namedtuple("TiffHeader", "width height bands is_bigtiff has_geotiff_tags")


class GeoTiffError(PublicValueError):
    """A georeferenced TIFF that can't be used. The message is written for the uploader."""


def scan_tiff_header(stream):
    """The first image directory of a seekable binary stream, or None when it isn't a readable TIFF.

    The stream is left at its start.
    """
    try:
        return _scan(stream)
    except (struct.error, OverflowError, ValueError):
        return None  # Cut short, or an offset past anything a file can hold.
    finally:
        stream.seek(0)


def _scan(stream):
    stream.seek(0)
    start = stream.read(16)
    order = {b"II": "<", b"MM": ">"}.get(start[:2])
    if order is None:
        return None
    version = struct.unpack_from(order + "H", start, 2)[0]
    if version == 42:
        is_big, offset = False, struct.unpack_from(order + "I", start, 4)[0]
        count_format, entry_format, inline_bytes = "H", "HHI4s", 4
    elif version == 43:
        is_big, offset = True, struct.unpack_from(order + "Q", start, 8)[0]
        count_format, entry_format, inline_bytes = "Q", "HHQ8s", 8
    else:
        return None

    stream.seek(offset)
    count = struct.unpack(order + count_format, stream.read(struct.calcsize(order + count_format)))[0]
    if count > _MAX_DIRECTORY_ENTRIES:
        return None
    entry_size = struct.calcsize(order + entry_format)
    directory = stream.read(count * entry_size)
    tags, values = set(), {}
    for index in range(count):
        tag, kind, length, raw = struct.unpack_from(order + entry_format, directory, index * entry_size)
        tags.add(tag)
        integer = _INTEGER_TYPES.get(kind)
        if tag in (_TAG_WIDTH, _TAG_HEIGHT, _TAG_SAMPLES) and length == 1 and integer:
            if struct.calcsize(order + integer) <= inline_bytes:
                values[tag] = struct.unpack_from(order + integer, raw)[0]
    return TiffHeader(
        width=values.get(_TAG_WIDTH, 0), height=values.get(_TAG_HEIGHT, 0), bands=values.get(_TAG_SAMPLES, 1),
        is_bigtiff=is_big, has_geotiff_tags=_TAG_GEO_KEYS in tags and bool(_PLACEMENT_TAGS & tags),
    )


def has_geotiff_tags(stream):
    """Whether a TIFF carries georeferencing tags. Cheap enough to ask during a request."""
    header = scan_tiff_header(stream)
    return header is not None and header.has_geotiff_tags


def _check_dimensions(header):
    if not (0 < header.width <= MAX_RASTER_SIDE and 0 < header.height <= MAX_RASTER_SIDE):
        raise GeoTiffError(
            f"It declares {header.width:,} by {header.height:,} pixels. "
            f"The most that can be read is {MAX_RASTER_SIDE:,} on a side."
        )
    if not 0 < header.bands <= MAX_RASTER_BANDS:
        raise GeoTiffError(f"It declares {header.bands:,} bands. The most that can be read is {MAX_RASTER_BANDS:,}.")


def read_geotiff(path, opener=None):
    """What a georeferenced TIFF is, as a plain dictionary, or None when the file is a picture.

    ``opener`` reads a stored file in ranges (functions_blob_ranges); ``path`` is then only its label.

    Raises GeoTiffError when the file is georeferenced but declares more than can be read.
    """
    with (opener.open(path) if opener else open(path, "rb")) as stream:
        header = scan_tiff_header(stream)
    if header is None or not header.has_geotiff_tags:
        return None
    _check_dimensions(header)
    try:
        with rasterio.Env(**_GDAL_OPTIONS), rasterio.open(path, driver="GTiff", opener=opener) as dataset:
            return _describe(dataset, header)
    except RasterioError:
        return None  # The tags are there but the file can't be opened as a raster: a picture.


def _describe(dataset, header):
    points, points_crs = dataset.gcps
    source_crs = dataset.crs or points_crs
    if source_crs is None and dataset.transform.is_identity and not points:
        return None
    crs = _horizontal(source_crs)
    transform = dataset.transform
    # Ground control points place the image roughly; it has no single pixel size.
    by_points = bool(points) and transform.is_identity
    structure = dataset.tags(ns="IMAGE_STRUCTURE")
    corners = _corners(dataset, points if by_points else None)
    return {
        "width": dataset.width,
        "height": dataset.height,
        "band_count": dataset.count,
        "dtype": dataset.dtypes[0],
        "nodata": _finite(dataset.nodata),
        "bands": [_band(dataset, index) for index in range(1, min(dataset.count, MAX_LISTED_BANDS) + 1)],
        "crs": crs_label(crs) if crs else None,
        "bbox": _wgs84_bbox(crs, corners),
        "native_bounds": corners,
        "pixel_size": None if by_points else [
            math.hypot(transform.a, transform.d), math.hypot(transform.b, transform.e),
        ],
        "pixel_unit": _unit(crs),
        "placed_by_points": by_points,
        "tiled": dataset.block_shapes[0][1] != dataset.width,
        "overviews": list(dataset.overviews(1)),
        "is_cog": structure.get("LAYOUT") == "COG",
        "is_bigtiff": header.is_bigtiff,
        "compression": structure.get("COMPRESSION"),
        "acquired_at": _date(dataset.tags(ns="IMAGERY").get("ACQUISITIONDATETIME")),
        "file_date": _date(dataset.tags().get("TIFFTAG_DATETIME")),
    }


def _horizontal(source_crs):
    if source_crs is None:
        return None
    try:
        return horizontal_crs(CRS.from_wkt(source_crs.to_wkt()))
    except (ProjError, RasterioError):
        return None


def _finite(value):
    # NaN is a common nodata value and isn't valid JSON, so it is stored as text.
    if value is None:
        return None
    return float(value) if math.isfinite(value) else str(float(value))


def _text(value):
    return " ".join(str(value).split())[:_MAX_TEXT] if value else None


def _date(value):
    """An ISO date and time from a tag, or None. A tag's time zone is rarely stated, so none is added."""
    for pattern in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(str(value or "")[:19], pattern).isoformat()
        except ValueError:
            continue
    return None


def _band(dataset, index):
    tags = dataset.tags(index)
    statistics = []
    for name in ("STATISTICS_MINIMUM", "STATISTICS_MAXIMUM"):
        try:
            number = float(tags[name])
        except (KeyError, ValueError):
            number = math.nan
        statistics.append(number if math.isfinite(number) else None)
    return {
        "band": index,
        "description": _text(dataset.descriptions[index - 1]),
        "colour": dataset.colorinterp[index - 1].name,
        "minimum": statistics[0],
        "maximum": statistics[1],
    }


def _corners(dataset, points):
    """[left, bottom, right, top] in the file's own coordinate system, or None."""
    if points:
        xs, ys = [point.x for point in points], [point.y for point in points]
    else:
        ends = [(0, 0), (dataset.width, 0), (0, dataset.height), (dataset.width, dataset.height)]
        xs, ys = zip(*(dataset.transform @ end for end in ends))
    corners = [min(xs), min(ys), max(xs), max(ys)]
    return corners if all(math.isfinite(value) for value in corners) else None


def _wgs84_bbox(crs, corners):
    """[west, south, east, north], with west past east across the antimeridian, or None if unknown."""
    if crs is None or corners is None:
        return None
    try:
        transformer = Transformer.from_crs(crs, _WGS84, always_xy=True)
        # Edges curve between systems, so points along them are converted and not only the corners.
        west, south, east, north = transformer.transform_bounds(*corners, densify_pts=21)
    except ProjError:
        return None
    if not all(math.isfinite(value) for value in (west, south, east, north)):
        return None
    if south < -90.000001 or north > 90.000001 or south > north:
        return None
    if east - west >= 360:
        west, east = -180.0, 180.0
    west, east = _longitude(west), _longitude(east)
    return [round(value, 7) for value in (west, max(south, -90.0), east, min(north, 90.0))]


def _longitude(value):
    return value if -180 <= value <= 180 else (value + 180) % 360 - 180


def _unit(crs):
    if crs is None or not crs.axis_info:
        return None
    return crs.axis_info[0].unit_name


def render_preview(path, max_edge=PREVIEW_MAX_EDGE, opener=None):
    """A small picture of a raster, scaled from the range of its values, or None when it has none.

    Reads the smallest overview that is large enough, or every nth pixel when there are none. Pixels
    with no data are transparent. The picture is in the file's own orientation, not on a map.
    ``opener`` reads a stored file, as in read_geotiff.
    """
    try:
        with rasterio.Env(**_GDAL_OPTIONS), rasterio.open(path, driver="GTiff", opener=opener) as dataset:
            return _render(dataset, max_edge)
    except RasterioError:
        return None  # The header can be read and the pixels can't.


def _render(dataset, max_edge):
    kind = np.dtype(dataset.dtypes[0])
    if kind.kind not in "uif" or _block_bytes(dataset, kind) > MAX_BLOCK_BYTES:
        return None
    scale = min(1, max_edge / max(dataset.width, dataset.height))
    shape = (max(1, round(dataset.height * scale)), max(1, round(dataset.width * scale)))
    colours = {colour.name: index for index, colour in reversed(list(enumerate(dataset.colorinterp, start=1)))}
    if "palette" in colours:
        return _render_palette(dataset, shape)

    if {"red", "green", "blue"} <= set(colours):
        bands = [colours["red"], colours["green"], colours["blue"]]
    else:
        values = [index for index, colour in enumerate(dataset.colorinterp, start=1) if colour.name != "alpha"]
        bands = values[:3] if len(values) >= 3 else values[:1]
    if not bands:
        return None
    pixels = dataset.read(bands, out_shape=(len(bands), *shape)).astype("float64")
    shown = (dataset.dataset_mask(out_shape=shape) > 0) & np.isfinite(pixels).all(axis=0)
    if not shown.any():
        return None

    # 8-bit red, green and blue are a picture already. Anything else is stretched from its own range.
    is_picture = kind == np.uint8 and len(bands) == 3
    low, high, layers = [], [], []
    for layer in pixels:
        bottom, top = (0.0, 255.0) if is_picture else map(float, np.percentile(layer[shown], _STRETCH_PERCENTILES))
        low.append(bottom)
        high.append(top)
        span = top - bottom
        level = (layer - bottom) / span * 255 if span > 0 else np.full(shape, 128.0)
        layers.append(np.where(shown, np.clip(level, 0, 255), 0).astype("uint8"))
    layers = layers * 3 if len(layers) == 1 else layers
    return RasterPreview(
        _png(np.dstack([*layers, np.where(shown, 255, 0).astype("uint8")])),
        bands, None if is_picture else low, None if is_picture else high,
    )


def _render_palette(dataset, shape):
    """A band of class numbers with a colour for each, as land cover is stored."""
    try:
        palette = dataset.colormap(1)
    except ValueError:
        return None
    classes = dataset.read(1, out_shape=shape)
    table = np.zeros((max(palette) + 1, 4), dtype="uint8")
    for number, colour in palette.items():
        table[number] = colour
    picture = table[np.clip(classes, 0, len(table) - 1)]
    picture[dataset.dataset_mask(out_shape=shape) == 0, 3] = 0
    return RasterPreview(_png(picture), [1], None, None)


def _block_bytes(dataset, kind):
    height, width = dataset.block_shapes[0]
    interleaved = dataset.count if dataset.tags(ns="IMAGE_STRUCTURE").get("INTERLEAVE") == "PIXEL" else 1
    return height * width * kind.itemsize * interleaved


def _png(rgba):
    picture = Image.fromarray(rgba, "RGBA")
    if rgba[..., 3].min() == 255:
        picture = picture.convert("RGB")
    output = io.BytesIO()
    picture.save(output, "PNG", optimize=False)
    return output.getvalue()


def preview_document_metadata(preview):
    """How the preview was drawn, so a later drawing of the same raster can use the same scale."""
    return {"raster_render_bands": preview.bands, "raster_render_low": preview.low, "raster_render_high": preview.high}


def geotiff_document_metadata(details, size_bytes):
    """The document-record fields for a georeferenced raster.

    geo_bbox, geo_crs, geo_source_format and geo_source_crs are the fields every map file has.
    """
    return {
        "geo_source_format": GEOTIFF_SOURCE_FORMAT,
        "geo_source_crs": details["crs"],
        "geo_crs": "EPSG:4326",
        "geo_bbox": details["bbox"],
        "raster_file_size": size_bytes,
        "raster_width": details["width"],
        "raster_height": details["height"],
        "raster_band_count": details["band_count"],
        "raster_bands": details["bands"],
        "raster_dtype": details["dtype"],
        "raster_nodata": details["nodata"],
        "raster_pixel_size": details["pixel_size"],
        "raster_pixel_unit": details["pixel_unit"],
        "raster_is_tiled": details["tiled"],
        "raster_overviews": details["overviews"],
        "raster_is_cog": details["is_cog"],
        "raster_is_bigtiff": details["is_bigtiff"],
        "raster_compression": details["compression"],
        "raster_acquired_at": details["acquired_at"],
        "raster_file_date": details["file_date"],
    }


def _size_text(size_bytes):
    for unit, divisor in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if size_bytes >= divisor:
            return f"{size_bytes / divisor:.1f} {unit}"
    return f"{size_bytes} bytes"


def _band_line(band):
    parts = [f"Band {band['band']}"]
    if band["description"]:
        parts.append(band["description"])
    if band["colour"] not in ("undefined", "gray"):
        parts.append(f"shown as {band['colour']}")
    if band["minimum"] is not None and band["maximum"] is not None:
        parts.append(f"values {band['minimum']:g} to {band['maximum']:g}")
    return ", ".join(parts)


def build_geotiff_summary(details, file_name, size_bytes, preview=None):
    """The one index record for a raster: what it is and where, in words a search can match.

    Only facts the file states. A place name is never worked out from the coordinates.
    """
    lines = [
        f"GeoTIFF raster file: {file_name}",
        "Georeferenced raster data (imagery, elevation or other gridded values), not text.",
        f"Size: {details['width']} by {details['height']} pixels, {_size_text(size_bytes)}",
        f"Source coordinate system: {details['crs'] or 'not stated in a form that can be read'}",
    ]
    if details["bbox"]:
        west, south, east, north = details["bbox"]
        lines.append(f"Bounding box in WGS 84 [west, south, east, north]: [{west}, {south}, {east}, {north}]")
        if west > east:
            lines.append("The bounding box crosses the 180th meridian.")
        else:
            lines.append(
                f"Center in WGS 84 [longitude, latitude]: [{round((west + east) / 2, 6)}, {round((south + north) / 2, 6)}]"
            )
    else:
        lines.append("Its position on the earth can't be worked out from the file.")
    if details["placed_by_points"]:
        lines.append("It is placed by ground control points, so its bounding box is approximate.")
    if details["pixel_size"]:
        across, down = details["pixel_size"]
        unit = f" {details['pixel_unit']}" if details["pixel_unit"] else ""
        lines.append(f"Pixel size (resolution): {across:.6g} by {down:.6g}{unit}")
    lines.append(f"Bands: {details['band_count']}, data type {details['dtype']}")
    lines.extend(_band_line(band) for band in details["bands"])
    unlisted = details["band_count"] - len(details["bands"])
    if unlisted > 0:
        lines.append(f"and {unlisted} more bands")
    if preview is not None and preview.low:
        ranges = ", ".join(
            f"band {band} {low:.6g} to {high:.6g}" for band, low, high in zip(preview.bands, preview.low, preview.high)
        )
        lines.append(f"Range of most values, from a sample of the pixels: {ranges}")
    if details["nodata"] is not None:
        lines.append(f"No-data value: {details['nodata']}")
    if details["acquired_at"]:
        lines.append(f"Acquired: {details['acquired_at']}")
    if details["file_date"]:
        lines.append(f"Date recorded in the file: {details['file_date']}")
    return "\n".join(lines)
