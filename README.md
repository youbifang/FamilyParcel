# FamilyParcel · 家庭取件码聚合管理系统

> 把淘宝、拼多多、京东的取件码聚合到一处，谁家买的、放在哪、取没取，一家人一眼看清。
> 单端口部署，前端 + 后台 + API 一体托管；内置权限、分组隔离、第三方通知与人工协助验证。

[English](README.en.md) · [部署指南](docs/DEPLOY.zh-CN.md) · [功能详解](docs/FEATURES.zh-CN.md) · [致谢](docs/CREDITS.md)

---

## 这是什么

很多家庭里，快递取件码散落在每个人的手机里：妈妈用淘宝、爸爸用京东、孩子用拼多多，取件时满屋子找「那个码发哪去了」。FamilyParcel 把这个痛点集中解决：

- **自动采集**：在服务器上用无头浏览器登录各电商账号，定时抓取待取包裹和取件码；
- **统一看板**：一家人共享一个取件看板，显示取件码、商品、平台、存放点（菜鸟驿站 / 快递柜 / 门卫…）、状态；
- **分组隔离**：按家庭组划分数据，互不串组；也可以不分组，各用各的私有空间；
- **主动通知**：新到件、长时间未取、家人留言，按每个人自己配置的渠道推送；
- **扫码 + 人工协助**：遇到滑块 / 短信 / 语音验证，前台可实时查看采集器浏览器画面并自己操作完成登录。

项目当前版本：**4.7.4**。适合部署在家庭 NAS、软路由或任何一台常开的 Linux 主机上。

---

## 功能速览

| 模块 | 能力 |
| --- | --- |
| 取件看板 | 多平台聚合、搜索、分页、新鲜度标识、存放点识别、状态流转（在途/派送/待取/已取） |
| 平台接入 | 淘宝 / 拼多多 / 京东；扫码登录、Cookie 导入、人工协助验证；成员自助绑定/换绑/解绑 |
| 权限体系 | 管理员 / 组长 / 成员三级；受控注册、邀请码、登录爆破节流、验证码与可选滑块 |
| 分组与隐私 | 一人可加入多组；群/个人邀请码；私密取件码；退群保留数据、彻底销户 |
| 留言与通知 | 组内留言、逐人已读、搜索与批量清除；Bark / 邮箱 / Telegram / 企业微信 / 钉钉 / Webhook 六渠道，逐渠道测试 |
| 个性化 | 头像上传（存储路径可配，飞牛下可直接填 NAS 真实路径）、个人设置、通知偏好；源码部署可在后台改端口，单镜像 / 飞牛安装由外部映射决定 |
| 运维 | SQLAlchemy 多数据库（SQLite/PostgreSQL/MySQL/MariaDB/SQL Server/Oracle）、健康检查、权限自检、数据库迁移工具 |

完整清单见 [功能详解](docs/FEATURES.zh-CN.md)。

---

## 快速开始

两种部署方式：**只想直接用，选方式 A（单镜像，推荐）**；**要改抓取规则或接外部数据库，选方式 B（源码）**。完整说明见 [部署指南](docs/DEPLOY.zh-CN.md)。

### 方式 A：GHCR 单镜像（最省事，推荐）

镜像 `ghcr.io/727944507/familyparcel:latest` 把 API + 采集器打进一个容器，支持 amd64 / arm64，内置 Chromium；首次启动自动生成并配对 token，**无需克隆仓库、无需手工配置密钥**。

**A1. 普通命令（docker run）**

```bash
# 可先拉取；docker run 找不到本地镜像时也会自动拉取
docker pull ghcr.io/727944507/familyparcel:latest

docker run -d --name familyparcel \
  --restart unless-stopped \
  -e TZ=Asia/Shanghai \
  -p 8793:8793 \
  -v familyparcel-data:/app/data \
  ghcr.io/727944507/familyparcel:latest
```

- `-p 8793:8793`：左边是宿主机端口，右边固定为容器内 8793；改外部端口如 `-p 8888:8793`。想让后台「服务端口」显示一致的访问地址，再加 `-e FP_EXTERNAL_PORT=8888`；飞牛安装包由向导自动注入；
- `-v familyparcel-data:/app/data`：命名卷保存数据库、配置、登录态、二维码、日志、头像，删容器不丢数据；
- `--restart unless-stopped`：开机自启、异常自动拉起；`TZ` 影响采集计划与日志时间。

**A2. Docker Compose（推荐长期运行）**

新建 `docker-compose.yml`：

```yaml
services:
  familyparcel:
    image: ghcr.io/727944507/familyparcel:latest
    container_name: familyparcel
    restart: unless-stopped
    ports:
      - "8793:8793"          # 左边可改成 8888 等外部端口
    volumes:
      - ./data:/app/data     # 所有持久化数据
    environment:
      - TZ=Asia/Shanghai
      - FP_EXTERNAL_PORT=8793   # 与外部端口一致；后台显示用
```

或下载仓库里的同款文件：

```bash
curl -O https://raw.githubusercontent.com/727944507/FamilyParcel/main/docker-compose.image.yml
docker compose -f docker-compose.image.yml up -d
```

```bash
docker compose ps                            # 状态
docker compose logs -f                       # 日志
docker compose pull && docker compose up -d  # 升级镜像
docker compose down                          # 停容器，数据保留在 ./data
```

**首次访问与默认账号**

- 前台 `http://<你的IP>:8793/`，后台 `http://<你的IP>:8793/admin/`；改了 `-p` 左侧端口就用新端口访问；
- 单镜像 / 飞牛安装下，后台「服务端口」是只读的：它显示外部访问端口与容器内固定端口 8793。要改外部端口请改 `-p` 映射，飞牛安装包请在应用中心「设置 → 访问端口」修改（系统会检查端口占用）；
- 默认账号 `admin`，默认密码 `admin`。**首次登录前台会强制要求改密（至少 6 位），改完后台用新密码登录**；
- 后台添加成员并分配角色（管理员 / 组长 / 成员）；成员在前台「平台账号」绑定淘宝 / 拼多多 / 京东，支持扫码、Cookie 导入、人工协助验证；到「个人设置 → 通知」配置并测试推送渠道；
- 健康检查：`curl http://<你的IP>:8793/health`，返回 `{"version":"4.7.4", ...}` 即正常。绑定账号后立刻抓一轮，之后每 15 分钟采集一次。

> 单镜像用 bridge 网络即可，采集器 8791 只在容器内通信，不要映射到公网。数据备份、升级回滚、常见问题见 [部署指南](docs/DEPLOY.zh-CN.md)。

### 方式 B：源码部署（可改代码 / 自定义）

适合要改抓取规则、接外部数据库、或想分开跑两个容器的场景。

### 环境要求

- Docker 与 Docker Compose
- 一台常开的 Linux 主机（群晖 / 飞牛 / 威联通等 NAS 均可）
- 至少 2GB 可用内存（采集器浏览器占用较大）

### 三步部署

```bash
git clone <你的仓库地址>.git
cd FamilyParcel

# 1. 初始化：生成随机 token、准备配置与目录
sh init.sh

# 2. 启动
docker compose up -d

# 3. 打开
#    前台 http://<你的IP>:8793/
#    后台 http://<你的IP>:8793/admin/
```

首次启动用 `admin / admin` 登录后台，**请立刻修改默认密码**。

> 采集器镜像（Playwright）首次启动会下载 Chromium，需等待几分钟。日志在项目根目录的 `dump/` 下。

详细说明、目录权限、数据库切换、常见问题见 [部署指南](docs/DEPLOY.zh-CN.md)。

---

## 项目结构

```
FamilyParcel/
├── Dockerfile                  # 单镜像（API + 采集器一体， amd64/arm64）
├── docker/                     # 单镜像启动脚本（entrypoint / supervisor）
├── docker-compose.image.yml    # 单镜像部署（docker pull 即用，推荐）
├── docker-compose.yml          # 源码部署：两个服务（API + 采集器，host 网络）
├── init.sh                     # 源码部署一键初始化（生成 token / 创建目录）
├── config.example.json         # 采集器配置模板
├── config.hub.example.json     # API 配置模板
├── backend/                    # FastAPI 后端（单端口托管前后台静态资源）
│   ├── app/                    #   HTTP 层、业务核心、权限、通知、数据库层
│   ├── tests/                  #   单元测试（70+ 用例）
│   ├── run.sh                  #   容器启动脚本（依赖安装 + 权限自检 + 端口）
│   └── requirements.txt
├── frontend/                   # React 前台（含构建产物 dist/）
├── admin-frontend/             # React 后台（含构建产物 dist/）
├── hub/                        # 采集器（Playwright 抓取 + 解析器）
│   ├── run_scrapers.py         #   定时任务与协助画面 API
│   ├── scrapers.py             #   各平台抓取器
│   ├── parsers/                #   取件码 / 存放点解析
│   └── alerting.py             #   推送
└── docs/                       # 部署、功能、致谢文档
```

三套源码（backend / frontend / admin-frontend / hub）完全隔离，通过 HTTP API 通信；登录态用 HttpOnly Cookie `fp_sid` 维持。

---

## 开发

```bash
# 后端测试
cd backend && python -m unittest discover -s tests -q

# 前台开发 / 构建
cd frontend && npm install && npm run dev
cd frontend && npm run build      # 产物写入 dist/

# 后台开发 / 构建（构建产物资源路径为 /admin/）
cd admin-frontend && npm install && npm run dev
cd admin-frontend && npm run build
```

前端默认同源访问 API；独立开发时可用环境变量 `VITE_API_BASE` 指向后端。

---

## 安全说明

- 所有配置 token 在部署时随机生成（源码部署由 `init.sh`、单镜像由容器 entrypoint），仓库内只有占位模板；
- 登录支持图形验证码与可选滑块，失败有爆破节流；
- 二维码链接带 token 且防路径穿越，扫码只能观看自己账号的采集画面；
- 通知渠道做了 SSRF 与邮箱头注入防护；
- 采集器端口仅容器内部使用，勿直接暴露到公网。

本项目仅供家庭内部使用。电商平台的页面结构会变动，抓取规则集中在 `hub/parsers/`，拿到真实页面 dump 后可低成本调整。请遵守各平台的服务条款，不要用于商业或高频抓取。

---

## 致谢

项目用到的主要开源组件与来源见 [致谢](docs/CREDITS.md)。核心业务逻辑（权限、分组、去重、状态机、通知、解析）均为本项目自研。

## 许可证

[MIT](LICENSE)
