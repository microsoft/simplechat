# Deployer Predeploy Step Labels Fix - Version 1.0.86

## Issue and root cause

The `predeploy` hook in `deployers/azure.yaml` printed its progress as
`[1/4]`, `[2/4]`, `[3/5]`, `[4/5]`, `[5/5]`. The hook has five steps; the first
two labels kept the old total of four from before the background-tasks step was
added. The mismatch was in both the POSIX and the Windows hook, and on screen it
looked like a bug.

**Fixed in version: 1.0.86**, recorded in `application/single_app/config.py`.
**Deployer version: 1.0.44**, recorded in `deployers/version.txt`.

## Technical details

### Files modified

- `deployers/azure.yaml`: the first two `predeploy` labels now read `[1/5]`
  ("Stopping web service") and `[2/5]` ("Building image in ACR Tasks") in both
  the POSIX and Windows hooks.
- `deployers/version.txt`: `1.0.43` -> `1.0.44`.
- `functional_tests/test_deployer_hook_step_labels.py`: new test.

The change is to echoed text only. No command, condition or ordering in any hook
changed.

The `postprovision` and `postup` hooks were checked and already number their
steps consistently (`[1/4]`..`[4/4]` in both shells).

### Testing

`functional_tests/test_deployer_hook_step_labels.py` parses `azure.yaml`, and for
every hook script that prints step labels asserts that the labels share one
total and run 1..N in order.

## Validation

Before: `[1/4] [2/4] [3/5] [4/5] [5/5]` in `predeploy` (POSIX and Windows).

After: `[1/5] [2/5] [3/5] [4/5] [5/5]` in both, matching the five steps the hook
runs.
