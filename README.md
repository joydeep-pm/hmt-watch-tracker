# HMT Watch Tracker

A free, open, self-hosted **HMT Watches restock monitor** for **Windows, macOS, and Linux** — with custom watchlists, HTTP/HTTPS/SOCKS5 proxy rotation (or direct local IP), live catalog discovery, and instant alerts via Telegram, Discord, ntfy.sh, generic webhooks, and browser notifications.

---

## Quick Start

### macOS / Linux
```bash
chmod +x start.sh
./start.sh
```

### Windows
Double-click `start.bat` (or run it in PowerShell / Command Prompt).

### Manual (any OS with Python 3.10+)
```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

The dashboard opens automatically at **`http://127.0.0.1:8765`**.

### Docker (24/7 Raspberry Pi / NAS / VPS)
```bash
docker compose up -d --build
```
Your watchlist, history, proxies, and alert settings persist inside `./data/tracker.db`.

---

## Running on a Phone

### Android (directly on your phone via Termux)
Install **Termux** from F-Droid (avoid the outdated Play Store version), then run:
```bash
pkg update && pkg install python git -y
git clone https://github.com/joydeep-pm/hmt-watch-tracker.git
cd hmt-watch-tracker
pip install -r requirements.txt
termux-wake-lock
python run.py --no-browser
```
Open **`http://127.0.0.1:8765`** in Chrome and tap **Menu → Add to Home screen** to use it like an app. Set Termux battery usage to **Unrestricted** so Android doesn't pause it in the background. Pair with **Telegram** or **ntfy.sh** alerts so restocks ping your notification shade immediately.

### Android & iPhone (always-on, zero battery drain)
iOS doesn't allow Python apps to run reliably 24/7 in the background. The best phone experience on both Android and iPhone is:
1. Run this app on any always-on machine (PC, laptop, Raspberry Pi, Oracle/GCP free VM, or Docker host) using `--host 0.0.0.0`.
2. Add **Telegram Bot** or **ntfy.sh** in **Alerts & Channels** for instant mobile push notifications with a direct buy link.
3. Open the dashboard URL in your phone browser and **Add to Home Screen** (PWA enabled).

### Zero-Device Option (GitHub Actions — No PC, No Pi, No Termux)
Run checks automatically in the cloud and get instant restock pings straight to your phone using [`watchlist.json`](watchlist.json) and [`.github/workflows/hmt_tracker.yml`](.github/workflows/hmt_tracker.yml).

1. **Add notification Secrets** in your GitHub repo (**Settings → Secrets and variables → Actions → Secrets**):
   - **Telegram:** `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`
   - **Discord:** `DISCORD_WEBHOOK_URL`
   - **ntfy.sh (mobile push):** `NTFY_TOPIC` (and optional `NTFY_SERVER`, `NTFY_TOKEN`)
   - **Generic Webhook:** `GENERIC_WEBHOOK_URL` (and optional `GENERIC_WEBHOOK_AUTH`)
   - **Optional Proxy:** `HMT_PROXY_URL` (`http://user:pass@host:port`, `socks5://...`, or `host:port:user:pass`)
2. **Edit [`watchlist.json`](watchlist.json)** right from the GitHub app/web UI to add or remove watch URLs and adjust `listing_first`, `active_hours_ist` (default `09:00–22:00 IST`), or `cooldown_minutes`.
3. **Test manually** under **Actions → HMT Watch Tracker → Run workflow**:
   - Run `test-notification` to confirm your phone receives a ping.
   - Run `dry-run` to inspect stock status in the job summary without changing state.
   - Run `scan` once to initialize the `tracker-state` branch.
4. **Enable automatic scheduling** (continuous **Loop Mode** — checks every ~30s inside each 8.5-min run, fired every 10 min during `09:00–22:00 IST`):
   - Go to **Settings → Secrets and variables → Actions → Variables** and create `HMT_SCHEDULE_ENABLED` = `true` (set to `false` anytime to pause).
   - *Billing note:* Standard GitHub Actions runners are free on public repositories; on private repositories, check your monthly included minutes before enabling frequent schedules.

*Local CLI / Termux / VPS continuous loop (lowest latency from India):*
```bash
python cloud_scan.py scan --interval 25 --duration 0
```

---

## Features

- **Custom Watchlist** — Add any `hmtwatches.in` product URL (or pick from verified popular Kohinoor & Tareeq presets). Tracks MRP, price drops, availability history ticks, latency, and per-watch check intervals.
- **False-Positive Protection** — `hmtwatches.in` embeds a hidden dummy `Product Quick View` modal (with a fake `Add To Cart` button) in every page footer even when a watch is sold out. The parser strips headers, footers, modals, and related products before checking real stock controls.
- **Proxy Server & IP Routing** — Switch between:
  - **Direct (Local IP)**
  - **Round-Robin**
  - **Random Pool**
  - **Smart Failover** (prefers fastest healthy proxy)
  - Supports `http://`, `https://`, `socks5://`, `host:port`, and `host:port:user:pass` bulk imports.
  - Per-watch proxy override and one-click exit IP & latency testing.
- **Instant Multi-Channel Alerts**:
  - **Telegram Bot** (with built-in **Detect Chat ID** helper)
  - **Discord Webhook** (color-coded embeds)
  - **ntfy.sh Push** (instant mobile push notifications)
  - **Generic Webhook** (JSON POST for WhatsApp gateways, Slack, Home Assistant, etc.)
  - **Browser Desktop Notifications & Double Chime Sound**
  - Includes **Quiet Hours (IST)** and a **Simulate Restock** button to test your setup instantly.
- **Live Catalog Scanner** — Scan listing pages like Premium Watches, Men's, Women's, or Newly Listed to discover and add watches in one click.
- **Backup & Restore** — Export/import your entire watchlist as JSON.

---

## Packaging as a Native Executable (Optional)

You can compile a standalone executable on Windows (`.exe`), macOS, or Linux using PyInstaller:

```bash
pip install pyinstaller
pyinstaller --onefile --name hmt-watch-tracker --add-data "static:static" run.py
```
*(On Windows PowerShell/CMD use `--add-data "static;static"`.)*

---

## Testing

```bash
pip install -r requirements-dev.txt
pytest -q
```

---

## Responsible Polling Tips

- Keep the default poll interval around **120–300 seconds** with **random jitter (20%+)** so you don't overwhelm `hmtwatches.in` or get rate-limited.
- This project is an independent local tool and is not affiliated with HMT Limited.
