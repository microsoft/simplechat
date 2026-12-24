# raster_layer_stub.py
"""A stand-in for functions_raster_layers, for tests of map modules that load without the document store.

Version: 1.0.480
Implemented in: 1.0.468

Uploaded rasters have their own tests in test_geotiff_map_layers.py.
"""

import types


class RasterLayerError(ValueError):
    """Stands in for the refusal an uploaded raster gives."""

    public_message, error_type = "", ""


def _not_here(*_args, **_kwargs):
    raise AssertionError("This test has no uploaded raster.")


def raster_layers_stub():
    module = types.ModuleType("functions_raster_layers")
    module.RasterLayerError = RasterLayerError
    module.is_raster_reference = lambda reference: isinstance(reference, dict) and "document_id" in reference
    module.raster_layer = module.open_layer_raster = module.raster_values = module.raster_statistics = _not_here
    # The people who can open the file behind an uploaded raster's layer.
    module.readers = set()
    module.may_read_layer_file = lambda _source, user_id: user_id in module.readers
    return module
