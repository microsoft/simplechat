# functions_coordinate_systems.py
"""Naming the coordinate system of a map file that doesn't declare one.

Coordinates without a system could be anywhere on Earth, so the application never guesses. The
document waits, a person picks from the EPSG catalogue that comes with PROJ, and the file is read
again with that choice. This module holds the rules and the catalogue; it reads no document store.
"""

import math
from functools import lru_cache

from pyproj import Transformer
from pyproj.database import query_crs_info
from pyproj.enums import PJType
from pyproj.exceptions import ProjError

# functions_geospatial_convert also turns off PROJ's network access when it is imported.
from functions_document_status import (
    COORDINATE_SYSTEM_NEEDED_STATUS,
    is_document_processing_complete,
    is_document_processing_failure,
    is_document_waiting_for_input,
)
from functions_geospatial_convert import WGS84
from functions_workspace_artifacts import is_artifact_document
from public_errors import PublicValueError


SET_COORDINATE_SYSTEM_OPERATION = "set_coordinate_system"
CRS_NEEDED = "needed"
CRS_ASSIGNED = "assigned"
MAX_RESULTS = 25
MAX_QUERY_CHARACTERS = 100
MAX_HELD_LAYERS = 20

# Shown before anything is typed: the systems most often behind a file that names none.
_COMMON_CODES = ("4326", "3857", "4269", "4267", "4258")
# Results on current, widely used datums come first.
_DATUM_ORDER = ("WGS 84", "NAD83(2011)", "NAD83", "ETRS89", "NAD27")


class DocumentWaitingError(Exception):
    """Processing stopped because the document needs a person. ``fields`` go on its record."""

    def __init__(self, fields):
        super().__init__(fields["status"])
        self.fields = fields


def coordinate_system_hold(error):
    """The hold for a ``CoordinateSystemNeededError``."""
    return DocumentWaitingError({
        "status": COORDINATE_SYSTEM_NEEDED_STATUS,
        "percentage_complete": 0,
        "num_chunks": 0,
        "number_of_pages": 0,
        "geo_crs_state": CRS_NEEDED,
        "geo_crs_note": error.note,
        # A refused choice doesn't say these again, and an update keeps what None leaves out.
        "geo_crs_extent": error.extent,
        "geo_crs_layers": [str(layer)[:100] for layer in error.layers if layer][:MAX_HELD_LAYERS] or None,
    })


def assigned_coordinate_system_fields(assigned):
    """The fields a processed map file gets, whether or not a person named its system."""
    return {"geo_crs_state": CRS_ASSIGNED if assigned else "", "geo_crs_note": ""}


def coordinate_system_can_be_chosen(document):
    """Whether a person may name this document's system, or name another one than they did before.

    Never for a file that declares its own, for an item that isn't a file, or while it is processed.
    """
    if is_artifact_document(document) or document.get("is_current_version") is False:
        return False
    if document.get("geo_crs_state") not in {CRS_NEEDED, CRS_ASSIGNED} or not document.get("blob_path"):
        return False
    status = document.get("status")
    return (
        is_document_waiting_for_input(status) or is_document_processing_complete(status)
        or is_document_processing_failure(status)
    )


@lru_cache(maxsize=1)
def _catalogue():
    """Current projected and two-dimensional geographic EPSG systems, by code."""
    systems = {}
    for info in query_crs_info(auth_name="EPSG", pj_types=[PJType.PROJECTED_CRS, PJType.GEOGRAPHIC_2D_CRS]):
        area = info.area_of_use
        systems[info.code] = {
            "code": f"EPSG:{info.code}",
            "name": info.name,
            "kind": "projected" if info.type is PJType.PROJECTED_CRS else "geographic",
            "area": area.name if area else "",
            "area_bounds": [area.west, area.south, area.east, area.north] if area else None,
        }
    return systems


def _bare_code(value):
    return str(value or "").strip().upper().removeprefix("EPSG:").strip()


def find_coordinate_system(code):
    """The catalogue entry for an EPSG code, or a refusal the person can act on."""
    bare = _bare_code(code)
    entry = _catalogue().get(bare) if bare.isascii() and bare.isdigit() else None
    if entry is None:
        raise PublicValueError("Choose a coordinate system from the list.")
    return entry


def search_coordinate_systems(query):
    """Systems whose code, name or area holds every word of the query, best match first."""
    text = " ".join(str(query or "").split())[:MAX_QUERY_CHARACTERS]
    systems = _catalogue()
    if not text:
        return [systems[code] for code in _COMMON_CODES if code in systems]
    code = _bare_code(text)
    words = text.casefold().split()
    ranked = []
    for bare, entry in systems.items():
        name = entry["name"].casefold()
        if bare == code:
            ranked.append(((0,), entry))
            continue
        in_name = all(word in name for word in words)
        if not in_name and not all(word in f"{name} {entry['area'].casefold()} epsg:{bare}" for word in words):
            continue
        datum = entry["name"].split(" / ")[0]
        order = _DATUM_ORDER.index(datum) if datum in _DATUM_ORDER else len(_DATUM_ORDER)
        ranked.append(((1 if in_name else 2, order, len(name), int(bare)), entry))
    ranked.sort(key=lambda item: item[0])
    return [entry for _rank, entry in ranked[:MAX_RESULTS]]


def place_extent(code, extent):
    """Where a file's raw coordinates land in a system, so a person sees it before they choose.

    ``bounds`` is [west, south, east, north] in WGS 84, or None when the numbers have no position in
    the system. ``inside_area`` says whether that touches the area the system is meant for.
    """
    entry = find_coordinate_system(code)
    if (
        not isinstance(extent, list) or len(extent) != 4
        or not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in extent)
        or not all(math.isfinite(value) for value in extent) or extent[0] > extent[2] or extent[1] > extent[3]
    ):
        raise PublicValueError("extent must be four numbers: min x, min y, max x, max y.")
    bounds = None
    try:
        placed = Transformer.from_crs(entry["code"], WGS84, always_xy=True).transform_bounds(*extent)
        if all(math.isfinite(value) for value in placed) and _on_earth(placed):
            bounds = [round(value, 6) for value in placed]
    except (ProjError, OverflowError):
        bounds = None
    return {
        "system": entry,
        "bounds": bounds,
        "inside_area": _overlap(bounds, entry["area_bounds"]) if bounds and entry["area_bounds"] else None,
    }


def _on_earth(bounds):
    return -180 <= bounds[0] <= 180 and -180 <= bounds[2] <= 180 and -90 <= bounds[1] <= bounds[3] <= 90


def _overlap(first, second):
    """Whether two [west, south, east, north] boxes touch. West past east crosses the date line."""
    def spans(box):
        west, _south, east, _north = box
        return [(west, east)] if west <= east else [(west, 180), (-180, east)]

    return first[1] <= second[3] and second[1] <= first[3] and any(
        a[0] <= b[1] and b[0] <= a[1] for a in spans(first) for b in spans(second)
    )
