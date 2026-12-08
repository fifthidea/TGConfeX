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
import time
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
UPLOAD_REQUEST_TIMEOUT_SECONDS = 60
UPLOAD_MAX_RETRIES = 5
POST_UPLOAD_WAIT_SECONDS = 8
BETWEEN_FILES_WAIT_SECONDS = 5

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

    Some Rubpy response fields are exposed as properties or slots rather than
    entries in ``vars()``. In particular, message/file metadata can be hidden
    behind nested model objects. Read the raw payload first, then inspect a
    small allow-list of relevant properties as a fallback.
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

    # Rubpy Update may keep the original API response separately.
    for attribute_name in ("original_update", "to_dict"):
        try:
            converted = getattr(value, attribute_name, None)
        except Exception:
            converted = None
        if callable(converted):
            try:
                converted = converted()
            except Exception:
                converted = None
        if converted is not None and converted is not value:
            if isinstance(converted, (Mapping, list, tuple, set)):
                return _to_plain_data(converted, seen)

    # Support Pydantic and other model conversion methods.
    for method_name in ("model_dump", "dict"):
        try:
            method = getattr(value, method_name, None)
        except Exception:
            method = None
        if callable(method):
            try:
                converted = method()
            except Exception:
                continue
            if converted is not value and isinstance(
                converted, (Mapping, list, tuple, set)
            ):
                return _to_plain_data(converted, seen)

    try:
        attributes = vars(value)
    except (TypeError, AttributeError):
        attributes = None

    if isinstance(attributes, Mapping):
        attributes = {
            key: item for key, item in attributes.items() if key != "client"
        }
        if attributes:
            return _to_plain_data(attributes, seen)

    # Rubpy may expose message contents through properties / __slots__.
    property_names = (
        "data", "updates", "updated_messages", "updated_message",
        "new_message", "message", "messages", "text", "caption",
        "message_text", "file_inline", "file", "document", "media",
        "attachment", "file_name", "filename", "name", "file_id",
        "message_id", "time", "timestamp", "created_at", "created_time",
        "status", "status_det",
    )
    extracted = {}
    for name in property_names:
        try:
            item = getattr(value, name)
        except Exception:
            continue
        if not callable(item) and item is not None and item is not value:
            extracted[name] = _to_plain_data(item, seen)

    if extracted:
        return extracted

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


def _find_recent_upload_indicators(response, cutoff_epoch: float | None = None) -> list[str]:
    """Find target filenames in messages already filtered by Rubika's API.

    The caller requests updates using ``state=cutoff_epoch``. Do not apply a
    second timestamp filter to nested file metadata: a file object's own
    ``time`` field is not necessarily the message creation time and can hide
    the caption/name of a genuinely recent message.
    """
    data = _to_plain_data(response)
    found: set[str] = set()
    target_names = {name.casefold(): name for name in TARGET_FILE_NAMES}

    def inspect_text(value: str) -> None:
        if _is_success_timestamp_text(value):
            found.add("success timestamp message")
        lowered = value.casefold()
        for lowered_name, original_name in target_names.items():
            if lowered_name in lowered:
                found.add(original_name)

    def walk(node):
        if isinstance(node, Mapping):
            for value in node.values():
                walk(value)
        elif isinstance(node, (list, tuple, set)):
            for item in node:
                walk(item)
        elif isinstance(node, str):
            inspect_text(node)
            # Some wrappers serialize nested response objects as JSON strings.
            stripped = node.strip()
            if stripped.startswith(("{", "[")):
                try:
                    decoded = json.loads(stripped)
                except (json.JSONDecodeError, TypeError):
                    return
                if isinstance(decoded, (dict, list)):
                    walk(decoded)

    walk(data)
    return sorted(found)


def _extract_recent_message_ids(response, cutoff_epoch: float | None = None) -> list[str]:
    """Extract IDs from ``updated_messages`` returned after the API cutoff.

    Since ``state`` already limits the server response to the requested time
    window, do not filter IDs using nested generic ``time`` fields.
    """
    data = _to_plain_data(response)
    message_ids: set[str] = set()

    def normalized_key(key) -> str:
        return str(key).casefold().replace("_", "")

    def walk(node, inside_updated_messages=False):
        if isinstance(node, Mapping):
            for key, value in node.items():
                key_name = normalized_key(key)
                if key_name == "updatedmessages":
                    walk(value, True)
                elif inside_updated_messages and key_name == "messageid":
                    if value is not None and str(value).strip():
                        message_ids.add(str(value).strip())
                else:
                    walk(value, inside_updated_messages)
        elif isinstance(node, (list, tuple, set)):
            for item in node:
                walk(item, inside_updated_messages)

    walk(data)
    return sorted(message_ids)


def _has_nonempty_updated_messages(data) -> bool:
    """Detect recent update entries even if their IDs use an unknown shape."""
    if isinstance(data, Mapping):
        for key, value in data.items():
            if str(key).casefold().replace("_", "") == "updatedmessages":
                if value not in (None, "", [], {}):
                    return True
            if _has_nonempty_updated_messages(value):
                return True
    elif isinstance(data, (list, tuple, set)):
        return any(_has_nonempty_updated_messages(item) for item in data)
    return False


def _contains_message_record(data) -> bool:
    """Return True when a response contains at least one message ID field."""
    if isinstance(data, Mapping):
        for key, value in data.items():
            if str(key).casefold().replace("_", "") == "messageid":
                return True
            if _contains_message_record(value):
                return True
    elif isinstance(data, (list, tuple, set)):
        return any(_contains_message_record(item) for item in data)
    return False


def _contains_file_attachment(data) -> bool:
    """Detect attachment metadata even when Rubika omits its original filename."""
    attachment_keys = {
        "fileinline", "file", "document", "media", "attachment",
        "fileid", "fileidrec", "accesshashrec",
    }
    if isinstance(data, Mapping):
        for key, value in data.items():
            key_name = str(key).casefold().replace("_", "")
            if key_name in attachment_keys and value not in (None, "", [], {}):
                return True
            if _contains_file_attachment(value):
                return True
    elif isinstance(data, (list, tuple, set)):
        return any(_contains_file_attachment(item) for item in data)
    return False


def check_recent_saved_message_upload(client) -> bool:
    """Return True when a recent upload exists or verification is ambiguous."""
    now_epoch = datetime.now(timezone.utc).timestamp()
    cutoff_epoch = now_epoch - UPLOAD_INTERVAL_SECONDS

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

    # Rubpy documents state as a Unix timestamp. Trust this server-side filter;
    # generic timestamps inside nested file metadata are not message timestamps.
    updates_response = client.get_messages_updates(
        saved_messages_guid,
        state=int(cutoff_epoch),
    )

    recent_indicators = _find_recent_upload_indicators(updates_response)
    if recent_indicators:
        print(
            "Rubika: a recent subscription upload was found ("
            + ", ".join(recent_indicators)
            + "). Skipping this run; GitHub files remain committed.",
            flush=True,
        )
        return True

    recent_message_ids = _extract_recent_message_ids(updates_response)
    if not recent_message_ids:
        if _has_nonempty_updated_messages(_to_plain_data(updates_response)):
            raise RuntimeError(
                "Rubika returned recent update entries, but their message IDs "
                "could not be extracted; refusing to upload blindly"
            )
        print(
            "Rubika: no target filenames or recent message IDs were returned.",
            flush=True,
        )
        return False

    print(
        f"Rubika: resolving {len(recent_message_ids)} recent Saved Messages update(s)...",
        flush=True,
    )
    full_messages = client.get_messages_by_id(
        saved_messages_guid,
        recent_message_ids,
    )
    full_data = _to_plain_data(full_messages)
    recent_indicators = _find_recent_upload_indicators(full_data)

    if recent_indicators:
        print(
            "Rubika: a recent subscription upload was found ("
            + ", ".join(recent_indicators)
            + "). Skipping this run; GitHub files remain committed.",
            flush=True,
        )
        return True

    # Fail closed if IDs were returned but the detail lookup did not produce
    # recognizable message records. Uploading in this state risks duplicates.
    if not _contains_message_record(full_data):
        raise RuntimeError(
            "Rubpy returned recent message IDs, but get_messages_by_id did not "
            "expose recognizable message records; refusing to upload blindly"
        )

    # If Rubika exposes a recent attachment but suppresses its filename/caption,
    # conservatively skip this run instead of risking a duplicate upload.
    if _contains_file_attachment(full_data):
        print(
            "::warning::Rubika: recent Saved Messages contain attachment metadata, "
            "but no target filename was exposed. Skipping upload to avoid duplicates.",
            flush=True,
        )
        return True

    print(
        "Rubika: recent messages were checked; no target subscription file or "
        "unidentified attachment was found in the last two hours.",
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



def validate_send_response(response, file_name: str) -> None:
    """Raise when Rubpy clearly reports a failed or empty send response."""
    if response is None:
        raise RuntimeError("Rubpy returned no response")

    data = _to_plain_data(response)
    if not isinstance(data, Mapping):
        # A non-empty Update/model object can still be a valid response, but a
        # plain string representation is not enough to confirm acceptance.
        if isinstance(data, str) and data.startswith("<"):
            raise RuntimeError("Rubpy returned an unreadable response object")
        return

    status = data.get("status")
    if isinstance(status, str):
        normalized_status = status.strip().upper()
        if normalized_status.startswith(("ERROR", "FAIL")):
            details = data.get("status_det") or data.get("error") or ""
            raise RuntimeError(
                f"Rubika API rejected {file_name}: {normalized_status} {details}".strip()
            )

    if data.get("ok") is False or data.get("success") is False:
        raise RuntimeError(f"Rubpy reported an unsuccessful upload for {file_name}")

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
            with RubikaClient(
                name=str(session_base),
                timeout=UPLOAD_REQUEST_TIMEOUT_SECONDS,
                max_retries=UPLOAD_MAX_RETRIES,
            ) as client:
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

                for file_index, file_path in enumerate(files_to_upload):
                    try:
                        file_size = file_path.stat().st_size
                        print(
                            f"Rubika: uploading {file_path.name} ({file_size} bytes)...",
                            flush=True,
                        )
                        send_result = client.send_document(
                            TARGET_CHAT,
                            str(file_path),
                            caption=file_path.name,
                        )
                        validate_send_response(send_result, file_path.name)
                        uploaded_count += 1
                        print(
                            f"Rubika: Rubpy confirmed the upload request for {file_path.name}.",
                            flush=True,
                        )
                        print(
                            f"Rubika: waiting {POST_UPLOAD_WAIT_SECONDS} seconds after this upload...",
                            flush=True,
                        )
                        time.sleep(POST_UPLOAD_WAIT_SECONDS)

                        if file_index < total_files - 1:
                            print(
                                f"Rubika: waiting {BETWEEN_FILES_WAIT_SECONDS} seconds before the next file...",
                                flush=True,
                            )
                            time.sleep(BETWEEN_FILES_WAIT_SECONDS)
                    except Exception as exc:
                        failures.append(
                            f"{file_path.name}: {type(exc).__name__}: {exc}"
                        )
                        log_warning(
                            f"Rubika failed to upload {file_path.name}: "
                            f"{type(exc).__name__}: {exc}"
                        )
                        # A timeout can be ambiguous: Rubika may have accepted
                        # the file even if the client did not receive the reply.
                        # Stop here to avoid sending the rest of the batch blindly.
                        break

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
