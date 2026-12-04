# 部署指南（中文）

## 1. 环境准备

| 项目 | 要求 |
| --- | --- |
| Docker | 20.10+，含 Docker Compose v2 |
| 主机 | 常开的 Linux（群晖 / 飞牛 / 威联通 / 普通服务器均可） |
| 内存 | ≥ 2GB 可用（采集器 Chromium 较吃内存） |
| 磁盘 | ≥ 2GB（Playwright 浏览器 + 运行时数据） |
| 端口 | 8793（API/页面）需未被占用；8791 仅「源码部署」需要 |

> 第 2 节的**单镜像**用 bridge 网络，8791 只在容器内通信，不占用宿主机端口。第 3 节起的**源码部署**才使用 host 网络，8791 会监听在主机上；只在家庭内网使用，切勿把 8791 映射到公网。

## 2. 单镜像部署（推荐：docker pull 即用）

GHCR 发布的是**单镜像** `ghcr.io/727944507/familyparcel:latest`：用 supervisor 在一个容器里同时跑 API（8793）和采集器（8791，仅容器内通信），支持 `linux/amd64` 与 `linux/arm64`（飞牛、群晖等 ARM 机型可直接用）。Chromium 已内置；首次启动自动生成并配对全部 token，**不用执行 `init.sh`，也不用手写密钥**。

镜像包页面：<https://github.com/users/727944507/packages/container/package/familyparcel>

### 2.1 普通命令部署（docker run）

```bash
# 可先拉取；本地没有镜像时 docker run 也会自动拉取
docker pull ghcr.io/727944507/familyparcel:latest

docker run -d --name familyparcel \
  --restart unless-stopped \
  -e TZ=Asia/Shanghai \
  -p 8793:8793 \
  -v familyparcel-data:/app/data \
  ghcr.io/727944507/familyparcel:latest
```

参数说明：

| 参数 | 含义 |
| --- | --- |
| `-p 8793:8793` | 宿主机端口 : 容器端口。容器内固定 8793，改外部端口只改左边，如 `-p 8888:8793` |
| `-v familyparcel-data:/app/data` | 命名卷，保存数据库、配置、登录态、二维码、日志、头像；删容器不删卷，数据仍在 |
| `--restart unless-stopped` | 开机自启、异常退出自动拉起 |
| `-e TZ=Asia/Shanghai` | 时区，影响采集计划与日志时间 |

想用宿主机目录代替命名卷，把 `-v familyparcel-data:/app/data` 换成 `-v /vol1/1000/familyparcel-data:/app/data`（目录需可读写）。

查看状态与日志：

```bash
docker ps --filter name=familyparcel
docker logs -f familyparcel
curl http://127.0.0.1:8793/health    # {"version":"4.7.3", ...}
```

### 2.2 Docker Compose 部署（推荐长期运行）

新建 `docker-compose.yml`（仓库里提供了同款 `docker-compose.image.yml`）：

```yaml
services:
  familyparcel:
    image: ghcr.io/727944507/familyparcel:latest
    container_name: familyparcel
    restart: unless-stopped
    ports:
      - "8793:8793"          # 左侧是外部端口，可改成 8888
    volumes:
      - ./data:/app/data     # 数据与配置全部落在这里
    environment:
      - TZ=Asia/Shanghai
```

一行下载现成文件并启动：

```bash
curl -O https://raw.githubusercontent.com/727944507/FamilyParcel/main/docker-compose.image.yml
docker compose -f docker-compose.image.yml up -d
```

若使用自己新建的 `docker-compose.yml`：

```bash
docker compose up -d                         # 创建并启动
docker compose ps                            # 查看状态
docker compose logs -f                       # 查看日志
docker compose pull && docker compose up -d  # 拉取新镜像并重建
docker compose down                          # 停止并移除容器，./data 数据保留
```

> 单镜像用 **bridge 网络即可**，不需要 host 网络；8791 不会占用宿主机端口。下面「源码部署」的两个容器才需要 host 网络与 8791 可用。

### 2.3 首次登录与默认账号

1. 打开 `http://<你的IP>:8793/`（同一局域网的手机/电脑均可），后台入口是 `http://<你的IP>:8793/admin/`。
2. **默认账号：`admin`；默认密码：`admin`。** 首次登录前台会强制弹出「首次登录，请先修改默认密码」，填原密码 `admin` 与新密码（至少 6 位）提交；改完后后台也用新密码登录。给家人使用前务必先改掉默认密码。
3. 后台「成员管理」添加家人账号或邀请码，分配角色（管理员 / 组长 / 成员）与家庭组；新注册用户默认无组，可使用自己的私有空间。
4. 成员在前台「平台账号」绑定淘宝 / 拼多多 / 京东：扫码登录；遇到滑块 / 短信 / 验证用「人工协助验证」实时看采集器画面自己操作；扫码持续失败可用「Cookie 导入」。
5. 「个人设置 → 通知」配置 Bark / 邮箱 / Telegram / 企业微信 / 钉钉 / Webhook，并用每个渠道的「测试」按钮确认能收到。
6. 绑定后立刻抓一轮，之后每 15 分钟自动采集；结果在看板查看。

### 2.4 数据、备份与升级

单镜像所有可变数据都在 `/app/data`（对应命名卷 `familyparcel-data` 或 compose 的 `./data`）：

| 路径 | 内容 |
| --- | --- |
| `config.hub.json` | API 配置（含通信 token、二维码 token，首次自动生成） |
| `config.json` | 采集器配置（token 自动配对，平台与采集间隔） |
| `hub.sqlite` | 用户、分组、取件码、留言等核心数据（SQLite 默认） |
| `state/` | 各平台登录态与二维码 |
| `dump/` | 运行日志、页面原文（排障用） |
| `avatars/` | 用户头像 |

备份（先停容器再打包，避免写一半）：

```bash
# docker run / 命名卷
docker stop familyparcel
docker run --rm -v familyparcel-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/familyparcel-backup.tgz -C /data .
docker start familyparcel

# compose / bind mount：直接压缩 ./data 目录即可
tar czf familyparcel-backup.tgz -C ./data .
```

升级：

```bash
# docker run 方式
docker pull ghcr.io/727944507/familyparcel:latest
docker stop familyparcel && docker rm familyparcel
# 再执行 2.1 中同一条 docker run（卷名不变，数据保留）

# compose 方式
docker compose pull && docker compose up -d
```

配置和数据都在卷里，重建容器不会丢。想回退，把镜像标签换成旧版本即可（如 `:main` 或历史 digest）。

卸载（**会删除数据，先备份**）：

```bash
docker rm -f familyparcel
docker volume rm familyparcel-data    # compose 的 ./data 直接删目录
```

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
curl http://127.0.0.1:8793/health    # {"version":"4.7.3", ...}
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

在飞牛 NAS 上，若日志出现 `[permission] ... 不可写`，给对应目录开读写权限后重启 FamilyParcel 服务。后台「权限自检」页可直接定位问题；飞牛安装包下显示的宿主路径是真实数据卷（如 `/vol2/@appdata/familyparcel`），不再是旧源码部署路径。

后台「设置 → 头像存储」在飞牛安装包下可直接填写 NAS 上的真实路径，例如 `/vol2/@appdata/familyparcel/avatars`，系统会自动映射到容器内的 `/app/data/avatars`；填写 `avatars` 则使用默认目录。旧源码部署留下的路径（如 `/vol1/1000/FamilyParcel/data/avatars`）在容器里不存在，会导致头像上传失败，请改成上述两种写法之一。

## 7. 修改服务端口

**单镜像 / 飞牛安装包（推荐）**：容器内 API 固定监听 8793，外部访问端口由宿主映射决定。后台「概览 → 服务端口」是只读的，展示真实的外部访问端口与容器内 8793，在此修改不会生效：

- Docker：`docker run -p <外部端口>:8793 ...`，或改 compose 里 `"外部端口:8793"` 的左侧；建议同时设 `FP_EXTERNAL_PORT=<外部端口>`，后台显示才会与访问地址一致；
- 飞牛安装包：应用中心 → 该应用「设置 → 访问端口」。安装或改配置时飞牛会自动检查端口占用，被占用会阻止启动并提示换端口；默认外部端口 8794（8793 留给容器内服务）。

**源码部署（host 网络）**：后台「概览 → 服务端口」可改绑定端口。系统校验范围与占用后写入 `data/server.port`，并让服务按新端口重启。改完用新端口访问即可。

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
密码是 PBKDF2 加盐哈希，无法反推，但可以直接重置。单镜像容器执行（把 `新密码` 换成你要设的密码，至少 6 位）：

```bash
docker exec -it familyparcel python3 - <<'PY'
import hashlib, secrets, sqlite3
pw = '新密码'
salt = secrets.token_hex(16)
h = hashlib.pbkdf2_hmac('sha256', pw.encode(), bytes.fromhex(salt), 180000).hex()
con = sqlite3.connect('/app/data/hub.sqlite')
con.execute('UPDATE users SET pass_hash=?, salt=?, must_change=1 WHERE id=?', (h, salt, 'admin'))
con.commit(); con.close()
print('已重置 admin 密码，下次登录会强制改密')
PY
```

源码部署改成本机数据库路径 `data/hub.sqlite` 执行同样脚本即可。重置后请用新密码登录并再次修改。

---

更多功能细节见 [功能详解](FEATURES.zh-CN.md)。
