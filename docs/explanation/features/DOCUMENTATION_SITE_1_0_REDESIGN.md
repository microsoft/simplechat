# Documentation site 1.0 redesign

## Overview

The documentation site at <https://microsoft.github.io/simplechat/> now has one
page shell, one navigation model, and one frame for every image, so each page
looks and works the same way. It adds Scenarios, Security and Community sections, videos
from the SimpleChat YouTube channel, a FAQ that answers each question in the
same words wherever it appears, and a drawn architecture diagram.

Readers never see a placeholder. A screenshot or video the docs still need
renders nothing on its page and is listed instead on the maintainers' media
status page, `/contributing/media-status/`, with where it goes and what it
should show.

**Implemented in version:** 1.0.140

**Builds on:** [DOCUMENTATION_SITE_REDESIGN.md](DOCUMENTATION_SITE_REDESIGN.md)
(0.250.230), which introduced the search index, the media include, the app
surface inventory, and the responsive breakpoints. The visible placeholder cards
that redesign described are gone; see [Media](#media) below.

**Dependencies:** none added. The site still builds with the `github-pages` gem
(Jekyll 3.10) and uses the vendored Bootstrap 5, Bootstrap Icons, and Lunr
copies. Videos are links to YouTube: no player, embed script, or thumbnail
loads from a third party.

## Technical specifications

### Page shell

Every page renders through `_layouts/default.html`, which draws the top bar
(`_includes/topbar.html`), the sidebar (`_includes/sidenav.html`), and the
footer (`_includes/site-footer.html`).

| Layout | Used by | What it adds |
| --- | --- | --- |
| `page.html` | Every documentation page, and the older `feature`, `showcase-page`, and `latest-release-*` layouts, which render through it | Breadcrumb, the one page title, a lede from `description`, the page's videos, the article, "On this page", and the page's FAQ questions |
| `wide.html` | The home page and section landing pages | A full-width main column with no sidebar from 1200px, where the top bar lists the sections; below that the sidebar opens from the menu button as on every page |
| `home.html` | `/` | Search drawn as the product's composer with section chips, the four main paths, what is new in 1.0, scenarios, and panels for the first deployment, the architecture, and the latest community call |
| `hub.html` | Section landing pages (`nav_section: <id>`) | The section's groups and links from its nav file, each with the linked page's description |

Breakpoints follow `assets/css/main.scss`: the top-bar search shows from
768px; the top-bar sections and, on doc pages, the persistent sidebar from
1200px; the "On this page" column from 1400px. Below 1200px the sidebar opens
from the "Open the documentation menu" button. While that menu is closed it is
hidden, not only moved off-screen, so keyboard and screen reader users don't
land in links they can't see. Page text wraps long URLs, file names, and
setting names, so no page is wider than a phone screen.

Jekyll renders a page's own layout before `default.html`, and variables set in
`default.html` don't reach the inner layout. `page.html` and `wide.html`
therefore include `nav-lookup.html` themselves, so the sidebar opens the page's
section and the breadcrumb names it.

### One title per page

The layout draws each page's title from front matter. Page bodies don't repeat
it:

- `_config.yml` sets `titles_from_headings.strip_title: true`, so a page without
  front matter takes its title from its first heading and loses that heading
  from the body.
- `scripts/build_release_notes_pages.py` no longer writes a top-level heading;
  `page_body_for_releases(..., heading=...)` puts releases under a section
  heading when they sit inside a longer page.
- Sentence-case titles replace filename-style and "V2" titles across the guides,
  admin pages, and references.

### Navigation

| File | Holds |
| --- | --- |
| `_data/nav_sections.yml` | The eight sections in top-bar order: Get started, Use, Scenarios, Administer, Deploy and operate, Security, Reference, Community. Each has a title, landing URL, icon, summary, and URL prefixes |
| `_data/nav/<id>.yml` | One file per section: its groups and links (23 groups, 137 links). Work on one section never edits another section's file |
| `_includes/nav-lookup.html` | Finds a page's section, group, and link: an exact URL match wins, then the longest `match` prefix, then the longest section prefix. A page can also set `nav_section` |

The top bar, the sidebar, breadcrumbs, section landing pages, and search facets
all read these files, so they can't disagree. `_includes/sidebar_nav.html` is
removed.

Old URLs keep working through `redirect_from`. `/explanation/scenarios/` now
redirects to `/scenarios/`, and its old index page is removed.

### Media

**Screenshots** use `_includes/media.html`, which draws every image in the same
frame with the same caption and click-to-enlarge lightbox. When the image file
doesn't exist yet, the include renders nothing.
`scripts/build_docs_media_worklist.py` reads every media include in the page
sources and writes `_data/media_worklist.yml`: 137 screenshots on 77 pages, 66
of whose files still need capturing. Run it after adding, moving, or removing a
media include; `--check` fails when the file is out of date.

**Videos** are listed once in `_data/videos.yml` (10 today: 7 community calls,
2 overviews, 1 how-to). A video shows under the title of each page in its
`pages` list, through `_includes/page-videos.html` and
`_includes/video-card.html`. The card's poster is drawn by the docs and the card
opens the video on YouTube in a new tab.

**Video spots** the docs still need are listed in `_data/video_slots.yml` (44
today), each with its page, topic, and what the recording should show. A spot
renders nothing for readers, and it counts as filled as soon as a video in
`videos.yml` lists its page.

**Presentation slides** no longer appear on documentation pages. The slide
screenshots stay in `docs/images/slides/` as a record, and
`/contributing/capability-slides/` explains why pages use application
screenshots, videos, and diagrams instead.

`/contributing/media-status/` lists the missing screenshots (with the file to
create) and the open video spots.

### Scenarios, FAQ, and community

| File | Holds |
| --- | --- |
| `_data/scenarios.yml` | Outcomes people want, each with who sets it up first and the page that walks through it. The Scenarios page lists all of them; entries with `home: true` also show on the home page |
| `_data/faq_topics.yml` and `_data/faq/<topic>.yml` | FAQ topics and their questions, one file per topic. A question with a `pages` list also closes each of those pages under "Questions about this" (`_includes/page-faq.html`), in the same words as on the FAQ page |
| `docs/community/` | The Community landing page, community calls (newest first, from `videos.yml`), and all videos |

### Architecture diagram

`_includes/arch-diagram.html` draws the SimpleChat system as HTML nodes over an
SVG wire layer, styled by `main.scss` in light and dark themes.
`_includes/architecture-figure.html` adds the legend and caption. It appears on
`/explanation/architecture/` and the home page. On phones it scrolls sideways
inside its frame.

### Security, networking, and diagrams

The Security section (`docs/security/`) covers identity and app roles, managed
identity and the roles the deployment assigns, App Service hardening, data flow
and privacy, and troubleshooting. A Networking group in Deploy and operate
(`docs/deploy/networking/`) covers choosing a network design, private
endpoints, DNS, Front Door with a WAF, and a checklist for everything in front
of the app.

Their diagrams are HTML and CSS, so they reflow on phones and follow the light
and dark themes:

| File | Draws |
| --- | --- |
| `_includes/flow.html` with `_data/diagrams.yml` | Any path a request or a person follows: network designs, sign-in, security layers, DNS resolution, the Front Door lock-down, the network edge, mutual TLS. Steps can be marked as a control (`edge`), allowed (`ok`) or refused (`blocked`); a row with a refused step is drawn as the path to avoid. Add a flow by adding an entry to `diagrams.yml` |
| `_includes/diagrams/data-boundary.html` | What stays in your Azure environment and what leaves it when an admin turns a capability on |
| `_includes/diagrams/role-map.html`, `nested-groups.html` | Security groups to app roles, and why nested group members get no role |
| `_includes/diagrams/identity-fanout.html` | The roles the App Service managed identity holds |
| `_includes/diagrams/private-network.html` | The virtual network, its two subnets, and private DNS |
| `_includes/diagrams/troubleshoot-tree.html` | Three questions that place a failure in a layer |

### File structure

```
docs/
  _config.yml                      titles_from_headings.strip_title
  _data/
    nav_sections.yml               The eight sections
    nav/<section>.yml              Each section's groups and links
    videos.yml                     Published videos and the pages that show them
    video_slots.yml                Videos still needed (maintainers only)
    media_worklist.yml             Generated list of every requested screenshot
    scenarios.yml                  Outcomes and the pages that reach them
    faq_topics.yml                 FAQ topics in page order
    faq/<topic>.yml                Questions per topic
    diagrams.yml                   Flow diagrams for flow.html
  _includes/
    topbar.html, sidenav.html, site-footer.html
    nav-lookup.html                Section, group, and link for a URL
    video-card.html, page-videos.html
    faq-item.html, page-faq.html
    arch-diagram.html, architecture-figure.html
    flow.html                      A flow diagram from diagrams.yml
    diagrams/                      Security and network diagrams
  _layouts/
    default.html, page.html, wide.html, home.html, hub.html
  start/, use/, scenarios/, deploy/, security/, reference/, community/
                                   Section landing pages
scripts/
  build_docs_media_worklist.py     Writes media_worklist.yml
  build_release_notes_pages.py     No longer writes a top-level heading
```

## Usage

### Add a page to the navigation

Add a link to the right group in `docs/_data/nav/<section>.yml`. The page then
shows in the sidebar, on the section's landing page, and in breadcrumbs, and
search files it under that section.

### Add a video

Add an entry to `docs/_data/videos.yml` with the YouTube id, a title in the
docs' voice, the kind, the date, the length, a summary, and the `pages` that
should show it. A community call also appears on `/community/calls/`. Any open
spot in `video_slots.yml` for one of those pages is filled by the same change.

### Reserve a spot for a video

Add an entry to `docs/_data/video_slots.yml` naming the page, the topic, and
what the recording should show. Readers see nothing; the spot appears on the
media status page.

### Add a screenshot

Place the media include where the image belongs, with `src`, `alt`, and a
`capture` note, then run:

```powershell
python .\scripts\build_docs_media_worklist.py
```

Save the image at `docs/images/<src>` and it appears on the next build.

### Add a FAQ question or a scenario

Add the question to `docs/_data/faq/<topic>.yml` with the `pages` it should
close, or the outcome to `docs/_data/scenarios.yml` with the page that walks
through it.

### Preview the site locally

```powershell
cd docs
bundle exec jekyll build -d "$env:TEMP\simplechat-docs\simplechat"
python -m http.server 4011 --bind 127.0.0.1 --directory "$env:TEMP\simplechat-docs"
```

Then open <http://localhost:4011/simplechat/>. Redirect pages point at the
published site, so following an old URL locally leaves localhost.

## Testing and validation

| Test | What it checks |
| --- | --- |
| `functional_tests/test_docs_redesign_media_and_nav.py` | Videos and video spots point at real pages; FAQ questions are complete; scenarios link to real pages; the media worklist is current; no video player or third-party embed; the media include never renders a placeholder; page bodies don't repeat their title; built pages have exactly one title and show no placeholder |
| `functional_tests/test_docs_capability_slides.py` | Every presentation slide has a recorded disposition and fingerprint, and no page, feature entry, or built page shows one |
| `functional_tests/test_docs_site_quality.py` | Every navigation target exists, and the nav files and section list agree |
| `ui_tests/test_docs_showcase_pages.py` | 56 pages at 1440px and 390px: one title, page-specific content, no sideways overflow, the top bar, the sidebar with the page's section open (beside the page or as a drawer), the breadcrumb, and home page search; plus 16 old URLs that must redirect to their new pages |
| `ui_tests/test_docs_capability_slides.py` | Former slide pages show no slides; screenshots keep their aspect ratio and open in the lightbox |
| `ui_tests/test_docs_site_responsive.js` | 11 pages at five sizes from 360px to 1920px: no overflow, reachable search and navigation, search relevance, the phone search sheet, no placeholders for readers, the media status lists, and no external scripts or styles |

Built-page checks need a built site: set `SIMPLECHAT_DOCS_SITE_ROOT` to the
built `simplechat` folder. Browser tests need `SIMPLECHAT_DOCS_BASE_URL`, such as
`http://localhost:4011/simplechat`. Without them those checks skip, as they do in
CI.

Before release, every reader page of the built site (442, leaving out redirect
pages and sample code) was also loaded at 390px and 360px wide; none was wider
than the screen.

`ui_tests/check_docs_links.js` checked 80,136 links on 493 built pages. It
reports 32 broken targets, all of which existed before this change (it fixed
2): published pages that link to engineering notes the site excludes, and
repository-relative links in the published assessment plan.

### Known limitations

- 66 screenshots and all 44 reserved video spots are still to be captured or
  recorded. Readers don't see the gaps; the media status page lists them.
- Many page bodies still call the Modern interface "V2".
- Latest-release page titles are generated in title case.
- The guides still need more user and admin workflows, scenarios written as
  goals, an actions catalog that says when to use each action, and in-depth
  pages on orchestration and workflows. The navigation, scenario, and FAQ data
  files are split so that work can proceed in parallel without conflicts.
