# test_docs_capability_slides.py
"""
Regression coverage for the presentation slide record and its absence from docs pages.
Version: 1.0.134
Implemented in: 0.261.398
Updated in: 1.0.134

The repository keeps screenshots of the approved customer presentation as a
record: their source and fingerprints in capability_slides.yml, their image
details in media.yml. Since the docs redesign, reader pages use application
screenshots, videos, and diagrams drawn in the site's style instead, so this
test checks the record stays complete and that no page or feature entry asks
for a slide. Set SIMPLECHAT_DOCS_SITE_ROOT to the real Jekyll output for
built-page checks.
"""

import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

from PIL import Image
import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
DATA = DOCS / "_data"
NEW_FEATURES = {
    "saved-prompts",
    "workflows",
    "document-analysis",
    "generated-deliverables",
    "workspace-scope-lock",
    "conversation-details",
    "message-details",
}
RAW_BLOCK = re.compile(r"{%-?\s*raw\s*-?%}.*?{%-?\s*endraw\s*-?%}", re.DOTALL)


def load_yaml(path):
    with path.open(encoding="utf-8") as source:
        return yaml.safe_load(source)


def included_slides():
    manifest = load_yaml(DATA / "capability_slides.yml")
    return [row for row in manifest["slides"] if row["disposition"] == "included"]


def built_root():
    value = os.getenv("SIMPLECHAT_DOCS_SITE_ROOT")
    if not value:
        pytest.skip("Set SIMPLECHAT_DOCS_SITE_ROOT to validate actual Jekyll output.")
    path = Path(value)
    if not (path / "index.html").is_file():
        raise AssertionError(f"The configured docs build is missing: {path}")
    return path


def route_file(root, route):
    return root.joinpath(*route.strip("/").split("/"), "index.html")


def literal_media_ids(source):
    """Return the media IDs a page's executable Liquid asks for."""
    executable = RAW_BLOCK.sub("", source)
    includes = re.findall(r"{%\s*include\s+media\.html\b(.*?)%}", executable, re.DOTALL)
    identifiers = []
    for include in includes:
        match = re.search(r'\bid="([^"]+)"', include)
        if match:
            identifiers.append(match.group(1))
    return set(identifiers)


def source_pages():
    """Yield (relative path, source) for every published Markdown page."""
    for path in sorted(DOCS.rglob("*.md")):
        relative = path.relative_to(DOCS).as_posix()
        if relative.startswith(("_", "explanation/features/", "explanation/fixes/")):
            continue
        yield relative, path.read_text(encoding="utf-8")


def nav_section_title(url):
    """Return the title of the navigation section whose prefixes contain url."""
    sections = load_yaml(DATA / "nav_sections.yml")
    best = None
    for section in sections:
        for prefix in section.get("prefixes", []):
            if url.startswith(prefix) and (best is None or len(prefix) > best[0]):
                best = (len(prefix), section["title"])
    assert best, f"No navigation section covers {url}"
    return best[1]


class RenderedImages(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.sources = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "img":
            self.sources.append(values.get("src", ""))
        elif tag == "button" and values.get("data-docs-media-src"):
            self.sources.append(values["data-docs-media-src"])


def test_every_presentation_slide_has_an_explicit_disposition():
    manifest = load_yaml(DATA / "capability_slides.yml")
    source = manifest["presentation"]
    rows = manifest["slides"]
    numbers = [row["number"] for row in rows]
    included = [row for row in rows if row["disposition"] == "included"]
    omitted = [row for row in rows if row["disposition"] == "omitted"]
    serialized = json.dumps(manifest)

    assert sorted(numbers) == list(range(1, 71))
    assert len(set(numbers)) == len(numbers)
    assert source["slide_count"] == 70
    assert len(included) == 52 and len(omitted) == 18
    assert source["filename"].endswith(".pptx")
    assert re.fullmatch(r"[a-f0-9]{64}", source["sha256"])
    assert re.fullmatch(r"\d+\.\d+\.\d+", source["capability_snapshot"])
    assert not re.search(r"\b[A-Za-z]:[\\/]|session-state|\.copilot", serialized)
    for row in omitted:
        assert row["reason"].strip(), f"Slide {row['number']} has no exclusion reason."


def test_full_slide_pngs_match_the_approved_fingerprints_and_dimensions():
    rows = included_slides()
    media = load_yaml(DATA / "media.yml")
    expected_files = set()
    for row in rows:
        entry = media[row["media_id"]]
        relative = row["file"]
        path = DOCS / "images" / relative
        fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()
        with Image.open(path) as image:
            dimensions = image.size
            image_format = image.format
            image.verify()
        expected_files.add(path.name)
        assert re.fullmatch(r"slides/[a-z0-9]+(?:-[a-z0-9]+)*\.png", relative)
        assert entry["type"] == "image" and entry["group"] == "presentation-slides"
        assert entry["file"] == relative
        assert dimensions == (1600, 900) and image_format == "PNG"
        assert (entry["width"], entry["height"]) == dimensions
        assert fingerprint == row["sha256"], f"Altered slide screenshot: {relative}"
        assert len(entry["alt"].strip()) >= 40
        assert "Full presentation slide:" in entry["caption"]
    actual_files = {path.name for path in (DOCS / "images" / "slides").glob("*.png")}
    assert actual_files == expected_files


def test_no_page_or_feature_asks_for_a_presentation_slide():
    media = load_yaml(DATA / "media.yml")
    slide_ids = {key for key, entry in media.items() if entry.get("group") == "presentation-slides"}
    offenders = []
    for relative, source in source_pages():
        asked = literal_media_ids(source) & slide_ids
        if asked:
            offenders.append(f"{relative}: {', '.join(sorted(asked))}")
        if "images/slides/" in RAW_BLOCK.sub("", source).replace("docs/images/slides/", ""):
            offenders.append(f"{relative}: links an image under images/slides/")
    features = load_yaml(DATA / "features.yml")
    for slug, feature in features.items():
        for section in feature.get("visual_sections", []) or []:
            if str(section.get("media_id", "")).startswith("slide-"):
                offenders.append(f"features.yml {slug}: {section['media_id']}")
    assert not offenders, "Docs pages must not show presentation slides:\n" + "\n".join(offenders)


def test_feature_stubs_are_complete_and_regeneration_safe():
    features = load_yaml(DATA / "features.yml")
    stubs = {path.stem for path in (DOCS / "_features").glob("*.md")}
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "generate_feature_pages.py"), "--check"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    assert NEW_FEATURES.issubset(features)
    assert stubs == set(features)
    assert result.returncode == 0, result.stdout + result.stderr


def test_built_pages_show_no_presentation_slides():
    root = built_root()
    offenders = []
    for path in sorted(root.rglob("index.html")):
        page = RenderedImages()
        page.feed(path.read_text(encoding="utf-8"))
        for source in page.sources:
            if "/images/slides/" in urlsplit(source).path:
                offenders.append(f"{path.relative_to(root).as_posix()}: {source}")
    assert not offenders, "Built pages show presentation slides:\n" + "\n".join(offenders)


def test_built_search_indexes_feature_explanations_not_only_page_stubs():
    root = built_root()
    features = load_yaml(DATA / "features.yml")
    config = load_yaml(DOCS / "_config.yml")
    index = json.loads((root / "search-index.json").read_text(encoding="utf-8"))
    base = config.get("baseurl", "").rstrip("/")
    entries = {item["url"]: item for item in index}
    expected_section = nav_section_title("/features/")
    for slug, feature in features.items():
        url = f"{base}/features/{slug}/"
        assert route_file(root, f"/features/{slug}/").is_file(), f"Missing route: {url}"
        assert url in entries, f"Feature missing from built search: {url}"
        item = entries[url]
        assert item["title"] == feature["name"]
        assert item["section"] == expected_section
        assert item["description"].strip()
        assert item["body"].strip()
        sections = feature.get("visual_sections", [])
        if sections:
            heading = sections[0]["heading"]
            normalized = re.sub(r"\s+", " ", item["body"])
            assert heading in normalized, f"Visual explanation omitted from search: {url}"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
