"""GOG OAuth in one owned tab of the user's default Ardia profile."""
from __future__ import annotations

import json
import secrets
from urllib.parse import parse_qs, urlencode, urlsplit

from unifideck.stores.shared.ardia import cli_path, run

__all__ = ["cli_path", "run"]

_CALLBACK = "https://embed.gog.com/on_login_success"
_SCRIPT = """
return await withTab(AUTH_URL, async p => {
  try {
    await p.wait({url: "https://embed.gog.com/on_login_success*", timeout: 235000});
  } catch (error) {
    if (/closed|detached/i.test(String(error))) return {cancelled:true};
    throw error;
  }
  const callback = new URL(p.url());
  if (callback.origin !== "https://embed.gog.com" ||
      callback.pathname !== "/on_login_success" ||
      callback.searchParams.get("state") !== STATE) return null;
  if (callback.searchParams.has("error")) return {cancelled:true};
  return {code:callback.searchParams.get("code")};
}, {background:false});
"""


async def authorize(cli: str, url: str) -> str | None:
    """An empty string requests Chrome. None means the user declined consent."""
    parsed = urlsplit(url)
    if (parsed.scheme, parsed.netloc, parsed.path) != ("https", "auth.gog.com", "/auth"):
        return ""
    params = parse_qs(parsed.query)
    if params.get("redirect_uri") != [_CALLBACK + "?origin=client"] or "state" in params:
        return ""
    state = secrets.token_urlsafe(32)
    script = _SCRIPT.replace("STATE", json.dumps(state)).replace(
        "AUTH_URL", json.dumps(url + "&" + urlencode({"state": state})),
    )
    value = await run(cli, script)
    if not isinstance(value, dict):
        return ""
    if value.get("cancelled"):
        return None
    code = value.get("code")
    return code if isinstance(code, str) else ""
