#!/usr/bin/env python3
# test_docs_redesign_media_and_nav.py
"""
Functional test for the documentation site's videos, FAQ, scenarios, media worklist, and page titles.
Version: 1.0.140
Implemented in: 1.0.140

This test ensures that the redesigned documentation site never shows readers a
placeholder, that every video, video slot, FAQ question, and scenario points at
a page that exists, that videos open on YouTube instead of loading a player,
that the maintainers' screenshot worklist matches the page sources, and that
each page shows its title once: the layout draws it, so a page body never starts
with a top-level heading of its own. Set SIMPLECHAT_DOCS_SITE_ROOT to the real
Jekyll output for the built-page checks.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import pytest
import yaml

from test_docs_site_quality import url_exists


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
DATA = DOCS / "_data"
VIDEO_KINDS = {"overview", "how-to", "community-call"}
SCENARIO_SETUPS = {"user", "admin", "both"}
PLAYER_PATTERN = re.compile(
    r"<iframe|youtube\.com/embed|youtube-nocookie\.com|player\.vimeo\.com|youtube\.com/iframe_api",
    re.IGNORECASE,
)
PLANNED_TEXT = re.compile(r"Screenshot planned|Recording planned|Video coming soon", re.IGNORECASE)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
FRONT_MATTER = re.compile(r"---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)
UNPUBLISHED = ("_", "explanation/features/", "explanation/fixes/", "node_modules/", "vendor/")


def load_yaml(path):
    with path.open(encoding="utf-8") as source:
        return yaml.safe_load(source)


def check(condition, message):
    """Fail even when Python runs with -O, which strips assert statements."""
    if not condition:
        raise AssertionError(message)


def seconds(timestamp):
    """Convert "m:ss" or "h:mm:ss" to seconds."""
    total = 0
    for part in str(timestamp).split(":"):
        total = total * 60 + int(part)
    return total


def test_videos_are_complete_and_placed_on_real_pages():
    """Every published video has the fields its card needs and real pages to sit on."""
    print("Checking docs/_data/videos.yml...")
    videos = load_yaml(DATA / "videos.yml")
    ids = [video["id"] for video in videos]
    check(len(ids) == len(set(ids)), "A video is listed twice in videos.yml.")
    for video in videos:
        label = video.get("id", "?")
        check(re.fullmatch(r"[A-Za-z0-9_-]{11}", str(video.get("id", ""))), f"{label}: not a YouTube video id")
        check(str(video.get("title", "")).strip(), f"{label}: no title")
        check(video.get("kind") in VIDEO_KINDS, f"{label}: kind must be one of {sorted(VIDEO_KINDS)}")
        check(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(video.get("date", ""))), f"{label}: date must be YYYY-MM-DD")
        check(re.fullmatch(r"\d+:\d{2}(:\d{2})?", str(video.get("length", ""))), f"{label}: length must look like 3:38")
        check(str(video.get("summary", "")).strip(), f"{label}: no summary")
        length = seconds(video["length"])
        previous = -1
        for chapter in video.get("chapters") or []:
            at = seconds(chapter["at"])
            check(previous < at < length, f"{label}: chapter {chapter['at']} is out of order or past the end")
            check(str(chapter.get("title", "")).strip(), f"{label}: chapter {chapter['at']} has no title")
            previous = at
        for page in video.get("pages") or []:
            check(url_exists(page), f"{label}: page {page} does not exist")
    print(f"  {len(videos)} videos are complete.")
    return True


def test_video_slots_point_at_real_pages():
    """Every open video slot names a real page, once."""
    print("Checking docs/_data/video_slots.yml...")
    slots = load_yaml(DATA / "video_slots.yml")
    ids = [slot["id"] for slot in slots]
    pages = [slot["page"] for slot in slots]
    check(len(ids) == len(set(ids)), "A slot id is listed twice in video_slots.yml.")
    check(len(pages) == len(set(pages)), "A page has two video slots in video_slots.yml.")
    for slot in slots:
        check(url_exists(slot["page"]), f"{slot['id']}: page {slot['page']} does not exist")
        check(str(slot.get("topic", "")).strip(), f"{slot['id']}: no topic")
        check(str(slot.get("show", "")).strip(), f"{slot['id']}: no description of what to show")
    print(f"  {len(slots)} video slots point at real pages.")
    return True


def test_faq_questions_are_complete():
    """Every FAQ topic has a question file, and every question links real pages."""
    print("Checking the FAQ data...")
    topics = load_yaml(DATA / "faq_topics.yml")
    anchors = [topic["anchor"] for topic in topics]
    check(len(anchors) == len(set(anchors)), "Two FAQ topics share an anchor.")
    files = {path.stem for path in (DATA / "faq").glob("*.yml")}
    topic_ids = {topic["id"] for topic in topics}
    check(files == topic_ids, f"FAQ files and topics differ: {sorted(files ^ topic_ids)}")
    question_ids = []
    for topic in topics:
        for item in load_yaml(DATA / "faq" / f"{topic['id']}.yml") or []:
            label = f"{topic['id']}/{item.get('id', '?')}"
            question_ids.append(item.get("id"))
            check(re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", str(item.get("id", ""))), f"{label}: id must be kebab-case")
            check(str(item.get("q", "")).strip().endswith("?"), f"{label}: the question must end with a question mark")
            check(str(item.get("a", "")).strip(), f"{label}: no answer")
            for page in item.get("pages") or []:
                check(url_exists(page), f"{label}: page {page} does not exist")
            for link in item.get("links") or []:
                if link["url"].startswith("/"):
                    check(url_exists(link["url"].split("#")[0]), f"{label}: link {link['url']} does not exist")
            if item.get("image"):
                check((DOCS / "images" / item["image"]).is_file(), f"{label}: image {item['image']} is missing")
                check(str(item.get("image_alt", "")).strip(), f"{label}: image has no alt text")
    check(len(question_ids) == len(set(question_ids)), "Two FAQ questions share an id.")
    print(f"  {len(question_ids)} questions in {len(topics)} topics are complete.")
    return True


def test_scenarios_link_to_real_pages():
    """Every scenario says who sets it up and links a page that exists."""
    print("Checking docs/_data/scenarios.yml...")
    scenarios = load_yaml(DATA / "scenarios.yml")
    ids = [scenario["id"] for scenario in scenarios]
    check(len(ids) == len(set(ids)), "A scenario is listed twice.")
    check(any(scenario.get("home") for scenario in scenarios), "No scenario is marked for the home page.")
    for scenario in scenarios:
        label = scenario["id"]
        check(url_exists(scenario["url"]), f"{label}: page {scenario['url']} does not exist")
        check(scenario.get("setup") in SCENARIO_SETUPS, f"{label}: setup must be one of {sorted(SCENARIO_SETUPS)}")
        check(scenario.get("uses"), f"{label}: no capabilities listed under uses")
        check(str(scenario.get("icon", "")).startswith("bi-"), f"{label}: icon must be a Bootstrap icon class")
        check(str(scenario.get("goal", "")).strip() and str(scenario.get("summary", "")).strip(),
              f"{label}: needs a goal and a summary")
    print(f"  {len(scenarios)} scenarios link real pages.")
    return True


def test_media_worklist_is_current():
    """The screenshot worklist the media status page reads matches the page sources."""
    print("Checking docs/_data/media_worklist.yml is current...")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_docs_media_worklist.py"), "--check"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    check(result.returncode == 0, result.stdout + result.stderr)
    print("  " + result.stdout.strip())
    return True


def test_no_video_players_or_third_party_embeds():
    """Videos open on YouTube; no page, layout, or include loads a player."""
    print("Checking for embedded video players...")
    offenders = []
    candidates = list((DOCS / "_layouts").glob("*.html")) + list((DOCS / "_includes").glob("*.html"))
    for path in DOCS.rglob("*.md"):
        relative = path.relative_to(DOCS).as_posix()
        if relative.startswith(("_site/", "explanation/features/", "explanation/fixes/")):
            continue
        candidates.append(path)
    for path in candidates:
        if PLAYER_PATTERN.search(path.read_text(encoding="utf-8", errors="ignore")):
            offenders.append(path.relative_to(DOCS).as_posix())
    check(not offenders, "These docs sources embed a video player: " + ", ".join(sorted(offenders)))
    print(f"  {len(candidates)} sources checked.")
    return True


def test_media_include_never_renders_a_placeholder():
    """The media include renders a figure, a video card, or only an HTML comment."""
    print("Checking the media include...")
    source = (DOCS / "_includes" / "media.html").read_text(encoding="utf-8")
    markup = re.sub(r"{%-?\s*comment\s*-?%}.*?{%-?\s*endcomment\s*-?%}", "", source, flags=re.DOTALL)
    markup = HTML_COMMENT.sub("", markup)
    check(not re.search(r'class="[^"]*placeholder', markup), "media.html renders placeholder markup")
    check(not PLANNED_TEXT.search(markup), "media.html renders planned-media text")
    print("  media.html renders no placeholder.")
    return True


def built_root():
    """Return the built site named by SIMPLECHAT_DOCS_SITE_ROOT, or skip."""
    value = os.getenv("SIMPLECHAT_DOCS_SITE_ROOT")
    if not value:
        pytest.skip("Set SIMPLECHAT_DOCS_SITE_ROOT to validate actual Jekyll output.")
    root = Path(value)
    check((root / "index.html").is_file(), f"The configured docs build is missing: {root}")
    return root


def test_page_bodies_do_not_repeat_their_title():
    """A page with a title in front matter doesn't start its body with a top-level heading."""
    print("Checking page bodies for repeated titles...")
    offenders = []
    checked = 0
    for path in sorted(DOCS.rglob("*.md")):
        relative = path.relative_to(DOCS).as_posix()
        if relative.startswith(UNPUBLISHED) or "/_" in relative:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        match = FRONT_MATTER.match(text)
        # Pages without a front matter title take it from their first heading,
        # and titles_from_headings in _config.yml removes that heading.
        if not match or not re.search(r"^title:", match.group(1), re.MULTILINE):
            continue
        checked += 1
        first = next((line for line in text[match.end():].splitlines() if line.strip()), "")
        if re.match(r"#\s", first):
            offenders.append(f"{relative}: {first.strip()}")
    check(not offenders, "The layout already draws these titles; remove the heading:\n" + "\n".join(offenders))
    print(f"  {checked} pages checked.")
    return True


def test_built_pages_have_one_title():
    """Every built page has exactly one top-level heading."""
    root = built_root()
    offenders = []
    for path in sorted(root.rglob("index.html")):
        count = len(re.findall(r"<h1[\s>]", path.read_text(encoding="utf-8")))
        if count != 1:
            offenders.append(f"{path.relative_to(root).as_posix()}: {count}")
    check(not offenders, "Built pages need exactly one h1:\n" + "\n".join(offenders))
    return True


def test_built_pages_show_no_placeholders():
    """No built page shows a placeholder card or planned-media text to readers."""
    root = built_root()
    offenders = []
    for path in sorted(root.rglob("index.html")):
        relative = path.relative_to(root).as_posix()
        # The maintainers' pages list what is planned, and changelogs describe
        # past placeholder work in prose; neither is a placeholder shown in place.
        if relative.startswith(("contributing/", "explanation/release-notes/", "explanation/release_notes",
                                "explanation/archive_release_notes")):
            continue
        visible = HTML_COMMENT.sub("", path.read_text(encoding="utf-8"))
        if re.search(r'class="[^"]*media-placeholder', visible) or PLANNED_TEXT.search(visible):
            offenders.append(relative)
    check(not offenders, "Built pages show placeholders: " + ", ".join(offenders))
    return True


if __name__ == "__main__":
    tests = [
        test_videos_are_complete_and_placed_on_real_pages,
        test_video_slots_point_at_real_pages,
        test_faq_questions_are_complete,
        test_scenarios_link_to_real_pages,
        test_media_worklist_is_current,
        test_no_video_players_or_third_party_embeds,
        test_media_include_never_renders_a_placeholder,
        test_page_bodies_do_not_repeat_their_title,
    ]
    results = []
    for test in tests:
        print(f"\nRunning {test.__name__}...")
        try:
            results.append(test())
        except Exception as error:  # noqa: BLE001 - report and continue
            print(f"Test failed: {error}")
            results.append(False)
    print(f"\nResults: {sum(1 for result in results if result)}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)
