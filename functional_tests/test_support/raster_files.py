# raster_files.py
"""Small TIFF files built in a test, georeferenced and not.

Version: 1.0.370
Implemented in: 1.0.370
"""

import struct

import numpy as np
import rasterio
from PIL import Image
from rasterio.transform import from_origin

UTM_12N = "EPSG:32612"
UTM_ORIGIN = (491000.0, 4509000.0)


def write_geotiff(path, *, width=60, height=40, bands=1, dtype="float32", crs=UTM_12N, transform=None,
                  pixel=10.0, descriptions=(), tags=None, imagery_tags=None, overviews=(), sparse=False, **profile):
    """A georeferenced TIFF. ``sparse`` writes no pixels, so a huge raster takes no disk."""
    transform = transform or from_origin(*UTM_ORIGIN, pixel, pixel)
    if sparse:
        profile["SPARSE_OK"] = True
    with rasterio.open(
        path, "w", driver="GTiff", width=width, height=height, count=bands, dtype=dtype, crs=crs,
        transform=transform, **profile,
    ) as dataset:
        if not sparse:
            values = np.linspace(0, 200, width * height).reshape(height, width).astype(dtype)
            for band in range(1, bands + 1):
                dataset.write(values, band)
        for band, description in enumerate(descriptions, start=1):
            dataset.set_band_description(band, description)
        if tags:
            dataset.update_tags(**tags)
        if imagery_tags:
            dataset.update_tags(ns="IMAGERY", **imagery_tags)
        if overviews:
            dataset.build_overviews(list(overviews))
    return path


def write_picture(path, size=(50, 40)):
    """A TIFF with no georeferencing."""
    Image.new("RGB", size, (10, 120, 200)).save(path, "TIFF")
    return path


def tiff_header(entries, *, order="<", big=False):
    """A TIFF that is only its first directory. ``entries`` holds (tag, kind, count, value)."""
    mark = b"II" if order == "<" else b"MM"
    if big:
        head = mark + struct.pack(order + "HHHQ", 43, 8, 0, 16)
        body = struct.pack(order + "Q", len(entries))
        # A value shorter than its field sits at the front of it.
        body += b"".join(
            struct.pack(order + "HHQI4x", *entry) for entry in entries
        )
        return head + body + bytes(8)
    head = mark + struct.pack(order + "HI", 42, 8)
    body = struct.pack(order + "H", len(entries))
    body += b"".join(struct.pack(order + "HHII", *entry) for entry in entries)
    return head + body + bytes(4)


def geotiff_header(width, height, bands=1, **options):
    """A directory that claims a georeferenced raster of this size and holds nothing else."""
    return tiff_header([
        (256, 4, 1, width), (257, 4, 1, height), (277, 4, 1, bands),
        (33550, 12, 3, 0), (33922, 12, 6, 0), (34735, 3, 4, 0),
    ], **options)
