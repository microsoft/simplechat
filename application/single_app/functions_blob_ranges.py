# functions_blob_ranges.py
"""Reads parts of a stored file without downloading it.

``BlobRangeOpener`` is what rasterio takes as ``opener=``. rasterio then asks for the byte ranges it
needs, a few megabytes for the header of a raster of any size, and each becomes a ranged read made by
the application's own storage client. The native library never holds a storage address or credential.

A plain file object given to ``rasterio.open`` is read whole before anything is returned, so that
form must not be used for a stored file.
"""

import io
from collections import OrderedDict

from azure.core import MatchConditions

RANGE_BYTES = 1024 * 1024
MAX_CACHED_RANGES = 32


class BlobRangeBudgetError(OSError):
    """Reading stopped because it had already transferred as much as it was allowed."""


class BlobRangeOpener:
    """Opens one blob, at one version, for reading in ranges.

    ``max_transfer_bytes`` bounds the bytes fetched by everything this opener opens. A file that
    changes while it is read fails instead of being read half in each version.
    """

    def __init__(self, blob_client, max_transfer_bytes=None):
        properties = blob_client.get_blob_properties()
        self.size_bytes = properties.size
        self.fetched_bytes = 0
        self._etag = properties.etag
        self._client = blob_client
        self._max_transfer_bytes = max_transfer_bytes
        self._modified = int(properties.last_modified.timestamp()) if properties.last_modified else 0

    def fetch(self, offset, length):
        if self._max_transfer_bytes is not None and self.fetched_bytes + length > self._max_transfer_bytes:
            raise BlobRangeBudgetError("The file needs more reading than is allowed here.")
        content = self._client.download_blob(
            offset=offset, length=length, etag=self._etag, match_condition=MatchConditions.IfNotModified,
        ).readall()
        self.fetched_bytes += len(content)
        return content

    # What rasterio calls. The path is a label: this opener only ever reads its own blob.
    def open(self, _path, mode="rb", **_options):
        if mode not in ("r", "rb"):
            raise OSError("A stored file is read only.")
        return _RangeReader(self)

    def isfile(self, _path):
        return True

    def isdir(self, _path):
        return False

    def ls(self, _path):
        return []

    def mtime(self, _path):
        return self._modified

    def size(self, _path):
        return self.size_bytes


class _RangeReader(io.RawIOBase):
    def __init__(self, source):
        super().__init__()
        self._source = source
        self._position = 0
        self._ranges = OrderedDict()

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._position

    def seek(self, offset, whence=io.SEEK_SET):
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._position, io.SEEK_END: self._source.size_bytes}[whence]
        if base + offset < 0:
            raise ValueError("A position can't be before the start of the file.")
        self._position = base + offset
        return self._position

    def _range(self, index):
        if index in self._ranges:
            self._ranges.move_to_end(index)
            return self._ranges[index]
        start = index * RANGE_BYTES
        content = self._source.fetch(start, min(RANGE_BYTES, self._source.size_bytes - start))
        self._ranges[index] = content
        if len(self._ranges) > MAX_CACHED_RANGES:
            self._ranges.popitem(last=False)
        return content

    def read(self, size=-1):
        remaining = max(0, self._source.size_bytes - self._position)
        wanted = remaining if size is None or size < 0 else min(size, remaining)
        parts = []
        while wanted > 0:
            index, start = divmod(self._position, RANGE_BYTES)
            part = self._range(index)[start:start + wanted]
            if not part:
                raise OSError("The stored file ended early.")
            parts.append(part)
            self._position += len(part)
            wanted -= len(part)
        return b"".join(parts)

    def readinto(self, buffer):
        content = self.read(len(buffer))
        buffer[:len(content)] = content
        return len(content)
