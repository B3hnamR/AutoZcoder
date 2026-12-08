# ZCode protocol notes (4.0.0 capture 2026-11-23; 3.16.x history retained)

Evidence: six retained model captures and OAuth/billing flows, plus the installed
ZCode client's `resources/glm/zcode.cjs` bundle and `resources/app.asar` archive.
No live credential values are included in this document or the committed fixtures.

## Messages

`POST https://zcode.z.ai/api/v1/zcode-plan/anthropic/v1/messages`

The same coding-plan JWT is sent as `Authorization: Bearer ...` and `x-api-key`.
Anthropic version is `2023-06-01`; beta is
`mid-conversation-system-2026-04-07`. Fingerprinting matches the captured
ZCode UA, version, platform, agent and session headers. Native Anthropic blocks
are kept intact. OpenAI requests are converted at the transport boundary.
Both routes carry ZCode's default three-block system envelope (identity,
harness, output style). Existing native bootstrap blocks are preserved without
duplication. 4.0.0 keeps `role: system` turns inside `messages` (after the user
turn) instead of merging them into the style block, and every image block is
followed by an `[Image: source: ...]` marker text block. The newest user turn's
last block is marked `cache_control: ephemeral`. Model requests include
HTTP-Referer and put the device id in `metadata.user_id`
(`{"device_id","account_uuid","session_id"}`); no `X-Device-Mid` header is sent
on messages. Billing/OAuth requests still use `X-Device-Mid`. See
[the 3012 investigation](../troubleshooting/DIAGNOSIS-3012.md) for the resolved initialization issue.
The coding-plan catalog is separate from `chat.z.ai/api/models` and the API-key
providers. GLM-5.4 and GLM-5.3-Flash are supported; GLM-5.4 is the only
model that needs a bare wire id (`glm-5.4`).

## OAuth: correction to the audit prose

The installed client's `Xdn`/OAuth broker implementation generates a 32-byte
random hex poll token **before** `POST /oauth/cli/init`. It sends that value as
Bearer authorization, with JSON `{ "provider": "zai" }`. The response returns
`flow_id`, `authorize_url`, `expires_at`, `poll_interval_sec`, and sometimes a
`poll_token` echo.

The echoed `poll_token` is optional. The client keeps the token it generated;
requiring the server to echo it back broke login when the field disappeared.
Polling `/oauth/cli/poll/{flow_id}` uses that same self-generated token as
Bearer auth. Poll states include pending, failed and ready. The ready response
contains the coding-plan JWT and user identity. No WorkOS exchange, short user
code or secondary business token exchange is needed.

The captured coding-plan JWT has no `exp`, so ZcodeGate stores expiry zero as
long-lived. The login poll may return a `refresh_token`; the snapshot keeps it
alongside `client_id`/`issuer`. When one exists the gateway redeems it with a
WorkOS `POST …/user_management/authenticate` (`client_id`, `grant_type:
refresh_token`), stores the returned `workos:`-prefixed token and rewrites the
snapshot; a spent grant answers 400/401 and is dropped, after which a 401 parks
then kills the account for a fresh login/import. Accounts without a grant still
recover only by loading a changed credential from their source.

## chat.z.ai web session (consent step)

The consent `POST chat.z.ai/api/oauth/authorize` authenticates with a chat web
session, and since the 2026-12-07 session change it only accepts the new
signed `token_v2` session (`aud=web`, `exp`, `jti`, `iss=user-service`). The
legacy signup JWT answers `200 {"error":"unauthorized","message":"User not
logged in"}` and `/auths/refresh` calls it `LEGACY_TOKEN_INVALID`.

The web client mints a token_v2 session by POSTing
`/api/v1/auths/finish_signup?session_mode=token_v2` with `x-webui-csrf: 1`; the
response is `{code, data:{user, token, expires_in, session_mode}}` plus an
HttpOnly `__Secure-owui_refresh` cookie (`Path=/api/v1/auths`) that `/auths…
refresh` trades for a replacement token (also with `x-webui-csrf: 1`). The
generator therefore finishes signup in token_v2 mode, keeps the refresh cookie
as the `refresh_cookie` snapshot/accounts-file field, and refreshes before
consenting when a stored token is legacy or near expiry. The session token
expires after an hour; the cookie is the renewable credential.


## Credential encryption: correction to the audit prose

The local client implements `enc:v1:<iv>.<tag>.<ciphertext>`, each part base64url.
The cipher is AES-256-GCM with a 12-byte nonce and 16-byte authentication tag.
Its key is SHA-256 of `ZCODE_CREDENTIAL_SECRET`, if supplied, otherwise of
`zcode-credential-fallback:<node platform>:<home directory>:<username>`.
This is the implementation in the installed source, rather than the audit's
Electron safeStorage description. The port uses authenticated Windows CNG
and verifies a known AES-GCM vector and tamper rejection in tests.

## Quotas

The observed working URL is `/zcode-plan/billing/balance?app_version=<version>`
(the slash form, not `billing_balance`). The device/client headers are required.
Version-gated endpoints (billing preview, marketing touch, balance) read the
same value as `x-zcode-app-version`; it must stay at or above the current
client build (3.18.0 at time of writing). 3.16.1 is the floor below which the
preview answers an empty list, and marketing offers need 3.17.1 or newer.
A successful business envelope has `code: 0` and data with plans and balances.
Buckets are aggregated by GLM model only for active, unexpired plans.
`available_units` takes precedence over remaining_units, with daily period_end
kept separately from the plan's ends_at. A depleted model does not park the
other model. No stale captured trial dates or token balances are hard-coded.

## Plan claim inventory

`GET /zcode-plan/billing/preview` and `GET /marketing/touch?seq=0` are separate
inventories. Start Plan variants (`zcode-v3-start-plan-*`) appear in the
preview; Global/Weekend Build cards appear only as marketing `deliveries`, as a
`banner` or `popup` button whose `action.type` is `claim_zcode_plan`. The card's
`plan_id` is in `action.args`, and its display name (when present) in
`<slot>.background|hero.args.zcode_plan`. The name is the stable key: campaign
ids rotate per drop, so `-1024` / `-500m` are history, not a pattern. A held
Start Plan does not block cards — the buckets are independent, which is why the
claim pass still walks the marketing feed for an account that already has
`-0817`. A preview that answers `data: null` carries no offers; treat the two
sources independently and claim whatever the other one returns. Marketing
deliveries are impression-deduped per account: the first `seq=0` page returns
the card and the next call returns an empty list, so discovery and claim must
happen in one pass (never pre-fetch for display and claim later).

## Failure behavior

401 requires credentials; 402/code 11113 parks the affected model until its
known quota reset; 429 uses Retry-After or a short cooldown; 403 parks only the
model's entitlement. Transport and server failures can rotate before output.
Model overload (HTTP 529, code 1305, or overloaded_error) uses a separate retry
budget: 11 attempts by default, 2-second exponential base delay, 60-second maximum
and 50-100% jitter. These defaults match the installed ZCode client's model retry
options and delay calculation. Retry-After/Retry-After-Ms are respected within
the maximum delay. Each rejected response closes and releases its reservation
before waiting. Overload does not cool an account, consume its quota locally or
park the model; another model stays routable. Quota/authentication failover keeps
its separate account-attempt limit. Client disconnects stop delayed retries.

Once content is emitted, failures are surfaced without replaying the request.
Truncated streams are errors; account reservations and HTTP responses close on
success, failure, cancellation and early consumer disconnect.

Live quota and inference checks succeeded after the native system bootstrap was
added. Flash rejected disabled thinking with code 1210. The adapter supports
low/high/max and returns a clear 400 for unsupported off/none requests. Persistent
model overload is returned as 529/code 1305 after bounded retries.

## Optional GLM-5.4 reasoning policy

`models.glm54_reasoning.enabled` (default `false`) normalizes reasoning for both
client dialects and caps the requested effort at `max_effort` (`low`, `high`, or
`max`; default `high`). It never raises a lower effort. Unspecified effort uses
`models.default_effort` before capping. With the policy enabled, disabled-thinking
signals map to enabled thinking and Low effort; this is gateway compatibility
behavior, not support for turning off upstream GLM-5.4 thinking.

`thinking_history` is `follow_client` by default; `clear` and `preserve` explicitly
set `thinking.clear_thinking` to `true` and `false`, respectively, overriding a
client value. OpenAI requests now carry an explicit boolean
`thinking.clear_thinking` through conversion even without the policy. Historical
thinking/tool blocks and signatures remain intact. The field is forwarded to the
ZCode endpoint; its latency/cache effects are provider-dependent and have not
been verified by these offline regressions.

`models.glm54_reasoning.discuss_before_diverging` (default `false`) is independent
of the effort/history policy. It appends the previewed guidance to the dynamic
system block, preserving the three-block envelope and caller instructions. The
same text is not appended twice when already present in that block. It supplies
advice, not a hard execution or time limit, and does not require a question tool.

These settings apply live per request after model resolution; Flash is unaffected.
There is no automatic Leader/Coder model split or session timer.

`models.glm54_reasoning.execution_pacing` (default `false`) independently appends
the previewed **Execution Pace** guidance through the same system-block path.
It can run with or without discussion guidance and effort controls. Both prompts
are deduplicated against existing system/developer instructions. It encourages
acting on sufficient evidence, reusing facts, changing unsuccessful approaches,
and stopping at completion. It does not interrupt a long response, enforce a
deadline/tool budget, or skip necessary validation. The settings response exposes
the exact text as `execution_pacing_guidance` for the dashboard preview.
