# FamilyParcel · 家庭取件码共享

> 把淘宝、拼多多、京东的取件码集中到一个看板：谁买的、放在哪、取没取，一家人一眼看清。
> 单端口部署，前台 + 管理后台 + API 一体托管；内置三级权限、分组隔离、多渠道通知与人工协助验证。
> 京东扫码绑定不上的情况下建议使用 cookie 方式来绑定，使用浏览器打开京东点击 F12 打开开发人员工具 打开模拟手机端，刷新页面后进入网页手机版，登录后直接把所有 cookie 粘贴到对应的地方就能正常获取数据了。

[English](README.en.md) · [部署指南](docs/DEPLOY.zh-CN.md) · [功能详解](docs/FEATURES.zh-CN.md) · [致谢](docs/CREDITS.md)

---

## 目录

- [这是什么](#这是什么)
- [默认账号（先看这里）](#默认账号先看这里)
- [功能速览](#功能速览)
- [安装部署](#安装部署)
  - [方式 A：飞牛 fnOS 应用中心](#方式-a飞牛-fnos-应用中心推荐给飞牛用户)
  - [方式 B：Docker 单镜像](#方式-bdocker-单镜像推荐给普通-linux--nas)
  - [方式 C：源码部署](#方式-c源码部署要改抓取规则或接外部数据库)
- [首次使用流程](#首次使用流程)
- [项目结构](#项目结构)
- [常见问题](#常见问题)
- [开发与测试](#开发与测试)
- [安全说明](#安全说明)

当前版本：**4.8.1**。适合部署在家庭 NAS（飞牛 / 群晖 / 威联通）、软路由或任何一台常开的 Linux 主机上。

---

## 这是什么

很多家庭里，快递取件码散落在每个人的手机中：妈妈用淘宝、爸爸用京东、孩子用拼多多，取件时满屋子找「那个码发哪去了」。FamilyParcel 集中解决这个痛点：

- **自动采集**：在服务器上用无头浏览器（Playwright + Chromium）登录各电商账号，每 **15 分钟** 抓取一轮待取包裹与取件码，绑定成功后立即抓一轮；
- **统一看板**：一家人共享一个看板，显示取件码、商品、平台、存放点（菜鸟驿站 / 快递柜 / 门卫 / 超市…）与状态，准实时刷新（每 6 秒静默更新）；
- **分组隔离**：按家庭组划分数据互不串组；一人可加入多组，也可不建组、各用各的私有空间；
- **主动通知**：新到件、长时间未取、家人留言、入群申请等事件，按每个人自己配置的渠道（Bark / 邮箱 / Telegram / 企业微信 / 钉钉 / Webhook）推送，同一事件只提醒一次；
- **扫码 + 人工协助**：遇到滑块 / 短信 / 语音验证，前台可实时查看采集器浏览器画面并亲自动手完成登录，不必懂技术配置。

> 快手 / 抖音 / 得物的抓取器代码保留在仓库中，但页面结构与风控尚不成熟，当前版本默认不启用。

---

## 默认账号（先看这里）

**这是最常被问到的问题，请务必先读这一段。**

| 项目 | 说明 |
| --- | --- |
| 默认用户名 | `admin` |
| 默认密码 | `admin` |
| 首次登录 | **前台首次登录会强制要求修改密码**（至少 6 位），填原密码 `admin` + 新密码提交 |
| 后台登录 | 改完密码后，后台用**新密码**登录（后台不会自动继承前台会话） |
| 前台地址 | `http://<你的IP>:<端口>/`，例如 `http://192.168.1.10:8793/` |
| 后台地址 | `http://<你的IP>:<端口>/admin/`，或登录后点页面右上角「后台」 |
| 端口 | Docker 默认 **8793**；飞牛应用中心默认 **8794**（容器内固定 8793） |

> ⚠️ **安全提醒**：`admin/admin` 是公开默认值。给家人或局域网其他设备使用前，**第一件事就是改掉默认密码**。忘记密码可按 [部署指南 → 常见问题 → 忘记管理员密码](docs/DEPLOY.zh-CN.md#10-常见问题) 重置。

---

## 功能速览

| 模块 | 能力 |
| --- | --- |
| 取件看板 | 多平台聚合、`hub_key` 去重、状态机（在途 / 派送 / 待取 / 已取）、新鲜度标识、存放点识别、搜索分页、手工录入、私密取件码、未读角标、6 秒准实时刷新 |
| 平台接入 | 淘宝 / 拼多多 / 京东；扫码登录、Cookie 导入、人工协助验证三种绑定方式；成员自助绑定/换绑/解绑；解绑只清登录态、保留历史记录 |
| 权限体系 | 管理员（全局）/ 组长（本组）/ 成员（个人）三级；受控注册、邀请码、登录爆破节流、图形验证码与可选滑块 |
| 分组与隐私 | 一人多组、无组私有空间、个人码与群码双向确认入组、组长转让、成员查看与剔除、退群保留数据、彻底销户 |
| 留言 | 组内单人/全体留言、头像气泡、逐人已读、搜索分页、批量隐藏、新留言推送 |
| 通知 | 六渠道（Bark / 邮箱 / Telegram / 企业微信 / 钉钉 / Webhook）、逐人配置与逐渠道测试、9 类事件触发、事件+用户去重、夜间免打扰 |
| 个性化 | 头像上传（存储路径可配，飞牛下可填 NAS 真实路径）、个人设置、通知偏好 |
| 运维 | GHCR 多架构单镜像（amd64/arm64）、健康检查、权限自检、SQLAlchemy 多数据库（SQLite/PostgreSQL/MySQL/MariaDB/SQL Server/Oracle）、跨库迁移工具 |

完整清单与每个功能的细节见 [功能详解](docs/FEATURES.zh-CN.md)。

---

## 安装部署

三种方式任选其一。**只想用起来，选 A 或 B；要改抓取规则或接外部数据库，选 C。**

### 方式 A：飞牛 fnOS 应用中心（推荐给飞牛用户）

已经上架飞牛应用中心，直接在应用中心搜索「**家庭取件码共享**」安装即可；也可以用本项目发布的签名包 `familyparcel.fpk` 手动安装。

1. 飞牛桌面 → **应用中心** → 搜索「家庭取件码共享」→ 安装；
2. 安装向导会让你填「访问端口」，默认 **8794**（8793 留给容器内服务，不要填 8793），被占用时系统会提示换端口；
3. 镜像约 2.9GB，**首次安装预计 5–10 分钟**，进度条常在 55% 停留较久属正常，请勿取消或重复安装；镜像已缓存后重装一般 1–3 分钟；
4. 装好后打开 `http://<NAS地址>:8794/`，用 `admin / admin` 登录并**立即改密**。

> 卸载时向导会让你选「保留数据（推荐）」还是「完全删除数据」——升级或重装务必选**保留数据**。

手动安装包从 [GitHub Releases](https://github.com/youbifang/FamilyParcel/releases/tag/v4.8.1) 下载 `familyparcel.fpk`（签名包），在应用中心选「手动安装 / 本地安装」导入。完整步骤见 [部署指南](docs/DEPLOY.zh-CN.md#2-飞牛-fnos-应用中心安装)。

### 方式 B：Docker 单镜像（推荐给普通 Linux / NAS）

GHCR 单镜像 `ghcr.io/youbifang/familyparcel:latest` 把 API + 采集器打进一个容器，支持 `linux/amd64` 与 `linux/arm64`，内置 Chromium；首次启动自动生成并配对全部 token，**无需克隆仓库、无需手工配置密钥**。

**B1. 一行命令（docker run）**

```bash
docker run -d --name familyparcel \
  --restart unless-stopped \
  -e TZ=Asia/Shanghai \
  -p 8793:8793 \
  -v familyparcel-data:/app/data \
  ghcr.io/youbifang/familyparcel:latest
```

**B2. Docker Compose（推荐长期运行）**

```bash
curl -O https://raw.githubusercontent.com/youbifang/FamilyParcel/main/docker-compose.image.yml
docker compose -f docker-compose.image.yml up -d
```

或新建 `docker-compose.yml`：

```yaml
services:
  familyparcel:
    image: ghcr.io/youbifang/familyparcel:latest
    container_name: familyparcel
    restart: unless-stopped
    ports:
      - "8793:8793"          # 左边是外部端口，可改成 8888
    volumes:
      - ./data:/app/data     # 所有持久化数据
    environment:
      - TZ=Asia/Shanghai
      - FP_EXTERNAL_PORT=8793   # 与外部端口一致，后台显示用
```

```bash
docker compose ps                            # 状态
docker compose logs -f                       # 日志
docker compose pull && docker compose up -d  # 升级
docker compose down                          # 停止，数据保留
```

- 改外部端口：改 `-p` 左侧（如 `-p 8888:8793`），同时把 `FP_EXTERNAL_PORT` 设为 8888；**容器内固定 8793，不要改右侧**；
- 数据：`-v` 指定的卷 / `./data` 目录保存数据库、配置、登录态、二维码、日志、头像，删容器不丢数据；
- 采集器 8791 端口仅容器内通信，**不要映射到公网**；
- 健康检查：`curl http://<你的IP>:8793/health`，返回 `{"version":"4.8.1", ...}` 即正常。

完整参数表、备份、升级回滚见 [部署指南](docs/DEPLOY.zh-CN.md#3-docker-单镜像部署推荐)。

### 方式 C：源码部署（要改抓取规则或接外部数据库）

```bash
git clone https://github.com/youbifang/FamilyParcel.git
cd FamilyParcel
sh init.sh                 # 生成随机 token、准备配置与目录
docker compose up -d       # 启动 API + 采集器两个容器
```

前台 `http://<你的IP>:8793/`，后台 `http://<你的IP>:8793/admin/`，首次用 `admin / admin` 登录并改密。源码部署使用 host 网络，采集器 8791 会监听在主机上（仅内网使用，勿暴露公网），后台「服务端口」页可改绑定端口。

详细说明见 [部署指南](docs/DEPLOY.zh-CN.md#4-源码部署)。

---

## 首次使用流程

装好之后按这个顺序配置，5 分钟能用起来：

1. **改密码**：前台 `admin / admin` 登录 → 强制改密（≥6 位）→ 后台用新密码登录；
2. **加成员**：后台「成员管理」添加家人账号，分配角色（管理员 / 组长 / 成员）与家庭组；或让成员用邀请码自助加入；
3. **绑账号**：成员在前台「平台账号」绑定淘宝 / 拼多多 / 京东——推荐扫码；遇到滑块/短信用「人工协助验证」自己操作；扫码反复失败用「Cookie 导入」；
4. **配通知**：「个人设置 → 通知」填 Bark / 邮箱 / Telegram / 企业微信 / 钉钉 / Webhook，逐个点「测试」确认能收到；
5. **看结果**：绑定后立刻抓一轮，之后每 15 分钟自动采集，结果在取件看板查看；家人可在「留言」互相提醒。

---

## 项目结构

```
FamilyParcel/
├── Dockerfile                  # 单镜像（API + 采集器一体，amd64/arm64）
├── docker/                     # 单镜像启动脚本（entrypoint / supervisor）
├── docker-compose.image.yml    # 单镜像部署（docker pull 即用，推荐）
├── docker-compose.yml          # 源码部署：两个服务（API + 采集器，host 网络）
├── init.sh                     # 源码部署一键初始化（生成 token / 创建目录）
├── config.example.json         # 采集器配置模板
├── config.hub.example.json     # API 配置模板
├── backend/                    # FastAPI 后端（单端口托管前后台静态资源）
│   ├── app/                    #   HTTP 层、业务核心、权限、通知、数据库层
│   ├── tests/                  #   单元测试（96 个用例）
│   ├── run.sh                  #   容器启动脚本（依赖安装 + 权限自检 + 端口）
│   └── requirements.txt
├── frontend/                   # React 前台（含构建产物 dist/）
├── admin-frontend/             # React 后台（含构建产物 dist/）
├── hub/                        # 采集器（Playwright 抓取 + 解析器）
│   ├── run_scrapers.py         #   定时任务与协助画面 API
│   ├── scrapers.py             #   各平台抓取器
│   ├── parsers/                #   取件码 / 存放点解析
│   └── alerting.py             #   推送
├── fnos-familyparcel/          # 飞牛 fnOS 应用包源码与签名 .fpk
└── docs/                       # 部署、功能、致谢文档
```

前后台与采集器通过 HTTP API 通信；登录态用 HttpOnly Cookie `fp_sid` 维持。

---

## 常见问题

**默认账号密码多少？** `admin / admin`，首次登录强制改密，详见 [默认账号](#默认账号先看这里)。

**后台打开空白 / JS 404？** 后台资源在 `/admin/assets/...`，确认 `admin-frontend/dist/` 已构建并挂载，强刷浏览器（Ctrl+F5）。

**一直显示「正在连接采集器画面…」？** 看 `dump/run.log`，确认采集器健康、8791 可达。画面用 CDP 截屏，失败会回退并写明原因。

**扫码后数据没更新？** 绑定成功立即抓一轮，之后按 15 分钟间隔抓取；登录态失效请重新绑定或导入 Cookie。

**通知收不到？** 到「个人设置 → 通知」用逐渠道「测试」按钮排查；Bark 地址只填 `https://api.day.app/<你的Key>`，不要带 `/title/body`。

**忘记管理员密码？** 密码是 PBKDF2 加盐哈希无法反推，但可直接重置，命令见 [部署指南 → 常见问题](docs/DEPLOY.zh-CN.md#10-常见问题)。

更多问题见 [部署指南 → 常见问题](docs/DEPLOY.zh-CN.md#10-常见问题)。

---

## 开发与测试

```bash
# 后端测试（96 个用例）
cd backend && python -m unittest discover -s tests -q

# 前台开发 / 构建
cd frontend && npm install && npm run dev
cd frontend && npm run build      # 产物写入 dist/

# 后台开发 / 构建（资源路径为 /admin/）
cd admin-frontend && npm install && npm run dev
cd admin-frontend && npm run build
```

前端默认同源访问 API；独立开发时可用环境变量 `VITE_API_BASE` 指向后端。版本变更记录见 `backend/app/core.py` 的 `CHANGELOG` 常量。

---

## 安全说明

- 所有配置 token 在部署时随机生成（源码部署由 `init.sh`、单镜像由容器 entrypoint），仓库内只有占位模板；
- 登录支持图形验证码与可选滑块，失败有爆破节流；
- 二维码链接带 token 且防路径穿越，扫码只能观看自己账号的采集画面；
- 通知渠道做了 SSRF 与邮箱头注入防护；
- 采集器端口仅容器内部使用，勿直接暴露到公网；
- **默认账号 `admin/admin` 必须在首次登录后修改**。

本项目仅供家庭内部使用。电商平台的页面结构会变动，抓取规则集中在 `hub/parsers/`，拿到真实页面 dump 后可低成本调整。请遵守各平台的服务条款，不要用于商业或高频抓取。

---

## 致谢与许可证

主要开源组件与来源见 [致谢](docs/CREDITS.md)。核心业务逻辑（权限、分组、去重、状态机、通知、解析）均为本项目自研。

[MIT](LICENSE)
