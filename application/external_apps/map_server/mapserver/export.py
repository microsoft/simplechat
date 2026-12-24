# export.py
"""A map's features as a file for other tools: GeoJSON (RFC 7946) or KML 2.2.

Both formats carry what the map says about each feature and leave out who added it. They hold no link
that a tool would open by itself: no photo, icon, overlay or network link. What is left out of a file is
named in it, so nobody takes it for the whole map.
"""

import html
import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple
from xml.etree import ElementTree

from . import __version__


EXPORT_MEDIA_TYPES = {"geojson": "application/geo+json", "kml": "application/vnd.google-earth.kml+xml"}
KML_NAMESPACE = "http://www.opengis.net/kml/2.2"

# The names a feature's own facts have in a file. A labelled field that uses one of them is renamed.
FACT_NAMES = (
    "id", "label", "category", "description", "observed_at", "phase_id", "phase", "status",
    "source_system", "source_record_id", "source_url",
)

# Characters XML 1.0 cannot hold in any form.
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_HEX_COLOR = re.compile(r"#([0-9a-fA-F]{6})([0-9a-fA-F]{2})?")
_SHORT_HEX_COLOR = re.compile(r"#([0-9a-fA-F])([0-9a-fA-F])([0-9a-fA-F])")
_RGB_COLOR = re.compile(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*([0-9.]+)\s*)?\)")


def file_stem(title: str, version: int) -> str:
    """A name any file system takes, such as ``Harbour-survey-v12``."""
    words = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-")[:60].strip("-")
    return f"{words or 'map'}-v{version}"


def feature_properties(feature: Dict[str, Any], phase: Dict[str, Any]) -> Dict[str, Any]:
    """A feature's facts, then its labelled fields under their own labels. An unknown fact is left out."""
    source = feature.get("source") or {}
    facts = {
        "id": feature["id"],
        "label": feature["label"],
        "category": feature.get("category"),
        "description": feature.get("description"),
        "observed_at": feature.get("observed_at"),
        "phase_id": feature["phase_id"],
        "phase": phase.get("name"),
        "status": feature["status"],
        "source_system": source.get("system"),
        "source_record_id": source.get("record_id"),
        "source_url": source.get("url"),
    }
    properties = {name: value for name, value in facts.items() if value not in (None, "")}
    for field in feature.get("fields") or []:
        name = f"field: {field['label']}" if field["label"] in FACT_NAMES else field["label"]
        unique, count = name, 1
        while unique in properties:
            count += 1
            unique = f"{name} ({count})"
        properties[unique] = field["value"]
    return properties


def about_text(about: Dict[str, Any]) -> str:
    """One line on what the file is and what it leaves out."""
    parts = [f"Exported from version {about['version']} of the map on {about['exported_at']}."]
    if about["phases"]:
        parts.append(f"Only these phases: {', '.join(about['phases'])}.")
    if about["includes_retracted"]:
        parts.append("Retracted features are included and marked.")
    if about["left_out_layers"]:
        parts.append(f"Layers left out: {', '.join(about['left_out_layers'])}.")
    if about["left_out_photos"]:
        parts.append(f"Photos left out: {about['left_out_photos']}.")
    return " ".join(parts)


def to_geojson(features: Sequence[Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]], about: Dict[str, Any]) -> bytes:
    """``features`` are ``(feature, phase, drawn)``, where ``drawn`` holds the colours the map shows."""
    document = {
        "type": "FeatureCollection",
        "name": about["title"],
        # A foreign member, which RFC 7946 allows and other tools ignore.
        "simplechat": {**about, "note": about_text(about), "map_server": __version__},
        "features": [
            {
                "type": "Feature",
                "id": feature["id"],
                "geometry": feature["geometry"],
                "properties": feature_properties(feature, phase),
            }
            for feature, phase, _drawn in features
        ],
    }
    return json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def kml_color(value: Any, fallback: str) -> str:
    """A CSS colour as KML writes it: alpha, blue, green, red."""
    text = str(value or "").strip()
    match = _SHORT_HEX_COLOR.fullmatch(text)
    if match:
        text = "#" + "".join(part * 2 for part in match.groups())
    match = _HEX_COLOR.fullmatch(text)
    if match:
        red, green, blue = match[1][:2], match[1][2:4], match[1][4:]
        return f"{match[2] or 'ff'}{blue}{green}{red}".lower()
    match = _RGB_COLOR.fullmatch(text)
    if match and all(int(part) <= 255 for part in match.groups()[:3]):
        try:
            alpha = 1.0 if match[4] is None else min(max(float(match[4]), 0.0), 1.0)
        except ValueError:
            return fallback
        red, green, blue = (int(part) for part in match.groups()[:3])
        return f"{round(alpha * 255):02x}{blue:02x}{green:02x}{red:02x}"
    return fallback


def _text(value: Any) -> str:
    return _NOT_XML.sub("", str(value))


def _add(parent: ElementTree.Element, name: str, text: Optional[str] = None) -> ElementTree.Element:
    element = ElementTree.SubElement(parent, name)
    if text is not None:
        element.text = _text(text)
    return element


def _positions(coordinates: Sequence[Sequence[float]]) -> str:
    return " ".join(f"{position[0]},{position[1]}" for position in coordinates)


def _add_geometry(placemark: ElementTree.Element, geometry: Dict[str, Any]) -> None:
    kind, coordinates = geometry["type"], geometry["coordinates"]
    if kind == "Point":
        _add(_add(placemark, "Point"), "coordinates", _positions([coordinates]))
    elif kind == "LineString":
        line = _add(placemark, "LineString")
        _add(line, "tessellate", "1")
        _add(line, "coordinates", _positions(coordinates))
    else:
        polygon = _add(placemark, "Polygon")
        _add(polygon, "tessellate", "1")
        for index, ring in enumerate(coordinates):
            boundary = _add(polygon, "outerBoundaryIs" if index == 0 else "innerBoundaryIs")
            _add(_add(boundary, "LinearRing"), "coordinates", _positions(ring))


def _add_style(placemark: ElementTree.Element, drawn: Dict[str, Any]) -> None:
    style = _add(placemark, "Style")
    if "latitude" in drawn:
        _add(_add(style, "IconStyle"), "color", kml_color(drawn.get("color"), "fffd6e0d"))
    else:
        line = _add(style, "LineStyle")
        _add(line, "color", kml_color(drawn.get("stroke_color"), "fffd6e0d"))
        _add(line, "width", str(drawn.get("line_width") or 2))
        if "fill_color" in drawn:
            _add(_add(style, "PolyStyle"), "color", kml_color(drawn.get("fill_color"), "33fd6e0d"))
    # The balloon shows the description and nothing else. A tool draws a balloon as HTML, so the
    # description is written as HTML text and the raw values below never reach one.
    _add(_add(style, "BalloonStyle"), "text", "$[description]")


def _balloon(properties: Dict[str, Any]) -> str:
    """The description a tool shows for a feature, as HTML in which every value is only text."""
    lines = [f"<b>{html.escape(str(properties['label']))}</b>"]
    if properties.get("description"):
        lines.append(html.escape(str(properties["description"])).replace("\n", "<br/>"))
    lines.extend(
        f"{html.escape(str(name))}: {html.escape(str(value))}"
        for name, value in properties.items() if name not in ("label", "description", "id", "phase_id")
    )
    return "<br/>".join(lines)


def to_kml(features: Sequence[Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]], about: Dict[str, Any]) -> bytes:
    """One folder for each phase, in the order the map has them."""
    root = ElementTree.Element("kml", {"xmlns": KML_NAMESPACE})
    document = _add(root, "Document")
    _add(document, "name", about["title"])
    _add(document, "description", html.escape(about_text(about)))
    folders: Dict[str, ElementTree.Element] = {}
    for feature, phase, drawn in features:
        folder = folders.get(feature["phase_id"])
        if folder is None:
            folder = folders[feature["phase_id"]] = _add(document, "Folder")
            _add(folder, "name", phase.get("name") or feature["phase_id"])
        properties = feature_properties(feature, phase)
        placemark = _add(folder, "Placemark")
        _add(placemark, "name", feature["label"])
        _add(placemark, "description", _balloon(properties))
        if feature.get("observed_at"):
            _add(_add(placemark, "TimeStamp"), "when", feature["observed_at"])
        _add_style(placemark, drawn)
        extended = _add(placemark, "ExtendedData")
        for name, value in properties.items():
            data = _add(extended, "Data")
            data.set("name", _text(name))
            _add(data, "value", value)
        _add_geometry(placemark, feature["geometry"])
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)


def write_export(
    file_format: str, features: List[Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]], about: Dict[str, Any],
) -> bytes:
    return (to_geojson if file_format == "geojson" else to_kml)(features, about)
