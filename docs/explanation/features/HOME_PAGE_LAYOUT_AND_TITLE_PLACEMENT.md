# Home Page Layout and Title Placement

## Overview

Administrators can now choose where the application title appears, how wide the home page text may grow, and how the text is laid out: individual passages can be aligned on their own, set side by side in columns (plain or as cards), and Markdown tables render in every interface.

Before this, one switch (**Hide Application Title**) hid the title everywhere at once. With a logo that already contains the name, that forced a choice between a title-less sidebar and a home page that showed the name twice: once in the logo and again in the heading under it. The home page text was also limited to a 768 px column in V2, with one alignment for the whole text.

**Version:** 0.261.535

**Dependencies:** none new. V2 keeps using `react-markdown` with `remark-gfm`. The classic interface uses `markdown2` (now with its `tables` extra for the home page text) and `bleach`.

## Technical Specifications

### Settings

| Setting | Values | Default | Replaces |
|---|---|---|---|
| `show_app_title_in_navigation` | boolean | `true` | `hide_app_title` |
| `show_app_title_on_home_page` | boolean | `true` | `hide_app_title` |
| `show_app_title_on_public_pages` | boolean | `true` | `hide_app_title` |
| `landing_page_content_width` | `narrow`, `standard`, `wide`, `full` | `standard` | new |
| `landing_page_alignment` | `left`, `center`, `right` | `left` | now the *default* alignment |

Content widths: narrow 640 px (40rem), standard 768 px (48rem, V2's original column), wide 1040 px (65rem), full (no limit).

**Migration.** `normalize_app_title_visibility_settings` in `functions_settings.py` runs when settings load, before the defaults merge. A stored `hide_app_title` sets each of the three switches that is not already stored to its inverse, then the retired key is removed. An install that had the title hidden keeps it hidden everywhere until an administrator turns a place back on.

Where each switch applies:

| Switch | Classic | Modern standalone pages | V2 |
|---|---|---|---|
| Navigation | sidebar and top bar (`_sidebar_nav.html`, `_top_nav.html`) | – | sidebar brand (`Sidebar.tsx`) |
| Home page | – (the classic home page never had a title heading) | landing heading (`modern/landing.html`) | home heading (`HomePage.tsx`) |
| Public pages | `login.html`, `terms_of_use.html`, `access_restricted.html` | brand header (`modern/standalone_base.html`) | terms and access restricted pages (their payloads keep `hide_app_title`, now derived from this switch) |

### Layout blocks

Block fences sit on lines of their own:

```
:::center
## Welcome
This passage is centered whatever the default alignment is.
:::

:::columns cards
### Ask
Answers with citations.
+++
### Search
Find passages across workspaces.
:::
```

- `:::left`, `:::center`, `:::right` align the lines up to the closing `:::`.
- `:::columns` sets passages side by side, separated by `+++`. `:::columns cards` draws each column as a card. Up to four columns sit in one row; more wrap. On a phone the columns stack.
- Blocks nest up to three deep. A fence inside a fenced code block, a `+++` outside a columns block and a `:::` with nothing open are ordinary text. A block left open closes at the end of the text. Text with no fences renders exactly as before.
- Markdown tables work in every interface. On a narrow screen a wide table scrolls inside its own box.

Three parsers implement the same grammar:

| File | Used by |
|---|---|
| `application/single_app/functions_landing_layout.py` | classic home page and modern standalone landing page (server-rendered) |
| `application/v2_ui/src/lib/landingLayout.ts` | V2 home page and the V2 Admin Settings preview |
| `application/single_app/static/js/admin/admin_landing_layout.js` | classic Admin Settings editor preview |

`functional_tests/test_landing_page_layout_blocks.py` checks that the three use the same patterns and limits.

**Security.** The wrappers come from a fixed set of class names chosen by the parser, never from the text. Every passage still goes through the existing sanitizer: `markdown_filter` (bleach) on the server, `react-markdown` without raw HTML in V2, and DOMPurify in the classic admin preview.

### Styling

- Classic and modern standalone pages: `static/css/landing-layout.css` (widths, alignment, columns, cards, tables). Colors are derived from `currentColor`, so the same rules work in light and dark mode.
- V2: Tailwind classes in `components/ui/PlainMarkdown.tsx` (opt-in `layoutBlocks` prop). Columns use container queries, so they stack in the narrow admin preview as well as on a phone.

### Files changed

- Settings and payloads: `functions_settings.py`, `admin_settings_fields.py`, `route_backend_v2.py`, `route_access_restriction.py`, `route_frontend_admin_settings.py`, `app.py`
- Classic templates: `index.html`, `_sidebar_nav.html`, `_top_nav.html`, `login.html`, `terms_of_use.html`, `access_restricted.html`, `admin/_panes/branding.html`, `admin_settings.html`, `modern/landing.html`, `modern/standalone_base.html`
- V2: `HomePage.tsx`, `Sidebar.tsx`, `PlainMarkdown.tsx`, `fields.tsx`, `AdminSettingsPage.tsx`, `lib/landingLayout.ts`, `lib/types.ts`, `lib/adminFields.ts`, `lib/termsOfUse.ts`

## Usage

1. Open **Admin Settings → Branding** (classic) or **Admin Settings → Appearance** (V2).
2. Under the title switches, turn off **Show Title on Home Page** when the logo is a wordmark; keep **Show Title in Navigation** on to keep the name in the sidebar.
3. Under **Home Page Text**, pick a **Content Width**, and use **Default Alignment** for the text as a whole.
4. Turn on the Markdown editor. Select lines and press **Center** (or Left/Right) to wrap them in an alignment block; use **2 columns**, **3 columns**, **Cards** and **Table** to insert templates. **Cards** inserts three `:::columns cards` columns, each drawn as a card; add or remove `+++` sections for more or fewer cards.
5. Check the preview under the editor, then save.

## Testing and Validation

- `functional_tests/test_landing_page_layout_blocks.py`: grammar (plain text, alignment, columns, nesting, depth limit, code fences, stray and unclosed fences), rendering through the real `markdown_filter` including sanitizing inside blocks, column cap, tables, width and alignment normalization, the parity of the three parsers, and the `hide_app_title` migration.
- `functional_tests/test_modern_standalone_pages.py`: the landing page's width class, stylesheet and rendered blocks, and the home and public-page title switches acting independently.
- `functional_tests/test_v2_bootstrap_branding_and_navigation.py`: the bootstrap payload's title switches and content width.
- `test_classic_toolbar_cards_button_inserts_cards` runs the classic toolbar's Cards button in Node and parses what it inserts; `test_v2_toolbar_offers_cards_action` checks the V2 toolbar offers the same block (0.261.547).
- Checked by hand: the V2 home page at Wide width with cards and a table, the same page at 375 px (columns stack, no horizontal scroll), and the V2 admin toolbar inserting blocks into the text and the preview showing them.

**Limitations**

- The classic Bootstrap home page has never shown a title heading, so **Show Title on Home Page** affects only the modern standalone landing page and V2.
- A block opened past the depth limit stays as text, but its closing `:::` then closes the enclosing block.
- The V2 column breakpoints follow the width of the text area (container queries); the classic pages follow the window width. At the same widths they agree closely but not exactly.
