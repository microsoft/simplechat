# Latest Features Release 1.0.0

## Overview

SimpleChat 1.0.0 gets its own tier in both Latest Features catalogs: the user-facing page under **Support > Latest Features** and the **Admin Latest Features** section of Admin Settings. The new tier rolls up every feature shipped after v0.261.053, including the whole modern interface that came into Development at v0.261.419, through v1.0.7. Bug fixes are left out; the cards describe what people can now do.

Each card follows the existing pattern: a summary, details, why it matters, numbered "How To Try It" steps, shortcut links, and screenshots.

Implemented in version: **1.0.14**

## Dependencies

- `application/single_app/support_menu_config.py` (catalogs and release groups)
- `application/single_app/static/images/features/` (screenshots)
- `application/v2_ui/src/components/admin/latestFeatureIcons.ts` (icon names drawn by the modern interface)
- `scripts/build_latest_release_docs.py`, `docs/_data/latest_release_features.yml`, `docs/latest-release/` (documentation site)
- `functional_tests/test_admin_latest_features_tab.py`, `functional_tests/test_latest_features_release_group_integrity.py`, `functional_tests/test_latest_release_docs_structure.py` and the other Latest Features guards
- Launch screens captured on 4 December 2026 from the beta for the 1.0 launch
- Captures taken on 5 December 2026 from the shared beta, build 0.261.555 (see Capture status)

## Plan

### Scope

- **In:** features shipped after v0.261.053, through v1.0.7 (v1.0.5 to v1.0.7 brought fixes only). The modern interface was built on its own branch with its own version numbers and arrived in Development at v0.261.419, so all of it is in.
- **Out:** bug fixes, test-only work, internal refactors, and deployer changes with no admin-facing control. Content Safety and content screening stay out of the copy.
- **Gap to note:** classic-interface items released from v0.261.002 to v0.261.053 (for example the prompts workbench, XSD ingestion and the custom endpoint providers) are in no catalog tier. They sit before the boundary the request set.

### Tier shift

| Tier | Users | Admins |
| --- | --- | --- |
| `current_release` | 1.0.0 (new `_SUPPORT_RELEASE_100_FEATURE_CATALOG`) | 1.0.0 (new `_ADMIN_RELEASE_100_FEATURE_CATALOG`) |
| `previous_release` | 0.261.001 (`_SUPPORT_RELEASE_260_FEATURE_CATALOG`) | 0.261.001 (`_ADMIN_RELEASE_260_FEATURE_CATALOG`) |
| `archive_release` | 0.239.001 - 0.250.001 (250 + 241 + 239 catalogs) | 0.241.001 - 0.250.001 (250 + 241 catalogs) |

Card ids are `release_100_<slug>` and `admin_release_100_<slug>`. Collapse ids stay as they are. Saved visibility choices carry over, and the new user cards default to visible because every one has real screenshots.

### User cards (17)

| # | Card | What it covers | Screenshots |
| --- | --- | --- | --- |
| 1 | Orchestrate: ask in plain words, approve the plan | Plans shown before they run, approval modes, what you will receive, agents, pasted links and deep research inside a plan, Planning status, starting mode preference, a message sent during a run waits its turn | S02 plan waiting (run 3), S03 plan running (run 3), S03 cited answer (run 3) |
| 2 | Answer its questions and change the plan in chat | Question cards with picks, `#` references and uploads in answers, narrowing a plan, changing a waiting plan by saying so, `#` document references and saved-prompt cards in the composer | S06 guided questions (run 3), S02 plan changed by chat (run 3), beta capture of the `#` menu |
| 3 | Answers that recover and say what is missing | Retry from the failed step, revised plans that keep finished steps, gather again when an answer states a gap, a wider revised plan waits for you, one turn instead of several attempts, Connect Microsoft 365 from a failed step, deliverables marked unavailable with a reason | S05 partial delivery, S04 ranked exceptions, X04 cited vendor note (run 3) |
| 4 | Turn a request into a workflow | Workflows proposed from chat, saved workflows started from chat with live status, results posted back, follow-up questions on a stored result, repeat a plan on a schedule, hand-off of large work | S14 workflow proposal, S15 result posted back, beta capture of Repeat on a schedule |
| 5 | Build workflows in the flow editor, with Ask AI | Flow view, For each and If/else, undo and redo, change tracking, calendar schedules, Ask AI and Draft with AI, Merge files task, Microsoft 365 sources on a model task | S24 flow view, S25 schedule, S25 Ask AI change |
| 6 | A notification bell and alerts you can't miss | Bell and panel, desktop notifications, must-acknowledge alerts, alert sounds and sizes, team alerts, Notifications and Workflow activity pages | S16 bell panel, S16 must-acknowledge alert, S16 alert card (all sample data) |
| 7 | Microsoft 365 in plans, workflows and citations | Mail, calendar and files cited like documents, mail and calendar history, workflows that read Microsoft 365 without an agent, reconnect from a failed step | S26 email and calendar answer, S27 drafted reply (both sample data), S22 phone plan |
| 8 | Merge, check and export files in chat | Merge spreadsheets and documents, inspect spreadsheets, generated file cards and export progress, PDF accessibility check, Word review comments, table-aware Excel reading, where a document came from | S13 merged file card, S13 merge steps, S20 accessibility check |
| 9 | A faster, modern SimpleChat | The modern interface, almost 3x faster in our tests, profile picture, guided tours, sidebar multi-select, custom pages inside the interface, user settings | S01 home light, X01 My Workspace, S01 home dark |
| 10 | SimpleChat on your phone | Phone layout, press and hold for message actions, readable tags and larger text | phone composites: S21 home + navigation, X02 + S23 press and hold, X05 + X03 |
| 11 | Pick a color mode or share a Theme Card | Light, Dark, Match system, Custom, Theme Card share and import | S28 color editor, S28 Theme Card share, S28 Theme Card import |
| 12 | Change charts, diagrams and images where they are | Chart, diagram and image editors with history, region edits, reference images, uploaded images inline | S10 chart palette, S09 diagram editor, S11 image after edit |
| 13 | Tick checklists, read equations and play media in replies | Saved checklists, equations, audio and video players, image galleries, maps | S19 checklist, X06 equation |
| 14 | See your context, talk and listen | Context ring, dictation, Read aloud in Ask AI panels, voice settings | S07 context ring, S08 dictation and Read aloud |
| 15 | Group and public workspaces in the modern interface | Native group and public workspaces, group and public directories, ask to manage documents, upload hundreds of files, OneNote uploads | S17 group directory (sample data) |
| 16 | Share a chat link to an agent and its documents | Links sections with owners, link builder, expiry, Create link from agents and documents | beta captures of the Links list and the link builder (see Capture status) |
| 17 | Agents that call specialists, built with Ask AI | Call agent action, full-page agent and action editors, Ask AI in the editors, persona preview, Bitbucket review action | beta captures of the agent editor with Ask AI and of a Call agent action |

### Admin cards (13)

| # | Card | Admin Settings target | Screenshot |
| --- | --- | --- | --- |
| 1 | Roll out Orchestrate on your schedule | Chat Orchestration | beta capture |
| 2 | Decide how far chat reaches into workflows | Chat Orchestration capabilities and limits, Workflow | beta capture of Capabilities |
| 3 | Enterprise Connections for Microsoft 365 | Enterprise Connections | none yet: the beta build predates this tab (see Capture status) |
| 4 | Admin Settings in the modern interface | Admin Settings overview, On this page, status badges, Used by | beta capture of the Operations group |
| 5 | Brand the modern interface | Branding: color scheme, glass opacity, home page blocks, content width, title per location | S29 home page and the three made-up organizations |
| 6 | Control Center in the modern interface | Control Center configuration | S30 Control Center |
| 7 | Review feedback and approvals in one place | Review center (feedback), Approvals dashboard | beta capture of the feedback dashboard, cropped (see Capture status) |
| 8 | AI Connections and the model catalog | AI Connections, Model Catalog | beta capture (catalog workbench, no endpoint addresses) |
| 9 | Govern chat links | Chat Experience, Chat Links | beta capture |
| 10 | Telemetry switches for investigating a run | Logging & Health | beta capture of the harness telemetry timer |
| 11 | Global agents, actions and identities in the modern interface | Agents & Actions, Global Identities | beta capture of Global Agents |
| 12 | App role requirements read as a policy | Access & Roles | beta capture at 1280 x 720 (see Capture status) |
| 13 | Scale and Backup & Recovery in the modern interface | Backup, Cosmos | beta capture of the Backup readiness checklist |

### Screenshot rules

- Images are 1280 x 720 PNGs in `application/single_app/static/images/features/`: `release_100_<slug>_<n>.png` for users, `admin_release_100_<slug>.png` for admins.
- They are saved in RGB with each channel rounded to an even value, at most one level off, which keeps the files about a fifth smaller than plain RGB without visible change. A 256-color palette was tried first and dropped: it tinted dark text blue and turned orange labels grey, and coarser rounding shows bands in the background gradients.
- Launch screens (1600 x 900) are scaled down. Phone screens (390 x 844) are set side by side on a 1280 x 720 canvas.
- The signed-in user's photo is blurred. Names in screenshots stay as captured, as they do in earlier tiers.
- Microsoft 365, notification and group directory shots are marked "Sample data" in their captions; the branding shot is marked "Made-up organizations".
- New captures come from the beta in read-only browsing: nothing is saved, sent or changed, apart from the one temporary link described under Capture status. A screen that shows real agency names, tenant addresses or someone's mailbox is not used.

### Capture status

Sixteen screenshots were captured on 5 December 2026 from the shared beta, build 0.261.555, at 1600 x 900 and scaled to 1280 x 720 like the launch screens. Every user card has its screenshots; one admin card has none yet.

- **Enterprise Connections (admin):** no screenshot. Enterprise Connections arrived in 0.261.556, one build after the beta, so the card ships without a gallery (`include_media=False`) and `test_admin_latest_features_tab.py` lists it in `ADMIN_FEATURES_WITHOUT_SCREENSHOTS`. The v1.0.0 group in `docs/_data/media_pending.yml` names the gap on the media status page. Capture it once a deployment has the tab, then move it back to `ADMIN_CURRENT_FEATURE_IMAGE_FILES` and clear the note.
- **Chat links (user):** the Links list and the link builder. The beta had no personal link, and its only link belongs to a group named after a real agency, so a temporary personal link with the builder's choices was made for the capture and revoked right after. Revoking deletes the link, and the beta's links are as they were.
- **Review center (admin):** cropped to the feedback dashboard; the review center's navigation and header, which name the safety pages, are left out.
- **App role requirements (admin):** captured at 1280 x 720, where the On this page list, which names Content Safety, is hidden.
- **Call agent action (user):** the signed-in user's object ID at the end of the Scope line is blurred.
- **Backup (admin):** the browser's on-page badge beside the account photo was replaced with the same blank rail and navigation from the Telemetry capture, which is identical there.
- The admin screenshots show the beta's header, "Version: 0.261.555".

### Documentation site

`scripts/build_latest_release_docs.py` projects the two current groups from the app catalogs, so the 1.0.0 guides and their images are generated. The hand-maintained `previous_release_groups` in `docs/_data/latest_release_features.yml` gain the v0.261.001 sets and keep the older ones:

| Docs group | Release | Guides |
| --- | --- | --- |
| `previous_release` | 0.261.001 | the 30 user guides that were current |
| `previous_release_admin` | 0.261.001 | the 18 admin guides that were current |
| `earlier_release` | 0.250.001 | unchanged guides, relabeled "Earlier Release Features" |
| `archive_release` | 0.239.001 - 0.241.007 | unchanged |

Lookup entries for the v0.261.001 guides now carry the "Previous Release" and "Previous Admin Release" labels, and `docs/latest-release/index.md` names v1.0.0 as the current set.

### Copy rules

- "Almost 3x faster in our tests", with the report times (29 seconds before 1.0, 10 seconds in 1.0) and "Times depend on the model and the deployment". Never a percentage.
- "Guards against made-up answers", never "no hallucinations".
- "On your phone", never "mobile app".
- Orchestrate and workflows are off by default, so admins manage their own rollout.
- Microsoft 365 actions existed before; what is new is their reach into plans, workflows and citations. Admins set it up, and each person signs in with their own account.
- American spelling. Names in screenshots stay as captured.

## Testing and Validation

### Updated tests

- `functional_tests/test_admin_latest_features_tab.py`: user and admin current ids, galleries and tier versions now name the 1.0.0 cards; every v0.261.001 and v0.250.001 admin card must still appear in the previous or archive tier. Enterprise Connections is checked for an empty gallery until it has a screenshot.
- `functional_tests/test_support_menu_user_feature.py`: the current user tier is v1.0.0 and its cards and screenshots use `release_100_` names.
- `functional_tests/test_latest_release_docs_structure.py`: pins the 17 user guides and their galleries, parses guide front matter as YAML (generated guides quote titles that contain a colon), and checks the four previous groups.
- `ui_tests/test_support_latest_features_image_modal.py` and `ui_tests/test_admin_latest_features_previous_release_images.py`: check 1.0.0 cards (Orchestrate, Color Modes, Control Center, Branding) where they checked v0.261.001 cards.

### New test

- `functional_tests/test_latest_features_v2_icon_coverage.py`: every card and shortcut icon in the current and previous tiers, user and admin, resolves to a named icon in the modern interface. The 1.0.0 tier brought `bi-phone`, which had no translation.

### Unchanged guards that cover the new tier

`test_latest_features_release_group_integrity.py` (shape, unique ids, required content, images on disk, visibility defaults, settings keys, version alignment), `test_docs_latest_release_catalog_parity.py` (docs groups, pages and images match the app; generator output is committed), `test_latest_feature_action_targets.py` (admin shortcuts land on live tabs), `test_v2_admin_latest_features_api.py`, `test_latest_features_action_links.py` and `test_v2_admin_help_parity.py`.

### Results

On 5 December 2026, after the captures, `python scripts/build_latest_release_docs.py --check` reports no drift and the ten Latest Features files pass, 50 tests, each run on its own: `test_admin_latest_features_tab.py` (8), `test_latest_features_release_group_integrity.py` (7), `test_latest_release_docs_structure.py` (1), `test_docs_latest_release_catalog_parity.py` (6), `test_latest_feature_action_targets.py` (4), `test_support_menu_user_feature.py` (5), `test_v2_admin_latest_features_api.py` (8), `test_latest_features_action_links.py` (1), `test_v2_admin_help_parity.py` (9) and `test_latest_features_v2_icon_coverage.py` (1). The two UI tests need a running app and run in CI.
