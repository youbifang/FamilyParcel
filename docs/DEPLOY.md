# Deployment Guide (English)

## 1. Requirements

| Item | Requirement |
| --- | --- |
| Docker | 20.10+ with Docker Compose v2 |
| Host | Always-on Linux (Synology / fnOS / QNAP / any server) |
| Memory | ≥ 2 GB free (collector Chromium is memory-hungry) |
| Disk | ≥ 2 GB (Playwright browsers + runtime data) |
| Ports | 8793 (API/UI) and 8791 (collector, internal) must be free |

> The collector uses **host networking** and binds port 8791 on the host. Use it on a home LAN only — never expose 8791 to the internet.

## 2. Prebuilt image (recommended, single container)

A **single image** is published on GHCR: the API and collector run as two processes in one container, tokens are paired automatically, for amd64 and arm64. Ideal if you just want to run it without touching code.

```bash
docker run -d --name familyparcel \
  -p 8793:8793 \
  -v familyparcel-data:/app/data \
  ghcr.io/727944507/familyparcel:latest
```

Equivalent Compose (save as `docker-compose.yml`, then `docker compose up -d`):

```yaml
services:
  familyparcel:
    image: ghcr.io/727944507/familyparcel:latest
    container_name: familyparcel
    restart: unless-stopped
    ports:
      - "8793:8793"
    volumes:
      - ./data:/app/data
    environment:
      - TZ=Asia/Shanghai
```

Notes:

- **Persistence**: the database, config, collector login state, QR codes, logs and avatars all live in `/app/data` — mount one volume and data survives recreation.
- **No token setup**: the entrypoint generates and pairs the hub token and QR token on first boot, writing them into the in-volume config. Existing config is never overwritten.
- **Ports**: the container always listens on 8793 internally (collector 8791 is internal-only). To change the external port, edit the left side of `-p`, e.g. `-p 8888:8793`.
- **Network**: bridge networking is fine — no host network needed, and 8791 never occupies a host port.
- **Self-healing**: supervisor manages both processes and restarts either one if it crashes. Check logs with `docker logs familyparcel`.

Open `http://<YOUR_IP>:8793/` (admin at `/admin/`), default `admin / admin` — **change the password immediately**. The collector image already bundles Chromium; after binding an account it collects roughly every 15 minutes.

> To tweak scrapers, use an external database, or run the two containers separately, use the "From source" method below.

---

## 3. Get the code and initialize

```bash
git clone <YOUR_REPO_URL>.git
cd FamilyParcel
sh init.sh
```

`init.sh` does three things:

1. Generates two random tokens into `config.json` and `config.hub.json` (the API↔collector shared secret and the QR-link token);
2. Copies from `*.example.json` if a config is missing — existing configs are never overwritten;
3. Creates runtime directories: `data/`, `state/`, `state/qr/`, `dump/`, `backend/avatars/`.

Adjust `config.json` before starting if needed:

```json
{
  "platforms": ["pdd", "taobao", "jd"],
  "interval_min": 15,
  "qr": { "base": "" }
}
```

## 4. Start

```bash
docker compose up -d
docker compose ps
```

The collector downloads Chromium on first launch — allow a few minutes. Watch progress:

```bash
tail -f dump/run.log
```

Ready when `启动 run_scrapers` appears and health checks pass:

```bash
curl http://127.0.0.1:8793/health    # {"version":"4.7.2", ...}
curl http://127.0.0.1:8791/health    # {"ok": true}
```

## 5. First-time setup

1. Admin panel `http://<IP>:8793/admin/`, log in with `admin / admin`, **change the password immediately**;
2. Add family members under "Members", assign roles (Admin / Leader / Member) and groups;
3. Each member binds Taobao / Pinduoduo / JD from the frontend "Platform Accounts" — QR login, and use "Assisted verification" for challenges;
4. If QR login keeps failing, import a Cookie copied from a logged-in browser session;
5. Configure Bark / Email / Telegram / WeCom / DingTalk / Webhook under "Personal Settings → Notifications" and verify with the per-channel test button.

## 6. Directories and permissions

Compose mounts these directories — make sure the Docker user can read/write them:

| Host dir | Purpose |
| --- | --- |
| `data/` | SQLite DB, server port config |
| `state/` | Per-platform login states, QR images |
| `dump/` | Logs, raw page dumps (troubleshooting) |
| `backend/avatars/` | Uploaded avatars |
| `frontend/dist/` | Frontend assets (read-only mount) |
| `admin-frontend/dist/` | Admin assets (read-only mount) |

If logs show `[permission] ... not writable`, grant read/write on the directory and restart the `familyparcel-hub` container. The admin "Permission Check" page pinpoints issues.

## 7. Changing the server port

Use admin "Overview → Server Port". The system validates range and availability, writes `data/server.port`, and restarts the container on the new port.

## 8. Switching database (optional)

SQLite is the zero-config default. To use another database:

1. Uncomment `FP_DATABASE_URL` in `parcel-api.environment` in `docker-compose.yml` and fill in the connection string;
2. Drivers are already in `backend/requirements.txt` (psycopg / pymysql / pymssql / oracledb);
3. Migrate existing data:

```bash
cd backend
python -m app.migrate_db --from data/hub.sqlite --to 'postgresql://fp:<password>@<db-host>:5432/familyparcel' --dry-run
# Remove --dry-run once satisfied
```

Supports SQLite / PostgreSQL / MySQL / MariaDB / SQL Server / Oracle with dialect-agnostic schema and migrations.

## 9. Updates

```bash
git pull
docker compose down
docker compose up -d
```

Config and data live in mounted directories and survive updates.

## 10. FAQ

**Admin page blank / JS 404**
Admin assets resolve under `/admin/assets/...`. Confirm `admin-frontend/dist/` is built and mounted, then hard-refresh (Ctrl+F5).

**Stuck at "Connecting to collector view…"**
Check `dump/run.log`. Verify the collector container is healthy and 8791 reachable. Views use CDP screenshots with a fallback; failures report a reason.

**No data after scanning QR**
Binding triggers an immediate scrape; afterwards it runs every `interval_min`. If login expired, re-bind or import a Cookie.

**Notifications not arriving**
Use the per-channel test button under "Personal Settings → Notifications". For Bark, enter only `https://api.day.app/<your-key>` — no `/title/body` suffix.

**Forgot admin password**
Passwords in `data/hub.sqlite` are salted PBKDF2 hashes and cannot be reversed. Create a new admin via an invite code, or reset with a developer script.

---

See the [Features guide](FEATURES.md) for details.
