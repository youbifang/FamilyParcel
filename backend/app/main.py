"""FamilyParcel v3 API —— FastAPI 独立后端。

三大项目完全隔离：
  frontend/        React 前台（默认 8790）
  admin-frontend/  React 后台（默认 8792）
  backend/         本服务，FastAPI（默认 8793）

浏览器通过 CORS 直接访问本服务，不再由前端反向代理；登录态仍是 HttpOnly Cookie。
业务核心（去重、状态机、推送、组隔离）在 core.py，HTTP 层在本文件。
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.parse
from contextlib import asynccontextmanager
from ipaddress import ip_address
from pathlib import Path
from urllib import error
from urllib import request as urllib_request

from fastapi import Body, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

# 图形验证码使用开源 captcha 库（MIT, github.com/lepture/captcha）；
# 若依赖尚未安装则回退到内置 SVG，保证后端仍能启动。
try:
    from captcha.image import ImageCaptcha as _ImageCaptcha
    _IMAGE_CAPTCHA = _ImageCaptcha(width=132, height=44)
except Exception:
    _IMAGE_CAPTCHA = None

# 滑块图片用 Pillow 在服务端直接渲染成位图再下发。
# 之前下发 SVG 时，<g transform="translate(-{answer},0)"> 会把答案明文写进图片源码，
# 攻击者解码 data URL 即可绕过验证；位图里只剩像素，答案不出服务端内存。
try:
    from PIL import Image, ImageDraw, ImageFilter
except Exception:
    Image = None

from . import core, notify, server_port
from .auth import default_avatar_svg, host_path_hint, self_gid, valid_avatar_bytes

COOKIE_NAME = "fp_sid"
SECRET_TOKEN_HEADER = "X-Hub-Token"

CONFIG_PATH = os.getenv("HUB_CONFIG", "/app/config.hub.json")
CFG = core.load_config(CONFIG_PATH)
HUB = core.Hub(os.getenv("HUB_DB", "/app/data/hub.sqlite"), CFG, CONFIG_PATH)

# 登录验证码 / 滑块：单进程内存态，5 分钟有效，用完即弃。
# 滑块使用 slider-captcha-js（MIT, github.com/AmazingDevTeam/slider-captcha-js）的 React 组件，但校验完全放在服务端：
# 后端用 Pillow 渲染背景图 + 拼图块（PNG data URL）下发；答案 x 只留在内存，且不出现在图片源码里。
_CHALLENGES: dict[str, dict] = {}
_CHALLENGE_LOCK = threading.Lock()
_SLIDE_TOKENS: dict[str, float] = {}
_SLIDE_TOKEN_LOCK = threading.Lock()
_CAPTCHA_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_SLIDE_W = 320
_SLIDE_H = 160
_SLIDE_PIECE_W = 60
_SLIDE_TOLERANCE = 6
_SLIDE_TOKEN_TTL = 300


def _svg_data_url(svg: str) -> str:
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


def _puzzle_path(cx: int, cy: int) -> str:
    """一个带上下凸起的拼图块路径，中心为 (cx, cy)。"""
    return (
        f"M {cx - 22} {cy - 22} L {cx - 5} {cy - 22} "
        f"C {cx - 5} {cy - 34} {cx + 15} {cy - 34} {cx + 15} {cy - 22} "
        f"L {cx + 22} {cy - 22} L {cx + 22} {cy + 22} "
        f"L {cx + 5} {cy + 22} C {cx + 5} {cy + 34} {cx - 15} {cy + 34} {cx - 15} {cy + 22} "
        f"L {cx - 22} {cy + 22} Z"
    )


def _slide_scene() -> str:
    """背景与拼图共用同一张矢量场景；网格纹理让缺口位置清晰可辨。"""
    return (
        '<rect width="320" height="160" rx="12" fill="url(#fp-bg)"/>'
        '<defs><pattern id="fp-grid" width="20" height="20" patternUnits="userSpaceOnUse">'
        '<path d="M20 0H0V20" fill="none" stroke="#4338ca" stroke-width="1" opacity=".26"/>'
        '</pattern></defs>'
        '<rect width="320" height="160" fill="url(#fp-grid)"/>'
        '<circle cx="58" cy="34" r="52" fill="#ffffff" opacity=".55"/>'
        '<circle cx="270" cy="126" r="68" fill="#4f46e5" opacity=".22"/>'
        '<path d="M-10 118 Q70 82 150 118 T330 110 V160 H-10Z" fill="#312e81" opacity=".22"/>'
        '<path d="M-10 142 Q90 112 170 142 T330 136" fill="none" stroke="#312e81" stroke-width="3" opacity=".45"/>'
        '<text x="14" y="150" font-family="Arial, sans-serif" font-size="11" '
        'font-weight="700" letter-spacing="1" fill="#312e81" opacity=".75">FAMILYPARCEL</text>'
    )


def _svg_fallback_slide_images(answer: int, cy: int) -> tuple[str, str]:
    """仅用于 Pillow 缺失时的兜底；SVG 源码会泄露答案，正常路径绝不使用。"""
    hole_path = _puzzle_path(answer + _SLIDE_PIECE_W // 2, cy)
    piece_path = _puzzle_path(_SLIDE_PIECE_W // 2, cy)
    bg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_SLIDE_W}" height="{_SLIDE_H}" '
        f'viewBox="0 0 {_SLIDE_W} {_SLIDE_H}">'
        '<defs><linearGradient id="fp-bg" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#dbeafe"/><stop offset=".5" stop-color="#e0e7ff"/>'
        '<stop offset="1" stop-color="#c7d2fe"/></linearGradient>'
        f'<clipPath id="fp-hole"><path d="{hole_path}"/></clipPath></defs>'
        f'{_slide_scene()}'
        '<g clip-path="url(#fp-hole)"><rect width="320" height="160" fill="#0f172a" opacity=".36"/></g>'
        f'<path d="{hole_path}" fill="none" stroke="#ffffff" stroke-width="2" '
        'stroke-linejoin="round" opacity=".9"/></svg>'
    )
    piece = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_SLIDE_PIECE_W}" height="{_SLIDE_H}" '
        f'viewBox="0 0 {_SLIDE_PIECE_W} {_SLIDE_H}">'
        '<defs><linearGradient id="fp-bg" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#dbeafe"/><stop offset=".5" stop-color="#e0e7ff"/>'
        '<stop offset="1" stop-color="#c7d2fe"/></linearGradient>'
        f'<clipPath id="fp-piece"><path d="{piece_path}"/></clipPath></defs>'
        '<g clip-path="url(#fp-piece)">'
        f'<g transform="translate(-{answer},0)">{_slide_scene()}</g></g>'
        f'<path d="{piece_path}" fill="none" stroke="#ffffff" stroke-width="2" '
        'stroke-linejoin="round"/></svg>'
    )
    return _svg_data_url(bg), _svg_data_url(piece)


def _puzzle_mask(size: tuple[int, int], cx: int, cy: int):
    """拼图块蒙版：主体方块 + 顶部凸起 + 底部凹口。"""
    mask = Image.new("L", size, 0)
    d = ImageDraw.Draw(mask)
    half = 22
    d.rectangle([cx - half, cy - half, cx + half, cy + half], fill=255)
    d.ellipse([cx - 11, cy - 34, cx + 11, cy - 12], fill=255)
    d.ellipse([cx - 11, cy + 12, cx + 11, cy + 34], fill=0)
    return mask


def _slide_background():
    """绘制纹理底图；图中不含任何与答案有关的坐标信息。"""
    size = (_SLIDE_W, _SLIDE_H)
    grad = Image.linear_gradient("L").resize(size)
    img = Image.composite(
        Image.new("RGB", size, (199, 210, 254)),
        Image.new("RGB", size, (219, 234, 254)),
        grad,
    ).convert("RGBA")
    d = ImageDraw.Draw(img, "RGBA")
    for x in range(0, _SLIDE_W, 20):
        d.line([(x, 0), (x, _SLIDE_H)], fill=(67, 56, 202, 55), width=1)
    for y in range(0, _SLIDE_H, 20):
        d.line([(0, y), (_SLIDE_W, y)], fill=(67, 56, 202, 55), width=1)
    d.ellipse([6, -18, 110, 86], fill=(255, 255, 255, 130))
    d.ellipse([202, 58, 338, 194], fill=(79, 70, 229, 50))
    d.polygon([(-10, 118), (70, 82), (150, 118), (230, 110), (330, 110),
               (330, 160), (-10, 160)], fill=(49, 46, 129, 50))
    d.line([(-10, 142), (90, 112), (170, 142), (250, 138), (330, 136)],
           fill=(49, 46, 129, 90), width=3)
    d.text((14, 138), "FAMILYPARCEL", fill=(49, 46, 129, 170))
    return img


def _png_data_url(img) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _slide_images(answer: int, cy: int) -> tuple[str, str]:
    """服务端渲染带缺口的底图和拼图块 PNG：答案只留在内存，不下发任何可解码的文本。"""
    if Image is None:
        return _svg_fallback_slide_images(answer, cy)

    scene = _slide_background()
    size = (_SLIDE_W, _SLIDE_H)

    # 底图：缺口区域压暗并描白边，缺口位置只能从像素中看出。
    hole_mask = _puzzle_mask(size, answer + _SLIDE_PIECE_W // 2, cy)
    overlay = Image.new("RGBA", size, (0, 0, 0, 0))
    overlay.paste((15, 23, 42, 95), (0, 0), hole_mask)
    bg = Image.alpha_composite(scene, overlay)
    outline = Image.new("RGBA", size, (0, 0, 0, 0))
    outline.paste((255, 255, 255, 225), (0, 0), hole_mask.filter(ImageFilter.FIND_EDGES))
    bg = Image.alpha_composite(bg, outline)

    # 拼图块：从原始场景裁出对应区域，套上局部蒙版。
    piece_size = (_SLIDE_PIECE_W, _SLIDE_H)
    piece_mask = _puzzle_mask(piece_size, _SLIDE_PIECE_W // 2, cy)
    crop = scene.crop((answer, 0, answer + _SLIDE_PIECE_W, _SLIDE_H))
    piece = Image.new("RGBA", piece_size, (0, 0, 0, 0))
    piece.paste(crop, (0, 0), piece_mask)
    poutline = Image.new("RGBA", piece_size, (0, 0, 0, 0))
    poutline.paste((255, 255, 255, 240), (0, 0), piece_mask.filter(ImageFilter.FIND_EDGES))
    piece = Image.alpha_composite(piece, poutline)

    return _png_data_url(bg), _png_data_url(piece)


def _new_challenge(kind: str) -> tuple[str, dict]:
    cid = secrets.token_urlsafe(12)
    with _CHALLENGE_LOCK:
        for old, c in list(_CHALLENGES.items()):
            if c["expires"] < time.time():
                _CHALLENGES.pop(old, None)
        if kind == "captcha":
            text = "".join(secrets.choice(_CAPTCHA_CHARS) for _ in range(4))
            data = {"answer": text.lower()}
            if _IMAGE_CAPTCHA is not None:
                buf = _IMAGE_CAPTCHA.generate(text, format="png",
                                              bg_color=(248, 250, 252), fg_color=(30, 41, 59, 255))
                data["image_url"] = ("data:image/png;base64,"
                                     + base64.b64encode(buf.getvalue()).decode("ascii"))
            else:
                # 依赖缺失时的兜底展示（不会下发答案）。
                colors = ["#4f46e5", "#0f766e", "#b45309", "#be123c"]
                parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="132" height="44" '
                         'viewBox="0 0 132 44"><rect width="132" height="44" rx="8" fill="#f8fafc"/>']
                for _ in range(5):
                    x1, y1 = secrets.randbelow(132), secrets.randbelow(44)
                    parts.append(f'<line x1="{x1}" y1="{y1}" x2="{secrets.randbelow(132)}" '
                                 f'y2="{secrets.randbelow(44)}" stroke="#cbd5e1" stroke-width="1"/>')
                for i, ch in enumerate(text):
                    parts.append(
                        f'<text x="{12 + i * 29}" y="{30 + secrets.randbelow(7)}" '
                        f'font-family="Georgia,serif" font-size="24" font-weight="700" '
                        f'fill="{colors[i % len(colors)]}" '
                        f'transform="rotate({secrets.randbelow(20) - 10} {12 + i * 29} 28)">{ch}</text>')
                parts.append("</svg>")
                data["svg"] = "".join(parts)
        else:
            answer = 40 + secrets.randbelow(180)
            cy = 48 + secrets.randbelow(64)
            bg_url, puzzle_url = _slide_images(answer, cy)
            data = {"answer": answer, "bg_url": bg_url, "puzzle_url": puzzle_url}
        data.update({"kind": kind, "expires": time.time() + 300})
        _CHALLENGES[cid] = data
    return cid, data


def _check_challenge(cid: str, value, kind: str) -> bool:
    with _CHALLENGE_LOCK:
        c = _CHALLENGES.pop(cid, None)
    if not c or c["kind"] != kind or c["expires"] < time.time():
        return False
    if kind == "captcha":
        return str(value or "").strip().lower() == c["answer"]
    try:
        return abs(float(value) - c["answer"]) <= _SLIDE_TOLERANCE
    except (TypeError, ValueError):
        return False


def _slide_values_ok(c: dict, x, duration, trail) -> bool:
    """校验位置 + 拖动轨迹；答案只从服务端内存题目中读取。"""
    try:
        dx = float(x)
    except (TypeError, ValueError):
        return False
    if abs(dx - c["answer"]) > _SLIDE_TOLERANCE:
        return False
    try:
        ms = float(duration or 0)
    except (TypeError, ValueError):
        ms = 0
    if ms < 150 or ms > 60000:
        return False
    points = [p for p in (trail or []) if isinstance(p, (list, tuple)) and len(p) >= 2]
    if len(points) < 4:
        return False
    try:
        xs = [float(p[0]) for p in points]
    except (TypeError, ValueError):
        return False
    if max(xs) - min(xs) < 8:
        return False
    forward = sum(1 for a, b in zip(xs, xs[1:]) if b >= a)
    return forward >= max(2, len(xs) // 3)


def _verify_slide(cid: str, x, duration, trail) -> bool:
    """一次性校验；同一道题最多尝试 3 次，超过即作废，配合 IP 限流防枚举。"""
    with _CHALLENGE_LOCK:
        c = _CHALLENGES.get(cid)
        if not c or c["kind"] != "slide" or c["expires"] < time.time():
            _CHALLENGES.pop(cid, None)
            return False
        c["tries"] = int(c.get("tries", 0)) + 1
        if c["tries"] > 3:
            _CHALLENGES.pop(cid, None)
            return False
        ok = _slide_values_ok(c, x, duration, trail)
        if ok:
            _CHALLENGES.pop(cid, None)
        return ok


def _issue_slide_token() -> str:
    token = secrets.token_urlsafe(24)
    now = time.time()
    with _SLIDE_TOKEN_LOCK:
        for old, exp in list(_SLIDE_TOKENS.items()):
            if exp < now:
                _SLIDE_TOKENS.pop(old, None)
        _SLIDE_TOKENS[token] = now + _SLIDE_TOKEN_TTL
    return token


def _consume_slide_token(token: str) -> bool:
    if not token:
        return False
    with _SLIDE_TOKEN_LOCK:
        exp = _SLIDE_TOKENS.pop(token, None)
    return bool(exp and exp >= time.time())


# 登录失败节流：同一 IP + 账号 10 分钟内最多 8 次失败，防在线爆破。
_LOGIN_FAILS: dict[str, list[float]] = {}
_LOGIN_FAIL_LOCK = threading.Lock()
LOGIN_FAIL_WINDOW = 600
LOGIN_FAIL_MAX = 8


def login_throttled(ip: str, uid: str) -> bool:
    key = f"{ip}|{uid}"
    now = time.time()
    with _LOGIN_FAIL_LOCK:
        hits = [t for t in _LOGIN_FAILS.get(key, []) if now - t < LOGIN_FAIL_WINDOW]
        if len(hits) >= LOGIN_FAIL_MAX:
            _LOGIN_FAILS[key] = hits
            return True
        hits.append(now)
        _LOGIN_FAILS[key] = hits
        # 顺手清理过期桶，避免长期运行内存增长。
        if len(_LOGIN_FAILS) > 500:
            for k in [k for k, v in _LOGIN_FAILS.items()
                      if not v or now - v[-1] > LOGIN_FAIL_WINDOW]:
                _LOGIN_FAILS.pop(k, None)
    return False


def login_success(ip: str, uid: str) -> None:
    with _LOGIN_FAIL_LOCK:
        _LOGIN_FAILS.pop(f"{ip}|{uid}", None)


# 滑块校验接口限流：同一 IP 1 分钟内最多 12 次，防止枚举 x 值绕过。
_VERIFY_HITS: dict[str, list[float]] = {}
_VERIFY_LOCK = threading.Lock()
VERIFY_WINDOW = 60
VERIFY_MAX = 12


def verify_throttled(ip: str) -> bool:
    now = time.time()
    with _VERIFY_LOCK:
        hits = [t for t in _VERIFY_HITS.get(ip, []) if now - t < VERIFY_WINDOW]
        if len(hits) >= VERIFY_MAX:
            _VERIFY_HITS[ip] = hits
            return True
        hits.append(now)
        _VERIFY_HITS[ip] = hits
        if len(_VERIFY_HITS) > 500:
            for k in [k for k, v in _VERIFY_HITS.items()
                      if not v or now - v[-1] > VERIFY_WINDOW]:
                _VERIFY_HITS.pop(k, None)
    return False


class ApiError(Exception):
    def __init__(self, status: int, message: str, *, need_login: bool = False):
        self.status = status
        self.message = message
        self.need_login = need_login


def ok(data: dict | None = None, status_code: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"ok": True, **(data or {})})


# 权限类错误统一带上 code + 可执行的 hint，前端弹窗直接展示，不再只丢一个 403。
PERMISSION_HINTS = {
    401: "登录状态已失效或 Cookie 已清除，请重新登录后再操作。",
    403: "没有该操作的权限：请确认账号角色（管理员 / 组长 / 成员）和分组范围，必要时联系管理员授权。",
}


def fail(status: int, message: str, *, need_login: bool = False) -> JSONResponse:
    payload = {"ok": False, "error": message}
    if status == 401:
        need_login = True
    if need_login:
        payload["need_login"] = True
    if status in PERMISSION_HINTS:
        payload["code"] = "need_login" if status == 401 else "forbidden"
        # 后端已给出具体路径/修复步骤时优先展示，避免被通用提示覆盖。
        payload["hint"] = (message if "飞牛对应路径" in message or "权限" in message
                           else PERMISSION_HINTS[status])
    return JSONResponse(status_code=status, content=payload)


def error_status(message: str) -> int:
    """带路径/权限修复指引的业务错误按 403 返回，前端可统一提示。"""
    return 403 if ("飞牛对应路径" in message or "权限" in message) else 400


def boolish(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def notify_event(event_key: str, uid: str, text: str, title: str) -> None:
    """按事件给用户发一次个人通知；失败只记日志，不影响主流程。"""
    try:
        notify.notify_once(HUB.auth.db, notify.config_with_auth(CFG, HUB.auth),
                           HUB.auth, event_key, uid, text, title)
    except Exception as exc:
        core.log(f"[notify] 事件通知失败 {event_key}/{uid}: {type(exc).__name__}: {exc}")


# ---------------------------------------------------------------- 鉴权
def current_user(request: Request):
    token = request.cookies.get(COOKIE_NAME) or ""
    return HUB.auth.session_user(token) if token else None


def require_user(request: Request):
    u = current_user(request)
    if not u:
        raise ApiError(401, "请先登录：登录状态已失效，请重新登录。", need_login=True)
    # 默认 admin/admin 或管理员重置后的账号，必须改完密码才能使用业务接口。
    # 只放行改密与登出，避免弱口令会话长期有效。
    if u["must_change"] and request.url.path not in (
            "/api/v1/me/password", "/api/v1/logout"):
        raise ApiError(403, "首次登录请先修改默认密码")
    return u


def require_admin(request: Request):
    u = require_user(request)
    if u["role"] != "admin":
        raise ApiError(403, "需要管理员权限：请用管理员账号登录后台，前台成员账号无法访问管理接口")
    return u


def require_machine(request: Request) -> None:
    configured = CFG.get("token") or ""
    if configured and not secrets.compare_digest(
            request.headers.get(SECRET_TOKEN_HEADER, ""), configured):
        raise ApiError(401, "unauthorized")


def visible_groups(u) -> list[str] | None:
    """管理员默认看全部；设置 admin_view_groups 后只看指定组。"""
    if u["role"] == "admin" and not (HUB.auth.get_setting("admin_view_groups") or "").strip():
        return None
    return HUB.auth.visible_groups(u)


def scoped_groups(u, requested: str = "") -> list[str] | None:
    """请求可显式指定临时查看组，让前端切换时无需等待设置保存完成。"""
    requested = (requested or "").strip()
    if u["role"] == "admin" and requested:
        known = {g["id"] for g in HUB.auth.list_groups()}
        if requested in known:
            return [requested]
    return visible_groups(u)


def share_viewer(u) -> str | None:
    """管理员看全部时不做共享开关过滤；其余按成员身份过滤。"""
    if u["role"] == "admin" and not (HUB.auth.get_setting("admin_view_groups") or "").strip():
        return None
    return u["id"]


def privacy_viewer(u) -> str | None:
    """私密件过滤：仅普通成员/组长按归属隐藏；管理员保留管理视角。"""
    return None if u["role"] == "admin" else u["id"]


def manageable_accounts(u) -> list[str] | None:
    """当前用户可管理电商平台绑定的账号 id 列表；None 表示全部。

    规则（与思维导图一致）：
      管理员 → 全部；
      组长（已获授权）→ 本组成员 + 自己；
      普通成员 → 仅自己。
    """
    if u["role"] == "admin":
        return None
    ids = {u["id"]}
    if HUB.auth.can_manage_members(u):
        ids.update(m["id"] for m in HUB.auth.group_members(u["group_id"]))
    return list(ids)


# 快手 / 抖音 / 得物暂不启用：恢复时在这里加回，并同步 config.json 与前台列表。
PLATFORMS = ("taobao", "pdd", "jd")
# 手工录入不依赖采集器登录态，所以额外允许「其他」平台。
MANUAL_PLATFORMS = PLATFORMS + ("other",)


def can_bind(u, account: str) -> bool:
    allowed = manageable_accounts(u)
    return allowed is None or account in allowed


def validate_platform(platform: str) -> bool:
    return platform in PLATFORMS


def bindable_accounts(u) -> list[str] | None:
    return manageable_accounts(u)


def can_operate(u, key: str) -> bool:
    if not key:
        return True
    with HUB.lock:
        row = HUB.db.execute("SELECT group_id,owner_id,hidden FROM packages WHERE hub_key=?",
                             (key,)).fetchone()
        if not row:
            return False
        # 私密件只有本人（或管理员）能操作，别组成员即使拿到 key 也不能改状态。
        if row["hidden"] and u["role"] != "admin" and row["owner_id"] != u["id"]:
            return False
        if u["role"] == "admin" and not (HUB.auth.get_setting("admin_view_groups") or "").strip():
            return True
        groups = HUB.auth.visible_groups(u)
    return bool(row["group_id"] in groups)


def audit(request: Request, path: str, body: dict) -> None:
    core.log(
        f"[write] {path} key={body.get('key') or body.get('code') or '-'} "
        f"ip={request.client.host if request.client else '-'} "
        f"ua={(request.headers.get('user-agent') or '-')[:120]!r} "
        f"ref={(request.headers.get('referer') or '-')[:80]!r}"
    )


# ---------------------------------------------------------------- scrapers 代理
def scrapers_url(path: str) -> str:
    base = (CFG.get("scrapers") or {}).get("url") or "http://127.0.0.1:8791"
    return base.rstrip("/") + path


def scrapers_json(path: str, method: str = "GET", payload: dict | None = None,
                  timeout: int = 20) -> tuple[int, dict]:
    try:
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib_request.Request(
            scrapers_url(path), data=data, method=method,
            headers={"Content-Type": "application/json",
                     SECRET_TOKEN_HEADER: CFG.get("token", "")},
        )
        with urllib_request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8"))
        except Exception:
            return exc.code, {"ok": False, "error": f"HTTP {exc.code}"}
    except socket.timeout:
        core.log(f"[scrapers] 请求 {path} 超时（{timeout}s）")
        return 504, {"ok": False,
                     "error": "采集器响应超时：登录态可能已保存，请稍后刷新页面查看绑定状态；若仍未生效请重试"}
    except Exception as exc:
        core.log(f"[scrapers] 请求 {path} 失败：{exc}")
        return 502, {"ok": False, "error": "采集器暂时不可用"}


# ---------------------------------------------------------------- 应用
@asynccontextmanager
async def lifespan(app: FastAPI):
    threading.Thread(target=core.summary_loop, args=(HUB, CFG), daemon=True).start()
    threading.Thread(target=HUB._pick_batch_loop, daemon=True).start()
    threading.Thread(target=core.deferred_loop, args=(CFG,), daemon=True).start()
    threading.Thread(target=core.overdue_loop, args=(HUB, CFG), daemon=True).start()

    def _purge_loop():
        while True:
            time.sleep(3600)
            try:
                HUB.auth.purge_expired()
            except Exception as exc:
                core.log(f"[auth] 过期会话清理失败：{exc}")

    threading.Thread(target=_purge_loop, daemon=True).start()
    port_path, port_err = server_port.ensure_file()
    if port_err:
        core.log(f"[permission] 端口配置文件：{port_err}")
    else:
        core.log(f"[port] 运行端口={server_port.running_port()} "
                 f"配置端口={server_port.read_configured()} 文件={port_path}")
    # 部署后立刻把权限问题打到容器日志，避免用户点了某功能才发现问题。
    try:
        perm = HUB.auth.check_paths()
        if perm["failed"]:
            for item in perm["items"]:
                if not item["ok"]:
                    core.log(f"[permission] {item['name']}：{item['hint']}")
            core.log(f"[permission] 共 {perm['failed']} 项权限异常，修复后重启 familyparcel-hub 容器")
        else:
            core.log("[permission] 关键目录权限检查通过")
    except Exception as exc:
        core.log(f"[permission] 权限自检本身失败：{type(exc).__name__}: {exc}")
    core.log(
        f"[start] v{core.VERSION} FastAPI db={CFG.get('_db_path', '')} "
        f"dry_run={CFG.get('dry_run')} target={(CFG.get('qq_bridge') or {}).get('target')}"
    )
    yield


# Swagger / OpenAPI 默认不公开：生产环境暴露完整接口清单等于给攻击者画地图。
# 需要本地调试时设置 FP_ENABLE_DOCS=1。
_DOCS_ENABLED = os.getenv("FP_ENABLE_DOCS", "0") == "1"
app = FastAPI(
    title="FamilyParcel API", version=core.VERSION, lifespan=lifespan,
    docs_url="/docs" if _DOCS_ENABLED else None,
    redoc_url="/redoc" if _DOCS_ENABLED else None,
    openapi_url="/openapi.json" if _DOCS_ENABLED else None,
)

allowed_origins = tuple(x.strip() for x in os.getenv(
    "FP_CORS_ORIGINS",
    "http://localhost:5173,http://localhost:5174",
).split(",") if x.strip())


def _cors_allowed(origin: str, host: str, scheme: str = "") -> bool:
    """静态白名单之外，额外放行「同源但端口不同」的访问。

    服务端口可在后台修改，docker-compose 里的环境变量不会跟着变；
    同源请求用 HttpOnly + SameSite=Lax Cookie，不会引入跨站读取风险。
    """
    if origin in allowed_origins:
        return True
    try:
        parsed = urllib.parse.urlparse(origin)
        req_host = host.rsplit("@", 1)[-1].split(":")[0].strip("[]").lower()
        return (parsed.scheme in ("http", "https") and bool(parsed.hostname)
                and parsed.scheme == scheme
                and parsed.hostname.lower() == req_host)
    except Exception:
        return False


@app.middleware("http")
async def dynamic_cors(request: Request, call_next):
    origin = request.headers.get("origin") or ""
    host = request.headers.get("host") or ""
    preflight = (request.method == "OPTIONS"
                 and bool(request.headers.get("access-control-request-method")))
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    if not origin or not _cors_allowed(origin, host, proto):
        return await call_next(request)
    response = Response(status_code=204) if preflight else await call_next(request)
    response.headers["Access-Control-Allow-Origin"] = origin
    response.headers["Access-Control-Allow-Credentials"] = "true"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = (
        request.headers.get("access-control-request-headers")
        or "Authorization, Content-Type, X-Hub-Token")
    response.headers["Vary"] = "Origin"
    return response


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """统一补齐安全响应头；HTTPS 才下发 HSTS，避免本地 HTTP 调试被强制升级。"""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    # 不设置 X-Frame-Options: DENY。飞牛 fnOS 应用中心/桌面客户端通过 iframe
    # 嵌入本应用（父页面是 NAS 的 Web 桌面，与本应用不同源），DENY 会导致
    # 桌面图标打开后白屏。改由下方 CSP frame-ancestors 统一、可控地管理嵌入。
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy",
                                "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme)
    if proto.split(",")[0].strip() == "https":
        response.headers.setdefault("Strict-Transport-Security",
                                    "max-age=31536000; includeSubDomains")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "img-src 'self' data: blob: https:; "
        "font-src 'self' data: https://cdn.jsdelivr.net; "
        "connect-src 'self'; "
        # 允许被飞牛 fnOS 应用中心/桌面客户端以 iframe 嵌入（父页面是 NAS 域，
        # 与本应用不同源）。这是桌面图标/应用入口能正常打开的前提。
        "frame-ancestors *; "
        "base-uri 'self'; form-action 'self'")
    return response


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError):
    return fail(exc.status, exc.message, need_login=exc.need_login)


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    core.log(f"[error] {request.method} {request.url.path}: {type(exc).__name__}: {exc}")
    if isinstance(exc, PermissionError):
        return fail(403, str(exc) or "权限不足，请检查目录授权")
    return fail(500, "服务内部错误")


def ensure_scraper_account(uid: str, label: str) -> None:
    """确保新成员在抓取器侧有同名账号，否则他无法自助绑定电商平台。

    注册 / 邀请入组都会走这里；失败只记日志，不影响登录账号本身。
    """
    code, j = scrapers_json("/api/accounts/add", "POST", {"id": uid, "label": label or uid})
    if not j.get("ok") and "已存在" not in (j.get("error") or ""):
        core.log(f"[account-sync] 抓取器账号 {uid} 创建失败：{j.get('error')}（code={code}）")
    HUB.add_owner(uid, label or uid)


# ---------------------------------------------------------------- 公开接口
@app.get("/health")
def health(request: Request):
    u = current_user(request)
    return ok({
        "version": core.VERSION,
        "port": server_port.running_port(),
        "database": {k: v for k, v in core.db_mod.describe().items() if k != "url"},
        "auth": "session",
        "logged_in": bool(u),
        "user": ({"id": u["id"], "username": u["username"], "role": u["role"],
                  "group_id": u["group_id"], "must_change": bool(u["must_change"])}
                 if u else None),
        **HUB.stats(visible_groups(u) if u else []),
    })


@app.get("/api/v1/version")
def version():
    return ok({
        "version": core.VERSION,
        "port": server_port.running_port(),
        "changelog": [{"version": v, "date": d, "note": n} for v, d, n in core.CHANGELOG],
    })


@app.get("/qr/import-cookie")
def legacy_cookie_import():
    return fail(410, "该接口已废弃，请改用 POST /api/v1/cookie/import")


@app.get("/qr/{image_path:path}")
def qr_image(image_path: str, request: Request):
    # 只允许采集器生成的 png 文件名，禁止 ../ 之类的路径穿越去访问采集器其它接口。
    if not re.fullmatch(r"[A-Za-z0-9_\-]+\.png", image_path):
        return fail(400, "二维码文件名不合法")
    # 二维码文件名就是 <账号>_<平台>.png，不能让成员靠猜文件名看别人的码。
    account = image_path[:-4].rsplit("_", 1)[0]
    if not can_bind(current_user(request) or require_user(request), account):
        return fail(403, "无权查看该账号的二维码")
    query = request.url.query
    if query:
        pairs = [p for p in query.split("&") if p.startswith("t=") or p.startswith("v=")]
        query = "&".join(pairs)
    target = "/qr/" + image_path + (("?" + query) if query else "")
    try:
        req = request_lib_request(target)
        with urllib_request.urlopen(req, timeout=20) as r:
            data = r.read()
            ctype = r.headers.get("Content-Type", "application/octet-stream")
    except Exception as exc:
        core.log(f"[qr] 代理失败 {image_path}: {exc}")
        return fail(502, "二维码暂时不可用")
    return Response(content=data, media_type=ctype, headers={"Cache-Control": "no-store"})


def request_lib_request(path: str):
    return urllib_request.Request(scrapers_url(path), headers={SECRET_TOKEN_HEADER: CFG.get("token", "")})


@app.get("/api/v1/me")
def me(request: Request):
    u = current_user(request)
    if not u:
        # 匿名只需注册开关和组名用于下拉；组长、人数等信息不对外暴露。
        return ok({"logged_in": False,
                   "register_enabled": HUB.auth.get_setting("allow_register") == "1",
                   "groups": [{"id": g["id"], "name": g["name"]}
                              for g in HUB.auth.list_groups()]})
    avatar = HUB.auth.avatar_info(u["id"]) or {}
    return ok({
        "logged_in": True,
        "user": {"id": u["id"], "username": u["username"], "role": u["role"],
                 "group_id": u["group_id"], "must_change": bool(u["must_change"]),
                 "avatar_url": avatar.get("avatar_url", ""),
                 "avatar_color": avatar.get("avatar_color", "#6366f1"),
                 "has_avatar": avatar.get("has_avatar", False)},
        "settings": HUB.auth.all_settings(),
        "groups": HUB.auth.list_groups(),
        "visible_groups": HUB.auth.visible_groups(u),
        "can_manage_members": HUB.auth.can_manage_members(u),
        "user_groups": HUB.auth.user_groups(u["id"]),
        "notify_prefs": HUB.auth.notify_prefs(u["id"]),
    })


@app.get("/api/v1/avatar/{user_id}")
def avatar_image(user_id: str, request: Request):
    """返回用户头像：优先已上传文件，否则按用户名首字生成 SVG。"""
    require_user(request)
    info = HUB.auth.avatar_info(user_id)
    if not info:
        return Response(status_code=404)
    path = HUB.auth.avatar_path(user_id)
    if path:
        media = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                 "webp": "image/webp", "gif": "image/gif"}.get(
                     path.suffix.lower().lstrip("."), "application/octet-stream")
        return FileResponse(path, media_type=media,
                            headers={"Cache-Control": "no-store"})
    svg = default_avatar_svg(info["username"], info["avatar_color"])
    return Response(svg, media_type="image/svg+xml",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/v1/login/challenge")
def login_challenge():
    enabled_c = HUB.auth.get_setting("login_captcha") == "1"
    enabled_s = HUB.auth.get_setting("login_slide") == "1"
    data: dict = {"captcha_enabled": enabled_c, "slide_enabled": enabled_s}
    if enabled_c:
        cid, c = _new_challenge("captcha")
        data["captcha"] = {"id": cid, "image_url": c.get("image_url"), "svg": c.get("svg")}
    if enabled_s:
        sid, s = _new_challenge("slide")
        data["slide"] = {"id": sid, "bg_url": s["bg_url"], "puzzle_url": s["puzzle_url"],
                         "width": _SLIDE_W, "height": _SLIDE_H, "piece_width": _SLIDE_PIECE_W}
    return ok(data)


@app.post("/api/v1/login/slide/verify")
def login_slide_verify(request: Request, body: dict = Body(default={})):
    """服务端校验拖动结果；失败时直接换一张新拼图，前端自动替换，不再反复 400。"""
    ip = request.client.host if request.client else "-"
    if verify_throttled(ip):
        return fail(429, "验证请求过于频繁，请稍后再试")
    sid = str(body.get("slide_id") or "")
    if _verify_slide(sid, body.get("x"), body.get("duration"), body.get("trail")):
        return ok({"slide_token": _issue_slide_token()})
    new_id, s = _new_challenge("slide")
    return ok({"slide_token": "", "slide": {
        "id": new_id, "bg_url": s["bg_url"], "puzzle_url": s["puzzle_url"],
        "width": _SLIDE_W, "height": _SLIDE_H, "piece_width": _SLIDE_PIECE_W,
    }})


def _do_login(request: Request, body: dict, *, admin_only: bool = False):
    uid = (body.get("id") or "").strip().lower()
    ip = request.client.host if request.client else "-"
    if HUB.auth.get_setting("login_captcha") == "1" and not _check_challenge(
            body.get("captcha_id") or "", body.get("captcha_text") or "", "captcha"):
        return fail(400, "验证码不正确或已过期")
    if HUB.auth.get_setting("login_slide") == "1" and not _consume_slide_token(
            str(body.get("slide_token") or "")):
        return fail(400, "请完成滑块验证")
    if login_throttled(ip, uid):
        return fail(429, "登录失败次数过多，请 10 分钟后再试")
    token, msg = HUB.auth.login(uid, body.get("password") or "")
    if not token:
        return fail(401, msg)
    if admin_only:
        u = HUB.auth.session_user(token)
        if not u or u["role"] != "admin":
            HUB.auth.logout(token)   # 非管理员不能靠后台登录接口建立会话
            return fail(403, "只有管理员可以登录后台")
    login_success(ip, uid)
    resp = ok({"message": msg})
    resp.set_cookie(COOKIE_NAME, token, max_age=30 * 86400,
                    httponly=True, samesite="lax", path="/")
    return resp


@app.post("/api/v1/login")
def login(request: Request, body: dict = Body(default={})):
    return _do_login(request, body)


@app.post("/api/v1/admin/login")
def admin_login(request: Request, body: dict = Body(default={})):
    """后台专用登录接口：非管理员一律拒绝，且不建立会话。"""
    return _do_login(request, body, admin_only=True)


@app.post("/api/v1/logout")
def logout(request: Request):
    HUB.auth.logout(request.cookies.get(COOKIE_NAME) or "")
    resp = ok()
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


@app.post("/api/v1/register")
def register(body: dict = Body(default={})):
    if HUB.auth.get_setting("allow_register") != "1":
        return fail(403, "注册已关闭，请联系管理员")
    uid = (body.get("id") or "").strip().lower()
    uname = body.get("username") or uid
    # 自助注册一律不分组：只有管理员在后台建号时才能指定家庭组。
    success, msg = HUB.auth.create_user(
        uid, uname, body.get("password") or "", "user", "")
    if success:
        ensure_scraper_account(uid, uname)   # 自助注册后即可直接绑定自己的平台
    return ok() if success else fail(400, msg)


# ---------------------------------------------------------------- 机器接口
@app.post("/api/v1/report")
def report(request: Request, body: dict = Body(default={})):
    require_machine(request)
    return JSONResponse(content=HUB.report(body))


@app.post("/api/v1/alert")
def alert(request: Request, body: dict = Body(default={})):
    require_machine(request)
    text = (body.get("text") or "").strip()
    if not text:
        return fail(400, "text 不能为空")
    success = core.push(CFG, text, title=body.get("title") or "账号提醒")
    core.log(f"[alert] {text.splitlines()[0][:100]} → {'成功' if success else '失败'}")
    return ok({"sent": bool(success)})


# ---------------------------------------------------------------- 登录态过期提醒
# 采集器每 15 分钟检测一次登录态，失效时回调本接口：
#   1) 给账号主人写一条系统留言（「留言」页可见），
#   2) 按主人自己配置的渠道（Bark/Telegram/…）推一次提醒，
#   3) 用 meta 表按「账号+平台+失效日期」去重，避免 15 分钟一轮刷屏；
#      重新扫码成功后采集器会带 recovered=1 回调，清除当日标记以便下次失效还能提醒。
LOGIN_EXPIRED_NOTIFY_KEY = "login_expired_notice"


@app.post("/api/v1/login-expired")
def login_expired(request: Request, body: dict = Body(default={})):
    require_machine(request)
    account = str(body.get("account") or "").strip().lower()
    platform = str(body.get("platform") or "").strip().lower()
    display = str(body.get("display") or "").strip() or platform
    note = str(body.get("note") or "").strip()
    recovered = bool(body.get("recovered"))
    if not account or not platform:
        return fail(400, "account 和 platform 不能为空")
    user = HUB.auth.user(account)
    if not user:
        return ok({"skipped": "用户不存在"})

    # 恢复登录：清掉当日失效标记，下次再失效可以重新提醒。
    day = core.now_iso()[:10]
    mark = f"{LOGIN_EXPIRED_NOTIFY_KEY}:{account}:{platform}:{day}"
    if recovered:
        try:
            HUB.auth.db.execute("DELETE FROM meta WHERE k=?", (mark,))
            HUB.auth.db.commit()
        except Exception as exc:
            core.log(f"[login-expired] 清除提醒标记失败：{exc}")
        return ok({"cleared": True})

    # 同一账号同一平台同一天只提醒一次。
    try:
        if HUB.auth.db.execute("SELECT 1 FROM meta WHERE k=?", (mark,)).fetchone():
            return ok({"sent": False, "reason": "今日已提醒"})
    except Exception:
        pass

    uname = user["username"] or account
    reason = f"（{note}）" if note and note != f"{display}登录态已失效" else ""
    text = f"⚠️ {display}已过期，请重新扫码登录{reason}。"
    hint = f"{display}登录已过期，采集已暂停。请到「平台账号 → 重新扫码」重新登录。"
    if note:
        hint += f"\n原因：{note}"

    # 系统留言：只发给本人，不惊动组内其他人。
    gid = user["group_id"] or self_gid(account)
    try:
        HUB.auth.db.execute(
            "INSERT INTO notes(group_id,from_id,to_id,text,created_at) VALUES(?,?,?,?,?)",
            (gid, "system", account, hint, core.now_iso()))
        HUB.auth.db.commit()
    except Exception as exc:
        core.log(f"[login-expired] 写入系统留言失败：{exc}")

    # event_key 带精确时间戳，让每次真实提醒都是新事件；按天去重由上面的 mark 负责。
    # 否则恢复后再失效时，notify_once 的旧标记会把渠道通知吞掉。
    notify_event(f"login-expired:{account}:{platform}:{core.now_iso()}:{secrets.token_hex(4)}",
                 account, text, "平台登录过期")
    try:
        HUB.auth.db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (mark, core.now_iso()))
        HUB.auth.db.commit()
    except Exception as exc:
        core.log(f"[login-expired] 记录提醒标记失败：{exc}")
    core.log(f"[login-expired] {uname} · {display} 已提醒（留言+渠道）")
    return ok({"sent": True})


# ---------------------------------------------------------------- 管理员查询
@app.get("/api/v1/admin/users")
def admin_users(request: Request):
    require_admin(request)
    return ok({"users": HUB.auth.list_users()})


@app.get("/api/v1/admin/groups")
def admin_groups(request: Request):
    require_admin(request)
    return ok({"groups": HUB.auth.list_groups(), "settings": HUB.auth.all_settings()})


# ---------------------------------------------------------------- 登录后业务查询
@app.get("/api/v1/list")
def package_list(request: Request):
    u = require_user(request)
    return ok({"items": HUB.arrived_list(visible_groups(u), viewer=share_viewer(u),
                                         privacy_owner=privacy_viewer(u))})


@app.get("/api/v1/all")
def all_packages(request: Request, limit: int = 1000, group_id: str = ""):
    u = require_user(request)
    limit = max(1, min(5000, limit))
    if u["role"] == "admin":
        # 管理员持有全量看板缓存，前端按查看范围即时过滤；切换组无需等待网络。
        # 私密件也进缓存，卡片上标注「私密」，便于管理；群成员视角不会拿到别人的私密件。
        return ok({"items": HUB.all_list(limit=limit, groups=None, viewer=None)})
    return ok({"items": HUB.all_list(limit=limit, groups=scoped_groups(u, group_id),
                                     viewer=share_viewer(u),
                                     privacy_owner=privacy_viewer(u))})


@app.post("/api/v1/packages/manual")
def manual_package(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    audit(request, request.url.path, body)
    platform = str(body.get("platform") or "").strip().lower()
    code = str(body.get("pickup_code") or "").strip()
    goods = str(body.get("goods") or "").strip()
    location = str(body.get("location") or "").strip()
    gid = str(body.get("group_id") or u["group_id"] or self_gid(u["id"])).strip()
    if platform not in MANUAL_PLATFORMS:
        return fail(400, "请选择电商平台")
    if not code:
        return fail(400, "请填写取件码")
    if len(code) > 64:
        return fail(400, "取件码最长 64 个字符")
    if len(goods) > 200:
        return fail(400, "商品名称最长 200 个字符")
    if len(location) > 120:
        return fail(400, "存放点最长 120 个字符")
    if u["role"] != "admin" and not HUB.auth.is_member(u["id"], gid):
        return fail(403, "只能录入到自己所在的组")
    success, msg, result = HUB.add_manual_package(
        owner_id=u["id"], owner=u["username"], group_id=gid,
        platform=platform, pickup_code=code, goods=goods, location=location)
    if success and result:
        # 群里有人新录入取件码，通知其他成员（每件每人只发一次）。
        sender = u["username"] or u["id"]
        group = HUB.auth.db.execute("SELECT name FROM groups WHERE id=?", (gid,)).fetchone()
        group_name = group["name"] if group else gid
        place = result.get("location") or "存放点未回传"
        bits = [code, place]
        if goods:
            bits.append(goods)
        for m in HUB.auth.group_members(gid):
            if m["id"] == u["id"]:
                continue
            notify_event(f"manual:{result['key']}", m["id"],
                         f"📦 {sender} 在「{group_name}」新增取件码\n" + " · ".join(bits),
                         "群内新增取件码")
    return ok({"item": result, "message": msg}) if success else fail(500, msg)


@app.post("/api/v1/packages/location")
def update_package_location(request: Request, body: dict = Body(default={})):
    """纠正自动识别不准的存放点（菜鸟驿站 / 超市 / 取件点等）。"""
    u = require_user(request)
    audit(request, request.url.path, body)
    success, msg = HUB.set_location(
        str(body.get("key") or ""), str(body.get("location") or ""),
        actor_id=u["id"], is_admin=u["role"] == "admin")
    return ok({"message": msg}) if success else fail(400, msg)


@app.post("/api/v1/packages/pickup-code")
def update_package_pickup_code(request: Request, body: dict = Body(default={})):
    """人工补填取件码：扫不到时兜底显示，扫到真实码后自动以真实码为准。"""
    u = require_user(request)
    audit(request, request.url.path, body)
    success, msg = HUB.set_pickup_code(
        str(body.get("key") or ""), str(body.get("pickup_code") or ""),
        actor_id=u["id"], is_admin=u["role"] == "admin")
    return ok({"message": msg}) if success else fail(400, msg)


@app.post("/api/v1/packages/hidden")
def set_package_hidden(request: Request, body: dict = Body(default={})):
    """成员把自己的某一件设为私密（群里不再展示）或恢复共享。

    只有该件归属的登录账号本人、以及管理员可以操作；组长不能改别人的私密状态。
    """
    u = require_user(request)
    audit(request, request.url.path, body)
    key = str(body.get("key") or "").strip()
    hidden = bool(body.get("hidden"))
    if not key:
        return fail(400, "缺少包裹标识")
    if not can_operate(u, key):
        return fail(403, "无权操作该组的包裹")
    with HUB.lock:
        row = HUB.db.execute("SELECT owner_id FROM packages WHERE hub_key=?",
                             (key,)).fetchone()
    if not row:
        return fail(404, "包裹不存在")
    if u["role"] != "admin" and row["owner_id"] != u["id"]:
        return fail(403, "只能设置自己名下取件码的可见性")
    if not HUB.set_hidden(key, hidden):
        return fail(404, "包裹不存在")
    return ok({"key": key, "hidden": hidden,
               "message": "已设为私密，群成员看不到这一件" if hidden else "已恢复群内共享"})


@app.get("/api/v1/push")
def push_info(request: Request):
    require_admin(request)
    return ok({"target": (CFG.get("qq_bridge") or {}).get("target"),
               "dry_run": CFG.get("dry_run")})


@app.get("/api/v1/logs")
def logs(request: Request, lines: int = 300, file: str = "hub.log"):
    require_admin(request)
    n = max(20, min(2000, lines))
    return ok({"file": file, "dry_run": CFG.get("dry_run"),
               "target": (CFG.get("qq_bridge") or {}).get("target"),
               "lines": core.tail_log(n, file)})


@app.get("/api/v1/devices")
def devices(request: Request):
    require_admin(request)
    return ok({"devices": HUB.device_list()})


@app.get("/api/v1/accounts/state")
def account_state(request: Request):
    require_admin(request)
    return ok({"accounts": HUB.account_state()})


@app.get("/api/v1/scan/accounts")
def scan_accounts(request: Request):
    u = require_user(request)
    code, j = scrapers_json("/api/accounts")
    # 自助兜底：每个登录账号（包括管理员自己）都必须在抓取器侧有同名账号，
    # 否则「电商平台」页是空的，谁都没法自己添加平台。
    known = {a.get("account") for a in (j.get("accounts") or [])}
    if u["id"] not in known:
        ensure_scraper_account(u["id"], u["username"])
        code, j = scrapers_json("/api/accounts")

    if u["role"] == "admin":
        # 管理员返回全量账号及所属组，前台按当前查看范围即时过滤，切换无需等待网络。
        allowed = None
    else:
        allowed = bindable_accounts(u)

    j["qr_token"] = (CFG.get("scrapers") or {}).get("qr_token", "")
    rows = j.get("accounts") or []
    if allowed is not None:
        rows = [a for a in rows if a.get("account") in allowed]

    group_names = {g["id"]: g["name"] for g in HUB.auth.list_groups()}
    enriched = []
    for a in rows:
        uid = a.get("account") or ""
        au = HUB.auth.user(uid)
        gids = HUB.auth.user_group_ids(uid)
        item = dict(a)
        item["username"] = au["username"] if au else (a.get("label") or "")
        item["group_ids"] = gids
        item["group_names"] = [group_names.get(g, g) for g in gids]
        enriched.append(item)
    j["accounts"] = enriched
    return JSONResponse(status_code=code, content=j)


@app.get("/api/v1/scan/status")
def scan_status(request: Request, account: str = "", platform: str = ""):
    u = require_user(request)
    if not can_bind(u, account) or not validate_platform(platform):
        return fail(403, "只能查看自己账号的绑定状态")
    code, j = scrapers_json(
        f"/api/login/status?account={urllib.parse.quote(account)}"
        f"&platform={urllib.parse.quote(platform)}")
    return JSONResponse(status_code=code, content=j)


# ---------------------------------------------------------------- 用户写接口
@app.get("/api/v1/scan/assist")
def scan_assist_view(request: Request, account: str = "", platform: str = "",
                     since: str = ""):
    u = require_user(request)
    if not can_bind(u, account) or not validate_platform(platform):
        return fail(403, "只能查看自己账号的协助画面")
    # since = 前端已收到的最后一帧时间戳；采集器只在有新画面时回传 base64，
    # 避免 1.2s 一轮反复搬运几百 KB 图片把 NAS CPU 吃满。
    try:
        since_arg = str(max(0.0, float(since or 0)))
    except (TypeError, ValueError):
        since_arg = "0"
    code, j = scrapers_json(
        f"/api/login/assist?account={urllib.parse.quote(account)}"
        f"&platform={urllib.parse.quote(platform)}"
        f"&since={urllib.parse.quote(since_arg)}", timeout=30)
    return JSONResponse(status_code=code, content=j)


@app.post("/api/v1/scan/assist/action")
def scan_assist_action(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    account = str(body.get("account") or "").strip()
    platform = str(body.get("platform") or "").strip()
    if not can_bind(u, account) or not validate_platform(platform):
        return fail(403, "只能操作自己账号的协助画面")
    action = body.get("action") if isinstance(body.get("action"), dict) else {}
    # 只转发白名单字段，避免把任意结构塞进采集器。
    allowed = {k: v for k, v in action.items()
               if k in ("kind", "x", "y", "x2", "y2", "text", "key", "dy", "ms", "target")}
    if allowed.get("kind") not in ("click", "drag", "type", "press", "scroll", "wait", "navigate"):
        return fail(400, "不支持的操作类型")
    # 切手机登录页只允许白名单键名，绝不接收前端传来的 URL（防 SSRF）。
    if allowed.get("kind") == "navigate" and allowed.get("target") != "jd-h5":
        return fail(400, "不支持的登录页")
    if "text" in allowed:
        allowed["text"] = str(allowed["text"])[:200]
    if "key" in allowed:
        allowed["key"] = str(allowed["key"])[:40]
    code, j = scrapers_json("/api/login/assist/action", "POST", {
        "account": account, "platform": platform, "action": allowed})
    return JSONResponse(status_code=code, content=j)


@app.post("/api/v1/cookie/import")
def cookie_import(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    account = (body.get("account") or "").strip()
    platform = (body.get("platform") or "").strip()
    if not can_bind(u, account) or not validate_platform(platform):
        return fail(403, "只能导入自己账号的 Cookie")
    # Cookie 导入会开一次无头浏览器验证登录态，比普通接口慢得多：
    # 采集器侧页面 goto 最多 60s + 等待 3s，之前沿用 20s 会把已保存成功的请求
    # 误报成「采集器暂时不可用」。这里单独放宽到 120s。
    code, j = scrapers_json("/api/login/cookie", "POST", {
        "account": account, "platform": platform,
        "cookie": body.get("cookie") or "", "check": boolish(body.get("check", True)),
    }, timeout=120)
    return JSONResponse(status_code=code, content=j)


@app.post("/api/v1/unbind")
def unbind(request: Request, body: dict = Body(default={})):
    """成员解绑自己的电商平台；组长可解绑本组成员；管理员全部。"""
    u = require_user(request)
    account = (body.get("account") or "").strip()
    platform = (body.get("platform") or "").strip()
    if not can_bind(u, account):
        return fail(403, "只能解绑自己（或本组）的平台账号")
    if not validate_platform(platform):
        return fail(400, "不支持的平台")
    if not account or not platform:
        return fail(400, "缺少 account 或 platform")
    audit(request, request.url.path, body)
    code, j = scrapers_json("/api/login/unbind", "POST",
                            {"account": account, "platform": platform})
    return JSONResponse(status_code=code, content=j)


@app.post("/api/v1/accounts/self")
def accounts_self(request: Request, body: dict = Body(default={})):
    """成员自助补建抓取器账号（历史注册用户没有账号时用）。"""
    u = require_user(request)
    ensure_scraper_account(u["id"], (body.get("label") or u["username"] or "").strip())
    return ok({"account": u["id"], "message": "账号已就绪，可以直接绑定平台"})


@app.post("/api/v1/me/password")
def self_password(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    if u["role"] != "admin" and HUB.auth.get_setting("allow_self_edit_password") != "1":
        return fail(403, "管理员未开放自行修改密码")
    success, msg = HUB.auth.change_password(
        u["id"], body.get("old") or "", body.get("new") or "")
    return ok() if success else fail(400, msg)


@app.post("/api/v1/me/username")
def self_username(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    if u["role"] != "admin" and HUB.auth.get_setting("allow_self_edit_username") != "1":
        return fail(403, "管理员未开放自行修改用户名")
    newname = (body.get("username") or "").strip()
    success, msg = HUB.auth.update_user(u["id"], username=newname)
    if success:
        HUB.cfg["owners"][u["id"]] = newname
        HUB._save_owners()
    return ok() if success else fail(400, msg)


@app.post("/api/v1/me/avatar")
def self_avatar(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    data_url = str(body.get("data_url") or "").strip()
    m = re.match(r"^data:image/(png|jpe?g|webp|gif);base64,(.+)$",
                 data_url, re.I | re.S)
    if not m:
        return fail(400, "请上传 PNG / JPG / WebP / GIF 图片")
    ext = m.group(1).lower()
    if ext == "jpeg":
        ext = "jpg"
    try:
        raw = base64.b64decode(m.group(2), validate=True)
    except Exception:
        return fail(400, "图片数据无法解析")
    if not valid_avatar_bytes(ext, raw):
        return fail(400, "图片内容不合法，请重新选择")
    success, msg = HUB.auth.save_avatar(u["id"], ext, raw)
    if not success:
        return fail(error_status(msg), msg)
    return ok({"avatar": HUB.auth.avatar_info(u["id"])})


@app.post("/api/v1/me/avatar/reset")
def self_avatar_reset(request: Request):
    u = require_user(request)
    success, msg = HUB.auth.clear_avatar(u["id"])
    if not success:
        return fail(error_status(msg), msg)
    return ok({"avatar": HUB.auth.avatar_info(u["id"])})


# ---------------------------------------------------------------- 多群组 / 邀请码
@app.get("/api/v1/groups/mine")
def my_groups(request: Request):
    u = require_user(request)
    return ok({"groups": HUB.auth.user_groups(u["id"]),
               "visible_groups": HUB.auth.visible_groups(u)})


@app.get("/api/v1/groups/members")
def group_members(request: Request, group_id: str = ""):
    u = require_user(request)
    if u["role"] != "admin" and not HUB.auth.is_member(u["id"], group_id):
        return fail(403, "只能查看自己所在组的成员")
    return ok({"members": HUB.auth.group_members(group_id)})


@app.post("/api/v1/groups/member/remove")
def group_member_remove(request: Request, body: dict = Body(default={})):
    """组长/管理员剔除组员：成员关系解除，数据保留但移回个人空间。"""
    u = require_user(request)
    gid = (body.get("group_id") or "").strip()
    uid = (body.get("id") or "").strip().lower()
    success, msg = HUB.auth.kick_member(u["id"], uid, gid)
    if success:
        group = HUB.auth.db.execute("SELECT name FROM groups WHERE id=?", (gid,)).fetchone()
        target = HUB.auth.user(uid)
        group_name = group["name"] if group else gid
        target_name = target["username"] if target else uid
        notify_event(f"groupkick:{gid}:{uid}:{core.now_iso()}", uid,
                     f"你已被「{group_name}」的组长移出该群。你的取件记录没有被删除，"
                     "已转回你的个人空间，仍可查看。",
                     "群成员剔除")
        core.log(f"[group] {u['id']} 将 {uid} 移出 {gid}")
    return ok({"message": msg}) if success else fail(400, msg)


@app.post("/api/v1/invite/create")
def invite_create(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    kind = body.get("kind") or "group"
    gid = body.get("group_id") or u["group_id"]
    invite, msg = HUB.auth.create_invite(kind, gid, u["id"])
    return ok({"invite": invite}) if invite else fail(400, msg)


@app.get("/api/v1/invites")
def invites_mine(request: Request):
    u = require_user(request)
    return ok({"invites": HUB.auth.list_invites(u["id"])})


@app.post("/api/v1/invite/join")
def invite_join(request: Request, body: dict = Body(default={})):
    """兼容旧客户端：凭码直接入组。新版前端走 /invite/request 走确认流程。"""
    u = require_user(request)
    gid, msg = HUB.auth.join_invite(body.get("code") or "", u["id"])
    if gid:
        ensure_scraper_account(u["id"], u["username"])  # 老成员入组后也能自助绑定
    return ok({"group_id": gid, "message": msg}) if gid else fail(400, msg)


@app.post("/api/v1/invite/request")
def invite_request(request: Request, body: dict = Body(default={})):
    """凭邀请码发起入群申请：群码由本人申请，个人码由群方拉人，都需对方确认。"""
    u = require_user(request)
    req, msg = HUB.auth.request_join(
        body.get("code") or "", u["id"], body.get("group_id") or "")
    if req:
        applicant = HUB.auth.user(req["applicant_id"])
        sponsor = HUB.auth.user(req["sponsor_id"])
        applicant_name = applicant["username"] if applicant else req["applicant_id"]
        sponsor_name = sponsor["username"] if sponsor else req["sponsor_id"]
        group_name = req["group_name"]
        if req["kind"] == "apply":
            # 群码申请：群内成员都能在「待我确认」处理。
            targets = [m["id"] for m in HUB.auth.group_members(req["group_id"])
                       if m["id"] != req["applicant_id"]]
            text = f"🙋 {applicant_name} 申请加入「{group_name}」，请在「待我确认」处理"
            title = "入群申请待确认"
        else:
            # 个人码拉人：只有被拉者本人能确认。
            targets = [req["applicant_id"]]
            text = f"🙋 {sponsor_name} 邀请你加入「{group_name}」，请在「待我确认」处理"
            title = "入群邀请待确认"
        for uid in targets:
            notify_event(f"joinreq:{req['id']}", uid, text, title)
    return ok({"request": req, "message": msg}) if req else fail(400, msg)


@app.get("/api/v1/join-requests")
def join_requests(request: Request):
    u = require_user(request)
    return ok(HUB.auth.list_join_requests(u["id"]))


@app.post("/api/v1/join-request/resolve")
def join_request_resolve(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    accept = boolish(body.get("accept"))
    rid = body.get("id")
    row = HUB.auth.db.execute("SELECT * FROM join_requests WHERE id=?", (rid,)).fetchone()
    success, msg = HUB.auth.resolve_join_request(rid, u["id"], accept)
    if success and row:
        kind = row["kind"]
        applicant = HUB.auth.user(row["applicant_id"])
        applicant_name = applicant["username"] if applicant else row["applicant_id"]
        group = HUB.auth.db.execute("SELECT name FROM groups WHERE id=?",
                                    (row["group_id"],)).fetchone()
        group_name = group["name"] if group else row["group_id"]
        # 申请入群：结果是通知申请人；个人码拉人：结果是通知发起邀请的人。
        # 两种情况下，处理结果的一方本人刚操作过，不再重复推给自己。
        result_uid = row["applicant_id"] if kind == "apply" else row["sponsor_id"]
        if accept:
            if applicant:
                ensure_scraper_account(applicant["id"], applicant["username"])
            if kind == "apply":
                text = f"✅ 你已加入「{group_name}」，现在可以看到这个家庭的取件码了"
            else:
                text = f"✅ {applicant_name} 已同意加入「{group_name}」"
            notify_event(f"joinres:{rid}", result_uid, text, "入群申请结果")
            for m in HUB.auth.group_members(row["group_id"]):
                if m["id"] in (row["applicant_id"], row["sponsor_id"]):
                    continue
                notify_event(f"joinnew:{rid}", m["id"],
                             f"👋 {applicant_name} 已加入「{group_name}」",
                             "新成员加入")
        else:
            if kind == "apply":
                text = f"你加入「{group_name}」的申请未通过，如有疑问请联系群里的人"
            else:
                text = f"{applicant_name} 拒绝了加入「{group_name}」的邀请"
            notify_event(f"joinres:{rid}", result_uid, text, "入群申请结果")
    return ok({"message": msg}) if success else fail(400, msg)


@app.post("/api/v1/groups/create")
def group_create(request: Request, body: dict = Body(default={})):
    """个人创建群组，创建后自动成为组长。"""
    u = require_user(request)
    success, msg = HUB.auth.create_group_for_user(
        u["id"], body.get("id") or "", body.get("name") or "")
    return ok({"message": msg}) if success else fail(400, msg)


@app.post("/api/v1/groups/share")
def group_share(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    success, msg = HUB.auth.set_share(
        u["id"], body.get("group_id") or "", boolish(body.get("enabled")))
    return ok({"message": msg}) if success else fail(400, msg)


@app.post("/api/v1/groups/leave")
def group_leave(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    success, msg = HUB.auth.remove_membership(u["id"], body.get("group_id") or "")
    return ok({"message": msg}) if success else fail(400, msg)


@app.post("/api/v1/groups/transfer")
def group_transfer(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    success, msg = HUB.auth.transfer_leader(
        body.get("group_id") or "", u["id"], (body.get("to_id") or "").strip().lower())
    return ok({"message": msg}) if success else fail(400, msg)


@app.post("/api/v1/me/delete")
def self_delete(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    if (body.get("confirm") or "").strip().upper() != "DELETE":
        return fail(400, "请输入 DELETE 确认彻底删除账号与全部取件记录")
    success, msg = HUB.auth.delete_user(u["id"], deep=True)
    if success:
        scrapers_json("/api/accounts/remove", "POST", {"id": u["id"]})
        HUB.remove_owner(u["id"])
        resp = ok({"message": msg})
        resp.delete_cookie(COOKIE_NAME, path="/")
        return resp
    return fail(400, msg)


# ---------------------------------------------------------------- 提醒偏好
@app.get("/api/v1/me/notify")
def my_notify(request: Request):
    u = require_user(request)
    return ok({"prefs": HUB.auth.notify_prefs(u["id"]),
               "smtp_configured": bool(HUB.auth.get_setting("smtp_host"))})


@app.post("/api/v1/me/notify")
def save_notify(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    success, msg = HUB.auth.set_notify_prefs(u["id"], body.get("channels") or {})
    return ok({"message": msg}) if success else fail(400, msg)


@app.post("/api/v1/me/notify/test")
def test_notify(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    cfg = notify.config_with_auth(CFG, HUB.auth)
    channel = str(body.get("channel") or "").strip().lower()
    target = str(body.get("target") or "").strip()
    if channel:
        if channel not in notify.CHANNEL_IDS:
            return fail(400, "不支持的通知渠道")
        sent, message = notify.test_channel(cfg, channel, target)
        return ok({"result": {channel: sent}, "message": message})
    result = notify.notify_user(cfg, HUB.auth, u["id"],
                                "这是一条测试提醒 · 来自 FamilyParcel",
                                title="提醒测试", force=True)
    return ok({"result": result,
               "message": "已发送" if any(result.values()) else "没有启用任何提醒渠道"})


# ---------------------------------------------------------------- 组内留言
@app.get("/api/v1/notes")
def list_notes(request: Request, group_id: str = "", q: str = "",
               limit: int = 20, offset: int = 0):
    u = require_user(request)
    limit = max(1, min(100, limit))
    return ok(HUB.auth.notes_for_user(u["id"], group_id or None, limit,
                                      max(0, offset), q))


@app.post("/api/v1/notes")
def add_note(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    gid = body.get("group_id") or u["group_id"]
    if u["role"] != "admin" and not HUB.auth.is_member(u["id"], gid):
        return fail(403, "只能在本组留言")
    to_id = (body.get("to_id") or "").strip().lower()
    note_text = (body.get("text") or "").strip()
    success, msg, note_id = HUB.auth.add_note(gid, u["id"], to_id, note_text)
    if success:
        # 留言推送：指定接收人只通知他，否则通知组内其他成员；每条留言每人只发一次。
        recipients = ([to_id] if to_id else
                      [m["id"] for m in HUB.auth.group_members(gid)])
        recipients = [rid for rid in recipients if rid and rid != u["id"]]
        if recipients and note_text:
            sender = u["username"] or u["id"]
            digest = note_text[:120] + ("…" if len(note_text) > 120 else "")
            event = f"note:{note_id or (gid + ':' + sender + ':' + digest)}"
            for rid in recipients:
                notify_event(event, rid, f"💬 {sender} 留言：{digest}", "家庭留言")
    return ok({"message": msg}) if success else fail(400, msg)


@app.post("/api/v1/notes/read")
def read_note(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    raw = body.get("ids")
    ids = raw if isinstance(raw, list) else [body.get("id")]
    ids = [int(x) for x in ids if str(x).isdigit()][:100]
    if not ids:
        return fail(400, "请指定要标记的留言")
    for note_id in ids:
        success, msg = HUB.auth.mark_note_read(u["id"], note_id)
        if not success:
            return fail(400, msg)
    return ok({"message": "已标记为已读"})


@app.post("/api/v1/notes/read_all")
def read_all_notes(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    audit(request, request.url.path, body)
    count = HUB.auth.mark_all_notes_read(u["id"], body.get("group_id") or None,
                                         body.get("q") or "")
    return ok({"count": count, "message": f"已将 {count} 条留言标记为已读"})


@app.post("/api/v1/notes/hide")
def hide_notes(request: Request, body: dict = Body(default={})):
    """清除显示 / 恢复显示：只改 note_hides，不删除 notes。"""
    u = require_user(request)
    audit(request, request.url.path, body)
    raw = body.get("ids")
    ids = raw if isinstance(raw, list) else [body.get("id")]
    ids = [int(x) for x in ids if str(x).isdigit()][:500]
    if not ids:
        return fail(400, "请指定要处理的留言")
    hidden = bool(body.get("hidden", True))
    count = HUB.auth.hide_notes(u["id"], ids, hidden)
    return ok({"count": count,
               "message": f"已清除 {count} 条留言显示，后台记录仍保留" if hidden
               else f"已恢复 {count} 条留言显示"})


@app.post("/api/v1/notes/hide_all")
def hide_all_notes(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    audit(request, request.url.path, body)
    gid = body.get("group_id") or ""
    count = HUB.auth.hide_all_notes(u["id"], gid or None)
    return ok({"count": count,
               "message": f"已清除 {count} 条留言显示，后台记录仍保留"})


@app.get("/api/v1/admin/notes")
def admin_notes(request: Request, group_id: str = "", q: str = "",
                limit: int = 20, offset: int = 0):
    """管理员查看所有留言，包括成员清除显示后的记录。"""
    require_admin(request)
    limit = max(1, min(200, limit))
    return ok(HUB.auth.admin_notes(group_id or None, q, limit, max(0, offset)))


@app.post("/api/v1/pick")
@app.post("/api/v1/pick_key")
@app.post("/api/v1/unpick")
@app.post("/api/v1/pick_follow")
def package_action(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    audit(request, request.url.path, body)
    key = body.get("key") or ""
    if not can_operate(u, key):
        return fail(403, "无权操作该组的包裹")
    if request.url.path.endswith("/pick"):
        ev = HUB.pick_by_code(body.get("code", ""))
    elif request.url.path.endswith("/pick_key"):
        ev = HUB.pick_by_key(key)
    elif request.url.path.endswith("/unpick"):
        ev = HUB.unpick_by_key(key)
    else:
        ev = HUB.follow_platform_by_key(key)
    return ok({"event": ev}) if ev else fail(404, "包裹不存在或状态不允许")


@app.post("/api/v1/scan/start")
def scan_start(request: Request, body: dict = Body(default={})):
    u = require_user(request)
    account = body.get("account") or request.query_params.get("account", "")
    platform = body.get("platform") or request.query_params.get("platform", "")
    if not can_bind(u, account) or not validate_platform(platform):
        return fail(403, "只能绑定自己的账号")
    force = body.get("force")
    if force is None:
        force = request.query_params.get("force", "") in ("1", "true", "yes")
    if not account or not platform:
        return fail(400, "缺少 account 或 platform")
    q = urllib.parse.quote(account)
    p = urllib.parse.quote(platform)
    url = f"/api/login/start?account={q}&platform={p}" + ("&force=1" if boolish(force) else "")
    code, j = scrapers_json(url, "POST")
    return JSONResponse(status_code=code, content=j)


# ---------------------------------------------------------------- 成员创建（管理员 / 组长共用）
def create_member(uid: str, uname: str, password: str, role: str,
                  group_id: str, actor: str) -> tuple[bool, str]:
    """创建成员并同步抓取器账号 / 显示名 / 历史数据组归属。"""
    group_id = (group_id or "").strip()
    success, msg = HUB.auth.create_user(uid, uname, password, role, group_id)
    if not success:
        return False, msg
    # 未分组账号不能当组长（组长必须属于某个家庭组）。
    if role == "leader" and group_id:
        HUB.auth.set_group_leader(group_id, uid)
    code, j = scrapers_json("/api/accounts/add", "POST", {"id": uid, "label": uname})
    if not j.get("ok"):
        core.log(f"[{actor}] 用户 {uid} 已建，但抓取器账号同步失败：{j.get('error')}")
    HUB.add_owner(uid, uname)
    # 新账号没有历史件；仅在明确指定组时才回填，避免把未分组的件错误共享出去。
    if group_id:
        HUB.db.execute("UPDATE packages SET group_id=? WHERE owner=?", (group_id, uname))
        HUB.db.commit()
    return True, "已创建账号"


def remove_member(uid: str, actor: str) -> tuple[bool, str]:
    """删除成员并清理抓取器账号 / 显示名台账。"""
    success, msg = HUB.auth.delete_user(uid)
    if success:
        code, j = scrapers_json("/api/accounts/remove", "POST", {"id": uid})
        if not j.get("ok") and "不存在" not in (j.get("error") or ""):
            core.log(f"[{actor}] 用户 {uid} 已删，但抓取器账号清理失败：{j.get('error')}")
        HUB.remove_owner(uid)
    return success, msg


# ---------------------------------------------------------------- 组长接口（本组成员）
def require_leader(request: Request):
    u = require_user(request)
    if not HUB.auth.can_manage_members(u):
        raise ApiError(403, "需要组长权限")
    return u


@app.get("/api/v1/leader/members")
def leader_members(request: Request):
    u = require_leader(request)
    with HUB.lock:
        g = HUB.auth.db.execute("SELECT name FROM groups WHERE id=?",
                                (u["group_id"],)).fetchone()
    return ok({"group": {"id": u["group_id"], "name": g["name"] if g else u["group_id"]},
               "members": HUB.auth.group_members(u["group_id"])})


@app.post("/api/v1/leader/user/add")
def leader_user_add(request: Request, body: dict = Body(default={})):
    u = require_leader(request)
    uid = (body.get("id") or "").strip().lower()
    uname = (body.get("username") or "").strip() or uid
    success, msg = create_member(uid, uname, body.get("password") or "",
                                 "user", u["group_id"], "leader")
    return ok() if success else fail(400, msg)


@app.post("/api/v1/leader/user/remove")
def leader_user_remove(request: Request, body: dict = Body(default={})):
    u = require_leader(request)
    uid = (body.get("id") or "").strip().lower()
    target = HUB.auth.user(uid)
    if not target or target["group_id"] != u["group_id"]:
        return fail(400, "只能删除本组成员")
    if uid == u["id"] or target["role"] in ("admin", "leader"):
        return fail(400, "不能删除自己、管理员或组长")
    success, msg = remove_member(uid, "leader")
    return ok() if success else fail(400, msg)


# ---------------------------------------------------------------- 管理员写接口
@app.post("/api/v1/admin/user/add")
def admin_user_add(request: Request, body: dict = Body(default={})):
    require_admin(request)
    uid = (body.get("id") or "").strip().lower()
    uname = (body.get("username") or "").strip() or uid
    # 后台可以选组，也可以留空（未分组）；不再强制落到默认家庭。
    group_id = body.get("group_id") or ""
    success, msg = create_member(
        uid, uname, body.get("password") or "", body.get("role") or "user",
        group_id, "admin")
    return ok() if success else fail(400, msg)


@app.post("/api/v1/admin/user/update")
@app.post("/api/v1/admin/user/password")
def admin_user_update(request: Request, body: dict = Body(default={})):
    require_admin(request)
    uid = (body.get("id") or "").strip()
    if request.url.path.endswith("/password"):
        success, msg = HUB.auth.set_password(
            uid, body.get("password") or "", boolish(body.get("must_change")))
    else:
        fields = {k: body[k] for k in ("username", "role", "group_id", "disabled")
                  if k in body}
        success, msg = HUB.auth.update_user(uid, **fields)
        if success and "role" in fields:
            nu0 = HUB.auth.user(uid)
            if fields["role"] == "leader":
                if nu0["group_id"]:
                    HUB.auth.set_group_leader(nu0["group_id"], uid)
                else:
                    success = False
                    msg = "未分组账号不能设为组长，请先在后台分配家庭组"
            elif nu0["role"] != "leader":
                with HUB.lock:
                    HUB.auth.db.execute("UPDATE groups SET leader_id=NULL WHERE leader_id=?", (uid,))
                    HUB.auth.db.commit()
        if success:
            nu = HUB.auth.user(uid)
            if "username" in fields:
                HUB.cfg["owners"][uid] = nu["username"]
                HUB._save_owners()
            if "group_id" in fields:
                with HUB.lock:
                    HUB.auth.db.execute(
                        "DELETE FROM memberships WHERE user_id=? AND group_id<>?",
                        (uid, nu["group_id"]))
                    gid = nu["group_id"] or self_gid(uid)
                    HUB.db.execute("UPDATE packages SET group_id=? WHERE owner=?",
                                   (gid, nu["username"]))
                    HUB.db.commit()
    return ok() if success else fail(400, msg)


@app.post("/api/v1/admin/user/remove")
def admin_user_remove(request: Request, body: dict = Body(default={})):
    require_admin(request)
    uid = (body.get("id") or "").strip()
    success, msg = remove_member(uid, "admin")
    return ok() if success else fail(400, msg)


@app.post("/api/v1/admin/user/avatar/reset")
def admin_user_avatar_reset(request: Request, body: dict = Body(default={})):
    require_admin(request)
    uid = (body.get("id") or "").strip()
    if not HUB.auth.user(uid):
        return fail(400, "账号不存在")
    success, msg = HUB.auth.clear_avatar(uid)
    if not success:
        return fail(error_status(msg), msg)
    return ok({"avatar": HUB.auth.avatar_info(uid)})


@app.get("/api/v1/admin/permission-check")
def admin_permission_check(request: Request):
    """管理员手动复查权限：部署完成或改过目录权限后可点后台「重新检查」。"""
    require_admin(request)
    return ok({"permission": HUB.auth.check_paths()})


@app.post("/api/v1/admin/group/add")
def admin_group_add(request: Request, body: dict = Body(default={})):
    require_admin(request)
    success, msg = HUB.auth.create_group(body.get("id") or "", body.get("name") or "")
    return ok() if success else fail(400, msg)


@app.post("/api/v1/admin/group/rename")
def admin_group_rename(request: Request, body: dict = Body(default={})):
    require_admin(request)
    success, msg = HUB.auth.rename_group(body.get("id") or "", body.get("name") or "")
    return ok() if success else fail(400, msg)


@app.post("/api/v1/admin/group/remove")
def admin_group_remove(request: Request, body: dict = Body(default={})):
    require_admin(request)
    success, msg = HUB.auth.delete_group(body.get("id") or "")
    return ok() if success else fail(400, msg)


@app.post("/api/v1/admin/group/leader")
def admin_group_leader(request: Request, body: dict = Body(default={})):
    require_admin(request)
    success, msg = HUB.auth.set_group_leader(
        body.get("id") or "", (body.get("leader_id") or "").strip().lower())
    return ok() if success else fail(400, msg)


@app.post("/api/v1/admin/group/invite")
def admin_group_invite(request: Request, body: dict = Body(default={})):
    require_admin(request)
    success, msg = HUB.auth.set_group_invite(
        body.get("id") or "", boolish(body.get("enabled")))
    return ok() if success else fail(400, msg)


def _port_info(request: Request, *, restarting: bool = False) -> dict:
    running = server_port.running_port()
    configured = server_port.read_configured()
    scheme = request.url.scheme
    host = request.url.hostname or "localhost"
    managed = server_port.port_managed()
    external = server_port.external_port()
    # 托管部署的访问地址以宿主映射为准，避免后台显示 8793 而实际是 8794。
    visible_port = external or request.url.port or running
    return {
        "default_port": server_port.DEFAULT_PORT,
        "running_port": running,
        "configured_port": configured,
        "needs_restart": running != configured,
        "auto_restart": server_port.auto_restart_enabled(),
        "managed": managed,
        "external_port": external,
        "access_port": visible_port,
        "port_file": str(server_port.port_file()),
        "host_path": host_path_hint(server_port.port_file()),
        "reserved_ports": list(server_port.reserved_ports()),
        "restart_url": f"{scheme}://{host}:{visible_port}/admin/",
        "front_url": f"{scheme}://{host}:{visible_port}/",
        "restarting": restarting,
    }


@app.get("/api/v1/admin/server/port")
def admin_server_port_info(request: Request):
    require_admin(request)
    return ok({"port": _port_info(request)})


@app.post("/api/v1/admin/server/port")
def admin_server_port_update(request: Request, body: dict = Body(default={})):
    require_admin(request)
    if server_port.port_managed():
        # 单镜像里 API 固定监听 8793；写 server.port 不会改变外部映射，
        # 反而让进程空重启一次，所以直接拒绝并给出真正能改的地方。
        return fail(400, "单镜像 / 飞牛安装下，外部访问端口由安装向导或 Docker -p 映射控制，"
                         "容器内固定 8793。请在飞牛应用中心「设置 → 访问端口」修改，"
                         "或重建容器时调整端口映射；此处不能改。")
    try:
        want = server_port.normalize(body.get("port"))
    except ValueError as exc:
        return fail(400, str(exc))

    current = server_port.read_configured()
    running = server_port.running_port()
    if want == current and want == running:
        return ok({"port": _port_info(request), "message": "端口未变化，无需重启"})

    if want != running and not server_port.port_available(want):
        return fail(400, f"端口 {want} 已被其他程序占用，请释放该端口或换一个端口")

    try:
        server_port.write_port(want)
        HUB.auth.set_setting("server_port", str(want))
    except PermissionError as exc:
        # 端口文件写失败时回滚，避免下次启动仍用新端口。
        try:
            server_port.write_port(current)
        except Exception:
            pass
        return fail(403, str(exc))
    except Exception as exc:
        try:
            server_port.write_port(current)
        except Exception:
            pass
        core.log(f"[port] 保存端口设置失败：{type(exc).__name__}: {exc}")
        return fail(500, "端口设置保存失败，请查看容器日志")

    restarting = False
    if want != running:
        restarting = server_port.schedule_restart()
    core.log(f"[port] 管理员将服务端口 {running} → {want}；"
             f"{'已调度自动重启' if restarting else '需手动重启容器后生效'}")
    info = _port_info(request, restarting=restarting)
    message = (f"端口已改为 {want}，服务正在重启，请用 {info['restart_url']} 重新打开"
               if restarting else
               f"端口已保存为 {want}，请重启服务（容器）后生效")
    return ok({"port": info, "message": message})


@app.post("/api/v1/admin/settings")
def admin_settings(request: Request, body: dict = Body(default={})):
    require_admin(request)
    for k in ("allow_register", "allow_self_edit_password", "allow_self_edit_username",
              "login_captcha", "login_slide"):
        if k in body:
            HUB.auth.set_setting(k, "1" if boolish(body[k]) else "0")
    for k in ("admin_view_groups", "smtp_host", "smtp_port", "smtp_user",
              "smtp_pass", "smtp_from", "overdue_hours"):
        if k in body:
            HUB.auth.set_setting(k, str(body[k] or ""))
    moved = 0
    if "avatar_dir" in body:
        new_dir = str(body.get("avatar_dir") or "").strip() or "avatars"
        moved, err = HUB.auth.set_avatar_dir(new_dir)
        if err:
            return fail(403, err)
    return ok({"settings": HUB.auth.all_settings(), "avatar_files_moved": moved})


@app.post("/api/v1/admin/notify/test")
def admin_notify_test(request: Request, body: dict = Body(default={})):
    require_admin(request)
    cfg = notify.config_with_auth(CFG, HUB.auth)
    # 允许直接测试表单里尚未保存的 SMTP 配置；密码留空时沿用已保存值。
    for key in ("smtp_host", "smtp_port", "smtp_user", "smtp_from"):
        if key in body:
            cfg[key] = str(body[key] or "")
    if str(body.get("smtp_pass") or ""):
        cfg["smtp_pass"] = str(body["smtp_pass"])
    sent, message = notify.test_channel(cfg, "email", str(body.get("target") or ""))
    return ok({"success": sent, "message": message}) if sent else fail(400, message)


@app.post("/api/v1/push_target")
def push_target(request: Request, body: dict = Body(default={})):
    require_admin(request)
    target = HUB.set_push_target(body.get("target", ""))
    return ok({"target": target}) if target else fail(400, "target 只能是 me 或 group")


@app.post("/api/v1/test_push")
def test_push(request: Request):
    require_admin(request)
    success = core.push(
        CFG, "这是一条测试消息 · 来自 parcel-hub\n如果你看到它，说明推送链路是通的。",
        title="测试推送", force=True)
    core.log(f"[test_push] 结果={success} dry_run={CFG.get('dry_run')} "
             f"target={(CFG.get('qq_bridge') or {}).get('target')}")
    return ok({"dry_run": CFG.get("dry_run"),
               "target": (CFG.get("qq_bridge") or {}).get("target")})


@app.post("/api/v1/accounts/add")
def accounts_add(request: Request, body: dict = Body(default={})):
    require_admin(request)
    aid = (body.get("id") or "").strip().lower()
    label = (body.get("label") or "").strip()
    if not aid:
        return fail(400, "账号 id 不能为空")
    if not re.fullmatch(r"[a-z0-9_]{2,24}", aid):
        return fail(400, "账号 id 只能用 2-24 位小写字母、数字或下划线")
    code, j = scrapers_json("/api/accounts/add", "POST", {"id": aid, "label": label or aid})
    if j.get("ok"):
        HUB.add_owner(aid, label or aid)
    return JSONResponse(status_code=code, content=j)


@app.post("/api/v1/accounts/update")
def accounts_update(request: Request, body: dict = Body(default={})):
    require_admin(request)
    aid = (body.get("id") or "").strip()
    success, msg = HUB.set_account_label(aid, body.get("label") or "")
    if not success:
        return fail(400, msg)
    return ok({"message": msg,
               "account": {"id": aid, "label": (CFG.get("owners") or {}).get(aid, "")}})


@app.post("/api/v1/accounts/toggle")
def accounts_toggle(request: Request, body: dict = Body(default={})):
    require_admin(request)
    aid = (body.get("id") or "").strip()
    want = body.get("enabled")
    if not isinstance(want, bool):
        return fail(400, "enabled 必须是 true/false")
    success, msg = HUB.set_account_disabled(aid, disabled=(not want))
    if not success:
        return fail(400, msg)
    return ok({"message": msg, "account": {"id": aid, "disabled": not want}})


@app.post("/api/v1/accounts/remove")
def accounts_remove(request: Request, body: dict = Body(default={})):
    require_admin(request)
    aid = (body.get("id") or "").strip()
    if not aid:
        return fail(400, "缺少 id")
    code, j = scrapers_json("/api/accounts/remove", "POST", {"id": aid})
    if j.get("ok"):
        HUB.remove_owner(aid)
    elif "不存在" in (j.get("error") or "") and aid in (CFG.get("owners") or {}):
        HUB.remove_owner(aid)
        return ok({"message": "已从账号台账移除（抓取器侧本就没有该账号）", "removed": aid})
    return JSONResponse(status_code=code, content=j)


# ---------------------------------------------------------------- 单端口静态入口
# 源码仍然三项目隔离；生产构建产物由本服务统一托管，浏览器只访问 8793 一个端口。
ADMIN_DIST = Path(os.getenv("FP_ADMIN_DIST", "/app/admin"))
FRONT_DIST = Path(os.getenv("FP_FRONTEND_DIST", "/app/frontend"))

if ADMIN_DIST.is_dir():
    @app.get("/admin", include_in_schema=False)
    def admin_home(request: Request):
        u = current_user(request)
        if u and u["role"] != "admin":
            return RedirectResponse("/", status_code=302)
        return RedirectResponse("/admin/")

    @app.middleware("http")
    async def admin_page_guard(request: Request, call_next):
        """后台静态页只允许管理员（或未登录时看到登录页）；非管理员直接回前台。"""
        path = request.url.path
        if path == "/admin" or path.startswith("/admin/"):
            u = current_user(request)
            if u and u["role"] != "admin":
                return RedirectResponse("/", status_code=302)
        return await call_next(request)

    app.mount("/admin", StaticFiles(directory=str(ADMIN_DIST), html=True), name="admin")
else:
    core.log(f"[static] 后台构建目录不存在，跳过挂载：{ADMIN_DIST}")

if FRONT_DIST.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONT_DIST), html=True), name="frontend")
else:
    core.log(f"[static] 前台构建目录不存在，跳过挂载：{FRONT_DIST}")

