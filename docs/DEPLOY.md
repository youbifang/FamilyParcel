# Deployment Guide (English)

## 1. Requirements

| Item | Requirement |
| --- | --- |
| Docker | 20.10+ with Docker Compose v2 |
| Host | Always-on Linux (Synology / fnOS / QNAP / any server) |
| Memory | ≥ 2 GB free (collector Chromium is memory-hungry) |
| Disk | ≥ 2 GB (Playwright browsers + runtime data) |
| Ports | 8793 (API/UI) must be free; 8791 only needed for "From source" |

> The **single image** in section 2 uses bridge networking: 8791 is internal to the container and never binds a host port. Only the "From source" method from section 3 uses host networking and exposes 8791 on the host. Keep it on a home LAN — never expose 8791 to the internet.

## 2. Single image (recommended: docker pull and run)

GHCR publishes a **single image** `ghcr.io/727944507/familyparcel:latest`: supervisor runs the API (8793) and collector (8791, internal only) in one container, for `linux/amd64` and `linux/arm64` (works directly on ARM NAS models from fnOS / Synology). Chromium is bundled; tokens are generated and paired on first boot — **no `init.sh` and no manual secrets**.

Package page: <https://github.com/users/727944507/packages/container/package/familyparcel>

### 2.1 Plain Docker command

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

| Option | Meaning |
| --- | --- |
| `-p 8793:8793` | host port : container port. The container always uses 8793; change the left side, e.g. `-p 8888:8793` |
| `-v familyparcel-data:/app/data` | named volume for the database, config, login states, QR codes, logs and avatars — data survives container removal |
| `--restart unless-stopped` | start on boot and restart on failure |
| `-e TZ=Asia/Shanghai` | timezone for the collection schedule and log timestamps |

To use a host directory instead of a named volume, replace `-v familyparcel-data:/app/data` with `-v /vol1/1000/familyparcel-data:/app/data` (directory must be writable).

Check status and logs:

```bash
docker ps --filter name=familyparcel
docker logs -f familyparcel
curl http://127.0.0.1:8793/health    # {"version":"4.7.9", ...}
```

### 2.2 Docker Compose (recommended for long-running installs)

Create `docker-compose.yml` (the repo ships an identical `docker-compose.image.yml`):

```yaml
services:
  familyparcel:
    image: ghcr.io/727944507/familyparcel:latest
    container_name: familyparcel
    restart: unless-stopped
    ports:
      - "8793:8793"          # left side is the external port, e.g. 8888
    volumes:
      - ./data:/app/data     # all data and config
    environment:
      - TZ=Asia/Shanghai
```

Download the ready-made file and start:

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
docker compose down                          # stop/remove container, keep ./data
```

> Bridge networking is enough for the single image — no host network needed, and 8791 never occupies a host port. The two-container "From source" method below does need host networking and port 8791.

### 2.3 First login and default account

1. Open `http://<YOUR_IP>:8793/` (any device on the same LAN). The admin panel is `http://<YOUR_IP>:8793/admin/`.
2. **Default user: `admin`; default password: `admin`.** The first frontend login forces a "change default password" form — enter `admin` as the old password and a new one (at least 6 characters). Use the new password for the admin panel. Change it before giving access to family members.
3. Add family accounts or invite codes under admin "Members", with roles (Admin / Leader / Member) and groups. New registrations start ungrouped and can use their own private space.
4. Each member binds Taobao / Pinduoduo / JD under frontend "Platform Accounts": QR login; use "Assisted verification" for slider / SMS / voice challenges by watching the collector live; if scanning keeps failing, import a browser cookie.
5. Configure Bark / Email / Telegram / WeCom / DingTalk / Webhook under "Personal Settings → Notifications" and verify with each channel's test button.
6. Binding triggers an immediate scrape, then collection runs every 15 minutes; results appear on the board.

### 2.4 Data, backup and upgrades

All mutable data lives in `/app/data` (the `familyparcel-data` volume or compose `./data`):

| Path | Contents |
| --- | --- |
| `config.hub.json` | API config (communication and QR tokens, generated on first boot) |
| `config.json` | Collector config (paired tokens, platforms and interval) |
| `hub.sqlite` | Users, groups, pickup codes, notes (SQLite default) |
| `state/` | Per-platform login states and QR codes |
| `dump/` | Logs and raw page dumps for troubleshooting |
| `avatars/` | Uploaded avatars |

Back up (stop the container first to avoid a partial write):

```bash
# docker run / named volume
docker stop familyparcel
docker run --rm -v familyparcel-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/familyparcel-backup.tgz -C /data .
docker start familyparcel

# compose / bind mount: just archive ./data
tar czf familyparcel-backup.tgz -C ./data .
```

Upgrade:

```bash
# docker run
docker pull ghcr.io/727944507/familyparcel:latest
docker stop familyparcel && docker rm familyparcel
# Re-run the same docker run command from 2.1 (same volume name, data preserved)

# compose
docker compose pull && docker compose up -d
```

Config and data are in the volume, so recreating the container is safe. To roll back, use an older image tag (e.g. `:main` or a previous digest).

Uninstall (**deletes data — back up first**):

```bash
docker rm -f familyparcel
docker volume rm familyparcel-data    # for compose, delete ./data directly
```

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
curl http://127.0.0.1:8793/health    # {"version":"4.7.9", ...}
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

If logs show `[permission] ... not writable`, grant read/write on the directory and restart the FamilyParcel service. The admin "Permission Check" page pinpoints issues; in the fnOS package it shows the real volume path (e.g. `/vol2/@appdata/familyparcel`) instead of the old source-deploy path.

In the fnOS package, admin "Settings → Avatar Storage" accepts the real NAS path directly, e.g. `/vol2/@appdata/familyparcel/avatars`; it is automatically mapped to `/app/data/avatars` inside the container. `avatars` also works and uses the default directory. Paths left over from a source install (e.g. `/vol1/1000/FamilyParcel/data/avatars`) do not exist inside the container and will break avatar uploads — replace them with one of the two forms above.

## 7. Changing the server port

**Single image / fnOS package (recommended):** the container API always listens on 8793; the external port comes from the host mapping. The admin "Overview → Server Port" card is read-only and shows the real external port plus the fixed internal port 8793 — changing it there has no effect:

- Docker: `docker run -p <external>:8793 ...`, or edit the left side of `"external:8793"` in compose. Set `FP_EXTERNAL_PORT=<external>` as well so the admin card matches the access URL;
- fnOS package: App Center → the app → Settings → Access Port. fnOS checks port availability on install/config change and refuses to start on a conflict. Default external port is 8794 (8793 stays inside the container).

**Source install (host network):** use admin "Overview → Server Port". The system validates range and availability, writes `data/server.port`, and restarts the service on the new port.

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
Passwords are salted PBKDF2 hashes and cannot be reversed, but can be reset directly. In the single-image container (replace `NEW_PASSWORD` with your password, at least 6 characters):

```bash
docker exec -it familyparcel python3 - <<'PY'
import hashlib, secrets, sqlite3
pw = 'NEW_PASSWORD'
salt = secrets.token_hex(16)
h = hashlib.pbkdf2_hmac('sha256', pw.encode(), bytes.fromhex(salt), 180000).hex()
con = sqlite3.connect('/app/data/hub.sqlite')
con.execute('UPDATE users SET pass_hash=?, salt=?, must_change=1 WHERE id=?', (h, salt, 'admin'))
con.commit(); con.close()
print('admin password reset; you will be asked to change it on next login')
PY
```

For a source deployment, run the same script against the local `data/hub.sqlite`. Log in with the new password and change it again when prompted.

---

See the [Features guide](FEATURES.md) for details.
