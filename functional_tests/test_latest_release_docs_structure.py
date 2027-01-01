#!/usr/bin/env python3
# test_latest_release_docs_structure.py
"""
Functional test for latest-release documentation structure.
Version: 1.0.335
Implemented in: 0.241.002; 0.241.003; 0.241.164; 0.241.165; 0.241.166; 0.241.167; 0.241.183; 0.241.184; 0.250.001; 0.250.034; 0.250.035; 0.250.036; 0.250.041; 0.250.042; 0.250.043; 0.250.044; 0.250.045; 0.250.046; 0.250.047; 0.261.001; 1.0.27

This test ensures the docs/latest-release landing page is driven by the latest
release YAML data, exposes current, previous, and earlier release sections, and
that every configured latest-feature guide exists as an individual markdown page.

CURRENT_GUIDES and CURRENT_GUIDE_IMAGES are a floor, not an exact roster. The
current release grows as cards are added to the app catalog, and pinning the full
list here duplicates test_docs_latest_release_catalog_parity.py, which derives it
from support_menu_config.py. Guides listed here must exist and stay well-formed;
anything beyond them is validated from the catalog instead.

The v1.0.0 guides are written by scripts/build_latest_release_docs.py, which
serializes front matter as YAML, so front matter is parsed rather than matched
as text: a title with a colon is quoted differently from one without.
"""

from pathlib import Path
import sys

import yaml
from test_support.versioning import assert_app_version_at_least


REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_FILE = REPO_ROOT / "application" / "single_app" / "config.py"
LATEST_RELEASE_DATA = REPO_ROOT / "docs" / "_data" / "latest_release_features.yml"
LATEST_RELEASE_INDEX = REPO_ROOT / "docs" / "latest-release" / "index.md"
LATEST_RELEASE_DIR = REPO_ROOT / "docs" / "latest-release"
LATEST_RELEASE_IMAGE_DIR = REPO_ROOT / "docs" / "images" / "latest-release"
ADMIN_CONFIGURATION_DOC = REPO_ROOT / "docs" / "admin_configuration.md"
ADMIN_DOCS_DIR = REPO_ROOT / "docs" / "admin"
ADMIN_SETTINGS_IMAGE_DIR = REPO_ROOT / "docs" / "images" / "admin-settings"

CURRENT_GUIDES = {
    'release-100-orchestrate.md': 'Orchestrate: Ask in Plain Words, Approve the Plan',
    'release-100-guided-questions.md': 'Answer Its Questions and Change the Plan in Chat',
    'release-100-recovery.md': 'Answers That Recover and Say What Is Missing',
    'release-100-workflows-from-chat.md': 'Turn a Chat Request Into a Workflow',
    'release-100-workflow-editor.md': 'Build Workflows by Dragging Boxes, With Ask AI',
    'release-100-workflow-runs.md': 'See a Workflow Run, Step by Step',
    'release-100-notifications.md': "A Notification Bell and Alerts You Can't Miss",
    'release-100-microsoft-365.md': 'Microsoft 365 in Plans, Workflows and Citations',
    'release-100-email-and-invites.md': 'Emails and Invites Ask for the Details Only You Can Give',
    'release-100-files.md': 'Merge, Check and Export Files in Chat',
    'release-100-modern-interface.md': 'A Faster, Modern SimpleChat',
    'release-100-on-your-phone.md': 'SimpleChat on Your Phone',
    'release-100-color-modes.md': 'Pick a Color Mode or Share a Theme Card',
    'release-100-edit-in-place.md': 'Change Charts, Diagrams and Images Where They Are',
    'release-100-reply-tools.md': 'Tick Checklists, Read Equations and Play Media in Replies',
    'release-100-voice.md': 'Dictate Live and Listen Along',
    'release-100-context-and-voice.md': 'See How Much Context a Conversation Uses',
    'release-100-shared-workspaces.md': 'Group and Public Workspaces in the Modern Interface',
    'release-100-chat-links.md': 'Share a Chat Link to an Agent and Its Documents',
    'release-100-agents.md': 'Agents That Call Specialists, Built With Ask AI',
}

CURRENT_GUIDE_IMAGES = {
    'release-100-orchestrate': ['release_100_orchestrate_1.png', 'release_100_orchestrate_2.png', 'release_100_orchestrate_3.png'],
    'release-100-guided-questions': ['release_100_guided_questions_1.png', 'release_100_guided_questions_2.png', 'release_100_guided_questions_3.png'],
    'release-100-recovery': ['release_100_recovery_1.png', 'release_100_recovery_2.png', 'release_100_recovery_3.png'],
    'release-100-workflows-from-chat': ['release_100_workflows_from_chat_1.png', 'release_100_workflows_from_chat_2.png', 'release_100_workflows_from_chat_3.png'],
    'release-100-workflow-editor': ['release_100_workflow_editor_1.png', 'release_100_workflow_editor_2.png', 'release_100_workflow_editor_3.png'],
    'release-100-workflow-runs': ['release_100_workflow_runs_1.png', 'release_100_workflow_runs_2.png', 'release_100_workflow_runs_3.png'],
    'release-100-notifications': ['release_100_notifications_1.png', 'release_100_notifications_2.png', 'release_100_notifications_3.png'],
    'release-100-microsoft-365': ['release_100_microsoft_365_1.png', 'release_100_microsoft_365_2.png', 'release_100_microsoft_365_3.png'],
    'release-100-email-and-invites': ['release_100_email_and_invites_1.png', 'release_100_email_and_invites_2.png', 'release_100_email_and_invites_3.png'],
    'release-100-files': ['release_100_files_1.png', 'release_100_files_2.png', 'release_100_files_3.png'],
    'release-100-modern-interface': ['release_100_modern_interface_1.png', 'release_100_modern_interface_2.png', 'release_100_modern_interface_3.png'],
    'release-100-on-your-phone': ['release_100_on_your_phone_1.png', 'release_100_on_your_phone_2.png', 'release_100_on_your_phone_3.png'],
    'release-100-color-modes': ['release_100_color_modes_1.png', 'release_100_color_modes_2.png', 'release_100_color_modes_3.png'],
    'release-100-edit-in-place': ['release_100_edit_in_place_1.png', 'release_100_edit_in_place_2.png', 'release_100_edit_in_place_3.png'],
    'release-100-reply-tools': ['release_100_reply_tools_1.png', 'release_100_reply_tools_2.png'],
    'release-100-voice': ['release_100_voice_1.png', 'release_100_voice_2.png', 'release_100_voice_3.png'],
    'release-100-context-and-voice': ['release_100_context_and_voice_1.png'],
    'release-100-shared-workspaces': ['release_100_shared_workspaces_1.png'],
    'release-100-chat-links': ['release_100_chat_links_1.png', 'release_100_chat_links_2.png'],
    'release-100-agents': ['release_100_agents_1.png', 'release_100_agents_2.png'],
}

ADMIN_SETTINGS_IMAGES = [
    "general.png",
    "ai-models.png",
    "agents-actions.png",
    "logging.png",
    "scale.png",
    "control-center.png",
    "workspaces.png",
    "file-sync.png",
    "global-identity.png",
    "citation.png",
    "safety.png",
    "security.png",
    "search-extract.png",
    "send-feedback.png",
]


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def read_front_matter(text: str) -> dict:
    assert text.startswith("---"), "Guide has no front matter block"
    block, delimiter, _ = text[3:].partition("\n---")
    assert delimiter, "Guide front matter block is not terminated"
    parsed = yaml.safe_load(block)
    assert isinstance(parsed, dict), "Guide front matter is not a mapping"
    return parsed


def test_latest_release_docs_structure() -> bool:
    print("Testing latest-release documentation structure...")

    index_content = read_text(LATEST_RELEASE_INDEX)
    release_data = yaml.safe_load(read_text(LATEST_RELEASE_DATA))

    assert_app_version_at_least("0.250.047")

    required_index_markers = [
        'layout: latest-release-index',
        'title: "Latest Release Highlights"',
        'SimpleChat v1.0.0',
        'v0.261.001',
        'v0.250.001',
        'v0.239.001',
    ]
    missing_index_markers = [marker for marker in required_index_markers if marker not in index_content]
    assert not missing_index_markers, f"Missing latest-release index markers: {missing_index_markers}"

    current_slugs = release_data["current_release"]["slugs"]
    pinned_slugs = [name[:-3] for name in CURRENT_GUIDES]
    missing_pinned = [slug for slug in pinned_slugs if slug not in current_slugs]
    assert not missing_pinned, f"Current release dropped pinned guides: {missing_pinned}"
    assert len(current_slugs) == len(set(current_slugs)), "Current release lists a slug twice"

    previous_groups = release_data["previous_release_groups"]
    assert [group["release_version"] for group in previous_groups] == [
        "0.261.001",
        "0.261.001",
        "0.250.001",
        "0.239.001 - 0.241.007",
    ]
    assert "release-260-enhanced-extraction" in previous_groups[0]["slugs"]
    assert "admin-release-260-data-management" in previous_groups[1]["slugs"]
    assert "release-250-ai-access" in previous_groups[2]["slugs"]
    assert "guided-tutorials" in previous_groups[3]["slugs"]
    assert "export-conversation" in previous_groups[3]["slugs"]
    previous_slugs = [slug for group in previous_groups for slug in group["slugs"]]
    assert not set(previous_slugs) & set(current_slugs), "A guide is listed as both current and previous"

    lookup = release_data["lookup"]
    missing_lookup_entries = [slug for slug in release_data["current_release"]["slugs"] if slug not in lookup]
    assert not missing_lookup_entries, f"Missing lookup entries: {missing_lookup_entries}"

    for slug in release_data["current_release"]["slugs"]:
        feature = lookup[slug]
        pinned_files = CURRENT_GUIDE_IMAGES.get(slug)
        gallery_paths = [image["path"] for image in feature.get("images", [])]
        if pinned_files is not None:
            expected_paths = [f"/images/latest-release/{image_name}" for image_name in pinned_files]
            assert gallery_paths == expected_paths, f"Docs image gallery mismatch: {slug}"
        assert gallery_paths, f"Current release card has no docs images: {slug}"
        assert feature.get("image") == gallery_paths[0], f"Primary docs image mismatch: {slug}"
        assert feature.get("image_alt"), f"Missing primary docs image alt text: {slug}"
        for image in feature["images"]:
            assert image.get("caption"), f"Missing docs image caption: {slug}"
            assert image.get("label"), f"Missing docs image label: {slug}"
            assert image.get("label") != "Feature Guide", f"Redundant docs Feature Guide image remains: {slug}"
            assert "feature_card" not in image["path"], f"Redundant docs feature-card asset remains: {slug}"
            image_path = LATEST_RELEASE_IMAGE_DIR / image["path"].replace("/images/latest-release/", "")
            assert image_path.exists(), f"Missing docs image asset: {image['path']}"

    admin_configuration_content = read_text(ADMIN_CONFIGURATION_DOC)
    admin_tab_content = "\n".join(read_text(path) for path in sorted(ADMIN_DOCS_DIR.glob("*.md")))
    admin_docs_content = f"{admin_configuration_content}\n{admin_tab_content}"
    assert "## Admin Settings Execution Guide" in admin_configuration_content, "Admin execution guide missing."
    for image_name in ADMIN_SETTINGS_IMAGES:
        image_path = ADMIN_SETTINGS_IMAGE_DIR / image_name
        image_references = [
            f"./images/admin-settings/{image_name}",
            f"admin-settings/{image_name}",
        ]
        assert image_path.exists(), f"Missing admin settings docs image: {image_name}"
        assert any(reference in admin_docs_content for reference in image_references), (
            f"Admin settings docs missing image reference: {image_name}"
        )

    for file_name, title in CURRENT_GUIDES.items():
        guide_path = LATEST_RELEASE_DIR / file_name
        assert guide_path.exists(), f"Missing latest-release guide: {file_name}"
        guide_content = read_text(guide_path)
        front_matter = read_front_matter(guide_content)
        assert front_matter.get("layout") == "latest-release-feature", f"Guide missing layout frontmatter: {file_name}"
        assert front_matter.get("title") == title, f"Guide missing title frontmatter: {file_name}"
        assert front_matter.get("section") == "Latest Release", f"Guide missing Latest Release section marker: {file_name}"
        assert '## Why It Matters' in guide_content, f"Guide missing why section: {file_name}"
        assert '## How to Try It' in guide_content, f"Guide missing usage section: {file_name}"

    for slug, feature in lookup.items():
        guide_path = LATEST_RELEASE_DIR / f"{slug}.md"
        assert guide_path.exists(), f"Missing configured latest-release guide: {slug}.md"
        assert feature.get("title"), f"Lookup entry missing title: {slug}"
        assert feature.get("url") == f"/latest-release/{slug}/", f"Lookup entry URL mismatch: {slug}"

    print("Latest-release documentation structure test passed!")
    return True


if __name__ == "__main__":
    success = test_latest_release_docs_structure()
    sys.exit(0 if success else 1)