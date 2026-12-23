# Live Dictation: WebSocket Refused by the Same-Origin Check Behind App Service

## Issue

On a deployment on App Service on Linux, **Test live dictation** reported Blocked and live
dictation fell back to record-and-upload. Application Insights showed the WebSocket requests
reaching SimpleChat and SimpleChat answering 403: `[CSRF] Blocked state-changing request with
invalid same-origin boundary.` with reason `origin mismatch`, no `Sec-Fetch-Site`, and an Origin
present. The request URLs were recorded as `http://<app host>/api/speech/live`.

**Root cause:** the same-origin guard that protects the live dictation routes. Browsers sent no
fetch metadata on the WebSocket handshake, so the guard compared the Origin with the site's own
address. App Service ends HTTPS before the request reaches the app, so the app saw itself as
`http://<host>` while the page's Origin was `https://<host>`. The guard used `X-Forwarded-Proto`
only together with `X-Forwarded-Host`, which App Service on Linux does not send, so the real
scheme never entered the comparison. Ordinary requests were unaffected: they carry
`Sec-Fetch-Site: same-origin`.

The spoken-replies and dictation model pickers also showed the image generation migration note
("Image generation is managed through AI Connections.").

**Version:** 1.0.302

## Technical Details

### Files modified

| File | Change |
| --- | --- |
| `application/single_app/app.py` | For a WebSocket handshake, the Origin is compared exactly against this site's own hosts at the scheme the site is really served at (`_websocket_site_scheme`): `X-Forwarded-Proto` when present, otherwise https when running on App Service (`WEBSITE_HOSTNAME` set), otherwise the request's own scheme. When the site is served over https, an http Origin on its own host is refused (`_websocket_allowed_origins`), so a downgraded page cannot open a socket. Configured trusted origins still apply; fetch metadata still decides first; non-WebSocket requests are unchanged. The blocked-request record now carries `websocket_handshake`, the normalized `origin`, the `allowed_origins` and `forwarded_proto`. |
| `application/single_app/route_backend_v2.py` | The capability-models payload carries a migration notice only for image generation and embeddings. |
| `functional_tests/test_live_dictation_websocket_origin.py` | New. Runs the real guard functions in a Flask request. |
| `functional_tests/test_speech_provider_choice.py` | Checks the migration notice is limited to the image picker. |

### Why not trust X-Forwarded-Proto for every request

The app does not apply a proxy fix, and changing how every request derives its scheme would reach
far beyond this route. The change is limited to WebSocket handshakes, where the Origin comparison
is the only check. App Service always offers HTTPS, and the Bicep and Terraform deployers set
HTTPS only. On an app that still serves plain http, a page opened over http gets a refused socket
and voice input records and uploads; it is never the other way round.

### Impact

Live dictation and **Test live dictation** connect on App Service. A gateway in front of
SimpleChat must still pass WebSockets.

## Validation

- `test_live_dictation_websocket_origin.py`: the beta deployment's request (https Origin, app on
  http, no forwarded host or scheme, on App Service) is accepted; `X-Forwarded-Proto: https` is
  honored with or without App Service; an http Origin on the site's own host is refused when the
  site is served over https; local development keeps the request's scheme; other hosts,
  subdomains, ports, `ws:` and `null` origins are refused; non-WebSocket requests keep the exact
  rule; fetch metadata decides first.
- `test_csrf_state_changing_route_guard.py`, `test_live_dictation_streaming.py`, the logging
  tests and `test_speech_provider_choice.py` pass.
- Before: 403 `origin mismatch` for every live dictation and probe handshake. After: accepted.
