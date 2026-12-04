# FamilyParcel · Family Pickup-Code Aggregator

> Aggregate pickup codes from Taobao, Pinduoduo and JD into one board. See what's waiting, whose it is, and where it's stored at a glance.
> Single-port deployment: frontend, admin panel and API served together. Built-in three-tier permissions, group isolation, multi-channel notifications and assisted verification.

[中文](README.md) · [Deployment Guide](docs/DEPLOY.md) · [Features](docs/FEATURES.md) · [Credits](docs/CREDITS.md)

---

## Contents

- [What it is](#what-it-is)
- [Default login (read this first)](#default-login-read-this-first)
- [Features at a glance](#features-at-a-glance)
- [Installation](#installation)
  - [Option A: fnOS App Center](#option-a-fnos-app-center-recommended-for-fnos-users)
  - [Option B: Docker single image](#option-b-docker-single-image-recommended-for-linux--nas)
  - [Option C: From source](#option-c-from-source-for-custom-scrapers-or-external-databases)
- [First-time setup](#first-time-setup)
- [Project layout](#project-layout)
- [FAQ](#faq)
- [Development & tests](#development--tests)
- [Security notes](#security-notes)

Current version: **4.8.1**. Designed for a home NAS (fnOS / Synology / QNAP), a soft router, or any always-on Linux host.

---

## What it is

In many households, pickup codes are scattered across everyone's phones — one parent uses Taobao, another JD, the kids use Pinduoduo — so picking up a parcel means hunting for "where did that code go". FamilyParcel solves this:

- **Automatic collection**: headless browsers (Playwright + Chromium) log into store accounts on your server and fetch waiting parcels and codes every **15 minutes**, with an immediate scrape right after binding;
- **Unified board**: one shared board showing pickup code, item, platform, storage location (Cainiao station / locker / guard desk / supermarket…) and status, refreshed near-real-time (silent update every 6 seconds);
- **Group isolation**: split data by family group so nothing leaks between groups; a user can join multiple groups or stay ungrouped in a private space;
- **Proactive notifications**: new arrivals, long-pending pickups, family notes, join requests and more, pushed through each person's own channels (Bark / Email / Telegram / WeCom / DingTalk / Webhook), deduplicated so each event notifies once;
- **QR + assisted verification**: when a slider / SMS / voice challenge appears, watch the collector's browser live in the frontend and complete it yourself — no technical config needed.

> Scrapers for Kuaishou / Douyin / Dewu remain in the repo but are disabled by default: their page structures and anti-bot measures are not yet mature.

---

## Default login (read this first)

**The most frequently asked question — read this section before anything else.**

| Item | Value |
| --- | --- |
| Default username | `admin` |
| Default password | `admin` |
| First login | **The first frontend login forces a password change** (min. 6 characters): enter old password `admin` plus a new one |
| Admin panel login | After changing the password, log into the admin panel with the **new password** (the frontend session is not shared) |
| Frontend URL | `http://<YOUR_IP>:<PORT>/`, e.g. `http://192.168.1.10:8793/` |
| Admin URL | `http://<YOUR_IP>:<PORT>/admin/`, or click "Admin" at the top right after login |
| Port | Docker default **8793**; fnOS App Center default **8794** (the container always uses 8793 internally) |

> ⚠️ **Security note**: `admin/admin` is a public default. **Change the password first** before letting family members or other devices on the LAN use it. If you forget it, see [Deployment Guide → FAQ](docs/DEPLOY.md#10-faq) to reset.

---

## Features at a glance

| Area | Capabilities |
| --- | --- |
| Pickup board | Multi-platform aggregation, `hub_key` dedup, status flow (in transit / out for delivery / arrived / picked), freshness flags, storage-location detection, search & pagination, manual entry, private codes, unread badges, 6-second near-real-time refresh |
| Store integration | Taobao / Pinduoduo / JD; QR login, cookie import and assisted verification; members self-manage bindings; unbinding clears login state but keeps history |
| Access control | Admin (global) / Leader (group) / Member (personal); controlled registration, invite codes, login throttling, image CAPTCHA and optional slider |
| Groups & privacy | Multiple groups per user, private space without a group, two-way confirmed invites (group & personal codes), leader transfer, member view/remove, keep data on leaving, full account deletion |
| Notes | Group notes (single or @all), avatar bubbles, per-user read state, search & pagination, bulk hide, push on new notes |
| Notifications | Six channels (Bark / Email / Telegram / WeCom / DingTalk / Webhook), per-user config and per-channel tests, 9 event types, dedup by event+user, quiet hours |
| Personalization | Avatar upload (configurable storage path; fnOS accepts the real NAS path), personal settings, notification preferences |
| Operations | GHCR multi-arch single image (amd64/arm64), health checks, permission self-check, SQLAlchemy multi-DB (SQLite/PostgreSQL/MySQL/MariaDB/SQL Server/Oracle), cross-DB migration tool |

See the [Features guide](docs/FEATURES.md) for the full detail of every feature.

---

## Installation

Pick one of three ways. **Just want it running? Use A or B. Need custom scrapers or an external database? Use C.**

### Option A: fnOS App Center (recommended for fnOS users)

Published on the fnOS App Center — search for "**家庭取件码共享**" (Family Pickup-Code Sharing) and install; or install the signed `familyparcel.fpk` from this project manually.

1. fnOS desktop → **App Center** → search "家庭取件码共享" → Install;
2. The wizard asks for an access port; default **8794** (8793 is reserved for the container — do not use 8793). If occupied, the system prompts you to pick another;
3. The image is ~2.9 GB, so **first install takes about 5–10 minutes**. The progress bar lingering at 55% is normal — do not cancel or reinstall. Reinstalls with a cached image take 1–3 minutes;
4. Open `http://<NAS_IP>:8794/`, log in with `admin / admin` and **change the password immediately**.

> On uninstall, the wizard offers "Keep data (recommended)" or "Delete all data" — always choose **Keep data** when upgrading or reinstalling.

The signed package is on [GitHub Releases](https://github.com/727944507/FamilyParcel/releases/tag/v4.8.1) as `familyparcel.fpk`; import it via "Manual / Local install" in the App Center. Full steps: [Deployment Guide](docs/DEPLOY.md#2-fnos-app-center-installation).

### Option B: Docker single image (recommended for Linux / NAS)

The GHCR single image `ghcr.io/727944507/familyparcel:latest` bundles API + collector in one container for `linux/amd64` and `linux/arm64`, with Chromium included. Tokens are generated and paired on first boot — **no cloning, no manual secret setup**.

**B1. One-liner (docker run)**

```bash
docker run -d --name familyparcel \
  --restart unless-stopped \
  -e TZ=Asia/Shanghai \
  -p 8793:8793 \
  -v familyparcel-data:/app/data \
  ghcr.io/727944507/familyparcel:latest
```

**B2. Docker Compose (recommended for long-running installs)**

```bash
curl -O https://raw.githubusercontent.com/727944507/FamilyParcel/main/docker-compose.image.yml
docker compose -f docker-compose.image.yml up -d
```

Or create `docker-compose.yml`:

```yaml
services:
  familyparcel:
    image: ghcr.io/727944507/familyparcel:latest
    container_name: familyparcel
    restart: unless-stopped
    ports:
      - "8793:8793"          # left side is the host port; change to e.g. 8888
    volumes:
      - ./data:/app/data     # all persistent data
    environment:
      - TZ=Asia/Shanghai
      - FP_EXTERNAL_PORT=8793   # match the host port; shown in the admin panel
```

```bash
docker compose ps                            # status
docker compose logs -f                       # logs
docker compose pull && docker compose up -d  # upgrade
docker compose down                          # stop, keep data
```

- Change host port: edit the left side of `-p` (e.g. `-p 8888:8793`) and set `FP_EXTERNAL_PORT=8888`; **the container port 8793 is fixed — don't change the right side**;
- Data: the volume / `./data` holds the database, config, login states, QR codes, logs and avatars — data survives container removal;
- Collector port 8791 is internal-only — **never expose it to the internet**;
- Health check: `curl http://<YOUR_IP>:8793/health` should return `{"version":"4.8.1", ...}`.

Full parameter table, backup and rollback: [Deployment Guide](docs/DEPLOY.md#3-docker-single-image-deployment-recommended).

### Option C: From source (for custom scrapers or external databases)

```bash
git clone https://github.com/727944507/FamilyParcel.git
cd FamilyParcel
sh init.sh                 # generate tokens, prepare config and directories
docker compose up -d       # start API + collector containers
```

Frontend `http://<YOUR_IP>:8793/`, admin `http://<YOUR_IP>:8793/admin/`; first login `admin / admin`, then change the password. Source installs use host networking (collector 8791 listens on the host — LAN only, don't expose publicly), and the admin "Server Port" page can change the bind port.

Details: [Deployment Guide](docs/DEPLOY.md#4-from-source).

---

## First-time setup

After installation, follow this order to get running in 5 minutes:

1. **Change password**: log into the frontend with `admin / admin` → forced change (≥6 chars) → log into the admin panel with the new password;
2. **Add members**: admin "Members" → add family accounts, assign roles (Admin / Leader / Member) and groups; or let members self-join with an invite code;
3. **Bind accounts**: members bind Taobao / Pinduoduo / JD under frontend "Platform Accounts" — QR login recommended; for slider/SMS use "Assisted verification" and complete it yourself; if QR keeps failing use "Cookie import";
4. **Configure notifications**: "Personal Settings → Notifications" → fill Bark / Email / Telegram / WeCom / DingTalk / Webhook and click "Test" on each;
5. **See results**: binding triggers an immediate scrape, then every 15 minutes; view results on the pickup board and leave notes for family members.

---

## Project layout

```
FamilyParcel/
├── Dockerfile                  # Single image (API + collector, amd64/arm64)
├── docker/                     # Image startup scripts (entrypoint / supervisor)
├── docker-compose.image.yml    # Single-image deploy (docker pull and run, recommended)
├── docker-compose.yml          # Source deploy: two services (API + collector, host network)
├── init.sh                     # Source-deploy init (tokens / directories)
├── config.example.json         # Collector config template
├── config.hub.example.json     # API config template
├── backend/                    # FastAPI backend (serves both UIs on one port)
│   ├── app/                    #   HTTP layer, core logic, auth, notify, DB layer
│   ├── tests/                  #   Unit tests (96)
│   ├── run.sh                  #   Container entrypoint
│   └── requirements.txt
├── frontend/                   # React frontend (with built dist/)
├── admin-frontend/             # React admin (with built dist/)
├── hub/                        # Collector (Playwright scraping + parsers)
│   ├── run_scrapers.py         #   Scheduler + assisted-view API
│   ├── scrapers.py             #   Per-platform scrapers
│   ├── parsers/                #   Pickup-code / location parsers
│   └── alerting.py             #   Push notifications
├── fnos-familyparcel/          # fnOS app package source and signed .fpk
└── docs/                       # Deployment, features, credits
```

The UIs and collector talk over HTTP; login state is kept in the HttpOnly cookie `fp_sid`.

---

## FAQ

**Default username/password?** `admin / admin`, forced change on first login — see [Default login](#default-login-read-this-first).

**Admin panel blank / JS 404?** Admin assets are at `/admin/assets/...`. Confirm `admin-frontend/dist/` is built and mounted, then hard-refresh (Ctrl+F5).

**Stuck at "Connecting to collector view…"?** Check `dump/run.log`, confirm the collector is healthy and 8791 reachable. The view uses CDP screenshots and reports a reason on failure.

**No data after QR scan?** Binding triggers an immediate scrape, then every 15 minutes; if login expires, rebind or import a cookie.

**Notifications not arriving?** Use the per-channel "Test" button in "Personal Settings → Notifications". Bark URL should be only `https://api.day.app/<YourKey>` without `/title/body`.

**Forgot the admin password?** PBKDF2 salted hash can't be reversed but can be reset — see [Deployment Guide → FAQ](docs/DEPLOY.md#10-faq).

More: [Deployment Guide → FAQ](docs/DEPLOY.md#10-faq).

---

## Development & tests

```bash
# Backend tests (96)
cd backend && python -m unittest discover -s tests -q

# Frontend
cd frontend && npm install && npm run dev
cd frontend && npm run build

# Admin (assets served under /admin/)
cd admin-frontend && npm install && npm run dev
cd admin-frontend && npm run build
```

The UIs use same-origin API paths by default; set `VITE_API_BASE` when developing against a separate backend. Version history is in the `CHANGELOG` constant of `backend/app/core.py`.

---

## Security notes

- Config tokens are randomly generated at deploy time (`init.sh` for source, the image entrypoint for the single image); the repo only ships placeholder templates;
- Login supports image CAPTCHA and an optional slider, with login-failure throttling;
- QR links are tokenized and path-traversal safe, and the assisted view only shows your own account's browser;
- Notification channels are hardened against SSRF and email header injection;
- The collector port is internal-only — don't expose it to the internet;
- **The default `admin/admin` account must be changed on first login**.

This project is intended for private, home use. Store pages change over time; parsing rules are centralized in `hub/parsers/` and can be tuned from real page dumps. Please respect each platform's terms of service and avoid commercial or high-frequency scraping.

---

## Credits & License

Major open-source components and their sources are listed in [Credits](docs/CREDITS.md). Core business logic (permissions, groups, dedup, state machine, notifications, parsers) is original to this project.

[MIT](LICENSE)
