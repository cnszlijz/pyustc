"""Register a software passkey, then log in with it.

Usage:
    uv run examples/passkey.py

Environment:
    USTC_CAS_USR / USTC_CAS_PWD -- used for the first (password) login
                                   which is required to register a passkey.

The passkey is saved to ./passkey.json. Subsequent runs reuse it.
"""

import asyncio
import os
from pathlib import Path

from pyustc import CASClient

PASSKEY_PATH = Path("passkey.json")


async def main() -> None:
    username = os.environ.get("USTC_CAS_USR") or await asyncio.to_thread(input, "学号: ")

    if not PASSKEY_PATH.exists():  # noqa: ASYNC240  (trivial stat before any IO)
        print("No passkey found; registering a new one (password login required).")
        async with CASClient.login_by_pwd(username) as client:
            passkey = await CASClient.register_passkey(
                client, username, nickname="pyustc-demo"
            )
            await asyncio.to_thread(passkey.save, PASSKEY_PATH)
            print(f"Passkey saved to {PASSKEY_PATH}")

    print("Logging in with passkey ...")
    async with CASClient.login_by_passkey(PASSKEY_PATH) as client:
        user = await client.get_info()
        print(f"Logged in as {user.name} ({user.id}), email={user.email}")


if __name__ == "__main__":
    asyncio.run(main())
