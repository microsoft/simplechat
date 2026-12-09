# Yamcs Action Settings Appear in the Action Dialog Fix

Version: 1.0.149
Fixed in: 1.0.149

## Issue

Choosing **Yamcs** as the action type in the Add/Edit Action dialog showed no Yamcs
settings: no server URL, instance, authentication or **Test Yamcs Connection** button. A
Yamcs action could not be configured from the dialog. The Microsoft Decision-1 dialog was
affected too: its review warning and settings sat inside the Yamcs block.

## Root cause

In `templates/_plugin_modal.html`, the Decision-1 section's introduction was never closed.
The `yamcs-config-section` div opened inside `microsoft-decision-config-section`, and the
closing tags that followed shifted every block after it.

The dialog shows one section per action type and hides the others with `d-none`
(`showConfigSectionForType` in `plugin_modal_stepper.js`). When Yamcs was chosen, its
section lost `d-none`, but its parent, the Decision-1 section, kept it. So nothing in the
Yamcs section was visible.

## Technical details

### Files modified

- `application/single_app/templates/_plugin_modal.html`: the Decision-1 introduction
  closes before the Yamcs section opens, and the Yamcs introduction moves to the start of
  its own section. The two sections are now siblings, like every other action type's
  section. No field, ID or script changed.
- `functional_tests/test_plugin_modal_config_sections_structure.py`: new test (below).
- `application/single_app/config.py`: version 1.0.149.

### Preventing the class

The new test parses the template's div tree and reads the section map from
`showConfigSectionForType`, so a new action type is covered without editing the test. It
checks that:

- the template's divs are balanced;
- no `*-config-section` div sits inside another, except the Microsoft 365 source cards,
  which belong inside the Microsoft Graph section by design (listed in the test);
- every section the dialog toggles appears once, and all share one parent;
- each type's Test Connection result sits inside that type's section;
- no Yamcs element sits under the Decision-1 section.

## Validation

- On the fixed template, all five checks pass.
- On Development's template before the fix, four fail. They name `yamcs-config-section`
  as inside `microsoft-decision-config-section`, give it a different parent from the other
  19 sections, and place `yamcs-test-connection-result` outside the Yamcs section.

| | Before | After |
|---|---|---|
| Yamcs chosen | Empty Step 3; no Yamcs fields | Yamcs fields and Test Yamcs Connection shown |
| Decision-1 chosen | Yamcs introduction mixed into its block | Decision-1 fields only |
