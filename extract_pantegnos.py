import asyncio
import base64
import ipaddress
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import jdatetime
import pytz
from urllib.parse import urlsplit, parse_qsl, urlencode, urlunsplit

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import DocumentAttributeFilename, InputMessagesFilterDocument

from validator import validate


# =========================
# CONFIG (EDIT THIS ONLY)
# =========================
# Each value is the maximum number of newest .npvt/.npvs files to download
# from that channel. The limit is combined across both extensions.
# Channel keys can be numeric Telegram IDs or public usernames.
PANTEGNOS_CHANNELS = {
    # -1001234567890: 5,
    # "SomePublicChannel": 10,
    -1001996629183: 200, #ConfigsHUB2
    -1001235816045: 200, #ConfigsHUB
    
}

PANTEGNOS_BINARY = Path(__file__).resolve().parent / "Pantegnos"
PANTEGNOS_TIMEOUT_SECONDS = 900
PANTEGNOS_CHANNEL_ACTIVITY_DAYS = 3
# =========================

SUB_OUTPUT_DIR = Path("sub")
DECODED_FILE = SUB_OUTPUT_DIR / "decoded-plaintext.txt"
DECODED_BASE64_FILE = SUB_OUTPUT_DIR / "decoded-base64.txt"
STATS_FILE = Path("stats.json")

CONFIG_PATTERN = re.compile(
    r"((?:vmess|vless|trojan|ss|ssr|hy2|hysteria|tuic)://[^\s<>\"']+)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------
# Telegram download
# ---------------------------------------------------------------------

def get_document_filename(message) -> str:
    """Return the Telegram document's original filename, if available."""
    try:
        file_info = message.file
        if file_info and file_info.name:
            return file_info.name
    except Exception:
        pass

    document = getattr(message, "document", None)
    if document:
        for attribute in getattr(document, "attributes", []):
            if isinstance(attribute, DocumentAttributeFilename):
                return attribute.file_name

    return ""


def safe_filename_part(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value))
    value = value.strip("._-")
    return (value or "channel")[:60]


async def download_npv_files(download_dir: Path) -> tuple[list[Path], dict]:
    """Download newest NPV files, skipping channels whose latest file is stale."""
    downloaded_files = []
    channel_stats = {}

    if not PANTEGNOS_CHANNELS:
        print("Pantegnos: no channels configured; skipping Telegram file download")
        return downloaded_files, channel_stats

    api_id = int(os.environ["TG_API_ID"])
    api_hash = os.environ["TG_API_HASH"]
    session = os.environ["TG_SESSION"]

    tehran = pytz.timezone("Asia/Tehran")
    cutoff = datetime.now(tehran) - timedelta(days=PANTEGNOS_CHANNEL_ACTIVITY_DAYS)

    client = TelegramClient(
        StringSession(session),
        api_id,
        api_hash,
        connection_retries=1,
        request_retries=1,
    )

    await client.connect()

    try:
        if not await client.is_user_authorized():
            raise RuntimeError("Telegram StringSession is not authorized")

        for channel_ref, raw_limit in PANTEGNOS_CHANNELS.items():
            try:
                file_limit = int(raw_limit)
            except (TypeError, ValueError):
                print(f"Pantegnos: invalid limit for {channel_ref!r}; skipping channel")
                continue

            if file_limit <= 0:
                print(f"Pantegnos: limit is zero for {channel_ref!r}; skipping channel")
                continue

            channel_name = safe_filename_part(str(channel_ref))
            channel_download_count = 0
            latest_file_date = None
            channel_display = str(channel_ref)

            try:
                entity = await client.get_entity(channel_ref)
                channel_display = (
                    getattr(entity, "username", None)
                    or getattr(entity, "title", None)
                    or str(channel_ref)
                )
                print(
                    f"Pantegnos: checking {channel_display} "
                    f"(limit={file_limit}, active_period={PANTEGNOS_CHANNEL_ACTIVITY_DAYS} days)"
                )

                # Document-only iteration reduces Telegram history scanning.
                # Messages are returned newest-first.
                async for message in client.iter_messages(
                    entity,
                    filter=InputMessagesFilterDocument,
                ):
                    if channel_download_count >= file_limit:
                        break

                    if not getattr(message, "document", None):
                        continue

                    original_name = get_document_filename(message)
                    extension = Path(original_name).suffix.lower()
                    if extension not in {".npvt", ".npvs"}:
                        continue

                    # The first matching attachment is the newest NPV file.
                    if latest_file_date is None:
                        latest_file_date = message.date.astimezone(tehran)
                        active = latest_file_date >= cutoff
                        channel_stats[channel_display] = {
                            "active": active,
                            "last_config": jdatetime.datetime.fromgregorian(
                                datetime=latest_file_date
                            ).strftime("%Y/%m/%d %H:%M"),
                            "files_downloaded": 0,
                        }

                        if not active:
                            print(
                                f"Pantegnos: {channel_display}: INACTIVE "
                                f"(last file: {channel_stats[channel_display]['last_config']}; "
                                f"older than {PANTEGNOS_CHANNEL_ACTIVITY_DAYS} days; skipped)"
                            )
                            break

                        print(
                            f"Pantegnos: {channel_display}: ACTIVE "
                            f"(last file: {channel_stats[channel_display]['last_config']})"
                        )

                    destination = download_dir / f"{channel_name}_{message.id}{extension}"
                    try:
                        saved_path = await message.download_media(file=str(destination))
                        if not saved_path:
                            print(
                                f"Pantegnos: download returned no file for "
                                f"{channel_display} message {message.id}"
                            )
                            continue

                        saved_file = Path(saved_path)
                        if not saved_file.is_file():
                            print(
                                f"Pantegnos: downloaded file missing for "
                                f"{channel_display} message {message.id}"
                            )
                            continue

                        downloaded_files.append(saved_file)
                        channel_download_count += 1
                        channel_stats[channel_display]["files_downloaded"] = channel_download_count
                        print(f"Pantegnos: downloaded {saved_file.name}")

                    except Exception as exc:
                        print(
                            f"Pantegnos: download failed for {channel_display} "
                            f"message {message.id}: {type(exc).__name__}: {exc}"
                        )

                if latest_file_date is None:
                    channel_stats[channel_display] = {
                        "active": False,
                        "last_config": None,
                        "files_downloaded": 0,
                    }
                    print(f"Pantegnos: {channel_display}: INACTIVE (no .npvt/.npvs files found)")
                else:
                    print(
                        f"Pantegnos: {channel_display}: downloaded "
                        f"{channel_download_count} file(s)"
                    )

            except Exception as exc:
                channel_stats[channel_display] = {
                    "active": None,
                    "last_config": None,
                    "files_downloaded": channel_download_count,
                    "error": f"{type(exc).__name__}: {exc}",
                }
                print(
                    f"Pantegnos: channel {channel_ref!r} failed: "
                    f"{type(exc).__name__}: {exc}"
                )

    finally:
        await client.disconnect()

    return downloaded_files, channel_stats


# ---------------------------------------------------------------------
# Pantegnos execution
# ---------------------------------------------------------------------

def decode_all_files(encrypted_files: list[Path]) -> tuple[list[str], int]:
    """Run Pantegnos once for the whole input directory.

    Pantegnos already processes directory entries one by one and continues
    after ordinary per-file decode errors. A single invocation avoids its
    five-second end-of-run delay being repeated for every input file.
    """
    decoded_texts = []
    files_with_text_output = 0

    # All downloaded files are already stored in the same temporary folder.
    # Use that folder directly as Pantegnos input to avoid copying up to 400 files.
    input_dir = encrypted_files[0].parent

    with tempfile.TemporaryDirectory(prefix="pantegnos-batch-output-") as temporary_output:
        output_dir = Path(temporary_output)

        command = [
            str(PANTEGNOS_BINARY),
            "-input",
            str(input_dir),
            "-output",
            str(output_dir),
        ]

        stdout_text = ""
        try:
            result = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=PANTEGNOS_TIMEOUT_SECONDS,
                check=False,
            )
            stdout_text = result.stdout or ""
            if result.returncode != 0:
                print(f"Pantegnos: batch decoder exited with code {result.returncode}")
            else:
                print("Pantegnos: batch decoder process completed")

        except subprocess.TimeoutExpired as exc:
            print(
                f"Pantegnos: batch decoder timed out after "
                f"{PANTEGNOS_TIMEOUT_SECONDS}s; reading any partial output"
            )
            partial = exc.stdout or ""
            if isinstance(partial, bytes):
                partial = partial.decode("utf-8", errors="replace")
            stdout_text = partial

        except OSError as exc:
            print(
                f"Pantegnos: could not execute binary: "
                f"{type(exc).__name__}: {exc}"
            )

        # Keep useful per-file diagnostics without dumping the full banner.
        for line in stdout_text.splitlines():
            clean_line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line).strip()
            if any(marker in clean_line for marker in (
                "Decrypting:", "[!] Error", "Error reading", "No matching module",
                "Invalid format", "[+] Saved to:", "All files processed",
            )):
                print(f"Pantegnos: {clean_line}")

        # Even if the process timed out or returned non-zero, retain any text
        # files it managed to create before stopping.
        for output_file in output_dir.rglob("*.txt"):
            try:
                content = output_file.read_text(encoding="utf-8", errors="replace")
                if content.strip():
                    files_with_text_output += 1
                    decoded_texts.append(content)
            except OSError as exc:
                print(f"Pantegnos: cannot read {output_file}: {exc}")

    return decoded_texts, files_with_text_output


# ---------------------------------------------------------------------
# Config extraction, validation and duplicate normalization
# ---------------------------------------------------------------------

def extract_configs(text: str) -> list[str]:
    if not text:
        return []

    configs = []

    for config in CONFIG_PATTERN.findall(text):
        config = config.replace("`", "").strip()
        config = config.rstrip(".,;!?")

        closing_to_opening = {
            ")": "(",
            "]": "[",
            "}": "{",
        }

        while config and config[-1] in closing_to_opening:
            closing = config[-1]
            opening = closing_to_opening[closing]

            if config.count(closing) > config.count(opening):
                config = config[:-1]
            else:
                break

        if config:
            configs.append(config)

    return configs


def normalize_host_address(host: str) -> str:
    host = host.strip().lower().rstrip(".")

    try:
        return ipaddress.ip_address(host).compressed
    except ValueError:
        return host


def normalize_server_netloc(netloc: str) -> str:
    userinfo, separator, hostport = netloc.rpartition("@")

    if not separator:
        return netloc

    if hostport.startswith("["):
        closing_bracket = hostport.find("]")
        if closing_bracket == -1:
            return netloc

        host = hostport[1:closing_bracket]
        suffix = hostport[closing_bracket + 1:]
        normalized_hostport = f"[{normalize_host_address(host)}]{suffix}"

    else:
        host, colon, port = hostport.rpartition(":")
        if colon and port.isdigit():
            normalized_hostport = f"{normalize_host_address(host)}:{port}"
        else:
            normalized_hostport = normalize_host_address(hostport)

    return f"{userinfo}@{normalized_hostport}"


def normalize_config(config: str) -> str:
    """Build a canonical deduplication key without changing the output URI."""
    config = config.replace("`", "").strip()

    try:
        parts = urlsplit(config)
    except ValueError:
        return config

    scheme = parts.scheme.lower()

    if scheme == "vmess":
        try:
            payload = parts.netloc or parts.path.lstrip("/")
            padding = "=" * (-len(payload) % 4)
            decoded = base64.urlsafe_b64decode(payload + padding)
            obj = json.loads(decoded.decode("utf-8"))

            if not isinstance(obj, dict):
                raise ValueError("VMess payload is not a JSON object")

            obj.pop("ps", None)

            for key in ("add", "host", "sni"):
                value = obj.get(key)
                if isinstance(value, str) and value.strip():
                    obj[key] = normalize_host_address(value)

            canonical_json = json.dumps(
                obj,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            )
            canonical_payload = base64.urlsafe_b64encode(
                canonical_json.encode("utf-8")
            ).decode("ascii").rstrip("=")

            return f"vmess://{canonical_payload}"

        except Exception:
            pass

    params = parse_qsl(parts.query, keep_blank_values=True)
    param_values = {key.lower(): value for key, value in params}
    transport = param_values.get("type", "").lower()
    header_type = param_values.get("headertype", "").lower()

    normalized_params = []

    for key, value in params:
        key_lower = key.lower()

        # Omit VLESS parameters whose explicit values are the defaults.
        if scheme == "vless" and (
            (key_lower == "encryption" and value.strip().lower() == "none")
            or (key_lower == "type" and value.strip().lower() == "tcp")
        ):
            continue

        # Treat an empty VLESS security value as security=none.
        if (
            scheme == "vless"
            and key_lower == "security"
            and value.strip().lower() in ("", "none")
        ):
            value = "none"

        # Ignore the default root path for TCP with an HTTP header.
        if (
            scheme == "vless"
            and key_lower == "path"
            and value == "/"
            and transport == "tcp"
            and header_type == "http"
        ):
            continue

        if key_lower in ("host", "sni"):
            value = value.lower()

        normalized_params.append((key, value))

    normalized_params.sort()

    return urlunsplit((
        scheme,
        normalize_server_netloc(parts.netloc),
        parts.path,
        urlencode(normalized_params),
        "",
    ))


def deduplicate_configs(configs: list[str]) -> list[str]:
    seen = set()
    unique = []

    for config in configs:
        key = normalize_config(config)
        if key not in seen:
            seen.add(key)
            unique.append(config)

    return unique


# ---------------------------------------------------------------------
# Output and stats helpers
# ---------------------------------------------------------------------

def write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(path.name + ".tmp")
    temporary_path.write_text(content, encoding="utf-8")
    temporary_path.replace(path)


def count_existing_configs(path: Path) -> int:
    if not path.is_file():
        return 0

    try:
        return sum(1 for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip())
    except OSError:
        return 0


def load_stats() -> dict:
    if not STATS_FILE.is_file():
        return {}

    try:
        data = json.loads(STATS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        print(f"Pantegnos: could not read stats.json: {type(exc).__name__}: {exc}")
        return {}


def save_stats(stats: dict) -> None:
    write_text_atomic(
        STATS_FILE,
        json.dumps(stats, indent=4, ensure_ascii=False) + "\n",
    )


# ---------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------

def main() -> int:
    downloaded_files = []
    channel_activity_stats = {}
    attempted_files = 0
    files_with_text_output = 0
    extracted_configs = []
    validated_configs = []
    unique_configs = []
    status = "failed"
    error_message = None

    temporary_root = None

    try:
        if not PANTEGNOS_CHANNELS:
            status = "no_channels_configured"
        else:
            temporary_root = tempfile.TemporaryDirectory(prefix="pantegnos-run-")
            download_dir = Path(temporary_root.name) / "downloads"
            download_dir.mkdir(parents=True, exist_ok=True)

            downloaded_files, channel_activity_stats = asyncio.run(download_npv_files(download_dir))

            if not downloaded_files:
                status = "no_matching_files"
            else:
                attempted_files = len(downloaded_files)

                try:
                    decoded_texts, files_with_text_output = decode_all_files(downloaded_files)
                except Exception as exc:
                    # Pantegnos is optional: unexpected decoder errors must not
                    # stop the normal subscription workflow.
                    print(
                        f"Pantegnos: unexpected batch decoder error: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    decoded_texts = []
                    files_with_text_output = 0

                for decoded_text in decoded_texts:
                    extracted_configs.extend(extract_configs(decoded_text))

                validated_configs = [
                    config for config in extracted_configs
                    if validate(config)
                ]
                unique_configs = deduplicate_configs(validated_configs)

                if unique_configs:
                    plaintext = "\n".join(unique_configs)
                    encoded = base64.b64encode(plaintext.encode("utf-8")).decode("ascii")

                    write_text_atomic(DECODED_FILE, plaintext)
                    write_text_atomic(DECODED_BASE64_FILE, encoded)
                    status = "updated"
                    print(f"Pantegnos: wrote {len(unique_configs)} unique valid config(s)")
                else:
                    status = "no_decoded_configs"
                    print(
                        "Pantegnos: no valid configs were extracted; "
                        "decoded.txt and decoded-base64.txt were left unchanged"
                    )

    except Exception as exc:
        # This feature must never prevent the regular subscription workflow
        # from completing. The workflow also marks this step continue-on-error.
        status = "failed"
        error_message = f"{type(exc).__name__}: {exc}"
        print(f"Pantegnos: non-fatal error: {error_message}")

    finally:
        if temporary_root is not None:
            temporary_root.cleanup()

        stats = load_stats()
        subscriptions = stats.setdefault("subscriptions", {})
        if not isinstance(subscriptions, dict):
            subscriptions = {}
            stats["subscriptions"] = subscriptions

        # Count the file that actually remains in the repository. If this run
        # produced nothing, the last successful decoded.txt (if any) is kept.
        subscriptions["decoded"] = count_existing_configs(DECODED_FILE)

        stats["pantegnos"] = {
            "activity_period_days": PANTEGNOS_CHANNEL_ACTIVITY_DAYS,
            "channels": channel_activity_stats,
            "status": status,
            "files_downloaded": len(downloaded_files),
            "files_attempted": attempted_files,
            "files_with_txt_output": files_with_text_output,
            "configs_extracted": len(extracted_configs),
            "configs_valid": len(validated_configs),
            "configs_unique": len(unique_configs),
        }

        if error_message:
            stats["pantegnos"]["error"] = error_message

        try:
            save_stats(stats)
        except Exception as exc:
            print(f"Pantegnos: could not update stats.json: {type(exc).__name__}: {exc}")

    # Deliberately return success: Pantegnos extraction is an optional stage.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
