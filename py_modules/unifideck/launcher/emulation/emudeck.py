"""Headless EmuDeck backend manager — on-demand emulator install & config.

Reuses the official EmuDeck Linux backend (``~/.config/EmuDeck/backend``) to
install, update, and pre-configure emulators (controller profiles, hotkeys,
shaders, BIOS paths, save folders, and ``~/Emulation/tools/launchers/*.sh``)
without ever running Steam ROM Manager or interactive desktop dialogs.

Stdlib-only so both the plugin daemon and the slim ``unifideck-launcher``
process can share it cleanly.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .platforms import RommPlatformSpec, unique_emulator_specs

logger = logging.getLogger(__name__)

EMUDECK_REPO_URL = "https://github.com/dragoonDorise/EmuDeck.git"
_INSTALL_TIMEOUT_SECONDS = 600.0
_CLONE_TIMEOUT_SECONDS = 120.0
_GIT_PROBE_TIMEOUT_SECONDS = 25.0
_SETTING_ASSIGN_RE = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_]*)=["\']?([^"\'\n#]+?)["\']?\s*$')

_EMULATOR_LOCKS: dict[str, asyncio.Lock] = {}

_RETROARCH_CORE_DIRS: tuple[Path, ...] = (
    Path("~/.var/app/org.libretro.RetroArch/config/retroarch/cores"),
    Path("~/.config/retroarch/cores"),
    Path("/usr/lib/libretro"),
    Path("/usr/lib64/libretro"),
)


@dataclass(frozen=True)
class EmuDeckPaths:
    """Resolved EmuDeck configuration and emulation directory layout."""

    config_dir: Path
    backend_dir: Path
    settings_file: Path
    emulation_dir: Path
    roms_dir: Path
    bios_dir: Path
    saves_dir: Path
    storage_dir: Path
    tools_dir: Path
    launchers_dir: Path


def _expand_emudeck_var(raw: str, env_vars: dict[str, str]) -> str:
    expanded = raw.replace("$HOME", str(Path.home())).replace("${HOME}", str(Path.home()))
    for key, val in env_vars.items():
        expanded = expanded.replace(f"${key}", val).replace(f"${{{key}}}", val)
    return str(Path(expanded).expanduser())


def read_emudeck_paths(
    *,
    config_dir: Path | None = None,
    default_emulation_dir: Path | None = None,
) -> EmuDeckPaths:
    """Read existing EmuDeck ``settings.sh`` paths, or return standard defaults."""
    cfg_dir = (config_dir or Path("~/.config/EmuDeck")).expanduser()
    backend_dir = cfg_dir / "backend"
    settings_file = cfg_dir / "settings.sh"
    base_emu = (default_emulation_dir or Path("~/Emulation")).expanduser()

    parsed: dict[str, str] = {"emulationPath": str(base_emu)}
    if settings_file.is_file():
        try:
            for line in settings_file.read_text(encoding="utf-8", errors="replace").splitlines():
                match = _SETTING_ASSIGN_RE.match(line)
                if match:
                    key, val = match.group(1), match.group(2).strip()
                    parsed[key] = _expand_emudeck_var(val, parsed)
        except OSError as exc:
            logger.debug("[EmuDeck] Could not parse %s: %s", settings_file, exc)

    emu_dir = Path(parsed.get("emulationPath", str(base_emu))).expanduser()
    roms_dir = Path(parsed.get("romsPath", str(emu_dir / "roms"))).expanduser()
    bios_dir = Path(parsed.get("biosPath", str(emu_dir / "bios"))).expanduser()
    saves_dir = Path(parsed.get("savesPath", str(emu_dir / "saves"))).expanduser()
    storage_dir = Path(parsed.get("storagePath", str(emu_dir / "storage"))).expanduser()
    tools_dir = Path(parsed.get("toolsPath", str(emu_dir / "tools"))).expanduser()
    return EmuDeckPaths(
        config_dir=cfg_dir,
        backend_dir=backend_dir,
        settings_file=settings_file,
        emulation_dir=emu_dir,
        roms_dir=roms_dir,
        bios_dir=bios_dir,
        saves_dir=saves_dir,
        storage_dir=storage_dir,
        tools_dir=tools_dir,
        launchers_dir=tools_dir / "launchers",
    )


def _render_default_settings(paths: EmuDeckPaths) -> str:
    return "\n".join([
        "#!/usr/bin/env bash",
        "# Generated headlessly by Unifideck (SRM and EmuDeck cloud sync disabled).",
        f'emulationPath="{paths.emulation_dir}"',
        f'romsPath="{paths.roms_dir}"',
        f'biosPath="{paths.bios_dir}"',
        f'savesPath="{paths.saves_dir}"',
        f'storagePath="{paths.storage_dir}"',
        f'toolsPath="{paths.tools_dir}"',
        'doSetupSRM="false"',
        'doInstallSRM="false"',
        'doInstallESDE="false"',
        'doInstallPegasus="false"',
        'cloud_sync_status="false"',
        'cloud_sync_provider=""',
        'bezels="false"',
        'arSnes="43"',
        'arClassic3D="43"',
        'arDolphin="43"',
        'arSega="43"',
        'autoSave="false"',
        'RABezels="false"',
        'RAHandClassic2D="false"',
        'RAHandClassic3D="false"',
        'RAHandHeldShader="false"',
        "",
    ])


def find_retroarch_core(core_filename: str) -> Path | None:
    """Locate an installed libretro core ``.so`` in standard RetroArch paths."""
    if not core_filename:
        return None
    for root in _RETROARCH_CORE_DIRS:
        candidate = root.expanduser() / core_filename
        if candidate.is_file():
            return candidate
    return None


def _headless_dialog_shims(shim_dir: Path) -> None:
    """Create non-blocking no-op shims for GUI dialog tools (zenity/kdialog)."""
    for tool in ("zenity", "kdialog", "xmessage"):
        script = shim_dir / tool
        script.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)


async def _run_subprocess(
    argv: list[str],
    *,
    env: dict[str, str],
    cwd: Path | None = None,
    timeout_s: float = _INSTALL_TIMEOUT_SECONDS,
) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        env=env,
        cwd=str(cwd) if cwd else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        raw_out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(f"Command timed out after {int(timeout_s)}s: {' '.join(argv[:3])}") from None
    output = raw_out.decode("utf-8", errors="replace") if raw_out else ""
    return proc.returncode or 0, output


def _scan_installed_emulators(launchers_dir: Path) -> list[RommPlatformSpec]:
    if not launchers_dir.is_dir():
        return []
    return [
        spec for spec in unique_emulator_specs()
        if (launchers_dir / spec.launcher_script).is_file()
    ]


def _backend_layout_flags(paths: EmuDeckPaths) -> tuple[bool, bool, list[RommPlatformSpec]]:
    installed = (paths.backend_dir / "functions" / "all.sh").is_file()
    is_git = (paths.backend_dir / ".git").exists()
    emulators = _scan_installed_emulators(paths.launchers_dir)
    return installed, is_git, emulators


async def _git_local_commit(backend_dir: Path, git_bin: str) -> tuple[str, str, str]:
    rc, out = await _run_subprocess(
        [git_bin, "-C", str(backend_dir), "log", "-1", "--format=%H%n%h%n%cI"],
        env=dict(os.environ),
        timeout_s=_GIT_PROBE_TIMEOUT_SECONDS,
    )
    if rc != 0:
        return "", "", ""
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    if len(lines) < 3:
        return "", "", ""
    return lines[0], lines[1], lines[2]


async def _git_remote_head(git_bin: str) -> tuple[str, str]:
    rc, out = await _run_subprocess(
        [git_bin, "ls-remote", EMUDECK_REPO_URL, "HEAD"],
        env=dict(os.environ),
        timeout_s=_GIT_PROBE_TIMEOUT_SECONDS,
    )
    if rc != 0:
        return "", ""
    first = out.splitlines()[0].strip() if out.splitlines() else ""
    full = first.split()[0] if first else ""
    return full, full[:7]


class EmuDeckManager:
    """Manages the headless EmuDeck backend and on-demand pre-configured emulators."""

    def __init__(
        self,
        *,
        config_dir: Path | None = None,
        default_emulation_dir: Path | None = None,
    ) -> None:
        self._config_dir = config_dir
        self._default_emulation_dir = default_emulation_dir

    @property
    def paths(self) -> EmuDeckPaths:
        return read_emudeck_paths(
            config_dir=self._config_dir,
            default_emulation_dir=self._default_emulation_dir,
        )

    def ensure_folders(self) -> EmuDeckPaths:
        """Create standard ``~/Emulation`` folders without altering existing files."""
        p = self.paths
        for folder in (
            p.config_dir,
            p.emulation_dir,
            p.roms_dir,
            p.bios_dir,
            p.saves_dir,
            p.storage_dir,
            p.tools_dir,
            p.launchers_dir,
        ):
            folder.mkdir(parents=True, exist_ok=True)
        return p

    def launcher_script_path(self, spec: RommPlatformSpec) -> Path:
        return self.paths.launchers_dir / spec.launcher_script

    def is_emulator_ready(self, spec: RommPlatformSpec) -> bool:
        """True when the EmuDeck launcher script (and RetroArch core, if needed) exists."""
        if spec.is_pc or not spec.launcher_script:
            return True
        launcher = self.launcher_script_path(spec)
        if not launcher.is_file():
            return False
        if spec.emulator_id == "retroarch" and spec.retroarch_core:
            return find_retroarch_core(spec.retroarch_core) is not None
        return True

    async def ensure_backend(self) -> EmuDeckPaths:
        """Ensure ``~/.config/EmuDeck/backend`` and ``settings.sh`` exist headlessly."""
        p = self.ensure_folders()
        if not p.settings_file.is_file():
            p.settings_file.write_text(_render_default_settings(p), encoding="utf-8")
            logger.info("[EmuDeck] Wrote headless default settings -> %s", p.settings_file)

        all_sh = p.backend_dir / "functions" / "all.sh"
        if all_sh.is_file():
            return p

        git_bin = shutil.which("git")
        if not git_bin:
            raise RuntimeError("git is required to initialize the EmuDeck backend")
        if p.backend_dir.exists():
            shutil.rmtree(p.backend_dir)

        logger.info("[EmuDeck] Cloning headless backend into %s", p.backend_dir)
        rc, out = await _run_subprocess(
            [git_bin, "clone", "--depth", "1", EMUDECK_REPO_URL, str(p.backend_dir)],
            env=dict(os.environ),
            timeout_s=_CLONE_TIMEOUT_SECONDS,
        )
        if rc != 0 or not all_sh.is_file():
            raise RuntimeError(f"Failed to clone EmuDeck backend (rc={rc}): {out[-400:]}")
        return p

    async def _run_emudeck_script(self, bash_body: str, *, paths: EmuDeckPaths) -> tuple[int, str]:
        with tempfile.TemporaryDirectory(prefix="unifideck-emudeck-") as tmp:
            shim_dir = Path(tmp)
            _headless_dialog_shims(shim_dir)
            env = dict(os.environ)
            env["PATH"] = f"{shim_dir}:{env.get('PATH', '')}"
            env["EMU_DECK_HEADLESS"] = "1"
            env["DEBIAN_FRONTEND"] = "noninteractive"
            env["emudeckBackend"] = f"{paths.backend_dir}/"
            env["emudeckFolder"] = str(paths.config_dir)
            cmd = (
                f'source "{paths.backend_dir}/functions/all.sh" && '
                f"{bash_body}"
            )
            return await _run_subprocess(
                ["bash", "-c", cmd],
                env=env,
                cwd=paths.backend_dir,
                timeout_s=_INSTALL_TIMEOUT_SECONDS,
            )

    def _finalize_launcher(self, paths: EmuDeckPaths, spec: RommPlatformSpec) -> Path:
        launcher = self.launcher_script_path(spec)
        if not launcher.is_file():
            bundled = paths.backend_dir / "tools" / "launchers" / spec.launcher_script
            if bundled.is_file():
                shutil.copy2(bundled, launcher)
        if not launcher.is_file():
            raise RuntimeError(
                f"EmuDeck finished {spec.emudeck_prefix} setup, but launcher {launcher} was not created"
            )
        launcher.chmod(0o755)
        return launcher

    async def ensure_emulator(
        self,
        spec: RommPlatformSpec,
        *,
        status_cb: Callable[[str], None] | None = None,
    ) -> Path:
        """Install & pre-configure *spec*'s emulator via EmuDeck on demand."""
        if spec.is_pc or not spec.emudeck_prefix:
            raise ValueError(f"Platform {spec.rom_subdir!r} does not use an emulator")
        if self.is_emulator_ready(spec):
            return self.launcher_script_path(spec)

        lock = _EMULATOR_LOCKS.setdefault(spec.emulator_id, asyncio.Lock())
        async with lock:
            if self.is_emulator_ready(spec):
                return self.launcher_script_path(spec)
            if status_cb:
                status_cb(f"Preparing EmuDeck backend for {spec.emudeck_prefix}...")
            paths = await self.ensure_backend()
            if status_cb:
                status_cb(f"Installing and pre-configuring {spec.emudeck_prefix}...")
            prefix = spec.emudeck_prefix
            script = f"createFolders >/dev/null 2>&1 || true; {prefix}_install && {prefix}_init"
            logger.info("[EmuDeck] Installing & configuring %s headlessly", prefix)
            rc, out = await self._run_emudeck_script(script, paths=paths)
            launcher = self.launcher_script_path(spec)
            if rc != 0 and not launcher.is_file():
                raise RuntimeError(f"EmuDeck {prefix} setup failed (rc={rc}): {out[-500:]}")
            ready = self._finalize_launcher(paths, spec)
            logger.info("[EmuDeck] %s ready -> %s", prefix, ready)
            return ready

    def build_launch_argv(self, spec: RommPlatformSpec, rom_path: Path) -> list[str]:
        """Build the EmuDeck launcher command line for *rom_path*."""
        launcher = self.launcher_script_path(spec)
        if spec.emulator_id == "retroarch":
            core = find_retroarch_core(spec.retroarch_core)
            core_arg = str(core) if core is not None else spec.retroarch_core
            if core_arg:
                return [str(launcher), "-L", core_arg, "-f", str(rom_path)]
            return [str(launcher), "-f", str(rom_path)]
        return [str(launcher), *spec.extra_launch_args, str(rom_path)]

    async def get_backend_status(self, *, check_remote: bool = False) -> dict[str, Any]:
        """Inspect installed EmuDeck backend version, emulators, and optional remote HEAD."""
        paths = self.paths
        installed, is_git, emulators = await asyncio.to_thread(_backend_layout_flags, paths)
        git_bin = shutil.which("git") or ""

        full_sha, short_sha, commit_date = "", "", ""
        if installed and is_git and git_bin:
            full_sha, short_sha, commit_date = await _git_local_commit(paths.backend_dir, git_bin)

        remote_full, remote_short = "", ""
        update_available: bool | None = None
        if check_remote and git_bin:
            remote_full, remote_short = await _git_remote_head(git_bin)
            if remote_full:
                update_available = (not installed) or (not full_sha) or (remote_full != full_sha)

        return {
            "installed": installed,
            "backend_dir": str(paths.backend_dir),
            "emulation_dir": str(paths.emulation_dir),
            "current_commit": short_sha,
            "last_updated": commit_date,
            "remote_commit": remote_short,
            "update_available": update_available,
            "installed_emulators": [spec.emudeck_prefix for spec in emulators],
            "git_available": bool(git_bin),
        }

    async def _pull_or_reclone_backend(self, paths: EmuDeckPaths, git_bin: str) -> None:
        env = dict(os.environ)
        rc, out = await _run_subprocess(
            [git_bin, "-C", str(paths.backend_dir), "fetch", "--depth", "1", "origin", "HEAD"],
            env=env,
            timeout_s=_CLONE_TIMEOUT_SECONDS,
        )
        if rc != 0:
            raise RuntimeError(f"git fetch failed (rc={rc}): {out[-400:]}")
        rc, out = await _run_subprocess(
            [git_bin, "-C", str(paths.backend_dir), "reset", "--hard", "FETCH_HEAD"],
            env=env,
            timeout_s=_GIT_PROBE_TIMEOUT_SECONDS,
        )
        if rc != 0:
            raise RuntimeError(f"git reset failed (rc={rc}): {out[-400:]}")

    async def _refresh_installed_emulators(
        self, paths: EmuDeckPaths, emulators: list[RommPlatformSpec],
    ) -> tuple[list[str], dict[str, str]]:
        refreshed: list[str] = []
        errors: dict[str, str] = {}
        for spec in emulators:
            prefix = spec.emudeck_prefix
            script = f"createFolders >/dev/null 2>&1 || true; {prefix}_install && {prefix}_init"
            logger.info("[EmuDeck] Refreshing emulator %s headlessly", prefix)
            rc, out = await self._run_emudeck_script(script, paths=paths)
            if rc != 0:
                errors[prefix] = f"rc={rc}: {out[-250:].strip()}"
                continue
            await asyncio.to_thread(self._finalize_launcher, paths, spec)
            refreshed.append(prefix)
        return refreshed, errors

    async def update_backend(self, *, refresh_emulators: bool = False) -> dict[str, Any]:
        """Update ``~/.config/EmuDeck/backend`` to latest upstream HEAD (preserving settings.sh)."""
        git_bin = shutil.which("git")
        if not git_bin:
            raise RuntimeError("git is required to update the EmuDeck backend")

        lock = _EMULATOR_LOCKS.setdefault("__backend__", asyncio.Lock())
        async with lock:
            paths = self.paths
            installed, is_git, emulators = await asyncio.to_thread(_backend_layout_flags, paths)
            prev_full, prev_short, _ = (
                await _git_local_commit(paths.backend_dir, git_bin)
                if (installed and is_git)
                else ("", "", "")
            )

            if installed and is_git:
                await self._pull_or_reclone_backend(paths, git_bin)
            else:
                if installed and not is_git:
                    await asyncio.to_thread(shutil.rmtree, paths.backend_dir)
                await self.ensure_backend()

            new_full, new_short, new_date = await _git_local_commit(paths.backend_dir, git_bin)
            updated = (not installed) or (bool(new_full) and new_full != prev_full)

            refreshed: list[str] = []
            emulator_errors: dict[str, str] = {}
            if refresh_emulators and emulators:
                refreshed, emulator_errors = await self._refresh_installed_emulators(paths, emulators)

            status = await self.get_backend_status(check_remote=False)
            status["update_available"] = False
            status["remote_commit"] = new_short
            return {
                "success": True,
                "updated": updated,
                "previous_commit": prev_short,
                "current_commit": new_short,
                "last_updated": new_date,
                "refreshed_emulators": refreshed,
                "emulator_errors": emulator_errors,
                "status": status,
            }
