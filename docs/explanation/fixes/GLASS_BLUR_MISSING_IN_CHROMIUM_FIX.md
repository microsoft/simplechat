# Glass Blur Missing in Chromium Browsers Fix

## Header

**Issue:** The V2 glass surfaces (`.glass`, `.glass-raised`, `.glass-modal`) blurred what was behind them in Safari but not in Chrome, Edge or Android Chrome. The local dev server blurred in every browser, so the difference showed only in deployed builds.

**Root cause:** `theme.css` listed the standard `backdrop-filter` before `-webkit-backdrop-filter` in each glass rule. `@tailwindcss/vite` runs Tailwind's optimizer (Lightning CSS) only in a production build, and in that order the optimizer keeps only the last declaration, the `-webkit-` one. Chromium reads only the standard property, so the CSS that shipped had no blur for it:

```css
.glass{background-color:var(--surface-1);border:1px solid var(--edge);-webkit-backdrop-filter:blur(var(--blur-glass)) saturate(180%);box-shadow:var(--shadow-glass)}
```

With `-webkit-backdrop-filter` listed first and the standard property last, the optimizer keeps both.

**Version:** 0.261.561

## Technical Details

### What changed once the blur worked

A `backdrop-filter` other than `none` makes an element the containing block for its fixed-position descendants and a stacking context. Chrome never applied the blur before, so three kinds of surface behaved differently there once it did:

1. **The account menu on the collapsed rail.** The menu hangs past the rail's edge. With the rail a stacking context, the composer was drawn over the menu and the message list took its clicks.
2. **The viewers a reply opens** (citation, diagram lightbox and editor, chart editor, image lightbox and editor). They are `fixed inset-0` dialogs rendered inside the reply. A reply shown in a glass panel (the conversation drawer, the plan editor, the artifact preview) got its viewer confined to that panel.
3. **Cards in a page.** GlassPanel's default elevation, `SectionCard` and the editor sections all used `.glass`; the Admin Settings page draws 113 of them. `AdminModal`, the shell of the Admin Settings dialogs, renders in place, so a dialog opened from a card covered only that card. On a test deployment, with the blur applied in the page, "Add a connection" in AI Connections measured 529,261 876×1499: the card's own box. With the shipped CSS it measured 0,0 1440×900. A menu that hangs past a card's edge would also have been drawn under the next card.

### Changes

- **Declaration order** (`theme.css`): every `backdrop-filter` pair lists `-webkit-` first, including the `prefers-reduced-transparency` rule, which now turns the blur off in every engine. A comment on `.glass` records why.
- **Rail** (`Sidebar.tsx`): the desktop rail takes `has-[#sidebar-account-menu]:z-40`. The account menu panel exists only while it is open, so the rail rises above the page exactly while the menu hangs past it.
- **Reply viewers** (`MarkdownOverlay.tsx`, new): portals a viewer into the modal dialog the reply sits in, so it stays above the plan editor's `z-[70]`, or into the body otherwise. Its wrapper is `display: contents` and carries the reply's markdown typography, which the viewers have always inherited from the reply. That typography moves from `AssistantMarkdown.tsx` to `lib/markdownTypography.ts`, unchanged. `CitationChip`, `InlineChart`, `MermaidDiagram` and `InlineImageProposal` wrap their viewers in it.
- **Cards** (`theme.css`, `primitives.tsx`, `SectionCard.tsx`, `WorkspaceEditorFrame.tsx`): a new `.glass-card` class has the `.glass` surface, edge and shadow without the blur. GlassPanel gains a `card` elevation and makes it the default. `SectionCard` and the editor's collapsible section use the class. The blurred `glass` elevation stays for chrome that content passes under. A card has only the page backdrop behind it: three radial gradients 45 to 60rem wide, which look the same blurred or not. So the cards look in Chrome as they always have. In Safari they stop blurring, with nothing to see either way. Like `.glass`, the card paints `var(--surface-1)`, so it follows the glass opacity admins set under Appearance (0.261.559).
- **Opaque drawer on phones** (`theme.css`): `glass-solid`, which makes the conversation drawer opaque below the xl breakpoint (0.261.556), also sets the blur to `none`. Nothing shows through it, and on a phone it covers nine tenths of the screen.

### Files modified

| File | Change |
|------|--------|
| `application/v2_ui/src/styles/theme.css` | Declaration order, `.glass-card`, `glass-solid` without blur, reduced transparency |
| `application/v2_ui/src/components/ui/primitives.tsx` | `card` elevation, now GlassPanel's default |
| `application/v2_ui/src/components/ui/SectionCard.tsx` | Card surface |
| `application/v2_ui/src/components/workspace/WorkspaceEditorFrame.tsx` | Card surface on the collapsible section |
| `application/v2_ui/src/components/layout/Sidebar.tsx` | Rail rises while its account menu is open |
| `application/v2_ui/src/components/chat/MarkdownOverlay.tsx` | New: draws reply viewers outside glass panels |
| `application/v2_ui/src/lib/markdownTypography.ts` | New: the reply typography, shared |
| `application/v2_ui/src/components/chat/AssistantMarkdown.tsx` | Uses the shared typography |
| `application/v2_ui/src/components/chat/CitationChip.tsx` | Viewer through `MarkdownOverlay` |
| `application/v2_ui/src/components/chat/InlineChart.tsx` | Viewer through `MarkdownOverlay` |
| `application/v2_ui/src/components/chat/MermaidDiagram.tsx` | Viewers through `MarkdownOverlay` |
| `application/v2_ui/src/components/chat/InlineImageProposal.tsx` | Viewers through `MarkdownOverlay` |
| `functional_tests/test_v2_glass_backdrop_filter_build.py` | New functional test |
| `application/single_app/config.py` | Version 0.261.561 |

### Cost on phones

The share of a 390×844 screen each surface blurs, measured on a test deployment with the fixed stylesheet applied in the page:

| Surface | Share of the screen | Notes |
|---------|---------------------|-------|
| Chat header and composer | 23% (7% and 16%) | Both sit over the scrolling message list, so they are blurred again while it scrolls. |
| Conversation drawer, when open | 90% at 16px | Opaque below xl since 0.261.556 (`glass-solid`), so this fix turns its blur off there. |
| Navigation sheet, when open | 72% at 24px | `glass-modal`, behind a 97% opaque surface. Left as it is. |
| Cards on the Admin Settings page | none | The 113 cards would each have been a blurred layer. |

iPhones have always drawn the chrome blur, because Safari kept `-webkit-backdrop-filter`. Android Chrome now draws the same. `prefers-reduced-transparency: reduce` turns the blur off for every glass class. Frame rates on an Android phone were not measured.

### Testing

`functional_tests/test_v2_glass_backdrop_filter_build.py`:

- every `backdrop-filter` pair in `theme.css` lists `-webkit-` first with the same value, including `glass-solid` and the reduced-transparency rule;
- the production pipeline keeps both declarations on `.glass`, `.glass-raised` and `.glass-modal`, and `none` for both under reduced transparency and in `max-xl:glass-solid`. The test builds `theme.css` with Tailwind compile, Lightning CSS optimize and esbuild minify for Vite's target, from `application/v2_ui/node_modules`. `.glass-card` ships with the glass surface, edge and shadow and no blur, and the rail's `z-40` rule is built;
- GlassPanel defaults to the card, and `SectionCard` and the editor sections use it;
- the rail's raise is tied to the account menu panel's id, and that panel exists only while open;
- every viewer a reply opens goes through `MarkdownOverlay`, which keeps the reply's typography.

Run against the previous `theme.css`, the build test fails.

### Impact

- Chrome, Edge and Android Chrome blur the rail, headers, composer, drawers, menus and dialogs as Safari does.
- Cards in a page look as they did in Chrome. In Safari they no longer blur the page backdrop.
- The dialogs, menus and viewers checked below open where they did before.

## Validation

### Before and after

| Check | Before | After |
|-------|--------|-------|
| `.glass` in the production CSS | `-webkit-backdrop-filter` only | Both declarations |
| Reduced transparency in the production CSS | `-webkit-backdrop-filter:none` only | Both declarations `none` |
| Account menu on the collapsed rail, with the blur | Composer drawn over it; the message list took its clicks | Menu on top |
| Citation, diagram and chart viewers from a reply in the drawer or a z-[70] dialog (local harness, 1440×900 and 390×844), with the blur | Confined to the panel | Full window, above the dialog |
| "Add a connection", with the blur on cards | 529,261 876×1499 (its card) | 0,0 1440×900 (card without blur; harness: AdminModal from a `SectionCard` and a default GlassPanel) |

### Chat surfaces

On a test deployment, the fixed stylesheet was applied in the page at 1440×900 and 390×844. Each screen was then audited for positioned elements whose position, or the element drawn on top of them, differs with the blur on and off. It found no differences for:

- the composer's approval mode, model and agent menus;
- the participants and conversation details dialogs;
- the conversation drawer and its tabs;
- the phone navigation sheet and its account menu;
- the phone conversation actions menu.

### Known limitations

- The navigation sheet and dialogs (`glass-modal`) still blur behind a 97% opaque surface; on a phone the open sheet blurs 72% of the screen. Dropping that blur is a design decision.
- For cards to blur again, every dialog a card renders in place (such as `AdminModal`) would first need to render through a portal. Menus in cards would also need to stop hanging past the card's edge.
