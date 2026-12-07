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
from urllib.parse import urlsplit, parse_qsl, urlencode, urlunsplit, quote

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



# ---------------------------------------------------------------------
# Raw NPV JSON -> standard share URI conversion
# ---------------------------------------------------------------------
# Conversion rules adapted from Kourosh242/open-NPV, src/core/convert.ts.
# The upstream project is licensed under AGPL-3.0-only; retain attribution
# and comply with that license when redistributing this adapted code.
# https://github.com/Kourosh242/open-NPV

NPV_CONFIG_TYPES = {
    1: "vmess",
    3: "ss",
    5: "vless",
    6: "trojan",
}

NPV_SUPPORTED_NETWORKS = {
    "tcp", "raw", "ws", "h2", "http", "grpc", "kcp", "quic",
    "httpupgrade", "xhttp",
}


def _npv_string(value) -> str:
    """Match open-NPV's scalar-to-string conversion."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)
    return ""


def _npv_truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    return _npv_string(value).lower() in {"true", "1", "yes"}


def _npv_encode(value: str) -> str:
    # JavaScript encodeURIComponent-compatible safe characters.
    return quote(str(value), safe="-_.!~*'()")


def _npv_query(entries: list[tuple[str, str | None]]) -> str:
    return "&".join(
        f"{_npv_encode(key)}={_npv_encode(value)}"
        for key, value in entries
        if value is not None
    )


def _npv_fragment(name: str) -> str:
    return f"#{_npv_encode(name)}" if name else ""


def _npv_port(value) -> int:
    text = _npv_string(value).strip()
    if not re.fullmatch(r"\d+", text):
        raise ValueError("invalid or missing server port")
    number = int(text)
    if not 1 <= number <= 65535:
        raise ValueError("server port is outside 1-65535")
    return number


def _npv_endpoint(profile: dict) -> tuple[str, int]:
    host = _npv_string(profile.get("server")).strip()
    number = 0
    port_value = profile.get("serverPort") or profile.get("port")
    if port_value not in (None, ""):
        number = _npv_port(port_value)

    address = _npv_string(profile.get("address")).strip()
    if not host:
        bracket = re.fullmatch(r"\[([^\]]+)\](?::(\d+))?", address)
        if bracket:
            host = bracket.group(1)
            if not number and bracket.group(2):
                number = _npv_port(bracket.group(2))
        elif address.count(":") == 1:
            host, address_port = address.split(":", 1)
            if not number:
                number = _npv_port(address_port)
        else:
            host = address

    bracket = re.fullmatch(r"\[([^\]]+)\]:(\d+)", host)
    if bracket:
        host = bracket.group(1)
        if not number:
            number = _npv_port(bracket.group(2))
    elif host.count(":") == 1:
        host, host_port = host.split(":", 1)
        if not number:
            number = _npv_port(host_port)

    host = host.strip("[]")
    if not host or re.search(r"[\s/@?#]", host):
        raise ValueError("server address is invalid")
    return host, _npv_port(number)


def _npv_host_port(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _npv_flat_profile(profile: dict, wrapper: dict | None = None) -> str:
    """Convert one NPV v2rayProfile to a standard share URI.

    The field mapping and parameter order mirror open-NPV's
    flatConfiguration()/streamEntries()/vmessURI() implementation.
    """
    wrapper = wrapper or {}
    flat = {
        key: (
            json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            if isinstance(value, (dict, list))
            else _npv_string(value)
        )
        for key, value in profile.items()
    }
    if wrapper.get("address"):
        flat["address"] = _npv_string(wrapper.get("address"))

    config_type_text = flat.get("configType", "")
    config_type = int(config_type_text) if re.fullmatch(r"\d+", config_type_text) else 0
    protocol = NPV_CONFIG_TYPES.get(config_type)
    if protocol is None:
        raise ValueError(f"unsupported configType: {config_type_text or 'missing'}")

    name = (
        _npv_string(wrapper.get("name"))
        or flat.get("remarks")
        or flat.get("name")
        or "کانفیگ بدون نام"
    )
    host, server_port = _npv_endpoint(flat)
    password = flat.get("password", "")
    if not password:
        raise ValueError("profile has no connection ID/password")

    network = (flat.get("network") or "tcp").lower()
    security = (flat.get("security") or "none").lower()
    if network not in NPV_SUPPORTED_NETWORKS:
        raise ValueError(f"unsupported transport: {network}")
    if security not in {"none", "tls", "reality"}:
        raise ValueError(f"unsupported security: {security}")
    if protocol == "vmess" and (security == "reality" or network == "xhttp"):
        raise ValueError("VMess share links cannot represent REALITY or XHTTP")

    entries: list[tuple[str, str | None]] = [
        ("type", network),
        ("security", security),
    ]

    def add(key: str, value: str | None) -> None:
        if value is not None and value != "":
            entries.append((key, value))

    if network == "ws":
        add("path", flat.get("path"))
        add("host", flat.get("host"))
    elif network == "grpc":
        add("serviceName", flat.get("serviceName"))
        entries.append(("mode", flat.get("mode") or "gun"))
        add("authority", flat.get("authority"))
    elif network == "kcp":
        add("headerType", flat.get("headerType"))
        add("seed", flat.get("seed"))
    elif network == "quic":
        add("quicSecurity", flat.get("quicSecurity"))
        add("key", flat.get("key"))
        add("headerType", flat.get("headerType"))
    elif network == "httpupgrade":
        add("path", flat.get("path"))
        add("host", flat.get("host"))
    elif network == "xhttp":
        add("path", flat.get("path"))
        add("host", flat.get("host"))
        add("mode", flat.get("xhttpMode") or flat.get("mode"))
        add("extra", flat.get("xhttpExtra"))
    elif network in {"tcp", "raw"}:
        header_type = flat.get("headerType", "")
        if header_type and header_type != "none":
            entries.append(("headerType", header_type))
            add("host", flat.get("host"))
            add("path", flat.get("path"))
    elif network in {"http", "h2"}:
        add("host", flat.get("host"))
        add("path", flat.get("path"))

    insecure_value = flat.get("tlsAllowInsecure")
    if insecure_value is None:
        insecure_value = flat.get("insecure", "false")
    allow_insecure = _npv_truthy(insecure_value)

    if security == "tls":
        add("sni", flat.get("sni"))
        add("fp", flat.get("fingerPrint") or flat.get("fingerprint"))
        add("alpn", flat.get("alpn"))
        if allow_insecure:
            entries.append(("allowInsecure", "1"))
        add("ech", flat.get("ech"))
        add("pcs", flat.get("pcs"))
        add("vcn", flat.get("vcn"))

    if security == "reality":
        public_key = flat.get("publicKey", "")
        if not public_key:
            raise ValueError("REALITY profile has no public key")
        add("sni", flat.get("sni"))
        add("fp", flat.get("fingerPrint") or flat.get("fingerprint"))
        entries.append(("pbk", public_key))
        # An explicitly empty shortId is meaningful and must be retained.
        if "shortId" in flat:
            entries.append(("sid", flat["shortId"]))
        add("spx", flat.get("spiderX"))
        add("pqv", flat.get("pqv") or flat.get("mldsa65Verify"))

    add("fm", flat.get("fm") or flat.get("finalmask"))
    endpoint = _npv_host_port(host, server_port)
    query = _npv_query(entries)
    fragment = _npv_fragment(name)

    if protocol == "vless":
        entries.append(("encryption", flat.get("encryption") or flat.get("method") or "none"))
        if flat.get("flow"):
            entries.append(("flow", flat["flow"]))
        return (
            f"vless://{_npv_encode(password)}@{endpoint}?"
            f"{_npv_query(entries)}{fragment}"
        )

    if protocol == "trojan":
        return f"trojan://{_npv_encode(password)}@{endpoint}?{query}{fragment}"

    if protocol == "vmess":
        header_type = flat.get("headerType") or "none"
        path = flat.get("path") or ""
        transport_host = flat.get("host") or ""
        if network == "kcp":
            path = path or flat.get("seed") or ""
        if network == "grpc":
            header_type = flat.get("mode") or "gun"
            path = path or flat.get("serviceName") or ""
            transport_host = transport_host or flat.get("authority") or ""
        if ((network in {"tcp", "raw"} and header_type == "none") or network == "quic"):
            path = ""
            transport_host = ""

        alter_id_text = flat.get("alterId", "0")
        alter_id = int(alter_id_text) if re.fullmatch(r"\d+", alter_id_text) else 0
        payload = {
            "v": "2",
            "ps": name,
            "add": host,
            "port": str(server_port),
            "id": password,
            "aid": str(alter_id),
            "scy": flat.get("method") or "auto",
            "net": network,
            "type": header_type,
            "host": transport_host,
            "path": path,
            "tls": "tls" if flat.get("security") == "tls" else "",
            "sni": flat.get("sni") or "",
            "fp": flat.get("fingerPrint") or flat.get("fingerprint") or "",
            "alpn": flat.get("alpn") or "",
        }
        if flat.get("security") == "tls" and allow_insecure:
            payload["insecure"] = "1"
        encoded = base64.b64encode(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")
        return f"vmess://{encoded}"

    # Shadowsocks share links cannot represent additional stream/security settings.
    method = flat.get("method", "")
    if not method or ":" in method:
        raise ValueError("Shadowsocks encryption method is invalid")
    if flat.get("network") or flat.get("security"):
        raise ValueError("Shadowsocks share links cannot represent transport/security settings")
    userinfo = base64.urlsafe_b64encode(f"{method}:{password}".encode("utf-8")).decode("ascii").rstrip("=")
    return f"ss://{userinfo}@{endpoint}{fragment}"



def _npv_header_host(headers) -> str:
    if not isinstance(headers, dict):
        return ""
    for key, value in headers.items():
        if str(key).lower() == "host":
            if isinstance(value, list):
                return _npv_string(value[0]) if value else ""
            return _npv_string(value)
    return ""


def _npv_outbound_to_uri(outbound: dict, root: dict, index: int) -> str | None:
    """Convert one supported Xray outbound using open-NPV's field mapping."""
    protocol = _npv_string(outbound.get("protocol")).lower()
    passthrough = {"freedom", "blackhole", "dns", "loopback", ""}
    if protocol in passthrough:
        return None

    protocol_types = {"vless": 5, "vmess": 1, "trojan": 6, "shadowsocks": 3}
    if protocol not in protocol_types:
        raise ValueError(f"unsupported outbound protocol: {protocol}")

    all_outbounds = root.get("outbounds")
    count = sum(
        1 for item in all_outbounds
        if isinstance(item, dict) and _npv_string(item.get("protocol")).lower() not in passthrough
    ) if isinstance(all_outbounds, list) else 1
    tag = _npv_string(outbound.get("tag"))
    name = _npv_string(root.get("remarks")) or tag or "کانفیگ"
    if count > 1:
        name += f" · {tag or index + 1}"

    settings = outbound.get("settings") if isinstance(outbound.get("settings"), dict) else {}
    stream = outbound.get("streamSettings") if isinstance(outbound.get("streamSettings"), dict) else {}
    profile = {
        "configType": str(protocol_types[protocol]),
        "network": _npv_string(stream.get("network")),
        "security": _npv_string(stream.get("security")),
    }

    mux = outbound.get("mux")
    if isinstance(mux, dict) and _npv_truthy(mux.get("enabled")):
        raise ValueError("enabled mux cannot be represented in a share URI")
    if isinstance(outbound.get("proxySettings"), dict):
        raise ValueError("proxySettings cannot be represented in a share URI")
    if isinstance(stream.get("sockopt"), dict) or isinstance(stream.get("finalmask"), dict):
        raise ValueError("sockopt/finalmask cannot be represented in a share URI")

    if protocol in {"vless", "vmess"}:
        servers = settings.get("vnext") if isinstance(settings.get("vnext"), list) else []
        servers = [item for item in servers if isinstance(item, dict)]
        if len(servers) != 1:
            raise ValueError("outbound must contain exactly one vnext server")
        server = servers[0]
        users = server.get("users") if isinstance(server.get("users"), list) else []
        users = [item for item in users if isinstance(item, dict)]
        if len(users) != 1:
            raise ValueError("outbound must contain exactly one user")
        user = users[0]
        profile.update({
            "server": _npv_string(server.get("address")),
            "serverPort": _npv_string(server.get("port")),
            "password": _npv_string(user.get("id")),
            "flow": _npv_string(user.get("flow")),
            "method": _npv_string(user.get("encryption" if protocol == "vless" else "security")),
            "alterId": _npv_string(user.get("alterId")),
        })
    else:
        servers = settings.get("servers") if isinstance(settings.get("servers"), list) else []
        servers = [item for item in servers if isinstance(item, dict)]
        if len(servers) != 1:
            raise ValueError("outbound must contain exactly one server")
        server = servers[0]
        profile.update({
            "server": _npv_string(server.get("address")),
            "serverPort": _npv_string(server.get("port")),
            "password": _npv_string(server.get("password")),
            "method": _npv_string(server.get("method")),
            "flow": _npv_string(server.get("flow")),
        })
        if protocol == "shadowsocks" and (
            _npv_string(server.get("plugin")) or _npv_truthy(server.get("uot"))
        ):
            raise ValueError("Shadowsocks plugin/UoT cannot be represented in a share URI")

    tls = stream.get("tlsSettings") if isinstance(stream.get("tlsSettings"), dict) else {}
    reality = stream.get("realitySettings") if isinstance(stream.get("realitySettings"), dict) else {}
    profile.update({
        "sni": _npv_string(tls.get("serverName") if tls.get("serverName") is not None else reality.get("serverName")),
        "fingerPrint": _npv_string(tls.get("fingerprint") if tls.get("fingerprint") is not None else reality.get("fingerprint")),
        "alpn": ",".join(_npv_string(item) for item in tls.get("alpn", [])) if isinstance(tls.get("alpn"), list) else _npv_string(tls.get("alpn")),
        "tlsAllowInsecure": _npv_string(tls.get("allowInsecure")),
        "publicKey": _npv_string(reality.get("publicKey")),
        "shortId": _npv_string(reality.get("shortId")),
        "spiderX": _npv_string(reality.get("spiderX")),
        "mldsa65Verify": _npv_string(reality.get("mldsa65Verify")),
        "ech": _npv_string(tls.get("echConfigList")),
        "pcs": _npv_string(tls.get("pinnedPeerCertSha256")),
        "vcn": _npv_string(tls.get("verifyPeerCertByName")),
    })

    network = profile["network"]
    if network == "ws":
        ws = stream.get("wsSettings") if isinstance(stream.get("wsSettings"), dict) else {}
        profile["path"] = _npv_string(ws.get("path"))
        profile["host"] = _npv_string(ws.get("host")) or _npv_header_host(ws.get("headers"))
    elif network == "grpc":
        grpc = stream.get("grpcSettings") if isinstance(stream.get("grpcSettings"), dict) else {}
        profile["serviceName"] = _npv_string(grpc.get("serviceName"))
        profile["authority"] = _npv_string(grpc.get("authority"))
        profile["mode"] = "multi" if _npv_truthy(grpc.get("multiMode")) else "gun"
    elif network == "kcp":
        kcp = stream.get("kcpSettings") if isinstance(stream.get("kcpSettings"), dict) else {}
        header = kcp.get("header") if isinstance(kcp.get("header"), dict) else {}
        profile["seed"] = _npv_string(kcp.get("seed"))
        profile["headerType"] = _npv_string(header.get("type"))
    elif network == "quic":
        quic = stream.get("quicSettings") if isinstance(stream.get("quicSettings"), dict) else {}
        header = quic.get("header") if isinstance(quic.get("header"), dict) else {}
        profile["quicSecurity"] = _npv_string(quic.get("security"))
        profile["key"] = _npv_string(quic.get("key"))
        profile["headerType"] = _npv_string(header.get("type"))
    elif network == "httpupgrade":
        upgrade = stream.get("httpupgradeSettings") if isinstance(stream.get("httpupgradeSettings"), dict) else {}
        profile["path"] = _npv_string(upgrade.get("path"))
        profile["host"] = _npv_string(upgrade.get("host"))
    elif network == "xhttp":
        xhttp = stream.get("xhttpSettings") if isinstance(stream.get("xhttpSettings"), dict) else {}
        profile["path"] = _npv_string(xhttp.get("path"))
        profile["host"] = _npv_string(xhttp.get("host"))
        profile["mode"] = _npv_string(xhttp.get("mode"))
        extra = xhttp.get("extra")
        profile["xhttpExtra"] = json.dumps(extra, ensure_ascii=False, separators=(",", ":")) if isinstance(extra, dict) else ""
    elif network in {"tcp", "raw"}:
        raw_settings = stream.get("rawSettings") if isinstance(stream.get("rawSettings"), dict) else stream.get("tcpSettings") if isinstance(stream.get("tcpSettings"), dict) else {}
        header = raw_settings.get("header") if isinstance(raw_settings.get("header"), dict) else {}
        profile["headerType"] = _npv_string(header.get("type"))
        request = header.get("request") if isinstance(header.get("request"), dict) else {}
        paths = request.get("path") if isinstance(request.get("path"), list) else []
        if len(paths) > 1:
            raise ValueError("multiple TCP header paths cannot be represented in a share URI")
        profile["path"] = _npv_string(paths[0]) if paths else ""
        profile["host"] = _npv_header_host(request.get("headers"))
    elif network in {"http", "h2"}:
        http = stream.get("httpSettings") if isinstance(stream.get("httpSettings"), dict) else {}
        hosts = http.get("host") if isinstance(http.get("host"), list) else []
        if len(hosts) > 1:
            raise ValueError("multiple HTTP hosts cannot be represented in a share URI")
        profile["host"] = _npv_string(hosts[0]) if hosts else ""
        profile["path"] = _npv_string(http.get("path"))
        profile["headerType"] = "none"

    return _npv_flat_profile(profile, {"name": name})

def extract_raw_json_configs(text: str) -> tuple[list[str], dict[str, int]]:
    """Find NPV JSON blocks in decoded text and convert supported profiles."""
    stats = {
        "json_blocks_found": 0,
        "json_profiles_found": 0,
        "json_configs_converted": 0,
        "json_configs_unsupported": 0,
    }
    if not text:
        return [], stats

    text = text.lstrip("\ufeff")
    decoder = json.JSONDecoder()
    roots = []
    position = 0

    # A decoded .txt can contain a JSON array/object surrounded by log text,
    # or several independent JSON blocks. raw_decode lets us find each block
    # without requiring the entire file to be valid JSON.
    while position < len(text):
        candidates = [index for index in (text.find("{", position), text.find("[", position)) if index >= 0]
        if not candidates:
            break
        start = min(candidates)
        try:
            value, end = decoder.raw_decode(text, start)
        except (json.JSONDecodeError, RecursionError):
            position = start + 1
            continue
        roots.append(value)
        stats["json_blocks_found"] += 1
        position = end

    converted = []
    for root in roots:
        stack = [root]
        visited = 0
        while stack:
            value = stack.pop()
            visited += 1
            if visited > 50000:
                break

            if isinstance(value, list):
                stack.extend(reversed(value))
                continue
            if not isinstance(value, dict):
                continue

            # Ignore NPV lock-policy metadata; it is not a connection profile.
            has_lock_metadata = (
                "isLocked" in value or "blockRootedAndJailbroken" in value
            ) and not any(
                key in value
                for key in ("v2rayProfile", "outbounds", "configType", "sshConfig", "v2rayJson")
            )
            if has_lock_metadata:
                continue

            outbounds = value.get("outbounds")
            if isinstance(outbounds, list):
                for index, outbound in enumerate(outbounds):
                    if not isinstance(outbound, dict):
                        continue
                    try:
                        uri = _npv_outbound_to_uri(outbound, value, index)
                    except Exception as exc:
                        if _npv_string(outbound.get("protocol")).lower() not in {"freedom", "blackhole", "dns", "loopback", ""}:
                            stats["json_profiles_found"] += 1
                            stats["json_configs_unsupported"] += 1
                            print(f"Pantegnos: raw JSON outbound skipped: {type(exc).__name__}: {exc}")
                    else:
                        if uri:
                            stats["json_profiles_found"] += 1
                            converted.append(uri)
                            stats["json_configs_converted"] += 1
                continue

            profile = value.get("v2rayProfile")
            if isinstance(profile, dict):
                stats["json_profiles_found"] += 1
                try:
                    uri = _npv_flat_profile(profile, value)
                except Exception as exc:
                    stats["json_configs_unsupported"] += 1
                    print(f"Pantegnos: raw JSON profile skipped: {type(exc).__name__}: {exc}")
                else:
                    converted.append(uri)
                    stats["json_configs_converted"] += 1

                # Continue into other nested objects, but do not process the
                # same v2rayProfile/name/address fields a second time.
                children = [
                    child for key, child in value.items()
                    if key not in {"v2rayProfile", "name", "address"}
                    and isinstance(child, (dict, list))
                ]
                stack.extend(reversed(children))
                continue

            if "configType" in value and ("server" in value or "password" in value):
                stats["json_profiles_found"] += 1
                try:
                    uri = _npv_flat_profile(value, value)
                except Exception as exc:
                    stats["json_configs_unsupported"] += 1
                    print(f"Pantegnos: raw JSON profile skipped: {type(exc).__name__}: {exc}")
                else:
                    converted.append(uri)
                    stats["json_configs_converted"] += 1
                continue

            # Some NPV exports embed a JSON document in v2rayJson.
            embedded = value.get("v2rayJson")
            if isinstance(embedded, dict):
                stack.append(embedded)
                continue
            elif isinstance(embedded, str) and embedded.lstrip().startswith(("{", "[")):
                try:
                    stack.append(json.loads(embedded))
                except (json.JSONDecodeError, RecursionError):
                    pass
                continue

            children = [child for child in value.values() if isinstance(child, (dict, list))]
            stack.extend(reversed(children))

    return converted, stats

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
            payload = (parts.netloc + parts.path) if parts.netloc else parts.path.lstrip("/")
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
    json_conversion_stats = {
        "json_blocks_found": 0,
        "json_profiles_found": 0,
        "json_configs_converted": 0,
        "json_configs_unsupported": 0,
    }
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
                    # First collect ordinary share links, then parse any raw
                    # NPV JSON profiles and convert them to standard URIs.
                    extracted_configs.extend(extract_configs(decoded_text))
                    json_configs, current_json_stats = extract_raw_json_configs(decoded_text)
                    extracted_configs.extend(json_configs)
                    for key, value in current_json_stats.items():
                        json_conversion_stats[key] += value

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
            "raw_json": json_conversion_stats,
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
