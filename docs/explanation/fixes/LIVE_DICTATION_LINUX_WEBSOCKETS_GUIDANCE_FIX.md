# Live Dictation: No App Service Web Sockets Setting on Linux

## Issue

The live dictation docs and the admin **Test live dictation** check told administrators to turn
on **Web sockets** for the App Service (**Configuration** > **General settings**), and the
deployers set it. SimpleChat runs on App Service on Linux, where WebSockets are always accepted:
the `webSocketsEnabled` setting applies to Windows apps only and has no effect on Linux. Existing
deployments needed no change, and the guidance sent administrators looking for a switch that does
nothing.

**Root cause:** the setting was assumed to apply to every App Service. Microsoft's App Service on
Linux FAQ states that `webSocketsEnabled` doesn't apply to Linux apps because WebSockets are
always enabled there.

**Version:** 1.0.301

## Technical Details

### Files modified

| File | Change |
| --- | --- |
| `application/v2_ui/src/lib/liveDictationProbe.ts` | The Blocked steps no longer point at App Service. They say App Service on Linux always accepts WebSockets and point at what can block them: Application Gateway, Front Door, API Management, or a proxy or firewall. Shared by the V2 and classic admin pages. |
| `application/v2_ui/src/lib/dictationEngines.ts` | Comment only. |
| `deployers/bicep/modules/appService.bicep`, `appServiceNativePython.bicep`, `deployers/bicep/main.json`, `deployers/terraform/main.tf`, `deployers/azurecli/deploy-simplechat.ps1` | The redundant Web sockets setting is removed; every deployer creates a Linux app. `deployers/version.txt` 1.0.48. |
| `docs/admin/knowledge.md`, `docs/deploy/manual/upgrading-the-application.md`, `docs/guides/azure-speech-managed-identity-setup.md`, `docs/explanation/features/LIVE_DICTATION.md` | No App Service step; the gateway guidance stays. |
| `functional_tests/test_live_dictation_streaming.py` | Checks the deployers do not set it and the Blocked steps do not ask for it. |

### Impact

Nothing changes for users or existing deployments. Live dictation works on any SimpleChat
deployment whose gateway (if any) passes WebSockets, exactly as before.

## Validation

- `test_live_dictation_streaming.py` and the deployer and docs tests pass; V2 typecheck clean.
- Before: the Blocked result's first step was "set Web sockets to On". After: it explains that App
  Service on Linux always accepts WebSockets and lists the gateway and network checks.
