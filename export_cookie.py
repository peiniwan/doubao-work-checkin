#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导出豆包 Cookie，给服务器版签到用。

两种方式:
    python export_cookie.py --from-client   # 读本机「豆包工作/豆包电脑版」登录态（Windows，无需登录）
    python export_cookie.py --login         # 开一个浏览器窗口扫码登录，登录后导出（跨平台）

导出结果写到 data/cookie.json，把它整份内容贴到服务器的 DOUBAO_COOKIE 环境变量即可。

说明:
- --from-client 靠 Windows DPAPI 解密客户端 Cookie 库，只在本机内存里解密，
  不联网、不上传；客户端开着会锁库，先退出客户端再跑。
- --login 会启动一个有头浏览器（带客户端 UA），扫码登录豆包后自动读出 Cookie，
  等同于你自己在浏览器里登录一次，不需要客户端。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import pathlib
import shutil
import sqlite3
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent
DATA_DIR = pathlib.Path(os.environ.get("DOUBAO_DATA_DIR") or (ROOT / "data"))
OUT_FILE = DATA_DIR / "cookie.json"
OUT_FILE_SLIM = DATA_DIR / "cookie.txt"

UA_VERSION = os.environ.get("DOUBAO_CLIENT_UA_VERSION", "2.33.3")
UA_BASE = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
CLIENT_UA = f"{UA_BASE} SamanthaDoubao/{UA_VERSION}"

LOGIN_TIMEOUT = int(os.environ.get("DOUBAO_EXPORT_TIMEOUT", "300"))


def log(msg: str) -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------------------
# Windows: 解 DPAPI + Chromium v10 Cookie
# ---------------------------------------------------------------------------

def _dpapi_unprotect(data: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _blob(buf: bytes) -> DataBlob:
        arr = ctypes.create_string_buffer(buf, len(buf))
        return DataBlob(len(buf), ctypes.cast(arr, ctypes.POINTER(ctypes.c_char)))

    blob_in, blob_out = _blob(data), DataBlob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        raise OSError("CryptUnprotectData 失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _find_client_roots() -> list[pathlib.Path]:
    if sys.platform != "win32":
        return []
    base = pathlib.Path(os.environ.get("LOCALAPPDATA") or "")
    if not base.is_dir():
        return []
    roots = []
    for p in sorted(base.iterdir()):
        if not (p.is_dir() and "doubao" in p.name.lower()):
            continue
        for cand in (p, p / "User Data"):
            if (cand / "Local State").is_file():
                roots.append(cand)
                break
    return roots


def _os_crypt_key(root: pathlib.Path) -> bytes | None:
    try:
        data = json.loads((root / "Local State").read_text(encoding="utf-8"))
        enc = base64.b64decode(data["os_crypt"]["encrypted_key"])
        if enc[:5] != b"DPAPI":
            return None
        return _dpapi_unprotect(enc[5:])
    except Exception:  # noqa: BLE001
        return None


def _decrypt_v10(blob: bytes, key: bytes) -> str | None:
    if blob[:3] not in (b"v10", b"v11") or len(blob) < 3 + 12 + 16 + 16:
        return None
    try:
        from Crypto.Cipher import AES
    except Exception:  # noqa: BLE001
        raise SystemExit("缺少 pycryptodome，先执行: python -m pip install pycryptodome")
    data = blob[3:]
    try:
        pt = AES.new(key, AES.MODE_GCM, nonce=data[:12]).decrypt(data[12:])[:-16]
    except Exception:  # noqa: BLE001
        return None
    for cand in (pt, pt[32:]):
        if not cand:
            continue
        try:
            text = cand.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if text and all(ch.isprintable() or ch in "\t " for ch in text):
            return text
    return None


def _pick_cookie_db(root: pathlib.Path) -> pathlib.Path | None:
    for profile in [root / "Default"] + sorted(root.glob("Profile *")):
        for rel in ("Network/Cookies", "Cookies"):
            path = profile / rel
            if path.is_file():
                return path
    return None


def _read_cookie_rows(db: pathlib.Path, key: bytes) -> tuple[list[dict], int]:
    tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="doubao-export-"))
    tmp_db = tmp_dir / "Cookies"
    try:
        shutil.copy2(db, tmp_db)
    except OSError as exc:
        raise SystemExit(
            f"读不到 Cookie 库（{exc}）。客户端正在运行会锁库，请先彻底退出豆包工作再重试。"
        ) from exc
    try:
        conn = sqlite3.connect(str(tmp_db))
        rows = conn.execute(
            "select host_key, name, encrypted_value, path, expires_utc, is_secure, is_httponly "
            "from cookies"
        ).fetchall()
        conn.close()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    cookies, skipped = [], 0
    for host, name, enc, path, exp, secure, httponly in rows:
        if "doubao" not in (host or ""):
            continue
        value = None
        if enc:
            if enc[:3] in (b"v10", b"v11"):
                value = _decrypt_v10(enc, key)
            else:
                try:
                    value = enc.decode("utf-8")
                except UnicodeDecodeError:
                    value = None
        if not value:
            skipped += 1
            continue
        item = {"name": name, "value": value, "domain": host,
                "path": path or "/", "secure": bool(secure), "httpOnly": bool(httponly)}
        if exp:
            item["expires"] = exp / 1_000_000 - 11644473600  # Windows FILETIME -> Unix
        cookies.append(item)
    return cookies, skipped


def export_from_client() -> list[dict]:
    if sys.platform != "win32":
        raise SystemExit("--from-client 目前只支持 Windows；其他平台请用 --login")
    roots = _find_client_roots()
    if not roots:
        raise SystemExit("没找到豆包客户端数据目录（%LOCALAPPDATA% 下名字含 doubao 且带 Local State 的目录）")
    for root in roots:
        db = _pick_cookie_db(root)
        if not db:
            continue
        key = _os_crypt_key(root)
        if not key:
            log(f"跳过 {root.name}: Local State 里没有可用的 DPAPI 密钥")
            continue
        cookies, skipped = _read_cookie_rows(db, key)
        log(f"{root.name}: 解出 {len(cookies)} 条，跳过 {skipped} 条")
        if cookies:
            return cookies
    raise SystemExit("没有解出可用 Cookie。请确认客户端已登录；若提示锁库，先退出客户端。")


# ---------------------------------------------------------------------------
# 跨平台: 扫码登录后导出
# ---------------------------------------------------------------------------

def export_from_login() -> list[dict]:
    from playwright.sync_api import sync_playwright

    profile = DATA_DIR / "login-profile"
    profile.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(profile), headless=False, user_agent=CLIENT_UA,
            viewport={"width": 1180, "height": 820}, locale="zh-CN",
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.doubao.com/", wait_until="domcontentloaded", timeout=60000)
        log("请在弹出的浏览器里登录豆包（扫码或验证码），登录后会自动导出…")
        deadline = time.time() + LOGIN_TIMEOUT
        cookies: list[dict] = []
        while time.time() < deadline:
            cookies = [c for c in ctx.cookies() if "doubao" in c.get("domain", "")]
            if any(c["name"] in ("sessionid", "sessionid_ss") for c in cookies):
                log("检测到登录态，导出中…")
                break
            page.wait_for_timeout(2000)
        ctx.close()
    if not cookies:
        raise SystemExit(f"{LOGIN_TIMEOUT}s 内没检测到登录态，请重试")
    return cookies


# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="导出豆包 Cookie")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--from-client", action="store_true", help="读本机客户端登录态（Windows）")
    group.add_argument("--login", action="store_true", help="开浏览器扫码登录后导出（跨平台）")
    ap.add_argument("--stdout", action="store_true", help="同时把 JSON 打印到终端")
    args = ap.parse_args()

    cookies = export_from_client() if args.from_client else export_from_login()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(cookies, ensure_ascii=False, indent=2)
    OUT_FILE.write_text(payload, encoding="utf-8")
    slim = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    OUT_FILE_SLIM.write_text(slim, encoding="utf-8")

    log("")
    log(f"共 {len(cookies)} 条 Cookie")
    log(f"  {OUT_FILE}       精度更高（带 domain/过期时间），推荐给 Docker / 裸机")
    log(f"  {OUT_FILE_SLIM}   一行紧凑格式（{len(slim)} 字符），适合塞进云函数环境变量")
    log("")
    log("用法：把其中一份的内容贴到 DOUBAO_COOKIE 环境变量，或挂载后指向 DOUBAO_COOKIE_FILE。")
    if args.stdout:
        print(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
