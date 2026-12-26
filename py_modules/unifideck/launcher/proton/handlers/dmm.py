"""Proton launch handler for FANZA / DMM (Doujin, DLsoft, and DMM Game Player).

Doujin and DLsoft titles delegate to ``_raw_exe_launch`` (Japanese locale,
font links, Xalia off, RGSS GDI renderer, installer auto-promotion).

DMM Game Player titles (``dgp_<TYPE>_<product_id>``) request fresh per-launch
``execute_args`` and optional ``drm_auth_token`` from DGP v5 using stdlib
``urllib.request`` (no external dependencies, safe under system Python).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import shlex
import ssl
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any

from unifideck.launcher.frontend_bridge import launcher_toast
from unifideck.launcher.proton.handlers.generic import (
    _prepare_raw_exe_launch,
    _raw_exe_env,
    _raw_exe_launch,
)
from unifideck.launcher.proton.infrastructure.core import ProtonLaunchPlan
from unifideck.launcher.proton.infrastructure.game_exit import finish_game_run
from unifideck.launcher.proton.infrastructure.umu_runtime import run_umu_with_retry

logger = logging.getLogger(__name__)

_LOG_PREFIX = "[launcher.proton.dmm]"
_DGP_API_BASE = "https://apidgp-gameplayer.games.dmm.com"
_DGP5_VERSION = "5.5.29"
_DGP5_ELECTRON_VERSION = "45.3.3"
_CL_TYPES = frozenset({"GCL", "ACL"})
_PKG_TYPES = frozenset({"GMAIN", "AMAIN"})
_SESSION_REL = Path(".local") / "share" / "unifideck" / "dmm_session.json"


def parse_dgp_game_id(game_id: str) -> tuple[str, str] | None:
    """Return ``(game_type, product_id)`` for ``dgp_<TYPE>_<id>``, else None."""
    if not game_id.startswith("dgp_"):
        return None
    rest = game_id[len("dgp_") :]
    game_type, sep, product_id = rest.partition("_")
    upper = game_type.upper()
    if sep and (upper in _CL_TYPES or upper in _PKG_TYPES) and product_id:
        return upper, product_id
    return None


def _load_dmm_session() -> dict[str, Any]:
    path = Path.home() / _SESSION_REL
    try:
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return loaded
    except Exception as exc:
        logger.warning("%s could not read %s: %s", _LOG_PREFIX, path, exc)
    return {}


def _request_dgp_launch_sync(
    product_id: str,
    game_type: str,
    access_token: str,
    device: dict[str, Any],
) -> dict[str, Any]:
    endpoint = "/v5/r2/launch/cl" if game_type in _CL_TYPES else "/v5/r2/launch/pkg"
    payload = {
        "product_id": product_id,
        "game_type": game_type,
        "game_os": "win",
        "launch_type": "LIB",
        "mac_address": str(device.get("mac_address") or ""),
        "hdd_serial": str(device.get("hdd_serial") or ""),
        "motherboard": str(device.get("motherboard") or ""),
        "user_os": "win",
    }
    headers = {
        "Content-Type": "application/json",
        "Client-App": "DMMGamePlayer5",
        "Client-Version": _DGP5_VERSION,
        "User-Agent": (
            f"DMMGamePlayer5-Win/{_DGP5_VERSION} Electron/{_DGP5_ELECTRON_VERSION}"
        ),
        "Accept-Language": "ja",
        "actauth": access_token,
    }
    req = urllib.request.Request(
        f"{_DGP_API_BASE}{endpoint}",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    if not isinstance(data, dict):
        raise TypeError("Unexpected DGP launch response")
    return data


def write_dgp_drm_token(prefix_path: Path, product_id: str, token: str) -> Path | None:
    """Write ``drm_auth_token`` to ``%USERPROFILE%\\.DMMGamePlayer\\<b64(id)>``."""
    if not token:
        return None
    encoded = base64.b64encode(product_id.encode("utf-8")).decode("ascii")
    target = (
        prefix_path / "drive_c" / "users" / "steamuser" / ".DMMGamePlayer" / encoded
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(token, encoding="utf-8")
    return target


def _resolve_launch_exe(plan: ProtonLaunchPlan, exec_file_name: str) -> Path:
    if exec_file_name:
        base = (
            plan.context.work_dir
            if plan.context.work_dir.is_dir()
            else plan.context.exe_path.parent
        )
        normalized = exec_file_name.replace("\\", "/").lstrip("/")
        candidate = (base / normalized).resolve()
        if candidate.is_relative_to(base.resolve()) and candidate.is_file():
            return candidate
    return plan.context.exe_path


def _toast_dgp_error(result_code: int) -> None:
    if result_code == 203:
        key = "toasts.dmm.sessionExpired"
    elif result_code == 307:
        key = "toasts.dmm.deviceCheckRequired"
    elif result_code == 801:
        key = "toasts.dmm.regionBlocked"
    else:
        return
    launcher_toast(key, i18n_title_key="toasts.header.dmm", duration_ms=10000)


async def _fetch_dgp_launch_data(
    product_id: str, game_type: str,
) -> dict[str, Any] | None:
    session = await asyncio.to_thread(_load_dmm_session)
    token = str(session.get("dgp_access_token") or "").strip()
    raw_device = session.get("device")
    device: dict[str, Any] = raw_device if isinstance(raw_device, dict) else {}
    if not token:
        logger.warning("%s missing DGP access token for %s", _LOG_PREFIX, product_id)
        _toast_dgp_error(203)
        return None
    try:
        response = await asyncio.to_thread(
            _request_dgp_launch_sync, product_id, game_type, token, device,
        )
    except (urllib.error.URLError, OSError, ValueError, RuntimeError) as exc:
        logger.warning("%s DGP launch request failed for %s: %s", _LOG_PREFIX, product_id, exc)
        return None

    code = int(response.get("result_code") or -1)
    if code != 100:
        logger.warning(
            "%s DGP launch rejected for %s: result_code=%s error=%s",
            _LOG_PREFIX, product_id, code, response.get("error"),
        )
        _toast_dgp_error(code)
        return None
    raw_data = response.get("data")
    return raw_data if isinstance(raw_data, dict) else {}


async def _dgp_launch(
    plan: ProtonLaunchPlan, game_type: str, product_id: str,
) -> int:
    data = await _fetch_dgp_launch_data(product_id, game_type)
    if data is None:
        return finish_game_run(plan, 1)

    drm_token = str(data.get("drm_auth_token") or "")
    if drm_token:
        await asyncio.to_thread(write_dgp_drm_token, plan.prefix_path, product_id, drm_token)

    exe = _resolve_launch_exe(plan, str(data.get("exec_file_name") or "").strip())
    raw_args = str(data.get("execute_args") or "").strip()
    dgp_args = shlex.split(raw_args) if raw_args else []

    _prepare_raw_exe_launch(plan)
    env = _raw_exe_env(plan)
    cwd: Path | None = exe.parent if exe.parent.is_dir() else None
    argv: list[str] = [
        str(plan.python_bin),
        str(plan.umu_wrapper),
        str(exe),
        *dgp_args,
        *plan.state.game_args,
    ]
    logger.info(
        "%s launching DGP title %s (%s): exe=%s args=%d",
        _LOG_PREFIX, product_id, game_type, exe.name, len(dgp_args),
    )
    rc = await run_umu_with_retry(
        argv, env=env, cwd=cwd, on_start=plan.on_process_start,
    )
    return finish_game_run(replace(plan, env=env), rc)


async def dmm_launch(plan: ProtonLaunchPlan) -> int:
    """Launch a FANZA / DMM game (DGP v5 token launch or direct archive exe)."""
    parsed = parse_dgp_game_id(plan.context.game_id)
    if parsed is not None:
        game_type, product_id = parsed
        return await _dgp_launch(plan, game_type, product_id)
    return await _raw_exe_launch(plan)
