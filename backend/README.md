# FamilyParcel API（FastAPI 独立后端）

v4.7.3：修复单镜像 / 飞牛安装下端口描述与实际不一致——后台「服务端口」只读展示外部访问端口，容器内固定 8793 并拒绝无效修改；`host_path_hint` 支持 `FP_HOST_DATA_ROOT`，自检页显示真实数据卷路径。v4.7.2：后端独立项目，默认监听 **8793**，统一托管前台与后台构建产物（单端口入口），数据库层支持 SQLite / PostgreSQL / MySQL / MariaDB / SQL Server / Oracle。v4.7.2 暂时停用快手 / 抖音 / 得物：从 `PLATFORMS`、前台入口、采集器注册与 `config.json` 中移除，采集类与 `parsers/social.py` 以注释保留，恢复时解开注释即可。v4.7.1 修复人工协助验证一直停在「正在连接采集器画面…」（采集器 CDP 截屏 + 明确返回连接中/就绪/失败，JPEG 增量传输，新任务清空旧操作队列；无二维码平台转人工协助登录）。v4.7.0 新增快手 / 抖音 / 得物三个电商平台：采集器侧各建抓取器（`hub/scrapers.py` 的 SocialScraper，订单页 XHR 监听 + `hub/parsers/social.py` 保守解析取件码），支持扫码与 Cookie 导入；`config.json` 的 platforms 扩为六平台，前台平台列表/名称/图标/手工录入与后台 `PLATFORMS` 同步；三家页面结构会改版，解析规则集中在 social.py，拿到真实 dump 后可低成本细调。v4.6.2 修复 Bark 推送内容变成字面量 title/body（`_bark_endpoint` 统一剥离 URL 路径只保留 origin + Key，正文走 JSON body；自建服务保留 scheme+netloc）：若用户填了 Bark 文档示例地址含 `/title/body` 路径，服务端会优先解析路径参数覆盖正文；所有渠道统一 UTF-8 编码与 charset，新增真实 payload 内容测试覆盖六渠道。v4.6.1 修复通知方式点「+」后不显示配置表单（正在编辑的新渠道现进入已配置列表），并让家人留言按接收人各自配置的通知渠道推送（指定接收人只通知他，否则通知组内其他成员，不通知发送者本人，通知失败不影响留言落库）。v4.6.0 修复个人邀请码「管理」按钮无反应（hash 路由正则放行连字符）。v4.6.0 取消默认家庭：`POST /api/v1/register` 自助注册一律不分组，只有 `POST /api/v1/admin/user/add` 可选择落组（`group_id` 留空即未分组）；未分组账号的取件码进 `self:<uid>` 个人私有空间，仅本人可见，入组后私有件不串组；个人邀请码入口移到前台「个人中心 → 个人设置」，群邀请码仍在「我的群组」。v4.5.1 修复 Cookie 导入误报：Cookie 验证会开无头浏览器，单独把 API 等待放宽到 120s，超时改成 504 并提示「登录态可能已保存，请刷新查看」；新增扫码「人工协助验证」：采集器每 0.5s 把容器浏览器整屏截图和操作队列暴露出来，`GET /api/v1/scan/assist` 与 `POST /api/v1/scan/assist/action` 代理并做成员权限校验，前台可点击画面、输入验证码、按键滚动，用来过京东语音/滑块等机器过不去的安全验证。v4.5.0 新增快递存放点识别：`POST /api/v1/report` 上报的包裹经 `app/location.py` 补齐 `station` / `location`，支持菜鸟驿站、菜鸟裹裹、兔喜、超市、便利店、取件点、代收点、自提点、快递柜等；`POST /api/v1/packages/manual` 可传 `location` 手录存放点，`POST /api/v1/packages/location` 可由归属人或管理员纠正；看板、搜索与提醒同步展示。v4.4.9 新增端口配置：`GET/POST /api/v1/admin/server/port` 查询与修改绑定端口，写入 `data/server.port` 后在容器里自动重启；`run.sh` 启动前读取端口文件并检测占用，异常时给出明确提示。此前能力：留言逐人已读状态、个人通知渠道（Bark / 邮箱 / Telegram / 企业微信 / 钉钉 / Webhook）及测试接口、管理员全量缓存与查看范围联动、`POST /api/v1/packages/hidden` 私密取件码、`POST /api/v1/notes/hide` / `hide_all` 隐藏留言显示（不删库）、`GET /api/v1/admin/notes` 后台留言检索、头像上传/恢复默认与后台路径迁移、401/403 全链路权限提示与 `GET /api/v1/admin/permission-check` 自检。

## 启动

```bash
pip install -r requirements.txt
HUB_CONFIG=../config.hub.json \
HUB_DB=./data/hub.sqlite \
HUB_LOG=./dump/hub.log \
FP_FRONTEND_DIST=../frontend/dist \
FP_ADMIN_DIST=../admin-frontend/dist \
python -m uvicorn app.main:app --host 0.0.0.0 --port 8793
```

飞牛容器里用 `run.sh`：依赖装到挂载的 `/app/pylib`，源码从 `/app` 挂载，数据库/配置/日志沿用原来的 `/vol1/1000/FamilyParcel/{data,dump,config.hub.json}`。
两个静态目录分别挂到 `/app/frontend` 与 `/app/admin`，环境变量 `FP_FRONTEND_DIST` / `FP_ADMIN_DIST` 默认就是这两个路径。

## 数据库

默认 SQLite：

```bash
HUB_DB=./data/hub.sqlite
```

切换外部库：

```bash
FP_DATABASE_URL='postgresql://fp:secret@<数据库主机>:5432/familyparcel'
# mysql://... / mssql://... / oracle://... 均可
```

程序会自动建表和索引，老库只补列。切换数据库后可用 `python -m app.migrate_db --from ./data/hub.sqlite --to "$FP_DATABASE_URL"` 复制历史数据。`/health` 会返回脱敏后的当前数据库信息。

## 目录

- `app/main.py`：FastAPI HTTP 层、CORS、session Cookie、静态托管、全部接口
- `app/core.py`：业务核心（包裹去重、状态机、推送、新鲜度、超时提醒）
- `app/auth.py`：用户/组/成员关系/邀请码/留言/提醒偏好/会话/设置
- `app/notify.py`：Bark / 邮箱 / Webhook 渠道
- `app/location.py`：快递存放点识别（菜鸟驿站 / 裹裹 / 超市 / 取件点 / 代收点 / 快递柜等），采集器 `hub/location.py` 是同一份实现
- `app/db.py`：SQLAlchemy 数据库兼容层；方言翻译、建表/迁移、连接池
- `app/server_port.py`：默认端口、端口文件读写、校验、占用检测与自动重启调度
- `app/migrate_db.py`：跨库数据迁移工具（`python -m app.migrate_db --from ... --to ...`）
- `tests/test_db_compat.py`：SQLite 端到端 + 五种方言 SQL 生成测试
- `requirements.txt`：fastapi + uvicorn + sqlalchemy + 各数据库驱动

## 单端口与跨域

生产环境浏览器访问 `http://<NAS>:8793/`，后台在 `/admin/`，同源不需要 CORS。
单独启动静态开发服务时才需要 `FP_CORS_ORIGINS`；中间件同时放行「Host 相同但端口不同」的 Origin，因此后台改端口后无需修改环境变量。Cookie 仍是 HttpOnly + SameSite=Lax，前端 `credentials: include`。

## 修改监听端口

- 默认端口 8793；源码部署可在后台「概览 → 服务端口」调用 `POST /api/v1/admin/server/port` 修改；单镜像（含飞牛包）设置 `FP_PORT_MANAGED=1` 后该接口拒绝修改，外部端口由 `-p` 映射 / 安装向导决定。
- 端口持久化在 `data/server.port`（容器 `/app/data/server.port`，飞牛 `/vol1/1000/FamilyParcel/data/server.port`）。
- `run.sh` 启动前读取该文件，检测占用；端口不可用时回退默认端口并打印 `[port] ...`。
- 容器里设置 `FP_PORT_AUTO_RESTART=1` 后，保存成功会调度优雅退出，由 Docker 自动用新端口重启；本机开发需手动重启进程。
- 8791 是采集器保留端口，不能分配给 API；`FP_RESERVED_PORTS` 可追加自定义保留端口。

## 机器令牌

`scrapers → hub` 的 `report` / `alert` 仍用 `X-Hub-Token`，与用户登录完全无关。
