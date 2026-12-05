# Plan Panel See-Through on Phones Fix

**Version:** 0.261.556

## Issue

On a phone (checked at 390 × 844 on `/v2/chat`), the Orchestrate plan panel showed the chat straight through it. With the panel open over a plan waiting for approval, the user's message bubble, the plan card and its Approve button sat behind the plan text, so neither layer could be read. Dark mode was worse than light. Desktop was not affected.

The plan panel is one mode of the conversation drawer, so its other modes (Contents, Documents, Context) had the same fault on phones.

## Root Cause

The drawer (`ConversationDrawer.tsx`) is an `<aside>` with the `glass` surface. From the `xl` breakpoint (1280 px) it is `static` and sits beside the chat, with only the page backdrop behind it. Below `xl` it is `absolute` and lies over the chat, but it kept the same surface, `--surface-1`: white at 62% opacity in light mode and at 5.5% in dark mode. Nothing in the drawer's narrow-width styles gave it a surface of its own.

The glass is also meant to blur what is behind it. In the CSS that ships it does not in Chromium browsers: the production build's optimizer (Tailwind's `optimize`, which runs Lightning CSS) reduces each glass rule's `backdrop-filter` and `-webkit-backdrop-filter` pair to the `-webkit-` declaration alone, which Chrome and Edge ignore. So on Android Chrome the chat showed through the drawer sharp, not blurred. The blur alone would not have fixed the panel: in dark mode a 5.5% film over a blurred bubble still shows the bubble almost at full strength.

The fault was confirmed with the panel settled, not partway through opening: no animations were running, the drawer's opacity was 1, its background `rgba(255, 255, 255, 0.62)` and its `backdrop-filter` `none`.

## Technical Details

### Files Modified

- `application/v2_ui/src/styles/theme.css`: new `glass-solid` utility, declared with `@utility` so a breakpoint variant can apply it. It paints the page backdrop (`--backdrop-base`) under the glass surface (`--surface-1`, as a one-color gradient layer).
- `application/v2_ui/src/components/chat/ConversationDrawer.tsx`: the drawer takes `max-xl:glass-solid`, the breakpoint below which it lies over the chat (`xl:static` above it).
- `application/single_app/config.py`: version 0.261.556.
- `functional_tests/test_v2_conversation_drawer_phone_surface.py`: new test.

### Why this surface

- It is the color the drawer has beside the chat on desktop (the glass over the page backdrop, without the backdrop's faint tint), and it is opaque: `--backdrop-base` is always a `#RRGGBB` color, because the client and the server accept custom palette colors only in that form.
- It is built from theme tokens, so light, dark and custom color schemes each get their own solid version: a custom palette sets `--backdrop-base` from its page background and `--surface-1` from its panel color.
- The drawer's cards (`glass-flat`) and hairlines (`border-edge`, translucent white in light mode) sit on the same color they do on desktop. A plain `--surface-solid`, pure white in light mode, would have hidden them.
- `glass-modal` (97% opaque) was not enough: without the blur, 3% of the chat still shows as ghost text.

### Impact

- Below 1280 px the drawer is opaque in every mode: Plan (Run and Map), Contents, Documents and Context.
- From 1280 px nothing changes. The built stylesheet differs from the 0.261.553 one only by the new rule, which applies below `80rem`.
- The missing `backdrop-filter` in production builds affects every glass surface in Chromium browsers. It is not changed here.

## Validation

- `test_v2_conversation_drawer_phone_surface.py` checks three things:
  - the drawer takes `glass-solid` exactly below the breakpoint where it lies over the chat, and nowhere else;
  - the utility lays the glass over a backdrop that every color scheme sets as `#RRGGBB`;
  - `theme.css` compiled with the production pipeline (Tailwind compile, Lightning CSS optimize, esbuild minify) keeps both declarations, inside `@layer utilities`, under the below-`80rem` media query, with `.glass` unchanged.

  All three pass with the fix and fail on unchanged Development. The 13 other functional tests that read `theme.css` or `ConversationDrawer.tsx` pass, and the V2 type check is clean.
- Browser check at 390 × 844 on the beta deployment (0.261.553). Its stylesheet was byte for byte the branch's build without the new rule, so the branch's built stylesheet and the drawer's new class were applied to the live page:

  | | Before | After |
  | --- | --- | --- |
  | Light | `rgba(255, 255, 255, 0.62)`, chat legible through the panel | `rgba(255, 255, 255, 0.62)` over `rgb(238, 242, 251)`, nothing behind it visible |
  | Dark | `rgba(255, 255, 255, 0.055)`, chat at almost full strength | `rgba(255, 255, 255, 0.055)` over `rgb(7, 11, 24)`, nothing behind it visible |
  | Custom palettes (one light, one dark) | as light and dark | each palette's panel color over its own page background, opaque |
  | 1280 px and 1440 px | static, `rgba(255, 255, 255, 0.62)` | unchanged; at 1279 px the drawer lies over the chat and is solid |
