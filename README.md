# Telegram V2Ray Subscription Generator

[English](README.md) | [فارسی](README.fa.md)

Automatically builds V2Ray/Xray subscription files in base64 and plaintext from Telegram channels and groups with GitHub Actions. It also supports decoding encrypted `.npvt` and `.npvs` files through [Pantegnos](https://github.com/FrontierTM/Pantegnos), converting raw NPV JSON profiles into standard share links, and optionally mirroring selected Base64 subscription files to the account owner's Rubika **Saved Messages**.

> This project collects and republishes proxy configurations every 15 minutes.

---

## Features

- Collects share links from configured Telegram channels and groups using Telethon.
- Supports message-count, extracted-config-count, and unique-config-count collection modes.
- Validates VLESS, VMess, and Trojan links; other supported URI schemes are passed through.
- Deduplicates configurations within each channel and again across the merged subscription.
- Excludes inactive Telegram channels from merged subscriptions after the configured activity period.
- Classifies Iranian-related configurations using server, host, SNI, DNS results, and Iranian IP ranges.
- Builds ECHLess variants by removing only the `ech` query parameter and deduplicating again.
- Downloads `.npvt` and `.npvs` files from separately configured Telegram channels and runs Pantegnos on the batch.
- Extracts both ordinary share links and raw JSON from decoded text. Supported raw JSON profiles are converted to standard VLESS, VMess, Shadowsocks, or Trojan URIs.
- Optionally uploads only 2 or 3 selected Base64 files to Rubika Saved Messages, with a two-hour repeat guard to avoid getting flagged.
- Commits generated files to GitHub before attempting the optional Rubika upload. Rubika failures do not undo the GitHub commit.

## Workflow overview

The GitHub Actions workflow (`.github/workflows/sub.yml`) runs these stages:

1. **Generate subscriptions** — `update.py` fetches messages, extracts links, validates/deduplicates them, applies the Iranian filter, and writes subscription files.
2. **Decode NPV files** — `extract_pantegnos.py` downloads recent `.npvt`/`.npvs` attachments from `PANTEGNOS_CHANNELS`, runs the `Pantegnos` binary once for the downloaded batch, extracts links and raw JSON, converts supported JSON profiles, validates/deduplicates the resulting links, and updates the decoded subscription files. This is an optional stage (`continue-on-error` in the workflow).
3. **Commit and push** — generated subscription files, channel files, statistics, and the DNS cache are committed to the repository if they changed.
4. **Optional Rubika mirror** — `send_to_rubika.py` runs only after the generation and commit steps succeed. It is also marked `continue-on-error`; a Rubika problem cannot prevent the already-completed GitHub commit.

The workflow currently has `workflow_dispatch` enabled. Its built-in 15-minute schedule is commented out; the recommended scheduling method is a Cloudflare Worker (see [Scheduling](#scheduling)).

## Repository layout

```text
.
├── .github/workflows/sub.yml   # GitHub Actions workflow
├── Pantegnos                   # Linux x86-64 Pantegnos executable
├── update.py                   # Telegram text/link collection and subscriptions
├── validator.py                # Structural validation and VMess parsing
├── extract_pantegnos.py        # NPVT/NPVS download, decode, JSON conversion
├── send_to_rubika.py           # Optional Rubika Saved Messages uploader
├── rubika-login.py             # Local interactive Rubika session creator
├── ir-range.txt                # Fallback Iranian IP ranges
├── channels/                   # Per-channel validated subscriptions (generated)
├── sub/                        # Merged subscriptions (generated)
├── stats.json                  # Run and channel statistics (generated)
├── dns_cache.json              # Cached DNS classification results (generated)
├── LICENSE
└── THIRD-PARTY-NOTICES.md
```
## Supported URI schemes

The link extractor recognises:

`vless://`, `vmess://`, `trojan://`, `ss://`, `ssr://`, `hy2://`, `hysteria://`, and `tuic://`.

`validator.py` performs structural checks for **VLESS**, **VMess**, and **Trojan**. The other recognised schemes are passed through without the same level of structural validation. Validation does not test whether a server is online or whether its credentials still work.

# Validation

> Currently only **VLESS**, **VMess**, and **Trojan** are validated, as they make up the vast majority of extracted nodes. All other protocols are passed through.

| Protocol   | Required fields                                                                                                                              |
|------------|----------------------------------------------------------------------------------------------------------------------------------------------|
| **VLESS**  | Valid `UUID`, Non-Empty server field, valid port (`1-65535`), `pbk` when `security=reality`, valid transport if `type` is present |
| **VMess**  | Valid `UUID`, Non-Empty server field, valid port (`1-65535`), `pbk` when `tls=reality`, valid transport if `net` is present       |
| **Trojan** | Non-empty password, Non-Empty server field, valid port (`1-65535`), valid transport if `type` is present                          |

Configurations missing any required field are discarded.

The validator only rejects configurations that are **guaranteed to be structurally invalid**.

It does **not** validate optional fields such as `host`, `path`, `sni`, `flow`, `fp`, or `sid`, nor does it check whether servers are online. This minimizes false positives and avoids discarding potentially working configurations.

#  Deduplication

Deduplication happens in multiple stages:

- **Per-channel:** each Telegram channel is deduplicated before its own subscription is generated.
- **Global:** all channels are merged and deduplicated again before generating the combined subscriptions.
- **On Extraction** if `LIMIT_MODE = "UNIQUE"`
- **After Removing ECH Parameter** to avoid same configs that only differ in ech parameter (only in ECHLess variant)
- **After extracting configs in NPVT/NPVS Files** to avoid duplicates.

## Duplicate detection

The following differences are **ignored**:

* Display name / remark (`#...`)
* Query parameter order
* Markdown backticks (`` ` ``)
* Upper/lowercase differences in `host` and `sni`
* `security=` and `security=none` is treated as same.
* `path=/` and no `path` query parameter is treated as same. (this is only true for configs that are VLESS and `type=tcp` + `headerType=http`)
* if `encryption=none` and also `type=tcp`, then they don't matter if those query parameters are included in config uri or not.

The original URI is retained for output; normalization is used to compare identities.

For example, these two configs are considered identical:

```text
vless://...?host=a.com&sni=b.com&type=ws#Server A
```
```text
vless://...?type=ws&sni=B.Com&host=a.com#Server B
```

Also:
```text
vless://...?path=&headerType=http&type=tcp&security=none#Server C
```
```text
vless://...?path=/&headerType=http&type=tcp&security=#Server D
```

Then Also:
```text
vless://...?encryption=none&type=tcp&security=reality#Server E
```
```text
vless://...&security=reality#Server F
```
---

## Iranian configuration filter

A configuration is included in `ir-*.txt` when at least one of these fields matches an Iranian destination:

- `server` is an Iranian IPv4/IPv6 address, a domain that resolves to an Iranian IPv4 address, or a `.ir` domain.
- `host` matches the same conditions.
- `sni` matches the same conditions.

`ir-actual-*.txt` uses only the `server` field. Direct IPv4 and IPv6 addresses are checked against the loaded Iranian ranges. DNS classification currently uses A records (IPv4), and successful DNS results are stored in `dns_cache.json` for 30 days.

Iranian IP ranges are loaded in this order: RIPE NCC, IPDeny, then the local `ir-range.txt` fallback if the remote sources fail. Keep `ir-range.txt` in the repository so the fallback is available.

## Generated files

All generated subscriptions are written under `sub/`:

| File | Description |
|---|---|
| `sub-full-plaintext.txt` | All active-channel configurations in plaintext |
| `sub-full-base64.txt` | Base64 version of the full merged subscription |
| `sub-full-echless-plaintext.txt` | Full subscription without the `ech` parameter |
| `sub-full-echless-base64.txt` | Base64 ECHLess full subscription |
| `ir-plaintext.txt` / `ir-base64.txt` | Iranian-related configurations, plaintext/Base64 |
| `ir-echless-plaintext.txt` / `ir-echless-base64.txt` | Iranian-related ECHLess subscription |
| `ir-actual-plaintext.txt` / `ir-actual-base64.txt` | Configurations whose `server` field itself matches the Iranian filter |
| `decoded-plaintext.txt` | Unique valid links extracted from Pantegnos output |
| `decoded-base64.txt` | Base64 version of the Pantegnos decoded subscription |

`channels/*.txt` contains the validated and deduplicated output for each configured text channel. `stats.json` records update time, subscription counts, channel activity, Iranian IP-range source, and Pantegnos extraction/JSON-conversion statistics. `dns_cache.json` stores cached DNS classification results.

ECHLess files remove the `ech` query parameter only. Other URI parameters are preserved.

Pantegnos does not overwrite the previous `decoded-*.txt` files when a run produces no unique valid decoded links. This preserves the last successful decoded subscription. Check `stats.json` (`pantegnos.status`, `pantegnos.raw_json`, and the per-channel statistics) to distinguish a fresh update from a retained previous output.

---

# Configuration

## Configuration: Telegram text channels and groups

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

Channel keys can be public usernames or numeric Telegram IDs. For a private channel/group, the Telegram account represented by `TG_SESSION` must already be a member. `limit` is required for every entry.

- The optional `name` value controls the output filename under `channels/`. If omitted, the public username or numeric ID is used. Names are sanitized before being used as filenames.
- `MESSAGES`: `limit` is the number of recent Telegram messages scanned.
- `CONFIGS`: `limit` is the number of extracted URI links to collect. Scanning stops at `CONFIGS_MODE_MAX_MESSAGES_SCAN_BEFORE_EXHAUSTION` messages if the target is not reached.
- `UNIQUE`: `limit` is the number of unique extracted links to collect. Scanning stops at `UNIQUE_MODE_MAX_MESSAGES_SCAN_BEFORE_EXHAUSTION` messages if the target is not reached. The final count can be lower after validation removes invalid links.

`CHANNEL_ACTIVITY_DAYS` controls whether a text channel is included in merged subscriptions. A channel is active when a recent message (within this many days) contains at least one URI matching the extractor's supported schemes. The activity timestamp is based on link extraction, before structural validation. Inactive channels are excluded from the merged pool but still receive their own per-channel output file. A channel becomes active again automatically after a new matching link is posted.

Other `update.py` settings include:

| Setting | Purpose |
|---|---|
| `CONFIGS_MODE_MAX_MESSAGES_SCAN_BEFORE_EXHAUSTION` | Maximum messages scanned in `CONFIGS` mode |
| `UNIQUE_MODE_MAX_MESSAGES_SCAN_BEFORE_EXHAUSTION` | Maximum messages scanned in `UNIQUE` mode |
| `CHANNEL_WORKERS` | Concurrent Telegram channel workers; very high values may cause Telegram FloodWaits |
| `DNS_WORKERS` | Concurrent DNS classification workers |
| `DNS_CACHE_TTL` | DNS cache lifetime; currently 30 days |
| `MAX_FILENAME_LENGTH` | Maximum generated channel filename length |

## Configuration: Pantegnos - Decode encrypted `.npvt` and `.npvs` files

For now, only `NPVT` and `NPVS` Files are decoded. everythig else such as `ehi`, `netmod`, etc, are ignored.

Pantegnos processing is configured separately from the text-channel collector. Edit `PANTEGNOS_CHANNELS` near the top of `extract_pantegnos.py`:

```python
PANTEGNOS_CHANNELS = {
    -1001234567890: 200,
    "PublicNpvChannel": 50,
}

PANTEGNOS_CHANNEL_ACTIVITY_DAYS = 3
PANTEGNOS_TIMEOUT_SECONDS = 900
```

Each key is a public username or numeric Telegram ID. Each value is the maximum number of newest `.npvt` and `.npvs` files to download from that channel **combined across both extensions**. Private channels require the session account to be a member.

For each configured channel, the script looks for document attachments ending in `.npvt` or `.npvs` (newest first). If the newest matching file is older than `PANTEGNOS_CHANNEL_ACTIVITY_DAYS`, the channel is skipped. If no matching file exists, it is marked inactive. A channel lookup/download error is recorded in its statistics and does not intentionally abort processing of other channels.

`PANTEGNOS_TIMEOUT_SECONDS` is the maximum decoder runtime (currently 900 seconds). Per-file decoder errors or an unsupported/password-protected file should not stop the regular subscription pipeline. Any partial `.txt` outputs produced before a non-zero exit or timeout are still inspected. The workflow also marks this stage `continue-on-error: true`.

The script downloads the configured batch and invokes the Linux `Pantegnos` executable once for the whole input directory:

```bash
chmod +x ./Pantegnos
./Pantegnos -input <download-directory> -output <output-directory>
```

### Raw NPV JSON conversion

Decoded text can contain standard share links, raw NPV profile JSON, or Xray-style JSON with `outbounds`. The parser searches decoded text for JSON blocks and converts supported profiles into standard share URIs. It supports NPV `v2rayProfile`/flat profile data and supported Xray outbound structures, including VLESS, VMess, Shadowsocks, and Trojan cases that can be represented by a standard share link. Unsupported or incomplete profiles are counted and skipped individually; they do not stop other profiles from being processed.

The `pantegnos` object in `stats.json` includes:

- `status`, `activity_period_days`, and per-channel `active`, `last_config`, and `files_downloaded` values.
- Download/decode counts (`files_downloaded`, `files_attempted`, `files_with_txt_output`).
- Extracted, validated, and unique config counts.
- `raw_json.json_blocks_found`, `json_profiles_found`, `json_configs_converted`, and `json_configs_unsupported`.

A password prompt cannot be completed automatically by GitHub Actions unless the required password is supplied through a supported mechanism. The workflow attempts the files without interactive input; files that Pantegnos cannot decode are treated as per-file failures, not as a reason to fail the main text-channel workflow.

---

# Want your own subscription generator?

1. Fork this repository.
2. Configure `update.py` and `extract_pantegnos`. (see [Configuration](#Configuration))
3. Add the required Telethon secrets in **Settings → Secrets and variables → Actions**. (see [Setting Up Telethon](#Setting-Up-Telethon))
4. Add Optional Rubika secrets (for Iranian users only) (see [Setup rubika as mirror](#Setup-rubika-as-mirror))
5. Use a scheduling method. (see [Scheduling](#scheduling))

---

#  Telethon

Telethon is required to fetch Telegram messages. If `TG_SESSION`, `TG_API_ID`, or `TG_API_HASH` are missing, the workflow will fail.

## Setting Up Telethon

### 1. Create a Telegram API Application

1. Log in to **https://my.telegram.org**.
2. Click **API development tools**.
3. Fill out the form:
   - **App title:** Any name
   - **Short name:** Any unique name
   - **Platform:** Desktop (or any platform)
4. Click **Create application**.
5. Save **API ID** as `TG_API_ID` and **API Hash** as `TG_API_HASH`.

> Alternatively, You can use Telegram Desktop's official API
> ```
> TG_API_ID = 2040
> TG_API_HASH = b18441a1ff607e10a989891a5462e627
> ```

### 2. Generate a Session

Install Telethon locally: `python -m pip install telethon`.

Create `generate_session.py`: (make sure to add your `API_ID` and `API_HASH` values.)

```python
from telethon.sync import TelegramClient
from telethon.sessions import StringSession

API_ID = 12345678               # Replace with your API ID
API_HASH = "your_api_hash"      # Replace with your API Hash

with TelegramClient(StringSession(), API_ID, API_HASH) as client:
    print(client.session.save())
```

Run `python generate_session.py`, complete the phone/code/2FA prompts, and add the printed string as `TG_SESSION`.

The session belongs to your Telegram account. Do not commit it or share it.

Copy it as your `TG_SESSION`.

### 3. Add GitHub Secrets

Add the following repository secrets under **Settings → Secrets and variables → Actions**:

| Secret | Required for | Description |
|---|---|---|
| `TG_API_ID` | Telegram collection | Telegram API application ID |
| `TG_API_HASH` | Telegram collection | Telegram API application hash |
| `TG_SESSION` | Telegram collection and Pantegnos | Telethon `StringSession` for an authorized Telegram account |
| `RUBIKA_SESSION_BASE64` | Optional Rubika mirror | Base64-encoded Rubika `.rp` session file |

The Rubika secret is optional. The three Telegram secrets are required for `update.py` and for downloading NPV files.

## Scheduling

### Manual run

Open **Actions → Update V2Ray Subscription → Run workflow**. The YAML currently enables `workflow_dispatch` and leaves GitHub's cron schedule commented out.

### Automation: Cloudflare Worker (preferred)(recommended for frequent schedules)

A Cloudflare Worker provides a more reliable workflow schedule than GitHub's built-in cron.

### 1. Create a GitHub Personal Access Token

1. Open **GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens**.
2. Click **Generate new token**.
3. Enter your password if prompted.
4. Configure:
   - **Token name:** Any name
   - **Expiration:** **No expiration**
   - **Repository access:** **Only select repositories** → select your fork
   - **Add permissions:** **Actions → Access: Read and write**
5. Click **Generate token**.
6. Copy the token (for example, `github_pat_xxx...`). You won't be able to view it again.

### 2. Create and Configure a Cloudflare Worker

1. Log in to **https://dash.cloudflare.com** (create an account if needed).
2. Go to **Compute → Workers & Pages → Create Application**.
3. Select **Start with Hello World**, choose any worker name, and click **Deploy**.
4. Open **Settings → Variables and secrets → Add**.
5. Create a secret:
   - **Type:** Secret
   - **Name:** `GITHUB_TOKEN`
   - **Value:** Your GitHub personal access token
6. Click **Deploy**.
7. Open **Trigger events → Add → Cron triggers**.
8. Choose either **Execute Worker every** or enter your own **Cron expression**, then click **Add**.
9. Open **Edit code**, replace the default code with the following, and update `owner` and `repo` to match your repository:
    
```javascript
async function trigger(env) {
  const owner = "fifthidea";      // YOUR github username
  const repo = "sub";             // YOUR github repo's name
  const workflow = "sub.yml";     // workflow file name
  const branch = "main";          // repo branch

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
      body: JSON.stringify({
        ref: branch,
      }),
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

16. Click **Deploy**

### 3. Disable GitHub's Schedule

Comment out or remove the schedule from `.github/workflows/sub.yml`:

```yaml
#schedule:
#  - cron: "*/15 * * * *"
```

> also change `timeout-minutes:` value which indicate after how many minutes, the workflow should be killed.

### Automation: GitHub's built-in schedule (alternative)

To enable GitHub's own cron trigger, update the `on` section in `.github/workflows/sub.yml` to:

```yaml
on:
  schedule:
    - cron: "*/15 * * * *"
  workflow_dispatch:
```

> Cron expression values are up to your preferences.

> also you can change `timeout-minutes:` value in `.github/workflow/sub.yml` which indicate after how many minutes, the workflow should be killed.

GitHub scheduled workflows can be delayed during busy periods.

> Do not enable both Cloudflare and GitHub schedules unless you intentionally want two independent triggers.

## Rubika Saved Messages mirror (optional)

The Rubika integration is optional and is intended as an alternative delivery path when GitHub is inaccessible (for Iranian users). It uploads **only** these files to the account's Saved Messages:

1. `sub/sub-full-echless-base64.txt`
2. `sub/ir-echless-base64.txt`
3. `sub/decoded-base64.txt` (optional)

No other files are sent. All three files except `decoded-base64.txt` must exist; if one of the two is missing, the uploader skips the batch and emits a warning.

## Setup rubika as mirror

### Create a Rubika session locally

Run these steps on your own trusted computer, not in GitHub Actions:

First grab/download `rubika-login.py` from this repo. Then, in the same directory:

```powershell
python -m pip install rubpy==7.3.4 python-dotenv==1.2.2
python rubika-login.py
```

`rubika-login.py` starts the interactive Rubpy login flow. Enter your Rubika phone number and the verification code sent by Rubika. With the default configuration, it creates `rubika_session.rp` env file in the current directory.

To convert the session file to Base64 and copy it to the clipboard, run this command in the directory containing the `rubika_session.rp` file:

```powershell
[Convert]::ToBase64String([IO.File]::ReadAllBytes("$PWD\rubika_session.rp")) | Set-Clipboard
```

> Do not paste the Base64 value into chat, a commit, an issue, or a log. It is equivalent to the Rubika session credential.

### Add the GitHub secret

Open **Repository → Settings → Secrets and variables → Actions → New repository secret** and add:

| Secret | Value |
|---|---|
| `RUBIKA_SESSION_BASE64` | Base64 content of `rubika_session.rp` |

The secret is optional. If it is absent, the workflow skips the Rubika upload while keeping the GitHub generation/commit process unchanged. The Actions runner reconstructs the `.rp` file in a temporary directory, restricts its file permissions where supported, and removes it when the process exits.

The workflow installs `rubpy==7.3.4` for the optional upload step. `send_to_rubika.py` sends the files in order and, only after upload calls succeed, sends a separate message containing the Jalali date and Tehran local time.

### Two-hour repeat guard

Before uploading, `send_to_rubika.py` checks recent updates in Saved Messages for any of the two target filenames or the success marker. If a matching item is found within the last two hours, the entire batch is skipped. If Rubika history cannot be checked, the uploader fails closed and skips the batch rather than risk an immediate duplicate send.

This is a practical repeat-reduction measure, not a guarantee against Rubika rate limits or account restrictions. The interval is controlled by `UPLOAD_INTERVAL_SECONDS` in `send_to_rubika.py` (currently two hours).

If one file upload fails, the script still attempts the remaining files. The timestamp message is sent only if 2/2 file uploads succeed (`decoded-base64.txt` is optionally included. if available, then it will get uploaded. if absent, it wont fail the upload process). Rubika errors do not roll back the generated GitHub files because the commit happens first and the workflow marks the Rubika step `continue-on-error: true`.

---

## Troubleshooting

| Symptom | Checks |
|---|---|
| `update.py` cannot connect to Telegram | Confirm `TG_API_ID`, `TG_API_HASH`, and `TG_SESSION`; regenerate the session if revoked. |
| Private Telegram channel is inaccessible | Confirm the Telegram account behind `TG_SESSION` is a member and that the numeric ID is correct. |
| A text channel is not in the merged subscription | Check `stats.json` → `channels` → `active` and `last_config`; it may have no recent extracted link. |
| Pantegnos has no new output | Check `stats.json` → `pantegnos` and the workflow logs; the newest NPV file may be older than three days, unsupported, locked, or undecodable. Previous decoded output is intentionally retained when no new valid links are produced. |
| Raw JSON profiles are skipped | Check `pantegnos.raw_json.json_configs_unsupported` and the log messages; not every JSON profile can be represented as a standard share URI. |
| Rubika upload is skipped | Confirm all three target files exist, the `RUBIKA_SESSION_BASE64` secret is set, and no matching upload was found in Saved Messages in the previous two hours. |
| Rubika history check fails | The uploader deliberately skips sending when it cannot verify the recent history. Check the Rubpy/session connection and try again later. |
| GitHub files update but Rubika does not | This is expected when the optional Rubika step fails; the commit is intentionally performed first. |

## Security notes

- Never commit `TG_SESSION`, `RUBIKA_SESSION_BASE64`, `rubika_session.rp`, `.env`, or a GitHub personal access token.
- Never print session strings or decoded secret contents in Actions logs. Store credentials only in GitHub Secrets or Cloudflare Worker Secrets.
- `TG_SESSION` grants access to the Telegram account. If exposed, revoke the session from Telegram's **Settings → Devices** and generate a new one.
- The Rubika `.rp` file and its Base64 representation grant access to the Rubika account. If exposed, terminate/revoke that session through Rubika's account security/session controls and create a new session.
- `rubika-login.py` should be run only on a trusted local computer. Do not upload the `.rp` file to the repository.

- The Cloudflare GitHub token should be limited to the single repository and the minimum Actions permission needed.
- The Rubika mirror uses a user account session, not a bot token. Keep its secret private and remember that automated uploads can still be subject to Rubika's own policies and rate limits.

## License and third-party notices

The integrated repository includes the Pantegnos executable. These components are released under **GNU AGPL-3.0-only**. The repository's `LICENSE` file contains the full license text, and [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md) records the relevant upstream projects, versions, and provenance. Do not remove upstream copyright/license notices or relicense the AGPL-covered work under an incompatible license.

The Rubika client library `rubpy==7.3.4` is a separate dependency published under LGPLv3; it remains under its own license. Other third-party dependencies retain their respective licenses.

This documentation is not legal advice. Review the included license and upstream notices before redistributing modified versions or operating the software as a network service.

## Acknowledgements

- [Telethon](https://github.com/LonamiWebs/Telethon) — Telegram client library.
- [Pantegnos](https://github.com/FrontierTM/Pantegnos) — NPVT/NPVS decryption utility. `9.4.6` Included.
- [Rubpy](https://pypi.org/project/rubpy/7.3.4/) — Rubika API client.
