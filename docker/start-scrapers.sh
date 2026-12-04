#!/bin/sh
# 采集器启动包装：把启动过程与异常写到持久化卷，方便排障。
set -e
export PYTHONUNBUFFERED=1
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH=/app/hub:/app/backend
LOG=/app/data/dump/scraper_boot.log
mkdir -p "$(dirname "$LOG")"
echo "[$(date '+%F %T')] starting scrapers, config=/app/data/config.json" >> "$LOG"
cd /app/hub
python3 /app/hub/run_scrapers.py --config /app/data/config.json 2>> "$LOG" || {
  rc=$?
  echo "[$(date '+%F %T')] scrapers exited with code $rc" >> "$LOG"
  exit $rc
}
