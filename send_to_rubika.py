#!/usr/bin/env python3
"""Upload the selected subscription files to the Rubika Saved Messages chat.

This is an optional post-commit workflow step. It deliberately does not modify
or delete any generated subscription files.

Rubika API usage follows the account-client pattern used by alighafoori/yt-to-rubika:
Client(name=...), send_document("me", ...), and send_message("me", ...).
"""

from __future__ import annotations

import base64
import binascii
import gzip
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


# Only these files are ever uploaded. Paths are relative to the repository root.
TARGET_CHAT = "me"  # Rubpy resolves "me" to the account's Saved Messages.
FILES_TO_UPLOAD = (
    Path("sub/sub-full-echless-base64.txt"),
    Path("sub/ir-echless-base64.txt"),
    Path("sub/decoded-base64.txt"),
)
SESSION_SECRET_ENV = "RUBIKA_SESSION_BASE64"
SESSION_BASE_NAME = "rubika_session"
TEHRAN_TIMEZONE = "Asia/Tehran"


def log_warning(message: str) -> None:
    print(f"::warning::{message}", flush=True)


def decode_session_secret(secret: str) -> bytes:
    """Decode the Base64 session secret; also accept an optional gzip wrapper."""
    compact = "".join(secret.split())
    try:
        session_data = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("RUBIKA_SESSION_BASE64 is not valid Base64") from exc

    # Optional gzip support is useful if the session file needs compression to
    # fit within the GitHub Actions secret-size limit.
    if session_data.startswith(b"\x1f\x8b"):
        try:
            session_data = gzip.decompress(session_data)
        except OSError as exc:
            raise ValueError("The Base64 secret looks gzip-compressed but cannot be decompressed") from exc

    if not session_data:
        raise ValueError("The decoded Rubika session file is empty")

    return session_data


def get_tehran_timestamp() -> str:
    """Return a Jalali date and Tehran local time for the final Saved Message."""
    try:
        tehran_now = datetime.now(ZoneInfo(TEHRAN_TIMEZONE))
    except Exception:
        # Tehran currently uses UTC+03:30. Keep a safe fallback if zoneinfo data
        # is unavailable on the runner.
        tehran_now = datetime.now(timezone(timedelta(hours=3, minutes=30)))

    try:
        import jdatetime

        jalali_now = jdatetime.datetime.fromgregorian(datetime=tehran_now)
        date_text = jalali_now.strftime("%Y/%m/%d")
    except Exception:
        # The project already installs jdatetime, but a Gregorian fallback
        # prevents timestamp formatting from blocking otherwise successful uploads.
        date_text = tehran_now.strftime("%Y-%m-%d")

    time_text = tehran_now.strftime("%H:%M:%S")
    return (
        "✅ ارسال هر سه فایل اشتراک به Saved Messages روبیکا با موفقیت انجام شد.\n"
        f"📅 تاریخ: {date_text}\n"
        f"🕒 ساعت: {time_text} (به وقت تهران)"
    )


def upload_files() -> int:
    secret = os.environ.get(SESSION_SECRET_ENV, "").strip()
    if not secret:
        print(
            f"Rubika upload skipped: GitHub Actions secret {SESSION_SECRET_ENV} is not configured."
        )
        return 0

    missing_files = [str(path) for path in FILES_TO_UPLOAD if not path.is_file()]
    if missing_files:
        log_warning(
            "Rubika upload skipped because one or more required files are missing: "
            + ", ".join(missing_files)
        )
        return 1

    try:
        session_data = decode_session_secret(secret)
    except Exception as exc:
        log_warning(f"Could not decode the Rubika session secret: {type(exc).__name__}: {exc}")
        return 1

    failures: list[str] = []
    uploaded_count = 0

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
            # Rubpy's synchronous context manager starts the client and closes
            # the connection automatically, matching its documented sync API.
            with RubikaClient(name=str(session_base)) as client:
                for file_path in FILES_TO_UPLOAD:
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
                        print(f"Rubika: upload request completed for {file_path.name}", flush=True)
                    except Exception as exc:
                        failures.append(f"{file_path.name}: {type(exc).__name__}: {exc}")
                        log_warning(f"Rubika failed to upload {file_path.name}: {type(exc).__name__}: {exc}")

                # The date/time message is sent only after all three documents
                # have been submitted successfully.
                if not failures and uploaded_count == len(FILES_TO_UPLOAD):
                    try:
                        timestamp_message = get_tehran_timestamp()
                        client.send_message(TARGET_CHAT, timestamp_message)
                        print("Rubika: sent the Tehran date/time message.", flush=True)
                    except Exception as exc:
                        failures.append(f"timestamp message: {type(exc).__name__}: {exc}")
                        log_warning(
                            f"Rubika uploaded the files but failed to send the timestamp: "
                            f"{type(exc).__name__}: {exc}"
                        )

    except Exception as exc:
        failures.append(f"session/client: {type(exc).__name__}: {exc}")
        log_warning(f"Rubika session or connection failed: {type(exc).__name__}: {exc}")

    if failures:
        print(
            f"Rubika upload finished with errors. Uploaded {uploaded_count}/"
            f"{len(FILES_TO_UPLOAD)} file(s). GitHub files are already committed.",
            flush=True,
        )
        for failure in failures:
            print(f"Rubika error: {failure}", flush=True)
        # The workflow marks this step continue-on-error, and it runs only
        # after the Git commit/push step. A Rubika problem cannot undo the commit.
        return 1

    print(
        f"Rubika: all {uploaded_count} files and the timestamp were sent successfully.",
        flush=True,
    )
    return 0


def main() -> int:
    try:
        return upload_files()
    except Exception as exc:
        # Last-resort protection: never let an unexpected upload-side exception
        # interfere with the workflow's already-completed GitHub commit.
        log_warning(f"Unexpected Rubika uploader error: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
