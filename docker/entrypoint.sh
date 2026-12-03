#!/bin/sh
# FamilyParcel 单镜像入口
# 职责：
#   1. 准备持久化目录（全部落在 /app/data，一个卷搞定）
#   2. 首次启动自动生成两组 token 并写入采集器 / API 配置（自动配对，无需手工）
#   3. 把配置里的本地地址固定为容器内 127.0.0.1（两进程同容器通信）
#   4. 用 supervisor 拉起 API + 采集器两个进程
set -e

DATA=/app/data
mkdir -p "$DATA/dump" "$DATA/state" "$DATA/state/qr" "$DATA/avatars" /app/pylib

# 让代码里相对源码目录的运行时路径也落到持久化卷：
#   - backend 头像默认 <backend>/avatars
#   - 采集器二维码 <hub>/state/qr、日志 <hub>/dump/run.log
# 用软链接统一指到 /app/data，容器重建不丢数据。
ln -sfn "$DATA/avatars" /app/backend/avatars
ln -sfn "$DATA/state"   /app/hub/state
ln -sfn "$DATA/dump"    /app/hub/dump

# ---------- token 与配置生成 ----------
python3 - <<'PY'
import json, secrets
from pathlib import Path

DATA = Path('/app/data')
hub_cfg = DATA / 'config.hub.json'      # 给 API（backend）
scr_cfg = DATA / 'config.json'         # 给采集器（hub）

# 首次启动时从仓库模板生成；已有配置则完全尊重用户改动，不覆盖。
hub = json.loads(Path('/app/config.hub.example.json').read_text(encoding='utf-8'))
scr = json.loads(Path('/app/config.example.json').read_text(encoding='utf-8'))

if not hub_cfg.exists():
    hub['token'] = secrets.token_hex(24)
    hub['scrapers']['qr_token'] = secrets.token_hex(24)
    hub_cfg.write_text(json.dumps(hub, ensure_ascii=False, indent=2), encoding='utf-8')
    print('[entrypoint] 已生成 API 配置 /app/data/config.hub.json', flush=True)

if not scr_cfg.exists():
    # 从刚写好的 API 配置里取 token，确保两边配对一致。
    saved = json.loads(hub_cfg.read_text(encoding='utf-8'))
    scr['hub']['url'] = 'http://127.0.0.1:8793'
    scr['hub']['token'] = saved['token']
    scr['qr']['port'] = 8791
    scr['qr']['token'] = saved['scrapers']['qr_token']
    scr['qr']['base'] = ''
    scr['state_dir'] = '/app/data/state'
    scr['dump_dir'] = '/app/data/dump'
    scr_cfg.write_text(json.dumps(scr, ensure_ascii=False, indent=2), encoding='utf-8')
    print('[entrypoint] 已生成采集器配置 /app/data/config.json（token 已自动配对）', flush=True)
PY

echo "[entrypoint] API 监听 8793，采集器 8791（容器内部）；数据卷 /app/data" >&2
exec /usr/bin/supervisord -c /app/docker/supervisord.conf
