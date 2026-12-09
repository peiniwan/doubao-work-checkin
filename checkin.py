#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""豆包工作 每日签到（服务器版）

不依赖本机豆包客户端：把一份 Cookie 注入无头浏览器，伪造客户端 UA 通过
活动页的「仅限电脑版」校验，点掉「每日签到」领 200 额度（周一 400）。

用法:
    python checkin.py                 # 签一次，输出一行 JSON
    python checkin.py --dry-run       # 只探测能不能签，不点
    python checkin.py --loop          # 常驻：签完等明天 9:20，失败 1 小时后重试

环境变量:
    DOUBAO_COOKIE        Cookie 内容（"a=1; b=2" 或 JSON 数组，必填）
    DOUBAO_COOKIE_FILE   从文件读 Cookie（DOUBAO_COOKIE 为空时生效）
    DOUBAO_ACTIVITY_URL  活动页地址，默认 https://www.doubao.com/pc/agent-explore
    DOUBAO_CLIENT_UA_VERSION  客户端 UA 版本号，默认 2.33.3
    DOUBAO_WAIT_MS       页面加载后等待毫秒，默认 7000
    DOUBAO_BUDGET_SECONDS  单次运行时间预算，默认 300
    DOUBAO_POLL_SECONDS  失败重试间隔，默认 3600
    DOUBAO_DATA_DIR      数据目录，默认 ./data
    DOUBAO_NOTIFY        通知通道，逗号分隔: serverchan,wecom,feishu,telegram,bark,webhook
    DOUBAO_NOTIFY_ON_ALREADY  设为 1 时「今日已签到」也发通知
    DOUBAO_NOTIFY_ON_SUCCESS  设为 1 时签到成功也发通知（默认只在失败时发）

退出码: 0 成功或已签到 / 1 失败 / 2 配置错误
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import sys
import time
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
DATA_DIR = pathlib.Path(os.environ.get("DOUBAO_DATA_DIR") or (ROOT / "data"))
SHOT_DIR = DATA_DIR / "shots"

ACTIVITY_URL = os.environ.get("DOUBAO_ACTIVITY_URL", "https://www.doubao.com/pc/agent-explore")

# 活动页前端以 /SamanthaDoubao/ 正则检测 navigator.userAgent，不带就被
# 「该活动仅支持在豆包电脑版参与」拦下。这是整个服务器方案成立的支点。
UA_VERSION = os.environ.get("DOUBAO_CLIENT_UA_VERSION", "2.33.3")
UA_BASE = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
CLIENT_UA = f"{UA_BASE} SamanthaDoubao/{UA_VERSION}"

# 签到卡片有稳定的 data-reward-code 属性，比按文案找按钮可靠：
# 未签时卡片内是一个 button，已签时 button 消失、换成对勾图标。
CARD_SEL = '[data-reward-code="daily_signin"]'
CLIENT_ONLY_MARK = "仅支持在豆包电脑版"

WAIT_MS = int(float(os.environ.get("DOUBAO_WAIT_MS", "7000")))
BUDGET = float(os.environ.get("DOUBAO_BUDGET_SECONDS", "300"))
POLL = float(os.environ.get("DOUBAO_POLL_SECONDS", "3600"))
SCHEDULE_HOUR = int(os.environ.get("DOUBAO_SCHEDULE_HOUR", "9"))
SCHEDULE_MINUTE = int(os.environ.get("DOUBAO_SCHEDULE_MINUTE", "20"))

_START = time.time()

REPORTS = {
    "SUCCESS": ("success", "豆包工作签到成功，200 额度已到账"),
    "ALREADY": ("already", "今日已签到，无需重复领取"),
    "CAN_CLICK": ("dry-run", "检测到可签到（dry-run 未点击）"),
    "CLIENT_ONLY": ("client_only", "被活动页拦截：未识别为电脑版客户端，UA 伪装可能已失效"),
    "AUTH_ERROR": ("auth_error", "登录态失效，请重新导出 Cookie"),
    "NO_CARD": ("unknown", "页面上找不到「每日签到」卡片，可能改版，请查看截图"),
    "UNKNOWN": ("unknown", "未能确认签到结果，请查看截图"),
    "NETWORK": ("network", "网络不可达，重试后仍失败"),
    "ERROR": ("error", "执行异常，请查看日志"),
}
NEEDS_ATTENTION = {"client_only", "auth_error", "unknown", "network", "error"}


class ConfigError(RuntimeError):
    pass


def log(msg: str) -> None:
    """日志一律走 stderr，stdout 只留一行 JSON，方便 `| jq` 和程序调用。"""
    print(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", file=sys.stderr, flush=True)


def budget_left() -> float:
    return BUDGET - (time.time() - _START)


def budget_exhausted() -> bool:
    return budget_left() <= 5


# ---------------------------------------------------------------------------
# Cookie
# ---------------------------------------------------------------------------

def _norm_cookie(c: dict) -> dict:
    name, value = (c.get("name") or "").strip(), c.get("value")
    if not name or value is None:
        raise ConfigError(f"Cookie 条目缺少 name/value: {list(c)[:4]}")
    item = {
        "name": name,
        "value": str(value),
        "domain": (c.get("domain") or ".doubao.com").strip(),
        "path": (c.get("path") or "/").strip() or "/",
        "secure": bool(c.get("secure", True)),
    }
    exp = c.get("expires", c.get("expirationDate"))
    if isinstance(exp, (int, float)) and exp > 0:
        item["expires"] = float(exp)
    for key in ("httpOnly", "httponly"):
        if key in c:
            item["httpOnly"] = bool(c[key])
            break
    return item


def parse_cookie_text(raw: str) -> list[dict]:
    raw = raw.strip()
    if not raw:
        raise ConfigError("Cookie 为空")
    if raw[0] in "[{":
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"Cookie JSON 解析失败: {exc}") from exc
        if isinstance(obj, dict):
            items = obj.get("cookies") if isinstance(obj.get("cookies"), list) else [
                {"name": k, "value": v} for k, v in obj.items()
            ]
        elif isinstance(obj, list):
            items = obj
        else:
            raise ConfigError("Cookie JSON 应为数组或对象")
        cookies = [_norm_cookie(c) for c in items if isinstance(c, dict)]
    else:
        cookies = []
        for part in raw.split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            key, val = part.split("=", 1)
            cookies.append(_norm_cookie({"name": key, "value": val}))
    if not cookies:
        raise ConfigError("Cookie 解析后为空")
    if not any(c["name"] in ("sessionid", "sessionid_ss", "sid_tt") for c in cookies):
        log("警告: Cookie 里没有 sessionid，登录态可能无效")
    return cookies


def load_cookies() -> list[dict]:
    raw = os.environ.get("DOUBAO_COOKIE", "").strip()
    if not raw:
        path = os.environ.get("DOUBAO_COOKIE_FILE", "").strip()
        if path and pathlib.Path(path).is_file():
            raw = pathlib.Path(path).read_text(encoding="utf-8").strip()
    if not raw:
        raise ConfigError(
            "未提供 Cookie。设置 DOUBAO_COOKIE（或 DOUBAO_COOKIE_FILE）。"
            "本机可运行 python export_cookie.py 导出"
        )
    return parse_cookie_text(raw)


# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------

def goto_with_retry(page, url: str) -> bool:
    backoffs = [5, 15, 30]
    for attempt in range(len(backoffs) + 1):
        if budget_exhausted():
            log("时间预算耗尽，停止重试")
            return False
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            return True
        except Exception as exc:  # noqa: BLE001
            if attempt >= len(backoffs):
                log(f"导航失败，重试额度用完: {exc}")
                return False
            wait = min(backoffs[attempt], max(budget_left(), 1))
            log(f"导航失败，{wait:.0f}s 后第 {attempt + 1} 次重试")
            page.wait_for_timeout(wait * 1000)
    return False


def page_text(page) -> str:
    try:
        return page.inner_text("body")[:5000]
    except Exception:  # noqa: BLE001
        return ""


def dismiss_dialogs(page) -> None:
    """点掉「领取成功」之类的浮层，失败无所谓，不影响判定。"""
    for text in ("知道了", "我知道了", "确定", "好的", "关闭"):
        try:
            loc = page.get_by_role("button", name=text, exact=True)
            if loc.count() and loc.first.is_visible():
                loc.first.click(timeout=2000)
                log(f"关闭浮层「{text}」")
                return
        except Exception:  # noqa: BLE001
            continue


def evaluate(page, dry_run: bool) -> str:
    body = page_text(page)
    if CLIENT_ONLY_MARK in body:
        return "CLIENT_ONLY"
    if "扫码登录" in body or "验证码登录" in body:
        return "AUTH_ERROR"

    card = page.locator(CARD_SEL).first
    if card.count() == 0:
        return "NO_CARD" if "做任务" in body else "UNKNOWN"

    try:
        button = card.locator("button").first
        has_button = button.count() > 0 and button.is_visible()
    except Exception:  # noqa: BLE001
        has_button = False

    if not has_button:
        return "ALREADY"
    if dry_run:
        log("dry-run: 检测到可签到按钮，未点击")
        return "CAN_CLICK"

    button.click(timeout=8000)
    log("已点击「每日签到」按钮")
    page.wait_for_timeout(3500)
    dismiss_dialogs(page)
    page.wait_for_timeout(1500)

    if page.locator(f"{CARD_SEL} button").count() == 0:
        return "SUCCESS"
    # 按钮还在：可能弹了二次确认，再点一次并复核
    try:
        page.locator(f"{CARD_SEL} button").first.click(timeout=5000)
        page.wait_for_timeout(3000)
        dismiss_dialogs(page)
        if page.locator(f"{CARD_SEL} button").count() == 0:
            return "SUCCESS"
    except Exception:  # noqa: BLE001
        pass
    return "UNKNOWN"


def screenshot(page) -> str | None:
    try:
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        path = SHOT_DIR / f"result-{datetime.datetime.now():%Y%m%d-%H%M%S}.png"
        page.screenshot(path=str(path))
        return str(path)
    except Exception as exc:  # noqa: BLE001
        log(f"截图失败: {exc}")
        return None


# ---------------------------------------------------------------------------
# 通知
# ---------------------------------------------------------------------------

def _post(url: str, payload: dict | None = None, form: bool = False,
          headers: dict | None = None, timeout: int = 15,
          proxy: str | None = None) -> bytes:
    data = None
    hdrs = dict(headers or {})
    if payload is not None:
        if form:
            data = urllib.parse.urlencode(payload).encode()
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(payload, ensure_ascii=False).encode()
            hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST" if data else "GET")
    if proxy:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        )
    else:
        opener = urllib.request.build_opener()
    with opener.open(req, timeout=timeout) as resp:  # noqa: S310
        return resp.read()


def _body_ok(body: bytes) -> bool:
    """接收端是否回了 ok: true。

    不能按字符串匹配 '"ok":true'——JSON 序列化后可能是 '"ok": true'，
    冒号后带空格，匹配就漏了（实测踩过一次）。统一解析 JSON。
    """
    try:
        return bool(json.loads(body.decode("utf-8", "replace")).get("ok"))
    except Exception:  # noqa: BLE001
        return False


def _feishu_ok(body: bytes) -> bool:
    """飞书机器人成功回 {"code":0}，旧版是 {"StatusCode":0}，两种都认。"""
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return False
    return data.get("code") == 0 or data.get("StatusCode") == 0


def _wecom_ok(body: bytes) -> bool:
    """企业微信机器人成功回 {"errcode":0,"errmsg":"ok"}。"""
    try:
        return json.loads(body.decode("utf-8", "replace")).get("errcode") == 0
    except Exception:  # noqa: BLE001
        return False


def notify(title: str, content: str) -> None:
    channels = [c.strip().lower() for c in os.environ.get("DOUBAO_NOTIFY", "").split(",") if c.strip()]
    if not channels:
        return
    errs = []
    for ch in channels:
        try:
            if ch == "serverchan":
                key = os.environ["SERVERCHAN_KEY"]
                _post(f"https://sctapi.ftqq.com/{key}.send",
                      {"title": title, "desp": content}, form=True)
            elif ch == "wecom":
                url = os.environ["WECOM_WEBHOOK"]
                body = _post(url, {"msgtype": "text",
                                   "text": {"content": f"{title}\n{content}"}})
                if not _wecom_ok(body):
                    raise RuntimeError(f"企业微信未确认: {body[:120]!r}")
            elif ch == "feishu":
                body = _post(os.environ["FEISHU_WEBHOOK"],
                             {"msg_type": "text",
                              "content": {"text": f"{title}\n{content}"}})
                if not _feishu_ok(body):
                    raise RuntimeError(f"飞书未确认: {body[:120]!r}")
            elif ch == "telegram":
                token = os.environ["TELEGRAM_BOT_TOKEN"]
                payload = {
                    "chat_id": os.environ["TELEGRAM_CHAT_ID"],
                    "text": f"{title}\n{content}",
                    "disable_web_page_preview": True,
                }
                thread = os.environ.get("TELEGRAM_THREAD_ID", "").strip()
                if thread:
                    payload["message_thread_id"] = int(thread)
                body = _post(
                    f"https://api.telegram.org/bot{token}/sendMessage", payload,
                    proxy=os.environ.get("TELEGRAM_PROXY", "").strip() or None,
                )
                if not _body_ok(body):
                    raise RuntimeError(f"TG 未确认: {body[:120]!r}")
            elif ch == "bark":
                url = os.environ["BARK_URL"].rstrip("/")
                _post(f"{url}/{urllib.parse.quote(title)}/{urllib.parse.quote(content)}")
            elif ch == "webhook":
                headers = {}
                token = os.environ.get("CUSTOM_WEBHOOK_TOKEN", "").strip()
                if token:
                    headers["X-Relay-Token"] = token
                body = _post(os.environ["CUSTOM_WEBHOOK"],
                             {"title": title, "content": content}, headers=headers)
                if not _body_ok(body):
                    raise RuntimeError(f"接收端未确认: {body[:120]!r}")
            else:
                log(f"未知通知通道: {ch}")
        except Exception as exc:  # noqa: BLE001
            errs.append(f"{ch}: {exc}")
    if errs:
        log("通知失败: " + "; ".join(errs))


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def run_once(dry_run: bool = False) -> dict:
    from playwright.sync_api import sync_playwright

    cookies = load_cookies()
    log(f"载入 {len(cookies)} 条 Cookie，UA 版本 SamanthaDoubao/{UA_VERSION}")

    shot = None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
            )
            ctx = browser.new_context(
                user_agent=CLIENT_UA,
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
                viewport={"width": 1280, "height": 1600},
            )
            ctx.add_cookies(cookies)
            page = ctx.new_page()
            log(f"打开活动页: {ACTIVITY_URL}")
            if not goto_with_retry(page, ACTIVITY_URL):
                browser.close()
                return _pack("NETWORK", None)
            page.wait_for_timeout(WAIT_MS)
            outcome = evaluate(page, dry_run)
            shot = screenshot(page)
            browser.close()
        return _pack(outcome, shot)
    except Exception as exc:  # noqa: BLE001
        log(f"异常: {type(exc).__name__}: {exc}")
        return _pack("ERROR", shot, detail=str(exc))


def _pack(outcome: str, shot: str | None, detail: str | None = None) -> dict:
    result, report = REPORTS[outcome]
    out = {
        "result": result,
        "report": report,
        "mode": "cookie",
        "needs_attention": result in NEEDS_ATTENTION,
        "screenshot": shot,
    }
    if detail:
        out["detail"] = detail[:500]
    log(f"结果: {result} — {report}")
    return out


def should_notify(out: dict) -> bool:
    """失败必发；成功和已签到默认静默，免得每天弹一条。"""
    result = out.get("result")
    if result == "already":
        return os.environ.get("DOUBAO_NOTIFY_ON_ALREADY") == "1"
    if result == "success":
        return os.environ.get("DOUBAO_NOTIFY_ON_SUCCESS") == "1"
    return result != "dry-run"


def _next_run_epoch() -> float:
    now = datetime.datetime.now()
    target = now.replace(hour=SCHEDULE_HOUR, minute=SCHEDULE_MINUTE, second=0, microsecond=0)
    if target <= now:
        target += datetime.timedelta(days=1)
    return target.timestamp()


def loop() -> int:
    log(f"常驻模式：签到成功后等下一天 {SCHEDULE_HOUR:02d}:{SCHEDULE_MINUTE:02d}，失败 {POLL:.0f}s 后重试")
    while True:
        global _START
        _START = time.time()
        try:
            out = run_once()
        except ConfigError as exc:
            log(f"配置错误: {exc}")
            return 2
        if should_notify(out):
            notify(f"豆包工作签到: {out['result']}", out["report"])
        wait = _next_run_epoch() - time.time() if out["result"] in ("success", "already") else POLL
        wait = max(wait, 60)
        log(f"下次运行: {datetime.datetime.now() + datetime.timedelta(seconds=wait):%Y-%m-%d %H:%M:%S}")
        time.sleep(wait)


def main() -> int:
    ap = argparse.ArgumentParser(description="豆包工作每日签到（服务器版）")
    ap.add_argument("--dry-run", action="store_true", help="只探测能否签到，不点击")
    ap.add_argument("--loop", action="store_true", help="常驻定时模式")
    args = ap.parse_args()

    if args.loop:
        return loop()

    try:
        out = run_once(dry_run=args.dry_run)
    except ConfigError as exc:
        log(f"配置错误: {exc}")
        print(json.dumps({"result": "config_error", "report": str(exc), "needs_attention": True},
                         ensure_ascii=False))
        return 2

    print(json.dumps(out, ensure_ascii=False))
    if should_notify(out):
        notify(f"豆包工作签到失败: {out['result']}", out["report"])
    return 0 if out["result"] in ("success", "already", "dry-run") else 1


if __name__ == "__main__":
    sys.exit(main())
