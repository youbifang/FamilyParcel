#!/bin/sh
# 飞牛容器启动脚本：挂载源码后按需安装依赖，再启动 FastAPI。
set -e

export PYTHONUNBUFFERED=1
export PYTHONDONTWRITEBYTECODE=1

if [ ! -d /app/pylib/fastapi ]; then
  echo "[backend] 安装 FastAPI 依赖到 /app/pylib ..."
  python -m pip install --no-cache-dir --target /app/pylib \
    --index-url https://mirrors.aliyun.com/pypi/simple/ \
    fastapi "uvicorn[standard]"
fi

if [ ! -d /app/pylib/captcha ]; then
  echo "[backend] 安装图形验证码依赖到 /app/pylib ..."
  python -m pip install --no-cache-dir --target /app/pylib \
    --index-url https://mirrors.aliyun.com/pypi/simple/ \
    captcha
fi

# 滑块拼图用 Pillow 在服务端渲染成 PNG（SVG 源码会泄露答案），必须显式安装。
if [ ! -d /app/pylib/PIL ]; then
  echo "[backend] 安装滑块渲染依赖 Pillow 到 /app/pylib ..."
  python -m pip install --no-cache-dir --target /app/pylib \
    --index-url https://mirrors.aliyun.com/pypi/simple/ \
    'pillow>=10,<14'
fi

# 多数据库支持：SQLAlchemy + 四种主流关系库驱动。
# 已 installed 的跳过，避免每次容器启动都重装。
if [ ! -d /app/pylib/sqlalchemy ]; then
  echo "[backend] 安装数据库抽象层到 /app/pylib ..."
  python -m pip install --no-cache-dir --target /app/pylib \
    --index-url https://mirrors.aliyun.com/pypi/simple/ \
    "sqlalchemy>=2.0,<3"
fi

if [ ! -d /app/pylib/psycopg ] || [ ! -d /app/pylib/pymysql ] || \
   [ ! -d /app/pylib/pymssql ] || [ ! -d /app/pylib/oracledb ]; then
  echo "[backend] 安装 PostgreSQL/MySQL/SQL Server/Oracle 驱动到 /app/pylib ..."
  python -m pip install --no-cache-dir --target /app/pylib \
    --index-url https://mirrors.aliyun.com/pypi/simple/ \
    "psycopg[binary]>=3.1,<4" "pymysql>=1.1,<2" "pymssql>=2.2,<3" "oracledb>=2.0,<3"
fi

# 部署自检：把权限问题直接打到容器日志，并给出飞牛上的修复路径。
host_hint() {
  case "$1" in
    /app/data) echo "/vol1/1000/FamilyParcel/data" ;;
    /app/dump) echo "/vol1/1000/FamilyParcel/dump" ;;
    /app/state) echo "/vol1/1000/FamilyParcel/state" ;;
    /app/avatars) echo "/vol1/1000/FamilyParcel/backend/avatars" ;;
    /app/frontend) echo "/vol1/1000/FamilyParcel/frontend-dist" ;;
    /app/admin) echo "/vol1/1000/FamilyParcel/admin-dist" ;;
    /app/config.hub.json) echo "/vol1/1000/FamilyParcel/config.hub.json" ;;
    *) echo "$1" ;;
  esac
}
check_path() {
  label="$1"; path="$2"; mode="$3"
  if [ ! -e "$path" ]; then
    # 头像目录首次上传时自动创建，父目录可写就不算异常。
    if [ "$path" = "/app/avatars" ] && [ -w "$(dirname "$path")" ]; then
      return
    fi
    echo "[permission] $label 不存在：$path（飞牛：$(host_hint "$path")）。请检查 docker-compose.yml 的挂载配置。"
    return
  fi
  if [ "$mode" = "w" ]; then
    probe="$path/.fp-perm-probe"
    if ! touch "$probe" 2>/dev/null; then
      echo "[permission] $label 不可写：$path（飞牛：$(host_hint "$path")）。请在飞牛文件管理器开启读写权限，"
      echo "[permission] 若该目录以 :ro 挂载需改成可写，然后重启 familyparcel-hub 容器。"
    fi
    rm -f "$probe" 2>/dev/null || true
  elif [ ! -r "$path" ]; then
    echo "[permission] $label 不可读：$path（飞牛：$(host_hint "$path")）。请检查读取权限与挂载配置。"
  fi
}
check_path "数据目录" /app/data w
check_path "日志目录" /app/dump w
check_path "状态目录" /app/state w
check_path "头像目录" /app/avatars w
check_path "前台静态目录" /app/frontend r
check_path "后台静态目录" /app/admin r
check_path "采集器配置" /app/config.hub.json r

# ---- 服务端口：后台修改后写入 /app/data/server.port，这里启动前读取 ----
DEFAULT_PORT=8793
PORT_FILE="${FP_PORT_FILE:-/app/data/server.port}"
CONFIG_PORT=""
if [ -f "$PORT_FILE" ]; then
  CONFIG_PORT=$(tr -d ' \t\r\n' < "$PORT_FILE" 2>/dev/null || true)
fi
case "$CONFIG_PORT" in
  ''|*[!0-9]*) CONFIG_PORT="" ;;
esac
if [ -n "$CONFIG_PORT" ] && [ "$CONFIG_PORT" -ge 1024 ] && [ "$CONFIG_PORT" -le 65535 ]; then
  PORT="$CONFIG_PORT"
else
  PORT="${HUB_PORT:-$DEFAULT_PORT}"
fi

port_free() {
python - "$1" <<'PY'
import socket
import sys
port = int(sys.argv[1])
sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", port))
except OSError as exc:
    print(f"[port] 端口 {port} 不可用：{exc}", flush=True)
    sys.exit(1)
finally:
    sock.close()
PY
}

# 容器重启时旧进程可能还没完全释放端口，最多等 3 秒。
tries=0
while ! port_free "$PORT" && [ "$tries" -lt 3 ]; do
  tries=$((tries + 1))
  sleep 1
done
if ! port_free "$PORT"; then
  echo "[port] 端口 $PORT 持续被占用，已回退到默认端口 $DEFAULT_PORT。"
  echo "[port] 请在后台「服务端口」换一个端口，或关闭占用该端口的程序后重启容器。"
  PORT="$DEFAULT_PORT"
fi
export FP_RUNNING_PORT="$PORT"
echo "[port] FamilyParcel 监听 0.0.0.0:$PORT（配置端口：${CONFIG_PORT:-$DEFAULT_PORT}）"

export PYTHONPATH=/app/pylib:/app
# 必须从 /app 启动：否则 python -m 会把 / 放进 sys.path[0]，
# 使 /app 这个挂载目录被误当成名为 app 的命名空间包，从而加载根目录旧代码。
cd /app
exec python -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
