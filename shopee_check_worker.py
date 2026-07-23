#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lightweight Shopee account-check worker.

The Telegram bot starts this process so Chromium work cannot block command
handling in the main process.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict

_CHECK_PC_IMPORT_ERROR = ""
check_target = None
close_shopee_check = None
is_shopee_check_ready = None
parse_cookies = None
warmup_shopee_check = None
hydrate_cookie_with_browser = None


def _clear_pc_handles(error: str = "") -> None:
    global _CHECK_PC_IMPORT_ERROR
    global check_target, close_shopee_check, is_shopee_check_ready
    global parse_cookies, warmup_shopee_check, hydrate_cookie_with_browser
    _CHECK_PC_IMPORT_ERROR = str(error or "")
    check_target = None
    close_shopee_check = None
    is_shopee_check_ready = None
    parse_cookies = None
    warmup_shopee_check = None
    hydrate_cookie_with_browser = None


def load_pc_module(force_retry: bool = False) -> bool:
    """Lazy import lets the worker recover from Render partial imports."""
    global _CHECK_PC_IMPORT_ERROR
    global check_target, close_shopee_check, is_shopee_check_ready
    global parse_cookies, warmup_shopee_check, hydrate_cookie_with_browser
    if check_target and not force_retry:
        return True
    if force_retry or re.search(r"partially initialized|circular import", _CHECK_PC_IMPORT_ERROR, flags=re.I):
        mod = sys.modules.get("shopee_check_pc")
        if mod is not None and not hasattr(mod, "check_target"):
            sys.modules.pop("shopee_check_pc", None)
    try:
        module = importlib.import_module("shopee_check_pc")
        required = (
            "check_target",
            "close_shopee_check",
            "is_shopee_check_ready",
            "parse_cookies",
            "warmup_shopee_check",
        )
        missing = [name for name in required if not hasattr(module, name)]
        if missing:
            raise ImportError(f"shopee_check_pc thiếu hàm: {', '.join(missing)}")
        check_target = module.check_target
        close_shopee_check = module.close_shopee_check
        is_shopee_check_ready = module.is_shopee_check_ready
        parse_cookies = module.parse_cookies
        warmup_shopee_check = module.warmup_shopee_check
        hydrate_cookie_with_browser = getattr(module, "hydrate_cookie_with_browser", None)
        _CHECK_PC_IMPORT_ERROR = ""
        return True
    except Exception as exc:
        error = str(exc)
        _clear_pc_handles(error)
        if not force_retry and re.search(r"partially initialized|circular import", error, flags=re.I):
            sys.modules.pop("shopee_check_pc", None)
            return load_pc_module(force_retry=True)
        return False

logging.basicConfig(
    level=os.getenv("SHOPEE_WORKER_LOG_LEVEL", "WARNING"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("shopee_check_worker")
WORKER_CONCURRENCY = max(1, min(32, int(os.getenv("SHOPEE_WORKER_CONCURRENCY", "10"))))
_REQUEST_SEMAPHORE: asyncio.Semaphore | None = None
_WRITE_LOCK: asyncio.Lock | None = None


def get_request_semaphore() -> asyncio.Semaphore:
    global _REQUEST_SEMAPHORE
    if _REQUEST_SEMAPHORE is None:
        _REQUEST_SEMAPHORE = asyncio.Semaphore(WORKER_CONCURRENCY)
    return _REQUEST_SEMAPHORE


def get_write_lock() -> asyncio.Lock:
    global _WRITE_LOCK
    if _WRITE_LOCK is None:
        _WRITE_LOCK = asyncio.Lock()
    return _WRITE_LOCK


def looks_like_vn_phone(value: str) -> bool:
    digits = re.sub(r"\D", "", str(value or ""))
    if digits.startswith("84") and len(digits) == 11:
        digits = "0" + digits[2:]
    elif len(digits) == 9 and digits[:1] in "35789":
        digits = "0" + digits
    return bool(re.fullmatch(r"0[35789]\d{8}", digits))


def looks_like_email(value: str) -> bool:
    text = str(value or "").strip()
    if not text or len(text) > 254 or text.count("@") != 1:
        return False
    local, domain = text.rsplit("@", 1)
    if not local or len(local) > 64 or local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+", local):
        return False
    labels = domain.rstrip(".").split(".")
    if len(labels) < 2:
        return False
    return all(
        label
        and len(label) <= 63
        and not label.startswith("-")
        and not label.endswith("-")
        and re.fullmatch(r"[A-Za-z0-9-]+", label)
        for label in labels
    )


async def cookie_resolver(cookie: str) -> str:
    return str(cookie or "")


def write_json(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


async def write_json_async(payload: Dict[str, Any]) -> None:
    async with get_write_lock():
        write_json(payload)


async def handle_request(req: Dict[str, Any]) -> Dict[str, Any]:
    req_id = req.get("id")
    op = str(req.get("op") or "").strip().lower()
    cookie = str(req.get("cookie") or "")
    chrome_path = str(req.get("chrome_path") or "")
    proxy_raw = str(req.get("proxy") or req.get("proxy_raw") or "")
    fast_status = bool(req.get("fast_status"))

    try:
        if op == "ping":
            load_pc_module()
            ready = bool(is_shopee_check_ready and is_shopee_check_ready())
            return {"id": req_id, "ok": True, "ready": ready}
        if op == "close":
            load_pc_module(force_retry=True)
            if close_shopee_check:
                await close_shopee_check()
            return {"id": req_id, "ok": True, "ready": False}
        if op in {"warmup", "hydrate", "check"} and not load_pc_module(force_retry=True):
            return {
                "id": req_id,
                "ok": False,
                "success": False,
                "error": f"missing_module:{_CHECK_PC_IMPORT_ERROR}",
                "ready": False,
            }
        if op == "warmup":
            ok = await warmup_shopee_check(
                lambda: cookie_resolver(cookie),
                chrome_path=chrome_path,
                headless=True,
                proxy_raw=proxy_raw,
            )
            return {"id": req_id, "ok": bool(ok), "ready": is_shopee_check_ready()}
        if op == "hydrate":
            if not cookie:
                return {"id": req_id, "ok": False, "success": False, "error": "missing_cookie", "ready": is_shopee_check_ready()}
            if hydrate_cookie_with_browser is None:
                return {"id": req_id, "ok": False, "success": False, "error": "hydrate_not_available", "ready": is_shopee_check_ready()}
            cookie_string = await hydrate_cookie_with_browser(
                lambda: cookie_resolver(cookie),
                chrome_path=chrome_path,
                headless=True,
                proxy_raw=proxy_raw,
            )
            return {
                "id": req_id,
                "ok": bool(cookie_string),
                "success": bool(cookie_string),
                "cookie_string": cookie_string,
                "cookie_keys": sorted(parse_cookies(cookie_string).keys(), key=str.lower),
                "ready": is_shopee_check_ready(),
            }
        if op == "check":
            target = str(req.get("target") or "").strip()
            if not target:
                return {"id": req_id, "ok": False, "success": False, "error": "missing_target", "ready": is_shopee_check_ready()}
            data = await check_target(
                target,
                lambda: cookie_resolver(cookie),
                chrome_path=chrome_path,
                headless=True,
                looks_phone_fn=looks_like_vn_phone,
                looks_email_fn=looks_like_email,
                allow_browser_fallback=True,
                fast_status=fast_status,
                proxy_raw=proxy_raw,
            )
            data["id"] = req_id
            data["ready"] = is_shopee_check_ready()
            return data
        return {"id": req_id, "ok": False, "success": False, "error": f"unknown_op:{op}", "ready": is_shopee_check_ready()}
    except Exception as exc:
        logger.exception("worker request failed")
        ready = bool(is_shopee_check_ready and is_shopee_check_ready())
        return {"id": req_id, "ok": False, "success": False, "error": str(exc)[:300], "ready": ready}


async def dispatch_request(request: Dict[str, Any]) -> None:
    async with get_request_semaphore():
        response = await handle_request(request)
    await write_json_async(response)


async def main() -> None:
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=WORKER_CONCURRENCY, thread_name_prefix="shopee-worker")
    )
    pending: set[asyncio.Task] = set()
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            break
        try:
            request = json.loads(line)
        except Exception as exc:
            await write_json_async({"id": None, "ok": False, "success": False, "error": f"bad_json:{exc}"})
            continue
        task = asyncio.create_task(dispatch_request(request))
        pending.add(task)
        task.add_done_callback(pending.discard)
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
