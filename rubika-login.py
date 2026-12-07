#!/usr/bin/env python3
"""Create a local Rubika session for the subscription uploader.

This is based on the login/session helper in alighafoori/yt-to-rubika.
The resulting session file is a credential: keep it private.
"""

import os
from pathlib import Path

from dotenv import load_dotenv
from rubpy import Client as RubikaClient

load_dotenv()

# Keep the same session base name expected by send_to_rubika.py.
SESSION = os.getenv("RUBIKA_SESSION", "rubika_session").strip() or "rubika_session"


def ensure_session() -> None:
    """Reuse an existing session, or interactively create a new one."""
    session_base = Path(SESSION)
    possible_session_files = (
        session_base,
        Path(f"{SESSION}.rp"),
        Path(f"{SESSION}.session"),
        Path(f"{SESSION}.sqlite"),
    )

    if any(path.is_file() for path in possible_session_files):
        print(f"Rubika session already exists: {SESSION}")
        return

    client = RubikaClient(name=SESSION)
    try:
        # Rubpy handles the interactive phone-number and verification-code flow.
        client.start()
        print("Login successful.")
    finally:
        try:
            client.disconnect()
        except Exception:
            pass

    expected_rp_file = Path(f"{SESSION}.rp")
    if expected_rp_file.is_file():
        print(f"Session file created: {expected_rp_file.resolve()}")
    else:
        print(
            "Login flow ended, but the expected .rp session file was not found. "
            "Check the Rubpy output and the current folder."
        )


if __name__ == "__main__":
    ensure_session()
