"""Read Play library data in Ardia without exporting browser session cookies."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from unifideck.stores.shared import ardia

_SCRIPT = """
return await withTab("https://play.dlsite.com/", async p => {
  const request = REQUEST;
  const readPlay = () => p.evaluate(async ({operation, ids, account}) => {
    if (location.origin !== "https://play.dlsite.com") return null;
    const read = async (path, options) => {
      const response = await fetch(path, {...options, redirect:"error"});
      if (!response.ok) throw Error("Play request failed");
      return response.json();
    };
    const id = String((await read("/api/authorize")).customer_id || "");
    if (!id || id === "0" || (account && account !== id)) return null;
    if (operation === "identity") return {customer_id:id};
    if (operation === "count") return await read("/api/v4/content/count?last=0");
    if (operation === "verify") {
      await read("/api/v4/content/count?last=0");
      return {customer_id:id};
    }
    if (operation === "sales") return await read("/api/v4/content/sales?last=0");
    if (operation !== "works") return null;
    const works = [];
    for (let i = 0; i < ids.length; i += 50) {
      const batch = await read("/api/v4/content/works", {
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({worknos:ids.slice(i,i+50)})
      });
      works.push(...batch.works);
    }
    return works;
  }, request);
  if (request.operation !== "verify") return await readPlay();
  try {
    const current = await readPlay().catch(() => null);
    if (current) return current;
    await p.goto("https://www.dlsite.com/home/login/=/skip_register/1");
    await p.waitForFunction(() => location.origin === "https://www.dlsite.com" &&
      !location.pathname.split("/").some(x => ["login","regist"].includes(x)), null,
      {timeout:210000});
    await p.goto("https://play.dlsite.com/");
    return await readPlay();
  } catch (error) {
    if (/closed|detached/i.test(String(error))) return {cancelled:true};
    throw error;
  }
}, {background:BACKGROUND});
"""


async def query(operation: str, account: str = "", ids: list[str] | None = None) -> Any:
    cli = await asyncio.to_thread(ardia.cli_path)
    if not cli:
        return None
    request = json.dumps({"operation": operation, "ids": ids or [], "account": account})
    interactive = operation == "verify"
    script = _SCRIPT.replace("BACKGROUND", json.dumps(not interactive)).replace("REQUEST", request)
    return await ardia.run(cli, script, timeout_seconds=245 if interactive else 120)
