# 部署指南（中文）

## 1. 环境准备

| 项目 | 要求 |
| --- | --- |
| Docker | 20.10+，含 Docker Compose v2 |
| 主机 | 常开的 Linux（群晖 / 飞牛 / 威联通 / 普通服务器均可） |
| 内存 | ≥ 2GB 可用（采集器 Chromium 较吃内存） |
| 磁盘 | ≥ 2GB（Playwright 浏览器 + 运行时数据） |
| 端口 | 8793（API/页面）、8791（采集器内部）需未被占用 |

> 采集器使用 **host 网络**，8791 端口会直接监听在主机上。只在家庭内网使用，切勿把 8791 映射到公网。

## 2. 预制镜像部署（推荐，单镜像）

GitHub Container Registry 上发布了 **单镜像**：API + 采集器两个进程打包在一个容器里，自动配对 token，amd64 / arm64 双架构。适合只想直接用、不改代码的用户。

```bash
docker run -d --name familyparcel \
  -p 8793:8793 \
  -v familyparcel-data:/app/data \
  ghcr.io/727944507/familyparcel:latest
```

等价于下面的 Compose（保存为 `docker-compose.yml` 后 `docker compose up -d`）：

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

要点：

- **数据持久化**：数据库、配置、采集登录态、二维码、日志、头像全部在 `/app/data`，挂一个卷即可，容器重建不丢；
- **token 免配置**：entrypoint 首次启动随机生成并配对 hub token 与二维码 token，写入卷内配置；已有配置不会被覆盖；
- **端口**：容器内固定 8793（采集器 8791 仅内部通信，不对外暴露）。改对外端口改 `-p` 左边数字，如 `-p 8888:8793`；
- **网络**：用 bridge 网络即可，不需要 host 网络；8791 不会占用宿主机端口；
- **进程自愈**：镜像内用 supervisor 管理 API 与采集器，任一崩溃会自动拉起。用 `docker logs familyparcel` 查看日志。

打开 `http://<你的IP>:8793/`，后台 `/admin/`，默认 `admin / admin`（**立即改密**）。采集器首次启动会下载 Chromium（镜像已内置，通常无需等待），绑定账号后约 15 分钟采集一轮。

> 想改抓取规则、接外部数据库、或分开跑两个容器，请用下面的「源码部署」方式。

---

## 3. 获取代码并初始化

```bash
git clone <你的仓库地址>.git
cd FamilyParcel
sh init.sh
```

`init.sh` 会做三件事：

1. 生成两个随机 token，分别写入 `config.json` 与 `config.hub.json` 的对应字段（API 与采集器之间的通信密钥、二维码访问密钥）；
2. 若配置文件不存在，从 `*.example.json` 复制；已经存在的不会覆盖你改过的内容；
3. 创建运行时目录：`data/`、`state/`、`state/qr/`、`dump/`、`backend/avatars/`。

启动前可按需调整 `config.json`：

```json
{
  "platforms": ["pdd", "taobao", "jd"],
  "interval_min": 15,          // 采集间隔（分钟）
  "qr": { "base": "" }         // 二维码外链前缀，留空表示用同源 /qr/
}
```

## 4. 启动

```bash
docker compose up -d
docker compose ps
```

首次启动采集器会下载 Chromium，视网络情况需几分钟。观察进度：

```bash
tail -f dump/run.log
```

看到 `启动 run_scrapers` 且 `/health` 正常即就绪：

```bash
curl http://127.0.0.1:8793/health    # {"version":"4.7.2", ...}
curl http://127.0.0.1:8791/health    # {"ok": true}
```

## 5. 首次配置

1. 后台 `http://<IP>:8793/admin/`，用 `admin / admin` 登录，立即改密码；
2. 在「成员管理」添加家人账号，按需分配角色（管理员 / 组长 / 成员）与家庭组；
3. 成员各自在前台「平台账号」里绑定淘宝 / 拼多多 / 京东 —— 扫码登录，遇到验证用「人工协助验证」；
4. 若扫码始终失败，可在前台用「Cookie 导入」粘贴浏览器登录后导出的 Cookie；
5. 到「个人设置 → 通知」配置 Bark / 邮箱 / Telegram / 企业微信 / 钉钉 / Webhook，并用「测试」按钮验证。

## 6. 目录与权限

compose 挂载了这些目录，确保运行 Docker 的用户对它们有读写权限：

| 宿主目录 | 用途 |
| --- | --- |
| `data/` | SQLite 数据库、服务端口配置 |
| `state/` | 各平台登录态、二维码 |
| `dump/` | 运行日志、页面原文（排障用） |
| `backend/avatars/` | 用户上传的头像 |
| `frontend/dist/` | 前台静态资源（只读挂载） |
| `admin-frontend/dist/` | 后台静态资源（只读挂载） |

在飞牛 NAS 上，若日志出现 `[permission] ... 不可写`，用文件管理器给对应目录开读写权限后重启 `familyparcel-hub` 容器。后台「权限自检」页可直接定位问题。

## 7. 修改服务端口

后台「概览 → 服务端口」可改绑定端口。系统校验范围与占用后写入 `data/server.port`，并让容器按新端口重启。改完用新端口访问即可。

## 8. 切换数据库（可选）

默认 SQLite，零配置。切换其它数据库：

1. 在 `docker-compose.yml` 的 `parcel-api.environment` 里取消注释 `FP_DATABASE_URL` 并填写连接串；
2. 安装对应驱动（已包含在 `backend/requirements.txt`：psycopg / pymysql / pymssql / oracledb）；
3. 迁移已有数据：

```bash
cd backend
python -m app.migrate_db --from data/hub.sqlite --to 'postgresql://fp:<密码>@<数据库主机>:5432/familyparcel' --dry-run
# 确认无误后去掉 --dry-run
```

支持 SQLite / PostgreSQL / MySQL / MariaDB / SQL Server / Oracle。建表与迁移用方言无关方式实现。

## 9. 更新

```bash
git pull
docker compose down
docker compose up -d
```

配置与数据都在挂载目录里，不会因更新丢失。

## 10. 常见问题

**后台打开是空白 / JS 404**
后台资源路径是 `/admin/assets/...`。确认 `admin-frontend/dist/` 已构建且被正确挂载，然后强刷浏览器（Ctrl+F5）。

**采集器一直「正在连接采集器画面…」**
看 `dump/run.log`。确认采集器容器健康、8791 可达。画面用 CDP 截屏，失败会回退并写明原因。

**扫码后数据没更新**
绑定成功会立即抓一轮；之后按 `interval_min` 定时抓。若登录态失效，重新绑定或导入 Cookie。

**通知收不到**
在「个人设置 → 通知」用逐渠道「测试」按钮排查。Bark 地址只填 `https://api.day.app/<你的Key>`，不要带 `/title/body` 路径。

**忘记管理员密码**
数据库 `data/hub.sqlite` 中 `users` 表的密码是 PBKDF2 加盐哈希，无法直接反推。请在前台走邀请码流程新建一个管理员，或用开发环境脚本重置。

---

更多功能细节见 [功能详解](FEATURES.zh-CN.md)。
