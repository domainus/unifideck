# Unifideck Self-Hosted Store

Lightweight, zero-database, folder-backed game store for freeware and store-less titles.

## Directory layout

Each game lives in its own folder under `STORE_DATA_DIR` (default `/data/games`):

```text
/data/games/<slug>/
  game.json                 # Required manifest (title + description required)
  cover.{png,jpg,webp}      # Required portrait cover art
  grid_wide.{png,jpg,webp}  # Optional landscape grid art
  hero.{png,jpg,webp}       # Optional widescreen hero banner
  logo.png                  # Optional transparent PNG logo
  icon.{png,jpg,webp}       # Optional square icon
  files/                    # Required: one or more downloadable archives
    my-game-v1.0.zip
```

Incomplete folders are hidden from `GET /api/v1/catalog` and listed with exact field-level errors in `GET /api/v1/validation` and the Web UI (`/`).

## Agent-first HTTP API

- `GET /healthz` — health and valid/invalid counts
- `GET /api/v1/info` — store name, version, and auth mode
- `GET /api/v1/schema` — JSON Schema for `game.json` and layout rules
- `GET /api/v1/catalog` — published (valid) games with artwork URLs, file SHA-256 hashes, and revision tokens
- `GET /api/v1/validation` — all games partitioned into `valid` and `invalid` with error lists
- `PUT /api/v1/games/<slug>` — create or update `game.json` (`?strict=true` returns HTTP 422 if incomplete)
- `POST /api/v1/games/<slug>/artwork/<kind>` — upload `cover|grid_wide|hero|logo|icon` via multipart, raw image bytes, or `{"url": "https://..."}`
- `PUT /api/v1/games/<slug>/files/<filename>` — stream-upload a game archive (suitable for multi-GB files)
- `GET /api/v1/games/<slug>/files/<filename>` — resumable HTTP `Range` download
