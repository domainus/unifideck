"""Folder-backed catalog, strict schema validation, and SHA-256 caching.

Every game lives in its own directory under ``data_dir``::

    <data_dir>/<slug>/
      game.json                 # Source of truth (required)
      cover.{png,jpg,webp}      # Required portrait cover (auto-detected or declared)
      grid_wide.{png,jpg,webp}  # Optional landscape grid
      hero.{png,jpg,webp}       # Optional widescreen hero banner
      logo.png                  # Optional transparent PNG logo
      icon.{png,jpg,webp}       # Optional square icon
      files/                    # One or more downloadable archives or installers
        MyGame-v1.0.zip

A folder only appears in the published catalog when every required field,
cover image, and at least one archive file passes validation. Invalid or
incomplete folders are reported via ``scan_all()`` so the Web UI and agents
can see exact missing items without publishing broken entries to Unifideck.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+()\-]{0,199}$")
DATE_RE = re.compile(r"^\d{4}(?:-\d{2}(?:-\d{2})?)?$")

ARTWORK_KINDS: tuple[str, ...] = ("cover", "grid_wide", "hero", "logo", "icon")
ALLOWED_PLATFORMS: frozenset[str] = frozenset({"windows", "linux", "macos"})
ALLOWED_RUNTIMES: frozenset[str] = frozenset(
    {
        "proton",
        "native",
        "rpgmaker_2000",
        "rpgmaker_2003",
        "rpgmaker_xp",
        "rpgmaker_vx",
        "rpgmaker_vxace",
    }
)
ARTWORK_EXTS: tuple[str, ...] = (".png", ".jpg", ".jpeg", ".webp")
ARTWORK_AUTO_STEMS: dict[str, tuple[str, ...]] = {
    "cover": ("cover", "grid", "poster"),
    "grid_wide": ("grid_wide", "wide", "header"),
    "hero": ("hero", "background", "banner"),
    "logo": ("logo",),
    "icon": ("icon",),
}
MIN_DESCRIPTION_LENGTH = 10


def detect_image_mime(data: bytes) -> tuple[str, str] | None:
    """Return ``(mime_type, ext)`` from magic bytes, or ``None`` if unsupported."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ("image/png", ".png")
    if data.startswith(b"\xff\xd8\xff"):
        return ("image/jpeg", ".jpg")
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ("image/webp", ".webp")
    return None


def validate_image_file(path: Path) -> tuple[str, str] | None:
    """Verify ``path`` is a readable PNG/JPEG/WebP image via magic bytes."""
    if not path.is_file():
        return None
    try:
        with path.open("rb") as fh:
            head = fh.read(16)
    except OSError:
        return None
    return detect_image_mime(head)


def is_valid_slug(slug: str) -> bool:
    return bool(SLUG_RE.match(slug)) and ".." not in slug


def is_safe_filename(name: str) -> bool:
    return (
        bool(SAFE_FILENAME_RE.match(name))
        and "/" not in name
        and "\\" not in name
        and ".." not in name
    )


def resolve_within(base: Path, rel: str) -> Path | None:
    """Resolve ``rel`` inside ``base`` without escaping ``base``."""
    if not rel or rel.startswith("/") or "\\" in rel:
        return None
    base_resolved = base.resolve()
    candidate = (base_resolved / rel).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError:
        return None
    return candidate


def game_json_schema() -> dict[str, Any]:
    """Return the JSON Schema and agent documentation for ``game.json``."""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Unifideck Self-Hosted Store Game Manifest (game.json)",
        "type": "object",
        "required": ["title", "description"],
        "additionalProperties": True,
        "properties": {
            "id": {
                "type": "string",
                "pattern": SLUG_RE.pattern,
                "description": "Stable game slug (defaults to directory name).",
            },
            "title": {
                "type": "string",
                "minLength": 1,
                "description": "Display title shown in Steam and Unifideck.",
            },
            "original_title": {
                "type": "string",
                "description": "Optional original-language title (e.g. Japanese title for freeware releases).",
            },
            "description": {
                "type": "string",
                "minLength": MIN_DESCRIPTION_LENGTH,
                "description": "Required game description shown in Steam's Game Info panel.",
            },
            "developer": {
                "oneOf": [
                    {"type": "string"},
                    {"type": "array", "items": {"type": "string"}},
                ],
                "description": "Developer name(s).",
            },
            "publisher": {
                "oneOf": [
                    {"type": "string"},
                    {"type": "array", "items": {"type": "string"}},
                ],
                "description": "Publisher or circle name(s).",
            },
            "release_date": {
                "type": "string",
                "pattern": DATE_RE.pattern,
                "description": "Release date as YYYY-MM-DD, YYYY-MM, or YYYY.",
            },
            "genres": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Genre labels (e.g. Visual Novel, RPG, Action).",
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Extra tags for filtering and search.",
            },
            "version": {
                "type": "string",
                "description": "Version string used for update tracking (e.g. 1.0.0).",
            },
            "homepage": {
                "type": "string",
                "description": "Optional upstream freeware/project homepage URL.",
            },
            "platforms": {
                "type": "array",
                "items": {"type": "string", "enum": sorted(ALLOWED_PLATFORMS)},
                "default": ["windows"],
            },
            "exe_hint": {
                "type": "string",
                "description": "Optional relative path to launch executable inside the archive.",
            },
            "runtime": {
                "type": "string",
                "enum": sorted(ALLOWED_RUNTIMES),
                "description": "Optional runtime hint (e.g. rpgmaker_vxace, proton, native).",
            },
            "jp_compat": {
                "type": "boolean",
                "default": False,
                "description": "Enable Japanese locale / Shift-JIS Proton compatibility.",
            },
            "artwork": {
                "type": "object",
                "description": (
                    "Relative artwork filenames inside the game folder. "
                    "A valid cover image is required (declared here or named cover.{png,jpg,webp})."
                ),
                "properties": {kind: {"type": "string"} for kind in ARTWORK_KINDS},
            },
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional explicit list of archive filenames inside files/ "
                    "(otherwise every non-hidden file in files/ is published)."
                ),
            },
        },
        "directory_layout": {
            "manifest": "<slug>/game.json",
            "required_artwork": "<slug>/cover.{png,jpg,webp}",
            "optional_artwork": [
                "<slug>/grid_wide.{png,jpg,webp}",
                "<slug>/hero.{png,jpg,webp}",
                "<slug>/logo.png",
                "<slug>/icon.{png,jpg,webp}",
            ],
            "archives_dir": "<slug>/files/<archive>",
        },
    }


@dataclass
class GameFileInfo:
    name: str
    size: int
    sha256: str
    mtime_ns: int

    def to_dict(self, base_url: str, slug: str) -> dict[str, Any]:
        return {
            "name": self.name,
            "size": self.size,
            "sha256": self.sha256,
            "url": f"{base_url}/api/v1/games/{slug}/files/{self.name}",
        }


@dataclass
class GameRecord:
    id: str
    folder: Path
    valid: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    manifest: dict[str, Any] = field(default_factory=dict)
    artwork: dict[str, Path] = field(default_factory=dict)
    files: list[GameFileInfo] = field(default_factory=list)
    revision: str = ""

    def to_catalog_dict(self, base_url: str) -> dict[str, Any]:
        m = self.manifest
        dev = _normalize_str_or_list(m.get("developer"))
        pub = _normalize_str_or_list(m.get("publisher"))
        artwork_urls = {
            kind: f"{base_url}/api/v1/games/{self.id}/artwork/{kind}"
            for kind in ARTWORK_KINDS
            if kind in self.artwork
        }
        total_size = sum(f.size for f in self.files)
        return {
            "id": self.id,
            "title": str(m.get("title") or "").strip(),
            "original_title": str(m.get("original_title") or "").strip(),
            "description": str(m.get("description") or "").strip(),
            "developer": dev,
            "publisher": pub,
            "release_date": str(m.get("release_date") or "").strip(),
            "genres": _normalize_str_list(m.get("genres")),
            "tags": _normalize_str_list(m.get("tags")),
            "version": str(m.get("version") or "").strip(),
            "homepage": str(m.get("homepage") or m.get("store_url") or "").strip(),
            "platforms": _normalize_platforms(m.get("platforms")),
            "exe_hint": str(m.get("exe_hint") or "").strip(),
            "runtime": str(m.get("runtime") or "").strip(),
            "jp_compat": bool(m.get("jp_compat", False)),
            "artwork": artwork_urls,
            "files": [f.to_dict(base_url, self.id) for f in self.files],
            "total_size": total_size,
            "revision": self.revision,
        }

    def to_validation_dict(self, base_url: str) -> dict[str, Any]:
        out = self.to_catalog_dict(base_url)
        out["valid"] = self.valid
        out["errors"] = list(self.errors)
        out["warnings"] = list(self.warnings)
        return out


def _normalize_str_or_list(val: Any) -> str:
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list):
        parts = [str(x).strip() for x in val if isinstance(x, str) and x.strip()]
        return ", ".join(parts)
    return ""


def _normalize_str_list(val: Any) -> list[str]:
    if not isinstance(val, list):
        return []
    out: list[str] = []
    for item in val:
        if isinstance(item, str) and item.strip() and item.strip() not in out:
            out.append(item.strip())
    return out


def _normalize_platforms(val: Any) -> list[str]:
    items = _normalize_str_list(val)
    cleaned = [p.lower() for p in items if p.lower() in ALLOWED_PLATFORMS]
    return cleaned or ["windows"]


def _load_hash_cache(cache_path: Path) -> dict[str, dict[str, Any]]:
    if not cache_path.is_file():
        return {}
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_hash_cache(cache_path: Path, data: dict[str, dict[str, Any]]) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(cache_path)
    except OSError:
        pass


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class StoreCatalog:
    """Scans and validates game folders under ``data_dir``."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir.resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._hash_cache_path = self.data_dir / ".store-cache" / "sha256.json"

    def game_dir(self, slug: str) -> Path:
        if not is_valid_slug(slug):
            raise ValueError(f"Invalid game slug: {slug!r}")
        resolved = resolve_within(self.data_dir, slug)
        if resolved is None:
            raise ValueError(f"Invalid game slug: {slug!r}")
        return resolved

    def _file_sha256(
        self,
        slug: str,
        path: Path,
        st_size: int,
        st_mtime_ns: int,
        cache: dict[str, dict[str, Any]],
    ) -> tuple[str, bool]:
        key = f"{slug}/{path.name}"
        entry = cache.get(key)
        if (
            isinstance(entry, dict)
            and entry.get("size") == st_size
            and entry.get("mtime_ns") == st_mtime_ns
            and isinstance(entry.get("sha256"), str)
        ):
            return entry["sha256"], False
        digest = _sha256_file(path)
        cache[key] = {"size": st_size, "mtime_ns": st_mtime_ns, "sha256": digest}
        return digest, True

    def _resolve_artwork(
        self,
        folder: Path,
        manifest: dict[str, Any],
        errors: list[str],
    ) -> dict[str, Path]:
        art_map = manifest.get("artwork")
        declared: dict[str, Any] = art_map if isinstance(art_map, dict) else {}
        if isinstance(manifest.get("cover"), str) and "cover" not in declared:
            declared = {**declared, "cover": manifest["cover"]}

        resolved: dict[str, Path] = {}
        for kind in ARTWORK_KINDS:
            explicit = declared.get(kind)
            if isinstance(explicit, str) and explicit.strip():
                target = resolve_within(folder, explicit.strip())
                if target is None or not target.is_file():
                    errors.append(f"artwork.{kind} file not found: {explicit}")
                    continue
                if validate_image_file(target) is None:
                    errors.append(f"artwork.{kind} is not a valid PNG/JPEG/WebP image: {explicit}")
                    continue
                if kind == "logo" and target.suffix.lower() != ".png":
                    mime = validate_image_file(target)
                    if mime is None or mime[0] != "image/png":
                        errors.append(f"artwork.logo must be a PNG image: {explicit}")
                        continue
                resolved[kind] = target
                continue

            # Auto-detect standard filenames in the game folder.
            for stem in ARTWORK_AUTO_STEMS[kind]:
                exts = (".png",) if kind == "logo" else ARTWORK_EXTS
                found: Path | None = None
                for ext in exts:
                    cand = folder / f"{stem}{ext}"
                    if cand.is_file() and validate_image_file(cand) is not None:
                        found = cand
                        break
                if found is not None:
                    resolved[kind] = found
                    break

        if "cover" not in resolved:
            errors.append("missing required cover image (cover.png, cover.jpg, or cover.webp)")
        return resolved

    def _resolve_files(
        self,
        slug: str,
        folder: Path,
        manifest: dict[str, Any],
        errors: list[str],
        cache: dict[str, dict[str, Any]],
    ) -> tuple[list[GameFileInfo], bool]:
        files_dir = folder / "files"
        explicit = manifest.get("files")
        candidates: list[Path] = []
        dirty = False

        if isinstance(explicit, list) and explicit:
            for item in explicit:
                if not isinstance(item, str) or not is_safe_filename(item):
                    errors.append(f"invalid archive filename in files: {item!r}")
                    continue
                cand = resolve_within(files_dir, item)
                if cand is None or not cand.is_file():
                    errors.append(f"declared archive file not found: files/{item}")
                    continue
                candidates.append(cand)
        elif files_dir.is_dir():
            for child in sorted(files_dir.iterdir(), key=lambda p: p.name.lower()):
                if child.name.startswith(".") or child.name.endswith(".part") or not child.is_file():
                    continue
                if not is_safe_filename(child.name):
                    continue
                candidates.append(child)

        infos: list[GameFileInfo] = []
        for path in candidates:
            try:
                st = path.stat()
            except OSError:
                errors.append(f"could not stat archive file: {path.name}")
                continue
            if st.st_size <= 0:
                errors.append(f"archive file is empty: {path.name}")
                continue
            digest, updated = self._file_sha256(slug, path, st.st_size, st.st_mtime_ns, cache)
            dirty = dirty or updated
            infos.append(
                GameFileInfo(
                    name=path.name,
                    size=st.st_size,
                    sha256=digest,
                    mtime_ns=st.st_mtime_ns,
                )
            )

        if not infos:
            errors.append("missing downloadable game file in files/")
        return infos, dirty

    def _validate_manifest_fields(
        self,
        slug: str,
        manifest: dict[str, Any],
        errors: list[str],
        warnings: list[str],
    ) -> None:
        raw_id = manifest.get("id")
        if raw_id is not None and (not isinstance(raw_id, str) or raw_id.strip() != slug):
            errors.append(f"manifest id {raw_id!r} must match folder slug {slug!r}")

        title = manifest.get("title")
        if not isinstance(title, str) or not title.strip():
            errors.append("missing required field: title")

        desc = manifest.get("description")
        if not isinstance(desc, str) or len(desc.strip()) < MIN_DESCRIPTION_LENGTH:
            errors.append(
                f"missing required field: description (at least {MIN_DESCRIPTION_LENGTH} characters)"
            )

        rel_date = manifest.get("release_date")
        if rel_date is not None and str(rel_date).strip():
            if not isinstance(rel_date, str) or not DATE_RE.match(rel_date.strip()):
                errors.append("release_date must match YYYY, YYYY-MM, or YYYY-MM-DD")

        runtime = manifest.get("runtime")
        if runtime is not None and str(runtime).strip():
            if not isinstance(runtime, str) or runtime.strip() not in ALLOWED_RUNTIMES:
                errors.append(f"unsupported runtime {runtime!r}; allowed: {sorted(ALLOWED_RUNTIMES)}")

        if not _normalize_str_or_list(manifest.get("developer")):
            warnings.append("recommended field missing: developer")
        if not _normalize_str_list(manifest.get("genres")):
            warnings.append("recommended field missing: genres")

    def inspect_game(
        self,
        slug: str,
        *,
        hash_cache: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[GameRecord, bool]:
        folder = self.game_dir(slug)
        errors: list[str] = []
        warnings: list[str] = []
        manifest: dict[str, Any] = {}
        manifest_path = folder / "game.json"
        if not manifest_path.is_file():
            errors.append("missing required manifest: game.json")
        else:
            try:
                loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    manifest = loaded
                else:
                    errors.append("game.json must contain a JSON object")
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"invalid game.json: {exc}")

        if manifest:
            self._validate_manifest_fields(slug, manifest, errors, warnings)

        artwork = self._resolve_artwork(folder, manifest, errors)
        cache = hash_cache if hash_cache is not None else _load_hash_cache(self._hash_cache_path)
        files, dirty = self._resolve_files(slug, folder, manifest, errors, cache)
        if hash_cache is None and dirty:
            _save_hash_cache(self._hash_cache_path, cache)

        rev_hash = hashlib.sha256()
        rev_hash.update(json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        for kind in ARTWORK_KINDS:
            art = artwork.get(kind)
            if art is not None:
                st = art.stat()
                rev_hash.update(f"|art:{kind}:{art.name}:{st.st_size}:{st.st_mtime_ns}".encode())
        for f in files:
            rev_hash.update(f"|file:{f.name}:{f.size}:{f.sha256}".encode())

        record = GameRecord(
            id=slug,
            folder=folder,
            valid=len(errors) == 0,
            errors=errors,
            warnings=warnings,
            manifest=manifest,
            artwork=artwork,
            files=files,
            revision=rev_hash.hexdigest()[:16],
        )
        return record, dirty

    def scan_all(self) -> list[GameRecord]:
        """Scan every game directory under ``data_dir``."""
        cache = _load_hash_cache(self._hash_cache_path)
        dirty = False
        records: list[GameRecord] = []
        if not self.data_dir.is_dir():
            return records
        for child in sorted(self.data_dir.iterdir(), key=lambda p: p.name.lower()):
            if child.name.startswith(".") or not child.is_dir():
                continue
            if not is_valid_slug(child.name):
                records.append(
                    GameRecord(
                        id=child.name,
                        folder=child,
                        valid=False,
                        errors=[f"invalid folder name {child.name!r} (use lowercase a-z, 0-9, -, _, .)"],
                    )
                )
                continue
            rec, updated = self.inspect_game(child.name, hash_cache=cache)
            dirty = dirty or updated
            records.append(rec)
        if dirty:
            _save_hash_cache(self._hash_cache_path, cache)
        return records
