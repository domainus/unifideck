# Unifideck Headless iroh Save-Sync Seed Server (TrueNAS / Docker)

Runs `unifideck-iroh seed` 24/7 so SteamOS and Linux devices can push saves before going to sleep and pull them on another device later — even when no two gaming devices are awake at the same time.

## Quick Start on TrueNAS SCALE

```bash
mkdir -p /mnt/Apps/configs/unifideck-iroh
docker compose -f deploy/iroh-seed/compose.yaml up -d --build
```

On first start, the seed node creates a new `iroh-docs` save namespace and writes its pairing credentials (mode `0600`) to:

```
/mnt/Apps/configs/unifideck-iroh/pairing-ticket.txt
/mnt/Apps/configs/unifideck-iroh/pairing-pin.txt
```

Pair each device from **Unifideck Settings → P2P Save Sync (iroh)** using either **Pair via PIN** (host `<truenas-ip>`, port `9877`, and the 6-digit PIN from `pairing-pin.txt`) or **Join with Pairing Ticket** (using `pairing-ticket.txt`).

## Health Check

```bash
curl -s http://127.0.0.1:9876/status
```
