#!/bin/sh
# API 进程启动脚本（容器内固定 8793）
set -e
export PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH=/app/backend
cd /app/backend
exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8793
