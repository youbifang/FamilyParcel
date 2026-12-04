# FamilyParcel —— 单镜像（All-in-One）
#
# 一个镜像同时跑 API + 采集器两个进程，对外只暴露一个端口（默认 8793）。
# 基于 Playwright 官方 Python 镜像：自带 Chromium + 系统依赖，原生支持 amd64 / arm64。
#
#   docker run -d --name familyparcel \
#     -p 8793:8793 \
#     -v familyparcel-data:/app/data \
#     ghcr.io/727944507/familyparcel:latest
#
# 首次启动 entrypoint 会自动生成并配对两组 token，无需手工配置。
# 持久化数据（数据库 / 配置 / 登录态 / 日志 / 头像）全部在 /app/data。

FROM mcr.microsoft.com/playwright/python:v1.56.0-noble

# 单镜像端口由 docker -p 映射控制，容器内固定 8793（采集器 8791 仅内部通信）
ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    HUB_CONFIG=/app/data/config.hub.json \
    HUB_DB=/app/data/hub.sqlite \
    HUB_LOG=/app/data/dump/hub.log \
    HUB_DEFER=/app/data/dump/deferred.json \
    FP_FRONTEND_DIST=/app/frontend \
    FP_ADMIN_DIST=/app/admin \
    FP_PORT_FILE=/app/data/server.port \
    PYTHONPATH=/app/backend \
    FP_RUNNING_PORT=8793 \
    HUB_PORT=8793

WORKDIR /app

# 进程管理：supervisor 负责在任一进程异常退出时自动拉起。
RUN apt-get update \
 && apt-get install -y --no-install-recommends supervisor \
 && rm -rf /var/lib/apt/lists/*

# Python 依赖。分组安装：核心依赖必需，冷门数据库驱动在 arm64 上可能无 wheel，
# 失败不阻断构建（默认 SQLite 不依赖它们，需要时可在容器内自行补装）。
COPY backend/requirements.txt /app/requirements.txt
RUN python3 -m pip install --no-cache-dir \
      'fastapi>=0.115,<1' \
      'uvicorn[standard]>=0.30,<1' \
      'captcha>=0.5,<1' \
      'sqlalchemy>=2.0,<3' \
      'psycopg[binary]>=3.1,<4' \
      'pymysql>=1.1,<2' \
 || python3 -m pip install --no-cache-dir -r /app/requirements.txt
RUN python3 -m pip install --no-cache-dir 'pymssql>=2.2,<3' 'oracledb>=2.0,<3' \
 || echo '[docker] 可选数据库驱动（MSSQL/Oracle）安装失败，默认 SQLite 不受影响'

# 源码与静态产物
COPY backend/app /app/backend/app
COPY hub /app/hub
COPY frontend/dist /app/frontend
COPY admin-frontend/dist /app/admin
COPY config.example.json /app/config.example.json
COPY config.hub.example.json /app/config.hub.example.json
COPY docker /app/docker
RUN chmod +x /app/docker/entrypoint.sh /app/docker/start-api.sh /app/docker/start-scrapers.sh \
 && mkdir -p /app/data

VOLUME ["/app/data"]
EXPOSE 8793

ENTRYPOINT ["/app/docker/entrypoint.sh"]
