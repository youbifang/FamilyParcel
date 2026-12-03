#!/bin/sh
# FamilyParcel 部署初始化：生成随机 token、创建运行时目录、准备配置文件。
# 用法：在项目根目录执行  sh init.sh
set -e
cd "$(dirname "$0")"

echo "==> 生成随机 token"
TOKEN=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
QR_TOKEN=$(python3 -c 'import secrets; print(secrets.token_hex(32))')

if [ ! -f config.json ]; then
  cp config.example.json config.json
  echo "==> 已创建 config.json"
else
  echo "==> config.json 已存在，跳过"
fi
if [ ! -f config.hub.json ]; then
  cp config.hub.example.json config.hub.json
  echo "==> 已创建 config.hub.json"
else
  echo "==> config.hub.json 已存在，跳过"
fi

# 只替换占位符，绝不覆盖用户已填好的 token
python3 - "$TOKEN" "$QR_TOKEN" <<'PY'
import json, sys
api_token, qr_token = sys.argv[1], sys.argv[2]

def patch(path, fn):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    fn(cfg)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")

def hub_cfg(c):
    if c.get("token") == "REPLACE_WITH_A_RANDOM_TOKEN":
        c["token"] = api_token
    if c.get("scrapers", {}).get("qr_token") == "REPLACE_WITH_ANOTHER_RANDOM_TOKEN":
        c["scrapers"]["qr_token"] = qr_token

def scrape_cfg(c):
    if c.get("hub", {}).get("token") == "REPLACE_WITH_A_RANDOM_TOKEN":
        c["hub"]["token"] = api_token
    if c.get("qr", {}).get("token") == "REPLACE_WITH_ANOTHER_RANDOM_TOKEN":
        c["qr"]["token"] = qr_token

patch("config.hub.json", hub_cfg)
patch("config.json", scrape_cfg)
PY

echo "==> 创建运行时目录"
for d in data state state/qr dump backend/avatars; do mkdir -p "$d"; done

echo ""
echo "✓ 初始化完成"
echo "  · API 与采集器之间的通信 token 已自动生成并写入两个配置文件"
echo "  · 二维码访问 token 已自动生成"
echo "  · 现在可执行：docker compose up -d"
echo ""
echo "首次启动后："
echo "  前台 http://<你的IP>:8793/     初始管理员 admin / admin"
echo "  后台 http://<你的IP>:8793/admin/"
echo "  请登录后立即修改默认密码！"
