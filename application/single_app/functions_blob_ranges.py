# functions_blob_ranges.py
"""Reads parts of a stored file without downloading it.

``BlobRangeOpener`` is what rasterio takes as ``opener=``. rasterio then asks for the byte ranges it
needs, a few megabytes for the header of a raster of any size, and each becomes a ranged read made by
the application's own storage client. The native library never holds a storage address or credential.

A plain file object given to ``rasterio.open`` is read whole before anything is returned, so that
form must not be used for a stored file.
"""

import io
import threading
from collections import OrderedDict
from contextlib import contextmanager

from azure.core import MatchConditions

RANGE_BYTES = 1024 * 1024
MAX_CACHED_RANGES = 32


class BlobRangeBudgetError(OSError):
    """Reading stopped because it had already transferred as much as it was allowed."""


class BlobRangeError(OSError):
    """A part of the file could not be read from storage. The cause is the storage client's own error."""


class BlobRangeOpener:
    """Opens one blob, at one version, for reading in ranges.

    ``max_transfer_bytes`` bounds the bytes fetched by everything this opener opens. A file that changes
    while it is read fails instead of being read half in each version.

    An error can't pass through the native library: rasterio turns one raised in a read into a
    ``SystemError``. So a read that fails returns nothing, which the library reports as a short file, and
    the reason is kept. Do the reading inside ``with opener.reading():``, which raises that reason instead.

    Everything it opens shares the last ``cached_ranges`` ranges, so opening the file again costs nothing.
    It can be used from several threads at once.
    """

    def __init__(self, blob_client, max_transfer_bytes=None, cached_ranges=MAX_CACHED_RANGES):
        properties = blob_client.get_blob_properties()
        self.size_bytes = properties.size
        self.fetched_bytes = 0
        self._failure = None
        self._lock = threading.Lock()
        self._ranges = OrderedDict()
        self._cached_ranges = cached_ranges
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

    def range(self, index):
        """One whole range, from the ones kept or from storage."""
        with self._lock:
            if index in self._ranges:
                self._ranges.move_to_end(index)
                return self._ranges[index]
        start = index * RANGE_BYTES
        content = self.fetch(start, min(RANGE_BYTES, self.size_bytes - start))
        with self._lock:
            self._ranges[index] = content
            while len(self._ranges) > self._cached_ranges:
                self._ranges.popitem(last=False)
        return content

    @contextmanager
    def reading(self):
        """Raise why storage could not be read, whatever the native library made of it."""
        try:
            yield self
        except Exception:
            self._raise_failure()
            raise
        self._raise_failure()

    def _raise_failure(self):
        if isinstance(self._failure, OSError):
            raise self._failure
        if self._failure is not None:
            raise BlobRangeError("The stored file could not be read.") from self._failure

    def fail(self, error):
        self._failure = self._failure or error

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

    def read(self, size=-1):
        remaining = max(0, self._source.size_bytes - self._position)
        wanted = remaining if size is None or size < 0 else min(size, remaining)
        parts = []
        while wanted > 0:
            index, start = divmod(self._position, RANGE_BYTES)
            try:
                part = self._source.range(index)[start:start + wanted]
                if not part:
                    raise OSError("The stored file ended early.")
            except Exception as error:
                self._source.fail(error)
                return b""
            parts.append(part)
            self._position += len(part)
            wanted -= len(part)
        return b"".join(parts)

    def readinto(self, buffer):
        content = self.read(len(buffer))
        buffer[:len(content)] = content
        return len(content)
