"""Interactive itch.io sign-in for Millennium on macOS."""

import asyncio

from unifideck.stores.shared import ardia

# The reply goes directly to the daemon over a private pipe, never via argv.
_DIALOG = """
activate
set answer to display dialog "Sign in at itch.io, then paste an API key from your API keys page. You can also switch to the built-in browser." with title "Unifideck — itch.io" default answer "" with hidden answer buttons {"Cancel", "Use built-in browser", "Sign in"} default button "Sign in" cancel button "Cancel" giving up after 300
if gave up of answer then return "cancel"
if button returned of answer is "Use built-in browser" then return "browser"
return "key:" & text returned of answer
"""


async def request_key(cli: str) -> str | None:
    """Return a user-entered key, an empty string for Chromium, or None to cancel."""
    try:
        opened = await ardia.run(cli, """
          await openTab("https://itch.io/user/settings/api-keys", {background:false});
          return true;
        """, timeout_seconds=20)
        if opened is not True:
            return ""
        prompt = await asyncio.create_subprocess_exec(
            "/usr/bin/osascript", "-e", _DIALOG,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except OSError:
        return ""
    try:
        reply, error = await prompt.communicate()
    except asyncio.CancelledError:
        if prompt.returncode is None:
            prompt.terminate()
            await prompt.wait()
        raise
    if b"(-128)" in error or reply.strip() == b"cancel":
        return None
    if prompt.returncode or not reply.startswith(b"key:"):
        return ""
    key = reply[4:].strip()
    return key.decode("ascii") if len(key) == 40 and key.isalnum() else ""
