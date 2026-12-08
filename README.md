# TGConfeX

### Telegram Configuration & Subscription Generator

Automated Telegram-based Xray config collection, NPVT/NPVS extraction, subscription generation, and optional Rubika mirroring.

[English](README.md) | [فارسی](README.fa.md)

A GitHub Actions project that collects V2Ray/Xray share links from configured Telegram channels and groups, validates and deduplicates them, and generates plaintext and Base64 subscriptions. It can also decode `.npvt` and `.npvs` files with [Pantegnos](https://github.com/FrontierTM/Pantegnos), convert supported raw NPV/Xray JSON profiles into share links, and optionally mirror selected subscriptions to the account owner's Rubika **Saved Messages**.

> This project collects and republishes proxy configurations every 15 minutes.

---

## Features

- Collects Telegram links with Telethon using message-count, extracted-config-count, or unique-config-count limits.
- Validates VLESS, VMess, and Trojan configurations; recognises and passes through `ss`, `ssr`, `hy2`, `hysteria`, and `tuic` links.
- Deduplicates per-channel, across the merged subscription, and after ECH removal or NPV/NPVS extraction.
- Excludes inactive text channels from merged subscriptions while retaining their individual channel files.
- Classifies Iranian-related configurations using `server`, `host`, `sni`, DNS results, and Iranian IP ranges.
- Generates ECHLess variants by removing only the `ech` query parameter.
- Optionally uploads two required and one optional Base64 file to Rubika, with a two-hour guard stored in GitHub (`last_rubika_upload_time.json`).
- Commits generated subscriptions before the optional Rubika step; Rubika failures do not undo the GitHub commit.

## Workflow overview

`.github/workflows/sub.yml` runs these stages:

1. **Generate subscriptions** — `update.py` reads Telegram messages, extracts links, validates and deduplicates them, applies the Iranian filter, and writes subscription files.
2. **Decode NPV files** — `extract_pantegnos.py` downloads configured `.npvt`/`.npvs` attachments, runs Pantegnos once for the batch, extracts share links and raw JSON, converts supported profiles, and updates decoded subscriptions. This stage is optional (`continue-on-error`).
3. **Commit and push** — changed files under `sub/`, `channels/`, `stats.json`, and `dns_cache.json` are committed.
4. **Rubika mirror** — `send_to_rubika.py` runs after successful generation and commit. It is optional and non-blocking.
5. **Save upload time** — after a successful Rubika batch, the workflow commits the updated `last_rubika_upload_time.json` so later runs can enforce the two-hour interval.

The workflow enables `workflow_dispatch`. Its built-in cron schedule is commented out; Cloudflare Worker scheduling is recommended. See [Scheduling](#scheduling).

## Repository layout

```text
.
├── .github/workflows/sub.yml    # GitHub Actions workflow
├── Pantegnos                    # Linux x86-64 decoder executable
├── update.py                    # Telegram collection and subscription generation
├── validator.py                 # VLESS/VMess/Trojan validation and VMess parsing
├── extract_pantegnos.py         # NPVT/NPVS download, decoding, and JSON conversion
├── send_to_rubika.py            # Optional Rubika uploader
├── rubika-login.py              # Local interactive Rubika session creator
├── ir-range.txt                 # Fallback Iranian IP ranges
├── channels/                    # Per-channel output (generated)
├── sub/                         # Combined subscriptions (generated)
├── stats.json                   # Run/channel/extraction statistics (generated)
├── dns_cache.json               # DNS classification cache (generated)
├── last_rubika_upload_time.json # Last successful Rubika batch time (generated)
├── LICENSE
└── THIRD-PARTY-NOTICES.md
```

## Supported links and validation

The extractor recognises:

`vless://`, `vmess://`, `trojan://`, `ss://`, `ssr://`, `hy2://`, `hysteria://`, and `tuic://`.

Only VLESS, VMess, and Trojan receive structural validation. Other recognised schemes pass through without equivalent validation. Validation does not test server availability or credential validity.

| Protocol | Required checks |
|---|---|
| **VLESS** | Valid UUID, non-empty server, port `1–65535`; `pbk` when `security=reality`; valid transport when `type` is present |
| **VMess** | Valid UUID, non-empty server, port `1–65535`; `pbk` when `tls=reality`; valid transport when `net` is present |
| **Trojan** | Non-empty password and server, port `1–65535`; valid transport when `type` is present |

Configurations missing a required field are discarded. The validator rejects configurations known to be structurally invalid. Optional fields such as `host`, `path`, `sni`, `flow`, `fp`, and `sid` are not validated; this avoids rejecting potentially working configurations due to optional-field differences.

##  Deduplication

Deduplication happens in multiple stages:

Deduplication runs at these points:

- Within each channel before its channel file is written.
- Across the merged subscription.
- During collection when `LIMIT_MODE = "UNIQUE"`.
- After removing `ech` when creating ECHLess files.
- After extracting links from NPVT/NPVS output.

The comparison normalisation ignores:

- Display name/remark (`#...`), query-parameter order, and Markdown backticks.
- Upper/lowercase differences in `host` and `sni`.
- `security=` versus `security=none`.
- `path=/` versus a missing `path` only for VLESS with `type=tcp` and `headerType=http`.
- `encryption=none` and `type=tcp` when both present or omitted.

The original URI is kept in the output; normalisation is used only to compare identities. For example, links differing only by remarks, query order, `host`/`sni` case, or the equivalences above are considered duplicates.

## Iranian configuration filter

A configuration is included in `ir-*.txt` when at least one of `server`, `host`, or `sni` is:

- An Iranian IPv4/IPv6 address;
- A domain resolving to an Iranian IPv4 address; or
- A `.ir` domain.

`ir-actual-*.txt` checks only the `server` field. Direct IPs are matched against loaded Iranian ranges. DNS classification currently uses A records (IPv4), and successful DNS results are cached in `dns_cache.json` for 30 days.

Iranian IP ranges are loaded in this order: RIPE NCC, IPDeny, then the local `ir-range.txt` fallback if remote sources fail. Keep `ir-range.txt` in the repository.

## Generated subscriptions and data

All subscription files are written under `sub/`:

| File | Contents |
|---|---|
| `sub-full-plaintext.txt` / `sub-full-base64.txt` | All active-channel configurations |
| `sub-full-echless-plaintext.txt` / `sub-full-echless-base64.txt` | Full subscription without the `ech` parameter |
| `ir-plaintext.txt` / `ir-base64.txt` | Iranian-related configurations |
| `ir-echless-plaintext.txt` / `ir-echless-base64.txt` | Iranian-related ECHLess configurations |
| `ir-actual-plaintext.txt` / `ir-actual-base64.txt` | Configurations whose only `server` field matches the Iranian filter |
| `decoded-plaintext.txt` / `decoded-base64.txt` | Unique valid links extracted from Pantegnos output |

`channels/*.txt` contains each configured text channel's validated, deduplicated output. `stats.json` records run time, subscription counts, channel activity, Iranian range source, and Pantegnos extraction/JSON-conversion statistics. `dns_cache.json` stores cached DNS classifications.

ECHLess generation removes only the `ech` query parameter; all other URI parameters are preserved.

Pantegnos does not replace the previous `decoded-*.txt` files when a run produces no unique valid decoded links. The last successful decoded output is retained. Check `stats.json` (`pantegnos.status`, `pantegnos.raw_json`, and per-channel statistics) to tell a fresh extraction from retained output.

---

# How to deploy your own subscription generator

1. Fork this repository.
2. Configure `CHANNELS` in `update.py` and `PANTEGNOS_CHANNELS` in `extract_pantegnos.py`. (see [Configuration](#Configuration))
3. Add the required Telegram secrets (see [Setting Up Telethon](#Setting-Up-Telethon))
4. Optionally configure Rubika secrets. (for Iranian users only) (see [Setup rubika as mirror](#Setup-rubika-as-mirror))
5. Use a scheduling method. (see [Scheduling](#scheduling))

---

# Configuration

## Configuration: Telegram channels and groups

Edit the `CHANNELS` dictionary in `update.py`:

```python
CHANNELS = {
    "PublicChannel": {"limit": 1800, "name": "PublicChannel"},
    -1001234567890: {"limit": 500, "name": "Private backup"},
    "AnotherChannel": 300,
}

CHANNEL_ACTIVITY_DAYS = 3
LIMIT_MODE = "UNIQUE"  # MESSAGES, CONFIGS, or UNIQUE
```

Keys may be public usernames or numeric Telegram IDs. For private channels/groups, the account in `TG_SESSION` must be a member. Every entry requires a `limit`.

- `name` is optional and controls the channel output filename. Without it, the username or numeric ID is used. Names are sanitised for filenames.
- `MESSAGES`: `limit` is the number of newest messages scanned.
- `CONFIGS`: `limit` is the target number of extracted links. Scanning stops at `CONFIGS_MODE_MAX_MESSAGES_SCAN_BEFORE_EXHAUSTION` if the target is not reached.
- `UNIQUE`: `limit` is the target number of unique extracted links. Scanning stops at `UNIQUE_MODE_MAX_MESSAGES_SCAN_BEFORE_EXHAUSTION`; validation may reduce the final count.

`CHANNEL_ACTIVITY_DAYS` controls inclusion in the merged subscription. A channel is active when a recent message within this period contains a supported URI. Activity is measured at extraction time, before structural validation. Inactive channels are excluded from the merged pool but still get their own output file; a new matching link reactivates them.

Other `update.py` settings include:

| Setting | Purpose |
|---|---|
| `CONFIGS_MODE_MAX_MESSAGES_SCAN_BEFORE_EXHAUSTION` | Maximum messages scanned in `CONFIGS` mode |
| `UNIQUE_MODE_MAX_MESSAGES_SCAN_BEFORE_EXHAUSTION` | Maximum messages scanned in `UNIQUE` mode |
| `CHANNEL_WORKERS` | Concurrent Telegram workers; excessive values may cause FloodWaits |
| `DNS_WORKERS` | Concurrent DNS lookups |
| `DNS_CACHE_TTL` | DNS cache lifetime; currently 30 days |
| `MAX_FILENAME_LENGTH` | Maximum generated channel filename length |

## Configuration: Pantegnos (NPVT/NPVS)

For now, Only `.npvt` and `.npvs` files are processed. Other formats (for example, EHI or Netmod) are ignored.

Pantegnos processing is configured separately from the text-channel collector.

Edit `PANTEGNOS_CHANNELS` in `extract_pantegnos.py`:

```python
PANTEGNOS_CHANNELS = {
    -1001234567890: 200,
    "PublicNpvChannel": 50,
}

PANTEGNOS_CHANNEL_ACTIVITY_DAYS = 3
PANTEGNOS_TIMEOUT_SECONDS = 900
```

Each value is the maximum number of newest `.npvt` and `.npvs` files to download from that channel, combined across both extensions. The `TG_SESSION` account must belong to private channels.

For each channel, the script searches newest-first. If its newest matching file is older than `PANTEGNOS_CHANNEL_ACTIVITY_DAYS`, the channel is skipped; a channel with no matching file is marked inactive. Channel lookup/download errors are recorded and should not stop processing other channels.

The script downloads the configured batch and runs the Linux `Pantegnos` executable once for the input directory:

```bash
chmod +x ./Pantegnos
./Pantegnos -input <download-directory> -output <output-directory>
```

`PANTEGNOS_TIMEOUT_SECONDS` limits decoder runtime (default: 900 seconds). Per-file failures, unsupported files, or password-protected files should not stop the regular Telegram subscription pipeline. Partial `.txt` output produced before a non-zero exit or timeout is still inspected. The workflow also marks this stage `continue-on-error: true`.


### Raw NPV JSON conversion

Decoded text may contain share links, raw NPV profile JSON, or Xray JSON with `outbounds`. The parser finds JSON blocks and converts supported NPV `v2rayProfile`/flat profiles and representable Xray outbounds into standard VLESS, VMess, Shadowsocks, or Trojan URIs. Unsupported or incomplete profiles are counted and skipped individually.

`stats.json` → `pantegnos` reports status, activity period, per-channel `active`, `last_config`, and `files_downloaded` values; file counters (`files_downloaded`, `files_attempted`, `files_with_txt_output`); extracted, validated, and unique link counts; and `raw_json` counts (`json_blocks_found`, `json_profiles_found`, `json_configs_converted`, and `json_configs_unsupported`).

GitHub Actions cannot answer an interactive password prompt unless a password is supplied through a supported mechanism. The workflow tries files without interactive input; undecodable files are per-file failures.

---

#  Telethon

Telethon fetches Telegram messages. `TG_API_ID`, `TG_API_HASH`, and `TG_SESSION` are required; missing values cause the generation step to fail.

## Setting Up Telethon

**1. Create a Telegram API application**

1. Sign in at <https://my.telegram.org>.
2. Open **API development tools** and create an application.
3. Choose any app title and unique short name; select Desktop (or another platform).
4. Save the API ID as `TG_API_ID` and API Hash as `TG_API_HASH`.

Alternatively, Telegram Desktop's public API credentials can be used:

```text
TG_API_ID = 2040
TG_API_HASH = b18441a1ff607e10a989891a5462e627
```

**2. Generate a session**

Install Telethon locally using `python -m pip install telethon` and Create `generate_session.py`: (make sure to add your `API_ID` and `API_HASH` values.)

```python
from telethon.sync import TelegramClient
from telethon.sessions import StringSession

API_ID = 12345678               # Replace with your API ID
API_HASH = "your_api_hash"      # Replace with your API Hash

with TelegramClient(StringSession(), API_ID, API_HASH) as client:
    print(client.session.save())
```

Run `python generate_session.py`, complete the phone/code/2FA prompts, and save the printed string as `TG_SESSION`. This session grants access to your Telegram account: never commit or share it.

**3. Add GitHub Actions secrets**

Open **Repository → Settings → Secrets and variables → Actions** and add:

| Secret | Required for | Description |
|---|---|---|
| `TG_API_ID` | Telegram collection | Telegram API application ID |
| `TG_API_HASH` | Telegram collection | Telegram API application hash |
| `TG_SESSION` | Telegram collection and NPV download | Telethon `StringSession` for an authorized Telegram account |
| `RUBIKA_SESSION_BASE64` | Optional Rubika mirror | Base64-encoded Rubika `.rp` session file |

The three Telegram secrets are required. `RUBIKA_SESSION_BASE64` is optional.

## Scheduling

### Manual run

Go to **Actions → Update V2Ray Subscription → Run workflow**. The workflow currently enables `workflow_dispatch`.

### Automation: Cloudflare Worker (recommended)

A Cloudflare Worker provides a more reliable workflow schedule than GitHub's built-in cron.

**1. Create a fine-grained GitHub token**

1. Open **GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens**.
2. Generate a token; set an appropriate expiration (the original setup used **No expiration**).
3. Grant access only to the repository you forked.
4. Under **Repository permissions**, set **Actions: Read and write**.
5. Generate and copy the token; it will not be shown again.

**2. Create the Worker**

1. Sign in at <https://dash.cloudflare.com> and open **Compute → Workers & Pages → Create Application**.
2. Choose **Start with Hello World**, name the Worker, and deploy it.
3. Under **Settings → Variables and secrets**, add a **Secret** named `GITHUB_TOKEN` with the token value.
4. Under **Trigger events → Add → Cron triggers**, select a frequency or enter a cron expression.
5. Open **Edit code**, replace the default code with the following, make sure to set `owner`, `repo` and `branch` to match your repository:
    
```javascript
async function trigger(env) {
  const owner = "YOUR_GITHUB_USERNAME";      // YOUR github username
  const repo = "YOUR_REPOSITORY";            // YOUR github repo's name
  const workflow = "sub.yml";                // workflow file name
  const branch = "main";                     // repo branch

  const response = await fetch(
    `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${workflow}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "Cloudflare-Worker-GitHub-Dispatcher",
      },
      body: JSON.stringify({ ref: branch }),
    }
  );

  const body = await response.text();
  return {
    success: response.ok,
    status: response.status,
    body: body || "Workflow dispatched successfully.",
  };
}

export default {
  async scheduled(event, env, ctx) {
    const result = await trigger(env);
    if (!result.success) {
      console.error(result);
      throw new Error(result.body);
    }
    console.log("Workflow dispatched successfully.");
  },
};
```

6. Deploy the Worker.

**3. Disable GitHub's built-in schedule**

Keep GitHub's cron in `.github/workflows/sub.yml` commented out when using Cloudflare worker:

```yaml
on:
  # schedule:
  #   - cron: "*/15 * * * *"
  workflow_dispatch:
```

> You can Adjust `timeout-minutes` in the workflow to change the maximum job duration.

### Automation: GitHub's built-in schedule (alternative)

If you prefer GitHub scheduling, enable this in `.github/workflows/sub.yml` instead:

```yaml
on:
  schedule:
    - cron: "*/15 * * * *"
  workflow_dispatch:
```

GitHub cron runs may be delayed during busy periods. 

> Cron expression values are up to your preferences.

> Do not enable both schedulers unless you intentionally want two separate triggers. 

## Optional: Rubika Saved Messages mirror

The Rubika integration is an alternative delivery path when github is inaccessible (For Iranian users). It uploads only:

1. `sub/sub-full-echless-base64.txt` — required.
2. `sub/ir-echless-base64.txt` — required.
3. `sub/decoded-base64.txt` — optional; uploaded only when present.

If either required file is missing, the batch is skipped. No other files are sent.

## Two-hour upload guard for Rubika uploads

This is a practical repeat-reduction measure to avoid getting flagged, not a guarantee against Rubika rate limits or account restrictions. 

The interval is managed by GitHub, not by reading Rubika Saved Messages:

- `last_rubika_upload_time.json` stores the last successful batch time (UTC and Tehran local time) and the filenames uploaded.
- If the JSON file does not exist, the first upload is allowed.
- If less than two hours have passed, the batch is skipped before opening the Rubika session. The interval is controlled by `UPLOAD_INTERVAL_SECONDS` in `send_to_rubika.py`.
- The timestamp is updated and committed only after every selected file has uploaded successfully. A failed file does not advance the timer.
- If the final date/time message fails after all files were uploaded, the upload time is still saved; this prevents the next run from sending the same files again.

Files are sent sequentially. The uploader uses its configured timeout/retry handling, waits 5 seconds after a successful file upload, and adds a 3-second gap before the next file. After a file-upload failure, the batch is treated as unsuccessful and the timestamp is not advanced. The workflow commits the timestamp file separately after the Rubika step; failures in this optional mirror do not undo the generated subscription commit.

After a successful batch, the uploader sends a separate message containing the Jalali date and Tehran local time.

## Setup rubika as mirror

, not in GitHub Actions:

Download `rubika-login.py` from this repo. Then Run these steps on a trusted local computer:

```powershell
python -m pip install rubpy==7.3.4 python-dotenv==1.2.2
python rubika-login.py
```

Enter your Rubika phone number and verification code. With the default configuration, the script creates `rubika_session.rp` in the current directory.

Convert the session file to Base64 and copy it to the clipboard. Run this command in the directory containing the `rubika_session.rp` file:

```powershell
[Convert]::ToBase64String([IO.File]::ReadAllBytes("$PWD\rubika_session.rp")) | Set-Clipboard
```

Add the copied value as the `RUBIKA_SESSION_BASE64` repository secret under **Settings → Secrets and variables → Actions**.

> Do not paste it into chat, commits, issues, or logs: it grants access to your Rubika account.

The workflow installs `rubpy==7.3.4`. The runner reconstructs the `.rp` file in a temporary directory, restricts its permissions where supported, and removes it when the process exits. If the secret is absent, the Rubika step is skipped while GitHub generation and commits continue.

---

## Troubleshooting

| Symptom | Checks |
|---|---|
| Telegram connection fails | Check `TG_API_ID`, `TG_API_HASH`, and `TG_SESSION`; regenerate a revoked session. |
| Private channel is inaccessible | Ensure the `TG_SESSION` account is a member and the numeric ID is correct. |
| Channel is missing from the merged subscription | Check `stats.json` → `channels` → `active` and `last_config`; it may have no recent supported link. |
| Pantegnos produces no new output | Check `stats.json` → `pantegnos` and Actions logs. The newest file may be old, unsupported, password-protected, or undecodable; previous decoded output is retained when no new valid links are produced. |
| Raw JSON profiles are skipped | Check `pantegnos.raw_json.json_configs_unsupported`; not every profile can be represented as a standard share URI. |
| Rubika upload is skipped | Check that both required files exist, `RUBIKA_SESSION_BASE64` is set, and at least two hours have passed since the last successful batch in `last_rubika_upload_time.json`. |
| Rubika upload fails | Check the Rubpy session, network/timeout errors, and Actions logs. A failed batch does not advance the two-hour timer. |
| GitHub updates but Rubika does not | Expected: the GitHub commit is performed first, and the Rubika mirror is optional. |

## Security

- Never commit `TG_SESSION`, `RUBIKA_SESSION_BASE64`, `rubika_session.rp`, `.env`, or a GitHub personal access token.
- Never print session strings or decoded secrets in Actions logs. Store credentials in GitHub or Cloudflare Worker Secrets.
- `TG_SESSION` grants access to Telegram. If exposed, revoke it under Telegram **Settings → Devices** and generate a new session.
- The Rubika `.rp` file and its Base64 form grant account access. If exposed, revoke the session through Rubika's security/session controls and create a new one.
- Run `rubika-login.py` only on a trusted local computer; do not upload the `.rp` file to the repository.
- Limit the Cloudflare GitHub token to the intended repository and minimum required Actions permission.
- The Rubika mirror uses a user session, not a bot token. Keep it private; automated uploads remain subject to Rubika policies and rate limits.

## License and third-party notices

The integrated repository includes the Pantegnos executable. The relevant components are released under **GNU AGPL-3.0-only**. See `LICENSE` for the full text and `THIRD-PARTY-NOTICES.md` for upstream projects, versions, and provenance. Preserve upstream copyright/license notices; do not relicense AGPL-covered work under an incompatible license.

The separate `rubpy==7.3.4` dependency is published under LGPLv3. Other dependencies retain their respective licenses. This documentation is not legal advice; review the included license files before redistributing modified versions or operating the software as a network service.

## Acknowledgements

- [Telethon](https://github.com/LonamiWebs/Telethon) — Telegram client library.
- [Pantegnos](https://github.com/FrontierTM/Pantegnos) — Pantegnos decryption utility (version `9.4.6` included).
- [Rubpy](https://pypi.org/project/rubpy/7.3.4/) — Rubika API client.
