#!/usr/bin/env python3
"""A stand-in for the ``codex`` CLI, for tests and e2e only (#0272/#0274).

It prints the CLI's device-auth output with a made-up code and is steered by
files in ``$CODEX_HOME``:

* ``fake-mode`` selects the prompt and whether to wait for approval.
* ``fake-approve`` — stands in for someone entering the code.

Every invocation appends its argv and environment *names* to
``fake-invocations.jsonl``. The tokens it writes are made-up JWT-shaped strings.
"""

import base64
import json
import os
import sys
import time
from pathlib import Path

DEVICE_URL = "https://auth.openai.com/codex/device"
FAKE_CODE = "FAKE-C0DE1"
FAKE_EMAIL = "someone@example.com"
FAKE_ACCOUNT = "acct-fake-1234abcd"

home = Path(os.environ["CODEX_HOME"])
with (home / "fake-invocations.jsonl").open("a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "env": sorted(os.environ)}) + "\n")
mode_file = home / "fake-mode"
mode = mode_file.read_text().strip() if mode_file.exists() else "approve"
version = "0.177.1" if mode == "newer-version" else "0.174.0"
args = sys.argv[1:]


def jwt(claims: dict[str, object]) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return "e30." + body + ".sig"


if args == ["--version"]:
    print(f"codex-cli {version}")
    sys.exit(0)
if args == ["login", "status"]:
    signed_in = (home / "auth.json").exists()
    print("Logged in using ChatGPT" if signed_in else "Not logged in", file=sys.stderr)
    sys.exit(0 if signed_in else 1)
if args == ["logout"]:
    (home / "auth.json").unlink(missing_ok=True)
    print("Successfully logged out", file=sys.stderr)
    sys.exit(0)
if args == ["debug", "models"]:
    sys.exit(0)
if args != ["login", "--device-auth"]:
    sys.exit(2)

if mode == "garbage":
    print("Something changed upstream and there is no code here.", flush=True)
    time.sleep(60)
    sys.exit(1)
if mode == "oversized":
    print("x" * 256_000, flush=True)
url = "https://auth.example.test/codex/device" if mode == "wrong-url" else DEVICE_URL
print(f"Welcome to Codex [v\x1b[90m{version}\x1b[0m]")
print("Follow these steps to sign in with ChatGPT using device code authorization:")
print("1. Open this link in your browser and sign in to your account")
print(f"   \x1b[94m{url}\x1b[0m")
print("2. Enter this one-time code \x1b[90m(expires in 15 minutes)\x1b[0m")
print(f"   \x1b[94m{FAKE_CODE}\x1b[0m", flush=True)
while not (home / "fake-approve").exists():
    time.sleep(60 if mode == "hang" else 0.02)
(home / "fake-approve").unlink(missing_ok=True)
if mode == "deny":
    sys.exit(1)
plan = {"https://api.openai.com/auth": {"chatgpt_plan_type": "plus"}}
auth = {
    "auth_mode": "chatgpt",
    "tokens": {
        "access_token": jwt({"exp": 4102444800, **plan}),
        "id_token": jwt({"email": FAKE_EMAIL, **plan}),
        "refresh_token": "fake-refresh",
        "account_id": FAKE_ACCOUNT,
    },
}
(home / "auth.json").write_text(json.dumps(auth))
print("Successfully logged in")
