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
UPLOAD_INTERVAL_SECONDS = 3 * 60 * 60  # At least three hours between upload batches.
UPLOAD_STATE_FILE = Path("last_rubika_upload_time.json")
UPLOAD_REQUEST_TIMEOUT_SECONDS = 45
UPLOAD_MAX_RETRIES = 3
POST_UPLOAD_WAIT_SECONDS = 5
BETWEEN_FILES_WAIT_SECONDS = 3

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



def load_last_upload_time() -> datetime | None:
    """Read the last successful upload timestamp stored in the repository."""
    if not UPLOAD_STATE_FILE.exists():
        print(
            f"Rubika: {UPLOAD_STATE_FILE.name} does not exist yet; first upload is allowed.",
            flush=True,
        )
        return None

    try:
        state = json.loads(UPLOAD_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"Could not read {UPLOAD_STATE_FILE.name}: {type(exc).__name__}: {exc}"
        ) from exc

    if not isinstance(state, Mapping):
        raise RuntimeError(
            f"{UPLOAD_STATE_FILE.name} must contain a JSON object"
        )

    raw_timestamp = state.get("last_successful_upload_utc")
    if raw_timestamp in (None, ""):
        print(
            "Rubika: no previous successful upload timestamp is recorded; upload is allowed.",
            flush=True,
        )
        return None

    if not isinstance(raw_timestamp, str):
        raise RuntimeError(
            f"Invalid last_successful_upload_utc value in {UPLOAD_STATE_FILE.name}"
        )

    try:
        parsed = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
    except ValueError as exc:
        raise RuntimeError(
            f"Invalid ISO-8601 timestamp in {UPLOAD_STATE_FILE.name}: {raw_timestamp!r}"
        ) from exc

    if parsed.tzinfo is None:
        raise RuntimeError(
            f"Timestamp in {UPLOAD_STATE_FILE.name} has no timezone; refusing to guess its timezone"
        )

    return parsed.astimezone(timezone.utc)


def is_upload_interval_still_active() -> bool:
    """Return True when fewer than two hours have passed since the last batch."""
    last_upload = load_last_upload_time()
    if last_upload is None:
        return False

    now_utc = datetime.now(timezone.utc)
    elapsed = now_utc - last_upload
    interval = timedelta(seconds=UPLOAD_INTERVAL_SECONDS)

    if elapsed < interval:
        remaining = interval - elapsed
        next_allowed = last_upload + interval
        try:
            next_allowed_tehran = next_allowed.astimezone(ZoneInfo(TEHRAN_TIMEZONE))
            next_allowed_text = next_allowed_tehran.strftime("%Y-%m-%d %H:%M:%S %Z")
        except Exception:
            next_allowed_text = next_allowed.isoformat()

        print(
            "Rubika: last successful upload was "
            f"{max(0, int(elapsed.total_seconds()))} seconds ago. "
            f"Skipping this run; next upload is allowed at {next_allowed_text} "
            f"(in about {max(1, int(remaining.total_seconds() // 60))} minute(s)).",
            flush=True,
        )
        return True

    print(
        f"Rubika: {int(elapsed.total_seconds())} seconds have passed since the last successful upload; proceeding.",
        flush=True,
    )
    return False


def save_last_upload_time(uploaded_files: list[Path]) -> None:
    """Atomically store the time after every selected document was uploaded."""
    now_utc = datetime.now(timezone.utc).replace(microsecond=0)
    now_tehran = now_utc.astimezone(ZoneInfo(TEHRAN_TIMEZONE))

    state = {
        "last_successful_upload_utc": now_utc.isoformat().replace("+00:00", "Z"),
        "last_successful_upload_tehran": now_tehran.isoformat(),
        "uploaded_files": [path.name for path in uploaded_files],
    }

    temp_path = UPLOAD_STATE_FILE.with_name(UPLOAD_STATE_FILE.name + ".tmp")
    try:
        temp_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp_path, UPLOAD_STATE_FILE)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass

    print(
        f"Rubika: saved the successful upload time to {UPLOAD_STATE_FILE.name}.",
        flush=True,
    )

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

    # Throttling is now controlled by a small JSON file committed to GitHub.
    # There is no longer any need to query Rubika Saved Messages for timestamps.
    try:
        if is_upload_interval_still_active():
            return 0
    except Exception as exc:
        log_warning(
            "Could not verify the GitHub upload timestamp. To avoid duplicate sends, "
            f"this run will skip Rubika upload: {type(exc).__name__}: {exc}"
        )
        return 1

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

                # Record the GitHub timestamp only after every selected document
                # was confirmed. A failure in the informational Rubika text message
                # must not cause the same documents to be uploaded again next run.
                if not failures and uploaded_count == total_files:
                    try:
                        save_last_upload_time(files_to_upload)
                    except Exception as exc:
                        failures.append(
                            f"saving upload timestamp: {type(exc).__name__}: {exc}"
                        )
                        log_warning(
                            "All selected files were uploaded, but the GitHub timestamp "
                            f"could not be saved: {type(exc).__name__}: {exc}"
                        )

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
        # The workflow still commits any newly written upload-state JSON afterward.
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
