#!/usr/bin/env python3
"""Upload selected subscription files to the Rubika Saved Messages chat.

This is an optional post-commit workflow step. It deliberately does not modify
or delete any generated subscription files.

Rubika API usage follows the account-client pattern used by Rubpy:
Client(name=...), send_document("me", ...), and send_message("me", ...).
"""

from __future__ import annotations

import base64
import binascii
import gzip
import json
import os
import tempfile
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


# These two files are mandatory. If either is missing, no files are uploaded.
REQUIRED_FILES_TO_UPLOAD = (
    Path("sub/sub-full-echless-base64.txt"),
    Path("sub/ir-echless-base64.txt"),
)

# This file is uploaded only when it exists.
OPTIONAL_FILE_TO_UPLOAD = Path("sub/decoded-base64.txt")

TARGET_CHAT = "me"  # Rubpy resolves "me" to the account's Saved Messages.
SESSION_SECRET_ENV = "RUBIKA_SESSION_BASE64"
SESSION_BASE_NAME = "rubika_session"
TEHRAN_TIMEZONE = "Asia/Tehran"
UPLOAD_INTERVAL_SECONDS = 2 * 60 * 60  # At least two hours between upload batches.

# Check for all known subscription filenames, even when the optional file is
# absent in the current run. A recent partial upload must also block retries.
TARGET_FILE_NAMES = tuple(
    path.name
    for path in (*REQUIRED_FILES_TO_UPLOAD, OPTIONAL_FILE_TO_UPLOAD)
)


def log_warning(message: str) -> None:
    print(f"::warning::{message}", flush=True)


def decode_session_secret(secret: str) -> bytes:
    """Decode the Base64 session secret; also accept an optional gzip wrapper."""
    compact = "".join(secret.split())
    try:
        session_data = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("RUBIKA_SESSION_BASE64 is not valid Base64") from exc

    if session_data.startswith(b"\x1f\x8b"):
        try:
            session_data = gzip.decompress(session_data)
        except OSError as exc:
            raise ValueError(
                "The Base64 secret looks gzip-compressed but cannot be decompressed"
            ) from exc

    if not session_data:
        raise ValueError("The decoded Rubika session file is empty")

    return session_data


def select_files_to_upload() -> list[Path] | None:
    """Return the selected files, or None when a mandatory file is missing."""
    missing_required = [
        str(path) for path in REQUIRED_FILES_TO_UPLOAD if not path.is_file()
    ]
    if missing_required:
        log_warning(
            "Rubika upload skipped because a required file is missing: "
            + ", ".join(missing_required)
        )
        return None

    selected = list(REQUIRED_FILES_TO_UPLOAD)
    if OPTIONAL_FILE_TO_UPLOAD.is_file():
        selected.append(OPTIONAL_FILE_TO_UPLOAD)
        print(
            "Rubika: optional decoded-base64.txt found; uploading all 3 files.",
            flush=True,
        )
    else:
        print(
            "Rubika: optional decoded-base64.txt not found; uploading only the 2 required files.",
            flush=True,
        )

    return selected


def _to_plain_data(value, seen=None):
    """Convert Rubpy Update/model objects into ordinary Python containers.

    Rubpy's Update exposes ``to_dict`` as a property and stores the original API
    payload in ``original_update``. Read those directly instead of traversing
    the entire Client object through ``vars()``.
    """
    if seen is None:
        seen = set()

    if value is None or isinstance(value, (str, int, float, bool)):
        return value

    value_id = id(value)
    if value_id in seen:
        return None
    seen.add(value_id)

    if isinstance(value, Mapping):
        return {
            str(key): _to_plain_data(item, seen)
            for key, item in value.items()
        }

    if isinstance(value, (list, tuple, set)):
        return [_to_plain_data(item, seen) for item in value]

    # Rubpy's Update stores its exact API payload here.
    try:
        original_update = getattr(value, "original_update", None)
    except Exception:
        original_update = None
    if isinstance(original_update, Mapping):
        return _to_plain_data(original_update, seen)

    # In Rubpy Update this is a property returning a dict, not a method.
    try:
        plain_dict = getattr(value, "to_dict", None)
    except Exception:
        plain_dict = None
    if isinstance(plain_dict, Mapping):
        return _to_plain_data(plain_dict, seen)

    # Support other model implementations which expose conversion methods.
    for method_name in ("model_dump", "to_dict", "dict"):
        try:
            method = getattr(value, method_name, None)
        except Exception:
            method = None
        if callable(method):
            try:
                converted = method()
            except Exception:
                continue
            if converted is not value:
                return _to_plain_data(converted, seen)

    try:
        attributes = vars(value)
    except (TypeError, AttributeError):
        attributes = None

    if isinstance(attributes, Mapping):
        # Ignore the Rubpy client reference; it is unrelated to the API payload
        # and can contain a large/cyclic object graph.
        attributes = {
            key: item for key, item in attributes.items() if key != "client"
        }
        if attributes:
            return _to_plain_data(attributes, seen)

    return str(value)


def _parse_message_timestamp(value):
    """Parse common Rubika timestamp representations into Unix seconds."""
    if isinstance(value, bool) or value is None:
        return None

    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.timestamp()
            except ValueError:
                return None
        return None

    # Accept milliseconds as well as the usual Unix-seconds value.
    if timestamp > 10_000_000_000:
        timestamp /= 1000.0
    return timestamp


def _is_success_timestamp_text(value: str) -> bool:
    """Recognize both old and new timestamp-message wording."""
    normalized = value.casefold()
    return (
        "✅ ارسال" in normalized
        and "saved messages" in normalized
        and "با موفقیت انجام شد" in normalized
    )


def _find_recent_upload_indicators(response, cutoff_epoch: float) -> list[str]:
    """Find subscription files in the API updates received for the last 2 hours.

    ``get_messages_updates`` accepts a Unix timestamp as ``state``. If an
    individual update does not include its own timestamp, it is still treated
    as recent because the API request itself was restricted to the cutoff.
    """
    data = _to_plain_data(response)
    found: set[str] = set()
    target_names = {name.casefold(): name for name in TARGET_FILE_NAMES}
    time_keys = {
        "time",
        "timestamp",
        "created_at",
        "created_time",
        "message_time",
        "update_time",
    }

    def walk(node, inherited_time=None):
        if isinstance(node, Mapping):
            current_time = inherited_time
            for key, value in node.items():
                if str(key).casefold() in time_keys:
                    parsed = _parse_message_timestamp(value)
                    if parsed is not None:
                        current_time = parsed
                        break

            is_recent = current_time is None or current_time >= cutoff_epoch
            if is_recent:
                for value in node.values():
                    if isinstance(value, str):
                        if _is_success_timestamp_text(value):
                            found.add("success timestamp message")
                        lowered = value.casefold()
                        for lowered_name, original_name in target_names.items():
                            if lowered_name in lowered:
                                found.add(original_name)

            for value in node.values():
                walk(value, current_time)

        elif isinstance(node, (list, tuple, set)):
            for item in node:
                walk(item, inherited_time)

        elif isinstance(node, str):
            # Some Rubika responses may contain JSON-encoded nested values.
            # Decode only JSON-looking strings; ordinary captions remain text.
            stripped = node.strip()
            if stripped.startswith(("{", "[")):
                try:
                    decoded = json.loads(stripped)
                except (json.JSONDecodeError, TypeError):
                    decoded = None
                if isinstance(decoded, (dict, list)):
                    walk(decoded, inherited_time)
                    return

            if inherited_time is None or inherited_time >= cutoff_epoch:
                if _is_success_timestamp_text(node):
                    found.add("success timestamp message")
                lowered = node.casefold()
                for lowered_name, original_name in target_names.items():
                    if lowered_name in lowered:
                        found.add(original_name)

    walk(data)
    return sorted(found)


def _extract_recent_message_ids(response, cutoff_epoch: float) -> list[str]:
    """Extract message IDs from recent ``updated_messages`` API entries."""
    data = _to_plain_data(response)
    message_ids: set[str] = set()
    time_keys = {
        "time",
        "timestamp",
        "created_at",
        "created_time",
        "message_time",
        "update_time",
    }

    def walk(node, inherited_time=None, inside_updated_messages=False):
        if isinstance(node, Mapping):
            current_time = inherited_time
            for key, value in node.items():
                if str(key).casefold() in time_keys:
                    parsed = _parse_message_timestamp(value)
                    if parsed is not None:
                        current_time = parsed
                        break

            for key, value in node.items():
                if str(key).casefold() == "updated_messages":
                    walk(value, current_time, True)
                elif inside_updated_messages and str(key).casefold() == "message_id":
                    if current_time is None or current_time >= cutoff_epoch:
                        if value is not None and str(value).strip():
                            message_ids.add(str(value).strip())
                else:
                    walk(value, current_time, inside_updated_messages)

        elif isinstance(node, (list, tuple, set)):
            for item in node:
                walk(item, inherited_time, inside_updated_messages)

    walk(data)
    return sorted(message_ids)


def check_recent_saved_message_upload(client) -> bool:
    """Return True when a subscription upload appears in Saved Messages within 2h."""
    now_epoch = datetime.now(timezone.utc).timestamp()
    cutoff_epoch = now_epoch - UPLOAD_INTERVAL_SECONDS

    # Rubpy resolves "me" for sending. For get_messages_updates, pass the
    # authenticated account's actual GUID, which represents Saved Messages.
    saved_messages_guid = getattr(client, "guid", None)
    if not isinstance(saved_messages_guid, str) or not saved_messages_guid.strip():
        raise RuntimeError(
            "Rubpy did not provide the authenticated account GUID; "
            "cannot check Saved Messages safely"
        )

    print(
        "Rubika: checking Saved Messages for subscription uploads in the last "
        "two hours...",
        flush=True,
    )

    response = client.get_messages_updates(
        saved_messages_guid,
        state=int(cutoff_epoch),
    )

    recent_indicators = _find_recent_upload_indicators(response, cutoff_epoch)

    # getMessagesUpdates may identify changed messages by ID without including
    # their complete file_inline metadata. Resolve those IDs once so file names
    # can be checked against the full Saved Messages entries.
    if not recent_indicators:
        recent_message_ids = _extract_recent_message_ids(response, cutoff_epoch)
        if recent_message_ids:
            print(
                f"Rubika: resolving {len(recent_message_ids)} recent Saved Messages update(s)...",
                flush=True,
            )
            full_messages = client.get_messages_by_id(
                saved_messages_guid,
                recent_message_ids,
            )
            recent_indicators = _find_recent_upload_indicators(
                full_messages, cutoff_epoch
            )

    if recent_indicators:
        print(
            "Rubika: a recent subscription upload was found ("
            + ", ".join(recent_indicators)
            + "). Skipping this run; GitHub files remain committed.",
            flush=True,
        )
        return True

    print(
        "Rubika: no subscription upload found in the last two hours.",
        flush=True,
    )
    return False


def get_tehran_timestamp(file_count: int) -> str:
    """Return a Jalali date and Tehran local time for the final Saved Message."""
    try:
        tehran_now = datetime.now(ZoneInfo(TEHRAN_TIMEZONE))
    except Exception:
        # Tehran's current offset is UTC+03:30; retain a safe fallback.
        tehran_now = datetime.now(timezone(timedelta(hours=3, minutes=30)))

    try:
        import jdatetime

        jalali_now = jdatetime.datetime.fromgregorian(datetime=tehran_now)
        date_text = jalali_now.strftime("%Y/%m/%d")
    except Exception:
        date_text = tehran_now.strftime("%Y-%m-%d")

    time_text = tehran_now.strftime("%H:%M:%S")
    return (
        f"✅ ارسال {file_count} فایل به Saved Messages با موفقیت انجام شد.\n"
        f"📅 تاریخ: {date_text}\n"
        f"🕒 ساعت: {time_text}"
    )


def upload_files() -> int:
    files_to_upload = select_files_to_upload()
    if files_to_upload is None:
        # Missing required output is an intentional skip, not a workflow error.
        return 0

    secret = os.environ.get(SESSION_SECRET_ENV, "").strip()
    if not secret:
        print(
            f"Rubika upload skipped: GitHub Actions secret {SESSION_SECRET_ENV} is not configured.",
            flush=True,
        )
        return 0

    try:
        session_data = decode_session_secret(secret)
    except Exception as exc:
        log_warning(
            f"Could not decode the Rubika session secret: {type(exc).__name__}: {exc}"
        )
        return 1

    failures: list[str] = []
    uploaded_count = 0
    total_files = len(files_to_upload)

    try:
        # Keep the Rubika session outside the checked-out repository and remove
        # it automatically when this process finishes.
        with tempfile.TemporaryDirectory(prefix="rubika-session-") as temp_dir:
            session_base = Path(temp_dir) / SESSION_BASE_NAME
            session_file = Path(f"{session_base}.rp")
            session_file.write_bytes(session_data)
            try:
                session_file.chmod(0o600)
            except OSError:
                pass

            try:
                from rubpy import Client as RubikaClient
            except Exception as exc:
                log_warning(f"Could not import rubpy: {type(exc).__name__}: {exc}")
                return 1

            print("Rubika: opening account session...", flush=True)
            with RubikaClient(name=str(session_base)) as client:
                try:
                    if check_recent_saved_message_upload(client):
                        return 0
                except Exception as exc:
                    log_warning(
                        "Could not verify the last Rubika upload time. To avoid "
                        "duplicate sends, this run will skip Rubika upload: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    return 1

                for file_path in files_to_upload:
                    try:
                        file_size = file_path.stat().st_size
                        print(
                            f"Rubika: uploading {file_path.name} ({file_size} bytes)...",
                            flush=True,
                        )
                        client.send_document(
                            TARGET_CHAT,
                            str(file_path),
                            caption=file_path.name,
                        )
                        uploaded_count += 1
                        print(
                            f"Rubika: upload request completed for {file_path.name}",
                            flush=True,
                        )
                    except Exception as exc:
                        failures.append(
                            f"{file_path.name}: {type(exc).__name__}: {exc}"
                        )
                        log_warning(
                            f"Rubika failed to upload {file_path.name}: "
                            f"{type(exc).__name__}: {exc}"
                        )

                # Send the timestamp only when every selected document succeeded.
                if not failures and uploaded_count == total_files:
                    try:
                        timestamp_message = get_tehran_timestamp(uploaded_count)
                        client.send_message(TARGET_CHAT, timestamp_message)
                        print("Rubika: sent the Tehran date/time message.", flush=True)
                    except Exception as exc:
                        failures.append(
                            f"timestamp message: {type(exc).__name__}: {exc}"
                        )
                        log_warning(
                            "Rubika uploaded the files but failed to send the timestamp: "
                            f"{type(exc).__name__}: {exc}"
                        )

    except Exception as exc:
        failures.append(f"session/client: {type(exc).__name__}: {exc}")
        log_warning(
            f"Rubika session or connection failed: {type(exc).__name__}: {exc}"
        )

    if failures:
        print(
            f"Rubika upload finished with errors. Uploaded {uploaded_count}/"
            f"{total_files} selected file(s). GitHub files are already committed.",
            flush=True,
        )
        for failure in failures:
            print(f"Rubika error: {failure}", flush=True)
        # This step is continue-on-error and runs only after the Git commit/push.
        return 1

    print(
        f"Rubika: all {uploaded_count} selected files and the timestamp were sent successfully.",
        flush=True,
    )
    return 0


def main() -> int:
    try:
        return upload_files()
    except Exception as exc:
        # An unexpected upload-side exception cannot undo the GitHub commit.
        log_warning(f"Unexpected Rubika uploader error: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
