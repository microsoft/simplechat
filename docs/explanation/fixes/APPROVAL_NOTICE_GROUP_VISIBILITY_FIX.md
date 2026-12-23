# Approval Notice Group Visibility Fix (v1.0.419)

## Issue

Every member of a group could see the notification that asks approvers to decide a request about that group. It names the person who asked, what they asked for and their reason, and its data holds their email address. It was meant for the people who can decide the request.

This covered requests to delete a group or its documents, to transfer or take ownership, to release a legal hold, and to delete an item on hold. A transfer also has a notice for the proposed new owner, which other members saw too.

Members could only read the notice. Opening and deciding a request are checked separately, and were not affected. An approver who is also a member saw the same notice twice.

Fixed in version: **1.0.419**, tracked in `application/single_app/config.py`.

## Root cause

A notice for named people or roles is saved with the scope `assignment` and also carries the group it is about. `get_user_notifications` checks who such a notice is for, but it first added every notice that carried one of the reader's groups, whatever its scope.

## Technical details

### Files modified

- `application/single_app/functions_notifications.py`: the group and public workspace reads leave out notices with the scope `assignment`. The step that checks who they are for is unchanged, and is now the only way to see one. No public workspace notice was affected. The same rule is applied there so that a later one isn't.

Notices for a whole group, such as team workflow alerts, are unchanged. The fix applies to notices already saved, so no data has to change.

### Tests

`functional_tests/test_notifications_status_and_search_filters.py`:
- a member can't see, count or find by search a notice for named people, in a group or a public workspace;
- the people and roles it is for still see it, once.

## Validation

| | Before | After |
|---|---|---|
| Group member who can't decide | Saw the request, its reason and who asked | Doesn't see it |
| Group owner | Saw it twice | Sees it once |
| Administrator who isn't a member | Saw it once | Sees it once |
