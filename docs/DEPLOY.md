# Deployment Guide (English)

FamilyParcel offers three deployment methods. Start with this comparison table to pick the right one:

| Method | Best for | Difficulty | Container port | Host port | Collector 8791 |
| --- | --- | --- | --- | --- | --- |
| [fnOS App Center](#2-fnos-app-center-installation) | fnOS NAS users | ⭐ easiest | 8793 | 8794 default (wizard-configurable) | internal only |
| [Docker single image](#3-docker-single-image-deployment-recommended) | Linux / Synology / QNAP | ⭐⭐ | 8793 | 8793 default (configurable) | internal only |
| [From source](#4-from-source) | custom scrapers / external DB | ⭐⭐⭐ | 8793 | 8793 (admin-configurable) | host (LAN only) |

> In every method, **the default login is `admin / admin`, and the first login forces a password change** (min. 6 characters). See [Section 7](#7-default-login--first-access).

---

## 1. Requirements

| Item | Requirement |
| --- | --- |
| Docker | 20.10+ with Docker Compose v2 (needed for source installs) |
| Host | Always-on Linux (fnOS / Synology / QNAP / plain server), x86-64 or ARM64 |
| Memory | ≥ 2 GB available (the Chromium collector is memory-hungry) |
| Disk | ≥ 4 GB available (image ~2.9 GB + runtime data) |
| Ports | 8793 (API/pages) must be free; 8791 only bound to host for source installs |
| Network | Host can reach `ghcr.io` to pull the image; scraping needs access to store sites |

> Single-image and App Center installs use bridge networking, so 8791 stays internal. Source installs use host networking and bind 8791 on the host — LAN only, never expose it publicly.

---

## 2. fnOS App Center installation

### 2.1 Install from the App Center (easiest)

1. Open the fnOS desktop → **App Center**;
2. Search for "**家庭取件码共享**" (Family Pickup-Code Sharing) and click Install;
3. In the wizard, set the "Access Port": default **8794**. The container always uses 8793 internally, so **do not enter 8793**; if the port is occupied, fnOS checks and prompts you to pick another;
4. Confirm to start installation.

### 2.2 Manual install with the signed package

Download `familyparcel.fpk` from [GitHub Releases](https://github.com/727944507/FamilyParcel/releases/tag/v4.8.1) (signed with the fnOS developer certificate):

1. App Center → "Manual / Local install" at the top right;
2. Select the downloaded `familyparcel.fpk`;
3. Set the access port in the wizard (default 8794) and confirm.

### 2.3 Installation time (important)

The image `ghcr.io/727944507/familyparcel:latest` is ~**2.9 GB** (bundles Playwright and Chromium / Firefox / WebKit), so the first install pulls it from GHCR:

- **First install takes about 5–10 minutes**; the progress bar lingering at **55%** is the App Center waiting for the image download and Compose project creation — **not a freeze, do not cancel or reinstall**;
- Reinstalls with a cached image take 1–3 minutes;
- Measured: file copy to container creation took ~6 minutes; an install with a cached image took ~52 seconds.

### 2.4 Access after installation

- Frontend: `http://<NAS_IP>:<your_port>/`, e.g. `http://192.168.1.10:8794/`;
- Admin: `http://<NAS_IP>:<port>/admin/`, or click "Admin" at the top right after logging in as admin (works on mobile browsers too);
- Log in with `admin / admin` and **change the password immediately**.

### 2.5 Data and uninstall

App data lives at the real NAS path `/vol2/@appdata/familyparcel` (the volume number may be `/vol1`, `/vol3`, etc. on your machine):

| Subdir/file | Content |
| --- | --- |
| `hub.sqlite` | Core data: users, groups, pickup codes, notes |
| `config.hub.json` / `config.json` | API and collector config (tokens auto-generated) |
| `state/` | Per-platform login states and QR codes |
| `dump/` | Runtime logs and page dumps |
| `avatars/` | User avatars |

**On uninstall** the wizard offers two options:

- **Keep data (recommended, default)**: removes only the app and containers, keeps the data directory intact — reinstalling restores everything;
- **Delete all data**: removes the data directory too — **back up first**.

> Always choose **Keep data** when upgrading, switching packages or troubleshooting. The avatar storage path can be set in admin "Settings → Avatar Storage" to the real NAS path `/vol2/@appdata/familyparcel/avatars`, which the system maps to `/app/data/avatars` in the container.

---

## 3. Docker single image deployment (recommended)

The GHCR single image `ghcr.io/727944507/familyparcel:latest` runs API (8793) and collector (8791, internal) in one container via supervisor, for `linux/amd64` and `linux/arm64`. Chromium is included; tokens are generated and paired on first boot — **no `init.sh`, no manual secrets**.

Image package page: <https://github.com/users/727944507/packages/container/package/familyparcel>

### 3.1 Plain Docker command (docker run)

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

Parameters:

| Parameter | Meaning |
| --- | --- |
| `-p 8793:8793` | Host port : container port. Container port is fixed at 8793; change only the left side, e.g. `-p 8888:8793` |
| `-v familyparcel-data:/app/data` | Named volume for database, config, login states, QR codes, logs and avatars — data survives container removal |
| `--restart unless-stopped` | Start on boot, restart on failure |
| `-e TZ=Asia/Shanghai` | Timezone, affects collection schedule and log timestamps |
| `-e FP_EXTERNAL_PORT=8793` | Optional; set to the host port if changed, so the admin "Server Port" card shows a consistent access URL |

To use a host directory instead of a named volume, replace `-v familyparcel-data:/app/data` with `-v /vol1/1000/familyparcel-data:/app/data` (must be writable).

Check status and logs:

```bash
docker ps --filter name=familyparcel
docker logs -f familyparcel
curl http://127.0.0.1:8793/health    # {"version":"4.8.1", ...}
```

### 3.2 Docker Compose (recommended for long-running installs)

Create `docker-compose.yml` (a matching `docker-compose.image.yml` is in the repo):

```yaml
services:
  familyparcel:
    image: ghcr.io/727944507/familyparcel:latest
    container_name: familyparcel
    restart: unless-stopped
    ports:
      - "8793:8793"          # left side is the host port; change to 8888 if needed
    volumes:
      - ./data:/app/data     # all data and config
    environment:
      - TZ=Asia/Shanghai
      - FP_EXTERNAL_PORT=8793   # match the host port; shown in the admin panel
```

One-line download and start:

```bash
curl -O https://raw.githubusercontent.com/727944507/FamilyParcel/main/docker-compose.image.yml
docker compose -f docker-compose.image.yml up -d
```

If you created your own `docker-compose.yml`:

```bash
docker compose up -d                         # create and start
docker compose ps                            # status
docker compose logs -f                       # logs
docker compose pull && docker compose up -d  # pull new image and recreate
docker compose down                          # stop and remove container, keep ./data
```

> Bridge networking is enough for the single image; 8791 won't bind a host port. Only the source-install containers below need host networking and port 8791.

### 3.3 First login and default account

1. Open `http://<YOUR_IP>:8793/` (phone or PC on the same LAN), admin at `http://<YOUR_IP>:8793/admin/`;
2. **Default user: `admin`; default password: `admin`.** The first frontend login forces a "Change default password" dialog: enter old password `admin` plus a new one (min. 6 characters). Afterwards use the new password for the admin panel too. Change it before sharing with family;
3. Add family accounts in admin "Members" (or use invite codes), assign roles (Admin / Leader / Member) and groups; new users have no group and get a private space;
4. Members bind Taobao / Pinduoduo / JD under frontend "Platform Accounts": QR login; for slider / SMS challenges use "Assisted verification" to complete them yourself in the live view; if QR keeps failing, use "Cookie import";
5. Under "Personal Settings → Notifications" configure Bark / Email / Telegram / WeCom / DingTalk / Webhook and click each channel's "Test" button;
6. Binding triggers an immediate scrape, then collection every 15 minutes; results appear on the board.

### 3.4 Data, backup and upgrade

All mutable data is under `/app/data` (the `familyparcel-data` volume or compose's `./data`):

| Path | Content |
| --- | --- |
| `config.hub.json` | API config (communication and QR tokens, auto-generated on first boot) |
| `config.json` | Collector config (paired token, platforms and interval) |
| `hub.sqlite` | Core data: users, groups, pickup codes, notes (SQLite by default) |
| `state/` | Per-platform login states and QR codes |
| `dump/` | Runtime logs, page dumps (for troubleshooting) |
| `avatars/` | User avatars |

Backup (stop the container first to avoid partial writes):

```bash
# docker run / named volume
docker stop familyparcel
docker run --rm -v familyparcel-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/familyparcel-backup.tgz -C /data .
docker start familyparcel

# compose / bind mount: just compress ./data
tar czf familyparcel-backup.tgz -C ./data .
```

Upgrade:

```bash
# docker run
docker pull ghcr.io/727944507/familyparcel:latest
docker stop familyparcel && docker rm familyparcel
# rerun the same docker run command from 3.1 (same volume name, data kept)

# compose
docker compose pull && docker compose up -d
```

Config and data are in the volume, so recreating the container won't lose anything. To roll back, use an older image tag (e.g. `:main` or a historical digest).

Uninstall (**deletes data — back up first**):

```bash
docker rm -f familyparcel
docker volume rm familyparcel-data    # for compose, just remove ./data
```

---

## 4. From source

For custom scrapers, an external database, or two separate containers.

### 4.1 Get the code and initialize

```bash
git clone https://github.com/727944507/FamilyParcel.git
cd FamilyParcel
sh init.sh
```

`init.sh` does three things:

1. Generates two random tokens into `config.json` and `config.hub.json` (API↔collector communication key and QR access key);
2. Copies `*.example.json` if config files are missing; existing files are never overwritten;
3. Creates runtime directories: `data/`, `state/`, `state/qr/`, `dump/`, `backend/avatars/`.

Adjust `config.json` before starting if needed:

```json
{
  "platforms": ["pdd", "taobao", "jd"],
  "interval_min": 15,          // collection interval in minutes
  "qr": { "base": "" }         // QR external URL prefix; empty means same-origin /qr/
}
```

### 4.2 Start

```bash
docker compose up -d
docker compose ps
```

The collector downloads Chromium on first start — allow a few minutes. Watch progress:

```bash
tail -f dump/run.log
```

Ready when you see `run_scrapers started` and both health checks pass:

```bash
curl http://127.0.0.1:8793/health    # {"version":"4.8.1", ...}
curl http://127.0.0.1:8791/health    # {"ok": true}
```

### 4.3 First-time configuration

1. Frontend `http://<IP>:8793/`: log in with `admin / admin` and change the password immediately; admin at `http://<IP>:8793/admin/`;
2. Add family accounts in "Members", assign roles (Admin / Leader / Member) and groups;
3. Members bind Taobao / Pinduoduo / JD under "Platform Accounts" — QR login, "Assisted verification" for challenges;
4. If QR keeps failing, use "Cookie import" with a cookie exported from a logged-in browser;
5. Under "Personal Settings → Notifications" configure the six channels and click "Test" on each.

### 4.4 Directories and permissions

compose mounts these directories; ensure the Docker user can read/write them:

| Host dir | Purpose |
| --- | --- |
| `data/` | SQLite database, server port config |
| `state/` | Login states and QR codes |
| `dump/` | Runtime logs and page dumps |
| `backend/avatars/` | Uploaded avatars |
| `frontend/dist/` | Frontend static assets (read-only mount) |
| `admin-frontend/dist/` | Admin static assets (read-only mount) |

If logs show `[permission] ... not writable`, grant write access and restart. The admin "Permission Self-check" page pinpoints the issue.

---

## 5. Changing the server port

**Single image / App Center (recommended)**: the container always listens on 8793; the external port is set by host mapping. The admin "Overview → Server Port" card is read-only, showing the real external port and internal 8793 — editing it there has no effect:

- Docker: `docker run -p <external>:8793 ...`, or change the left side of `"external:8793"` in compose; set `FP_EXTERNAL_PORT=<external>` too so the admin panel matches;
- App Center: App Center → the app → "Settings → Access Port". fnOS checks availability on install/config change and blocks startup if occupied; default external port is 8794.

**From source (host network)**: the admin "Overview → Server Port" page can change the bind port. The system validates range and availability, writes `data/server.port` and restarts the service. Access with the new port afterwards.

---

## 6. Switching the database (optional)

SQLite is the zero-config default. To use another database:

1. In `docker-compose.yml`, uncomment `FP_DATABASE_URL` under `parcel-api.environment` and fill in the connection string;
2. Install the driver (included in `backend/requirements.txt`: psycopg / pymysql / pymssql / oracledb);
3. Migrate existing data:

```bash
cd backend
python -m app.migrate_db --from data/hub.sqlite --to 'postgresql://fp:<password>@<db_host>:5432/familyparcel' --dry-run
# remove --dry-run when satisfied
```

Supported: SQLite / PostgreSQL / MySQL / MariaDB / SQL Server / Oracle. Schema and migrations are dialect-independent.

---

## 7. Default login & first access

| Item | Value |
| --- | --- |
| Default username | `admin` |
| Default password | `admin` |
| First login | Frontend forces a password change (min. 6 chars): old password `admin` + new one |
| Admin login | Use the new password at `/admin/`, or click "Admin" at the top right of the frontend |
| Multiple users | Added by admin, or self-registered with an invite code; regular members start ungrouped in a private space |
| Forgot password | Hash can't be reversed but can be reset — see "Forgot the admin password" below |

> ⚠️ `admin/admin` is public — **change it on first login**. For a shared family, give each person their own account and control visibility via groups and private pickup codes.

---

## 8. Updates

- App Center: App Center → the app → Update; or install a newer signed package manually (**Keep data**);
- Docker single image: `docker compose pull && docker compose up -d`;
- From source:

```bash
git pull
docker compose down
docker compose up -d
```

Config and data live in mounted directories and survive updates. Version history: `CHANGELOG` in `backend/app/core.py`.

---

## 9. Backup & restore recommendations

- **Back up regularly** `hub.sqlite` (core data) and `config.hub.json` (login states/tokens), ideally together with `state/` and `avatars/`;
- Single image: back up the `/app/data` volume (command in [3.4](#34-data-backup-and-upgrade));
- fnOS: copy the `/vol2/@appdata/familyparcel` directory;
- To restore, stop the service, put the backup back in place, then start. Never overwrite the database file while the app is running.

---

## 10. FAQ

**Admin panel blank / JS 404**
Admin assets are at `/admin/assets/...`. Confirm `admin-frontend/dist/` is built and mounted, then hard-refresh (Ctrl+F5).

**Stuck at "Connecting to collector view…"**
Check `dump/run.log`, confirm the collector is healthy and 8791 reachable. The view uses CDP screenshots and reports a reason on failure.

**No data after QR scan**
Binding triggers an immediate scrape, then every `interval_min` minutes; if login expires, rebind or import a cookie.

**Notifications not arriving**
Use the per-channel "Test" button in "Personal Settings → Notifications". Bark URL should be only `https://api.day.app/<YourKey>` without `/title/body`.

**fnOS install stuck at 55%**
The image is ~2.9 GB and the first pull is slow; lingering at 55% for minutes is normal — don't cancel or reinstall. See [2.3](#23-installation-time-important).

**Forgot the admin password**
It's a PBKDF2 salted hash (can't be reversed) but can be reset. In the single-image container (replace `NEW_PASSWORD` with your password, min. 6 chars):

```bash
docker exec -it familyparcel python3 - <<'PY'
import hashlib, secrets, sqlite3
pw = 'NEW_PASSWORD'
salt = secrets.token_hex(16)
h = hashlib.pbkdf2_hmac('sha256', pw.encode(), bytes.fromhex(salt), 180000).hex()
con = sqlite3.connect('/app/data/hub.sqlite')
con.execute('UPDATE users SET pass_hash=?, salt=?, must_change=1 WHERE id=?', (h, salt, 'admin'))
con.commit(); con.close()
print('admin password reset; you will be forced to change it on next login')
PY
```

For source installs, run the same script against the local `data/hub.sqlite`. On fnOS, if `docker exec` isn't available, stop the app and edit the database via the file manager, or contact the maintainer for a reset tool. Log in with the new password and change it again.

**Avatar upload fails**
In single-image / fnOS installs, the avatar storage path should be `/app/data/avatars` inside the container, or the real NAS path (e.g. `/vol2/@appdata/familyparcel/avatars`); old source-install paths like `/vol1/1000/FamilyParcel/data/avatars` don't exist in the container and will fail.

---

For full feature detail see the [Features guide](FEATURES.md).
