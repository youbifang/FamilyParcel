#!/bin/sh
{
  echo "=== run_wrapper $(date '+%F %T') ==="
  export PLAYWRIGHT_BROWSERS_PATH=/app/.pw-browsers
  # playwright 包是 py3-none 的纯 Python 包，直接复用挂载卷里已下载好的版本，
  # 避免每次重建容器都从 PyPI 拉 53MB。只需给 Python 3.12 补一个 greenlet。
  export PYTHONPATH=/app/pylib
  # fnOS 文件复制会丢可执行位，启动时补回来
  chmod +x /app/pylib/playwright/driver/node 2>/dev/null || true
  if ! python3 -c "import playwright, greenlet" >/dev/null 2>&1; then
    echo "安装 greenlet（阿里云源）"
    python3 -m pip install --index-url https://mirrors.aliyun.com/pypi/simple/ greenlet || exit 1
  fi
  echo "启动 run_scrapers"
  exec python3 /app/run_scrapers.py --config /app/config.json
} >> /app/dump/run.log 2>&1
