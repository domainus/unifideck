# Unifideck - Unified Game Library for Steam Deck, Steam Machine & Desktop Steam

A Decky Loader and Millennium v3 plugin (forked from [mubaraknumann/unifideck](https://github.com/mubaraknumann/unifideck)) that brings together Steam, Epic Games Store, GOG, Amazon Games, Ubisoft Connect, Battle.net, EA App, GameVault, itch.io, **DLsite**, **JAST USA**, and Xbox Cloud Gaming in a single library experience — plus **iroh peer-to-peer save syncing** across SteamOS, desktop Linux, and macOS.

![License](https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg)
![Platform](https://img.shields.io/badge/platform-SteamOS%20%7C%20Linux%20%7C%20macOS-orange.svg)
![Downloads](https://img.shields.io/github/downloads/domainus/unifideck/total.svg?label=downloads&color=brightgreen)

## Table of Contents

- [Features](#features)
- [Fork Additions](#fork-additions)
- [Screenshots](#screenshots)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
  - [Steam Deck / Steam Machine (Decky Loader)](#steam-deck--steam-machine-decky-loader)
  - [Desktop Steam on Linux & macOS (Millennium v3)](#desktop-steam-on-linux--macos-millennium-v3)
  - [Headless iroh Seed Server (TrueNAS / Docker)](#headless-iroh-seed-server-truenas--docker)
- [Getting Started](#getting-started)
- [Documentation](#documentation)
- [Known Limitations](#known-limitations)
- [Troubleshooting](#troubleshooting)
- [Languages](#languages)
- [Building](#building)
- [Tech Stack](#tech-stack)
- [Credits](#credits)
- [Support](#support)
- [License](#license)
- [Author](#author)
- [Disclaimer](#disclaimer)

## Features

Unifideck brings your games from other stores into Steam, so they show up in your library and play just like Steam games — same Play button, same Gaming Mode (or Desktop Steam via Millennium), same controller-friendly feel. No juggling separate launchers.

- **All your games in one place** — Your Epic, GOG, Amazon, Ubisoft, Battle.net, EA, GameVault, itch.io, DLsite, JAST USA, and Xbox titles sit right alongside your Steam library, in tabs you can browse like any other.
- **Install and play like a Steam game** — Press Install, watch the progress, then press Play — all from the game's page, exactly the way Steam games work.
- **Install games wherever you like** — Internal storage, an SD card, or a folder you pick yourself.
- **Proton handled for you** — Most Windows games just work; Unifideck sets up a recent GE-Proton automatically, including Japanese locale (`ja_JP.UTF-8`) detection and RGSS/RPG Maker compatibility for DLsite and JAST USA titles.
- **Cover art and real game info** — Cover images, icons, Metacritic scores, and Steam Deck compatibility ratings, so your non-Steam games look like they belong.
- **Cloud & P2P saves across every store** — Native cloud saves for Epic, GOG, and EA, plus **iroh peer-to-peer save syncing** for all stores and opt-in native Steam games that lack Steam Cloud.
- **Built-in self-updater** — Checks [domainus/unifideck Releases](https://github.com/domainus/unifideck/releases) directly from QAM Settings for one-click Decky updates.

## Fork Additions

This fork (`domainus/unifideck`) adds the following capabilities on top of upstream Unifideck:

### DLsite & JAST USA Store Support

- **Library sync, cover artwork, and one-click install/uninstall** for both DLsite (`play.dlsite.com`) and JAST USA (`app.jaststore.com`) over strict verified TLS.
- **Smart filtering**: JAST USA automatically filters out Steam 18+ patches and add-on DLC entries (`*_dlc`, `*_r18dlc`, `*_patch`, `[Steam]` titles), and picks the newest build while preserving multi-part installer sets; itch.io excludes non-games and mobile-only (`.ipa`/`.aab`/Android/iOS) builds.
- **Japanese visual novel & RPG Maker hardening**: ASCII-safe install folder names, CP932/Shift-JIS ZIP filename decoding with Zip Slip protection, automatic `ja_JP.UTF-8` locale injection for RGSS/Wolf RPG/Kirikiri/BGI/Yu-Ris/Artemis/Majiro engines (override via `UNIFIDECK_JA_LOCALE=0|1`), RGSS GDI `no3d` compatibility, Xalia overlay suppression, NSIS direct extraction & post-installer `.exe` promotion, and Gaming Mode serial-key / session-expiry toast notifications.

### Installation and recovery

- **Local ZIPs.** Select an uninstalled DLsite or JAST USA library game, choose **Install → Import local ZIP**, then select its archive and destination. Use the ZIP for that exact game. Unifideck checks the format and launch target but cannot confirm the identity of an arbitrary ZIP. Keep the original until installation completes.
- **Interrupted installs.** Retry the same download to reuse partial data when the server supports range requests. For a fresh single-ZIP install on the same filesystem as staging, Unifideck checks each extracted file against the ZIP size and CRC before skipping it. Changing archives, crossing filesystems or using another archive format can require a fresh extraction.
- **Dependencies.** On Linux, eligible Proton games can request RPG Maker runtimes and Winetricks packages for Visual C++, legacy DirectX, .NET or Japanese fonts. Review the proposed packages and terms before accepting. Run **Repair dependencies** from the installed game row to check again.
- **Launch diagnostics.** Open **Downloads → Installed → Launch diagnostics** for the most recent failure in the launch history window and the last clean Proton exit. Paired devices can share the Proton version and recognized fixes on request. Viewing a shared profile leaves local settings unchanged.
- **Save backups.** Before an update, repair or uninstall, Unifideck copies detected saves to `~/.local/share/unifideck/save_backups/<store>/<game_id>/` (or under `$XDG_DATA_HOME`). It keeps five snapshots per game, including pre-sync backups. If a copy fails, the operation stops. If no saves are detected, it proceeds without a snapshot. To restore, close the game, keep a separate copy of the current saves, then copy the desired snapshot’s contents back into the game's save folder.

### Peer-to-Peer Save Sync (`iroh`)

- **Encrypted QUIC + BLAKE3 sync** powered by a bundled static Rust helper (`bin/unifideck-iroh`, built with `iroh`, `iroh-blobs`, `iroh-docs`, and `iroh-gossip`).
- **All stores + opt-in native Steam games**: Syncs saves across every Unifideck store (or fallback-only for stores without vendor cloud saves), plus any manually tracked native Steam games that lack Steam Cloud (with exit auto-push, idle background pull, pre-pull safety backups, and conflict handling).
- **Per-game controls in Steam UI**: Open **`P2P Save Sync…`** / **`Cloud / P2P Saves…`** from any game's Gear menu (right above _Properties…_) or click the **`P2P SAVES`** status row under a tracked Steam game's Play bar to toggle tracking, pick/reset save folders (starting inside `compatdata/<appid>/pfx`), or manually Pull/Push.
- **Gamepad-friendly QAM pairing**: Pair devices in **Settings → P2P Save Sync (iroh)** using **LAN Auto-Discovery + 6-Digit PIN**, a **Phone/Browser QR companion page**, or an iroh pairing ticket.
- **Always-on headless seed server**: Run `deploy/iroh-seed/` on TrueNAS SCALE or any Docker host so sleeping handhelds can push before sleep and other devices can pull anytime.

### Desktop Steam Support (Millennium v3)

- **Works outside Game Mode on Linux (e.g. Bazzite) and macOS (Apple Silicon)**: Runs the exact same Unifideck Python backend as a local loopback daemon (`unifideck-daemon`, managed by `systemd --user` on Linux or `launchd` on macOS) bridged to Steam Desktop via a thin Millennium v3 Lua plugin and Decky UI/API shims (`millennium/`).
- **100% compatible with Decky Loader**: Shares the same store plugins, RPC surface, configuration format, and iroh P2P save sync group with your Steam Deck and Steam Machine.

## Screenshots

### Unified Game Library

<img width="1920" height="1080" alt="Screenshot_20260109_123258" src="https://github.com/user-attachments/assets/58aafad6-5c54-475d-a309-c44f77895b72" />

### Game Details

![20260104022821_1](https://github.com/user-attachments/assets/afc0922e-aace-4d47-925e-1bc7f1e48140)

## Prerequisites

- **Steam Deck / Steam Machine**: **Decky Loader** must be installed ([Decky Loader Installation Guide](https://github.com/SteamDeckHomebrew/decky-loader)).
- **Desktop Linux / macOS**: **[Millennium v3](https://steambrew.app/)** installed for Steam Desktop.
- **Microsoft Edge** is required for store sign-in and Xbox Cloud Gaming on SteamOS/Linux. If it is missing, Unifideck will prompt you to install it.
- All other store CLIs and helper tooling (including `bin/unifideck-iroh`) are bundled with the plugin.

## Installation

### Steam Deck / Steam Machine (Decky Loader)

1. Download the latest `unifideck.prod.v*.zip` from the [Releases](https://github.com/domainus/unifideck/releases) page.
2. Open **Quick Access Menu** (three dots button).
3. Navigate to **Decky** -> **Settings** (gear icon).
4. Enable **Developer Mode** if it is not already enabled.
5. Click **Install Plugin from ZIP** and select the downloaded ZIP file.
6. Future updates can be installed directly from **Unifideck → Settings → Update**.

If an update gets stuck on `installing plugin`, uninstall the current Unifideck plugin and install the latest ZIP again.

### Desktop Steam on Linux & macOS (Millennium v3)

```bash
pnpm install
npm run build:millennium
# On macOS Apple Silicon, also build the native iroh helper first:
# (cd tools/unifideck-iroh && cargo build --release)
bash millennium/install.sh
```

`millennium/install.sh` installs the isolated Python runtime, store CLIs, Millennium plugin (`~/.local/share/millennium/plugins/unifideck` on Linux or `~/Library/Application Support/Millennium/plugins/unifideck` on macOS), and starts `unifideck-daemon` (`systemd --user` or `launchd`). Restart Steam and open **Millennium Sidebar → Unifideck**.

### Headless iroh Seed Server (TrueNAS / Docker)

See [deploy/iroh-seed/README.md](deploy/iroh-seed/README.md) to run an always-on Docker container that pins encrypted save blobs 24/7 and exposes 6-digit PIN pairing on port `9877`.

## Getting Started

1. Open **Unifideck** (Quick Access Menu on Decky, or Millennium Sidebar on Desktop Steam).
2. Connect the stores you want to use (Epic, GOG, Amazon, Ubisoft, Battle.net, EA, itch.io, DLsite, JAST USA, GameVault, Microsoft).
3. Set your default install location if you want internal storage, SD card, or a custom path.
4. Run **Sync Libraries** or **Force Sync**.
5. Restart Steam when prompted so new shortcuts and artwork are applied.
6. Optionally enable **P2P Save Sync (iroh)** in Settings and pair your devices (or headless seed server) via 6-digit PIN, QR code, or ticket.
7. For Ubisoft titles purchased through Epic, complete the one-time account link at [epicgames.com/id/link/ubisoft](https://epicgames.com/id/link/ubisoft).

Installed games are playable immediately after install. The Steam restart is still needed after sync or cleanup so the library refreshes fully.

## Documentation

**User guides**

- **[FAQ](docs/faq.md)** - Common issues, workarounds, and version-specific fixes collected from releases, code comments, and GitHub issues.
- **[Launch Options](docs/launch-options.md)** - Environment-variable tweaks, what's supported, and what's planned.
- **[Proton Compatibility](docs/proton-compatibility.md)** - Choosing a Proton version and troubleshooting/quick fixes.
- **[Cloud Saves](docs/cloud-saves.md)** - How Epic/GOG/EA cloud sync works, conflict handling, and custom save paths.
- **[Headless iroh Seed Server](deploy/iroh-seed/README.md)** - Running a 24/7 Docker/TrueNAS seed peer for iroh P2P save sync.
- **[Microsoft / xCloud](docs/microsoft-xcloud.md)** - Xbox Game Pass and cloud-streaming integration.
- **[GameVault Setup](docs/gamevault-setup.md)** - Connecting your own GameVault server, or a local folder of game archives.

**Developer / reference**

- **[Architecture & Build](docs/architecture.md)** - The layered backend, EventBus, RPC mixins, and build flow.
- **[Ubisoft Store Spec](docs/ubisoft-store-spec.md)** - How the Ubisoft Connect integration works end to end.
- **[UI Injection](docs/ui-injection.md)** & **[Steam UI Patching Reference](docs/STEAM_UI_PATCHING_REFERENCE.md)** - How Unifideck patches Steam's React UI.
- **[CONTRIBUTING](CONTRIBUTING.md)** - PR process and contribution guidelines.

## Known Limitations

- Unifideck replaces Steam's default **All Games**, **Installed**, and **Great on Deck** tabs, so some sort and filter behavior is not preserved.
- With **[TabMaster](https://github.com/Tormak9970/TabMaster)** installed, Unifideck skips custom tab injection and relies on `[Unifideck]` collections instead.
- Steam still needs a restart after sync or cleanup so new shortcuts and artwork fully apply.
- Xbox Cloud Gaming support is **streaming-only** and depends on **Microsoft Edge**.
- Vendor cloud saves cover **Epic**, **GOG**, and **EA** (game-level support varies); for all other stores and non-Steam-Cloud Steam games, enable **P2P Save Sync (iroh)**.
- Pure P2P iroh sync requires at least two peers online together unless you also pair an always-on headless seed peer (`deploy/iroh-seed/`).
- Some titles still need manual Proton experimentation or store-specific workarounds.
- **Proton version and launch options are configured through Steam's native shortcut Properties** (Compatibility tab / Launch Options field) — there is no in-plugin picker. Wrapper-style launch options and LSFG are **not yet wired up**; see the [Launch Options guide](docs/launch-options.md).
- Not every game has SteamGridDB artwork or complete metadata.
- For **Ubisoft**, choose your Proton version **before** installing. Changing Proton after install can invalidate the prefix and force a reinstall. See the [Ubisoft store spec](docs/ubisoft-store-spec.md) for details.

## Troubleshooting

For a longer list of release-specific problems and fixes, see the **[FAQ](docs/faq.md)**.

### Install Stuck on `installing plugin`

Uninstall the current plugin and install the latest ZIP again.

### Games or Artwork Do Not Appear After Sync

Run **Force Sync** if needed, then restart Steam when prompted so shortcuts and artwork are reloaded.

### Epic Login Shows a Blank Page or `Pretty Print`

Sign into Epic in a regular browser first, accept any pending legal updates, then retry in Unifideck.

### A Game Will Not Install or Launch

Check available storage, make sure the store account is still connected, and inspect `~/.local/share/unifideck/launcher.log`.

### Microsoft / xCloud Will Not Open

Install Microsoft Edge when prompted. After the first successful Microsoft sign-in, you may still need to click **Play via Cloud** once inside the xCloud home screen to finish OAuth.

### Ubisoft Titles from Epic Hang on Login or Ask for a Key

Make sure your Epic and Ubisoft accounts are linked at [epicgames.com/id/link/ubisoft](https://epicgames.com/id/link/ubisoft). If problems continue, clear `~/.local/share/unifideck/chromium-auth`, `~/.local/share/unifideck/ubisoft_installer_cache`, and the Ubisoft prefixes under `~/.local/share/unifideck/prefixes/`, then try again.

### Logs

The easiest way to get logs is **Settings -> Capture Logs** in the Unifideck Quick Access panel. One tap collects every log and state file, adds a report describing your device and where everything lives, and writes a single zip to your **Downloads** folder. Attach that file to your bug report. It never contains your passwords, store login tokens, or browser cookies.

Individual locations, if you need them directly:

- **Decky/backend log** - `~/homebrew/logs/Unifideck/` (one file per plugin session)
- **Millennium daemon log** - `~/.local/share/unifideck/logs/daemon.log`
- **iroh P2P daemon log** - `~/.local/share/unifideck/iroh/daemon.log`
- **Per-launch logs** - `~/.local/share/unifideck/launches/<id>.log` (plugin side) and `<id>.game.log` (Proton/game output)
- **Library sync activity** - `~/.local/share/unifideck/sync_activity.log`
- **Edge/browser sign-in log** - `~/.local/share/unifideck/edge-auth.log`

## Languages

Unifideck ships with 16 locales: English (US), Arabic (Saudi Arabia), German, Spanish, French, Italian, Japanese, Korean, Dutch, Polish, Brazilian Portuguese, Russian, Turkish, Ukrainian, Simplified Chinese, and Traditional Chinese.

To add a new language, create a JSON file in `src/i18n/locales/` using `en-US.json` as the template and wire it into the language selector.

## Building

To build the plugin from source:

1. Install dependencies: `pnpm install`
2. Build a Decky release ZIP: `./build-plugin.sh prod` — produces a versioned plugin ZIP (`unifideck.prod.vX.Y.Z.zip`) in `out/`.
3. Build the Millennium v3 desktop bundle: `npm run build:millennium` (install with `bash millennium/install.sh`).
4. Build the Rust `unifideck-iroh` helper: `cd tools/unifideck-iroh && cargo build --release` (or build the static Linux musl binary + seed container via `docker compose -f deploy/iroh-seed/compose.yaml build`).

Common flows (`build-plugin.sh`):

- `./build-plugin.sh prod install` - build, install into Decky, and restart it.
- `./build-plugin.sh dev` / `./build-plugin.sh dev install` - development build (build number auto-incremented).
- `./build-plugin.sh dev quick-install` - fast rsync of backend/config to the live install, no full repackage (run `pnpm run build` first if you changed the frontend).
- `pnpm run build` / `pnpm run watch` - Decky frontend bundle only.

**Tests & checks:** `npm run test:all` (backend + frontend), `npm run test:backend`, `npm run test:coverage`, `npm run typecheck`, `npm run lint`, `cd tools/unifideck-iroh && cargo test`.

## Tech Stack

- **Frontend** - React, TypeScript, Rollup, `@decky/api`, `@decky/ui`, Millennium v3 shims, `i18next`
- **Backend** - Python, Decky Loader RPC, Millennium v3 Lua bridge + loopback `unifideck-daemon`, layered architecture with EventBus and dependency injection, CDP-based auth and browser helpers
- **P2P Save Sync** - Rust (`unifideck-iroh`) built on `iroh`, `iroh-blobs`, `iroh-docs`, and `iroh-gossip`
- **Store tooling** - legendary, gogdl, nile, comet, maxima-cli, butler, cabextract, winetricks, umu-launcher
- **Services and data** - SteamGridDB, Epic/GOG/Amazon/EA/Microsoft/itch.io/DLsite/JAST USA APIs, self-hosted GameVault servers, Microsoft Edge, Metacritic, compatibility metadata

## Credits

This fork builds directly on **[mubaraknumann/unifideck](https://github.com/mubaraknumann/unifideck)** and a lot of open source work and community help.

- **Platform and UI** - [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader), [Millennium](https://steambrew.app/), `@decky/api`, `@decky/ui`, and the SteamDeckHomebrew community
- **P2P networking** - [iroh](https://iroh.computer/) (`iroh`, `iroh-blobs`, `iroh-docs`, `iroh-gossip`)
- **Store and runtime tooling** - [legendary](https://github.com/derrod/legendary), gogdl, [nile](https://github.com/imLinguin/nile), [comet](https://github.com/imLinguin/comet), [Maxima](https://github.com/ArmchairDevelopers/Maxima), [winetricks](https://github.com/Winetricks/winetricks), [umu-launcher](https://github.com/Open-Wine-Components/umu-launcher), [butler](https://github.com/itchio/butler), [ungoogled-chromium](https://github.com/ungoogled-software/ungoogled-chromium), and [SteamGridDB](https://www.steamgriddb.com/)
- **Reference projects and patterns** - [TabMaster](https://github.com/Tormak9970/TabMaster), [SteamGridDB Decky](https://github.com/SteamGridDB/decky-steamgriddb), [ProtonDB Decky](https://github.com/OMGDuke/protondb-decky), [Heroic Games Launcher](https://github.com/Heroic-Games-Launcher/HeroicGamesLauncher), and [Junk-Store](https://github.com/ebenbruyns/junkstore)
- **Special thanks** - Upstream author Numan Mubarak (`mubaraknumann`) and all upstream contributors: @src893, @xXJSONDeruloXx, @moi952, @Lazer-zx5, @buddax2, @Grails125, @clach04, @kevbenjam, @kmturley, @FreudsCAT, @frank460699, @matheussilva421, @stm85, @EricwanAR, @HSNEM, @uglierwan, @HoLuLuLu, @kergoth, @fesper-s, @zavaro, @mazillka, DeckWizard, sufi0511, \_badbug, lutianxing, mmmtimmah, u/EnTei7K, u/IN50MNIAC, derrod, opsidao, tall_dumb_guy, reactivefuture, and the Discord testers.

## Support

To support the upstream Unifideck project:

- [Become a GitHub Sponsor](https://github.com/sponsors/mubaraknumann)
- [Buy me a coffee on Ko-fi](https://ko-fi.com/mubaraknumann)
- [Join the Discord](https://discord.gg/s9KVK2jRnp)

## License

GNU General Public License v3.0 or later - see [LICENSE](./LICENSE) for details.

## Author

- Upstream author: Numan Mubarak (numanmuabrak@protonmail.com)
- Fork maintainer: [@domainus](https://github.com/domainus)

## Disclaimer

This is an unofficial third-party tool. It is not affiliated with Valve, Epic Games, CD Projekt / GOG, Amazon, Ubisoft, Blizzard Entertainment, Electronic Arts, GameVault, itch corp, DLsite / EISYS, JAST USA, or Microsoft.
