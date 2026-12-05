#!/usr/bin/env python3
# test_latest_features_v2_icon_coverage.py
"""
Functional test for Latest Features icons in the modern interface.
Version: 1.0.21
Implemented in: 1.0.21

This test ensures that every icon named by a card or shortcut in the current and
previous Latest Features tiers, user and admin, resolves to a named Lucide icon in
the modern interface. The modern interface translates the catalog's Bootstrap icon
names through latestFeatureIcons.ts and the admin navigation table; a name missing
from both still renders, as a neutral sparkle, so the gap is invisible until a
release page shows the same sparkle on several cards. The v1.0.0 tier introduced
bi-phone, which had no translation.
"""

import importlib.util
import os
import re
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))


CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(CURRENT_DIR, '..'))
SUPPORT_CONFIG = os.path.join(REPO_ROOT, 'application', 'single_app', 'support_menu_config.py')
ADMIN_COMPONENTS = os.path.join(REPO_ROOT, 'application', 'v2_ui', 'src', 'components', 'admin')
LATEST_FEATURE_ICONS_TS = os.path.join(ADMIN_COMPONENTS, 'latestFeatureIcons.ts')
ADMIN_SECTION_ICONS_TS = os.path.join(ADMIN_COMPONENTS, 'adminSectionIcons.ts')

# The archive keeps its icons as they shipped; an untranslated one there draws the
# fallback by design. The tiers people are reading now must not.
CHECKED_TIERS = ['current_release', 'previous_release']


def load_support_config():
    """Import the catalog module without booting the Flask app."""
    spec = importlib.util.spec_from_file_location('support_menu_config_for_icon_test', SUPPORT_CONFIG)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_icon_table(path, table_name):
    """Return the Bootstrap icon names a TypeScript icon table translates."""
    with open(path, 'r', encoding='utf-8') as handle:
        source = handle.read()
    match = re.search(rf'{table_name}[^=]*=\s*\{{(?P<body>.*?)\}};', source, re.DOTALL)
    assert match, f'{table_name} not found in {os.path.basename(path)}'
    names = set(re.findall(r"'(bi-[a-z0-9-]+)'\s*:", match.group('body')))
    assert names, f'{table_name} in {os.path.basename(path)} translates no icon names'
    return names


def catalog_icons(groups):
    """Yield (tier id, feature id, icon name) for every card and shortcut icon."""
    for group in groups:
        if group['id'] not in CHECKED_TIERS:
            continue
        for feature in group['features']:
            if feature.get('icon'):
                yield group['id'], feature['id'], feature['icon']
            for action in feature.get('actions', []) or []:
                if action.get('icon'):
                    yield group['id'], feature['id'], action['icon']


def test_latest_feature_icons_resolve_in_modern_interface():
    """Every current and previous tier icon must have a Lucide translation."""
    print('Testing Latest Features icon coverage in the modern interface...')

    translated = read_icon_table(LATEST_FEATURE_ICONS_TS, 'LATEST_FEATURE_ICONS') | read_icon_table(
        ADMIN_SECTION_ICONS_TS, 'ADMIN_NAV_ICONS'
    )

    support_config = load_support_config()
    groups = support_config.get_support_latest_feature_release_groups() + support_config.get_admin_latest_feature_release_groups_for_settings({})

    checked = 0
    untranslated = set()
    for tier_id, feature_id, icon in catalog_icons(groups):
        checked += 1
        if icon not in translated:
            untranslated.add(f'{tier_id}:{feature_id}:{icon}')

    assert checked, 'No icons were found in the current and previous tiers'
    assert not untranslated, f'Icons the modern interface would draw as the fallback sparkle: {sorted(untranslated)}'

    print(f'  {checked} card and shortcut icons resolve to named icons')
    print('Test passed!')
    return True


if __name__ == '__main__':
    try:
        success = test_latest_feature_icons_resolve_in_modern_interface()
    except Exception as exc:
        print(f'Test failed: {exc}')
        import traceback
        traceback.print_exc()
        success = False
    sys.exit(0 if success else 1)
