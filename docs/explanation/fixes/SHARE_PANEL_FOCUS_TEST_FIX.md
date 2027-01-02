# The share panel browser test no longer depends on timing

Fixed in version: **1.0.430**

## Issue

`ui_tests/test_v2_orchestration_planning_retry.py::test_mobile_share_dialog_does_not_remain_inside_inert_chat`
failed now and then on pull request checks, with the panel's search box reported as not focused.
It failed on three pull requests in two days, on code that did not touch it.

## Root cause

On a phone-sized screen the test opens the navigation, chooses **Share** for a conversation, then
focuses the search box of the participants panel and checks that it holds the focus.

Two things happen after **Share** is chosen, a render apart:

1. The participants panel appears.
2. The navigation closes, and its effect hands the focus back to the button that opened it
   (`Sidebar.tsx`).

When the test focused the search box before step 2, the hand-back took the focus to the
**Open navigation** button and the check failed. When it focused after step 2, the check passed.
On a developer machine the test is almost always late enough. On a busy runner it is a toss-up.

Recorded in the page itself, with the search box focused the moment it appeared:

| Moment | Element holding the focus |
| --- | --- |
| Before | The conversation's row in the navigation |
| Right after the early focus | The search box |
| 3 ms later | The **Open navigation** button |

A focus made after that stays on the search box.

## Fix

The test waits until the **Open navigation** button holds the focus, which is the hand-back, and
focuses the search box after it. Only the test changes.

## Files modified

| File | Change |
| --- | --- |
| `ui_tests/test_v2_orchestration_planning_retry.py` | Wait for the navigation's focus hand-back before focusing the search box |
| `application/single_app/config.py` | Version 1.0.430 |
| `docs/explanation/release_notes.md`, `docs/explanation/release-notes/` | Release note |

## Validation

| Check | Before (1.0.428) | After (1.0.430) |
| --- | --- | --- |
| Search box focused the moment it appears | Loses the focus to the button 3 ms later | |
| Search box focused after the button holds the focus | | Keeps the focus |
| `ui_tests/test_v2_orchestration_planning_retry.py` | 15 passed on a developer machine; failed on three pull requests' checks | 15 passed |

## Impact

No change for people who use SimpleChat or for administrators. The browser test shard that holds
this test fails less often.

One thing this showed and did not change: after **Share** is chosen on a phone-sized screen, the
focus rests on the **Open navigation** button and not inside the panel that just opened.
