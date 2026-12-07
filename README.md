# Telegram V2Ray Subscription Generator
Automatically builds V2Ray subscriptions from one or more public/private Telegram channels/groups using **Telethon** and GitHub Actions.

Every 15 minutes, the workflow fetches configurations from each configured Telegram channel/group using Telethon. Depending on the selected `LIMIT_MODE`, it can scan a fixed number of messages, stop after collecting a target number of extracted configs, or stop after collecting a target number of unique valid configs.

Extracted proxy configs are validated, deduplicated, filtered, and then used to generate both per-channel and merged subscriptions. Channels inactive for the configured period are automatically excluded from merged subscriptions until they publish new configs again.

---

#  Supported Protocols

The extractor currently supports the following proxy protocols:

`vless://`, `vmess://`, `trojan://`, `ss://`, `ssr://`, `hy2://`, `hysteria://` and `tuic://`

# Validation `(validator.py)`

Every extracted configuration is validated after deduplication. The validator checks only the minimum fields required for V2Ray-compatible clients to parse a configuration.

> Currently only **VLESS**, **VMess**, and **Trojan** are validated, as they make up the vast majority of extracted nodes. All other protocols are passed through.

| Protocol   | Required fields                                                                                                                              |
|------------|----------------------------------------------------------------------------------------------------------------------------------------------|
| **VLESS**  | Valid `UUID`, Non-Empty server field, valid port (`1-65535`), `pbk` when `security=reality`, valid transport if `type` is present |
| **VMess**  | Valid `UUID`, Non-Empty server field, valid port (`1-65535`), `pbk` when `tls=reality`, valid transport if `net` is present       |
| **Trojan** | Non-empty password, Non-Empty server field, valid port (`1-65535`), valid transport if `type` is present                          |

Configurations missing any required field are discarded.

The validator is intentionally conservative. It only rejects configurations that are **guaranteed to be structurally invalid**.

It does **not** validate optional fields such as `host`, `path`, `sni`, `flow`, `fp`, or `sid`, nor does it check whether servers are online. This minimizes false positives and avoids discarding potentially working configurations.

#  Deduplication

Deduplication happens in multiple stages:

- **Per-channel:** each Telegram channel is deduplicated before its own subscription is generated.
- **Global:** all channels are merged and deduplicated again before generating the combined subscriptions.
- **On Extraction** if `LIMIT_MODE = "UNIQUE"`
- **After Removing ECH Parameter** to avoid same configs that only differ in ech parameter (only in ECHLess variant)

## Duplicate detection

The following differences are **ignored**:

* Display name / remark (`#...`)
* Query parameter order
* Markdown backticks (`` ` ``)
* Upper/lowercase differences in `host` and `sni`
* `security=` and `security=none` is treated as same.
* `path=/` and no `path` query parameter is treated as same. (this is only true for configs that are VLESS and `type=tcp` + `headerType=http`)
* if `encryption=none` and also `type=tcp`, then they don't matter if those query parameters are included in config uri or not.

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

##  Generated Files

| File                       | Description                                                                         |
| -------------------------- | ----------------------------------------------------------------------------------- |
| `sub/*-base64.txt`         | Configs from merge pool encoded in base64                                           |
| `sub/*-plaintext.txt`      | Configs from merge pool in plaintext                                                |
| `channels/*.txt`           | Validated and deduplicated configs collected from that channel.                     |
| `stats.json`               | Update time, subscription sizes, per-channel statistics and activity information.   |
| `sub/sub-full-*.txt`       | includes all configs from merge pool. also there is an ECHLess variant where included configs does not have `ech` parameter. All other parameters remain unchanged.|
| `sub/ir-*.txt`             | includes configs from merge pool, where `server`, `host`, or `sni` is an Iranian IP, a domain resolving to an Iranian IP, or a `.ir` domain. atleast one condition has to match for a config to be included in `ir.txt` also there is an ECHLess variant where included configs does not have `ech` parameter. All other parameters remain unchanged.|
| `sub/ir-actual.txt`        | includes configs from merge pool,, where only `server` is an Iranian IP, a domain resolving to an Iranian IP, or a `.ir` domain. atleast one condition has to match for a config to be included in `ir-actual.txt`   |



### `stats.json`

Contains the update time, subscription sizes, and active status of every channel included in the merged subscriptions.

Example:
```json
{
    "updated": "1405/04/13 09:02",
    "subscriptions": {
        "sub-full": 1871,
        "ir": 271,
        "ir-actual": 149
    },
    "channels": {
        "ConfigsHUB2": {
            "configs": 971,
            "active": true,
            "last_config": "1405/04/13 09:02"
        }
    }
}
```

### `sub/ir.txt`

A config is included after validation and deduplication in `sub/ir.txt` if at least one of these is true:

**`server` parameter**
- `server` is an Iranian IPv4 or IPv6 address.
- `server` is a domain that resolves to at least one Iranian IPv4 or IPv6 address.
- `server` is a domain ending in `.ir`.

**`host` parameter**
- `host` is an Iranian IPv4 or IPv6 address.
- `host` is a domain that resolves to at least one Iranian IPv4 or IPv6 address.
- `host` is a domain ending in `.ir`.

**`sni` parameter**
- `sni` is an Iranian IPv4 or IPv6 address.
- `sni` is a domain that resolves to at least one Iranian IPv4 or IPv6 address.
- `sni` is a domain ending in `.ir`.

> For `sub/ir-actual.txt`, only atleast one condition for the `server` parameter should be met.

> DNS lookups currently use only `A` records (IPv4). Direct IPv4 and IPv6 addresses inside configurations are both checked against Iranian IP ranges.

> nslookup results are stored in `dns_cache.json` for future runs (with expiry date of 30 days).

---

#### `ir-range.txt`

Contains IR IP-Ranges in CIDR format \
Used as a fallback if RIPE and IPDeny fail to fetch IR IP-Ranges. \
Downloaded from: https://www.ip2location.com/free/visitor-blocker 

Last update: **07 Jul 2026 13:41:41 GMT**

---

##  Configuration

Telegram channels and groups are configured in `update.py`.

Example:
```python
CHANNELS = {
    "ConfigsHUB2": {"limit": 1600, "name": "CFGHB2"},
    "TheFreeConfigs": 300,
    -1001234567890: {"limit": 1000, "name": "Private backup"},
    -1009876543210: 500
}

CHANNEL_ACTIVITY_DAYS = 3
DNS_WORKERS = 32
MAX_FILENAME_LENGTH = 100
LIMIT_MODE = "CONFIGS"         # MESSAGES or CONFIGS or UNIQUE
CONFIGS_MODE_MAX_MESSAGES_SCAN_BEFORE_EXHAUSTION = 2000
UNIQUE_MODE_MAX_MESSAGES_SCAN_BEFORE_EXHAUSTION = 4000
DNS_CACHE_TTL = 30 * 24 * 60 * 60   # 30 days
CHANNEL_WORKERS = 3
```

Both Usernames and Numeric IDs are accepted for channels and groups (e.g. `"ConfigsHUB2"`,`-1001234567890`). (Required)

> When using a numeric ID for a private channel or group, the Telegram account associated with TG_SESSION must already be a member of that chat. Otherwise, Telethon cannot access its messages.

When `LIMIT_MODE` is set to `MESSAGES`, `"limit"` value represents the number of recent Telegram messages to scan for configs.

When `LIMIT_MODE` is set to `CONFIGS`, `"limit"` value represents the number of extracted recent configs to collect before stopping.

`CONFIGS_MODE_MAX_MESSAGES_SCAN_BEFORE_EXHAUSTION` prevents endless scanning on inactive or low-volume channels. this is used for `LIMIT_MODE = "CONFIGS"`. It means Stop scanning after `x` messages even if `y` configs have not been found.

When `LIMIT_MODE` is set to `UNIQUE`, `"limit"` value represents the number of recent unique configs to collect (not duplicate).

`UNIQUE_MODE_MAX_MESSAGES_SCAN_BEFORE_EXHAUSTION` prevents endless scanning on inactive or low-volume channels. this is used for `LIMIT_MODE = "UNIQUE"`. It means Stop scanning after `x` messages even if `y` unique configs have not been found.

> even if `LIMIT_MODE = "UNIQUE"`, The final number reported in stats.json can still be lower because validation happens afterward and invalid configs are removed.

> The `limit` value is required for every channel entry.

The optional `"name"` field specifies a custom output filename. If omitted, the public username is used. If the chat has no username (private chats), the numeric ID is used instead.

> Custom filenames are automatically sanitized to remove invalid filename characters, avoid reserved Windows filenames, and enforce the maximum filename length.

`CHANNEL_ACTIVITY_DAYS` specifies how many days may pass since a channel or group last published at least one valid proxy configuration before it is excluded from the merged subscriptions. This is independent of `LIMIT_MODE`.

> Once an inactive channel publishes configs again, it is automatically included on the next workflow run.

`DNS_WORKERS` specifies the maximum number of concurrent DNS lookups performed while generating `sub/ir.txt` and `sub/ir-actual.txt`.

`DNS_CACHE_TTL` defines the ammount of time should pass before cache result is ignored and new nslookup happens.

`CHANNEL_WORKERS` defines number of cocurrent Telegram channel workers that fetch channels messages/configs. Keep in mind that if you use large values you will meet FloodWaitError from Telegram.

# Want your own subscription generator?

1. Fork this repository.
2. Edit `update.py` and add your own channels.
3. Add the required Telethon secrets in **Settings → Secrets and variables → Actions**.
4. Enable the schedule in `.github/workflows/sub.yml` by uncommenting:
```yaml
#schedule:
#  - cron: "*/15 * * * *"
```

> also change `timeout-minutes:` value which indicate after how many minutes, the workflow should be killed.

> You can change the cron expression to any schedule you prefer.

> For more reliable scheduling, consider using a Cloudflare Worker with GitHub API access to trigger the workflow. GitHub's built-in scheduled workflows may be delayed during peak traffic.

> You may want to check other Optional Steps too.

5. Run the workflow manually at least once.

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

Install Telethon:

```bash
pip install telethon
```

Create `generate_session.py`, make sure to add your `API_ID` and `API_HASH` values :

```python
from telethon.sync import TelegramClient
from telethon.sessions import StringSession

API_ID = 12345678               # Replace with your API ID
API_HASH = "your_api_hash"      # Replace with your API Hash

with TelegramClient(StringSession(), API_ID, API_HASH) as client:
    print(client.session.save())
```

Run:

```bash
python generate_session.py
```

The first time, Telethon asks for your phone number, login code, and 2FA password (if enabled), then prints a string like:

```text
1AQAOMT...
```

Copy it as your `TG_SESSION`.

### 3. Add GitHub Secrets

Open **Settings → Secrets and variables → Actions → New repository secret** and create:

| Secret Name   | Value                        |
|---------------|------------------------------|
| `TG_API_ID`   | Your API ID                  |
| `TG_API_HASH` | Your API Hash                |
| `TG_SESSION`  | The generated session string |

## Use a Cloudflare Worker for Scheduling (Optional)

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

# Security Notes

- Never commit `TG_API_ID`, `TG_API_HASH`, or `TG_SESSION` to Git.
- If you are using Cloudflare worker for workflow schedule, never commit your Github Token.
- Never share `TG_SESSION`; it grants access to your Telegram account.
- If it is ever leaked, revoke the session from **Telegram → Settings → Devices** and generate a new one.

# To Do
- Add encrypted configs in .npvt and .npvs files to the merge pool using Pantegnos
- Add Upload subscription files to Rubika (Optional)(For Iranian users)
