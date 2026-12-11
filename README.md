<p align="center">
  <img src="assets/readme-hero.svg" width="1200" alt="AutoZCoder. Your ZCode accounts. One gateway. OpenAI and Anthropic APIs on Windows and Linux.">
</p>

# AutoZCoder

A self-hosted gateway for the **ZCode coding-plan API** (GLM-5.4 / GLM-5.3-Flash),
bundled with an **account generator** and a **Cloudflare mail worker**.

It exposes OpenAI- and Anthropic-compatible endpoints locally, pools multiple
ZCode accounts behind one key, and can create new accounts for you on demand.
Runs on **Windows (desktop exe)** and **Linux (headless VPS)**.

**[Download latest](https://github.com/B3hnamR/AutoZcoder/releases/latest)** · [Release notes · 3.0.1](docs/releases/3.0.1.md) · [MIT license](LICENSE)

[Quick start](#quick-start) · [Connect a client](#connect-a-client) · [Accounts](#adding-accounts) · [Features](#features) · [Documentation](#documentation) · [Security](#security-notes)

> Unofficial, independent project. Not affiliated with ZCode or z.ai.

---

## One gateway, your workflow

**Connect familiar clients.** OpenAI Chat Completions and native Anthropic Messages,
with streaming, tools and reasoning support.

**Manage the pool.** Route across accounts, track model quotas and plan expiry,
and inspect usage in the web dashboard at `/dash`.

**Generate when needed.** Optional browser-based account generation, proxy tooling
and a Cloudflare mail worker live alongside the gateway, not in your client.

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/dashboard-overview.png" width="100%" alt="Overview page: health ring, KPIs, quick actions and Safe Mode banner in the dark theme."/>
      <sub><b>Overview</b> — health ring, KPIs, quick actions</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/accounts.png" width="100%" alt="Accounts page: pool table with per-account state, plan and quota cells."/>
      <sub><b>Accounts</b> — pool table, quotas, JWT refresh</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/config-doctor.png" width="100%" alt="Config Doctor: eleven health checks with safe one-click repairs and the Safe Mode toggle."/>
      <sub><b>Config Doctor</b> — 11 checks, safe repairs, Safe Mode</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/auto-generate.png" width="100%" alt="Auto Generate: session controls, worker cards and live log."/>
      <sub><b>Auto Generate</b> — batch workers, live log, reports</sub>
    </td>
  </tr>
</table>

<details>
<summary><strong>Ten colour themes</strong> — click to see four of them</summary>

<table>
  <tr>
    <td width="50%" align="center"><img src="docs/screenshots/theme-light.png" width="100%" alt="Light theme"/><sub>Light</sub></td>
    <td width="50%" align="center"><img src="docs/screenshots/theme-ocean.png" width="100%" alt="Ocean depth theme"/><sub>Ocean depth</sub></td>
  </tr>
  <tr>
    <td width="50%" align="center"><img src="docs/screenshots/theme-sunset.png" width="100%" alt="Sunset neon theme"/><sub>Sunset neon</sub></td>
    <td width="50%" align="center"><img src="docs/screenshots/theme-cyber.png" width="100%" alt="Cyber lime theme"/><sub>Cyber lime</sub></td>
  </tr>
</table>

Dark · Light · Midnight · Sepia · High contrast · Ocean · Forest · Sunset · Nord · Cyber — saved per device, cycled from the top bar or Config Doctor.

</details>

<p>
  <img src="assets/readme-routing.svg" width="1200" alt="OpenAI and Anthropic clients connect to AutoZCoder with a client key. Its account pool routes requests to the ZCode coding-plan API.">
</p>

---

## Quick start

Choose where the gateway runs. Then [add an account](#adding-accounts) and
[connect your client](#connect-a-client). Account generation is optional.

| Platform | Start here | Requirements |
| :--- | :--- | :--- |
| **Windows installer** | [Download from Releases](https://github.com/B3hnamR/AutoZcoder/releases/latest) (`ZcodeGateway-Setup-<version>.exe`) | Installs like a normal app; data stays in `%LOCALAPPDATA%` |
| **Windows portable** | [Download ZcodeGateway.exe](https://github.com/B3hnamR/AutoZcoder/releases/latest/download/ZcodeGateway.exe) | Portable app; no Python needed for the gateway |
| **Linux VPS** | [Install over SSH](#run-on-a-linux-vps) | x86_64, systemd, glibc 2.35+ |
| **From source** | [Run locally](#run-from-source) | Python 3.10+; 3.13 recommended |

> [!IMPORTANT]
> Keep the admin key private: it grants code-execution authority as the gateway's
> OS user. Use a **client key** for coding clients. Read [Security](SECURITY.md)
> before exposing the gateway beyond loopback.

### Install the packaged app (Windows)

Run `ZcodeGateway-Setup-<version>.exe` from the latest release. Setup offers a
per-user install without UAC or a machine-wide install in Program Files, adds
Start Menu and (optionally) desktop shortcuts, and can start the app at sign-in.
It does not touch user data on uninstall or upgrade: config, accounts and logs
live in `%LOCALAPPDATA%\ZcodeGateway`, never inside the program folder.

Dashboard: <http://127.0.0.1:8788/dash>

### Run the portable app (Windows)

Double-click `ZcodeGateway.exe` from the latest release. On first launch it
writes its own `config.yaml`, `accounts/`, `logs/` and `gateway.db` **beside
the executable** (portable; move the folder anywhere). If that folder is not
writable, data falls back to `%LOCALAPPDATA%/ZcodeGateway`. Default port **8788**.

Dashboard: <http://127.0.0.1:8788/dash>

<details>
<summary><strong>Updating the Windows app</strong></summary>

In **Settings → Check for updates now**, packaged Windows builds offer
**Download update**, then a separate **Restart to apply** action. Downloading
does not stop work; applying requires generator jobs, claims, proxy scans and
client requests to be idle. The helper retains a backup and requires a health
response matching a per-launch nonce within 60 seconds, rolling back on startup
failure or timeout. This confirms startup, not successful inference or generation.

</details>

### Run on a Linux VPS

On an x86_64 Linux VPS with systemd and glibc 2.35+ (Ubuntu 22.04+ or a
compatible distribution), run this single command over SSH:

```bash
curl -fsSL https://github.com/B3hnamR/AutoZcoder/releases/latest/download/install-linux.sh | sudo bash -s -- install
```

This always downloads the installer from the **latest published release**, not
an unreleased file from `master`. No version number needs changing when a new
release is published. It executes the installer as root; review it first if
your policy requires it. The installer obtains and checksum-verifies the release binary,
creates private keys/configuration, installs the generator environment,
Chromium/Xvfb and private Node/Wrangler, and starts an unprivileged service.
It does **not** import accounts or deploy a Cloudflare mail worker for you.

The default dashboard is **`https://<server-ip>:8443/dash`**. Ports **80/tcp**
(certificate validation/renewal) and **8443/tcp** must be reachable; read the
final report for the admin key and whether the issued certificate is trusted
or self-signed. No nginx is installed. Use **2 reliable vCPUs and 4 GB RAM**
for comfortable one-browser generation. Small servers receive a confirmation
warning; gateway-only operation can use less.

<details>
<summary><strong>Manage, update and back up your Linux installation</strong></summary>

```bash
sudo autozcoder           # interactive manager
sudo autozcoder status   # service and dashboard status
sudo autozcoder logs     # service logs
sudo autozcoder update   # verified update with deployment rollback
```

The one-line command is for installation. For an existing installation, use
`sudo autozcoder update` to obtain the latest release while preserving settings
and account data. Stop active work and keep a private backup before updating.

Default data location: `/opt/zcodegateway`. Back it up privately before
maintenance; `sudo autozcoder info` displays secrets. For manual/source installs,
ARM systems, firewall/TLS choices, updates and uninstall precautions, see the
**[VPS deployment guide](docs/guides/VPS-DEPLOY.md)**.

</details>

### Run from source

From a checkout of this repository, on Windows:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/windows.txt
.\.venv\Scripts\python.exe -m zcode_gateway.main
```

On Linux, from the repository root:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements/server.txt
.venv/bin/python -m zcode_gateway.main
```

The standard virtual
environment is `.venv/`; `.local/` is reserved for ignored local runtime data,
build products and scratch files, not Python packages. Packaged installs retain
their portable data layout beside the executable; this repository reorganization
does not move or migrate existing runtime files.

### Connect a client

First [add an account](#adding-accounts). Copy a **client key** from the
**Server** tab, not the admin key.

| Setting | Local default |
| :--- | :--- |
| API base URL | `http://127.0.0.1:8788/v1` |
| OpenAI endpoints | `/v1/chat/completions`, `/v1/completions`, `/v1/models` |
| Anthropic endpoint | `/v1/messages` |
| Models | `GLM-5.4`, `GLM-5.3-Flash` |

For a VPS, use your HTTPS server address instead of loopback. Clients differ
in whether they append `/v1`; configure the base URL so the final request uses
the endpoint above. See the [protocol reference](docs/reference/PROTOCOL.md).

Example OpenAI Chat Completions request body:

```json
{
  "model": "GLM-5.3-Flash",
  "messages": [{"role": "user", "content": "Hello"}],
  "reasoning_effort": "high",
  "stream": true
}
```

---

## Adding accounts

Generator and email setup: **[Account generator setup](docs/guides/SETUP.md)**.

**Accounts → Login with Zcode** (browser approval) or **Import from Zcode app**
(reads `~/.zcode/v2/credentials.json`). The pool reloads automatically.

To transfer one account, use **Copy account for sharing**, then **Accounts →
Import account → Validate and import** on the destination. A raw CLI JWT is
also accepted. Exports contain the current bearer token, its WorkOS refresh
grant when one is known, and account/device metadata: treat them as
credentials, not public support attachments. Sharing does not duplicate quota or
entitlement.

Credential renewal: when an account carries a WorkOS refresh grant, the gateway
trades it for a new token in the background (`pool.allow_token_refresh`, on by
default) near expiry, after a 401, and during the balance poll, then rewrites
the snapshot. A spent or revoked grant is dropped so the account reports its
401 honestly instead of retrying forever. Accounts without a grant can only
adopt a newer saved token, so an expired one needs a fresh login/import; a JWT
without declared expiry is not permanent.

## Generating accounts (optional)

The **Generator** tab drives `generator/` — it needs a real Python (not the
packaged exe) with the generator dependencies:

```powershell
.\.venv\Scripts\python.exe -m pip install -r generator\requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

The gateway auto-detects the bundled `generator/` folder. If you keep it
elsewhere, set it in **Generator → Locate generator** (applies live, no restart)
or `generator.zcodeauto_dir` in `config.yaml`.

### Version 2 workflow

<details>
<summary><strong>Goals, browser slots and session controls</strong></summary>

- **Auto Generate** supports a goal of new, qualified Start Plan successes or
  a fixed attempt budget. Duplicates and no-plan results do not count toward
  the goal; a mandatory maximum-attempt budget can end a run before its goal.
- Run **1-3 concurrent browser slots**, each with its own cooldown after an
  attempt finishes. Start with one and measure resource use before increasing.
- Auto Generate uses **AI judge only** and defaults to background browsing:
  native headless Chromium on Windows (which provider checks may reject),
  headed Chromium on a private **Xvfb** display on Linux. Desktop mode requires
  a real display; background mode never silently opens a visible fallback.
- Save the profile explicitly before starting. Pause lets active attempts
  finish without replacements; Stop cancels owned attempts. Saved settings
  survive restarts, but interrupted sessions require explicit continuation.
- The dashboard brings together plan/model quota details, batch claims,
  account import/sharing, and **Analytics** with period filters and CSV export.

</details>

## Email for signups (optional)

Signups need verification mail. Use your own domain with the bundled worker:

In **Generator → Email setup**, enter your domain (already on Cloudflare) and
API token, then click **Set up email**. **How to create a Cloudflare token**
lists the required permissions and account/zone scopes. Setup deploys the
worker, KV storage and secret, configures routing, and checks the inbox.

If an existing catch-all has a real destination, review **Keep current routing**
or **Replace routing** explicitly: replacement diverts unmatched mail to the
worker; named-address rules are unchanged. **Advanced / manual recovery**
offers **Save token only** to replace credentials without redeploying, optional
account ID, manual inbox settings, and **Test worker inbox**. That test proves
the worker endpoint and secret work, not that mail is delivered. Send a real
message to an address on the domain to verify end-to-end delivery.

---

## Build and test

<details>
<summary><strong>Build from source and run the offline test suite</strong></summary>

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/windows.txt -r requirements/dev.txt pyinstaller
.\.venv\Scripts\python.exe -m pytest tests -q
.\scripts\build\windows.ps1  # Windows exe (bun compiles the captcha-mint sidecar)
.\scripts\installer\build_installer.ps1  # Setup.exe (reuses the build above)
```

The installer build needs [Inno Setup](https://jrsoftware.org/isdl.php) 6.3+;
`build_installer.ps1` prefers a portable extraction in
`.local\tools\InnoSetup`, then `ISCC.exe` on `PATH`, then the default install
folders. Wizard branding is regenerated from `scripts\installer\make_wizard_images.py`.

On Linux, from the repository root:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements/server.txt -r requirements/dev.txt pyinstaller
.venv/bin/python -m pytest tests -q
bash scripts/build/linux.sh
```

Output: `.local/dist/ZcodeGateway.exe` / `.local/dist/ZcodeGateway` (single
file, no Python needed to run); intermediate build files stay in `.local/build/`.
CI runs the suite on both Windows and Ubuntu, plus a runtime-error lint gate.
The root [`install-linux.sh`](install-linux.sh) remains the public Linux
bootstrap for compatibility; `tools/captcha-mint/` stays in place as its own
JavaScript/TypeScript subsystem.

Live checks (explicit, separate from tests):

```powershell
.\.venv\Scripts\python.exe scripts\smoke\live.py
.\.venv\Scripts\python.exe scripts\smoke\live.py --infer
```

Account import: `python scripts/accounts/import_account.py <source>` (use
`--config <path>` for a non-default configuration). The frozen-binary check at
`scripts/smoke/frozen_local.py` requires `AUDIT_BINARY` and a separate,
network-isolated sandbox working directory; it writes dummy state there, not
beside its script.

</details>

---

## Features

- OpenAI Chat Completions, legacy Completions and Models endpoints.
- Native Anthropic Messages, streaming and non-streaming.
- Thinking signatures, cache controls, tool blocks, images, system blocks and
  metadata preserved on native requests; full translation for the OpenAI adapter.
- Reasoning levels `low` / `high` / `max` (`medium`→`high`, `xhigh`→`max`).
- Per-model token quotas, reset times and plan expiry tracking.
- `405 / code 3012` "unusual activity" is a **per-model park**: the account is
  skipped for that model only and the request rotates on. See
  [unusual activity troubleshooting](docs/troubleshooting/UNUSUAL-ACTIVITY.md).
- Strategies: least-in-flight, **drain-first**, round-robin, LRU, quota-aware.
- Model overload (`529 / code 1305`) retries before output with backoff + jitter.
- Authenticated client/admin routes, per-install keys, redacted captures (off by default).
- One-click Cloudflare worker deploy with automatic Node.js install.

### GLM-5.4 reasoning controls

In **Settings > GLM-5.4 Reasoning Controls**, optionally enable an effort ceiling.
It applies to OpenAI and Anthropic requests without a restart: a High ceiling
reduces Max to High and keeps Low unchanged. Requests without an effort use
`models.default_effort`, capped at the selected ceiling, including native
requests that already contain `thinking`. Disabled-thinking requests are mapped
to enabled thinking with Low effort while this option is on; GLM-5.4 still thinks.

**Previous-turn thinking** defaults to **Follow client/provider**, preserving
`thinking.clear_thinking` when supplied. **Clear** sends `true`; **Preserve** sends
`false`, overriding the client. Clearing may reduce reasoning continuity and
cache reuse. The gateway forwards this setting; it does not remove historical
thinking blocks or signatures, and provider behavior determines its effect.

The independent **Discuss Before Diverging** switch adds previewable system
guidance to limit speculative exploration and ask one clarification when a task
has multiple plausible interpretations. It is advisory, may increase clarification
questions, and does not enforce tool counts or time limits. No project `AGENTS.md`
is written. The separate **Execution pacing** switch adds previewable guidance
to act on sufficient evidence, reuse settled facts, limit repeated unsuccessful
approaches, and stop when the deliverable is complete. It works independently
of the effort controls and discussion switch. It is advisory, with no enforced
timer, tool count, or guaranteed speedup. The Guide's **Reasoning and task pacing**
chapter includes a copyable bounded-review prompt for large projects.

All switches are off by default and affect GLM-5.4 only; Flash and
the client tool workflow are unchanged. Configuration keys and values are shown
in [`config.example.yaml`](config.example.yaml).

### Copy a saved account password

Accounts has a separate key-icon **Copy account password** action next to account
sharing. It copies only the saved password, without displaying it. It requires
admin access from the gateway computer, and is disabled when no password is
available. New generated accounts retain the password in their private account
snapshot. Imports and older snapshots without passwords remain unavailable;
the gateway does not guess passwords or match signup records by email alone.
Passwords are excluded from account lists and sharing exports.

### Bundled IP sources (generator)

Besides the proxy pool, pinned proxy and direct connection, the generator can
sign up through **Psiphon** (bundled client, regions of your choice) or your own
**Surfshark** subscription (WireGuard manual setup, bundled wireproxy). Each
signup takes the next connected region or location, and **New address**
reconnects one of them for a different exit. Only the gateway's requests use a
tunnel: no adapter, route or DNS change on the machine. See
[`docs/releases/2.2.0.md`](docs/releases/2.2.0.md).

### Proxy pool (generator)

<details>
<summary><strong>Verification, scoring, supported formats and CLI</strong></summary>

The generator's proxy tooling verifies every candidate against `chat.z.ai`
itself: the auth page must load with a valid certificate **and** the Aliyun
captcha host must be reachable. Around that gate:

- **One parser** for every list shape: `ip:port`, `scheme://`, `user:pass@`,
  provider style `host:port:user:pass`, CIDR ranges (up to /16), HTML tables
  and JSON records (`generator/proxy_parse.py`).
- **TCP prefilter** before any HTTPS request (measured: ~3 s/port instead of two
  full HTTP timeouts per dead host).
- **Health scoring** in `pool.json` — a failed check adds one, a pass removes
  one; a proxy stays usable while its score is ≤ 3. `proxies.txt` is the
  best-first export, so `main.py` is unchanged. Pasted proxies are `vouched`
  and stay pending until a real check passes; only verified proxies are exported
  or counted by the generator.
- **Second chance** pass over timeouts/resets (recovers roughly 30% more on
  free lists).
- **Typed failure reasons** (timeout, refused, TLS/MITM, hijacked page,
  wrong protocol, *your PC ran out of connections*, …) shown live in the
  dashboard instead of a bare "0 found".
- **Dead cache** (opt-in) so repeat scans skip hosts that just failed.
- **Cross-process claims**: eight workers are eight processes; the claim lock
  is a file lock, so two workers can never get the same exit IP.
- **Per-source yield** and scan presets (`balanced` / `thorough` / `fast`).
- **Countries** — the country of each proxy is looked up online (ip-api.com and
  geojs.io in batches, with ipwho.is / ipinfo.io as fallbacks) and cached in
  `ip_country.json`. Nothing is downloaded.

CLI: `python generator/proxy_pool.py{ fetch | verify | recheck | pick | countries | stats | prune | clear-bad | clear-used | clear-dead }`.

</details>

## Security notes

- Packaged Windows data normally lives beside the executable (or in
  `%LOCALAPPDATA%/ZcodeGateway` if that directory is not writable); the Linux
  installer defaults to `/opt/zcodegateway`. Back up `config.yaml`, `accounts/`,
  `gateway.db` and packaged `generator-data/` privately, plus any custom data
  paths and TLS material. Stop the service or use SQLite-aware backup tooling
  rather than copying an actively written database alone.
- **The admin key grants code execution as the gateway's OS user** — it can
  point the generator at arbitrary code and request updates. Installer-managed
  Linux services normally run unprivileged. See **[SECURITY.md](SECURITY.md)**.
- Runtime secrets (`config.yaml`, `gateway.db`, `accounts/`, `generator/mail.json`,
  `*.har`) are gitignored — they are never part of the repo or releases.
- The gateway binds to `127.0.0.1` by default and mints **per-install** random
  admin/client keys on first run. An empty admin key authenticates nothing
  (fail closed); public binds refuse to start without client keys and a
  non-default admin key.
- Cross-origin browser mutations (CSRF / DNS rebinding) are rejected at the
  app layer; non-browser clients are unaffected.
- Edge relays are pinned to `zcode.z.ai` with a per-relay secret and must be
  reached over https — a deployed relay is not an open proxy.
- Credential decryption uses the Windows AES-GCM implementation via CNG. On
  non-Windows, encrypted imports require `cryptography`
  (included in [requirements/server.txt](requirements/server.txt)).

## Layout

<details>
<summary><strong>Repository map and runtime data locations</strong></summary>

Source-checkout launches keep private configuration, accounts, logs, database
and generator output under `.local/runtime/`; packaged installations retain
their portable/service data locations. Build products go to `.local/build/`
and `.local/dist/`. `.local/archive/` preserves older local artifacts and
relocation manifests; it is not source or release input. The standard `.venv/`
and component `node_modules/` folders remain in place and are ignored.

```
AutoZCoder/
|-- zcode_gateway/        gateway package (+ dashboard/)
|-- generator/            account generator scripts (+ requirements.txt)
|-- mail-worker/          Cloudflare Email Worker template
|-- scripts/
|   |-- accounts/         import_account.py
|   |-- build/            windows.ps1, linux.sh
|   |-- packaging/        packaging inputs
|   `-- smoke/            live.py, frozen_local.py
|-- tools/captcha-mint/   stable JS/TS subsystem
|-- requirements/        windows.txt, server.txt, dev.txt
|-- docs/
|   |-- guides/           SETUP.md, VPS-DEPLOY.md
|   |-- reference/        PROTOCOL.md
|   `-- troubleshooting/  DIAGNOSIS-*.md, UNUSUAL-ACTIVITY.md
|-- tests/                offline tests (Windows + Linux)
|-- assets/
|-- .local/               ignored runtime/build/scratch files; dist/ output
|-- .venv/                ignored Python virtual environment
|-- config.example.yaml
`-- install-linux.sh      public bootstrap (stable root URL)
```

</details>

## Documentation

| Guide | What you will find |
| :--- | :--- |
| [Account generator setup](docs/guides/SETUP.md) | Generator dependencies, domain email and proxies |
| [VPS deployment](docs/guides/VPS-DEPLOY.md) | Linux installation, TLS, service management and recovery |
| [Protocol reference](docs/reference/PROTOCOL.md) | Request formats and API behavior |
| [Model overload](docs/troubleshooting/DIAGNOSIS-1305.md) | Diagnose upstream `529 / 1305` responses |
| [Agent initialization](docs/troubleshooting/DIAGNOSIS-3012.md) | Background on `3012` initialization failures |
| [Unusual activity](docs/troubleshooting/UNUSUAL-ACTIVITY.md) | Distinguish activity limits from unsupported-client responses |
| [Security](SECURITY.md) | Trust boundaries, credentials and public deployments |
| [Release history](docs/releases/) | Changes and validation notes, including [2.0.1](docs/releases/2.0.1.md) |

---

**AutoZCoder** · Self-hosted. Independently maintained. [MIT licensed](LICENSE).

[Back to top](#autozcoder) · [Latest release](https://github.com/B3hnamR/AutoZcoder/releases/latest)
