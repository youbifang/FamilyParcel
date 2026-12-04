"""用户侧提醒渠道：Bark / 邮箱 / Telegram / 企业微信 / 钉钉 / 自定义 Webhook。

与原有的 qq_bridge 群机器人推送并存：qq_bridge 是全局通知，这里是
「每个成员自己勾选、自己填目标」的提醒，超时未取件会按这里的设置发送。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import re
import smtplib
import ssl
import time
import urllib.parse
import urllib.request
from email.header import Header
from email.mime.text import MIMEText

from . import core

EMAIL_RE = re.compile(r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")
BARK_KEY_RE = re.compile(r"^[A-Za-z0-9_\-]{6,128}$")
TELEGRAM_TARGET_RE = re.compile(r"^(\d{6,15}:[A-Za-z0-9_-]{30,})\|(-?\d{5,15})$")
CHANNEL_IDS = ("bark", "email", "telegram", "wecom", "dingtalk", "webhook")
# 部分自建服务（如自建 Bark 及其前置反代/CDN/WAF）会屏蔽 urllib 默认的
# 「Python-urllib/x.y」User-Agent，返回 403；官方 api.day.app 无此限制。
# 统一带一个常见的浏览器 UA，避免自建渠道发送失败（官方渠道同样兼容）。
HTTP_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/120.0.0.0 Safari/537.36"),
    "Accept": "*/*",
}
CHANNEL_LABELS = {
    "bark": "Bark 地址", "email": "邮箱地址", "telegram": "Telegram Token|Chat ID",
    "wecom": "企业微信机器人地址", "dingtalk": "钉钉机器人地址", "webhook": "Webhook 地址",
}


def _public_http_url(url: str) -> str | None:
    """仅允许公网 http(s) URL，挡掉 127.0.0.1 / 169.254.169.254 等内网 SSRF。"""
    try:
        p = urllib.parse.urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return None
        if p.username or p.password:
            return None
        try:
            addr = ipaddress.ip_address(p.hostname)
            if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved:
                return None
        except ValueError:
            # 域名：Bark 官方域名或用户自建公网域名，运行时由系统解析。
            if not re.fullmatch(r"[A-Za-z0-9.\-]+", p.hostname):
                return None
        return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, p.query, ""))
    except Exception:
        return None


def _bark_key(target: str) -> str:
    """从 Bark 目标里取出推送 Key（URL 取路径第一段，裸串取自身）。"""
    raw = (target or "").strip().rstrip("/")
    if raw.startswith(("http://", "https://")):
        return urllib.parse.urlsplit(raw).path.strip("/").split("/")[0]
    return raw


def _bark_endpoint(target: str) -> str | None:
    """把用户填的 Bark 目标规整为「只含 origin 的 POST 基地址」。

    Bark 官方支持 /:key/:body、/:key/:title/:body 等路径格式，服务端会优先解析
    URL 路径里的 title/body。若用户把文档示例（如 https://api.day.app/KEY/title/body）
    整串填进来，推送正文就会被路径里的字面量 title/body 覆盖。这里统一剥离路径，
    只保留 scheme + netloc，正文一律走 JSON body，杜绝此类问题。
    """
    target = (target or "").strip().rstrip("/")
    if not target:
        return None
    if target.startswith(("http://", "https://")):
        safe = _public_http_url(target)
        if not safe:
            return None
        parts = urllib.parse.urlsplit(safe)
        # 自建 Bark 服务可能是 https://host:port，只保留 scheme + netloc。
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, "", "", ""))
    if BARK_KEY_RE.fullmatch(target):
        return "https://api.day.app"
    return None


def send_bark(target: str, text: str, title: str = "") -> bool:
    endpoint = _bark_endpoint(target)
    if not endpoint:
        core.log("[notify] Bark 地址被拒绝：只允许公网 http(s) 地址或合法推送 Key")
        return False
    key = _bark_key(target)
    if not key or not BARK_KEY_RE.fullmatch(key):
        core.log("[notify] Bark 推送 Key 格式不正确")
        return False
    url = endpoint.rstrip("/") + "/" + key
    payload = json.dumps(
        {"title": title or "FamilyParcel", "body": text,
         "group": "取件提醒", "sound": "minuet"},
        ensure_ascii=False).encode("utf-8")
    try:
        req = urllib.request.Request(
            url, data=payload,
            headers={**HTTP_HEADERS, "Content-Type": "application/json; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=12) as r:
            return 200 <= r.status < 300
    except Exception as exc:
        core.log(f"[notify] Bark 发送失败：{exc}")
        return False


def _post_json(url: str, payload: dict, *, headers: dict | None = None,
               timeout: int = 12) -> dict | None:
    """POST JSON 并解析 JSON 响应；非 2xx 或非 JSON 返回 None。"""
    req = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={**HTTP_HEADERS, "Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if not (200 <= resp.status < 300):
                return None
            body = resp.read().decode("utf-8", "replace")
            return json.loads(body) if body.strip() else {}
    except Exception as exc:
        core.log(f"[notify] 请求失败 {urllib.parse.urlsplit(url).hostname}: {exc}")
        return None


def send_telegram(target: str, text: str, title: str = "") -> bool:
    m = TELEGRAM_TARGET_RE.fullmatch((target or "").strip())
    if not m:
        return False
    token, chat_id = m.groups()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        data = urllib.parse.urlencode({
            "chat_id": chat_id,
            "text": f"{title or 'FamilyParcel'}\n{text}",
        }).encode()
        req = urllib.request.Request(
            url, data=data,
            headers={**HTTP_HEADERS, "Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            body = json.loads(resp.read().decode("utf-8", "replace"))
            return bool(body.get("ok"))
    except Exception as exc:
        core.log(f"[notify] Telegram 发送失败：{exc}")
        return False


def send_wecom(target: str, text: str, title: str = "") -> bool:
    safe = _public_http_url((target or "").strip())
    if not safe:
        return False
    parts = urllib.parse.urlsplit(safe)
    if parts.hostname != "qyapi.weixin.qq.com" or not urllib.parse.parse_qs(parts.query).get("key"):
        return False
    result = _post_json(safe, {"msgtype": "text",
                               "text": {"content": f"{title or 'FamilyParcel'}\n{text}"}})
    return bool(result and result.get("errcode") == 0)


def send_dingtalk(target: str, text: str, title: str = "") -> bool:
    safe = _public_http_url((target or "").strip())
    if not safe:
        return False
    parts = urllib.parse.urlsplit(safe)
    if parts.hostname != "oapi.dingtalk.com":
        return False
    query = urllib.parse.parse_qs(parts.query)
    token = (query.get("access_token") or [""])[0]
    if not token:
        return False
    secret = (query.get("secret") or [""])[0]
    params = {"access_token": token}
    if secret:
        timestamp = str(int(time.time() * 1000))
        sign = base64.b64encode(hmac.new(
            secret.encode(), f"{timestamp}\n{secret}".encode(),
            hashlib.sha256).digest()).decode()
        params.update({"timestamp": timestamp, "sign": sign})
    url = urllib.parse.urlunsplit((
        parts.scheme, parts.netloc, parts.path,
        urllib.parse.urlencode(params), ""))
    result = _post_json(url, {"msgtype": "text",
                              "text": {"content": f"{title or 'FamilyParcel'}\n{text}"}})
    return bool(result and result.get("errcode") == 0)


def send_email(cfg: dict, target: str, text: str, title: str = "") -> bool:
    host = (cfg.get("smtp_host") or "").strip()
    user = (cfg.get("smtp_user") or "").strip()
    password = cfg.get("smtp_pass") or ""
    try:
        port = int(cfg.get("smtp_port") or 465)
    except (TypeError, ValueError):
        core.log("[notify] SMTP 端口不是合法数字，已拒绝")
        return False
    sender = (cfg.get("smtp_from") or user).strip()
    if not (host and target and sender):
        return False
    if not EMAIL_RE.fullmatch(target) or not EMAIL_RE.fullmatch(sender):
        core.log("[notify] 邮箱地址格式不合法，已拒绝")
        return False
    msg = MIMEText(text, "plain", "utf-8")
    msg["Subject"] = Header(title or "FamilyParcel 取件提醒", "utf-8")
    msg["From"] = sender
    msg["To"] = target
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=15,
                                  context=ssl.create_default_context()) as smtp:
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=15) as smtp:
                smtp.starttls(context=ssl.create_default_context())
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg)
        return True
    except Exception as exc:
        core.log(f"[notify] 邮件发送失败：{exc}")
        return False


def send_webhook(target: str, text: str, title: str = "") -> bool:
    safe = _public_http_url((target or "").strip())
    if not safe:
        core.log("[notify] Webhook 地址被拒绝：只允许公网 http(s) URL")
        return False
    target = safe
    payload = json.dumps({"title": title or "FamilyParcel", "text": text},
                         ensure_ascii=False).encode("utf-8")
    try:
        req = urllib.request.Request(
            target, data=payload,
            headers={**HTTP_HEADERS, "Content-Type": "application/json; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=12) as r:
            return 200 <= r.status < 300
    except Exception as exc:
        core.log(f"[notify] Webhook 发送失败：{exc}")
        return False


CHANNELS = {
    "bark": send_bark, "email": None, "telegram": send_telegram,
    "wecom": send_wecom, "dingtalk": send_dingtalk, "webhook": send_webhook,
}


def dispatch(cfg: dict, auth, channel: str, target: str,
             text: str, title: str = "") -> bool:
    if channel == "email":
        return send_email(cfg, target, text, title)
    fn = CHANNELS.get(channel)
    return bool(fn and fn(target, text, title))


def notify_user(cfg: dict, auth, uid: str, text: str, title: str = "",
                *, overdue_only: bool = False, force: bool = False) -> dict:
    """按用户偏好发送所有已启用渠道；返回每个渠道的结果。"""
    prefs = auth.notify_prefs(uid)
    if overdue_only and not prefs.get("overdue_only", True):
        return {}
    result = {}
    for channel in CHANNEL_IDS:
        c = prefs.get(channel) or {}
        if c.get("enabled") and c.get("target"):
            result[channel] = dispatch(cfg, auth, channel, c["target"], text, title)
    if result:
        core.log(f"[notify] {uid} {title or '提醒'} → {result}")
    return result


def notify_once(db, cfg: dict, auth, event_key: str, uid: str,
                text: str, title: str = "", *, overdue_only: bool = False) -> bool:
    """同一事件 + 同一用户只推送一次，用 meta 表记录，重启后也不会重复。

    event_key 由调用方保证唯一（例如 note:<id>、arrive:<hub_key>、join:<req_id>）。
    已处理过直接返回 False；发送失败也记账，避免后续轮询反复重试同一件事。
    """
    mark = f"notify:{event_key}:{uid}"
    try:
        if db.execute("SELECT 1 FROM meta WHERE k=?", (mark,)).fetchone():
            return False
    except Exception:
        # 极老的数据库可能没有 meta 表：仍发送，只是无法去重。
        pass
    try:
        notify_user(cfg, auth, uid, text, title, overdue_only=overdue_only)
    finally:
        try:
            db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)",
                       (mark, core.now_iso()))
            db.commit()
        except Exception as exc:
            core.log(f"[notify] 事件去重记录失败 {mark}: {exc}")
    return True


# ---------------------------------------------------------------- 配置测试
SETTING_KEYS = ("smtp_host", "smtp_port", "smtp_user", "smtp_pass", "smtp_from", "overdue_hours")


def config_with_auth(cfg: dict, auth) -> dict:
    """把管理员在后台保存的设置覆盖到运行时配置，避免修改后不生效。"""
    merged = dict(cfg or {})
    for key in SETTING_KEYS:
        value = auth.get_setting(key)
        if value is not None and str(value) != "":
            merged[key] = value
    return merged


class NotifyTestError(ValueError):
    """配置测试时可直接展示给用户的错误。"""


def _validate_channel_target(channel: str, target: str) -> None:
    if not target:
        raise NotifyTestError("请先填写目标地址")
    if channel == "bark":
        if not _bark_endpoint(target):
            raise NotifyTestError(
                "Bark 地址必须是公网 http(s) 地址或合法推送 Key（6-128 位字母、数字、_、-）")
        key = _bark_key(target)
        if not key or not BARK_KEY_RE.fullmatch(key):
            raise NotifyTestError("Bark 推送 Key 格式不正确（路径第一段应为 Key）")
    elif channel == "email":
        if not EMAIL_RE.fullmatch(target):
            raise NotifyTestError("邮箱地址格式不正确")
    elif channel == "telegram":
        if not TELEGRAM_TARGET_RE.fullmatch(target):
            raise NotifyTestError("Telegram 格式为「机器人 Token|Chat ID」，中间用竖线分隔")
    elif channel == "wecom":
        safe = _public_http_url(target)
        parts = urllib.parse.urlsplit(safe) if safe else None
        if not parts or parts.hostname != "qyapi.weixin.qq.com" or not urllib.parse.parse_qs(parts.query).get("key"):
            raise NotifyTestError("企业微信地址应为 qyapi.weixin.qq.com 的机器人 Webhook，且带 key 参数")
    elif channel == "dingtalk":
        safe = _public_http_url(target)
        parts = urllib.parse.urlsplit(safe) if safe else None
        if not parts or parts.hostname != "oapi.dingtalk.com" or not urllib.parse.parse_qs(parts.query).get("access_token"):
            raise NotifyTestError("钉钉地址应为 oapi.dingtalk.com 的机器人 Webhook，且带 access_token")
    elif channel == "webhook":
        if not _public_http_url(target):
            raise NotifyTestError("Webhook 必须是公网 http(s) 地址")
    else:
        raise NotifyTestError("不支持的通知渠道")


def test_channel(cfg: dict, channel: str, target: str,
                 text: str = "这是一条测试提醒 · 来自 FamilyParcel",
                 title: str = "通知配置测试") -> tuple[bool, str]:
    """用给定的当前表单配置发送一条测试消息，返回 (是否成功, 说明)。"""
    channel = (channel or "").strip().lower()
    target = (target or "").strip()
    try:
        _validate_channel_target(channel, target)
        if channel == "email":
            if not (cfg.get("smtp_host") or "").strip():
                raise NotifyTestError("尚未配置 SMTP 主机")
            if not ((cfg.get("smtp_from") or cfg.get("smtp_user") or "").strip()):
                raise NotifyTestError("尚未配置发件地址")
            success = send_email(cfg, target, text, title)
        else:
            success = dispatch(cfg, None, channel, target, text, title)
    except NotifyTestError as exc:
        return False, str(exc)
    except Exception as exc:
        core.log(f"[notify] 配置测试异常：{type(exc).__name__}: {exc}")
        return False, f"测试失败：{type(exc).__name__}"
    if success:
        return True, "测试消息已发送，请检查是否收到"
    return False, "发送失败，请检查配置、网络或目标地址"
