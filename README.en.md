# FamilyParcel · Family Pickup-Code Aggregator

> Aggregate pickup codes from Taobao, Pinduoduo and JD into one place. See what's waiting, whose it is, and where it's stored at a glance.
> Single-port deployment: frontend, admin panel and API served together. Built-in permissions, group isolation, notifications and assisted verification.

[中文](README.md) · [Deployment Guide](docs/DEPLOY.md) · [Features](docs/FEATURES.md) · [Credits](docs/CREDITS.md)

---

## What it is

In many households, pickup codes are scattered across everyone's phones — one parent uses Taobao, another JD, the kids use Pinduoduo — so picking up a parcel means hunting for "where did that code go". FamilyParcel solves this:

- **Automatic collection**: headless browsers log into store accounts on your server and periodically fetch waiting parcels and pickup codes;
- **Unified board**: one shared board showing pickup code, item, platform, storage location (e.g. Cainiao station, locker, guard desk) and status;
- **Group isolation**: split data by family group so nothing leaks between groups, or stay ungrouped with a private space;
- **Proactive notifications**: new arrivals, long-pending pickups and family notes pushed through each person's own configured channels;
- **QR + assisted verification**: when a slider / SMS / voice challenge appears, watch the collector's browser live in the frontend and complete it yourself.

Current version: **4.7.3**. Designed for a home NAS, soft router, or any always-on Linux host.

---

## Features at a glance

| Area | Capabilities |
| --- | --- |
| Pickup board | Multi-platform aggregation, search, pagination, freshness flags, storage-location detection, status flow (in transit / out for delivery / arrived / picked) |
| Store integration | Taobao / Pinduoduo / JD; QR login, cookie import, assisted verification; members self-manage their own bindings |
| Access control | Admin / Leader / Member roles; controlled registration, invite codes, login throttling, CAPTCHA and optional slider |
| Groups & privacy | Multiple groups per user; group & personal invites; private pickup codes; keep data on leaving, full account deletion |
| Notes & notify | Group notes with per-user read state, search and bulk hide; six channels (Bark / Email / Telegram / WeCom / DingTalk / Webhook) with per-channel tests |
| Personalization | Avatars (configurable storage path; fnOS accepts the real NAS path), personal settings, notification preferences; source installs can change the port in admin, single-image / fnOS installs use the host mapping |
| Operations | SQLAlchemy multi-DB (SQLite / PostgreSQL / MySQL / MariaDB / SQL Server / Oracle), health checks, permission self-check, DB migration tool |

See the [Features guide](docs/FEATURES.md) for the full list.

---

## Quick start

Two ways to deploy: **just want it running? Use Option A (single image, recommended)**. **Need to change scrapers or an external database? Use Option B (from source)**. Full details: [Deployment Guide](docs/DEPLOY.md).

### Option A: GHCR single image (easiest, recommended)

The image `ghcr.io/727944507/familyparcel:latest` bundles the API + collector in one container for amd64 / arm64, with Chromium included. Tokens are generated and paired on first boot — **no cloning and no manual secret setup**.

**A1. Plain Docker command**

```bash
# Optional: pull first (docker run also pulls automatically)
docker pull ghcr.io/727944507/familyparcel:latest

docker run -d --name familyparcel \
  --restart unless-stopped \
  -e TZ=Asia/Shanghai \
  -p 8793:8793 \
  -v familyparcel-data:/app/data \
  ghcr.io/727944507/familyparcel:latest
```

- `-p 8793:8793`: host port : container port (container always uses 8793). Change the left side, e.g. `-p 8888:8793`; add `-e FP_EXTERNAL_PORT=8888` so the admin panel shows the same access port (the fnOS package injects it automatically);
- `-v familyparcel-data:/app/data`: named volume for the database, config, login states, QR codes, logs and avatars — data survives container removal;
- `--restart unless-stopped`: start on boot and restart on failure; `TZ` affects the collection schedule and log timestamps.

**A2. Docker Compose (recommended for long-running installs)**

Create `docker-compose.yml`:

```yaml
services:
  familyparcel:
    image: ghcr.io/727944507/familyparcel:latest
    container_name: familyparcel
    restart: unless-stopped
    ports:
      - "8793:8793"          # change the left side for another host port
    volumes:
      - ./data:/app/data     # all persistent data
    environment:
      - TZ=Asia/Shanghai
      - FP_EXTERNAL_PORT=8793   # match the host port; shown in the admin panel
```

Or download the matching file from the repo:

```bash
curl -O https://raw.githubusercontent.com/727944507/FamilyParcel/main/docker-compose.image.yml
docker compose -f docker-compose.image.yml up -d
```

```bash
docker compose ps                            # status
docker compose logs -f                       # logs
docker compose pull && docker compose up -d  # upgrade the image
docker compose down                          # stop/remove container, keep ./data
```

**First access and default login**

- Frontend `http://<YOUR_IP>:8793/`, admin panel `http://<YOUR_IP>:8793/admin/`; use the new host port if you changed `-p`;
- In single-image / fnOS installs the admin "Server Port" card is read-only: it shows the external access port and the fixed internal port 8793. Change the host port via `-p`, or in fnOS via "Settings → Access Port" (the system checks port availability);
- Default user `admin`, default password `admin`. **The first frontend login forces a password change (at least 6 characters); use the new password for the admin panel**;
- Add family members in the admin panel with roles (Admin / Leader / Member). Each member binds Taobao / Pinduoduo / JD under frontend "Platform Accounts" — QR login, cookie import or assisted verification; configure and test notification channels under "Personal Settings → Notifications";
- Health check: `curl http://<YOUR_IP>:8793/health` should return `{"version":"4.7.3", ...}`. Binding triggers an immediate scrape, then collection runs every 15 minutes.

> Bridge networking is enough for the single image; collector port 8791 is internal-only — never expose it publicly. For backup, upgrade/rollback and FAQ see the [Deployment Guide](docs/DEPLOY.md).

### Option B: From source (for customization)

For tweaking scrapers, using an external database, or running the two containers separately.

### Requirements

- Docker and Docker Compose
- An always-on Linux host (Synology / fnOS / QNAP NAS all work)
- At least 2 GB free memory (the collector browser is memory-hungry)

### Three steps

```bash
git clone <YOUR_REPO_URL>.git
cd FamilyParcel

# 1. Initialize: generate random tokens, prepare config and directories
sh init.sh

# 2. Start
docker compose up -d

# 3. Open
#    Frontend http://<YOUR_IP>:8793/
#    Admin    http://<YOUR_IP>:8793/admin/
```

Log into the admin panel with `admin / admin` on first boot, **then change the default password immediately**.

> The collector image (Playwright) downloads Chromium on first start — allow a few minutes. Logs are under `dump/`.

For directory permissions, database switching and FAQ, see the [Deployment guide](docs/DEPLOY.md).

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
│   ├── tests/                  #   Unit tests (70+)
│   ├── run.sh                  #   Container entrypoint
│   └── requirements.txt
├── frontend/                   # React frontend (with built dist/)
├── admin-frontend/             # React admin (with built dist/)
├── hub/                        # Collector (Playwright scraping + parsers)
│   ├── run_scrapers.py         #   Scheduler + assisted-view API
│   ├── scrapers.py             #   Per-platform scrapers
│   ├── parsers/                #   Pickup-code / location parsers
│   └── alerting.py             #   Push notifications
└── docs/                       # Deployment, features, credits
```

The modules are fully separated and talk over HTTP; login state is kept in the HttpOnly cookie `fp_sid`.

---

## Development

```bash
# Backend tests
cd backend && python -m unittest discover -s tests -q

# Frontend
cd frontend && npm install && npm run dev
cd frontend && npm run build

# Admin (assets are served under /admin/)
cd admin-frontend && npm install && npm run dev
cd admin-frontend && npm run build
```

The UIs use same-origin API paths by default; set `VITE_API_BASE` when developing against a separate backend.

---

## Security notes

- Config tokens are randomly generated at deploy time (`init.sh` for source deploys, the image entrypoint for the single image); the repo only ships placeholder templates;
- Login supports image CAPTCHA and an optional slider, with login-failure throttling;
- QR links are tokenized and path-traversal safe, and the assisted view only shows your own account's browser;
- Notification channels are hardened against SSRF and email header injection;
- The collector port is for internal container use only — don't expose it to the internet.

This project is intended for private, home use. Store pages change over time; parsing rules are centralized in `hub/parsers/` and can be tuned from real page dumps. Please respect each platform's terms of service and avoid commercial or high-frequency scraping.

---

## Credits

Major open-source components and their sources are listed in [Credits](docs/CREDITS.md). Core business logic (permissions, groups, dedup, state machine, notifications, parsers) is original to this project.

## License

[MIT](LICENSE)
