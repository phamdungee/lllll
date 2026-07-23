"""
SHOPEE / GHN TRACKING & ORDER MANAGEMENT BOT
Version: 15.0 (Ultimate Fixes: Fallback QR, Advanced Regex Parsing, High Performance)
"""

import os
import sys
import re
import io
import base64
import html
import json
import ast
import itertools
import importlib
import importlib.util
import hashlib
import random
import secrets
import string
import logging
import asyncio
import warnings
import urllib.parse
import time
import shutil
import subprocess
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from datetime import datetime, timezone, timedelta
from typing import Optional, List, Dict, Any, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)

IS_WINDOWS_LOCAL = os.name == "nt"
IS_MACOS_LOCAL = sys.platform == "darwin"
LOCAL_AUTO_SETUP = IS_WINDOWS_LOCAL or IS_MACOS_LOCAL
LOCAL_BOOTSTRAP_VERSION = "2"
LOCAL_VENV_DIR = os.path.join(BASE_DIR, ".venv")
LOCAL_REQUIREMENTS_FILE = os.path.join(BASE_DIR, "requirements.txt")
LOCAL_REQUIREMENTS_STAMP = os.path.join(LOCAL_VENV_DIR, ".requirements.sha256")
LOCAL_PLAYWRIGHT_STAMP = os.path.join(LOCAL_VENV_DIR, ".playwright-chromium.sha256")
LOCAL_REQUIRED_MODULES = (
    "aiohttp",
    "certifi",
    "dns.resolver",
    "dotenv",
    "httpx",
    "motor.motor_asyncio",
    "nest_asyncio",
    "playwright.async_api",
    "requests",
    "telegram",
)


def _windows_console_process_count() -> int:
    if os.name != "nt":
        return 2
    try:
        import ctypes
        process_ids = (ctypes.c_ulong * 8)()
        return int(ctypes.windll.kernel32.GetConsoleProcessList(process_ids, len(process_ids)))
    except Exception:
        return 2


def _local_venv_python_path() -> str:
    if IS_WINDOWS_LOCAL:
        return os.path.join(LOCAL_VENV_DIR, "Scripts", "python.exe")
    return os.path.join(LOCAL_VENV_DIR, "bin", "python")


def _is_local_main_bot_process() -> bool:
    return bool(LOCAL_AUTO_SETUP and __name__ == "__main__" and "--shopee-check-worker" not in sys.argv)


def _is_windows_main_bot_process() -> bool:
    return bool(IS_WINDOWS_LOCAL and __name__ == "__main__" and "--shopee-check-worker" not in sys.argv)


def _is_running_local_venv() -> bool:
    current_prefix = os.path.normcase(os.path.abspath(sys.prefix))
    venv_prefix = os.path.normcase(os.path.abspath(LOCAL_VENV_DIR))
    current_executable = os.path.normcase(os.path.abspath(sys.executable))
    venv_dir_prefix = os.path.normcase(os.path.abspath(LOCAL_VENV_DIR)) + os.sep
    return current_prefix == venv_prefix or current_executable.startswith(venv_dir_prefix)


def _requirements_fingerprint() -> str:
    digest = hashlib.sha256()
    digest.update(LOCAL_BOOTSTRAP_VERSION.encode("utf-8"))
    digest.update(f"{sys.version_info.major}.{sys.version_info.minor}".encode("ascii"))
    digest.update(sys.platform.encode("utf-8"))
    with open(LOCAL_REQUIREMENTS_FILE, "rb") as requirements_file:
        digest.update(requirements_file.read())
    return digest.hexdigest()


def _playwright_fingerprint() -> str:
    digest = hashlib.sha256()
    digest.update(LOCAL_BOOTSTRAP_VERSION.encode("utf-8"))
    digest.update(f"{sys.version_info.major}.{sys.version_info.minor}".encode("ascii"))
    digest.update(sys.platform.encode("utf-8"))
    with open(LOCAL_REQUIREMENTS_FILE, "r", encoding="utf-8") as requirements_file:
        for line in requirements_file:
            normalized = line.strip().lower()
            if normalized.startswith("playwright") and not normalized.startswith("playwright-stealth"):
                digest.update(normalized.encode("utf-8"))
    return digest.hexdigest()


def _module_available(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _runtime_dependencies_available() -> bool:
    for module_name in LOCAL_REQUIRED_MODULES:
        if not _module_available(module_name):
            return False
    return True


def _read_stamp(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as stamp_file:
            return stamp_file.read().strip()
    except OSError:
        return ""


def _write_stamp(path: str, value: str) -> None:
    with open(path, "w", encoding="utf-8") as stamp_file:
        stamp_file.write(value + "\n")


def _run_bootstrap_command(command: List[str], message: str) -> None:
    print(f"[AUTO SETUP] {message}", flush=True)
    subprocess.run(command, cwd=BASE_DIR, check=True)


def _venv_python_works(venv_python: str) -> bool:
    if not os.path.exists(venv_python):
        return False
    try:
        result = subprocess.run(
            [
                venv_python,
                "-c",
                "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)",
            ],
            cwd=BASE_DIR,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        return result.returncode == 0
    except Exception:
        return False


def _ensure_cmd_window_for_windows_double_click() -> None:
    if not _is_windows_main_bot_process():
        return
    executable_name = os.path.basename(sys.executable).lower()
    target_python = sys.executable
    if executable_name == "pythonw.exe":
        candidate = os.path.join(os.path.dirname(sys.executable), "python.exe")
        if os.path.exists(candidate):
            target_python = candidate

    launched_from_explorer = executable_name == "pythonw.exe" or _windows_console_process_count() <= 1
    if launched_from_explorer and os.getenv("SHOPEE_BOT_CMD_LAUNCHED") != "1":
        env = os.environ.copy()
        env["SHOPEE_BOT_CMD_LAUNCHED"] = "1"
        command = subprocess.list2cmdline([target_python, os.path.abspath(__file__), *sys.argv[1:]])
        subprocess.Popen(
            ["cmd.exe", "/k", command],
            cwd=BASE_DIR,
            env=env,
        )
        raise SystemExit(0)


def _ensure_local_runtime() -> None:
    if not _is_local_main_bot_process() or os.getenv("SHOPEE_SKIP_AUTO_SETUP", "").lower() in {"1", "true", "yes"}:
        return
    if not os.path.exists(LOCAL_REQUIREMENTS_FILE):
        raise RuntimeError(f"Không tìm thấy {LOCAL_REQUIREMENTS_FILE}")

    venv_python = _local_venv_python_path()
    venv_works = _venv_python_works(venv_python)
    if os.path.exists(LOCAL_VENV_DIR) and not venv_works and not _is_running_local_venv():
        print("[AUTO SETUP] .venv hiện tại bị hỏng hoặc sai phiên bản. Đang tạo lại...", flush=True)
        shutil.rmtree(LOCAL_VENV_DIR, ignore_errors=True)

    if not venv_works:
        if sys.version_info < (3, 11):
            install_hint = (
                "Hãy cài Python 3.11 trở lên và tick Add python.exe to PATH."
                if IS_WINDOWS_LOCAL
                else "Hãy cài Python 3.11 trở lên rồi chạy lại bằng python3 bot.py."
            )
            raise RuntimeError(
                f"Cần Python 3.11 trở lên, hiện tại là {sys.version.split()[0]}. "
                f"{install_hint}"
            )
        _run_bootstrap_command(
            [sys.executable, "-m", "venv", LOCAL_VENV_DIR],
            "Đang tạo môi trường .venv lần đầu...",
        )
        venv_works = _venv_python_works(venv_python)
    if not venv_works:
        raise RuntimeError(f"Không tạo được Python trong {LOCAL_VENV_DIR}")

    if not _is_running_local_venv():
        print("[AUTO SETUP] Đang chuyển sang Python trong .venv...", flush=True)
        completed = subprocess.run(
            [venv_python, os.path.abspath(__file__), *sys.argv[1:]],
            cwd=BASE_DIR,
            env=os.environ.copy(),
        )
        raise SystemExit(completed.returncode)

    fingerprint = _requirements_fingerprint()
    playwright_fingerprint = _playwright_fingerprint()
    playwright_module_missing = not _module_available("playwright.async_api")
    requirements_changed = (
        _read_stamp(LOCAL_REQUIREMENTS_STAMP) != fingerprint
        or not _runtime_dependencies_available()
    )
    playwright_changed = (
        _read_stamp(LOCAL_PLAYWRIGHT_STAMP) != playwright_fingerprint
        or playwright_module_missing
    )

    if requirements_changed:
        _run_bootstrap_command(
            [venv_python, "-m", "pip", "install", "--upgrade", "pip", "setuptools", "wheel"],
            "Đang chuẩn bị pip...",
        )
        _run_bootstrap_command(
            [venv_python, "-m", "pip", "install", "-r", LOCAL_REQUIREMENTS_FILE],
            "requirements.txt thay đổi hoặc chưa được cài. Đang cài thư viện...",
        )

    if playwright_changed:
        _run_bootstrap_command(
            [venv_python, "-m", "playwright", "install", "chromium"],
            "Đang kiểm tra/cài Chromium cho Playwright...",
        )
        _write_stamp(LOCAL_PLAYWRIGHT_STAMP, playwright_fingerprint)

    if requirements_changed:
        _write_stamp(LOCAL_REQUIREMENTS_STAMP, fingerprint)
        print("[AUTO SETUP] Cài đặt hoàn tất. Các lần sau sẽ bỏ qua nếu requirements.txt không đổi.", flush=True)


def _ensure_local_launch_environment() -> None:
    if not LOCAL_AUTO_SETUP:
        return
    if IS_WINDOWS_LOCAL:
        _ensure_cmd_window_for_windows_double_click()
    _ensure_local_runtime()


if LOCAL_AUTO_SETUP:
    try:
        _ensure_local_launch_environment()
    except subprocess.CalledProcessError as exc:
        print(f"[AUTO SETUP] Lỗi khi chạy lệnh, mã lỗi {exc.returncode}.", flush=True)
        raise SystemExit(exc.returncode or 1)
    except Exception as exc:
        print(f"[AUTO SETUP] Không thể khởi động: {exc}", flush=True)
        raise SystemExit(1)

try:
    import httpx
    try:
        import requests
    except ImportError:
        requests = None
    try:
        import certifi
    except ImportError:
        certifi = None
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=os.path.join(BASE_DIR, ".env"))
    from bson import BSON
    from bson.objectid import ObjectId
    from motor.motor_asyncio import AsyncIOMotorClient

    from aiohttp import web
    import nest_asyncio

    from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton, WebAppInfo, InputFile
    # pyrefly: ignore [missing-import]
    from telegram.constants import ParseMode
    from telegram.ext import (
        Application, CommandHandler, CallbackQueryHandler, MessageHandler,
        filters, ContextTypes, ConversationHandler, PicklePersistence,
        TypeHandler, ApplicationHandlerStop, ChatJoinRequestHandler
    )
except ModuleNotFoundError as exc:
    if not LOCAL_AUTO_SETUP:
        print(f"[LOCAL SETUP] Thiếu thư viện Python: {exc}", flush=True)
    raise SystemExit(1)

# --- check SĐT/username/email: playwright_pc (lol_1), browser giữ mở ---
import sys as _sys_check_pc
_CHECK_PC_IMPORT_ERROR = ""
_SHOPEE_PC_MODULE = None
_shopee_pc_check = None
_close_shopee_pc = None
_reset_shopee_pc = None
_warmup_shopee_pc = None
_keepalive_shopee_pc = None
_hydrate_shopee_pc_cookie = None
_is_shopee_pc_ready = None
_shopee_pc_normalize_input = None
_shopee_pc_to_bot_result = None

for _check_pc_dir in (
    BASE_DIR,
    os.getcwd(),
    os.getenv("SHOPEE_CHECK_PC_DIR", ""),
):
    if _check_pc_dir and _check_pc_dir not in _sys_check_pc.path:
        _sys_check_pc.path.insert(0, _check_pc_dir)

def _clear_shopee_pc_handles(error: str = "") -> None:
    global _CHECK_PC_IMPORT_ERROR, _SHOPEE_PC_MODULE
    global _shopee_pc_check, _close_shopee_pc, _reset_shopee_pc
    global _warmup_shopee_pc, _keepalive_shopee_pc, _hydrate_shopee_pc_cookie
    global _is_shopee_pc_ready, _shopee_pc_normalize_input, _shopee_pc_to_bot_result
    _CHECK_PC_IMPORT_ERROR = str(error or "")
    _SHOPEE_PC_MODULE = None
    _shopee_pc_check = None
    _close_shopee_pc = None
    _reset_shopee_pc = None
    _warmup_shopee_pc = None
    _keepalive_shopee_pc = None
    _hydrate_shopee_pc_cookie = None
    _is_shopee_pc_ready = None
    _shopee_pc_normalize_input = None
    _shopee_pc_to_bot_result = None

def _load_shopee_pc_module(force_retry: bool = False) -> bool:
    """Load shopee_check_pc lazily and recover from Render partial imports."""
    global _CHECK_PC_IMPORT_ERROR, _SHOPEE_PC_MODULE
    global _shopee_pc_check, _close_shopee_pc, _reset_shopee_pc
    global _warmup_shopee_pc, _keepalive_shopee_pc, _hydrate_shopee_pc_cookie
    global _is_shopee_pc_ready, _shopee_pc_normalize_input, _shopee_pc_to_bot_result

    if _shopee_pc_check and not force_retry:
        return True

    if force_retry or re.search(r"partially initialized|circular import", _CHECK_PC_IMPORT_ERROR, flags=re.I):
        mod = _sys_check_pc.modules.get("shopee_check_pc")
        if mod is not None and not hasattr(mod, "check_target"):
            _sys_check_pc.modules.pop("shopee_check_pc", None)

    try:
        module = importlib.import_module("shopee_check_pc")
        required = (
            "check_target",
            "close_shopee_check",
            "reset_shopee_check_cookie",
            "warmup_shopee_check",
            "keepalive_shopee_check",
            "is_shopee_check_ready",
            "normalize_input",
            "to_bot_result",
        )
        missing = [name for name in required if not hasattr(module, name)]
        if missing:
            raise ImportError(f"shopee_check_pc thiếu hàm: {', '.join(missing)}")
        _SHOPEE_PC_MODULE = module
        _shopee_pc_check = module.check_target
        _close_shopee_pc = module.close_shopee_check
        _reset_shopee_pc = module.reset_shopee_check_cookie
        _warmup_shopee_pc = module.warmup_shopee_check
        _keepalive_shopee_pc = module.keepalive_shopee_check
        _is_shopee_pc_ready = module.is_shopee_check_ready
        _shopee_pc_normalize_input = module.normalize_input
        _shopee_pc_to_bot_result = module.to_bot_result
        _hydrate_shopee_pc_cookie = getattr(module, "hydrate_cookie_with_browser", None)
        _CHECK_PC_IMPORT_ERROR = ""
        return True
    except Exception as exc:
        error = str(exc)
        _clear_shopee_pc_handles(error)
        if not force_retry and re.search(r"partially initialized|circular import", error, flags=re.I):
            _sys_check_pc.modules.pop("shopee_check_pc", None)
            return _load_shopee_pc_module(force_retry=True)
        return False

warnings.filterwarnings("ignore")

# ==========================================================
# [1] CẤU HÌNH CLOUD, CONSTANTS & CUSTOM EMOJI
# ==========================================================
import socket

BOT_TOKEN = os.getenv("BOT_TOKEN")
MONGO_URI = os.getenv("MONGO_URI")
SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip()
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "").strip()
BOT_DATABASE_NAME = os.getenv("BOT_DATABASE_NAME", "shop_database").strip() or "shop_database"
BANK_TOKEN = os.getenv("BANK_TOKEN")
VIETNAM_ADDRESS_OLD_FILE = os.getenv(
    "VIETNAM_ADDRESS_OLD_FILE",
    os.path.join(BASE_DIR, "data", "vietnam_latest_address_full.json")
)
VIETNAM_ADDRESS_NEW_FILE = os.getenv(
    "VIETNAM_ADDRESS_NEW_FILE",
    os.path.join(BASE_DIR, "data", "vietnam_2026_address_newest.json")
)
VIETNAM_ADDRESS_COLLECTION = os.getenv("VIETNAM_ADDRESS_COLLECTION", "vietnam_address_catalog")
VIETNAM_ADDRESS_NEW_OLD_MAP_URL = os.getenv(
    "VIETNAM_ADDRESS_NEW_OLD_MAP_URL",
    "https://tracuusapnhap.vn/wp-admin/admin-ajax.php",
).strip()
VIETNAM_ADDRESS_NEW_OLD_MAP_TYPE = os.getenv("VIETNAM_ADDRESS_NEW_OLD_MAP_TYPE", "tinh-moi-full").strip()
ADDRESS_KIT_BASE_URL = os.getenv("ADDRESS_KIT_BASE_URL", "https://production.cas.so/address-kit").rstrip("/")
ADDRESS_KIT_EFFECTIVE_DATE = os.getenv("ADDRESS_KIT_EFFECTIVE_DATE", "latest").strip() or "latest"
ADDRESS_KIT_CACHE_TTL = int(os.getenv("ADDRESS_KIT_CACHE_TTL", "21600"))

try:
    admin_env = os.getenv("ADMIN_IDS", os.getenv("ADMIN_ID", "0"))
    ADMIN_IDS = [int(x.strip()) for x in str(admin_env).split(',') if x.strip().lstrip('-').isdigit()]
    if not ADMIN_IDS:
        ADMIN_IDS = [0]
except Exception:
    ADMIN_IDS = [0]

try:
    MAIN_ADMIN_ID = int(os.getenv("MAIN_ADMIN_ID", str(ADMIN_IDS[0] if ADMIN_IDS else 0)))
except Exception:
    MAIN_ADMIN_ID = ADMIN_IDS[0] if ADMIN_IDS else 0

BANK_ID = os.getenv("BANK_ID", "BIDV")
BANK_ACC = os.getenv("BANK_ACC", "8818168832")
BANK_NAME = os.getenv("BANK_NAME", "HOANG NGOC NGUYEN")
ITEMS_PER_PAGE = 4

SHOPEE_ACCOUNT_INFO_URL = "https://shopee.vn/api/v4/account/basic/get_account_info"
SHOPEE_PDP_GET_PC_URL = "https://shopee.vn/api/v4/pdp/get_pc"
SHOPEE_PDP_GET_RW_URL = "https://shopee.vn/api/v4/pdp/get_rw"
SHOPEE_ITEM_GET_URL = "https://shopee.vn/api/v4/item/get"
SHOPEE_ITEM_RATINGS_URL = "https://shopee.vn/api/v2/item/get_ratings"
SHOPEE_TRACKING_INFO_URL = "https://shopee.vn/api/v2/shipping/get_tracking_info"
SHOPEE_SHORT_URL_API_URL = "https://shopee.vn/api/v4/pages/is_short_url/"
SHOPEE_COOKIE_WARMUP_PATH = os.getenv("SHOPEE_COOKIE_WARMUP_PATH", "bot_cookie_init")
SHOPEE_PDP_TZ_OFFSET_MINUTES = int(os.getenv("SHOPEE_PDP_TZ_OFFSET_MINUTES", "420"))
SHOPEE_BROWSER_FETCH_ENABLED = os.getenv("SHOPEE_BROWSER_FETCH_ENABLED", "false").lower() == "true"
SHOPEE_BROWSER_FETCH_TIMEOUT = int(os.getenv("SHOPEE_BROWSER_FETCH_TIMEOUT", "24"))
SHOPEE_BROWSER_FETCH_SCRIPT = os.getenv("SHOPEE_BROWSER_FETCH_SCRIPT", os.path.join(BASE_DIR, "shopee_browser_fetch.js"))
SHOPEE_CHROME_PATH = os.getenv("SHOPEE_CHROME_PATH", "")
SHOPEE_API_REQUEST_TIMEOUT = float(os.getenv("SHOPEE_API_REQUEST_TIMEOUT", "5"))
SHOPEE_LEGACY_API_FALLBACK = os.getenv("SHOPEE_LEGACY_API_FALLBACK", "false").lower() == "true"
ORDER_MAX_QTY_PER_ITEM = int(os.getenv("ORDER_MAX_QTY_PER_ITEM", "20"))
BOT_TEXT_FILE_MAX_BYTES = int(os.getenv("BOT_TEXT_FILE_MAX_BYTES", str(5 * 1024 * 1024)))
SHOPEE_QR_API_BASE = os.getenv("SHOPEE_QR_API_BASE", "https://qrshopee.vercel.app").rstrip("/")
SHOPEE_QR_TIMEOUT = int(os.getenv("SHOPEE_QR_TIMEOUT", "300"))
SHOPEE_QR_POLL_INTERVAL = float(os.getenv("SHOPEE_QR_POLL_INTERVAL", "3.0"))
SHOPEE_COOKIE_VALIDITY_DAYS = int(os.getenv("SHOPEE_COOKIE_VALIDITY_DAYS", "7"))
SHOPEE_GLOBAL_COOKIE_SETTING_ID = "global_shopee_scan_cookie"
SHOPEE_COOKIE_NOTICE_SETTING_ID = "global_shopee_cookie_notice"
SHOPEE_QR_DEVICE_NAME = os.getenv("SHOPEE_QR_DEVICE_NAME", "Chrome on Windows")
SHOPEE_QR_AUTO_POLL = os.getenv("SHOPEE_QR_AUTO_POLL", "true").lower() == "true"
SHOPEE_PRODUCT_SCAN_RETRIES = max(1, int(os.getenv("SHOPEE_PRODUCT_SCAN_RETRIES", "2")))
SHOPEE_PRODUCT_SCAN_RETRY_DELAY = max(0.1, float(os.getenv("SHOPEE_PRODUCT_SCAN_RETRY_DELAY", "0.7")))
WEBCHECK_API_BASE = os.getenv("WEBCHECK_API_BASE", "https://quanlymvd.xyz/api").rstrip("/")
WEBCHECK_BOT_API_TOKEN = (
    os.getenv("WEBCHECK_BOT_API_TOKEN")
    or os.getenv("BOT_API_TOKEN")
    or os.getenv("INTERNAL_BOT_API_TOKEN")
    or BOT_TOKEN
    or ""
).strip()
WEBCHECK_SESSION_TELEGRAM_ID = os.getenv("WEBCHECK_SESSION_TELEGRAM_ID", "").strip()
SHOPEE_SESSION_DB_NAME = os.getenv("SHOPEE_SESSION_DB_NAME", "").strip()
IS_RENDER_RUNTIME = os.getenv("RENDER", "").lower() == "true" or bool(os.getenv("RENDER_EXTERNAL_URL", ""))
BOT_PARALLEL_WORKERS = max(1, min(64, int(os.getenv("BOT_PARALLEL_WORKERS", "6"))))
SHOPEE_BROWSER_POOL_SIZE = max(
    1,
    min(
        6,
        int(os.getenv("SHOPEE_BROWSER_POOL_SIZE", "2")),
    ),
)
SHOPEE_CHECK_WARMUP_WORKERS = max(
    1,
    min(SHOPEE_BROWSER_POOL_SIZE, int(os.getenv("SHOPEE_CHECK_WARMUP_WORKERS", "1"))),
)
SHOPEE_BROWSER_PAGE_CONCURRENCY = 1
SHOPEE_ACCOUNT_BROWSER_FALLBACK = os.getenv("SHOPEE_ACCOUNT_BROWSER_FALLBACK", "true").lower() == "true"
SHOPEE_ACCOUNT_BROWSER_TIMEOUT = float(os.getenv("SHOPEE_ACCOUNT_BROWSER_TIMEOUT", "8.0"))
SHOPEE_ACCOUNT_BROWSER_SLEEP = float(os.getenv("SHOPEE_ACCOUNT_BROWSER_SLEEP", "1"))
SHOPEE_CHECK_FAST_TIMEOUT_RAW = float(os.getenv("SHOPEE_CHECK_FAST_TIMEOUT", "1.2"))
SHOPEE_CHECK_FAST_TIMEOUT_MAX = float(os.getenv("SHOPEE_CHECK_FAST_TIMEOUT_MAX", "2.5"))
SHOPEE_CHECK_FAST_TIMEOUT = min(max(0.6, SHOPEE_CHECK_FAST_TIMEOUT_RAW), max(0.6, SHOPEE_CHECK_FAST_TIMEOUT_MAX))
SHOPEE_CHECK_QUICK_BUDGET = float(os.getenv("SHOPEE_CHECK_QUICK_BUDGET", "2.8"))
SHOPEE_CHECK_LOCAL_TIMEOUT = float(os.getenv("SHOPEE_CHECK_LOCAL_TIMEOUT", "1.2"))
SHOPEE_CHECK_CACHE_TTL = 0.0
SHOPEE_CHECK_DB_CACHE = False
SHOPEE_CHECK_DB_CACHE_TTL = 0.0
SHOPEE_CHECK_DB_CACHE_COLLECTION = os.getenv("SHOPEE_CHECK_DB_CACHE_COLLECTION", "shopeeaccountlookupcaches").strip() or "shopeeaccountlookupcaches"
SHOPEE_CHECK_LOCAL_MAX_SESSIONS = max(
    1,
    min(4, int(os.getenv("SHOPEE_CHECK_LOCAL_MAX_SESSIONS", str(SHOPEE_BROWSER_PAGE_CONCURRENCY)))),
)
SHOPEE_CHECK_SESSION_BATCH_SIZE = 1
SHOPEE_CHECK_RETRY_DELAY = float(os.getenv("SHOPEE_CHECK_RETRY_DELAY", "0.35"))
SHOPEE_CHECK_MAX_WAIT_SECONDS = float(os.getenv("SHOPEE_CHECK_MAX_WAIT_SECONDS", "0"))
SHOPEE_CHECK_MAX_LOCAL_ROUNDS = int(os.getenv("SHOPEE_CHECK_MAX_LOCAL_ROUNDS", "1"))
SHOPEE_CHECK_HYDRATE_TIMEOUT = float(os.getenv("SHOPEE_CHECK_HYDRATE_TIMEOUT", "0.8"))
SHOPEE_CHECK_HYDRATED_COOKIE_TTL = float(os.getenv("SHOPEE_CHECK_HYDRATED_COOKIE_TTL", "300"))
SHOPEE_CHECK_WARMUP = os.getenv(
    "SHOPEE_CHECK_WARMUP",
    "true" if os.name == "nt" or IS_RENDER_RUNTIME else "false",
).lower() == "true"
SHOPEE_CHECK_CONCURRENCY = max(
    1,
    min(
        SHOPEE_BROWSER_POOL_SIZE,
        int(os.getenv("SHOPEE_CHECK_CONCURRENCY", str(SHOPEE_BROWSER_POOL_SIZE))),
    ),
)
SHOPEE_CHECK_BATCH_MAX = max(1, min(10, int(os.getenv("SHOPEE_CHECK_BATCH_MAX", "10"))))
SHOPEE_CHECK_BROWSER_FIRST_IF_READY = os.getenv("SHOPEE_CHECK_BROWSER_FIRST_IF_READY", "true").lower() == "true"
SHOPEE_CHECK_BROWSER_RACE_ON_COLD = os.getenv("SHOPEE_CHECK_BROWSER_RACE_ON_COLD", "true").lower() == "true"
SHOPEE_CHECK_KEEPALIVE = os.getenv("SHOPEE_CHECK_KEEPALIVE", "false").lower() == "true"
SHOPEE_CHECK_KEEPALIVE_INTERVAL = float(os.getenv("SHOPEE_CHECK_KEEPALIVE_INTERVAL", "30"))
SHOPEE_CHECK_DIRECT_BAD_TTL = float(os.getenv("SHOPEE_CHECK_DIRECT_BAD_TTL", "1800"))
SHOPEE_CHECK_BROWSER_BAD_TTL = float(os.getenv("SHOPEE_CHECK_BROWSER_BAD_TTL", "180"))
SHOPEE_CHECK_WEB_FALLBACK = False
SHOPEE_CHECK_WEB_FALLBACK_TIMEOUT_RAW = float(os.getenv("SHOPEE_CHECK_WEB_FALLBACK_TIMEOUT", "8"))
SHOPEE_CHECK_WEB_FALLBACK_TIMEOUT_MAX = float(os.getenv("SHOPEE_CHECK_WEB_FALLBACK_TIMEOUT_MAX", "24"))
SHOPEE_CHECK_WEB_FALLBACK_TIMEOUT = min(
    max(0.5, SHOPEE_CHECK_WEB_FALLBACK_TIMEOUT_RAW),
    max(0.5, SHOPEE_CHECK_WEB_FALLBACK_TIMEOUT_MAX),
)
SHOPEE_CHECK_SKIP_WEB_WHEN_LOCAL_BLOCKED = os.getenv("SHOPEE_CHECK_SKIP_WEB_WHEN_LOCAL_BLOCKED", "false").lower() == "true"
# Render uses the same logged-in browser logic as the local bot first. Webcheck
# remains a fallback because Shopee can block one datacenter IP while another
# path is still usable.
SHOPEE_CHECK_WEB_ON_BLOCK = False
SHOPEE_CHECK_RENDER_LOCAL_FIRST = os.getenv("SHOPEE_CHECK_RENDER_LOCAL_FIRST", "true").lower() == "true"
SHOPEE_CHECK_ALLOW_WEB_RACE = False
SHOPEE_CHECK_WEB_FIRST = False
SHOPEE_CHECK_WEB_MAX_SESSIONS = int(os.getenv("SHOPEE_CHECK_WEB_MAX_SESSIONS", "3"))
SHOPEE_CHECK_WEB_RETRIES = max(1, int(os.getenv("SHOPEE_CHECK_WEB_RETRIES", "1")))
SHOPEE_CHECK_RENDER_BROWSER_ONLY = os.getenv("SHOPEE_CHECK_RENDER_BROWSER_ONLY", "false").lower() == "true"
SHOPEE_CHECK_SUBPROCESS = os.getenv("SHOPEE_CHECK_SUBPROCESS", "true" if os.name == "nt" else "false").lower() == "true"
SHOPEE_CHECK_WORKER_TIMEOUT = float(os.getenv("SHOPEE_CHECK_WORKER_TIMEOUT", "12.0"))
SHOPEE_CHECK_WORKER_MAX_TIMEOUTS = int(os.getenv("SHOPEE_CHECK_WORKER_MAX_TIMEOUTS", "3"))
SHOPEE_CHECK_WORKER_NICE = int(os.getenv("SHOPEE_CHECK_WORKER_NICE", "10" if IS_RENDER_RUNTIME else "0"))
SHOPEE_CHECK_BACKGROUND_WARMUP = os.getenv(
    "SHOPEE_CHECK_BACKGROUND_WARMUP",
    "true" if (IS_RENDER_RUNTIME or os.name == "nt") and SHOPEE_CHECK_SUBPROCESS else "false",
).lower() == "true"
SHOPEE_CHECK_BACKGROUND_WARMUP_DELAY = float(os.getenv("SHOPEE_CHECK_BACKGROUND_WARMUP_DELAY", "0.2"))
SHOPEE_CHECK_COLD_BROWSER_TIMEOUT = float(os.getenv("SHOPEE_CHECK_COLD_BROWSER_TIMEOUT", "1.2" if IS_RENDER_RUNTIME else "2.0"))
SHOPEE_CHECK_WARMUP_TIMEOUT = float(os.getenv("SHOPEE_CHECK_WARMUP_TIMEOUT", "10.0"))
SHOPEE_CHECK_WARMING_RETRIES = int(os.getenv("SHOPEE_CHECK_WARMING_RETRIES", "1"))
SHOPEE_CHECK_WARMING_RETRY_DELAY = float(os.getenv("SHOPEE_CHECK_WARMING_RETRY_DELAY", "0.3"))
SHOPEE_CHECK_INFLIGHT_POLL_TIMEOUT = float(os.getenv("SHOPEE_CHECK_INFLIGHT_POLL_TIMEOUT", "0.8"))
SHOPEE_CHECK_COOKIELESS_BROWSER = os.getenv("SHOPEE_CHECK_COOKIELESS_BROWSER", "false").lower() == "true"
SHOPEE_CHECK_PREFER_COOKIELESS_BROWSER = os.getenv("SHOPEE_CHECK_PREFER_COOKIELESS_BROWSER", "false").lower() == "true"
SHOPEE_CHECK_STARTUP_WAIT_READY = os.getenv("SHOPEE_CHECK_STARTUP_WAIT_READY", "false").lower() == "true"
SHOPEE_CHECK_STARTUP_RETRIES = int(os.getenv("SHOPEE_CHECK_STARTUP_RETRIES", "1"))
SHOPEE_CHECK_STARTUP_RETRY_DELAY = float(os.getenv("SHOPEE_CHECK_STARTUP_RETRY_DELAY", "0.3"))
SHOPEE_CHECK_SKIP_DIRECT_WHEN_BROWSER_READY = os.getenv("SHOPEE_CHECK_SKIP_DIRECT_WHEN_BROWSER_READY", "false").lower() == "true"
SHOPEE_CHECK_SKIP_DIRECT_WHEN_FAST_STATUS = os.getenv("SHOPEE_CHECK_SKIP_DIRECT_WHEN_FAST_STATUS", "false").lower() == "true"
SHOPEE_CHECK_SKIP_WEB_WHEN_BROWSER_READY = os.getenv("SHOPEE_CHECK_SKIP_WEB_WHEN_BROWSER_READY", "false").lower() == "true"
SHOPEE_CHECK_BROWSER_COOKIE_CACHE_TTL = float(os.getenv("SHOPEE_CHECK_BROWSER_COOKIE_CACHE_TTL", "120"))
SHOPEE_CHECK_UNTIL_SUCCESS = False
SHOPEE_CHECK_RETRY_MAX_ATTEMPTS = 0
SHOPEE_CHECK_RETRY_BASE_DELAY = float(os.getenv("SHOPEE_CHECK_RETRY_BASE_DELAY", "0.5"))
SHOPEE_CHECK_RETRY_MAX_DELAY = float(os.getenv("SHOPEE_CHECK_RETRY_MAX_DELAY", "2.0"))
SHOPEE_CHECK_RETRY_STATUS_INTERVAL = float(os.getenv("SHOPEE_CHECK_RETRY_STATUS_INTERVAL", "5.0"))
SHOPEE_CHECK_USE_STORED_PROXY = os.getenv(
    "SHOPEE_CHECK_USE_STORED_PROXY",
    os.getenv("SHOPEE_CHECK_USE_PROXY", "false"),
).lower() == "true"
SHOPEE_CHECK_PREFER_PROXY = (
    SHOPEE_CHECK_USE_STORED_PROXY
    and os.getenv("SHOPEE_CHECK_PREFER_PROXY", "false").lower() == "true"
)
SHOPEE_CHECK_USE_MONGO_PROXY = os.getenv("SHOPEE_CHECK_USE_MONGO_PROXY", "true").lower() == "true"
SHOPEE_CHECK_PROXY_ROTATE_EVERY = max(1, int(os.getenv("SHOPEE_CHECK_PROXY_ROTATE_EVERY", "200")))
SHOPEE_CHECK_PROXY_RETRY_ATTEMPTS = max(1, min(4, int(os.getenv("SHOPEE_CHECK_PROXY_RETRY_ATTEMPTS", "1"))))
SHOPEE_CHECK_DATABASE_SESSION_ATTEMPTS = max(1, min(6, int(os.getenv("SHOPEE_CHECK_DATABASE_SESSION_ATTEMPTS", "3"))))
SHOPEE_CHECK_PROXY_ATTEMPT_TIMEOUT = max(6.0, float(os.getenv("SHOPEE_CHECK_PROXY_ATTEMPT_TIMEOUT", "18")))
SHOPEE_CHECK_PREFER_DATABASE_SESSION = os.getenv("SHOPEE_CHECK_PREFER_DATABASE_SESSION", "true").lower() == "true"
SHOPEE_CHECK_BROWSER_HYDRATE = os.getenv("SHOPEE_CHECK_BROWSER_HYDRATE", "true").lower() == "true"
SHOPEE_CHECK_BROWSER_HYDRATE_TIMEOUT = float(os.getenv("SHOPEE_CHECK_BROWSER_HYDRATE_TIMEOUT", "6.0"))
SHOPEE_CHECK_WAIT_BROWSER_ON_BLOCK = os.getenv("SHOPEE_CHECK_WAIT_BROWSER_ON_BLOCK", "true").lower() == "true"
SHOPEE_CHECK_BLOCKED_BROWSER_TIMEOUT = float(os.getenv("SHOPEE_CHECK_BLOCKED_BROWSER_TIMEOUT", "6.0"))
SHOPEE_CHECK_FAST_STATUS = os.getenv("SHOPEE_CHECK_FAST_STATUS", "true").lower() == "true"
SHOPEE_CHECK_FAST_STATUS_COLD_TIMEOUT = float(os.getenv("SHOPEE_CHECK_FAST_STATUS_COLD_TIMEOUT", "6.0"))
SHOPEE_CHECK_WEB_FAST_STATUS = os.getenv("SHOPEE_CHECK_WEB_FAST_STATUS", "true").lower() == "true"
SHOPEE_CHECK_FAST_REPLY = os.getenv("SHOPEE_CHECK_FAST_REPLY", "true").lower() == "true"
SHOPEE_CHECK_FULL_ENRICH = False
SHOPEE_CHECK_FULL_ENRICH_TIMEOUT = float(os.getenv("SHOPEE_CHECK_FULL_ENRICH_TIMEOUT", "8.0"))
if IS_RENDER_RUNTIME:
    SHOPEE_CHECK_STARTUP_WAIT_READY = False
    SHOPEE_CHECK_WEB_FIRST = False
    SHOPEE_CHECK_RENDER_LOCAL_FIRST = True
    SHOPEE_CHECK_ALLOW_WEB_RACE = False
    SHOPEE_CHECK_COOKIELESS_BROWSER = False
    SHOPEE_CHECK_PREFER_COOKIELESS_BROWSER = False
    SHOPEE_CHECK_WORKER_TIMEOUT = min(max(float(SHOPEE_CHECK_WORKER_TIMEOUT), 8.0), 12.0)
    SHOPEE_CHECK_WARMUP_TIMEOUT = min(max(float(SHOPEE_CHECK_WARMUP_TIMEOUT), 6.0), 10.0)
    SHOPEE_CHECK_BLOCKED_BROWSER_TIMEOUT = min(max(float(SHOPEE_CHECK_BLOCKED_BROWSER_TIMEOUT), 4.0), 6.0)
    if not os.getenv("SHOPEE_CHECK_FORCE_KEEPALIVE") and os.getenv("SHOPEE_CHECK_KEEPALIVE", "").lower() not in {"1", "true", "yes", "on"}:
        SHOPEE_CHECK_KEEPALIVE = False
BOT_CONCURRENT_UPDATES = max(1, min(16, int(os.getenv("BOT_CONCURRENT_UPDATES", str(min(6, BOT_PARALLEL_WORKERS))))))
BAN_CHECK_CACHE_TTL = float(os.getenv("BAN_CHECK_CACHE_TTL", "45"))
BAN_CHECK_TIMEOUT = float(os.getenv("BAN_CHECK_TIMEOUT", "0.8"))
GROUP_TRACK_CACHE_TTL = float(os.getenv("GROUP_TRACK_CACHE_TTL", "900"))
SPX_LOGS_MAX_BYTES = int(os.getenv("SPX_LOGS_MAX_BYTES", str(100 * 1024 * 1024)))
SPX_LOGS_CLEANUP_INTERVAL = int(os.getenv("SPX_LOGS_CLEANUP_INTERVAL", "300"))
SPX_LOGS_CLEANUP_MIN_INTERVAL = float(os.getenv("SPX_LOGS_CLEANUP_MIN_INTERVAL", "30"))
AUTO_TRACKING_CONCURRENCY = max(1, min(8, int(os.getenv("AUTO_TRACKING_CONCURRENCY", "4"))))
TRACKING_PROXY_DB_NAME = os.getenv("TRACKING_PROXY_DB_NAME", "shopee_web").strip() or "shopee_web"
TRACKING_PROXY_COLLECTION = os.getenv("TRACKING_PROXY_COLLECTION", "system_proxies").strip() or "system_proxies"
TRACKING_PROXY_ROTATE_EVERY = max(1, int(os.getenv("TRACKING_PROXY_ROTATE_EVERY", "300")))
TRACKING_USE_MONGO_PROXY = os.getenv("TRACKING_USE_MONGO_PROXY", "true").lower() == "true"
TRACKING_REQUEST_TIMEOUT = max(5.0, float(os.getenv("TRACKING_REQUEST_TIMEOUT", "8")))
SPX_TRACKING_API_URL = os.getenv(
    "SPX_TRACKING_API_URL",
    "https://spx.vn/shipment/order/open/order/get_order_info",
).strip()
BOT_STATE_FILE = os.getenv("BOT_STATE_FILE", "").strip()
if not BOT_STATE_FILE:
    BOT_STATE_FILE = os.path.join(BASE_DIR, "bot_state.pickle")
elif not os.path.isabs(BOT_STATE_FILE):
    BOT_STATE_FILE = os.path.join(BASE_DIR, BOT_STATE_FILE)
KIOT_PROXY_API_BASE = os.getenv("KIOT_PROXY_API_BASE", "https://api.kiotproxy.com/api/v1/proxies").rstrip("/")
KIOT_PROXY_KEYS = [k.strip() for k in os.getenv("KIOT_PROXY_KEYS", "").split(",") if k.strip()]
KIOT_PROXY_SETTING_ID = "kiot_proxy_keys"
CHANGE_MAIL_USE_KIOT_PROXY = os.getenv("CHANGE_MAIL_USE_KIOT_PROXY", "true").lower() == "true"
CHANGE_MAIL_PROXY_WAIT_BUFFER = int(os.getenv("CHANGE_MAIL_PROXY_WAIT_BUFFER", "3"))
CHANGE_MAIL_MAX_PROXY_WAIT = int(os.getenv("CHANGE_MAIL_MAX_PROXY_WAIT", "12"))
CHANGE_MAIL_API_TIMEOUT = float(os.getenv("CHANGE_MAIL_API_TIMEOUT", "180"))
CHANGE_MAIL_API_ATTEMPT_TIMEOUT = float(os.getenv("CHANGE_MAIL_API_ATTEMPT_TIMEOUT", str(min(45.0, CHANGE_MAIL_API_TIMEOUT))))
CHANGE_MAIL_API_RETRIES = max(1, int(os.getenv("CHANGE_MAIL_API_RETRIES", "1")))
CHANGE_MAIL_LOOKUP_TIMEOUT = float(os.getenv("CHANGE_MAIL_LOOKUP_TIMEOUT", "8"))
CHANGE_MAIL_PROXY_TOTAL_TIMEOUT = float(os.getenv("CHANGE_MAIL_PROXY_TOTAL_TIMEOUT", "15"))
CHANGE_MAIL_WORKER_COUNT = max(1, min(16, int(os.getenv("CHANGE_MAIL_WORKER_COUNT", str(min(4, BOT_PARALLEL_WORKERS))))))
SHOPEE_WORKER_CONCURRENCY = max(
    1,
    min(
        SHOPEE_BROWSER_POOL_SIZE,
        int(os.getenv("SHOPEE_WORKER_CONCURRENCY", str(SHOPEE_BROWSER_POOL_SIZE))),
    ),
)
CHANGE_MAIL_EMAIL_LINK = os.getenv("CHANGE_MAIL_EMAIL_LINK", "false").lower() == "true"
CHANGE_MAIL_VERIFY_MODE = os.getenv("CHANGE_MAIL_VERIFY_MODE", "link").strip().lower()
CHANGE_MAIL_OTP_TRIES = int(os.getenv("CHANGE_MAIL_OTP_TRIES", "20"))
CHANGE_MAIL_OTP_DELAY_MS = int(os.getenv("CHANGE_MAIL_OTP_DELAY_MS", "1000"))
CHANGE_MAIL_STAGE_COUNT = 6
SHOPEE_UTILITY_API_TIMEOUT = float(os.getenv("SHOPEE_UTILITY_API_TIMEOUT", str(max(CHANGE_MAIL_API_TIMEOUT, 180))))
ADD_MAIL_PRICE = int(os.getenv("ADD_MAIL_PRICE", "0"))
ORDER_QUICK_QTY_OPTIONS = [1, 2, 3, 4, 5]
DIRECT_TRACKING_BATCH_MAX = max(2, min(10, int(os.getenv("DIRECT_TRACKING_BATCH_MAX", "10"))))
DIRECT_TRACKING_BATCH_TTL = max(300, int(os.getenv("DIRECT_TRACKING_BATCH_TTL", "86400")))

SHOPEE_QR_SCANNED_STATUSES = {"SCANNED", "CONFIRMED", "AUTHORIZED", "AUTHED", "SUCCESS", "APPROVED", "OK", "DONE"}
SHOPEE_QR_PENDING_STATUSES = {"PENDING", "WAITING", "UNKNOWN", "INIT", "CREATED"}
SHOPEE_QR_SESSIONS: Dict[str, Dict[str, Any]] = {}
SHOPEE_QR_CALLBACKS: Dict[str, str] = {}
CHANGE_MAIL_QUEUE: asyncio.Queue = asyncio.Queue()
CHANGE_MAIL_WORKER_TASKS: List[asyncio.Task] = []
CHANGE_MAIL_BATCHES: Dict[str, Dict[str, Any]] = {}
CHANGE_MAIL_PROXY_CURSOR = itertools.count()
SHOPEE_LOOKUP_CACHE: Dict[str, Tuple[float, dict]] = {}
SHOPEE_CHECK_HYDRATED_COOKIE_CACHE: Dict[str, Tuple[float, str]] = {}
SHOPEE_CHECK_DIRECT_BAD_CACHE: Dict[str, Tuple[float, str]] = {}
SHOPEE_CHECK_BROWSER_BAD_CACHE: Dict[str, Tuple[float, str]] = {}
SHOPEE_CHECK_BROWSER_COOKIE_CACHE: Dict[str, Any] = {}
SHOPEE_LOOKUP_INFLIGHT: Dict[str, asyncio.Task] = {}
SHOPEE_ACTIVE_BATCH_USERS: Dict[int, int] = {}
SHOPEE_BATCH_BLOCK_NOTIFIED_USERS: Dict[int, bool] = {}
SHOPEE_CHECK_SEMAPHORE: Optional[asyncio.Semaphore] = None
SHOPEE_CHECK_WARMUP_TASK: Optional[asyncio.Task] = None
SHOPEE_CHECK_KEEPALIVE_TASK: Optional[asyncio.Task] = None
SHOPEE_CHECK_WORKER: Optional["ShopeeCheckWorkerPool"] = None
SHOPEE_CHECK_WORKER_READY = False
BAN_CHECK_CACHE: Dict[int, Tuple[float, bool]] = {}
GROUP_TRACK_CACHE: Dict[int, Tuple[float, str]] = {}
DIRECT_TRACKING_BATCH_SESSIONS: Dict[str, Dict[str, Any]] = {}
BANK_HTTP_CLIENT: Optional[httpx.AsyncClient] = None
BOT_POST_INIT_DONE = False
SPX_LOGS_CLEANUP_LOCK: Optional[asyncio.Lock] = None
SPX_LOGS_CLEANUP_LAST_TS = 0.0
AUTO_TRACKING_LOCK: Optional[asyncio.Lock] = None
TRACKING_PROXY_LOCK: Optional[asyncio.Lock] = None
TRACKING_PROXY_CURRENT = ""
TRACKING_PROXY_CURRENT_ID: Any = None
TRACKING_PROXY_CURRENT_USES = 0
TRACKING_PROXY_RETRY_AFTER = 0.0
TRACKING_HTTP_CLIENTS: Dict[str, httpx.AsyncClient] = {}
SHOPEE_CHECK_PROXY_LOCK: Optional[asyncio.Lock] = None
SHOPEE_CHECK_PROXY_CURRENT = ""
SHOPEE_CHECK_PROXY_CURRENT_ID: Any = None
SHOPEE_CHECK_PROXY_CURRENT_USES = 0
SHOPEE_CHECK_PROXY_RETRY_AFTER = 0.0

VN_TZ = timezone(timedelta(hours=7))

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=getattr(logging, LOG_LEVEL, logging.INFO),
)
logger = logging.getLogger(__name__)

# --- KHAI BÁO CUSTOM EMOJI IDS ---
ID_TRAIN, ID_TICK, ID_USER, ID_BAG = '5337310405100329878', '6255771332940663641', '4967667085606912536', '4970023558068568720'
ID_MONEY, ID_CART, ID_TIME, ID_GEAR = '5224257782013769471', '4967523779728114410', '5780543148782522693', '5352917710663602258'
ID_BAN, ID_FLY_MONEY, ID_BOX, ID_PIN = '5280803324273115630', '5359491278369213431', '5854908544712707500', '5327792224996451109'
ID_DIAMOND, ID_TAG, ID_NOTE, ID_CALL = '5972072533833289156', '4967853603151676186', '5188272613272591128', '4969971262546772590'
ID_GIFT, ID_NEW, ID_LINK, ID_CHAT_NEW = '5440502878491930005', '6255699873274793068', '6147720581522397566', '6255561528083221310'
ID_ARROW, ID_ALARM = '5213214459023076318', '5212987491476319897'
ID_CHART = '5028746137645876535'
ID_BACK = '5444872853096773280'
ID_SEARCH = '5362061893605279054'
ID_WAIT = '5386367538735104399'
ID_REFRESH = '5264727218734524899'
ID_CROSS = '5974083768233760323'
ID_RECOVER_OK = '5260463209562776385'
ID_RECOVER_NO = '5429452773747860261'
ID_TADA, ID_DOWN, ID_BULB, ID_DOT, ID_WARN = '6328074912640534314', '5438285489956209459', '5212970698154188129', '5422477557880597443', '5215305227627931680'

# GÁN THẺ HTML CHO EMOJI ĐỘNG
H_TRAIN, H_TICK, H_USER, H_BAG = f'<tg-emoji emoji-id="{ID_TRAIN}">🚂</tg-emoji>', f'<tg-emoji emoji-id="{ID_TICK}">✅</tg-emoji>', f'<tg-emoji emoji-id="{ID_USER}">👤</tg-emoji>', f'<tg-emoji emoji-id="{ID_BAG}">🛍</tg-emoji>'
H_MONEY, H_CART, H_TIME, H_GEAR = f'<tg-emoji emoji-id="{ID_MONEY}">💰</tg-emoji>', f'<tg-emoji emoji-id="{ID_CART}">🛒</tg-emoji>', f'<tg-emoji emoji-id="{ID_TIME}">🕒</tg-emoji>', f'<tg-emoji emoji-id="{ID_GEAR}">⚙️</tg-emoji>'
H_BAN, H_FLY_MONEY, H_BOX, H_PIN = f'<tg-emoji emoji-id="{ID_BAN}">🚫</tg-emoji>', f'<tg-emoji emoji-id="{ID_FLY_MONEY}">💸</tg-emoji>', f'<tg-emoji emoji-id="{ID_BOX}">📦</tg-emoji>', f'<tg-emoji emoji-id="{ID_PIN}">📍</tg-emoji>'
H_DIAMOND, H_TAG, H_NOTE, H_CALL = f'<tg-emoji emoji-id="{ID_DIAMOND}">🔹</tg-emoji>', f'<tg-emoji emoji-id="{ID_TAG}">🔖</tg-emoji>', f'<tg-emoji emoji-id="{ID_NOTE}">📝</tg-emoji>', f'<tg-emoji emoji-id="{ID_CALL}">📞</tg-emoji>'
H_GIFT = f'<tg-emoji emoji-id="{ID_GIFT}">🎁</tg-emoji>'
H_NEW = f'<tg-emoji emoji-id="{ID_NEW}">🆕</tg-emoji>'
H_LINK = f'<tg-emoji emoji-id="{ID_LINK}">🔗</tg-emoji>'
H_CHAT_NEW = f'<tg-emoji emoji-id="{ID_CHAT_NEW}">💬</tg-emoji>'
H_ARROW = f'<tg-emoji emoji-id="{ID_ARROW}">➡️</tg-emoji>'
H_BACK = f'<tg-emoji emoji-id="{ID_BACK}">⏪</tg-emoji>'
H_ALARM = f'<tg-emoji emoji-id="{ID_ALARM}">🚨</tg-emoji>'
H_CHART = f'<tg-emoji emoji-id="{ID_CHART}">📈</tg-emoji>'
H_SEARCH = f'<tg-emoji emoji-id="{ID_SEARCH}">🔎</tg-emoji>'
H_WAIT = f'<tg-emoji emoji-id="{ID_WAIT}">⌛</tg-emoji>'
H_REFRESH = f'<tg-emoji emoji-id="{ID_REFRESH}">🔄</tg-emoji>'
H_CROSS = f'<tg-emoji emoji-id="{ID_CROSS}">✖️</tg-emoji>'
H_RECOVER_OK = f'<tg-emoji emoji-id="{ID_RECOVER_OK}">✅</tg-emoji>'
H_RECOVER_NO = f'<tg-emoji emoji-id="{ID_RECOVER_NO}">❌</tg-emoji>'

H_TADA = f'<tg-emoji emoji-id="{ID_TADA}">🎉</tg-emoji>'
H_DOWN = f'<tg-emoji emoji-id="{ID_DOWN}">👇</tg-emoji>'
H_BULB = f'<tg-emoji emoji-id="{ID_BULB}">💡</tg-emoji>'
H_DOT = f'<tg-emoji emoji-id="{ID_DOT}">🔘</tg-emoji>'
H_WARN = f'<tg-emoji emoji-id="{ID_WARN}">⚠️</tg-emoji>'

_TelegramInlineKeyboardButton = InlineKeyboardButton
_BUTTON_DYNAMIC_ICON_RE = re.compile(r"^\s*<tg-emoji\b[^>]*>.*?</tg-emoji>\s*", re.I)
_BUTTON_DYNAMIC_ICON_SUFFIX_RE = re.compile(r"\s*<tg-emoji\b[^>]*>.*?</tg-emoji>\s*$", re.I)
_BUTTON_STATIC_ICON_RE = re.compile(
    r"^\s*(?:(?:[\u2190-\u21ff\u2300-\u23ff\u2460-\u24ff\u25a0-\u27bf\u2900-\u2bff]|[\U0001f000-\U0001faff])(?:\ufe0f|\u20e3)?\s*)+"
)
_BUTTON_STATIC_ICON_SUFFIX_RE = re.compile(
    r"\s*(?:(?:[\u2190-\u21ff\u2300-\u23ff\u2460-\u24ff\u25a0-\u27bf\u2900-\u2bff]|[\U0001f000-\U0001faff])(?:\ufe0f|\u20e3)?\s*)+$"
)

def clean_inline_button_text(text: Any) -> str:
    raw = str(text or "")
    label = raw.strip()
    for _ in range(6):
        cleaned = _BUTTON_DYNAMIC_ICON_RE.sub("", label).strip()
        cleaned = _BUTTON_DYNAMIC_ICON_SUFFIX_RE.sub("", cleaned).strip()
        cleaned = _BUTTON_STATIC_ICON_RE.sub("", cleaned).strip()
        cleaned = _BUTTON_STATIC_ICON_SUFFIX_RE.sub("", cleaned).strip()
        if cleaned == label:
            break
        label = cleaned
    return label or raw.strip() or raw

def pick_inline_button_emoji_id(text: Any, callback_data: str = "", url: str = "", web_app: Any = None) -> str:
    label = clean_inline_button_text(text)
    data = str(callback_data or "")
    lower = label.lower()
    source = f"{lower} {data.lower()}"
    if any(key in source for key in ("hủy", "huỷ", "cancel", "reject", "xóa", "xoá", "delete")):
        return ID_CROSS
    if any(key in source for key in ("util_qr_cookie", "qr", "spc_st", "cookie")):
        return ID_LINK
    if any(key in source for key in ("util_add_mail", "add mail", "change mail", "email", "mail")):
        return ID_NOTE
    if any(key in source for key in ("util_add_address", "địa chỉ", "dia chi", "address", "phường", "xã", "tỉnh")):
        return ID_PIN
    if any(key in source for key in ("util_add_cart", "giỏ", "gio", "cart", "sản phẩm", "product")):
        return ID_CART
    if "ban" in source:
        return ID_BAN
    elif any(key in source for key in ("check", "kiểm tra", "tra cứu", "tìm", "search", "lọc số", "loc so", "qr_check")):
        return ID_SEARCH
    elif any(key in source for key in ("đang", "chờ", "wait", "loading", "pending", "queue", "progress")):
        return ID_WAIT
    elif any(key in source for key in ("làm mới", "refresh", "update", "cập nhật")):
        return ID_REFRESH
    elif any(key in source for key in ("tiếp tục", "thêm", "add", "new", "nhập kho", "import", "dán")):
        return ID_NEW
    elif any(key in source for key in ("quay lại", "trước", "back", "thu gọn")):
        return ID_BACK
    elif any(key in source for key in ("sau", "next", "tiếp theo")):
        return ID_ARROW
    elif any(key in source for key in ("xem", "mở", "chi tiết", "mini app", "web", "url", "link")) or url or web_app:
        return ID_LINK
    elif any(key in source for key in ("duyệt", "approve", "hoàn thành", "done", "giữ nguyên", "bỏ qua", "skip")):
        return ID_TICK
    elif any(key in source for key in ("proxy", "key")):
        return ID_GEAR
    elif any(key in source for key in ("thanh toán", "chuyển khoản", "số dư", "payment", "pay")):
        return ID_MONEY
    elif any(key in source for key in ("đơn", "order", "tracking", "vận đơn")):
        return ID_BOX
    elif any(key in source for key in ("sản phẩm", "sp", "product", "gói")):
        return ID_CART
    elif any(key in source for key in ("admin", "hỗ trợ", "support", "nhắn tin")):
        return ID_CHAT_NEW
    elif any(key in source for key in ("trang", "page", "thống kê", "stats")):
        return ID_CHART
    return ID_DIAMOND

def InlineKeyboardButton(*args: Any, **kwargs: Any) -> _TelegramInlineKeyboardButton:
    callback_data = str(kwargs.get("callback_data") or "")
    url = str(kwargs.get("url") or "")
    web_app = kwargs.get("web_app")
    if args:
        raw_text = args[0]
        args = (clean_inline_button_text(raw_text), *args[1:])
    elif "text" in kwargs:
        raw_text = kwargs["text"]
        kwargs["text"] = clean_inline_button_text(raw_text)
    else:
        raw_text = ""
    api_kwargs = dict(kwargs.get("api_kwargs") or {})
    api_kwargs.setdefault("icon_custom_emoji_id", pick_inline_button_emoji_id(raw_text, callback_data, url, web_app))
    kwargs["api_kwargs"] = api_kwargs
    return _TelegramInlineKeyboardButton(*args, **kwargs)

MENU_FILTER = filters.Regex("^(📋|🚚|📈|📊|⚙️|📢|👤|🛍|📦|👑|🔄|💬|✅|🔕|🔔|🌐|📍|🚫|🛒|💳|🎁|🔑|🔎|📞|🎟️|📧|🧰)")
TEXT_FILTER = filters.TEXT & ~filters.COMMAND & ~MENU_FILTER

# ==========================================================
# [2] KHAI BÁO STATE & TRẠNG THÁI ĐƠN HÀNG
# ==========================================================
class States:
    CHON_LINK, CHON_TINH, CHON_XA, CHON_DUONG, CHON_GHI_CHU, CHON_TEN_NGUOI_NHAN, CHON_SDT, GUI_BILL = range(8)
    BROADCAST_MSG = 8
    NHAP_TEN_SP, NHAP_GIA_SP = range(9, 11)
    NHAP_MA_DON, NHAP_LO_TRINH, NHAP_LY_DO_HUY, NHAP_MA_SPX = range(11, 15)
    USER_CANCEL_STT = 15
    ADMIN_CANCEL_ID, ADMIN_CANCEL_REASON = 16, 17
    NHAP_TIEN_TRUOC = 18
    CHON_DON_CAP_NHAT, UPD_TINH, UPD_XA, UPD_DUONG = range(19, 23)
    NHAP_USERNAME_BAN = 23
    ADMIN_CHON_LOAI_SP = 24
    ADMIN_NHAP_TUT_LINK = 25
    CHON_SL_ACC = 26
    ADMIN_CHON_SP_NHAP_ACC = 27
    ADMIN_NHAP_LIST_ACC = 28
    NHAP_TIEN_NAP = 29
    USER_NHAP_MA_TRACKING = 30
    USER_NHAP_GHI_CHU_TRACKING = 31
    CHON_THANH_TOAN = 32
    NHAP_BUY_NOTE = 33
    EDIT_CHON_LOAI = 34
    EDIT_CHON_SP = 35
    EDIT_NHAP_NOTE = 36
    EDIT_NHAP_GIA = 37
    CHON_PHAN_LOAI = 38
    CHON_SO_LUONG = 39
    ADMIN_NHAP_GLOBAL_COOKIE = 40
    ADMIN_SEARCH_ACCOUNT = 41
    LOC_SO_NHAP_SO = 42
    ADMIN_CHANGE_MAIL_INPUT = 43
    ADMIN_PROXY_KEY_INPUT = 44
    UTIL_ADD_ADDRESS_INPUT = 45
    UTIL_ADD_CART_INPUT = 46
    UTIL_ADDRESS_TINH = 47
    UTIL_ADDRESS_XA = 48
    UTIL_ADDRESS_DUONG = 49
SPX_LOGS_CLEANUP_LAST_TS = 0.0
AUTO_TRACKING_LOCK: Optional[asyncio.Lock] = None
TRACKING_PROXY_LOCK: Optional[asyncio.Lock] = None
TRACKING_PROXY_CURRENT = ""
TRACKING_PROXY_CURRENT_ID: Any = None
TRACKING_PROXY_CURRENT_USES = 0
TRACKING_PROXY_RETRY_AFTER = 0.0
TRACKING_HTTP_CLIENTS: Dict[str, httpx.AsyncClient] = {}
SHOPEE_CHECK_PROXY_LOCK: Optional[asyncio.Lock] = None
SHOPEE_CHECK_PROXY_CURRENT = ""
SHOPEE_CHECK_PROXY_CURRENT_ID: Any = None
SHOPEE_CHECK_PROXY_CURRENT_USES = 0
SHOPEE_CHECK_PROXY_RETRY_AFTER = 0.0

VN_TZ = timezone(timedelta(hours=7))

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=getattr(logging, LOG_LEVEL, logging.INFO),
)
logger = logging.getLogger(__name__)

# --- KHAI BÁO CUSTOM EMOJI IDS ---
ID_TRAIN, ID_TICK, ID_USER, ID_BAG = '5337310405100329878', '6255771332940663641', '4967667085606912536', '4970023558068568720'
ID_MONEY, ID_CART, ID_TIME, ID_GEAR = '5224257782013769471', '4967523779728114410', '5780543148782522693', '5352917710663602258'
ID_BAN, ID_FLY_MONEY, ID_BOX, ID_PIN = '5280803324273115630', '5359491278369213431', '5854908544712707500', '5327792224996451109'
ID_DIAMOND, ID_TAG, ID_NOTE, ID_CALL = '5972072533833289156', '4967853603151676186', '5188272613272591128', '4969971262546772590'
ID_GIFT, ID_NEW, ID_LINK, ID_CHAT_NEW = '5440502878491930005', '6255699873274793068', '6147720581522397566', '6255561528083221310'
ID_ARROW, ID_ALARM = '5213214459023076318', '5212987491476319897'
ID_CHART = '5028746137645876535'
ID_BACK = '5444872853096773280'
ID_SEARCH = '5362061893605279054'
ID_WAIT = '5386367538735104399'
ID_REFRESH = '5264727218734524899'
ID_CROSS = '5974083768233760323'
ID_RECOVER_OK = '5260463209562776385'
ID_RECOVER_NO = '5429452773747860261'
ID_TADA, ID_DOWN, ID_BULB, ID_DOT, ID_WARN = '6328074912640534314', '5438285489956209459', '5212970698154188129', '5422477557880597443', '5215305227627931680'

# GÁN THẺ HTML CHO EMOJI ĐỘNG
H_TRAIN, H_TICK, H_USER, H_BAG = f'<tg-emoji emoji-id="{ID_TRAIN}">🚂</tg-emoji>', f'<tg-emoji emoji-id="{ID_TICK}">✅</tg-emoji>', f'<tg-emoji emoji-id="{ID_USER}">👤</tg-emoji>', f'<tg-emoji emoji-id="{ID_BAG}">🛍</tg-emoji>'
H_MONEY, H_CART, H_TIME, H_GEAR = f'<tg-emoji emoji-id="{ID_MONEY}">💰</tg-emoji>', f'<tg-emoji emoji-id="{ID_CART}">🛒</tg-emoji>', f'<tg-emoji emoji-id="{ID_TIME}">🕒</tg-emoji>', f'<tg-emoji emoji-id="{ID_GEAR}">⚙️</tg-emoji>'
H_BAN, H_FLY_MONEY, H_BOX, H_PIN = f'<tg-emoji emoji-id="{ID_BAN}">🚫</tg-emoji>', f'<tg-emoji emoji-id="{ID_FLY_MONEY}">💸</tg-emoji>', f'<tg-emoji emoji-id="{ID_BOX}">📦</tg-emoji>', f'<tg-emoji emoji-id="{ID_PIN}">📍</tg-emoji>'
H_DIAMOND, H_TAG, H_NOTE, H_CALL = f'<tg-emoji emoji-id="{ID_DIAMOND}">🔹</tg-emoji>', f'<tg-emoji emoji-id="{ID_TAG}">🔖</tg-emoji>', f'<tg-emoji emoji-id="{ID_NOTE}">📝</tg-emoji>', f'<tg-emoji emoji-id="{ID_CALL}">📞</tg-emoji>'
H_GIFT = f'<tg-emoji emoji-id="{ID_GIFT}">🎁</tg-emoji>'
H_NEW = f'<tg-emoji emoji-id="{ID_NEW}">🆕</tg-emoji>'
H_LINK = f'<tg-emoji emoji-id="{ID_LINK}">🔗</tg-emoji>'
H_CHAT_NEW = f'<tg-emoji emoji-id="{ID_CHAT_NEW}">💬</tg-emoji>'
H_ARROW = f'<tg-emoji emoji-id="{ID_ARROW}">➡️</tg-emoji>'
H_BACK = f'<tg-emoji emoji-id="{ID_BACK}">⏪</tg-emoji>'
H_ALARM = f'<tg-emoji emoji-id="{ID_ALARM}">🚨</tg-emoji>'
H_CHART = f'<tg-emoji emoji-id="{ID_CHART}">📈</tg-emoji>'
H_SEARCH = f'<tg-emoji emoji-id="{ID_SEARCH}">🔎</tg-emoji>'
H_WAIT = f'<tg-emoji emoji-id="{ID_WAIT}">⌛</tg-emoji>'
H_REFRESH = f'<tg-emoji emoji-id="{ID_REFRESH}">🔄</tg-emoji>'
H_CROSS = f'<tg-emoji emoji-id="{ID_CROSS}">✖️</tg-emoji>'
H_RECOVER_OK = f'<tg-emoji emoji-id="{ID_RECOVER_OK}">✅</tg-emoji>'
H_RECOVER_NO = f'<tg-emoji emoji-id="{ID_RECOVER_NO}">❌</tg-emoji>'

H_TADA = f'<tg-emoji emoji-id="{ID_TADA}">🎉</tg-emoji>'
H_DOWN = f'<tg-emoji emoji-id="{ID_DOWN}">👇</tg-emoji>'
H_BULB = f'<tg-emoji emoji-id="{ID_BULB}">💡</tg-emoji>'
H_DOT = f'<tg-emoji emoji-id="{ID_DOT}">🔘</tg-emoji>'
H_WARN = f'<tg-emoji emoji-id="{ID_WARN}">⚠️</tg-emoji>'

# ==========================================================
# [2] KHAI BÁO STATE & TRẠNG THÁI ĐƠN HÀNG
# ==========================================================
class States:
    CHON_LINK, CHON_TINH, CHON_XA, CHON_DUONG, CHON_GHI_CHU, CHON_TEN_NGUOI_NHAN, CHON_SDT, GUI_BILL = range(8)
    BROADCAST_MSG = 8
    NHAP_TEN_SP, NHAP_GIA_SP = range(9, 11)
    NHAP_MA_DON, NHAP_LO_TRINH, NHAP_LY_DO_HUY, NHAP_MA_SPX = range(11, 15)
    USER_CANCEL_STT = 15
    ADMIN_CANCEL_ID, ADMIN_CANCEL_REASON = 16, 17
    NHAP_TIEN_TRUOC = 18
    CHON_DON_CAP_NHAT, UPD_TINH, UPD_XA, UPD_DUONG = range(19, 23)
    NHAP_USERNAME_BAN = 23
    ADMIN_CHON_LOAI_SP = 24
    ADMIN_NHAP_TUT_LINK = 25
    CHON_SL_ACC = 26
    ADMIN_CHON_SP_NHAP_ACC = 27
    ADMIN_NHAP_LIST_ACC = 28
    NHAP_TIEN_NAP = 29
    USER_NHAP_MA_TRACKING = 30
    USER_NHAP_GHI_CHU_TRACKING = 31
    CHON_THANH_TOAN = 32
    NHAP_BUY_NOTE = 33
    EDIT_CHON_LOAI = 34
    EDIT_CHON_SP = 35
    EDIT_NHAP_NOTE = 36
    EDIT_NHAP_GIA = 37
    CHON_PHAN_LOAI = 38
    CHON_SO_LUONG = 39
    ADMIN_NHAP_GLOBAL_COOKIE = 40
    ADMIN_SEARCH_ACCOUNT = 41
    LOC_SO_NHAP_SO = 42
    ADMIN_CHANGE_MAIL_INPUT = 43
    ADMIN_PROXY_KEY_INPUT = 44
    UTIL_ADD_ADDRESS_INPUT = 45
    UTIL_ADD_CART_INPUT = 46
    UTIL_ADDRESS_TINH = 47
    UTIL_ADDRESS_XA = 48
    UTIL_ADDRESS_DUONG = 49
    UTIL_ADDRESS_NAME = 50
    UTIL_ADDRESS_PHONE = 51
    UTIL_CART_LINK = 52
    UTIL_CART_VARIANT = 53
    UTIL_CART_QTY = 54
    NHAP_GIAM_GIA_SP = 55
    EDIT_DISCOUNT_CHON_SP = 56
    EDIT_DISCOUNT_NHAP = 57
    CHON_THEM_LINK = 58
    CANCELLED = "🔴 Đã hủy"
    COMPLETED = "✅ Giao thành công"
    DELIVERING = "🚚 Đang giao hàng"

class ProductType:
    ORDER = "order"
    ACC = "acc"
    TUT = "tut"
    TOPUP = "topup"
    TRACKING_ONLY = "tracking_only"

class Carrier:
    SPX = "SPX"
    GHN = "GHN"
    SHOPEE = "Shopee"
    NONE = "None"

# ==========================================================
# [3] KHỞI TẠO DATABASE (SUPABASE / MONGODB)
# ==========================================================
client = None
db = None
products_col = None
orders_col = None
users_col = None
settings_col = None
logs_col = None
groups_col = None
processed_tx_col = None
accounts_col = None
address_catalog_col = None
system_proxies_col = None
shopee_session_account_cols: List[Any] = []

if SUPABASE_URL and SUPABASE_KEY:
    try:
        from supabase_adapter import AsyncSupabaseClient
        client = AsyncSupabaseClient(SUPABASE_URL, SUPABASE_KEY)
        db = client[BOT_DATABASE_NAME]
        products_col = db['products']
        orders_col = db['orders']
        users_col = db['users']
        settings_col = db['settings']
        logs_col = db['spx_logs']
        groups_col = db['groups']
        processed_tx_col = db['processed_transactions']
        accounts_col = db['accounts']
        address_catalog_col = db[VIETNAM_ADDRESS_COLLECTION]
        system_proxies_col = client[TRACKING_PROXY_DB_NAME][TRACKING_PROXY_COLLECTION]
        shopee_session_account_cols = [db['accounts']]
        logging.info("🌐 [SUCCESS] Đã kết nối Supabase Database thành công!")
    except Exception as exc:
        logging.error(f"❌ Khởi tạo Supabase thất bại: {exc}")
elif MONGO_URI:
    mongo_client_kwargs: Dict[str, Any] = {}
    if certifi is not None:
        mongo_client_kwargs["tlsCAFile"] = certifi.where()
    client = AsyncIOMotorClient(MONGO_URI, **mongo_client_kwargs)
    db = client[BOT_DATABASE_NAME]
    products_col = db['products']
    orders_col = db['orders']
    users_col = db['users']
    settings_col = db['settings']
    logs_col = db['spx_logs']
    groups_col = db['groups']
    processed_tx_col = db['processed_transactions']
    accounts_col = db['accounts']
    address_catalog_col = db[VIETNAM_ADDRESS_COLLECTION]
    system_proxies_col = client[TRACKING_PROXY_DB_NAME][TRACKING_PROXY_COLLECTION]
    session_db_names: List[str] = []
    parsed_mongo_db = urllib.parse.urlparse(MONGO_URI).path.strip("/").split("?")[0] if MONGO_URI else ""
    for name in (SHOPEE_SESSION_DB_NAME, parsed_mongo_db, "shopee_web", BOT_DATABASE_NAME, "shop_database"):
        if name and name not in session_db_names:
            session_db_names.append(name)
    shopee_session_account_cols = [client[name]["accounts"] for name in session_db_names]

async def init_db(app: Application) -> None:
    if client is None: return
    await orders_col.create_index("order_id", unique=True)
    await orders_col.create_index("user_id")
    await logs_col.create_index("tracking_code")
    await groups_col.create_index("chat_id", unique=True)
    await accounts_col.create_index("product_id")
    await orders_col.create_index([("status", 1), ("type", 1), ("product_id", 1), ("sale_completed_at", -1)])
    await orders_col.create_index("delivered_accounts.name")
    await orders_col.create_index("delivered_at")
    await address_catalog_col.create_index("version")
    await ensure_vietnam_address_catalog()
    ensure_change_mail_worker(app)

    is_init = await settings_col.find_one({"_id": "is_init"})
    if not is_init:
        if await products_col.count_documents({}) == 0:
            await products_col.insert_many([
                {"name": "Gói Shopee - Mã 80K", "price": 30000, "type": ProductType.ORDER, "discount_rule": {"type": "fixed", "amount": 80000, "raw": "80"}},
                {"name": "Gói Shopee - Mã 100K", "price": 35000, "type": ProductType.ORDER, "discount_rule": {"type": "fixed", "amount": 100000, "raw": "100"}},
                {"name": "Tài khoản Shopee", "price": 17000, "type": ProductType.ACC}
            ])
        await settings_col.insert_one({"_id": "is_init", "value": True})
    async for product in products_col.find({"type": ProductType.ORDER, "discount_rule": {"$exists": False}}):
        await products_col.update_one(
            {"_id": product["_id"]},
            {"$set": {"discount_rule": infer_discount_rule_from_product(product)}},
        )

ADDRESS_CATALOG_CACHE: Dict[str, dict] = {}
ADDRESS_CATALOG_SPECS = {
    "old": {
        "label": "Địa chỉ hành chính cũ",
        "short_label": "Cũ",
        "file": VIETNAM_ADDRESS_OLD_FILE,
    },
    "new": {
        "label": "Địa chỉ hành chính 2026",
        "short_label": "2026",
        "file": VIETNAM_ADDRESS_NEW_FILE,
    },
}
ADDRESS_REGION_LABELS = {
    "Mien_Bac": "Miền Bắc",
    "Mien_Trung": "Miền Trung",
    "Mien_Nam": "Miền Nam",
}
ADDRESS_REGION_KEYS = ("Mien_Bac", "Mien_Trung", "Mien_Nam")
ADDRESS_2026_PROVINCE_REGION_BY_CODE = {
    "01": "Mien_Bac", "04": "Mien_Bac", "08": "Mien_Bac", "11": "Mien_Bac", "12": "Mien_Bac",
    "14": "Mien_Bac", "15": "Mien_Bac", "19": "Mien_Bac", "20": "Mien_Bac", "22": "Mien_Bac",
    "24": "Mien_Bac", "25": "Mien_Bac", "31": "Mien_Bac", "33": "Mien_Bac", "37": "Mien_Bac",
    "38": "Mien_Trung", "40": "Mien_Trung", "42": "Mien_Trung", "44": "Mien_Trung", "46": "Mien_Trung",
    "48": "Mien_Trung", "51": "Mien_Trung", "52": "Mien_Trung", "56": "Mien_Trung", "66": "Mien_Trung",
    "68": "Mien_Trung",
    "75": "Mien_Nam", "79": "Mien_Nam", "80": "Mien_Nam", "82": "Mien_Nam", "86": "Mien_Nam",
    "91": "Mien_Nam", "92": "Mien_Nam", "96": "Mien_Nam",
}
ADDRESS_PAGE_SIZE = 20
ADDRESS_NEW_OLD_MAP_ID = "new_old_map"

def empty_address_regions() -> Dict[str, List[dict]]:
    return {key: [] for key in ADDRESS_REGION_KEYS}

def normalize_address_province_code(value: Any) -> str:
    code = str(value or "").strip()
    if code.isdigit() and len(code) < 2:
        return code.zfill(2)
    return code

def address_region_for_province(province: dict, fallback: str = "") -> str:
    code = normalize_address_province_code(
        province.get("province_code")
        or province.get("code")
        or province.get("id")
        or ""
    ) if isinstance(province, dict) else ""
    if code in ADDRESS_2026_PROVINCE_REGION_BY_CODE:
        return ADDRESS_2026_PROVINCE_REGION_BY_CODE[code]
    if code.isdigit():
        numeric_code = int(code)
        if numeric_code <= 37:
            return "Mien_Bac"
        if numeric_code <= 68:
            return "Mien_Trung"
        return "Mien_Nam"
    return fallback if fallback in ADDRESS_REGION_KEYS else "Mien_Nam"

def normalize_address_catalog_regions(data: dict) -> Dict[str, List[dict]]:
    regions = empty_address_regions()
    if not isinstance(data, dict):
        return regions
    for source_region, provinces in data.items():
        if not isinstance(provinces, list):
            continue
        for province in provinces:
            if not isinstance(province, dict):
                continue
            region = address_region_for_province(province, str(source_region or ""))
            regions.setdefault(region, []).append(province)
    return {key: regions.get(key, []) for key in ADDRESS_REGION_KEYS}

def address_catalog_summary(data: dict) -> Tuple[int, int, int]:
    province_count = 0
    district_count = 0
    ward_count = 0
    for provinces in (data or {}).values():
        if not isinstance(provinces, list):
            continue
        province_count += len(provinces)
        for province in provinces:
            districts = province.get("districts") if isinstance(province, dict) else None
            if isinstance(districts, list):
                district_count += len(districts)
                for district in districts:
                    wards = district.get("wards") if isinstance(district, dict) else None
                    if isinstance(wards, list):
                        ward_count += len(wards)
            else:
                wards = province.get("wards") if isinstance(province, dict) else None
                if isinstance(wards, list):
                    ward_count += len(wards)
    return province_count, district_count, ward_count

async def import_vietnam_address_catalog_version(version: str, source_file: str) -> bool:
    if not source_file or not os.path.exists(source_file):
        return False
    try:
        with open(source_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return False
        regions = normalize_address_catalog_regions(data)
        province_count, district_count, ward_count = address_catalog_summary(regions)
        spec = ADDRESS_CATALOG_SPECS.get(version, {})
        doc = {
            "_id": version,
            "version": version,
            "label": spec.get("label") or version,
            "regions": regions,
            "province_count": province_count,
            "district_count": district_count,
            "ward_count": ward_count,
            "source_file": source_file,
            "updated_at": datetime.now(VN_TZ),
        }
        if address_catalog_col is not None:
            await address_catalog_col.replace_one({"_id": version}, doc, upsert=True)
        ADDRESS_CATALOG_CACHE[version] = doc
        return True
    except Exception as e:
        logger.warning("Không import được catalog địa chỉ %s: %s", version, e)
        return False

async def ensure_vietnam_address_catalog() -> None:
    if address_catalog_col is None:
        return
    for version, spec in ADDRESS_CATALOG_SPECS.items():
        try:
            exists = await address_catalog_col.find_one({"_id": version}, {"_id": 1, "updated_at": 1})
            if exists:
                continue
            await import_vietnam_address_catalog_version(version, spec.get("file") or "")
        except Exception as e:
            logger.warning("Không kiểm tra được catalog địa chỉ %s: %s", version, e)
    await get_vietnam_new_old_address_map()

async def get_addresskit_latest_catalog() -> dict:
    cached = ADDRESS_CATALOG_CACHE.get("new")
    now_ts = time.time()
    if cached and now_ts - float(cached.get("fetched_at_ts") or 0) <= ADDRESS_KIT_CACHE_TTL:
        return cached

    try:
        async with httpx.AsyncClient(timeout=25.0, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}) as client_http:
            provinces_response, communes_response = await asyncio.gather(
                client_http.get(f"{ADDRESS_KIT_BASE_URL}/{ADDRESS_KIT_EFFECTIVE_DATE}/provinces"),
                client_http.get(f"{ADDRESS_KIT_BASE_URL}/{ADDRESS_KIT_EFFECTIVE_DATE}/communes"),
            )
        provinces_response.raise_for_status()
        communes_response.raise_for_status()
        provinces_payload = provinces_response.json()
        communes_payload = communes_response.json()
        raw_communes = communes_payload.get("communes") or []
        old_level_sample = next(
            (
                item for item in raw_communes
                if str(item.get("districtCode") or item.get("districtName") or "").strip()
            ),
            None,
        )
        if old_level_sample:
            raise RuntimeError(
                f"AddressKit effectiveDate={ADDRESS_KIT_EFFECTIVE_DATE} đang trả danh mục 3 cấp cũ; "
                "bot chỉ chấp nhận danh mục mới 2 cấp."
            )
        communes_by_province: Dict[str, List[dict]] = {}
        for item in raw_communes:
            code = str(item.get("code") or "").strip()
            name = str(item.get("name") or "").strip()
            province_code = str(item.get("provinceCode") or "").strip()
            province_name = str(item.get("provinceName") or "").strip()
            if not code or not name or not province_code or not province_name:
                continue
            if normalize_address_admin_full_name(name) == normalize_address_admin_full_name(province_name):
                continue
            communes_by_province.setdefault(province_code, []).append({
                "ward_code": code,
                "ward_name": name,
                "name": name,
                "province_code": province_code,
                "province_name": province_name,
            })
        regions = empty_address_regions()
        for item in provinces_payload.get("provinces") or []:
            code = str(item.get("code") or "").strip()
            name = str(item.get("name") or "").strip()
            if not code or not name:
                continue
            wards = sorted(communes_by_province.get(code, []), key=lambda ward: normalize_address_admin_full_name(ward.get("ward_name") or ""))
            province = {
                "province_code": code,
                "province_name": name,
                "name": name,
                "wards": wards,
            }
            regions[address_region_for_province(province)].append(province)
        for provinces in regions.values():
            provinces.sort(key=lambda province: normalize_address_admin_full_name(province.get("province_name") or ""))
        province_count, district_count, ward_count = address_catalog_summary(regions)
        doc = {
            "_id": "new",
            "version": "new",
            "label": ADDRESS_CATALOG_SPECS["new"]["label"],
            "regions": regions,
            "province_count": province_count,
            "district_count": district_count,
            "ward_count": ward_count,
            "source": f"{ADDRESS_KIT_BASE_URL}/{ADDRESS_KIT_EFFECTIVE_DATE}",
            "fetched_at_ts": now_ts,
            "updated_at": datetime.now(VN_TZ),
        }
        ADDRESS_CATALOG_CACHE["new"] = doc
        if address_catalog_col is not None:
            await address_catalog_col.replace_one({"_id": "new"}, doc, upsert=True)
        return doc
    except Exception as e:
        logger.warning("Không tải được AddressKit latest catalog: %s", e)
        if cached:
            return cached
        if address_catalog_col is not None:
            try:
                doc = await address_catalog_col.find_one({"_id": "new"})
                if doc:
                    ADDRESS_CATALOG_CACHE["new"] = doc
                    return doc
            except Exception:
                pass
        return {"_id": "new", "version": "new", "label": ADDRESS_CATALOG_SPECS["new"]["label"], "regions": {}}

async def get_vietnam_address_catalog(version: str) -> dict:
    version = "new" if str(version) == "new" else "old"
    if version == "new":
        return await get_addresskit_latest_catalog()
    cached = ADDRESS_CATALOG_CACHE.get(version)
    if cached:
        return cached
    if address_catalog_col is not None:
        doc = await address_catalog_col.find_one({"_id": version})
        if doc:
            ADDRESS_CATALOG_CACHE[version] = doc
            return doc
    spec = ADDRESS_CATALOG_SPECS.get(version, {})
    imported = await import_vietnam_address_catalog_version(version, spec.get("file") or "")
    if imported and ADDRESS_CATALOG_CACHE.get(version):
        return ADDRESS_CATALOG_CACHE[version]
    return {"_id": version, "version": version, "label": spec.get("label") or version, "regions": {}}

def get_address_regions(catalog: dict) -> dict:
    regions = catalog.get("regions") if isinstance(catalog, dict) else {}
    return regions if isinstance(regions, dict) else {}

async def get_vietnam_new_old_address_map() -> List[dict]:
    cached = ADDRESS_CATALOG_CACHE.get(ADDRESS_NEW_OLD_MAP_ID)
    if isinstance(cached, dict) and isinstance(cached.get("data"), list):
        return cached["data"]

    if address_catalog_col is not None:
        try:
            doc = await address_catalog_col.find_one({"_id": ADDRESS_NEW_OLD_MAP_ID})
            if isinstance(doc, dict) and isinstance(doc.get("data"), list):
                ADDRESS_CATALOG_CACHE[ADDRESS_NEW_OLD_MAP_ID] = doc
                return doc["data"]
        except Exception as e:
            logger.warning("Không đọc được map địa chỉ mới-cũ từ MongoDB: %s", e)

    if not VIETNAM_ADDRESS_NEW_OLD_MAP_URL:
        return []

    try:
        async with httpx.AsyncClient(timeout=25.0, headers={"User-Agent": "Mozilla/5.0"}) as client_http:
            response = await client_http.post(
                VIETNAM_ADDRESS_NEW_OLD_MAP_URL,
                data={"action": "get_sapnhap_json", "type": VIETNAM_ADDRESS_NEW_OLD_MAP_TYPE},
            )
        response.raise_for_status()
        payload = response.json()
        items = payload.get("data") if isinstance(payload, dict) and payload.get("success") else []
        if not isinstance(items, list):
            return []
        doc = {
            "_id": ADDRESS_NEW_OLD_MAP_ID,
            "version": ADDRESS_NEW_OLD_MAP_ID,
            "source": VIETNAM_ADDRESS_NEW_OLD_MAP_URL,
            "source_type": VIETNAM_ADDRESS_NEW_OLD_MAP_TYPE,
            "data": items,
            "province_count": len(items),
            "updated_at": datetime.now(VN_TZ),
        }
        if address_catalog_col is not None:
            await address_catalog_col.replace_one({"_id": ADDRESS_NEW_OLD_MAP_ID}, doc, upsert=True)
        ADDRESS_CATALOG_CACHE[ADDRESS_NEW_OLD_MAP_ID] = doc
        return items
    except Exception as e:
        logger.warning("Không tải được map địa chỉ mới-cũ: %s", e)
        return []

def address_option_name(item: dict, key: str) -> str:
    if not isinstance(item, dict):
        return ""
    value = item.get(f"{key}_name") or item.get("name") or ""
    return str(value or "").strip()

def selected_address_data(context: ContextTypes.DEFAULT_TYPE, flow: str) -> dict:
    return context.user_data.setdefault(f"{flow}_address_select", {})

def address_select_nav_rows(flow: str, back_target: str, cancel_data: str, page: int, total_pages: int, page_target: str) -> List[List[InlineKeyboardButton]]:
    rows: List[List[InlineKeyboardButton]] = []
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Trước", callback_data=f"addr_{flow}_{page_target}_{page - 1}"))
    if total_pages > 1:
        nav.append(InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data=f"addr_{flow}_noop"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton("Sau ➡️", callback_data=f"addr_{flow}_{page_target}_{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([
        InlineKeyboardButton("⬅️ Chọn lại bước trước", callback_data=f"addr_{flow}_{back_target}"),
        InlineKeyboardButton("✖️ Huỷ form", callback_data=cancel_data),
    ])
    return rows

def address_choice_rows(flow: str, step: str, options: List[str], page: int, back_target: str, cancel_data: str, max_label: int = 30) -> InlineKeyboardMarkup:
    total_pages = max(1, (len(options) + ADDRESS_PAGE_SIZE - 1) // ADDRESS_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start = page * ADDRESS_PAGE_SIZE
    current_options = options[start:start + ADDRESS_PAGE_SIZE]
    rows: List[List[InlineKeyboardButton]] = []
    current_row: List[InlineKeyboardButton] = []
    for offset, option in enumerate(current_options):
        idx = start + offset
        current_row.append(InlineKeyboardButton(short_button_text(option, max_label), callback_data=f"addr_{flow}_{step}_{idx}"))
        if len(current_row) == 2:
            rows.append(current_row)
            current_row = []
    if current_row:
        rows.append(current_row)
    rows.extend(address_select_nav_rows(flow, back_target, cancel_data, page, total_pages, f"{step}p"))
    return InlineKeyboardMarkup(rows)

def format_address_version_text(flow_label: str) -> str:
    return (
        f"{H_PIN} <b>{flow_label}</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"{H_ARROW} Chọn bộ <b>địa chỉ hành chính</b> muốn dùng:"
    )

def address_version_keyboard(flow: str, cancel_data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("2026", callback_data=f"addr_{flow}_ver_new"),
            InlineKeyboardButton("Cũ", callback_data=f"addr_{flow}_ver_old"),
        ],
        [InlineKeyboardButton("✖️ Huỷ form", callback_data=cancel_data)],
    ])

def address_detail_keyboard(flow: str, cancel_data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("⬅️ Chọn lại bước trước", callback_data=f"addr_{flow}_back_ward"),
            InlineKeyboardButton("✖️ Huỷ form", callback_data=cancel_data),
        ]
    ])

async def prompt_address_version(update: Update, context: ContextTypes.DEFAULT_TYPE, flow: str, msg_ref=None) -> int:
    flow_label = "BƯỚC 3/6: CHỌN ĐỊA CHỈ" if flow == "order" else "ADD ĐỊA CHỈ SHOPEE"
    cancel_data = f"cancel_order_{update.effective_user.id}" if flow == "order" else "util_cancel_address"
    text = format_address_version_text(flow_label)
    markup = address_version_keyboard(flow, cancel_data)
    context.user_data.pop(f"{flow}_address_select", None)
    if update.callback_query:
        msg = await update.callback_query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        msg = await (msg_ref or update.message).reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    remember_cleanup_msg(context, msg)
    return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH

async def prompt_address_region(update: Update, context: ContextTypes.DEFAULT_TYPE, flow: str) -> int:
    data = selected_address_data(context, flow)
    version = data.get("version") or "new"
    catalog = await get_vietnam_address_catalog(version)
    regions = [key for key in ADDRESS_REGION_LABELS if key in get_address_regions(catalog)]
    cancel_data = f"cancel_order_{update.effective_user.id}" if flow == "order" else "util_cancel_address"
    rows = [[InlineKeyboardButton(ADDRESS_REGION_LABELS.get(key, key), callback_data=f"addr_{flow}_reg_{key}")] for key in regions]
    rows.append([
        InlineKeyboardButton("⬅️ Chọn lại bước trước", callback_data=f"addr_{flow}_back_ver"),
        InlineKeyboardButton("✖️ Huỷ form", callback_data=cancel_data),
    ])
    text = (
        f"{H_PIN} <b>CHỌN MIỀN</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"{H_TAG} Bộ địa chỉ: <b>{html.escape(str(catalog.get('label') or version))}</b>\n\n"
        f"{H_ARROW} Chọn miền để lọc tỉnh/thành:"
    )
    await update.callback_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(rows), parse_mode=ParseMode.HTML)
    return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH

async def prompt_address_province(update: Update, context: ContextTypes.DEFAULT_TYPE, flow: str, page: int = 0) -> int:
    data = selected_address_data(context, flow)
    catalog = await get_vietnam_address_catalog(data.get("version") or "new")
    provinces = get_address_regions(catalog).get(data.get("region") or "", [])
    options = [address_option_name(item, "province") for item in provinces]
    cancel_data = f"cancel_order_{update.effective_user.id}" if flow == "order" else "util_cancel_address"
    text = (
        f"{H_PIN} <b>CHỌN TỈNH / THÀNH PHỐ</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"{H_TAG} {html.escape(str(catalog.get('label') or ''))} | {html.escape(ADDRESS_REGION_LABELS.get(data.get('region'), data.get('region') or ''))}\n\n"
        f"{H_ARROW} Chọn tỉnh/thành:"
    )
    await update.callback_query.edit_message_text(
        text,
        reply_markup=address_choice_rows(flow, "prov", options, page, "back_reg", cancel_data),
        parse_mode=ParseMode.HTML
    )
    return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH

def current_address_province(catalog: dict, data: dict) -> Optional[dict]:
    provinces = get_address_regions(catalog).get(data.get("region") or "", [])
    idx = int(data.get("province_index", -1))
    return provinces[idx] if 0 <= idx < len(provinces) else None

def current_address_district(province: dict, data: dict) -> Optional[dict]:
    districts = province.get("districts") if isinstance(province, dict) else []
    idx = int(data.get("district_index", -1))
    return districts[idx] if isinstance(districts, list) and 0 <= idx < len(districts) else None

async def prompt_address_district(update: Update, context: ContextTypes.DEFAULT_TYPE, flow: str, page: int = 0) -> int:
    data = selected_address_data(context, flow)
    catalog = await get_vietnam_address_catalog(data.get("version") or "new")
    province = current_address_province(catalog, data)
    if not province:
        return await prompt_address_province(update, context, flow, 0)
    districts = province.get("districts") if isinstance(province, dict) else []
    if not isinstance(districts, list) or not districts:
        return await prompt_address_ward(update, context, flow, 0)
    options = [address_option_name(item, "district") for item in districts]
    cancel_data = f"cancel_order_{update.effective_user.id}" if flow == "order" else "util_cancel_address"
    text = (
        f"{H_PIN} <b>CHỌN QUẬN / HUYỆN</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"{H_TAG} Tỉnh/TP: <b>{html.escape(data.get('province_name') or '')}</b>\n\n"
        f"{H_ARROW} Chọn quận/huyện:"
    )
    await update.callback_query.edit_message_text(
        text,
        reply_markup=address_choice_rows(flow, "dist", options, page, "back_prov", cancel_data),
        parse_mode=ParseMode.HTML
    )
    return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH

async def prompt_address_ward(update: Update, context: ContextTypes.DEFAULT_TYPE, flow: str, page: int = 0) -> int:
    data = selected_address_data(context, flow)
    catalog = await get_vietnam_address_catalog(data.get("version") or "new")
    province = current_address_province(catalog, data)
    if not province:
        return await prompt_address_province(update, context, flow, 0)
    district = current_address_district(province, data)
    ward_source = district if district else province
    wards = ward_source.get("wards") if isinstance(ward_source, dict) else []
    if not isinstance(wards, list) or not wards:
        await update.callback_query.answer("Không có danh sách phường/xã cho khu vực này.", show_alert=True)
        return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH
    options = [address_option_name(item, "ward") for item in wards]
    cancel_data = f"cancel_order_{update.effective_user.id}" if flow == "order" else "util_cancel_address"
    back_target = "back_dist" if district else "back_prov"
    area_line = data.get("district_name") or data.get("province_name") or ""
    text = (
        f"{H_PIN} <b>CHỌN PHƯỜNG / XÃ</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"{H_TAG} Khu vực: <b>{html.escape(area_line)}</b>\n\n"
        f"{H_ARROW} Chọn phường/xã:"
    )
    await update.callback_query.edit_message_text(
        text,
        reply_markup=address_choice_rows(flow, "ward", options, page, back_target, cancel_data),
        parse_mode=ParseMode.HTML
    )
    return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH

def compose_selected_address_suffix(data: dict) -> str:
    if data.get("version") == "new":
        return ", ".join(part for part in [
            data.get("ward_name") or "",
            data.get("province_name") or "",
        ] if part)
    parts = [
        data.get("ward_name") or "",
        data.get("district_name") or "",
        data.get("province_name") or "",
    ]
    return ", ".join(part for part in parts if part)

def normalize_address_admin_name(value: str) -> str:
    text = unicodedata.normalize("NFD", str(value or "").strip().lower())
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    text = text.replace("đ", "d")
    text = re.sub(r"^(tinh|thanh pho|tp\.?|quan|huyen|thi xa|xa|phuong|thi tran)\s+", "", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip()

def normalize_address_admin_full_name(value: str) -> str:
    text = unicodedata.normalize("NFD", str(value or "").strip().lower())
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    text = text.replace("đ", "d")
    text = re.sub(r"[^\w\s]+", " ", text, flags=re.U)
    return re.sub(r"\s+", " ", text).strip()

def split_address_mapping_ward_name(value: str) -> Tuple[str, str]:
    text = str(value or "").strip()
    match = re.search(r"\(([^)]*)\)", text)
    qualifier = match.group(1).strip() if match else ""
    name = re.sub(r"\s*\([^)]*\)\s*", " ", text).strip()
    return re.sub(r"\s+", " ", name), qualifier

def legacy_address_candidate_label(candidate: dict) -> str:
    return ", ".join(
        part for part in [
            candidate.get("ward_name") or "",
            candidate.get("district_name") or "",
        ] if part
    )

async def resolve_old_address_candidates(province_match: str, old_ward_names: List[str]) -> List[dict]:
    if not old_ward_names:
        return []
    old_catalog = await get_vietnam_address_catalog("old")
    candidates: List[dict] = []
    seen = set()
    for raw_name in old_ward_names:
        ward_name, qualifier = split_address_mapping_ward_name(raw_name)
        ward_match = normalize_address_admin_full_name(ward_name)
        district_hint = normalize_address_admin_name(qualifier)
        if not ward_match:
            continue
        for provinces in get_address_regions(old_catalog).values():
            if not isinstance(provinces, list):
                continue
            for province in provinces:
                province_name = normalize_address_admin_name(address_option_name(province, "province"))
                if province_match and province_name != province_match:
                    continue
                for district in province.get("districts") or []:
                    district_name = address_option_name(district, "district")
                    district_match = normalize_address_admin_name(district_name)
                    if district_hint and district_hint not in district_match and district_match not in district_hint:
                        continue
                    for ward in district.get("wards") or []:
                        old_ward_name = address_option_name(ward, "ward")
                        if normalize_address_admin_full_name(old_ward_name) != ward_match:
                            continue
                        key = (district_name, old_ward_name)
                        if key in seen:
                            continue
                        seen.add(key)
                        candidates.append({
                            "district_name": district_name,
                            "ward_name": old_ward_name,
                            "source_name": raw_name,
                        })
    return candidates

async def find_old_district_hint_for_new_ward_code(data: dict) -> str:
    ward_code = str(data.get("ward_code") or "").strip()
    if not ward_code:
        return ""
    province_match = normalize_address_admin_name(data.get("province_name") or "")
    old_catalog = await get_vietnam_address_catalog("old")
    for provinces in get_address_regions(old_catalog).values():
        if not isinstance(provinces, list):
            continue
        for province in provinces:
            province_name = normalize_address_admin_name(address_option_name(province, "province"))
            if province_match and province_name != province_match:
                continue
            for district in province.get("districts") or []:
                for ward in district.get("wards") or []:
                    if str(ward.get("ward_code") or ward.get("code") or "").strip() == ward_code:
                        return normalize_address_admin_name(address_option_name(district, "district"))
    return ""

def filter_legacy_candidates_by_district_hint(candidates: List[dict], district_hint: str) -> List[dict]:
    if not candidates or not district_hint:
        return candidates
    preferred = [
        candidate for candidate in candidates
        if normalize_address_admin_name(candidate.get("district_name") or "") == district_hint
    ]
    return preferred or candidates

async def find_legacy_admin_candidates_for_new_address(data: dict) -> List[dict]:
    if data.get("district_name") or data.get("version") != "new":
        return []
    selected_ward_name = normalize_address_admin_full_name(data.get("ward_name") or "")
    if not selected_ward_name:
        return []
    province_match = normalize_address_admin_name(data.get("province_name") or "")

    mapping = await get_vietnam_new_old_address_map()
    district_hint = await find_old_district_hint_for_new_ward_code(data)
    for province_item in mapping:
        if normalize_address_admin_name(province_item.get("ten") or "") != province_match:
            continue
        for ward_item in province_item.get("xa") or []:
            if normalize_address_admin_full_name(ward_item.get("ten_xa") or "") != selected_ward_name:
                continue
            candidates = await resolve_old_address_candidates(province_match, ward_item.get("xa_cu") or [])
            if candidates:
                return filter_legacy_candidates_by_district_hint(candidates, district_hint)
            break

    old_catalog = await get_vietnam_address_catalog("old")
    matches = []
    for provinces in get_address_regions(old_catalog).values():
        if not isinstance(provinces, list):
            continue
        for province in provinces:
            province_name = normalize_address_admin_name(address_option_name(province, "province"))
            if province_match and province_name != province_match:
                continue
            for district in province.get("districts") or []:
                for ward in district.get("wards") or []:
                    if normalize_address_admin_full_name(address_option_name(ward, "ward")) == selected_ward_name:
                        matches.append({
                            "district_name": address_option_name(district, "district"),
                            "ward_name": address_option_name(ward, "ward"),
                        })
    return filter_legacy_candidates_by_district_hint(matches, district_hint)

async def find_legacy_admin_for_new_address(data: dict) -> dict:
    matches = await find_legacy_admin_candidates_for_new_address(data)
    if len(matches) == 1:
        return matches[0]
    return {}

async def prompt_address_legacy_ward(update: Update, context: ContextTypes.DEFAULT_TYPE, flow: str, candidates: List[dict], page: int = 0) -> int:
    data = selected_address_data(context, flow)
    data["legacy_candidates"] = candidates
    options = [legacy_address_candidate_label(candidate) for candidate in candidates]
    cancel_data = f"cancel_order_{update.effective_user.id}" if flow == "order" else "util_cancel_address"
    text = (
        f"{H_WARN} <b>CHỌN PHƯỜNG / XÃ CŨ TƯƠNG ỨNG</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"{H_PIN} Địa chỉ mới: <b>{html.escape(compose_selected_address_suffix(data))}</b>\n\n"
        f"{H_NOTE} Shopee hiện vẫn kiểm tra địa chỉ theo danh mục cũ ở một số API.\n"
        f"{H_ARROW} Chọn phường/xã cũ nằm trong khu vực mới này:"
    )
    await update.callback_query.edit_message_text(
        text,
        reply_markup=address_choice_rows(flow, "legacy", options, page, "ward", cancel_data, max_label=38),
        parse_mode=ParseMode.HTML,
    )
    return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH

async def prompt_address_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, flow: str) -> int:
    data = selected_address_data(context, flow)
    suffix = compose_selected_address_suffix(data)
    if data.get("version") == "new":
        legacy_admin = {}
    else:
        legacy_admin = {
            "district_name": data.get("legacy_district_name") or "",
            "ward_name": data.get("legacy_ward_name") or "",
        } if data.get("legacy_ward_name") else await find_legacy_admin_for_new_address(data)
    api_district_name = "" if data.get("version") == "new" else (data.get("district_name") or legacy_admin.get("district_name") or "")
    api_ward_name = data.get("ward_name") or "" if data.get("version") == "new" else (legacy_admin.get("ward_name") or data.get("ward_name") or "")
    if flow == "order":
        context.user_data["tinh"] = data.get("province_name") or ""
        context.user_data["district"] = api_district_name
        context.user_data["xa"] = data.get("ward_name") or ""
        context.user_data["api_ward"] = api_ward_name
        context.user_data["address_version"] = data.get("version") or ""
        context.user_data["province_code"] = data.get("province_code") or ""
        context.user_data["district_code"] = data.get("district_code") or ""
        context.user_data["ward_code"] = data.get("ward_code") or ""
        context.user_data["address_suffix"] = suffix
        cancel_data = f"cancel_order_{update.effective_user.id}"
        text = (
            f"{H_TICK} Đã chọn khu vực: <code>{html.escape(suffix)}</code>\n\n"
            f"{H_PIN} <b>BƯỚC 5/6:</b> Nhập <b>SỐ NHÀ HOẶC ĐỊA CHỈ CỤ THỂ</b>:"
        )
        await update.callback_query.edit_message_text(text, reply_markup=address_detail_keyboard(flow, cancel_data), parse_mode=ParseMode.HTML)
        return States.CHON_DUONG

    util = context.user_data.setdefault("util_address", {})
    util["tinh"] = data.get("province_name") or ""
    util["district"] = api_district_name
    util["xa"] = data.get("ward_name") or ""
    util["api_ward"] = api_ward_name
    util["address_version"] = data.get("version") or ""
    util["province_code"] = data.get("province_code") or ""
    util["district_code"] = data.get("district_code") or ""
    util["ward_code"] = data.get("ward_code") or ""
    util["address_suffix"] = suffix
    text = (
        f"{H_TICK} Đã chọn khu vực: <code>{html.escape(suffix)}</code>\n\n"
        f"{H_PIN} Nhập <b>SỐ NHÀ HOẶC ĐỊA CHỈ CỤ THỂ</b>:"
    )
    await update.callback_query.edit_message_text(text, reply_markup=address_detail_keyboard(flow, "util_cancel_address"), parse_mode=ParseMode.HTML)
    return States.UTIL_ADDRESS_DUONG

async def handle_address_select_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, flow: str) -> int:
    query = update.callback_query
    data_raw = query.data or ""
    parts = data_raw.split("_")
    if len(parts) < 3:
        await query.answer("Nút địa chỉ không hợp lệ.", show_alert=True)
        return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH
    action = parts[2]
    data = selected_address_data(context, flow)

    if action == "noop":
        await query.answer()
        return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH
    if action == "ver" and len(parts) >= 4:
        if parts[3] not in {"new", "old"}:
            data.clear()
            await query.answer("Bộ địa chỉ không hợp lệ.", show_alert=True)
            return await prompt_address_version(update, context, flow)
        version = "new" if parts[3] == "new" else "old"
        data.clear()
        data["version"] = version
        await query.answer(ADDRESS_CATALOG_SPECS.get(version, {}).get("short_label") or "Đã chọn bộ địa chỉ")
        return await prompt_address_region(update, context, flow)
    if action == "back" and len(parts) >= 4:
        target = parts[3]
        await query.answer()
        if target == "ver":
            return await prompt_address_version(update, context, flow)
        if target == "reg":
            data.pop("region", None)
            return await prompt_address_region(update, context, flow)
        if target == "prov":
            for key in ("province_index", "province_name", "province_code", "district_index", "district_name", "district_code", "ward_index", "ward_name", "ward_code", "legacy_candidates", "legacy_district_name", "legacy_ward_name"):
                data.pop(key, None)
            return await prompt_address_province(update, context, flow, 0)
        if target == "dist":
            for key in ("district_index", "district_name", "district_code", "ward_index", "ward_name", "ward_code", "legacy_candidates", "legacy_district_name", "legacy_ward_name"):
                data.pop(key, None)
            return await prompt_address_district(update, context, flow, 0)
        if target == "ward":
            for key in ("ward_index", "ward_name", "ward_code", "legacy_candidates", "legacy_district_name", "legacy_ward_name"):
                data.pop(key, None)
            return await prompt_address_ward(update, context, flow, 0)

    version = data.get("version") or "new"
    catalog = await get_vietnam_address_catalog(version)

    if action == "reg" and len(parts) >= 4:
        region = "_".join(parts[3:])
        if region not in get_address_regions(catalog):
            await query.answer("Miền không hợp lệ.", show_alert=True)
            return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH
        data["region"] = region
        for key in ("province_index", "province_name", "province_code", "district_index", "district_name", "district_code", "ward_index", "ward_name", "ward_code", "legacy_candidates", "legacy_district_name", "legacy_ward_name"):
            data.pop(key, None)
        await query.answer(ADDRESS_REGION_LABELS.get(region, region))
        return await prompt_address_province(update, context, flow, 0)

    if action in {"provp", "distp", "wardp", "legacyp"} and len(parts) >= 4:
        try:
            page = int(parts[3])
        except ValueError:
            page = 0
        await query.answer()
        if action == "provp":
            return await prompt_address_province(update, context, flow, page)
        if action == "distp":
            return await prompt_address_district(update, context, flow, page)
        if action == "wardp":
            return await prompt_address_ward(update, context, flow, page)
        candidates = data.get("legacy_candidates") or await find_legacy_admin_candidates_for_new_address(data)
        return await prompt_address_legacy_ward(update, context, flow, candidates, page)

    if action == "prov" and len(parts) >= 4:
        provinces = get_address_regions(catalog).get(data.get("region") or "", [])
        try:
            idx = int(parts[3])
            province = provinces[idx]
        except Exception:
            await query.answer("Tỉnh/thành không hợp lệ.", show_alert=True)
            return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH
        data["province_index"] = idx
        data["province_name"] = address_option_name(province, "province")
        data["province_code"] = province.get("province_code") or province.get("code") or ""
        for key in ("district_index", "district_name", "ward_index", "ward_name", "legacy_candidates", "legacy_district_name", "legacy_ward_name"):
            data.pop(key, None)
        for key in ("district_code", "ward_code"):
            data.pop(key, None)
        await query.answer(data["province_name"])
        return await prompt_address_district(update, context, flow, 0)

    if action == "dist" and len(parts) >= 4:
        province = current_address_province(catalog, data)
        districts = province.get("districts") if isinstance(province, dict) else []
        try:
            idx = int(parts[3])
            district = districts[idx]
        except Exception:
            await query.answer("Quận/huyện không hợp lệ.", show_alert=True)
            return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH
        data["district_index"] = idx
        data["district_name"] = address_option_name(district, "district")
        data["district_code"] = district.get("district_code") or district.get("code") or ""
        for key in ("ward_index", "ward_name", "ward_code", "legacy_candidates", "legacy_district_name", "legacy_ward_name"):
            data.pop(key, None)
        await query.answer(data["district_name"])
        return await prompt_address_ward(update, context, flow, 0)

    if action == "ward" and len(parts) >= 4:
        province = current_address_province(catalog, data)
        district = current_address_district(province or {}, data) if province else None
        ward_source = district if district else province
        wards = ward_source.get("wards") if isinstance(ward_source, dict) else []
        try:
            idx = int(parts[3])
            ward = wards[idx]
        except Exception:
            await query.answer("Phường/xã không hợp lệ.", show_alert=True)
            return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH
        data["ward_index"] = idx
        data["ward_name"] = address_option_name(ward, "ward")
        data["ward_code"] = ward.get("ward_code") or ward.get("code") or ""
        for key in ("legacy_candidates", "legacy_district_name", "legacy_ward_name"):
            data.pop(key, None)
        await query.answer(data["ward_name"])
        return await prompt_address_detail(update, context, flow)

    if action == "legacy" and len(parts) >= 4:
        candidates = data.get("legacy_candidates") or await find_legacy_admin_candidates_for_new_address(data)
        try:
            idx = int(parts[3])
            candidate = candidates[idx]
        except Exception:
            await query.answer("Phường/xã cũ không hợp lệ.", show_alert=True)
            return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH
        data["legacy_district_name"] = candidate.get("district_name") or ""
        data["legacy_ward_name"] = candidate.get("ward_name") or ""
        await query.answer(legacy_address_candidate_label(candidate))
        return await prompt_address_detail(update, context, flow)

    await query.answer("Nút địa chỉ không hợp lệ.", show_alert=True)
    return States.CHON_TINH if flow == "order" else States.UTIL_ADDRESS_TINH

async def order_address_select_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await handle_address_select_callback(update, context, "order")

async def utility_address_select_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await handle_address_select_callback(update, context, "util")

def get_spx_logs_cleanup_lock() -> asyncio.Lock:
    global SPX_LOGS_CLEANUP_LOCK
    if SPX_LOGS_CLEANUP_LOCK is None:
        SPX_LOGS_CLEANUP_LOCK = asyncio.Lock()
    return SPX_LOGS_CLEANUP_LOCK

def get_auto_tracking_lock() -> asyncio.Lock:
    global AUTO_TRACKING_LOCK
    if AUTO_TRACKING_LOCK is None:
        AUTO_TRACKING_LOCK = asyncio.Lock()
    return AUTO_TRACKING_LOCK

def get_tracking_proxy_lock() -> asyncio.Lock:
    global TRACKING_PROXY_LOCK
    if TRACKING_PROXY_LOCK is None:
        TRACKING_PROXY_LOCK = asyncio.Lock()
    return TRACKING_PROXY_LOCK

def get_shopee_check_proxy_lock() -> asyncio.Lock:
    global SHOPEE_CHECK_PROXY_LOCK
    if SHOPEE_CHECK_PROXY_LOCK is None:
        SHOPEE_CHECK_PROXY_LOCK = asyncio.Lock()
    return SHOPEE_CHECK_PROXY_LOCK

def normalize_system_proxy_url(value: Any) -> str:
    proxy = str(value or "").strip()
    if not proxy:
        return ""
    if "://" not in proxy:
        proxy = f"http://{proxy}"
    try:
        parsed = urllib.parse.urlparse(proxy)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname or not parsed.port:
            return ""
    except (TypeError, ValueError):
        return ""
    return proxy

def tracking_proxy_label(proxy: str) -> str:
    try:
        parsed = urllib.parse.urlparse(proxy)
        return f"{parsed.hostname}:{parsed.port}" if parsed.hostname else "unknown"
    except Exception:
        return "unknown"

async def flush_tracking_proxy_usage_locked() -> None:
    if system_proxies_col is None or TRACKING_PROXY_CURRENT_ID is None or TRACKING_PROXY_CURRENT_USES <= 0:
        return
    try:
        await system_proxies_col.update_one(
            {"_id": TRACKING_PROXY_CURRENT_ID},
            {
                "$inc": {"useCount": TRACKING_PROXY_CURRENT_USES},
                "$set": {"lastUsedAt": datetime.now(timezone.utc)},
            },
        )
    except Exception as e:
        logger.warning("Không cập nhật được lượt dùng tracking proxy: %s", e)

async def select_random_tracking_proxy_locked() -> str:
    global TRACKING_PROXY_CURRENT, TRACKING_PROXY_CURRENT_ID, TRACKING_PROXY_CURRENT_USES
    global TRACKING_PROXY_RETRY_AFTER

    if system_proxies_col is None:
        TRACKING_PROXY_RETRY_AFTER = time.monotonic() + 60
        TRACKING_PROXY_CURRENT_USES = 0
        return TRACKING_PROXY_CURRENT
    try:
        docs = await system_proxies_col.aggregate([
            {
                "$match": {
                    "isActive": True,
                    "formattedProxy": {"$type": "string", "$regex": r"^https?://", "$options": "i"},
                }
            },
            {"$sample": {"size": 1}},
            {"$project": {"formattedProxy": 1}},
        ]).to_list(1)
        if not docs:
            TRACKING_PROXY_RETRY_AFTER = time.monotonic() + 60
            TRACKING_PROXY_CURRENT_USES = 0
            logger.warning(
                "Không có proxy active hợp lệ trong %s.%s",
                TRACKING_PROXY_DB_NAME,
                TRACKING_PROXY_COLLECTION,
            )
            return TRACKING_PROXY_CURRENT

        proxy = normalize_system_proxy_url(docs[0].get("formattedProxy"))
        if not proxy:
            TRACKING_PROXY_RETRY_AFTER = time.monotonic() + 60
            TRACKING_PROXY_CURRENT_USES = 0
            return TRACKING_PROXY_CURRENT

        TRACKING_PROXY_CURRENT = proxy
        TRACKING_PROXY_CURRENT_ID = docs[0].get("_id")
        TRACKING_PROXY_CURRENT_USES = 0
        TRACKING_PROXY_RETRY_AFTER = 0.0
        logger.info(
            "Đã chọn tracking proxy ngẫu nhiên %s; xoay sau %s lượt quét",
            tracking_proxy_label(proxy),
            TRACKING_PROXY_ROTATE_EVERY,
        )
        return proxy
    except Exception as e:
        TRACKING_PROXY_RETRY_AFTER = time.monotonic() + 60
        TRACKING_PROXY_CURRENT_USES = 0
        logger.warning("Không lấy được tracking proxy từ MongoDB: %s", e)
        return TRACKING_PROXY_CURRENT

async def get_tracking_proxy() -> str:
    global TRACKING_PROXY_CURRENT_USES
    if not TRACKING_USE_MONGO_PROXY:
        return ""

    async with get_tracking_proxy_lock():
        if TRACKING_PROXY_CURRENT and TRACKING_PROXY_CURRENT_USES < TRACKING_PROXY_ROTATE_EVERY:
            TRACKING_PROXY_CURRENT_USES += 1
            return TRACKING_PROXY_CURRENT

        if TRACKING_PROXY_CURRENT and time.monotonic() >= TRACKING_PROXY_RETRY_AFTER:
            await flush_tracking_proxy_usage_locked()
            await select_random_tracking_proxy_locked()
        elif TRACKING_PROXY_CURRENT:
            await flush_tracking_proxy_usage_locked()
            TRACKING_PROXY_CURRENT_USES = 0
        elif time.monotonic() >= TRACKING_PROXY_RETRY_AFTER:
            await select_random_tracking_proxy_locked()

        if TRACKING_PROXY_CURRENT:
            TRACKING_PROXY_CURRENT_USES += 1
        return TRACKING_PROXY_CURRENT

async def invalidate_tracking_proxy(proxy: str) -> None:
    global TRACKING_PROXY_CURRENT, TRACKING_PROXY_CURRENT_ID, TRACKING_PROXY_CURRENT_USES
    global TRACKING_PROXY_RETRY_AFTER
    if not proxy:
        return
    async with get_tracking_proxy_lock():
        if proxy != TRACKING_PROXY_CURRENT:
            return
        await flush_tracking_proxy_usage_locked()
        logger.warning("Bỏ tracking proxy lỗi %s và chọn lại ở lượt kế tiếp", tracking_proxy_label(proxy))
        TRACKING_PROXY_CURRENT = ""
        TRACKING_PROXY_CURRENT_ID = None
        TRACKING_PROXY_CURRENT_USES = 0
        TRACKING_PROXY_RETRY_AFTER = 0.0

async def flush_shopee_check_proxy_usage_locked() -> None:
    if system_proxies_col is None or SHOPEE_CHECK_PROXY_CURRENT_ID is None or SHOPEE_CHECK_PROXY_CURRENT_USES <= 0:
        return
    try:
        await system_proxies_col.update_one(
            {"_id": SHOPEE_CHECK_PROXY_CURRENT_ID},
            {
                "$inc": {"shopeeCheckUseCount": SHOPEE_CHECK_PROXY_CURRENT_USES},
                "$set": {"shopeeCheckLastUsedAt": datetime.now(timezone.utc)},
            },
        )
    except Exception as e:
        logger.warning("Không cập nhật được lượt dùng proxy check số: %s", e)

async def select_random_shopee_check_proxy_locked() -> str:
    global SHOPEE_CHECK_PROXY_CURRENT, SHOPEE_CHECK_PROXY_CURRENT_ID, SHOPEE_CHECK_PROXY_CURRENT_USES
    global SHOPEE_CHECK_PROXY_RETRY_AFTER

    if system_proxies_col is None:
        SHOPEE_CHECK_PROXY_RETRY_AFTER = time.monotonic() + 30
        return ""
    try:
        docs = await system_proxies_col.aggregate([
            {
                "$match": {
                    "isActive": True,
                    "formattedProxy": {"$type": "string", "$regex": r"^https?://", "$options": "i"},
                }
            },
            {"$sample": {"size": 1}},
            {"$project": {"formattedProxy": 1}},
        ]).to_list(1)
        proxy = normalize_system_proxy_url(docs[0].get("formattedProxy")) if docs else ""
        if not proxy:
            SHOPEE_CHECK_PROXY_RETRY_AFTER = time.monotonic() + 30
            return ""
        SHOPEE_CHECK_PROXY_CURRENT = proxy
        SHOPEE_CHECK_PROXY_CURRENT_ID = docs[0].get("_id")
        SHOPEE_CHECK_PROXY_CURRENT_USES = 0
        SHOPEE_CHECK_PROXY_RETRY_AFTER = 0.0
        logger.info(
            "Đã chọn proxy check số ngẫu nhiên %s; xoay sau %s lượt",
            tracking_proxy_label(proxy),
            SHOPEE_CHECK_PROXY_ROTATE_EVERY,
        )
        return proxy
    except Exception as e:
        SHOPEE_CHECK_PROXY_RETRY_AFTER = time.monotonic() + 30
        logger.warning("Không lấy được proxy check số từ MongoDB: %s", e)
        return ""

async def get_shopee_check_proxy() -> str:
    global SHOPEE_CHECK_PROXY_CURRENT_USES
    if not SHOPEE_CHECK_USE_MONGO_PROXY:
        return ""
    async with get_shopee_check_proxy_lock():
        if SHOPEE_CHECK_PROXY_CURRENT and SHOPEE_CHECK_PROXY_CURRENT_USES < SHOPEE_CHECK_PROXY_ROTATE_EVERY:
            SHOPEE_CHECK_PROXY_CURRENT_USES += 1
            return SHOPEE_CHECK_PROXY_CURRENT
        if SHOPEE_CHECK_PROXY_CURRENT:
            await flush_shopee_check_proxy_usage_locked()
            await select_random_shopee_check_proxy_locked()
        elif time.monotonic() >= SHOPEE_CHECK_PROXY_RETRY_AFTER:
            await select_random_shopee_check_proxy_locked()
        if SHOPEE_CHECK_PROXY_CURRENT:
            SHOPEE_CHECK_PROXY_CURRENT_USES += 1
        return SHOPEE_CHECK_PROXY_CURRENT

async def invalidate_shopee_check_proxy(proxy: str, reason: str = "") -> None:
    global SHOPEE_CHECK_PROXY_CURRENT, SHOPEE_CHECK_PROXY_CURRENT_ID, SHOPEE_CHECK_PROXY_CURRENT_USES
    global SHOPEE_CHECK_PROXY_RETRY_AFTER
    if not proxy:
        return
    async with get_shopee_check_proxy_lock():
        if proxy != SHOPEE_CHECK_PROXY_CURRENT:
            return
        await flush_shopee_check_proxy_usage_locked()
        logger.warning(
            "Đổi proxy check số %s do %s",
            tracking_proxy_label(proxy),
            str(reason or "proxy_failed")[:120],
        )
        SHOPEE_CHECK_PROXY_CURRENT = ""
        SHOPEE_CHECK_PROXY_CURRENT_ID = None
        SHOPEE_CHECK_PROXY_CURRENT_USES = 0
        SHOPEE_CHECK_PROXY_RETRY_AFTER = 0.0

async def get_tracking_http_client(proxy: str) -> httpx.AsyncClient:
    cache_key = proxy or "__direct__"
    async with get_tracking_proxy_lock():
        cached = TRACKING_HTTP_CLIENTS.get(cache_key)
        if cached is not None:
            return cached
        client_http = httpx.AsyncClient(
            verify=False,
            follow_redirects=True,
            proxy=proxy or None,
            timeout=httpx.Timeout(TRACKING_REQUEST_TIMEOUT, connect=min(10.0, TRACKING_REQUEST_TIMEOUT)),
            limits=httpx.Limits(
                max_connections=max(10, AUTO_TRACKING_CONCURRENCY * 4),
                max_keepalive_connections=max(5, AUTO_TRACKING_CONCURRENCY * 2),
                keepalive_expiry=30.0,
            ),
            trust_env=False,
        )
        TRACKING_HTTP_CLIENTS[cache_key] = client_http
        return client_http

async def close_tracking_http_clients() -> None:
    global TRACKING_PROXY_CURRENT, TRACKING_PROXY_CURRENT_ID, TRACKING_PROXY_CURRENT_USES
    async with get_tracking_proxy_lock():
        await flush_tracking_proxy_usage_locked()
        TRACKING_PROXY_CURRENT = ""
        TRACKING_PROXY_CURRENT_ID = None
        TRACKING_PROXY_CURRENT_USES = 0
        clients = list(TRACKING_HTTP_CLIENTS.values())
        TRACKING_HTTP_CLIENTS.clear()
    if clients:
        await asyncio.gather(*(client_http.aclose() for client_http in clients), return_exceptions=True)

async def estimate_spx_logs_size_bytes(sample_size: int = 25) -> int:
    if logs_col is None:
        return 0
    try:
        stats = await db.command("collStats", logs_col.name)
        return int(max(
            stats.get("size") or 0,
            stats.get("storageSize") or 0,
            stats.get("totalSize") or 0,
        ))
    except Exception as e:
        logger.debug("Không lấy được collStats spx_logs, dùng estimate mẫu: %s", e)

    try:
        count = await logs_col.estimated_document_count()
        if not count:
            return 0
        docs = await logs_col.find({}).sort("_id", -1).limit(sample_size).to_list(sample_size)
        if not docs:
            return 0
        avg_size = sum(len(BSON.encode(doc)) for doc in docs) / len(docs)
        return int(avg_size * count)
    except Exception as e:
        logger.warning("Không estimate được dung lượng spx_logs: %s", e)
        return 0

async def cleanup_spx_logs_if_needed(force: bool = False) -> dict:
    global SPX_LOGS_CLEANUP_LAST_TS
    if logs_col is None or SPX_LOGS_MAX_BYTES <= 0:
        return {"checked": False, "deleted": False, "size_bytes": 0}

    now_ts = time.monotonic()
    if not force and now_ts - SPX_LOGS_CLEANUP_LAST_TS < SPX_LOGS_CLEANUP_MIN_INTERVAL:
        return {"checked": False, "deleted": False, "size_bytes": 0}

    lock = get_spx_logs_cleanup_lock()
    if lock.locked() and not force:
        return {"checked": False, "deleted": False, "size_bytes": 0}

    async with lock:
        now_ts = time.monotonic()
        if not force and now_ts - SPX_LOGS_CLEANUP_LAST_TS < SPX_LOGS_CLEANUP_MIN_INTERVAL:
            return {"checked": False, "deleted": False, "size_bytes": 0}
        SPX_LOGS_CLEANUP_LAST_TS = now_ts

        size_bytes = await estimate_spx_logs_size_bytes()
        if size_bytes < SPX_LOGS_MAX_BYTES:
            return {"checked": True, "deleted": False, "size_bytes": size_bytes}

        result = await logs_col.delete_many({})
        await logs_col.create_index("tracking_code")
        logger.warning(
            "Đã xoá spx_logs vì đạt %.2fMB >= %.2fMB, deleted=%s",
            size_bytes / 1024 / 1024,
            SPX_LOGS_MAX_BYTES / 1024 / 1024,
            getattr(result, "deleted_count", 0),
        )
        return {
            "checked": True,
            "deleted": True,
            "size_bytes": size_bytes,
            "deleted_count": getattr(result, "deleted_count", 0),
        }

async def cleanup_spx_logs_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await cleanup_spx_logs_if_needed(force=True)
    except Exception as e:
        logger.warning("Lỗi cleanup spx_logs: %s", e)

def migrate_order_to_multi_link(order: dict) -> dict:
    if 'items' not in order and order.get('type', ProductType.ORDER) in [ProductType.ORDER, ProductType.TRACKING_ONLY]:
        order['items'] = [{
            "link": order.get('product_link', ''),
            "spx_code": order.get('spx_code'),
            "shopee_order_id": order.get('shopee_order_id'),
            "carrier": order.get('carrier', Carrier.NONE),
            "tracking_history": order.get('tracking_history', []),
            "spx_stage": order.get('spx_stage', ''),
            "advance_payment": order.get('cod_amount', 0),
            "cod_amount": order.get('cod_amount', 0),
            "tien_cod_phai_tra": order.get('cod_amount', 0),
            "last_notified_time_raw": order.get('last_notified_time_raw', 0),
            "last_notified_desc": order.get('last_notified_desc', '')
        }]
    if 'items' in order:
        for it in order['items']:
            if 'advance_payment' not in it:
                it['advance_payment'] = it.get('cod_amount', 0)
            if 'cod_amount' not in it:
                it['cod_amount'] = it.get('advance_payment', 0)
            if 'tien_cod_phai_tra' not in it:
                it['tien_cod_phai_tra'] = it.get('cod_amount', it.get('advance_payment', 0))
            if 'shopee_order_id' not in it:
                it['shopee_order_id'] = None
        order['total_cod_amount'] = sum(item_cod_amount(it) for it in order['items'])
        order['cod_amount'] = order['total_cod_amount']
        order['tong_tien_cod_phai_tra'] = order['total_cod_amount']
    return order

def item_cod_amount(item: dict) -> int:
    try:
        return max(0, int(item.get("cod_amount", item.get("tien_cod_phai_tra", item.get("advance_payment", 0))) or 0))
    except (TypeError, ValueError):
        return 0

# ==========================================================
# [4] HỆ THỐNG BAN & BẢO VỆ TOÀN CẦU
# ==========================================================
async def global_ban_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user: return
    user_id = update.effective_user.id
    if user_id in ADMIN_IDS: return
    now_ts = time.time()
    cached = BAN_CHECK_CACHE.get(user_id)
    if cached and now_ts - cached[0] <= BAN_CHECK_CACHE_TTL:
        is_banned = cached[1]
    else:
        try:
            user_doc = await asyncio.wait_for(
                users_col.find_one({"user_id": user_id}, {"is_banned": 1}),
                timeout=max(0.2, float(BAN_CHECK_TIMEOUT)),
            )
        except asyncio.TimeoutError:
            logger.warning("Ban check Mongo timeout user_id=%s, cho qua để bot không chậm.", user_id)
            user_doc = None
        is_banned = bool(user_doc and user_doc.get("is_banned"))
        if len(BAN_CHECK_CACHE) > 3000:
            BAN_CHECK_CACHE.clear()
        BAN_CHECK_CACHE[user_id] = (now_ts, is_banned)
    if is_banned:
        if update.message and update.effective_chat.type == 'private':
            await context.bot.send_message(
                chat_id=update.effective_chat.id,
                text=f"{H_BAN} <b>TÀI KHOẢN CỦA BẠN ĐÃ BỊ CHẶN VĨNH VIỄN</b>\nBạn không thể sử dụng bất kỳ dịch vụ nào của Bot nữa.",
                parse_mode=ParseMode.HTML
            )
        raise ApplicationHandlerStop()

async def track_groups(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat and update.effective_chat.type in ['group', 'supergroup']:
        now_ts = time.time()
        chat_id = update.effective_chat.id
        title = update.effective_chat.title or ""
        cached = GROUP_TRACK_CACHE.get(chat_id)
        if cached and now_ts - cached[0] <= GROUP_TRACK_CACHE_TTL and cached[1] == title:
            return
        if len(GROUP_TRACK_CACHE) > 3000:
            GROUP_TRACK_CACHE.clear()
        GROUP_TRACK_CACHE[chat_id] = (now_ts, title)
        async def _save_group() -> None:
            try:
                await groups_col.update_one(
                    {"chat_id": chat_id},
                    {"$set": {"chat_name": title}},
                    upsert=True
                )
            except Exception as e:
                logger.warning("Không lưu group %s: %s", chat_id, e)
        context.application.create_task(_save_group())

async def save_user(user, referrer_id=None) -> None:
    user_doc = await users_col.find_one({"user_id": user.id})
    if not user_doc:
        set_data = {"user_id": user.id, "full_name": user.full_name, "username": user.username, "notify_tracking": True, "is_banned": False, "balance": 0}
        if referrer_id and str(referrer_id) != str(user.id):
            set_data["referrer_id"] = int(referrer_id)
        await users_col.insert_one(set_data)
    else:
        await users_col.update_one({"user_id": user.id}, {"$set": {"full_name": user.full_name, "username": user.username}})

def gen_order_id(prefix="DH") -> str:
    if prefix in ["DH", "NAP", "VD"]:
        return prefix + ''.join(random.choices(string.digits, k=5))
    else:
        return prefix + ''.join(random.choices(string.ascii_uppercase + string.digits, k=4))

async def cleanup_messages(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    if 'cleanup_msgs' in context.user_data:
        for mid in context.user_data['cleanup_msgs']:
            try: await context.bot.delete_message(chat_id=chat_id, message_id=mid)
            except: pass
        context.user_data['cleanup_msgs'] = []

def is_main_admin(user_id: int) -> bool:
    return int(user_id or 0) == MAIN_ADMIN_ID

async def cancel_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.callback_query:
        query = update.callback_query
        if query.data.startswith("cancel_order_"):
            parts = query.data.split('_')
            if len(parts) >= 3 and parts[2] != str(update.effective_user.id):
                await query.answer("⚠️ Bạn không có quyền thao tác trên nút này!", show_alert=True)
                return ConversationHandler.END
        if query.data in ["cancel_updaddr", "cancel_import_acc"]: pass

    order_id = context.user_data.get('order_id')
    if order_id:
        if context.job_queue:
            for j_name in [f"remind_3m_{order_id}", f"remind_8m_{order_id}", f"cancel_{order_id}"]:
                for job in context.job_queue.get_jobs_by_name(j_name): job.schedule_removal()
        order = await orders_col.find_one({"order_id": order_id})
        if order and order.get('status') == OrderStatus.WAIT_BILL:
            await orders_col.delete_one({"order_id": order_id})

    await cleanup_messages(context, update.effective_chat.id)
    context.user_data.clear()

    if update.callback_query:
        await update.callback_query.answer("🚫 Đã hủy thao tác!", show_alert=True)
        try:
            if update.callback_query.message.photo:
                await update.callback_query.edit_message_caption(f"{H_BAN} <b>Đã hủy thao tác.</b>", parse_mode=ParseMode.HTML)
            else:
                await update.callback_query.edit_message_text(f"{H_BAN} <b>Đã hủy thao tác.</b>", parse_mode=ParseMode.HTML)
        except Exception: pass
    else:
        await update.message.reply_text(f"{H_BAN} Đã hủy thao tác hiện tại.", parse_mode=ParseMode.HTML)
    return ConversationHandler.END

async def cancel_and_warn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    res = await cancel_action(update, context)
    text = (update.message.text or "").strip() if update.message else ""
    if res == ConversationHandler.END and re.match(r"^(?:/addmail|/changemail|📧\s*(?:Add Mail|Change Mail))", text, flags=re.I):
        return await change_mail_start(update, context)
    if res == ConversationHandler.END:
        await update.message.reply_text(f"{H_WARN} <b>Thao tác cũ đang làm dở đã được tự động hủy.</b>\n{H_ARROW} Vui lòng bấm lại nút Menu vừa rồi để thực hiện lệnh mới.", parse_mode=ParseMode.HTML)
    return ConversationHandler.END

async def send_user_notification(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str, reply_markup=None) -> bool:
    try:
        await send_telegram_html_message(
            context.bot,
            chat_id=chat_id,
            text=text,
            disable_web_page_preview=True,
            reply_markup=reply_markup,
        )
        return True
    except Exception as exc:
        logger.warning("Không gửi được thông báo cho chat_id=%s: %s", chat_id, exc)
        return False

async def send_photo_notification(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    photo: Any,
    caption: str,
    reply_markup=None,
) -> bool:
    try:
        await send_telegram_html_photo(
            context.bot,
            chat_id=chat_id,
            photo=photo,
            caption=caption,
            reply_markup=reply_markup,
        )
        return True
    except Exception as exc:
        logger.warning("Không gửi được ảnh thông báo cho chat_id=%s: %s", chat_id, exc)
        return False

def decode_text_file_bytes(file_bytes: bytes) -> str:
    raw = bytes(file_bytes or b"")
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        encodings = ("utf-16", "utf-8-sig", "utf-8", "cp1258", "cp1252", "latin-1")
    else:
        encodings = ("utf-8-sig", "utf-8", "utf-16", "cp1258", "cp1252", "latin-1")

    for encoding in encodings:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")

    return text.replace("\ufeff", "").replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")

async def read_text_or_txt_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> str:
    if update.message.document:
        document = update.message.document
        if document.file_size and document.file_size > BOT_TEXT_FILE_MAX_BYTES:
            raise ValueError(f"File quá lớn, tối đa {BOT_TEXT_FILE_MAX_BYTES // (1024 * 1024)}MB.")
        file_name = str(document.file_name or "").lower()
        mime_type = str(document.mime_type or "").lower()
        if file_name and not file_name.endswith(".txt") and "text" not in mime_type:
            raise ValueError("Chỉ nhận file văn bản .txt.")

        file_info = await context.bot.get_file(document.file_id)
        file_bytes = await file_info.download_as_bytearray()
        if len(file_bytes) > BOT_TEXT_FILE_MAX_BYTES:
            raise ValueError(f"File quá lớn, tối đa {BOT_TEXT_FILE_MAX_BYTES // (1024 * 1024)}MB.")
        return decode_text_file_bytes(file_bytes)

    return update.message.text or ""

def split_account_email_data(raw_line: str) -> Tuple[str, str, str]:
    clean_line = re.sub(r'^\s*\d+[\).\-\s]+', '', str(raw_line or '')).strip()
    clean_line = re.sub(
        r'^\s*\d{1,2}:\d{2}:\d{2}\s+\d{1,2}/\d{1,2}/\d{4}(?:\s*\|\s*)?(?:ok)?\s*',
        '',
        clean_line,
        flags=re.IGNORECASE
    ).strip()
    match = re.search(r'\|([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})', clean_line)
    if match:
        split_index = match.start()
        return clean_line[:split_index].strip(), clean_line[split_index + 1:].strip(), clean_line
    return clean_line, "", clean_line

def normalize_tracking_status_text(value: str) -> str:
    text = html.unescape(str(value or ""))
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text

def is_tracking_cancelled_text(value: str) -> bool:
    text = normalize_tracking_status_text(value)
    return any(keyword in text for keyword in (
        "đã hủy", "đã huỷ", "bị hủy", "bị huỷ", "hủy đơn", "huỷ đơn",
        "hủy vận đơn", "huỷ vận đơn", "hủy giao", "huỷ giao",
        "cancel", "cancelled", "canceled", "voided"
    ))

def is_tracking_returned_text(value: str) -> bool:
    text = normalize_tracking_status_text(value)
    return any(keyword in text for keyword in (
        "hoàn hàng", "hoàn về", "hoàn trả", "trả hàng", "chuyển hoàn",
        "đang hoàn", "return", "returned", "returning", "rts",
        "return to sender"
    ))

def derive_tracking_stage(description: str, history_len: int = 0) -> str:
    desc_lower = normalize_tracking_status_text(description)
    if is_tracking_cancelled_text(desc_lower):
        return "Đã hủy vận đơn"
    if is_tracking_returned_text(desc_lower):
        return "Đã hoàn hàng"
    if "thành công" in desc_lower and ("giao" in desc_lower or "phát" in desc_lower):
        return "Đã giao hàng"
    if "đã đến" in desc_lower and ("trạm giao hàng" in desc_lower or "kho giao hàng" in desc_lower or "hub" in desc_lower):
        return "Đang giao hàng"
    if any(kw in desc_lower for kw in ["đang giao", "sẽ sớm được giao", "tài xế giao", "bưu tá", "đang trên đường giao", "giao đến người nhận", "đang đi giao"]):
        return "Đang giao hàng"
    if "lấy hàng" in desc_lower and "thành công" in desc_lower:
        return "Đang vận chuyển"
    if any(kw in desc_lower for kw in ["kho", "hub", "soc", "vận chuyển", "xuất kho", "nhập kho", "lấy hàng", "trung chuyển", "phân loại", "đến bưu cục", "cập nhật", "lộ trình", "rời kho", "lên xe"]):
        return "Đang vận chuyển"
    if "chuẩn bị" in desc_lower:
        return "Người gửi đang chuẩn bị hàng"
    if "đã được tạo" in desc_lower or "tạo đơn" in desc_lower:
        return "Đơn hàng đã được tạo"
    return "Đang vận chuyển" if history_len > 1 else "Chờ lấy hàng"

def is_tracking_terminal_stage(stage: str) -> bool:
    stage_lower = normalize_tracking_status_text(stage)
    return any(keyword in stage_lower for keyword in ("đã giao", "đã hoàn", "đã hủy", "đã huỷ"))

def tracking_stage_icon(stage: str) -> str:
    stage_lower = normalize_tracking_status_text(stage)
    if "hủy" in stage_lower or "huỷ" in stage_lower:
        return H_CROSS
    if "hoàn" in stage_lower:
        return H_BACK
    if "đã giao" in stage_lower:
        return H_TICK
    if "đang giao" in stage_lower or "vận chuyển" in stage_lower:
        return H_TRAIN
    return H_BOX

def draw_progress_bar(stage: str) -> str:
    stage = normalize_tracking_status_text(stage)
    if "hủy" in stage or "huỷ" in stage:
        return f"🔴────🔴────🔴────{H_CROSS}"
    if "hoàn" in stage:
        return f"🔴────🔴────{H_BACK}────{H_CROSS}"
    if "đã giao" in stage: return f"🔴────🔴────🔴────{H_TICK}"
    if "đang giao" in stage: return f"🔴────🔴────{H_TRAIN}────⚪️"
    if "vận chuyển" in stage: return f"🔴────{H_TRAIN}────⚪️────⚪️"
    if "chờ" in stage or "chuẩn bị" in stage or "tạo" in stage: return f"{H_BOX}────⚪️────⚪️────⚪️"
    return f"🔴────{H_TRAIN}────⚪️────⚪️"

# ==========================================================
# [5] BỘ TRACKING BƯU CỤC (API CHÍNH THỨC + MONGO PROXY ROTATION)
# ==========================================================
def extract_tracking_code(raw_text: str) -> str:
    if not raw_text: return ""
    raw_text_str = str(raw_text).upper()
    match = re.search(r'(SPX[A-Z0-9]{6,35}|VN[A-Z0-9]{6,35}|GY[A-Z0-9]{6,25})', raw_text_str)
    if match: return match.group(1)
    return ""

def extract_tracking_codes(raw_text: str, limit: Optional[int] = None) -> List[str]:
    if not raw_text:
        return []
    max_items = limit or DIRECT_TRACKING_BATCH_MAX
    codes: List[str] = []
    seen = set()
    for match in re.finditer(r'(SPX[A-Z0-9]{6,35}|VN[A-Z0-9]{6,35}|GY[A-Z0-9]{6,25})', str(raw_text).upper()):
        code = match.group(1)
        if code in seen or detect_carrier(code) == Carrier.NONE:
            continue
        seen.add(code)
        codes.append(code)
        if len(codes) >= max_items:
            break
    return codes

def extract_shopee_order_id(raw_text: str) -> str:
    value = str(raw_text or "").strip()
    query_match = re.search(r"(?:[?&]|\b)order_id=(\d{6,25})", value, flags=re.I)
    if query_match:
        return query_match.group(1)
    return value if re.fullmatch(r"\d{6,25}", value) else ""

def detect_carrier(tracking_code: str) -> str:
    if not tracking_code or tracking_code.lower() in ["none", "chưa có", "bỏ qua", "không có"]: return Carrier.NONE
    code = str(tracking_code).upper()
    if code.startswith("SPX") or code.startswith("VN"): return Carrier.SPX
    if code.startswith("GY"): return Carrier.GHN
    return Carrier.NONE

def parse_tracking_timestamp(value: Any) -> int:
    if value in (None, "", False):
        return 0
    try:
        numeric = float(value)
        if numeric > 10_000_000_000:
            numeric /= 1000
        return max(0, int(numeric))
    except (TypeError, ValueError):
        pass

    text = str(value).strip()
    if not text:
        return 0
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=VN_TZ)
        return int(parsed.timestamp())
    except ValueError:
        return 0

def tracking_location_name(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("location_name", "name", "address", "full_address"):
            text = str(value.get(key) or "").strip()
            if text:
                return text
    return ""

def find_payload_value(payload: Any, keys: Tuple[str, ...]) -> str:
    wanted = {key.lower() for key in keys}
    queue: List[Any] = [payload]
    seen: set = set()
    while queue:
        current = queue.pop(0)
        if not isinstance(current, (dict, list)):
            continue
        current_id = id(current)
        if current_id in seen:
            continue
        seen.add(current_id)
        if isinstance(current, dict):
            for key, value in current.items():
                if str(key).lower() in wanted and isinstance(value, (str, int)):
                    text = str(value).strip()
                    if text:
                        return text
                if isinstance(value, (dict, list)):
                    queue.append(value)
        else:
            queue.extend(current[:200])
    return ""

def parse_shopee_tracking_history(payload: Any) -> List[dict]:
    description_keys = (
        "description", "buyer_description", "seller_description", "tracking_name",
        "status_text", "status_description", "logistics_status", "message", "status",
    )
    timestamp_keys = (
        "ctime", "update_time", "actual_time", "timestamp", "time",
        "create_time", "event_time", "status_time",
    )
    events: List[dict] = []
    queue: List[Any] = [payload]
    seen: set = set()

    while queue:
        current = queue.pop(0)
        if not isinstance(current, (dict, list)):
            continue
        current_id = id(current)
        if current_id in seen:
            continue
        seen.add(current_id)

        if isinstance(current, list):
            queue.extend(current[:500])
            continue

        description = ""
        for key in description_keys:
            value = current.get(key)
            if isinstance(value, str) and value.strip():
                description = value.strip()
                break

        time_raw = 0
        for key in timestamp_keys:
            if key in current:
                time_raw = parse_tracking_timestamp(current.get(key))
                if time_raw:
                    break

        if description and (time_raw or any(key in current for key in ("description", "tracking_name", "buyer_description"))):
            current_location = tracking_location_name(
                current.get("current_location") or current.get("location") or current.get("current_station")
            )
            next_location = tracking_location_name(current.get("next_location") or current.get("next_station"))
            if current_location and current_location.lower() not in description.lower():
                description += f" - Hiện tại: {current_location}"
            if next_location and next_location.lower() not in description.lower():
                description += f" - Tiếp theo: {next_location}"

            dt = datetime.fromtimestamp(time_raw, tz=timezone.utc).astimezone(VN_TZ) if time_raw else None
            events.append({
                "time_raw": time_raw,
                "time": dt.strftime('%d-%m-%Y %H:%M:%S') if dt else "",
                "description": clean_and_translate_status(description, Carrier.SHOPEE),
            })

        for value in current.values():
            if isinstance(value, (dict, list)):
                queue.append(value)

    unique_events: Dict[Tuple[int, str], dict] = {}
    for event in events:
        key = (int(event.get("time_raw", 0)), str(event.get("description") or ""))
        unique_events[key] = event
    return sorted(unique_events.values(), key=lambda event: int(event.get("time_raw", 0)), reverse=True)

async def fetch_shopee_tracking_data(shopee_order_id: str, user_id: Optional[int] = None) -> dict:
    clean_order_id = extract_shopee_order_id(shopee_order_id)
    if not clean_order_id:
        return {"ok": False}

    cookie_candidates: List[str] = []
    try:
        global_cookie = await get_global_shopee_scan_cookie()
        if global_cookie:
            cookie_candidates.append(global_cookie)
    except Exception as e:
        logger.debug("Không lấy được cookie Shopee dùng chung để tracking: %s", e)
    if user_id:
        try:
            user_cookie = await get_saved_shopee_cookie(int(user_id))
            if user_cookie and user_cookie not in cookie_candidates:
                cookie_candidates.append(user_cookie)
        except Exception as e:
            logger.debug("Không lấy được cookie Shopee user để tracking: %s", e)
    if not cookie_candidates:
        return {"ok": False, "reason": "NO_SHOPEE_COOKIE"}

    last_reason = "NO_TRACKING_DATA"
    referer = "https://shopee.vn/user/purchase/"
    try:
        timeout = httpx.Timeout(20.0, connect=8.0, read=20.0)
        async with httpx.AsyncClient(verify=False, follow_redirects=True, timeout=timeout) as client:
            for cookie in cookie_candidates:
                try:
                    response = await client.get(
                        SHOPEE_TRACKING_INFO_URL,
                        params={"order_id": clean_order_id},
                        headers=build_shopee_headers(cookie, referer=referer, api_source="pc"),
                    )
                    try:
                        payload = response.json()
                    except Exception:
                        payload = {}

                    if response.status_code != 200 or shopee_error_code_from_payload(payload) not in (None, 0, "0", False):
                        last_reason = f"HTTP_{response.status_code}"
                        continue

                    history = parse_shopee_tracking_history(payload)
                    if not history:
                        last_reason = "NO_TRACKING_DATA"
                        continue

                    tracking_code = find_payload_value(
                        payload,
                        ("tracking_number", "tracking_no", "waybill_number", "waybill_no", "awb_number", "awb_no"),
                    )
                    if not extract_tracking_code(tracking_code):
                        tracking_code = find_payload_value(payload, ("tracking_id",))
                    tracking_code = extract_tracking_code(tracking_code)
                    carrier = detect_carrier(tracking_code)
                    if carrier == Carrier.NONE:
                        carrier = Carrier.SHOPEE

                    return {
                        "ok": True,
                        "tracking_code": tracking_code,
                        "shopee_order_id": clean_order_id,
                        "carrier": carrier,
                        "history": history,
                        "source": "shopee",
                    }
                except Exception as e:
                    last_reason = "REQUEST_ERROR"
                    logger.debug("Lỗi lấy tracking Shopee order_id=%s: %s", clean_order_id, e)
    except Exception as e:
        logger.warning("Không khởi tạo được client tracking Shopee: %s", e)
        last_reason = "REQUEST_ERROR"
    return {"ok": False, "reason": last_reason, "shopee_order_id": clean_order_id}

def clean_and_translate_status(desc: str, carrier: str) -> str:
    if not desc: return desc
    english_phrases = {
        "actual order is binded with an advance booking": "Đơn hàng đã được tạo và đang chờ lấy hàng",
        "order has been created": "Đơn hàng đã được tạo",
        "picked up successfully": "Lấy hàng thành công",
        "delivered successfully": "Giao hàng thành công",
        "out for delivery": "Đơn hàng đang được giao đến bạn"
    }
    desc_lower = desc.lower()
    for eng, vn in english_phrases.items():
        if eng in desc_lower: return vn

    desc = desc.replace("Đơn vị vận chuyển lấy hàng thành công", "Đã lấy hàng thành công")

    regions = {
        "HCM": "TP. Hồ Chí Minh", "HNI": "Hà Nội", "HN": "Hà Nội", "BDG": "Bình Dương", "BD": "Bình Dương",
        "DNA": "Đồng Nai", "DNG": "Đà Nẵng", "HPG": "Hải Phòng", "CTO": "Cần Thơ",
        "BNH": "Bắc Ninh", "BN": "Bắc Ninh", "HDU": "Hải Dương", "HPH": "Hải Phòng", "HYN": "Hưng Yên",
        "NDH": "Nam Định", "NBN": "Ninh Bình", "TBN": "Thái Bình", "VPH": "Vĩnh Phúc",
        "BGG": "Bắc Giang", "PTO": "Phú Thọ", "QNH": "Quảng Ninh", "THA": "Thanh Hóa",
        "NAG": "Nghệ An", "HTH": "Hà Tĩnh", "QBH": "Quảng Bình", "QTI": "Quảng Trị",
        "HUE": "Thừa Thiên Huế", "QNM": "Quảng Nam", "QNI": "Quảng Ngãi", "BDI": "Bình Định",
        "PYN": "Phú Yên", "KHA": "Khánh Hòa", "NTH": "Ninh Thuận", "BTH": "Bình Thuận",
        "KTM": "Kon Tum", "GLI": "Gia Lai", "DLK": "Đắk Lắk", "DNO": "Đắk Nông",
        "LDG": "Lâm Đồng", "BPH": "Bình Phước", "TNH": "Tây Ninh", "BTE": "Bến Tre",
        "VLG": "Vĩnh Long", "TGG": "Tiền Giang", "LAN": "Long An", "DTP": "Đồng Tháp",
        "CMA": "Cà Mau", "KGG": "Kiên Giang", "STN": "Sóc Trăng", "BLU": "Bạc Liêu",
        "TVH": "Trà Vinh", "HGI": "Hậu Giang", "VUT": "Bà Rịa - Vũng Tàu"
    }

    if carrier == Carrier.SPX:
        def replace_mega_soc(m):
            reg = m.group(1).upper()
            reg_name = regions.get(reg, reg)
            return f"Đơn hàng đã đến trung tâm phân loại Mega SOC {reg_name}"
        desc = re.sub(
            r'(?:Đơn hàng đã đến\s+)?(?:kho\s+)?([A-Z]{2,3})\s+[A-Z]\s+Mega\s+SOC',
            replace_mega_soc,
            desc,
            flags=re.IGNORECASE,
        )

        def replace_slash_hub(m):
            reg = m.group(1).upper()
            district = m.group(2).strip()
            ward = m.group(3).strip()
            ward = re.sub(r'\s*(Hub|SOC|LM|Sort|Station)\s*', '', ward, flags=re.IGNORECASE).strip()
            district = re.sub(r'\s*(Hub|SOC|LM|Sort|Station)\s*', '', district, flags=re.IGNORECASE).strip()
            reg_name = regions.get(reg, reg)
            return f"Đơn hàng đã đến bưu cục {ward}, {district}, {reg_name}"
        desc = re.sub(r'(?:Đơn hàng đã đến )?kho\s+\d{1,3}-([A-Z]{3})\s+([^/]+)/([a-zA-Z0-9\s]+(?:Hub|SOC|LM|Sort|Station)?)', replace_slash_hub, desc, flags=re.IGNORECASE)

        def replace_noslash_hub(m):
            reg = m.group(1).upper()
            name = m.group(2).strip()
            clean_name = re.sub(r'\s*(Hub|SOC|LM|Sort|Station)\s*', '', name, flags=re.IGNORECASE).strip()
            reg_name = regions.get(reg, reg)
            if "soc" in name.lower() or "sort" in name.lower(): return f"Đơn hàng đã đến trung tâm phân loại {clean_name}, {reg_name}"
            return f"Đơn hàng đã đến bưu cục {clean_name}, {reg_name}"
        desc = re.sub(r'(?:Đơn hàng đã đến )?kho\s+\d{1,3}-([A-Z]{3})\s+([a-zA-Z0-9\s-]+(?:Hub|SOC|LM|Sort|Station)?)', replace_noslash_hub, desc, flags=re.IGNORECASE)

    if desc: desc = desc[0].upper() + desc[1:]
    return desc

class TrackingUpstreamError(RuntimeError):
    pass

def parse_spx_tracking_history(payload: Any) -> List[dict]:
    if not isinstance(payload, dict):
        return []
    records = ((payload.get("data") or {}).get("sls_tracking_info") or {}).get("records") or []
    history: List[dict] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        try:
            if int(rec.get("display_flag_v2", 1)) == 0:
                continue
        except (TypeError, ValueError):
            pass

        ts = parse_tracking_timestamp(rec.get("actual_time") or rec.get("ctime") or rec.get("timestamp"))
        if not ts:
            continue
        desc = (
            rec.get("description")
            or rec.get("buyer_description")
            or rec.get("seller_description")
            or rec.get("tracking_name")
            or ""
        )
        desc = clean_and_translate_status(str(desc).strip(), Carrier.SPX)
        if not desc:
            continue

        current_loc = tracking_location_name(rec.get("current_location"))
        next_loc = tracking_location_name(rec.get("next_location"))
        if current_loc and current_loc.lower() not in desc.lower():
            desc += f"\n   {H_PIN} Hiện tại: <i>{html.escape(current_loc)}</i>"
        if next_loc and next_loc.lower() not in desc.lower():
            desc += f"\n   {H_ARROW} Tiếp theo: <i>{html.escape(next_loc)}</i>"

        dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(VN_TZ)
        history.append({
            "time_raw": ts,
            "time": dt.strftime('%d-%m-%Y %H:%M:%S'),
            "description": desc.strip(),
        })
    return history

def parse_ghn_tracking_history(payload: Any) -> List[dict]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data") or {}
    logs = data.get("tracking_logs", []) or data.get("logs", [])
    history: List[dict] = []
    for log in logs:
        if not isinstance(log, dict):
            continue
        action_at = log.get("action_at") or log.get("action_time") or log.get("time")
        desc = log.get("status_name") or log.get("action_name") or log.get("description")
        if not desc or not action_at:
            continue
        ts = parse_tracking_timestamp(action_at)
        if not ts:
            continue
        dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(VN_TZ)
        history.append({
            "time_raw": ts,
            "time": dt.strftime('%d-%m-%Y %H:%M:%S'),
            "description": clean_and_translate_status(str(desc), Carrier.GHN),
        })
    return history

async def fetch_tracking_history_once(clean_code: str, carrier: str, proxy: str) -> Tuple[List[dict], str]:
    client_http = await get_tracking_http_client(proxy)
    if carrier == Carrier.SPX:
        response = await client_http.get(
            SPX_TRACKING_API_URL,
            params={"spx_tn": clean_code, "language_code": "vi"},
            headers={
                "accept": "application/json",
                "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "origin": "https://spx.vn",
                "referer": "https://spx.vn/vi",
            },
        )
        if response.status_code != 200:
            raise TrackingUpstreamError(f"SPX_HTTP_{response.status_code}")
        try:
            payload = response.json()
        except Exception as e:
            raise TrackingUpstreamError("SPX_INVALID_JSON") from e
        if str(payload.get("retcode", "")) != "0":
            return [], "NOT_FOUND"
        history = parse_spx_tracking_history(payload)
        return history, "OK" if history else "NO_TRACKING_DATA"

    if carrier == Carrier.GHN:
        response = await client_http.post(
            f"https://fe-online-gateway.ghn.vn/order-tracking/public-api/client/tracking-logs?_t={int(time.time() * 1000)}",
            json={"order_code": clean_code},
            headers={
                "accept": "application/json",
                "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "origin": "https://donhang.ghn.vn",
                "referer": "https://donhang.ghn.vn/",
                "content-type": "application/json",
            },
        )
        if response.status_code != 200:
            raise TrackingUpstreamError(f"GHN_HTTP_{response.status_code}")
        try:
            payload = response.json()
        except Exception as e:
            raise TrackingUpstreamError("GHN_INVALID_JSON") from e
        if str(payload.get("code", "")) != "200" and str(payload.get("status", "")) != "200":
            return [], "NOT_FOUND"
        history = parse_ghn_tracking_history(payload)
        return history, "OK" if history else "NO_TRACKING_DATA"

    return [], "UNSUPPORTED_CARRIER"

async def get_cached_tracking_data(clean_code: str, carrier: str) -> dict:
    if logs_col is None:
        return {}
    try:
        cached = await logs_col.find_one(
            {"tracking_code": clean_code, "carrier": carrier, "parsed_history.0": {"$exists": True}},
            sort=[("scanned_at", -1)],
        )
        history = (cached or {}).get("parsed_history") or []
        if history:
            return {
                "ok": True,
                "tracking_code": clean_code,
                "history": history,
                "source": "cache",
                "stale": True,
            }
    except Exception as e:
        logger.debug("Không đọc được tracking cache cho %s: %s", clean_code, e)
    return {}

async def fetch_tracking_data_pro(tracking_code: str, carrier: str) -> dict:
    clean_code = extract_tracking_code(tracking_code)
    if not clean_code or carrier == Carrier.NONE:
        return {"ok": False, "reason": "INVALID_TRACKING_CODE"}

    last_reason = "UPSTREAM_ERROR"
    for attempt in range(2):
        proxy = await get_tracking_proxy()
        try:
            history_list, reason = await fetch_tracking_history_once(clean_code, carrier, proxy)
            last_reason = reason
            if history_list:
                unique_events = {
                    (int(event.get("time_raw", 0)), str(event.get("description") or "")): event
                    for event in history_list
                }
                sorted_events = sorted(
                    unique_events.values(),
                    key=lambda event: int(event.get("time_raw", 0)),
                    reverse=True,
                )
                try:
                    if logs_col is not None:
                        await logs_col.insert_one({
                            "tracking_code": clean_code,
                            "carrier": carrier,
                            "scanned_at": datetime.now(VN_TZ),
                            "parsed_history": sorted_events,
                        })
                        asyncio.create_task(cleanup_spx_logs_if_needed())
                except Exception as e:
                    logger.debug("Không ghi/cleanup được spx_logs: %s", e)
                return {
                    "ok": True,
                    "tracking_code": clean_code,
                    "history": sorted_events,
                    "source": "spx.vn" if carrier == Carrier.SPX else "ghn.vn",
                }
            if reason in {"NOT_FOUND", "NO_TRACKING_DATA", "UNSUPPORTED_CARRIER"}:
                break
        except (httpx.HTTPError, TrackingUpstreamError) as e:
            last_reason = "UPSTREAM_ERROR"
            logger.warning(
                "Lỗi tracking %s qua proxy %s (lần %s/2): %s",
                clean_code,
                tracking_proxy_label(proxy) if proxy else "direct",
                attempt + 1,
                e,
            )
            await invalidate_tracking_proxy(proxy)
        except Exception as e:
            last_reason = "UPSTREAM_ERROR"
            logger.exception("Lỗi tracking không mong đợi cho %s: %s", clean_code, e)
            await invalidate_tracking_proxy(proxy)

    if last_reason == "UPSTREAM_ERROR":
        cached = await get_cached_tracking_data(clean_code, carrier)
        if cached:
            return cached
    return {"ok": False, "tracking_code": clean_code, "reason": last_reason}

def format_tracking_lookup_failure(code: str, data: Optional[dict] = None) -> str:
    safe_code = html.escape(str(code or ""))
    reason = str((data or {}).get("reason") or "")
    if reason == "UPSTREAM_ERROR":
        return (
            f"{H_WARN} <b>Trạm tra cứu đang tạm thời lỗi hoặc proxy chưa phản hồi.</b>\n"
            f"Chưa thể cập nhật lộ trình cho mã <code>{safe_code}</code>. Vui lòng thử lại sau."
        )
    return (
        f"{H_CROSS} Không tìm thấy thông tin lộ trình cho mã <code>{safe_code}</code>.\n"
        f"<i>(Mã chưa được cập nhật trên hệ thống hoặc bạn nhập sai mã)</i>"
    )


# ==========================================================
# [DIRECT TRACKING] FORMAT GIAO DIỆN & LOGIC
# ==========================================================
def direct_tracking_callback_data(action: str, target: str = "", owner_id: Optional[int] = None) -> str:
    parts = ["dt", action]
    if target:
        parts.append(str(target))
    if owner_id is not None:
        parts.append(str(owner_id))
    return "_".join(parts)

def direct_tracking_owner_from_message(query: Any) -> Optional[int]:
    reply = getattr(getattr(query, "message", None), "reply_to_message", None)
    reply_user = getattr(reply, "from_user", None)
    if reply_user and not getattr(reply_user, "is_bot", False):
        return int(reply_user.id)
    chat = getattr(query, "message", None)
    chat_type = getattr(getattr(chat, "chat", None), "type", "")
    if chat_type == "private":
        return int(query.from_user.id)
    return None

async def ensure_direct_tracking_owner(query: Any, owner_id: Optional[int]) -> bool:
    expected_owner = owner_id if owner_id is not None else direct_tracking_owner_from_message(query)
    if expected_owner is not None and int(query.from_user.id) == int(expected_owner):
        return True
    await query.answer("Bạn không có quyền thao tác các nút của mã vận đơn này.", show_alert=True)
    return False

def cleanup_direct_tracking_batch_sessions() -> None:
    now_ts = time.time()
    expired = [
        token
        for token, session in DIRECT_TRACKING_BATCH_SESSIONS.items()
        if now_ts - float(session.get("created_at") or 0) > DIRECT_TRACKING_BATCH_TTL
    ]
    for token in expired:
        DIRECT_TRACKING_BATCH_SESSIONS.pop(token, None)
    if len(DIRECT_TRACKING_BATCH_SESSIONS) > 1000:
        oldest = sorted(
            DIRECT_TRACKING_BATCH_SESSIONS,
            key=lambda key: float(DIRECT_TRACKING_BATCH_SESSIONS[key].get("created_at") or 0),
        )
        for token in oldest[:len(oldest) - 800]:
            DIRECT_TRACKING_BATCH_SESSIONS.pop(token, None)

def create_direct_tracking_batch_session(owner_id: int, codes: List[str], results: List[dict], ignored_count: int = 0) -> str:
    cleanup_direct_tracking_batch_sessions()
    token = secrets.token_hex(4)
    DIRECT_TRACKING_BATCH_SESSIONS[token] = {
        "owner_id": int(owner_id),
        "codes": list(codes),
        "results": list(results),
        "ignored_count": max(0, int(ignored_count)),
        "created_at": time.time(),
    }
    return token

def format_direct_tracking(history: list, code: str, carrier: str, is_expanded: bool, owner_id: Optional[int] = None) -> Tuple[str, InlineKeyboardMarkup]:
    latest = history[0]
    latest_stage = derive_tracking_stage(latest.get("description", ""), len(history))
    latest_icon = tracking_stage_icon(latest_stage)
    safe_code = html.escape(str(code or ""))
    safe_carrier = html.escape(str(carrier or ""))
    safe_latest_stage = html.escape(str(latest_stage or ""))

    text = f"{latest_icon} <b>THÔNG TIN VẬN ĐƠN {safe_carrier}</b>\n"
    text += f"{H_TAG} Mã VĐ: <code>{safe_code}</code>\n"
    text += f"━━━━━━━━━━━━━━━━━\n"
    text += f"{latest_icon} <b>TRẠNG THÁI:</b> <i>{safe_latest_stage}</i>\n"
    text += f"{H_CHART} {draw_progress_bar(latest_stage)}\n"
    text += f"━━━━━━━━━━━━━━━━━\n"

    if is_expanded:
        text += f"{H_NOTE} <b>LỊCH SỬ GIAO HÀNG:</b>\n"
        for ev in reversed(history):
            text += f"{H_TIME} <code>{html.escape(str(ev.get('time', '')))}</code>\n"
            text += f"{H_PIN} {format_tracking_description_html(ev.get('description', ''))}\n"
            text += f"------------------------\n"
    else:
        text += f"{H_PIN} <b>TRẠNG THÁI MỚI NHẤT:</b>\n"
        text += f"{H_TIME} <code>{html.escape(str(latest.get('time', '')))}</code>\n"
        text += f"{latest_icon} {format_tracking_description_html(latest.get('description', ''))}\n"

    text += f"━━━━━━━━━━━━━━━━━\n"

    kb = []
    if is_expanded:
        kb.append([
            InlineKeyboardButton("Thu gọn", callback_data=direct_tracking_callback_data("col", code, owner_id)),
            InlineKeyboardButton("Làm mới", callback_data=direct_tracking_callback_data("ref", code, owner_id))
        ])
    else:
        kb.append([
            InlineKeyboardButton("Xem lịch sử chi tiết", callback_data=direct_tracking_callback_data("exp", code, owner_id)),
            InlineKeyboardButton("Làm mới", callback_data=direct_tracking_callback_data("ref", code, owner_id))
        ])

    kb.append([
        InlineKeyboardButton(f"Thống kê", callback_data=direct_tracking_callback_data("stats", owner_id=owner_id)),
        InlineKeyboardButton(f"Theo dõi liên tục", callback_data=direct_tracking_callback_data("track", code, owner_id))
    ])

    return sanitize_telegram_html(text), InlineKeyboardMarkup(kb)

def format_direct_tracking_batch(session_token: str) -> Tuple[str, InlineKeyboardMarkup]:
    session = DIRECT_TRACKING_BATCH_SESSIONS.get(session_token) or {}
    codes = session.get("codes") or []
    results = session.get("results") or []
    owner_id = int(session.get("owner_id") or 0)
    lines = [
        f"{H_CHART} <b>TRẠNG THÁI MỚI NHẤT CỦA {len(codes)} MÃ VẬN ĐƠN</b>",
        "━━━━━━━━━━━━━━━━━",
    ]
    if session.get("ignored_count"):
        lines.append(f"{H_WARN} Đã bỏ qua <b>{int(session['ignored_count'])}</b> mã vượt giới hạn mỗi lần tra cứu.")
    rows: List[List[InlineKeyboardButton]] = []
    for idx, code in enumerate(codes):
        data = results[idx] if idx < len(results) and isinstance(results[idx], dict) else {}
        history = data.get("history") or []
        if history:
            latest = history[0]
            stage = derive_tracking_stage(latest.get("description", ""), len(history))
            lines.extend([
                f"{H_BOX} <b>{idx + 1}. <code>{html.escape(code)}</code></b>",
                f"{tracking_stage_icon(stage)} <i>{html.escape(stage)}</i>",
                f"{H_TIME} <code>{html.escape(str(latest.get('time') or ''))}</code>",
                f"{H_PIN} {format_compact_tracking_description(latest.get('description', ''))}",
                "------------------------",
            ])
        else:
            lines.extend([
                f"{H_CROSS} <b>{idx + 1}. <code>{html.escape(code)}</code></b>",
                f"{H_WARN} <i>Chưa lấy được trạng thái mới nhất.</i>",
                "------------------------",
            ])
        rows.append([
            InlineKeyboardButton(f"Chi tiết {idx + 1}", callback_data=f"dtm_exp_{session_token}_{idx}"),
            InlineKeyboardButton(f"Làm mới {idx + 1}", callback_data=f"dtm_ref_{session_token}_{idx}"),
            InlineKeyboardButton(f"Theo dõi {idx + 1}", callback_data=f"dtm_track_{session_token}_{idx}"),
        ])
    rows.append([
        InlineKeyboardButton("Làm mới tất cả", callback_data=f"dtm_all_{session_token}"),
        InlineKeyboardButton("Thống kê", callback_data=direct_tracking_callback_data("stats", owner_id=owner_id)),
    ])
    return sanitize_telegram_html("\n".join(lines)), InlineKeyboardMarkup(rows)

def format_compact_tracking_description(value: Any, limit: int = 220) -> str:
    """Return a short HTML-safe description for the combined tracking view."""
    safe_html = format_tracking_description_html(value)
    plain_text = telegram_html_to_plain_text(safe_html).strip()
    if not plain_text:
        return html.escape("Chưa có mô tả")
    if len(plain_text) > limit:
        plain_text = plain_text[: max(1, limit - 3)].rstrip() + "..."
        return html.escape(plain_text)
    return safe_html

async def edit_direct_tracking_batch_message(query: Any, session_token: str) -> None:
    text, keyboard = format_direct_tracking_batch(session_token)
    try:
        await query.edit_message_text(text, reply_markup=keyboard, parse_mode=ParseMode.HTML)
    except Exception as exc:
        if "message is not modified" not in str(exc).lower():
            raise

async def skip_note_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    parts = str(query.data or "").split("_")
    owner_id = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else None
    if not await ensure_direct_tracking_owner(query, owner_id):
        return
    await query.answer()
    order_id = parts[2]
    context.user_data.pop('temp_note_order_id', None)
    await orders_col.update_one({"order_id": order_id}, {"$set": {"note": "Không có"}})
    await query.edit_message_text(f"{H_TICK} Đã bỏ qua thêm ghi chú cho mã <code>{order_id}</code>.", parse_mode=ParseMode.HTML)

async def enable_direct_tracking_for_user(context: ContextTypes.DEFAULT_TYPE, user: Any, code: str) -> Tuple[bool, str, Optional[InlineKeyboardMarkup]]:
    carrier = detect_carrier(code)
    existing = await orders_col.find_one({"user_id": user.id, "type": ProductType.TRACKING_ONLY, "items.spx_code": code})
    if existing:
        return False, f"{H_WARN} Bạn đã theo dõi mã <code>{html.escape(code)}</code> rồi!", None

    order_id = gen_order_id("VN")
    items = [{
        "link": "", "spx_code": code, "carrier": carrier,
        "tracking_history": [], "spx_stage": "", "advance_payment": 0,
        "last_notified_time_raw": 0, "last_notified_desc": ""
    }]
    await orders_col.insert_one({
        "order_id": order_id, "user_id": user.id, "chat_id": user.id,
        "user_name": html.escape(user.full_name), "username": user.username,
        "product_name": "Theo dõi VĐ Cá Nhân", "price": 0, "note": "Theo dõi tự động",
        "type": ProductType.TRACKING_ONLY, "status": OrderStatus.APPROVED, "items": items, "created_at": datetime.now(VN_TZ)
    })

    fetched: dict = {}
    latest = None
    try:
        fetched = await asyncio.wait_for(fetch_tracking_data_pro(code, carrier), timeout=20.0)
        latest = fetched['history'][0] if fetched and fetched.get('history') else None
    except Exception:
        latest = None

    latest_stage = derive_tracking_stage(latest.get("description", ""), len(fetched.get("history", []))) if latest else ""
    if latest:
        root_status = OrderStatus.COMPLETED if is_tracking_terminal_stage(latest_stage) else OrderStatus.APPROVED
        if latest_stage == "Đang giao hàng":
            root_status = OrderStatus.DELIVERING
        await orders_col.update_one(
            {"order_id": order_id},
            {"$set": {
                "status": root_status,
                "items.0.tracking_history": fetched.get("history", []),
                "items.0.spx_stage": latest_stage,
                "items.0.last_notified_time_raw": int(latest.get("time_raw", 0)),
                "items.0.last_notified_desc": latest.get("description", "")
            }}
        )

    text = (
        f"{H_BOX} MÃ VẬN ĐƠN: <code>{html.escape(code)}</code>\n"
        f"{H_TRAIN} TRẠNG THÁI VẬN CHUYỂN: <b>{html.escape(str(latest_stage or 'Đang cập nhật'))}</b>\n\n"
    )
    if latest:
        latest_icon = tracking_stage_icon(latest_stage)
        text += (
            f"{H_PIN} <b>TRẠNG THÁI MỚI NHẤT:</b>\n"
            f"{latest_icon} <i>{html.escape(latest_stage)}</i>\n"
            f"{H_TIME} <code>{html.escape(str(latest.get('time') or ''))}</code>\n"
            f"{latest_icon} {format_tracking_description_html(latest.get('description', ''))}\n\n"
        )
    text += (
        f"📢 <b>Đã bật theo dõi liên tục!</b>\n"
        f"Bot sẽ thông báo vào tin nhắn riêng khi có cập nhật mới.\n"
        f"{H_WAIT} Kiểm tra mỗi 1 phút."
    )
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("Dừng theo dõi", callback_data=direct_tracking_callback_data("untrack", order_id, user.id))
    ]])

    kb_note = InlineKeyboardMarkup([[
        InlineKeyboardButton("Bỏ qua", callback_data=f"skip_note_{order_id}_{user.id}")
    ]])
    try:
        await context.bot.send_message(
            chat_id=user.id,
            text=f"{H_TICK} <b>Bạn vừa bật theo dõi mã {html.escape(code)}!</b>\n{H_DOWN} Vui lòng nhập <b>Ghi chú</b> ngắn gọn cho mã này (VD: Mua tai nghe, Đơn áo...) hoặc bấm nút dưới để bỏ qua:",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_note
        )
        context.user_data['temp_note_order_id'] = order_id
    except Exception:
        pass
    return True, sanitize_telegram_html(text), kb

async def build_direct_tracking_stats_message(user_id: int) -> str:
    orders = await orders_col.find({"user_id": int(user_id), "type": ProductType.TRACKING_ONLY}).to_list(100)
    if not orders:
        return f"{H_WARN} Bạn chưa có mã vận đơn nào đang được theo dõi liên tục."

    lines = [f"{H_CHART} <b>THỐNG KÊ MÃ VẬN ĐƠN CỦA BẠN:</b>", "━━━━━━━━━━━━━━━━━"]
    for o in orders:
        item = o.get('items', [{}])[0]
        code = html.escape(str(item.get('spx_code', 'N/A')))
        stage = html.escape(str(item.get('spx_stage', 'Đang cập nhật') or 'Đang cập nhật'))
        note = str(o.get('note', 'Không có') or 'Không có')
        lines.append(
            f"{H_BOX} Mã: <code>{code}</code>\n"
            f"{H_NOTE} Ghi chú: <b>{note}</b>\n"
            f"{H_TRAIN} Trạng thái: <i>{stage}</i>\n"
            f"----------------------"
        )
    return sanitize_telegram_html("\n".join(lines))

async def direct_tracking_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data or ""
    parts = data.split("_")

    if len(parts) >= 2 and parts[1] == "stats":
        owner_id = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else None
        if not await ensure_direct_tracking_owner(query, owner_id):
            return
        await query.answer()
        await query.message.reply_text(await build_direct_tracking_stats_message(update.effective_user.id), parse_mode=ParseMode.HTML)
        return

    if len(parts) >= 3 and parts[1] == "untrack":
        owner_id = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else None
        if not await ensure_direct_tracking_owner(query, owner_id):
            return
        await query.answer()
        order_id = parts[2]
        await orders_col.delete_one({"order_id": order_id, "user_id": update.effective_user.id})
        await query.edit_message_text(f"{H_BAN} <b>Đã hủy theo dõi liên tục đơn hàng {order_id}.</b>", parse_mode=ParseMode.HTML)
        return

    if len(parts) < 3:
        await query.answer("Nút không hợp lệ.", show_alert=True)
        return
    action = parts[1]
    code = parts[2]
    owner_id = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else None
    if not await ensure_direct_tracking_owner(query, owner_id):
        return
    await query.answer()

    if action == 'track':
        user = update.effective_user
        enabled, text, kb = await enable_direct_tracking_for_user(context, user, code)
        if enabled:
            await query.edit_message_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        else:
            await query.message.reply_text(text, parse_mode=ParseMode.HTML)
        return

    if action in ['col', 'exp', 'ref']:
        carrier = detect_carrier(code)
        if action == 'ref':
            await query.edit_message_text(f"{H_WAIT} Đang cập nhật dữ liệu mới nhất...", parse_mode=ParseMode.HTML)

        try:
            fetched = await asyncio.wait_for(fetch_tracking_data_pro(code, carrier), timeout=20.0)
            if not fetched or not fetched.get('history'):
                await query.edit_message_text(format_tracking_lookup_failure(code, fetched), parse_mode=ParseMode.HTML)
                return

            history = fetched['history']
            is_exp = (action == 'exp' or action == 'ref')
            if action == 'col': is_exp = False

            text_out, kb = format_direct_tracking(history, code, carrier, is_expanded=is_exp, owner_id=update.effective_user.id)
            await query.edit_message_text(text_out, reply_markup=kb, parse_mode=ParseMode.HTML)
        except asyncio.TimeoutError:
            await query.edit_message_text(f"{H_WARN} <b>Trạm tra cứu đang quá tải/phản hồi chậm!</b>\nVui lòng bấm 'Làm mới' lại sau vài giây.", parse_mode=ParseMode.HTML)

async def fetch_direct_tracking_result(code: str) -> dict:
    try:
        result = await asyncio.wait_for(fetch_tracking_data_pro(code, detect_carrier(code)), timeout=20.0)
        return result if isinstance(result, dict) else {"ok": False, "tracking_code": code, "reason": "INVALID_RESPONSE"}
    except asyncio.TimeoutError:
        return {"ok": False, "tracking_code": code, "reason": "UPSTREAM_ERROR"}
    except Exception as exc:
        logger.warning("Lỗi tra cứu nhanh mã %s: %s", code, exc)
        return {"ok": False, "tracking_code": code, "reason": "UPSTREAM_ERROR"}

async def fetch_direct_tracking_batch(codes: List[str]) -> List[dict]:
    return list(await asyncio.gather(*(fetch_direct_tracking_result(code) for code in codes)))

async def direct_tracking_batch_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    parts = str(query.data or "").split("_")
    if len(parts) < 3:
        await query.answer("Nút không hợp lệ.", show_alert=True)
        return
    action = parts[1]
    token = parts[2]
    cleanup_direct_tracking_batch_sessions()
    session = DIRECT_TRACKING_BATCH_SESSIONS.get(token)
    if not session:
        await query.answer("Phiên tra cứu đã hết hạn. Vui lòng gửi lại các mã vận đơn.", show_alert=True)
        return
    if not await ensure_direct_tracking_owner(query, int(session.get("owner_id") or 0)):
        return

    codes = session.get("codes") or []
    results = session.get("results") or []
    if action == "all":
        await query.answer("Đang làm mới tất cả mã...")
        session["results"] = await fetch_direct_tracking_batch(codes)
        session["created_at"] = time.time()
        await edit_direct_tracking_batch_message(query, token)
        return

    if len(parts) < 4 or not parts[3].isdigit():
        await query.answer("Nút không hợp lệ.", show_alert=True)
        return
    idx = int(parts[3])
    if idx < 0 or idx >= len(codes):
        await query.answer("Mã vận đơn không còn trong phiên tra cứu.", show_alert=True)
        return
    code = codes[idx]

    if action == "ref":
        await query.answer(f"Đang làm mới mã {idx + 1}...")
        while len(results) < len(codes):
            results.append({})
        results[idx] = await fetch_direct_tracking_result(code)
        session["results"] = results
        session["created_at"] = time.time()
        await edit_direct_tracking_batch_message(query, token)
        return

    if action == "exp":
        await query.answer()
        data = results[idx] if idx < len(results) and isinstance(results[idx], dict) else {}
        if not data.get("history"):
            data = await fetch_direct_tracking_result(code)
            while len(results) < len(codes):
                results.append({})
            results[idx] = data
            session["results"] = results
        if not data.get("history"):
            await query.message.reply_text(format_tracking_lookup_failure(code, data), parse_mode=ParseMode.HTML)
            return
        text, kb = format_direct_tracking(
            data["history"],
            code,
            detect_carrier(code),
            is_expanded=True,
            owner_id=update.effective_user.id,
        )
        await query.message.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        return

    if action == "track":
        await query.answer()
        enabled, text, kb = await enable_direct_tracking_for_user(context, update.effective_user, code)
        await query.message.reply_text(text, reply_markup=kb if enabled else None, parse_mode=ParseMode.HTML)
        return

    await query.answer("Nút không hợp lệ.", show_alert=True)

# ==========================================================
# [6] XỬ LÝ LÔ-GIC: LUÔN CẬP NHẬT DATABASE
# ==========================================================
async def process_single_order_tracking(context: ContextTypes.DEFAULT_TYPE, order: dict, force_notify: bool = False):
    if order.get('type') not in [ProductType.ORDER, ProductType.TRACKING_ONLY]:
        return False

    order = migrate_order_to_multi_link(order)
    items = order.get('items', [])
    any_msg_sent = False
    db_needs_update = False
    is_single = len(items) == 1

    target_chat_id = order['user_id']
    safe_user_name = html.escape(str(order.get('user_name') or "Khách"))
    user_mention = f"<a href='tg://user?id={int(order['user_id'])}'>{safe_user_name}</a>"

    for i, item in enumerate(items):
        tracking_code = item.get('spx_code')
        shopee_order_id = item.get('shopee_order_id')
        if (not tracking_code or tracking_code == "None") and not shopee_order_id:
            continue

        db_needs_update = True
        carrier = item.get('carrier', detect_carrier(tracking_code))

        try:
            data = None
            if shopee_order_id:
                data = await asyncio.wait_for(
                    fetch_shopee_tracking_data(shopee_order_id, order.get('user_id')),
                    timeout=25.0,
                )
            if (not data or not data.get("ok")) and tracking_code and tracking_code != "None":
                data = await asyncio.wait_for(fetch_tracking_data_pro(tracking_code, carrier), timeout=20.0)
        except Exception:
            continue

        if not data or not data.get("ok"): continue

        new_history = data.get("history", [])
        if not new_history: continue

        fetched_tracking_code = extract_tracking_code(data.get("tracking_code", ""))
        if fetched_tracking_code:
            tracking_code = fetched_tracking_code
            item['spx_code'] = fetched_tracking_code
        fetched_carrier = data.get("carrier")
        if fetched_carrier and fetched_carrier != Carrier.NONE:
            carrier = fetched_carrier
            item['carrier'] = fetched_carrier

        latest_new = new_history[0]
        current_time_raw = int(latest_new.get("time_raw", 0))
        new_desc = latest_new.get("description", "")
        new_time = latest_new.get("time", "")

        last_notified_raw = item.get("last_notified_time_raw", 0)
        last_notified_desc = item.get("last_notified_desc", "")

        is_item_changed = False
        if current_time_raw > last_notified_raw: is_item_changed = True
        elif current_time_raw == last_notified_raw and new_desc != last_notified_desc: is_item_changed = True

        shipping_stage = derive_tracking_stage(new_desc, len(new_history))

        item['tracking_history'] = new_history
        item['spx_stage'] = shipping_stage

        if is_item_changed or force_notify:
            if is_item_changed:
                any_msg_sent = True
                item['last_notified_time_raw'] = current_time_raw
                item['last_notified_desc'] = new_desc

                now_vn = datetime.now(VN_TZ).strftime('%H:%M:%S %d/%m/%Y')
                if data.get("source") == "shopee":
                    track_url = "https://shopee.vn/user/purchase/"
                elif carrier == Carrier.GHN:
                    track_url = f"https://donhang.ghn.vn/?order_code={tracking_code}"
                else:
                    track_url = f"https://tramavandon.com/spx/?tracking_number={tracking_code}"

                link_text = "" if is_single else f" (Link {i+1})"

                if order.get('type') == ProductType.TRACKING_ONLY:
                    product_display = f"{H_PIN} Ghi chú: <b>{order.get('note')}</b>"
                else:
                    item_url = html.escape(order_item_display_url(item), quote=True)
                    item_meta = build_item_product_meta(item)
                    product_display = f"{H_LINK} Sản phẩm: <a href='{item_url}'>Xem Sản Phẩm</a>"
                    if item_meta:
                        product_display += f"\n{item_meta}"

                stage_icon = tracking_stage_icon(shipping_stage)
                safe_carrier = html.escape(str(carrier or ""))
                safe_tracking_code = html.escape(str(tracking_code or ""))
                safe_shipping_stage_upper = html.escape(str(shipping_stage or "").upper())
                safe_new_time = html.escape(str(new_time or ""))
                safe_new_desc = format_tracking_description_html(new_desc)
                safe_track_url = html.escape(str(track_url or ""), quote=True)
                tracking_code_text = f"{H_TAG} Mã Vận Đơn: <code>{safe_tracking_code}</code>\n\n" if safe_tracking_code else ""
                user_msg = (
                    f"{stage_icon} <b>CẬP NHẬT LỘ TRÌNH {safe_carrier}{link_text}</b>\n"
                    f"{H_USER} Khách hàng: {user_mention}\n"
                    f"━━━━━━━━━━━━━━━━━\n"
                    f"{stage_icon} Trạng thái vận chuyển: <b>{html.escape(str(shipping_stage or 'Đang cập nhật'))}</b>\n"
                    f"{product_display}\n"
                    f"{tracking_code_text}"
                    f"{H_CHART} <b>Tiến độ:</b>\n"
                    f"{draw_progress_bar(shipping_stage)}\n"
                    f"<i>( {safe_shipping_stage_upper} )</i>\n\n"
                    f"{H_PIN} <b>Sự kiện mới nhất:</b>\n"
                    f"{H_TIME} <code>{safe_new_time}</code>\n"
                    f"{H_NOTE} {safe_new_desc}\n\n"
                    f"<i>{H_TIME} (Hệ thống quét lúc: {now_vn})</i>\n"
                    f"{H_SEARCH} <a href='{safe_track_url}'>Xem chi tiết trên Web</a>"
                )

                track_kb = None
                if order.get('type') == ProductType.TRACKING_ONLY:
                    track_kb = InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            "Dừng theo dõi",
                            callback_data=direct_tracking_callback_data("untrack", order['order_id'], order.get('user_id')),
                        )
                    ]])

                user_doc = await users_col.find_one({"user_id": order['user_id']})
                wants_notify = user_doc.get("notify_tracking", True) if user_doc else True
                if wants_notify:
                    asyncio.create_task(send_user_notification(context, target_chat_id, user_msg, reply_markup=track_kb))

    if db_needs_update:
        latest_order = await orders_col.find_one({"_id": order["_id"]})
        if latest_order:
            latest_items = latest_order.get('items', [])
            update_fields = {"last_auto_scan": datetime.now(VN_TZ)}
            all_have_code = True
            all_completed = True
            any_delivering = False

            for idx, latest_it in enumerate(latest_items):
                if idx < len(items) and items[idx].get('tracking_history'):
                    update_fields[f"items.{idx}.tracking_history"] = items[idx].get('tracking_history', [])
                    update_fields[f"items.{idx}.spx_stage"] = items[idx].get('spx_stage', '')
                    update_fields[f"items.{idx}.spx_code"] = items[idx].get('spx_code')
                    update_fields[f"items.{idx}.carrier"] = items[idx].get('carrier', Carrier.NONE)
                    update_fields[f"items.{idx}.last_notified_time_raw"] = items[idx].get('last_notified_time_raw', 0)
                    update_fields[f"items.{idx}.last_notified_desc"] = items[idx].get('last_notified_desc', '')
                    latest_it['spx_stage'] = items[idx].get('spx_stage', '')
                    latest_it['spx_code'] = items[idx].get('spx_code')

                has_tracking_ref = bool(
                    (latest_it.get('spx_code') and latest_it.get('spx_code') != "None")
                    or latest_it.get('shopee_order_id')
                )
                if not has_tracking_ref: all_have_code = False
                if has_tracking_ref and not is_tracking_terminal_stage(latest_it.get('spx_stage')): all_completed = False
                if latest_it.get('spx_stage') == "Đang giao hàng": any_delivering = True

            root_status = latest_order['status']
            if all_have_code and all_completed and len(latest_items) > 0: root_status = OrderStatus.COMPLETED
            elif any_delivering: root_status = OrderStatus.DELIVERING

            update_fields["status"] = root_status
            await orders_col.update_one({"_id": latest_order["_id"]}, {"$set": update_fields})

    return any_msg_sent

async def auto_update_spx_orders(context: ContextTypes.DEFAULT_TYPE):
    lock = get_auto_tracking_lock()
    if lock.locked():
        logger.info("Bỏ qua Auto Scan vì lượt trước vẫn đang chạy.")
        return
    try:
        async with lock:
            query = {"status": {"$nin": [OrderStatus.COMPLETED, OrderStatus.CANCELLED, OrderStatus.WAIT_BILL, OrderStatus.WAIT_ADMIN]}, "type": {"$in": [ProductType.ORDER, ProductType.TRACKING_ONLY]}}
            active_orders = await orders_col.find(query).to_list(None)
            for offset in range(0, len(active_orders), AUTO_TRACKING_CONCURRENCY):
                batch = active_orders[offset:offset + AUTO_TRACKING_CONCURRENCY]
                results = await asyncio.gather(
                    *(process_single_order_tracking(context, order, force_notify=False) for order in batch),
                    return_exceptions=True,
                )
                for result in results:
                    if isinstance(result, Exception):
                        logger.warning("Một đơn trong Auto Scan bị lỗi: %s", result)
    except Exception as e: logger.error(f"Lỗi Auto Scan: {e}")

# ==========================================================
# [6B] SHOPEE COOKIE QR & PRODUCT SCAN TOOLS
# ==========================================================
def parse_cookie_string(cookie_string: str) -> Dict[str, str]:
    cookies: Dict[str, str] = {}
    for part in str(cookie_string or "").split(";"):
        trimmed = part.strip()
        if not trimmed or "=" not in trimmed:
            continue
        key, value = trimmed.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key:
            cookies[key] = value
    return cookies

def serialize_cookie_map(cookie_map: Dict[str, str]) -> str:
    return "; ".join(
        f"{key}={value}"
        for key, value in cookie_map.items()
        if key and value is not None and value != ""
    )

def get_cookie_value(cookie_string: str, name: str) -> Optional[str]:
    for key, value in parse_cookie_string(cookie_string).items():
        if key.lower() == name.lower():
            return value
    return None

def get_cookie_map_value(cookie_map: Dict[str, str], name: str) -> Optional[str]:
    wanted = str(name or "").lower()
    for key, value in (cookie_map or {}).items():
        if str(key).lower() == wanted:
            return value
    return None

def extract_python_assignment_dict(source: str, var_name: str) -> Dict[str, str]:
    try:
        tree = ast.parse(source or "")
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            if not any(isinstance(target, ast.Name) and target.id == var_name for target in node.targets):
                continue
            value = ast.literal_eval(node.value)
            if isinstance(value, dict):
                return {str(key): str(val) for key, val in value.items() if val is not None}
    except Exception:
        return {}
    return {}

def normalize_admin_shopee_cookie_input(raw_input: str) -> str:
    raw_text = str(raw_input or "").strip()
    cookies_dict = extract_python_assignment_dict(raw_text, "cookies")
    headers_dict = extract_python_assignment_dict(raw_text, "headers")
    if not cookies_dict:
        return normalize_browser_cookie_string(raw_text)

    combined = dict(cookies_dict)
    for key, value in headers_dict.items():
        lowered = str(key).lower()
        if lowered in SHOPEE_HEADER_COOKIE_KEYS and value:
            combined[lowered] = str(value)
    combined.setdefault("language", "vi")
    return serialize_cookie_map(combined)

def normalize_cookie_input(cookie_input: str) -> str:
    value = str(cookie_input or "").strip()
    if not value:
        return ""
    if "=" in value or ";" in value:
        return value
    return f"SPC_F={value}"

def normalize_spc_st_cookie(cookie_input: str) -> str:
    value = str(cookie_input or "").strip()
    if not value:
        return ""
    if "=" in value or ";" in value:
        return value
    return f"SPC_ST={value}"

def format_spc_st_cookie_only(cookie_input: str) -> str:
    value = str(cookie_input or "").strip()
    if not value:
        return ""
    spc_st = get_cookie_value(value, "SPC_ST") if ("=" in value or ";" in value) else value
    spc_st = str(spc_st or "").strip()
    if not spc_st:
        return ""
    return spc_st if spc_st.upper().startswith("SPC_ST=") else f"SPC_ST={spc_st}"

def extract_csrf_token(cookie_string: str) -> Optional[str]:
    match = re.search(r"(?:^|;)\s*csrftoken=([^;]+)", cookie_string or "", flags=re.I)
    return match.group(1) if match else None

def merge_shopee_cookies(cookie_st: str, cookie_f: Optional[str] = None) -> str:
    cookie_map = parse_cookie_string(normalize_spc_st_cookie(cookie_st))
    if cookie_f:
        cookie_map.update(parse_cookie_string(normalize_cookie_input(str(cookie_f))))
    cookie_map.setdefault("language", "vi")
    return serialize_cookie_map(cookie_map)

def normalize_browser_cookie_string(cookie: str) -> str:
    cookie_map = parse_cookie_string(str(cookie or "").replace("\r", ";").replace("\n", ";"))
    cookie_map.setdefault("language", "vi")
    return serialize_cookie_map(cookie_map)

def cookie_string_from_qr_response(data: dict, fallback_cookie_st: Optional[str] = None, fallback_cookie_f: Optional[str] = None) -> str:
    if not isinstance(data, dict):
        return merge_shopee_cookies(fallback_cookie_st or "", fallback_cookie_f)

    for key in ("cookie_string", "full_cookie", "cookie_full", "cookies_string"):
        value = str(data.get(key) or "").strip()
        if value:
            return value

    cookies_dict = data.get("cookies")
    if isinstance(cookies_dict, dict) and cookies_dict:
        return serialize_cookie_map({str(key): str(value) for key, value in cookies_dict.items()})

    cookie = str(data.get("cookie") or data.get("cookie_st") or data.get("spc_st") or fallback_cookie_st or "").strip()
    cookie_f = data.get("cookie_f") or data.get("spc_f") or fallback_cookie_f
    if not cookie and not cookie_f:
        return ""
    return merge_shopee_cookies(cookie, cookie_f)

def get_set_cookie_headers(response: httpx.Response) -> List[str]:
    try:
        return list(response.headers.get_list("set-cookie"))
    except Exception:
        raw_header = response.headers.get("set-cookie", "")
        return [raw_header] if raw_header else []

def merge_set_cookie_headers(cookie_map: Dict[str, str], set_cookie_headers: List[str]) -> Dict[str, str]:
    for header in set_cookie_headers or []:
        first_part = str(header or "").split(";", 1)[0].strip()
        if not first_part or "=" not in first_part:
            continue
        key, value = first_part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key and value:
            cookie_map[key] = value
    return cookie_map

def ensure_shopee_cookie_defaults(cookie_map: Dict[str, str]) -> Dict[str, str]:
    cookie_map.setdefault("language", "vi")
    return cookie_map

async def hydrate_shopee_cookie(cookie_st: str, cookie_f: Optional[str] = None) -> str:
    cookie_map = parse_cookie_string(merge_shopee_cookies(cookie_st, cookie_f))
    cookie_map.setdefault("language", "vi")

    warmup_cookie = serialize_cookie_map(cookie_map)
    headers = build_shopee_headers(warmup_cookie, referer="https://shopee.vn/", api_source="pc")
    warmup_requests = [
        ("short_url", SHOPEE_SHORT_URL_API_URL, {"path": SHOPEE_COOKIE_WARMUP_PATH}),
        ("short_url_root", SHOPEE_SHORT_URL_API_URL, {"path": f"/{SHOPEE_COOKIE_WARMUP_PATH}"}),
        ("home", "https://shopee.vn/", None),
    ]

    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            for _, url, params in warmup_requests:
                try:
                    response = await client.get(url, params=params, headers=headers)
                    merge_set_cookie_headers(cookie_map, get_set_cookie_headers(response))
                    headers = build_shopee_headers(serialize_cookie_map(cookie_map), referer="https://shopee.vn/", api_source="pc")
                    if not missing_shopee_scan_cookie_keys(serialize_cookie_map(cookie_map)):
                        break
                except Exception:
                    continue
    except Exception as e:
        logger.warning(f"Không hydrate được cookie Shopee từ SPC_ST: {e}")

    ensure_shopee_cookie_defaults(cookie_map)
    return serialize_cookie_map(cookie_map)

def build_shopee_cookie(cookie: str) -> Tuple[str, str]:
    cookie_map = parse_cookie_string(normalize_cookie_input(cookie))
    csrf_token = extract_csrf_token(serialize_cookie_map(cookie_map))
    cookie_map.setdefault("language", "vi")
    return serialize_cookie_map(cookie_map), csrf_token or ""

def build_shopee_headers(
    cookie: str,
    referer: str = "https://shopee.vn/",
    api_source: str = "pc",
    user_agent: Optional[str] = None,
) -> Dict[str, str]:
    cookie_str, csrf_token = build_shopee_cookie(cookie)
    cookie_map = parse_cookie_string(cookie_str)
    web_unique_ccd = ""
    for key, value in cookie_map.items():
        if key.lower() in {"shopee_webunique_ccd", "af-ac-enc-sz-token"}:
            web_unique_ccd = urllib.parse.unquote(str(value or ""))
            break
    is_pc = api_source.lower() == "pc"
    default_user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
    )
    headers = {
        "Accept": "application/json",
        "Accept-Language": "vi-VN,vi;q=0.9",
        "Cache-Control": "no-cache",
        "Content-Type": "application/json;charset=UTF-8",
        "Pragma": "no-cache",
        "User-Agent": user_agent or default_user_agent,
        "Cookie": cookie_str,
        "Referer": referer,
        "Origin": "https://shopee.vn",
        "X-API-SOURCE": api_source,
        "X-Requested-With": "XMLHttpRequest",
        "X-Shopee-Language": "vi",
        "x-sz-sdk-version": "1.12.38",
        "sec-ch-ua": '"Google Chrome";v="147", "Not.A/Brand";v="8", "Chromium";v="147"' if is_pc else '"Not.A/Brand";v="8", "Chromium";v="147"',
        "sec-ch-ua-mobile": "?0" if is_pc else "?1",
        "sec-ch-ua-platform": '"Windows"' if is_pc else '"iOS"',
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "Priority": "u=1, i",
    }
    if csrf_token:
        headers["X-CSRFToken"] = csrf_token
        headers["X-CSRF-Token"] = csrf_token
    if web_unique_ccd:
        headers["af-ac-enc-sz-token"] = web_unique_ccd
    return headers

def build_shopee_header_variants(cookie: str, referer: str) -> List[Tuple[str, Dict[str, str]]]:
    iphone_ua = "Shopee/31200 (iPhone17,3; iOS 18.1; Scale/3.00) iPhone 17 Pro Max"
    android_ua = "Android app Shopee appver=28320 app_type=1"
    return [
        ("pc", build_shopee_headers(cookie, referer=referer, api_source="pc")),
        ("rn", build_shopee_headers(cookie, referer=referer, api_source="rn", user_agent=iphone_ua)),
        ("android", build_shopee_headers(cookie, referer=referer, api_source="rn", user_agent=android_ua)),
    ]

SHOPEE_HEADER_COOKIE_KEYS = {
    "authority",
    "accept",
    "accept-language",
    "af-ac-enc-dat",
    "af-ac-enc-sz-token",
    "content-type",
    "d-nonptcha-sync",
    "referer",
    "sec-ch-ua",
    "sec-ch-ua-mobile",
    "sec-ch-ua-platform",
    "sec-fetch-dest",
    "sec-fetch-mode",
    "sec-fetch-site",
    "user-agent",
    "x-api-source",
    "x-csrftoken",
    "x-requested-with",
    "x-sap-ri",
    "x-sap-sec",
    "x-shopee-language",
    "x-sz-sdk-version",
}

def shopee_requests_cookie_map(cookie: str) -> Dict[str, str]:
    cookie_map = parse_cookie_string(normalize_browser_cookie_string(cookie))
    cookie_map.setdefault("language", "vi")
    return {
        key: value
        for key, value in cookie_map.items()
        if str(key).lower() not in SHOPEE_HEADER_COOKIE_KEYS
    }

def build_shopee_requests_headers_like_a_py(cookie: str, referer: str) -> Dict[str, str]:
    cookie_map = parse_cookie_string(normalize_browser_cookie_string(cookie))
    headers = {
        "authority": "shopee.vn",
        "accept": "application/json",
        "accept-language": "vi-VN,vi;q=0.9,fr-FR;q=0.8,fr;q=0.7,en-US;q=0.6,en;q=0.5",
        "content-type": "application/json",
        "referer": referer or "https://shopee.vn/",
        "sec-ch-ua": '"Chromium";v="137", "Not/A)Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Linux"',
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
        "user-agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
        "x-api-source": "pc",
        "x-requested-with": "XMLHttpRequest",
        "x-shopee-language": "vi",
        "x-sz-sdk-version": "1.12.38",
    }
    csrf_token = get_cookie_map_value(cookie_map, "csrftoken")
    if csrf_token:
        headers["x-csrftoken"] = csrf_token
    web_unique_ccd = (
        get_cookie_map_value(cookie_map, "shopee_webUnique_ccd")
        or get_cookie_map_value(cookie_map, "af-ac-enc-sz-token")
    )
    if web_unique_ccd:
        headers["af-ac-enc-sz-token"] = urllib.parse.unquote(str(web_unique_ccd))

    for header_key in ("af-ac-enc-dat", "d-nonptcha-sync", "x-sap-ri", "x-sap-sec"):
        header_value = get_cookie_map_value(cookie_map, header_key)
        if header_value:
            headers[header_key] = str(header_value)
    return headers

def find_local_chrome_path() -> str:
    def clean_path(value: Any) -> str:
        return os.path.expandvars(os.path.expanduser(str(value or "").strip().strip('"')))

    candidates = [
        SHOPEE_CHROME_PATH,
        os.getenv("CHROME_PATH", ""),
        os.getenv("GOOGLE_CHROME_PATH", ""),
        os.getenv("CHROME_EXECUTABLE", ""),
        os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", ""),
        r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe",
        r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe",
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
        r"%PROGRAMFILES%\Microsoft\Edge\Application\msedge.exe",
        r"%PROGRAMFILES(X86)%\Microsoft\Edge\Application\msedge.exe",
        r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe",
        r"%PROGRAMFILES%\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%PROGRAMFILES(X86)%\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/snap/bin/chromium",
    ]
    for candidate in candidates:
        candidate_path = clean_path(candidate)
        if candidate_path and os.path.exists(candidate_path):
            return candidate_path
    for binary in ("chrome", "chrome.exe", "google-chrome", "chromium", "chromium-browser", "msedge", "msedge.exe", "brave", "brave.exe"):
        found = shutil.which(binary)
        if found:
            return found
    return ""

def shopee_browser_script_candidates() -> List[str]:
    bundled_script = os.path.join(BASE_DIR, "shopee_browser_fetch.js")
    candidates = [SHOPEE_BROWSER_FETCH_SCRIPT, bundled_script]
    result: List[str] = []
    for candidate in candidates:
        value = str(candidate or "").strip()
        if value and value not in result:
            result.append(value)
    return result

def is_shopee_session_cookie(cookie: str) -> bool:
    return bool(get_cookie_value(normalize_cookie_input(cookie), "SPC_ST"))

def shopee_cookie_keys(cookie: str) -> List[str]:
    return sorted(parse_cookie_string(normalize_cookie_input(cookie)).keys(), key=lambda key: key.lower())

def missing_shopee_scan_cookie_keys(cookie: str) -> List[str]:
    cookie_map = parse_cookie_string(normalize_cookie_input(cookie))
    lower_keys = {key.lower() for key in cookie_map}
    required = ["SPC_ST", "SPC_F", "csrftoken"]
    return [key for key in required if key.lower() not in lower_keys]

def shopee_cookie_security_score(cookie: str) -> int:
    cookie_map = parse_cookie_string(normalize_cookie_input(cookie))
    lower_keys = {str(key).lower() for key in cookie_map}
    important = {
        "spc_st",
        "spc_f",
        "csrftoken",
        "shopee_webunique_ccd",
        "af-ac-enc-sz-token",
        "af-ac-enc-dat",
        "d-nonptcha-sync",
        "x-sap-ri",
        "x-sap-sec",
    }
    return sum(1 for key in important if key in lower_keys)

def compact_cookie_key_status(cookie: str) -> str:
    keys = shopee_cookie_keys(cookie)
    if not keys:
        return "trống"
    visible = keys[:12]
    suffix = "" if len(keys) <= len(visible) else f", +{len(keys) - len(visible)} key"
    return ", ".join(visible) + suffix

async def get_saved_shopee_cookie(user_id: int) -> Optional[str]:
    user_doc = await users_col.find_one({"user_id": user_id}, {"shopee_cookie": 1, "shopee_cookie_f": 1, "shopee_cookie_expires_at": 1})
    if not user_doc:
        return None
    expires_at = user_doc.get("shopee_cookie_expires_at")
    if expires_at:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=VN_TZ)
        if expires_at < datetime.now(VN_TZ):
            return None
    cookie = merge_shopee_cookies(user_doc.get("shopee_cookie", ""), user_doc.get("shopee_cookie_f", ""))
    return cookie if is_shopee_session_cookie(cookie) else None

async def save_user_shopee_cookie(user_id: int, cookie_st: str, cookie_f: Optional[str] = None, user_info: Optional[dict] = None) -> None:
    now_dt = datetime.now(VN_TZ)
    expires_at = now_dt + timedelta(days=SHOPEE_COOKIE_VALIDITY_DAYS)
    full_cookie = await hydrate_shopee_cookie(cookie_st, cookie_f)
    spc_f_value = get_cookie_value(full_cookie, "SPC_F") or ""
    update_fields = {
        "shopee_cookie": full_cookie,
        "shopee_cookie_f": f"SPC_F={spc_f_value}" if spc_f_value else (cookie_f or ""),
        "shopee_cookie_user_info": user_info or {},
        "shopee_cookie_created_at": now_dt,
        "shopee_cookie_expires_at": expires_at,
        "shopee_cookie_hydration_version": 2,
    }
    await users_col.update_one({"user_id": user_id}, {"$set": update_fields}, upsert=True)

async def save_global_shopee_scan_cookie(cookie_st: str, cookie_f: Optional[str] = None, user_info: Optional[dict] = None) -> None:
    now_dt = datetime.now(VN_TZ)
    expires_at = now_dt + timedelta(days=SHOPEE_COOKIE_VALIDITY_DAYS)
    full_cookie = await hydrate_shopee_cookie(cookie_st, cookie_f)
    spc_f_value = get_cookie_value(full_cookie, "SPC_F") or ""
    await settings_col.update_one(
        {"_id": SHOPEE_GLOBAL_COOKIE_SETTING_ID},
        {"$set": {
            "cookie": full_cookie,
            "cookie_f": f"SPC_F={spc_f_value}" if spc_f_value else (cookie_f or ""),
            "account_info": user_info or {},
            "created_at": now_dt,
            "expires_at": expires_at,
            "updated_by": MAIN_ADMIN_ID,
            "cookie_hydration_version": 2,
        }},
        upsert=True
    )
    SHOPEE_LOOKUP_CACHE.clear()
    SHOPEE_CHECK_BROWSER_COOKIE_CACHE.clear()
    _load_shopee_pc_module()
    if _reset_shopee_pc:
        try:
            _reset_shopee_pc()
        except Exception as e:
            logger.warning(f"Không reset được browser check Shopee: {e}")

def normalize_vn_datetime(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=VN_TZ) if value.tzinfo is None else value.astimezone(VN_TZ)

async def get_global_shopee_cookie_doc(include_expired: bool = False) -> Optional[dict]:
    if settings_col is None:
        return None
    doc = await settings_col.find_one({"_id": SHOPEE_GLOBAL_COOKIE_SETTING_ID})
    if not doc:
        return None
    expires_at = normalize_vn_datetime(doc.get("expires_at"))
    doc["expires_at"] = expires_at
    cookie = str(doc.get("cookie") or "")
    if not cookie or not is_shopee_session_cookie(cookie):
        return None
    if missing_shopee_scan_cookie_keys(cookie) or doc.get("cookie_hydration_version") != 2:
        full_cookie = await hydrate_shopee_cookie(cookie, doc.get("cookie_f"))
        spc_f_value = get_cookie_value(full_cookie, "SPC_F") or ""
        await settings_col.update_one(
            {"_id": SHOPEE_GLOBAL_COOKIE_SETTING_ID},
            {"$set": {
                "cookie": full_cookie,
                "cookie_f": f"SPC_F={spc_f_value}" if spc_f_value else doc.get("cookie_f", ""),
                "hydrated_at": datetime.now(VN_TZ),
                "cookie_hydration_version": 2,
            }},
        )
        doc["cookie"] = full_cookie
        doc["cookie_f"] = f"SPC_F={spc_f_value}" if spc_f_value else doc.get("cookie_f", "")
    if not include_expired and expires_at and expires_at < datetime.now(VN_TZ):
        return None
    return doc

async def get_global_shopee_scan_cookie() -> Optional[str]:
    doc = await get_global_shopee_cookie_doc(include_expired=False)
    return str(doc.get("cookie") or "") if doc else None

def global_cookie_keyboard(has_cookie: bool) -> InlineKeyboardMarkup:
    label = "  Thay đổi cookies" if has_cookie else "  Quét QR lấy cookies"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(label, callback_data="global_cookie_refresh")],
        [InlineKeyboardButton("  Dán full cookie", callback_data="global_cookie_paste")],
    ])

def format_global_cookie_status(doc: Optional[dict]) -> str:
    if not doc:
        return (
            f"{H_WARN} <b>CHƯA CÓ COOKIES QUÉT LINK SHOPEE</b>\n\n"
            f"{H_ARROW} Admin chính bấm nút bên dưới để quét QR Shopee và lưu cookies dùng chung cho toàn bộ lệnh quét sản phẩm."
        )
    account_info = doc.get("account_info") or {}
    account_name = html.escape(str(account_info.get("username") or account_info.get("userid") or "N/A"))
    expires_at = doc.get("expires_at")
    expires_text = expires_at.strftime("%d/%m/%Y %H:%M") if isinstance(expires_at, datetime) else "N/A"
    raw_cookie = str(doc.get("cookie") or "")
    cookie = html.escape(raw_cookie)
    if len(cookie) > 3200:
        cookie = cookie[:3200] + "\n... [cookie quá dài, đã rút gọn để Telegram gửi được]"
    missing_keys = missing_shopee_scan_cookie_keys(raw_cookie)
    missing_text = ""
    if missing_keys:
        missing_text = f"\n{H_WARN} Thiếu key quan trọng: <code>{html.escape(', '.join(missing_keys))}</code>\n"
    return (
        f"{H_TICK} <b>COOKIES QUÉT LINK SHOPEE HIỆN TẠI</b>\n\n"
        f"{H_USER} Tài khoản: <code>{account_name}</code>\n"
        f"{H_TIME} Hạn dùng: <b>{expires_text}</b>\n"
        f"{H_NOTE} Keys: <code>{html.escape(compact_cookie_key_status(raw_cookie))}</code>{missing_text}\n"
        f"🍪 <b>Cookie:</b>\n<code>{cookie}</code>"
    )

async def show_global_cookie_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_main_admin(update.effective_user.id):
        if update.callback_query:
            await update.callback_query.answer("Chỉ admin chính được gán cookies.", show_alert=True)
        else:
            await update.message.reply_text(f"{H_WARN} Chỉ admin chính được gán cookies Shopee.", parse_mode=ParseMode.HTML)
        return

    if update.callback_query:
        await update.callback_query.answer()
        msg_ref = update.callback_query.message
    else:
        msg_ref = update.message

    doc = await get_global_shopee_cookie_doc(include_expired=True)
    await msg_ref.reply_text(
        format_global_cookie_status(doc),
        reply_markup=global_cookie_keyboard(bool(doc)),
        parse_mode=ParseMode.HTML
    )

async def global_cookie_paste_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not is_main_admin(update.effective_user.id):
        await query.answer("Chỉ admin chính được gán cookies.", show_alert=True)
        return ConversationHandler.END
    await query.answer()
    msg = await query.message.reply_text(
        f"{H_NOTE} <b>DÁN FULL COOKIE SHOPEE</b>\n\n"
        f"{H_ARROW} Dán chuỗi cookie đầy đủ lấy từ trình duyệt đang đăng nhập Shopee, hoặc dán nguyên block Python có <code>cookies = {{...}}</code> và <code>headers = {{...}}</code> như mẫu.\n"
        f"{H_WARN} Cookie cần có ít nhất <code>SPC_ST</code> và nên có <code>SPC_F</code>, <code>csrftoken</code>, <code>SPC_R_T_ID</code>, <code>SPC_R_T_IV</code>.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("  Hủy", callback_data="cancel_global_cookie_paste")]])
    )
    context.user_data.setdefault("cleanup_msgs", []).append(msg.message_id)
    return States.ADMIN_NHAP_GLOBAL_COOKIE

async def global_cookie_paste_process(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_main_admin(update.effective_user.id):
        await update.message.reply_text(f"{H_WARN} Chỉ admin chính được gán cookies Shopee.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    raw_cookie = normalize_admin_shopee_cookie_input(update.message.text)
    if not is_shopee_session_cookie(raw_cookie):
        await update.message.reply_text(
            f"{H_WARN} Cookie chưa có <code>SPC_ST</code>. Vui lòng dán full cookie Shopee hợp lệ:",
            parse_mode=ParseMode.HTML
        )
        return States.ADMIN_NHAP_GLOBAL_COOKIE

    user_info = await get_shopee_account_info(raw_cookie)
    await save_global_shopee_scan_cookie(raw_cookie, None, user_info)
    doc = await get_global_shopee_cookie_doc(include_expired=True)
    await update.message.reply_text(
        f"{H_TICK} Đã lưu full cookie quét link Shopee.\n\n{format_global_cookie_status(doc)}",
        parse_mode=ParseMode.HTML,
        reply_markup=global_cookie_keyboard(True)
    )
    return ConversationHandler.END

async def notify_main_admin_cookie_needed(context: ContextTypes.DEFAULT_TYPE, reason: str) -> None:
    if not MAIN_ADMIN_ID:
        return
    now_dt = datetime.now(VN_TZ)
    notice_key = f"needed:{now_dt.strftime('%Y-%m-%d')}:{reason[:60]}"
    notice_doc = await settings_col.find_one({"_id": SHOPEE_COOKIE_NOTICE_SETTING_ID})
    if notice_doc and notice_doc.get("last_needed_notice_key") == notice_key:
        return
    text = (
        f"{H_WARN} <b>BOT CẦN COOKIES SHOPEE MỚI</b>\n\n"
        f"{H_NOTE} Lý do: <b>{html.escape(reason)}</b>\n"
        f"{H_ARROW} Bấm nút bên dưới để quét QR và cập nhật cookies quét link."
    )
    try:
        await context.bot.send_message(
            chat_id=MAIN_ADMIN_ID,
            text=text,
            reply_markup=global_cookie_keyboard(False),
            parse_mode=ParseMode.HTML
        )
        await settings_col.update_one(
            {"_id": SHOPEE_COOKIE_NOTICE_SETTING_ID},
            {"$set": {"last_needed_notice_key": notice_key, "last_needed_sent_at": now_dt}},
            upsert=True
        )
    except Exception as e:
        logger.warning(f"Không gửi được thông báo cookie tới admin chính: {e}")

async def check_global_shopee_cookie_expiry(context: ContextTypes.DEFAULT_TYPE) -> None:
    doc = await get_global_shopee_cookie_doc(include_expired=True)
    if not doc or not MAIN_ADMIN_ID:
        return
    expires_at = doc.get("expires_at")
    if not isinstance(expires_at, datetime):
        return
    now_dt = datetime.now(VN_TZ)
    remaining = expires_at - now_dt
    if remaining > timedelta(days=1):
        return

    notice_type = "expired" if remaining.total_seconds() <= 0 else "soon"
    notice_key = f"{notice_type}:{now_dt.strftime('%Y-%m-%d')}"
    notice_doc = await settings_col.find_one({"_id": SHOPEE_COOKIE_NOTICE_SETTING_ID})
    if notice_doc and notice_doc.get("last_notice_key") == notice_key:
        return

    if notice_type == "expired":
        text = f"{H_WARN} <b>COOKIES SHOPEE QUÉT LINK ĐÃ HẾT HẠN</b>\n\n{H_ARROW} Admin chính cần quét QR để lấy cookies mới."
    else:
        hours_left = max(1, int(remaining.total_seconds() // 3600))
        text = f"{H_WARN} <b>COOKIES SHOPEE QUÉT LINK SẮP HẾT HẠN</b>\n\n{H_TIME} Còn khoảng <b>{hours_left} giờ</b>.\n{H_ARROW} Admin chính nên quét QR lấy cookies mới."
    await context.bot.send_message(
        chat_id=MAIN_ADMIN_ID,
        text=text,
        reply_markup=global_cookie_keyboard(True),
        parse_mode=ParseMode.HTML
    )
    await settings_col.update_one(
        {"_id": SHOPEE_COOKIE_NOTICE_SETTING_ID},
        {"$set": {"last_notice_key": notice_key, "sent_at": now_dt}},
        upsert=True
    )

async def get_shopee_account_info(cookie: str) -> Optional[dict]:
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            response = await client.get(SHOPEE_ACCOUNT_INFO_URL, headers=build_shopee_headers(cookie))
        if response.status_code != 200:
            return None
        data = response.json()
        if data.get("error") == 0 and isinstance(data.get("data"), dict):
            return data["data"]
    except Exception as e:
        logger.warning(f"Không lấy được thông tin Shopee account: {e}")
    return None

SHOPEE_PRODUCT_LINK_RE = re.compile(r"https?://[^\s<>'\"]+", flags=re.I)

def extract_shopee_product_links(text: str) -> List[str]:
    links: List[str] = []
    for raw_url in SHOPEE_PRODUCT_LINK_RE.findall(text or ""):
        url = raw_url.strip().rstrip(").,;!?]")
        host = urllib.parse.urlparse(url).netloc.lower()
        if not host:
            continue
        if "shopee.vn" not in host and "shp.ee" not in host and "shope.ee" not in host:
            continue
        if url not in links:
            links.append(url)
    return links

def _decode_js_string(value: str) -> str:
    try:
        return json.loads(f'"{value}"')
    except Exception:
        return value.replace("\\/", "/").replace("\\u0026", "&")

def extract_shopee_http_url_from_uls_html(content: str) -> Optional[str]:
    html_text = str(content or "")
    patterns = [
        r"httpUrl\s*:\s*\"((?:\\.|[^\"\\])*)\"",
        r"\"httpUrl\"\s*:\s*\"((?:\\.|[^\"\\])*)\"",
    ]
    for pattern in patterns:
        match = re.search(pattern, html_text)
        if not match:
            continue
        decoded = html.unescape(_decode_js_string(match.group(1))).strip()
        if decoded.startswith("http"):
            return decoded

    match = re.search(r"navigate_url=([^\"&]+)", html_text)
    if match:
        decoded = urllib.parse.unquote(html.unescape(match.group(1))).strip()
        if decoded.startswith("http"):
            return decoded
    return None

def extract_html_meta_content(content: str, *names: str) -> str:
    html_text = str(content or "")
    for name in names:
        patterns = [
            rf'<meta[^>]+(?:property|name)=["\']{re.escape(name)}["\'][^>]+content=["\']([^"\']*)["\']',
            rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']{re.escape(name)}["\']',
        ]
        for pattern in patterns:
            match = re.search(pattern, html_text, flags=re.I)
            if match:
                return html.unescape(match.group(1)).strip()
    return ""

def clean_shopee_preview_title(title: str) -> str:
    value = html.unescape(str(title or "")).strip()
    value = re.sub(r"\s*\|\s*Shopee(?:\s+Việt Nam|\s+Vietnam)?\.{0,3}\s*$", "", value, flags=re.I).strip()
    value = value.replace("...", "").strip()
    return value

async def fetch_shopee_preview_meta(raw_url: str, final_url: str = "") -> dict:
    urls = [raw_url]
    if final_url and final_url not in urls:
        urls.append(final_url)
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "vi-VN,vi;q=0.9",
        "User-Agent": "TelegramBot (like TwitterBot)",
    }
    for url in urls:
        try:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=True, headers=headers) as client:
                response = await client.get(url)
            if response.status_code >= 400:
                continue
            title = extract_html_meta_content(response.text, "og:title", "twitter:title")
            if not title:
                title_match = re.search(r"<title[^>]*>(.*?)</title>", response.text, flags=re.I | re.S)
                if title_match:
                    title = re.sub(r"<[^>]+>", "", title_match.group(1)).strip()
            title = clean_shopee_preview_title(title)
            description = extract_html_meta_content(response.text, "og:description", "description", "twitter:description")
            image = extract_html_meta_content(response.text, "og:image", "twitter:image")
            embedded_url = extract_shopee_http_url_from_uls_html(response.text)
            if title or description or image or embedded_url:
                return {
                    "title": title,
                    "description": html.unescape(description or "").strip(),
                    "image": image,
                    "embedded_url": embedded_url,
                    "source_url": str(response.url),
                }
        except Exception:
            continue
    return {}

async def resolve_shopee_short_url_via_api(url: str) -> Optional[str]:
    parsed = urllib.parse.urlparse(url)
    code = parsed.path.strip("/")
    if not code:
        return None
    headers = build_shopee_headers("", referer="https://shopee.vn/")
    for path_value in (code, f"/{code}"):
        try:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=True, headers=headers) as client:
                response = await client.get(SHOPEE_SHORT_URL_API_URL, params={"path": path_value})
            if response.status_code != 200:
                continue
            data = response.json()
            target_url = str(((data.get("data") or {}).get("url") or "")).strip()
            if target_url.startswith("http"):
                return html.unescape(target_url)
        except Exception:
            continue
    return None

async def resolve_shopee_product_url(url: str) -> str:
    host = urllib.parse.urlparse(url).netloc.lower()
    if "shp.ee" not in host and "shope.ee" not in host:
        return url
    try:
        mobile_ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
        headers = build_shopee_headers("", referer="https://shopee.vn/", api_source="rn", user_agent=mobile_ua)
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True, headers=headers) as client:
            response = await client.get(url)
        embedded_url = extract_shopee_http_url_from_uls_html(response.text)
        if embedded_url:
            return embedded_url
        final_url = str(response.url) or ""
        if final_url and final_url != url:
            return final_url

        api_url = await resolve_shopee_short_url_via_api(url)
        return api_url or url
    except Exception as e:
        logger.warning(f"Không resolve được link Shopee rút gọn {url}: {e}")
        return url

def _first_query_value(query: Dict[str, List[str]], keys: List[str]) -> Optional[str]:
    for key in keys:
        values = query.get(key)
        if values and values[0]:
            return str(values[0])
    return None

def parse_shopee_ids_from_url(url: str) -> Tuple[Optional[str], Optional[str]]:
    ref = parse_shopee_product_ref_from_url(url)
    return ref.get("shop_id"), ref.get("item_id")

def _parse_shopee_path_ids(url: str) -> Tuple[Optional[str], Optional[str]]:
    parsed = urllib.parse.urlparse(url)
    decoded_url = urllib.parse.unquote(url)
    decoded_path = urllib.parse.unquote(parsed.path)
    patterns = [
        r"/product/(\d+)/(\d+)",
        r"(?:^|[./_-])i\.(\d+)\.(\d+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, decoded_path, flags=re.I) or re.search(pattern, decoded_url, flags=re.I)
        if match:
            return match.group(1), match.group(2)
    return None, None

def parse_shopee_product_ref_from_url(url: str) -> Dict[str, Optional[str]]:
    parsed = urllib.parse.urlparse(url)
    query = {key.lower(): value for key, value in urllib.parse.parse_qs(parsed.query).items()}
    path_shop_id, path_item_id = _parse_shopee_path_ids(url)
    query_shop_id = _first_query_value(query, ["shop_id", "shopid"])
    query_item_id = _first_query_value(query, ["item_id", "itemid"])
    v_shop_id = _first_query_value(query, ["vshopid", "v_shop_id"])
    v_item_id = _first_query_value(query, ["vitemid", "v_item_id"])
    preferred_shop_id = (
        _first_query_value(query, ["preferred_item_shop_id", "preferred_shop_id"])
        or path_shop_id
        or query_shop_id
    )
    preferred_item_id = (
        _first_query_value(query, ["preferred_item_item_id", "preferred_item_id"])
        or path_item_id
        or query_item_id
    )
    shop_id = v_shop_id or query_shop_id or path_shop_id
    item_id = v_item_id or query_item_id or path_item_id
    if not (shop_id and item_id and str(shop_id).isdigit() and str(item_id).isdigit()):
        return {
            "shop_id": None,
            "item_id": None,
            "preferred_shop_id": None,
            "preferred_item_id": None,
        }
    if not (preferred_shop_id and preferred_item_id and str(preferred_shop_id).isdigit() and str(preferred_item_id).isdigit()):
        preferred_shop_id, preferred_item_id = shop_id, item_id
    return {
        "shop_id": str(shop_id),
        "item_id": str(item_id),
        "preferred_shop_id": str(preferred_shop_id),
        "preferred_item_id": str(preferred_item_id),
    }

def shopee_error_code_from_payload(payload: Any) -> Optional[Any]:
    if not isinstance(payload, dict):
        return None
    for key in ("error", "errcode", "code", "3"):
        if key in payload and payload.get(key) not in (None, "", False):
            return payload.get(key)
    return None

def shopee_tracking_id_from_payload(payload: Any, response: Optional[httpx.Response] = None) -> str:
    if isinstance(payload, dict):
        for key in ("tracking_id", "trace_id", "request_id", "1"):
            value = payload.get(key)
            if value:
                return str(value)
    if response is not None:
        return response.headers.get("x-request-id", "")
    return ""

def make_shopee_api_error(
    endpoint: str,
    cookie: str,
    response: Optional[httpx.Response] = None,
    payload: Optional[Any] = None,
    detail: str = "",
) -> dict:
    return {
        "type": "SHOPEE_API_ERROR",
        "endpoint": endpoint,
        "status_code": response.status_code if response is not None else None,
        "error_code": shopee_error_code_from_payload(payload),
        "error_msg": (payload or {}).get("error_msg") if isinstance(payload, dict) else "",
        "tracking_id": shopee_tracking_id_from_payload(payload, response),
        "detail": detail,
        "cookie_keys": shopee_cookie_keys(cookie),
        "missing_cookie_keys": missing_shopee_scan_cookie_keys(cookie),
    }

def find_shopee_product_node(payload: Any) -> dict:
    queue: List[Any] = [payload]
    seen: set = set()
    while queue:
        current = queue.pop(0)
        if not isinstance(current, (dict, list)):
            continue
        obj_id = id(current)
        if obj_id in seen:
            continue
        seen.add(obj_id)

        if isinstance(current, dict):
            has_model_data = any(current.get(key) for key in ("models", "model_list", "tier_variations", "tier_variation"))
            has_identity = (
                (current.get("itemid") or current.get("item_id"))
                and (current.get("shopid") or current.get("shop_id"))
                and (current.get("name") or current.get("title"))
            )
            if has_model_data or has_identity:
                return current

            for key in ("data", "item", "item_data", "product", "product_info", "item_info", "price_stock"):
                if isinstance(current.get(key), (dict, list)):
                    queue.append(current.get(key))
            for value in current.values():
                if isinstance(value, (dict, list)):
                    queue.append(value)
        else:
            queue.extend(current[:200])
    return {}

def has_shopee_product_data(payload: Any) -> bool:
    return bool(find_shopee_product_node(payload))

def shopee_pdp_params(shop_id: str, item_id: str) -> dict:
    return {
        "item_id": item_id,
        "shop_id": shop_id,
        "tz_offset_in_minutes": SHOPEE_PDP_TZ_OFFSET_MINUTES,
        "detail_level": 0,
        "incoming_pdp_page_source": 0,
        "incoming_pdp_page_scenario": 0,
    }

def shopee_rating_params(
    shop_id: str,
    item_id: str,
    preferred_shop_id: Optional[str] = None,
    preferred_item_id: Optional[str] = None,
) -> dict:
    preferred_shop_id = preferred_shop_id or shop_id
    preferred_item_id = preferred_item_id or item_id
    return {
        "filter": "0",
        "flag": "1",
        "limit": "6",
        "offset": "0",
        "type": "0",
        "exclude_filter": "1",
        "filter_size": "0",
        "fold_filter": "0",
        "relevant_reviews": "false",
        "request_source": "2",
        "tag_filter": "",
        "variation_filters": "",
        "need_translation": "1",
        "shopid": shop_id,
        "itemid": item_id,
        "fe_toggle": "[2,3]",
        "preferred_item_shop_id": preferred_shop_id,
        "preferred_item_item_id": preferred_item_id,
        "preferred_item_include_type": "1",
    }

async def fetch_shopee_ratings_like_a_py(
    shop_id: str,
    item_id: str,
    referer: str,
    cookie: str,
    preferred_shop_id: Optional[str] = None,
    preferred_item_id: Optional[str] = None,
) -> Tuple[bool, Any]:
    if requests is None:
        return False, {"type": "SHOPEE_API_ERROR", "endpoint": "item/get_ratings:a_py", "status_code": None, "error_code": "REQUESTS_NOT_INSTALLED"}

    params = shopee_rating_params(shop_id, item_id, preferred_shop_id, preferred_item_id)
    cookie_map = shopee_requests_cookie_map(cookie)
    headers = build_shopee_requests_headers_like_a_py(cookie, referer)

    def do_request() -> Tuple[int, Dict[str, str], Any, str]:
        response = requests.get(
            SHOPEE_ITEM_RATINGS_URL,
            params=params,
            cookies=cookie_map,
            headers=headers,
            timeout=SHOPEE_API_REQUEST_TIMEOUT,
        )
        try:
            data = response.json()
        except Exception:
            data = {"raw": response.text[:500]}
        return response.status_code, dict(response.headers), data, response.url

    try:
        status_code, response_headers, data, response_url = await asyncio.to_thread(do_request)
    except Exception as e:
        logger.warning(f"Lỗi requests.get item/get_ratings Shopee theo a.py: {e}")
        return False, {"type": "SHOPEE_API_ERROR", "endpoint": "item/get_ratings:a_py", "status_code": None, "error_code": "REQUEST_ERROR", "detail": str(e)}

    api_error = shopee_error_code_from_payload(data)
    if status_code == 200 and api_error in (None, 0, "0", False) and has_shopee_product_data(data):
        data["_source_endpoint"] = "item/get_ratings:a_py"
        data["_source_url"] = response_url
        return True, data

    return False, {
        "type": "SHOPEE_API_ERROR",
        "endpoint": "item/get_ratings:a_py",
        "status_code": status_code,
        "error_code": api_error,
        "error_msg": (data or {}).get("error_msg") if isinstance(data, dict) else "",
        "tracking_id": shopee_tracking_id_from_payload(data),
        "detail": "NO_PRODUCT_DATA" if status_code == 200 and api_error in (None, 0, "0", False) else "",
        "response_headers": response_headers,
        "cookie_keys": shopee_cookie_keys(cookie),
        "missing_cookie_keys": missing_shopee_scan_cookie_keys(cookie),
    }

async def fetch_shopee_pdp_like_a_py(
    shop_id: str,
    item_id: str,
    referer: str,
    cookie: str,
) -> Tuple[bool, Any]:
    if requests is None:
        return False, {"type": "SHOPEE_API_ERROR", "endpoint": "pdp/get_pc:a_py", "status_code": None, "error_code": "REQUESTS_NOT_INSTALLED"}

    params = shopee_pdp_params(shop_id, item_id)
    cookie_map = shopee_requests_cookie_map(cookie)
    headers = build_shopee_requests_headers_like_a_py(cookie, referer)

    def do_request() -> Tuple[int, Dict[str, str], Any, str]:
        response = requests.get(
            SHOPEE_PDP_GET_PC_URL,
            params=params,
            cookies=cookie_map,
            headers=headers,
            timeout=SHOPEE_API_REQUEST_TIMEOUT,
        )
        try:
            data = response.json()
        except Exception:
            data = {"raw": response.text[:500]}
        return response.status_code, dict(response.headers), data, response.url

    try:
        status_code, response_headers, data, response_url = await asyncio.to_thread(do_request)
    except Exception as e:
        logger.warning(f"Lỗi requests.get pdp/get_pc Shopee theo a.py: {e}")
        return False, {"type": "SHOPEE_API_ERROR", "endpoint": "pdp/get_pc:a_py", "status_code": None, "error_code": "REQUEST_ERROR", "detail": str(e)}

    api_error = shopee_error_code_from_payload(data)
    if status_code == 200 and api_error in (None, 0, "0", False) and has_shopee_product_data(data):
        data["_source_endpoint"] = "pdp/get_pc:a_py"
        data["_source_url"] = response_url
        return True, data

    return False, {
        "type": "SHOPEE_API_ERROR",
        "endpoint": "pdp/get_pc:a_py",
        "status_code": status_code,
        "error_code": api_error,
        "error_msg": (data or {}).get("error_msg") if isinstance(data, dict) else "",
        "tracking_id": shopee_tracking_id_from_payload(data),
        "detail": "NO_PRODUCT_DATA" if status_code == 200 and api_error in (None, 0, "0", False) else "",
        "response_headers": response_headers,
        "cookie_keys": shopee_cookie_keys(cookie),
        "missing_cookie_keys": missing_shopee_scan_cookie_keys(cookie),
    }

async def fetch_shopee_product_detail(
    shop_id: str,
    item_id: str,
    referer: str,
    cookie: str,
    preferred_shop_id: Optional[str] = None,
    preferred_item_id: Optional[str] = None,
) -> Tuple[bool, Any]:
    preferred_shop_id = preferred_shop_id or shop_id
    preferred_item_id = preferred_item_id or item_id
    pdp_task = asyncio.create_task(fetch_shopee_pdp_like_a_py(shop_id, item_id, referer, cookie))
    ratings_task = asyncio.create_task(fetch_shopee_ratings_like_a_py(
        shop_id,
        item_id,
        referer,
        cookie,
        preferred_shop_id,
        preferred_item_id,
    ))
    pdp_result, ratings_result = await asyncio.gather(pdp_task, ratings_task)
    pdp_ok, pdp_payload = pdp_result
    ratings_ok, ratings_payload = ratings_result
    if pdp_ok:
        return True, pdp_payload
    if ratings_ok:
        return True, ratings_payload
    if not SHOPEE_LEGACY_API_FALLBACK:
        return False, pdp_payload or ratings_payload

    pdp_params = shopee_pdp_params(shop_id, item_id)
    preferred_pdp_params = shopee_pdp_params(preferred_shop_id, preferred_item_id)
    rating_params = shopee_rating_params(shop_id, item_id, preferred_shop_id, preferred_item_id)
    pc_headers = build_shopee_headers(cookie or "", referer=referer or "https://shopee.vn/", api_source="pc")
    rn_headers = build_shopee_headers(
        cookie or "",
        referer=referer or "https://shopee.vn/",
        api_source="rn",
        user_agent="Shopee/31200 (iPhone17,3; iOS 18.1; Scale/3.00) iPhone 17 Pro Max",
    )
    android_headers = build_shopee_headers(
        cookie or "",
        referer=referer or "https://shopee.vn/",
        api_source="rn",
        user_agent="Android app Shopee appver=28320 app_type=1",
    )
    attempts = [
        ("pdp/get_pc", SHOPEE_PDP_GET_PC_URL, pdp_params, pc_headers),
        ("pdp/get_pc:rni", SHOPEE_PDP_GET_PC_URL, pdp_params, rn_headers),
        ("pdp/get_rw", SHOPEE_PDP_GET_RW_URL, pdp_params, rn_headers),
        ("pdp/get_rw:android", SHOPEE_PDP_GET_RW_URL, pdp_params, android_headers),
        ("item/get_ratings", SHOPEE_ITEM_RATINGS_URL, rating_params, pc_headers),
        ("item/get_ratings:rni", SHOPEE_ITEM_RATINGS_URL, rating_params, rn_headers),
        ("item/get", SHOPEE_ITEM_GET_URL, {"shopid": shop_id, "itemid": item_id}, pc_headers),
        ("item/get:android", SHOPEE_ITEM_GET_URL, {"shopid": shop_id, "itemid": item_id}, android_headers),
    ]
    if (str(preferred_shop_id), str(preferred_item_id)) != (str(shop_id), str(item_id)):
        attempts.extend([
            ("item/get_ratings:preferred", SHOPEE_ITEM_RATINGS_URL, shopee_rating_params(preferred_shop_id, preferred_item_id, preferred_shop_id, preferred_item_id), pc_headers),
            ("pdp/get_pc:preferred", SHOPEE_PDP_GET_PC_URL, preferred_pdp_params, pc_headers),
            ("pdp/get_rw:preferred", SHOPEE_PDP_GET_RW_URL, preferred_pdp_params, rn_headers),
            ("item/get:preferred", SHOPEE_ITEM_GET_URL, {"shopid": preferred_shop_id, "itemid": preferred_item_id}, pc_headers),
        ])
    last_error: Any = pdp_payload or ratings_payload
    try:
        timeout = httpx.Timeout(4.0, connect=2.0, read=4.0)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            for endpoint, endpoint_url, params, headers in attempts:
                response = await client.get(endpoint_url, params=params, headers=headers)
                try:
                    data = response.json()
                except Exception:
                    data = {"raw": response.text[:500]}

                api_error = shopee_error_code_from_payload(data)
                if response.status_code in (401, 403) or str(api_error) == "90309999":
                    last_error = make_shopee_api_error(endpoint, cookie or "", response, data)
                    continue
                if response.status_code == 200 and api_error in (None, 0, "0", False) and has_shopee_product_data(data):
                    data["_source_endpoint"] = endpoint
                    return True, data

                if response.status_code == 200 and api_error in (None, 0, "0", False):
                    last_error = make_shopee_api_error(endpoint, cookie or "", response, data, "NO_PRODUCT_DATA")
                    continue

                last_error = make_shopee_api_error(endpoint, cookie or "", response, data)
        return False, last_error or "NO_PRODUCT_DATA"
    except httpx.TimeoutException:
        return False, "TIMEOUT"
    except Exception as e:
        logger.warning(f"Lỗi lấy thông tin sản phẩm Shopee: {e}")
        return False, "REQUEST_ERROR"

async def fetch_shopee_product_detail_via_browser(
    shop_id: str,
    item_id: str,
    referer: str,
    cookie: str,
    preferred_shop_id: Optional[str] = None,
    preferred_item_id: Optional[str] = None,
    url_candidates: Optional[List[str]] = None,
) -> Tuple[bool, Any]:
    try:
        from shopee_product_pc import scan_product

        payload = await scan_product(
            str(shop_id),
            str(item_id),
            normalize_browser_cookie_string(cookie or ""),
            find_local_chrome_path(),
        )
        if isinstance(payload, dict) and has_shopee_product_data(payload):
            payload["_source_endpoint"] = "python_playwright_product_session"
            return True, payload
        return False, {"type": "SHOPEE_BROWSER_ERROR", "error": "NO_PRODUCT_DATA"}
    except Exception as exc:
        logger.warning("Phiên Chrome sản phẩm nội bộ lỗi: %s", exc)
        return False, {"type": "SHOPEE_BROWSER_ERROR", "error": "PRODUCT_SESSION_ERROR", "detail": str(exc)[:300]}

    node_bin = shutil.which("node")
    if not node_bin:
        for candidate in ("/opt/homebrew/bin/node", "/usr/local/bin/node", "/usr/bin/node"):
            if os.path.exists(candidate):
                node_bin = candidate
                break
    if not node_bin:
        return False, {"type": "SHOPEE_BROWSER_ERROR", "error": "NODE_NOT_FOUND"}
    target_url = referer if str(referer or "").startswith("http") else f"https://shopee.vn/product/{shop_id}/{item_id}"
    urls: List[str] = []
    for url in (url_candidates or []) + [target_url, f"https://shopee.vn/product/{shop_id}/{item_id}"]:
        value = str(url or "").strip()
        if value.startswith("http") and value not in urls:
            urls.append(value)
    preferred_shop_id = preferred_shop_id or shop_id
    preferred_item_id = preferred_item_id or item_id
    if (str(preferred_shop_id), str(preferred_item_id)) != (str(shop_id), str(item_id)):
        preferred_url = f"https://shopee.vn/product/{preferred_shop_id}/{preferred_item_id}"
        if preferred_url not in urls:
            urls.append(preferred_url)
    request_payload = json.dumps({
        "shop_id": str(shop_id),
        "item_id": str(item_id),
        "preferred_shop_id": str(preferred_shop_id),
        "preferred_item_id": str(preferred_item_id),
        "url": target_url,
        "url_candidates": urls,
        "cookie": normalize_browser_cookie_string(cookie or ""),
        "chrome_path": find_local_chrome_path(),
        "timeout_ms": max(8000, (SHOPEE_BROWSER_FETCH_TIMEOUT - 4) * 1000),
    })

    script_candidates = [path for path in shopee_browser_script_candidates() if os.path.exists(path)]
    if not script_candidates:
        return False, {"type": "SHOPEE_BROWSER_ERROR", "error": "SCRIPT_NOT_FOUND"}

    last_browser_error: Any = None
    try:
        for script_path in script_candidates:
            helper_env = os.environ.copy()
            chrome_path = find_local_chrome_path()
            if chrome_path:
                helper_env["SHOPEE_CHROME_PATH"] = chrome_path
            proc = await asyncio.create_subprocess_exec(
                node_bin,
                script_path,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=helper_env,
            )
            try:
                stdout, stderr = await asyncio.wait_for(
                    proc.communicate(request_payload.encode("utf-8")),
                    timeout=SHOPEE_BROWSER_FETCH_TIMEOUT + 6,
                )
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                last_browser_error = {"type": "SHOPEE_BROWSER_ERROR", "error": "TIMEOUT", "script": script_path}
                continue

            stderr_text = stderr.decode("utf-8", errors="ignore").strip()
            stdout_text = stdout.decode("utf-8", errors="ignore").strip()
            if stderr_text:
                logger.debug(f"Shopee browser helper stderr: {stderr_text[-1200:]}")
            if not stdout_text:
                last_browser_error = {
                    "type": "SHOPEE_BROWSER_ERROR",
                    "error": f"EMPTY_OUTPUT_{proc.returncode}",
                    "stderr": stderr_text[-1200:],
                    "script": script_path,
                    "chrome_path": chrome_path,
                }
                continue

            try:
                data = json.loads(stdout_text)
            except Exception:
                logger.warning(f"Shopee browser helper output không phải JSON: {stdout_text[:800]}")
                last_browser_error = {"type": "SHOPEE_BROWSER_ERROR", "error": "BAD_JSON", "script": script_path, "chrome_path": chrome_path}
                continue

            browser_cookie = str(data.get("cookie_string") or "").strip()
            if data.get("ok") and isinstance(data.get("payload"), dict):
                payload = data["payload"]
                payload["_source_endpoint"] = "browser/pdp"
                payload["_browser_endpoint"] = data.get("endpoint") or ""
                payload["_browser_script"] = script_path
                if browser_cookie:
                    payload["_browser_cookie_string"] = browser_cookie
                return True, payload

            last_browser_error = {
                "type": "SHOPEE_BROWSER_ERROR",
                "error": data.get("error") or "BROWSER_FETCH_FAILED",
                "last_api_error": data.get("lastApiError"),
                "browser_cookie": browser_cookie,
                "cookie_keys": shopee_cookie_keys(browser_cookie or cookie),
                "missing_cookie_keys": missing_shopee_scan_cookie_keys(browser_cookie or cookie),
                "script": script_path,
                "chrome_path": chrome_path,
                "candidates": data.get("candidates") or [],
            }
        return False, last_browser_error or {"type": "SHOPEE_BROWSER_ERROR", "error": "BROWSER_FETCH_FAILED"}
    except Exception as e:
        logger.warning(f"Lỗi Chrome helper lấy phân loại Shopee: {e}")
        return False, {"type": "SHOPEE_BROWSER_ERROR", "error": "REQUEST_ERROR"}

def _pick_product_node(payload: dict) -> dict:
    if not isinstance(payload, dict):
        return {}
    found = find_shopee_product_node(payload)
    if found:
        return found
    root = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(root, dict):
        return {}
    candidates = [
        root.get("item"),
        root.get("item_data"),
        root.get("product"),
        root,
    ]
    for candidate in candidates:
        if isinstance(candidate, dict) and (
            candidate.get("name") or candidate.get("title") or candidate.get("models") or candidate.get("tier_variations")
        ):
            return candidate
    return root

def _tier_option_text(option: Any) -> str:
    if isinstance(option, dict):
        return str(option.get("name") or option.get("option") or option.get("value") or "").strip()
    return str(option or "").strip()

def _tier_variation_option_groups(tier_variations: List[dict]) -> List[List[str]]:
    groups: List[List[str]] = []
    for variation in tier_variations or []:
        if not isinstance(variation, dict):
            continue
        raw_options = variation.get("options") or variation.get("values") or variation.get("value") or []
        if not isinstance(raw_options, list):
            continue
        names: List[str] = []
        seen = set()
        for option in raw_options:
            name = _tier_option_text(option)
            if not name or name.lower() in {"default", "mặc định", "0"}:
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            names.append(name)
        if names:
            groups.append(names)
    return groups

def _models_from_tier_variations(tier_variations: List[dict], limit: int = 80) -> List[dict]:
    option_groups = _tier_variation_option_groups(tier_variations)
    if not option_groups:
        return []

    models: List[dict] = []
    for idx, combo in enumerate(itertools.product(*option_groups)):
        if idx >= limit:
            break
        model_name = " / ".join(str(part).strip() for part in combo if str(part).strip())
        if not model_name:
            continue
        models.append({
            "index": idx,
            "name": model_name,
            "button_name": model_name,
            "model_id": None,
            "stock": None,
        })
    return models

def _model_stock(model: dict) -> Optional[int]:
    for key in ("stock", "normal_stock", "current_stock", "available_stock"):
        if key in model and model.get(key) is not None:
            try:
                return int(model.get(key))
            except Exception:
                return None
    stock_info = model.get("stock_info")
    if isinstance(stock_info, dict):
        for key in ("normal_stock", "current_stock", "stock"):
            if key in stock_info and stock_info.get(key) is not None:
                try:
                    return int(stock_info.get(key))
                except Exception:
                    return None
    stock_info_v2 = model.get("stock_info_v2")
    if isinstance(stock_info_v2, dict):
        for list_key in ("seller_stock", "shopee_stock"):
            stock_rows = stock_info_v2.get(list_key)
            if not isinstance(stock_rows, list):
                continue
            for row in stock_rows:
                if isinstance(row, dict) and row.get("stock") is not None:
                    try:
                        return int(row.get("stock"))
                    except Exception:
                        return None
    return None

def _normalize_shopee_model_price(value: Any) -> Optional[int]:
    try:
        price = int(float(value))
    except (TypeError, ValueError):
        return None
    if price < 0:
        return None
    # Shopee direct APIs usually return prices multiplied by 100,000.
    if price >= 100_000_000:
        price //= 100_000
    return price

def _deep_shopee_price(value: Any, depth: int = 0) -> Optional[int]:
    if value is None or depth > 6:
        return None
    if isinstance(value, (int, float, str)):
        return _normalize_shopee_model_price(value)
    if isinstance(value, list):
        for item in value:
            found = _deep_shopee_price(item, depth + 1)
            if found is not None:
                return found
        return None
    if not isinstance(value, dict):
        return None
    for key in (
        "current_promotion_price", "promotion_price", "discounted_price",
        "final_price", "single_value", "price", "price_min", "price_max",
        "value", "amount",
    ):
        if key in value:
            found = _deep_shopee_price(value.get(key), depth + 1)
            if found is not None:
                return found
    for nested in value.values():
        if isinstance(nested, (dict, list)):
            found = _deep_shopee_price(nested, depth + 1)
            if found is not None:
                return found
    return None

def _model_price(model: dict, *keys: str) -> Optional[int]:
    for key in keys:
        if key in model and model.get(key) is not None:
            found = _deep_shopee_price(model.get(key))
            if found is not None:
                return found
    price_info = model.get("price_info")
    if isinstance(price_info, dict):
        for key in keys:
            if key in price_info and price_info.get(key) is not None:
                found = _deep_shopee_price(price_info.get(key))
                if found is not None:
                    return found
    for key in ("price_stocks", "priceStocks", "price_stock"):
        found = _deep_shopee_price(model.get(key))
        if found is not None:
            return found
    return None

def _model_tier_indexes(model: dict) -> List[int]:
    raw_indexes = (
        model.get("tier_index")
        or model.get("tier_indexes")
        or model.get("tier_indices")
        or (model.get("extinfo") or {}).get("tier_index")
    )
    if isinstance(raw_indexes, str):
        values = [part for part in re.split(r"[,|/ ]+", raw_indexes) if part != ""]
    elif isinstance(raw_indexes, (list, tuple)):
        values = list(raw_indexes)
    else:
        values = []
    indexes: List[int] = []
    for value in values:
        try:
            indexes.append(int(value))
        except Exception:
            continue
    return indexes

def _model_display_name(model: dict, tier_variations: List[dict], index: int, total: int) -> str:
    explicit_name = str(model.get("name") or model.get("model_name") or "").strip()
    if explicit_name and explicit_name.lower() not in {"default", "0"}:
        return explicit_name

    names: List[str] = []
    for tier_idx, option_idx in enumerate(_model_tier_indexes(model)):
        if tier_idx >= len(tier_variations):
            continue
        options = tier_variations[tier_idx].get("options") or tier_variations[tier_idx].get("values") or []
        if 0 <= option_idx < len(options):
            option_name = _tier_option_text(options[option_idx])
            if option_name:
                names.append(option_name)
    if names:
        return " / ".join(names)
    return "Mặc định" if total <= 1 else f"Phân loại {index + 1}"

def _shopee_image_url(value: Any) -> str:
    image = str(value or "").strip()
    if not image:
        return ""
    if image.startswith(("http://", "https://")):
        return image
    return f"https://down-vn.img.susercontent.com/file/{image}"

def _model_image(model: dict, tier_variations: List[dict]) -> str:
    direct = (
        model.get("image")
        or model.get("image_url")
        or model.get("sku_image")
        or (model.get("extinfo") or {}).get("sku_image")
    )
    if direct:
        return _shopee_image_url(direct)
    indexes = _model_tier_indexes(model)
    if indexes and tier_variations:
        images = tier_variations[0].get("images") or []
        if isinstance(images, list) and 0 <= indexes[0] < len(images):
            return _shopee_image_url(images[indexes[0]])
    return ""

def extract_product_models(product_node: dict) -> List[dict]:
    price_stock = product_node.get("price_stock") if isinstance(product_node.get("price_stock"), dict) else {}
    raw_models = product_node.get("models") or product_node.get("model_list") or price_stock.get("models") or []
    tier_variations = (
        product_node.get("tier_variations")
        or product_node.get("tier_variation")
        or price_stock.get("tier_variations")
        or price_stock.get("tier_variation")
        or []
    )
    if not isinstance(raw_models, list):
        raw_models = []
    if not isinstance(tier_variations, list):
        tier_variations = []

    product_price = _model_price(product_node, "price", "current_price", "price_min")
    product_price_before = _model_price(product_node, "price_before_discount", "price_before", "original_price")
    models: List[dict] = []
    for idx, model in enumerate(raw_models):
        if not isinstance(model, dict):
            continue
        stock = _model_stock(model)
        model_name = _model_display_name(model, tier_variations, idx, len(raw_models))
        model_price = _model_price(model, "price", "current_price", "price_min")
        model_price_before = _model_price(model, "price_before_discount", "price_before", "original_price")
        models.append({
            "index": idx,
            "name": model_name,
            "button_name": f"{model_name} (hết)" if stock == 0 else model_name,
            "model_id": model.get("model_id") or model.get("modelid") or model.get("id"),
            "stock": stock,
            "in_stock": stock != 0,
            "price": model_price if model_price is not None else product_price,
            "price_before_discount": model_price_before if model_price_before is not None else product_price_before,
            "image": _model_image(model, tier_variations),
            "tier_indexes": _model_tier_indexes(model),
        })
    if not models:
        tier_models = _models_from_tier_variations(tier_variations)
        if tier_models:
            return tier_models
        default_stock = _model_stock(product_node)
        models.append({
            "index": 0,
            "name": "Mặc định",
            "button_name": "Mặc định",
            "model_id": None,
            "stock": default_stock,
            "in_stock": default_stock != 0,
            "price": _model_price(product_node, "price", "current_price", "price_min"),
            "price_before_discount": _model_price(product_node, "price_before_discount", "price_before", "original_price"),
        })
    return models

def product_has_only_default_model(product: dict) -> bool:
    models = product.get("models") if isinstance(product, dict) else []
    if not isinstance(models, list) or len(models) != 1:
        return False
    model = models[0] if isinstance(models[0], dict) else {}
    name = str(model.get("name") or model.get("button_name") or "").strip().lower()
    return name in {"mặc định", "mac dinh", "default", ""}

def parse_shopee_product_payload(payload: dict, shop_id: str, item_id: str, original_link: str, final_url: str) -> dict:
    product_node = _pick_product_node(payload)
    name = str(
        product_node.get("name")
        or product_node.get("title")
        or (payload.get("data") or {}).get("name")
        or f"Sản phẩm {item_id}"
    ).strip()
    raw_images = product_node.get("images") or []
    images = [_shopee_image_url(image) for image in raw_images if image]
    main_image = _shopee_image_url(product_node.get("image"))
    if main_image and main_image not in images:
        images.insert(0, main_image)
    product = {
        "original_link": original_link,
        "url": final_url,
        "shop_id": str(product_node.get("shopid") or product_node.get("shop_id") or shop_id),
        "item_id": str(product_node.get("itemid") or product_node.get("item_id") or item_id),
        "name": name,
        "image": main_image or (images[0] if images else ""),
        "images": images,
        "tier_variations": product_node.get("tier_variations") or product_node.get("tier_variation") or [],
        "models": extract_product_models(product_node),
    }
    return product

def make_shopee_preview_product(
    shop_id: str,
    item_id: str,
    original_link: str,
    final_url: str,
    preview_meta: Optional[dict] = None,
    warning: str = "",
) -> dict:
    preview_meta = preview_meta or {}
    name = clean_shopee_preview_title(preview_meta.get("title") or "") or f"Sản phẩm {item_id}"
    return {
        "original_link": original_link,
        "url": final_url or original_link,
        "shop_id": str(shop_id),
        "item_id": str(item_id),
        "name": name,
        "image": preview_meta.get("image") or "",
        "models": [{"index": 0, "name": "Mặc định", "button_name": "Mặc định", "model_id": None, "stock": None}],
        "scan_warning": warning,
    }

async def update_global_cookie_from_browser_cookie(cookie_doc: Optional[dict], browser_cookie: str) -> None:
    if not cookie_doc or not browser_cookie or not is_shopee_session_cookie(browser_cookie):
        return
    old_cookie = str(cookie_doc.get("cookie") or "")
    old_missing = missing_shopee_scan_cookie_keys(old_cookie)
    new_missing = missing_shopee_scan_cookie_keys(browser_cookie)
    if browser_cookie == old_cookie or len(new_missing) > len(old_missing):
        return
    spc_f_value = get_cookie_value(browser_cookie, "SPC_F") or ""
    update_fields = {
        "cookie": browser_cookie,
        "cookie_f": f"SPC_F={spc_f_value}" if spc_f_value else str(cookie_doc.get("cookie_f") or ""),
        "hydrated_at": datetime.now(VN_TZ),
        "cookie_hydration_version": 2,
    }
    await settings_col.update_one({"_id": SHOPEE_GLOBAL_COOKIE_SETTING_ID}, {"$set": update_fields})
    SHOPEE_CHECK_BROWSER_COOKIE_CACHE.clear()

async def scan_shopee_product_from_link(user_id: int, raw_url: str) -> Tuple[bool, Any]:
    preview_meta: dict = {}
    product_ref = parse_shopee_product_ref_from_url(raw_url)
    final_url = raw_url
    if not product_ref.get("shop_id") or not product_ref.get("item_id"):
        final_url = await resolve_shopee_product_url(raw_url)
        product_ref = parse_shopee_product_ref_from_url(final_url)
    shop_id = product_ref.get("shop_id")
    item_id = product_ref.get("item_id")
    preferred_shop_id = product_ref.get("preferred_shop_id") or shop_id
    preferred_item_id = product_ref.get("preferred_item_id") or item_id
    if not shop_id or not item_id:
        return False, "Không tách được shop_id/item_id từ link này."
    scan_urls: List[str] = []
    product_url = f"https://shopee.vn/product/{shop_id}/{item_id}"
    for url in (final_url, product_url, raw_url):
        value = str(url or "").strip()
        if value.startswith("http") and value not in scan_urls:
            scan_urls.append(value)
    if preferred_shop_id and preferred_item_id and (str(preferred_shop_id), str(preferred_item_id)) != (str(shop_id), str(item_id)):
        preferred_url = f"https://shopee.vn/product/{preferred_shop_id}/{preferred_item_id}"
        if preferred_url not in scan_urls:
            scan_urls.append(preferred_url)

    try:
        cookie_doc = await asyncio.wait_for(get_global_shopee_cookie_doc(include_expired=True), timeout=6.0)
    except asyncio.TimeoutError:
        cookie_doc = None
    if not cookie_doc:
        if preview_meta.get("title"):
            return True, make_shopee_preview_product(
                shop_id,
                item_id,
                raw_url,
                final_url,
                preview_meta,
                "Chưa có cookie Shopee hợp lệ, bot dùng dữ liệu preview của link.",
            )
        return False, "ADMIN_COOKIE_MISSING"
    cookie = str(cookie_doc.get("cookie") or "")

    browser_ok, browser_payload = await fetch_shopee_product_detail_via_browser(
        shop_id,
        item_id,
        final_url or product_url,
        cookie,
        preferred_shop_id,
        preferred_item_id,
        scan_urls,
    )
    browser_cookie = ""
    if isinstance(browser_payload, dict):
        browser_cookie = str(browser_payload.get("_browser_cookie_string") or browser_payload.get("browser_cookie") or "")
        await update_global_cookie_from_browser_cookie(cookie_doc, browser_cookie)
    if browser_ok:
        browser_product = parse_shopee_product_payload(browser_payload, shop_id, item_id, raw_url, final_url or product_url)
        if not product_has_only_default_model(browser_product):
            return True, browser_product

    if not preview_meta:
        preview_meta = await fetch_shopee_preview_meta(raw_url, final_url)
    if preview_meta.get("title"):
        scan_reason = format_shopee_scan_error(browser_payload)
        return True, make_shopee_preview_product(
            shop_id,
            item_id,
            raw_url,
            final_url,
            preview_meta,
            f"Chưa lấy được phân loại trực tiếp từ trang Shopee. {scan_reason}",
        )
    return False, browser_payload

def short_button_text(text: str, limit: int = 58) -> str:
    value = str(text or "").strip()
    return value if len(value) <= limit else value[:limit - 3].rstrip() + "..."

def product_model_keyboard(product: dict, user_id: int) -> InlineKeyboardMarkup:
    rows = []
    for idx, model in enumerate(product.get("models") or []):
        if not variant_is_available(model):
            continue
        stock = model.get("stock")
        model_label = str(model.get("name") or f"Phân loại {idx + 1}")
        if stock is not None:
            model_label = f"{short_button_text(model_label, 36)} • còn {stock}"
        rows.append([
            InlineKeyboardButton(
                short_button_text(model_label),
                callback_data=f"pick_model_{idx}",
            )
        ])
    rows.append([InlineKeyboardButton("  Hủy form", callback_data=f"cancel_order_{user_id}")])
    return InlineKeyboardMarkup(rows)

def product_cancel_keyboard(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("  Hủy form", callback_data=f"cancel_order_{user_id}")]])

def _variant_option_name(option: Any) -> str:
    if isinstance(option, dict):
        return str(option.get("ten") or option.get("name") or option.get("option") or option.get("value") or "").strip()
    return str(option or "").strip()

def _unique_texts(values: List[Any]) -> List[str]:
    result: List[str] = []
    seen = set()
    for value in values or []:
        text = str(value or "").strip()
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
    return result

def normalize_variants_api_product(data: dict, raw_url: str, fallback_index: int = 1) -> dict:
    final_url = str(data.get("link_san_pham") or data.get("final_url") or raw_url).strip()
    product_ref = parse_shopee_product_ref_from_url(final_url) or {}
    if not product_ref.get("shop_id") or not product_ref.get("item_id"):
        product_ref = parse_shopee_product_ref_from_url(raw_url) or {}

    variants: List[dict] = []
    raw_variants = data.get("phan_loai") if isinstance(data.get("phan_loai"), list) else []
    for idx, raw_variant in enumerate(raw_variants):
        if not isinstance(raw_variant, dict):
            continue
        raw_choices = raw_variant.get("lua_chon") if isinstance(raw_variant.get("lua_chon"), list) else []
        choices = []
        for choice in raw_choices:
            choice_name = _variant_option_name(choice)
            if choice_name:
                choices.append(choice_name)
        variant_name = str(raw_variant.get("ten") or "").strip()
        if not variant_name and choices:
            variant_name = ", ".join(choices)
        if not variant_name:
            variant_name = f"Phân loại {idx + 1}"
        if not choices:
            choices = [variant_name]
        raw_stock = raw_variant.get("ton_kho")
        if raw_stock is None:
            raw_stock = raw_variant.get("so_luong_con_lai")
        try:
            stock = max(0, int(raw_stock)) if raw_stock is not None else None
        except (TypeError, ValueError):
            stock = None
        in_stock = raw_variant.get("con_hang")
        if not isinstance(in_stock, bool):
            in_stock = stock != 0
        try:
            price = max(0, int(raw_variant.get("gia"))) if raw_variant.get("gia") is not None else None
        except (TypeError, ValueError):
            price = None
        try:
            price_before_discount = max(0, int(raw_variant.get("gia_truoc_giam"))) if raw_variant.get("gia_truoc_giam") is not None else None
        except (TypeError, ValueError):
            price_before_discount = None
        tier_indexes = model.get("tier_indexes") or []
        tier_variations = normalized.get("tier_variations") or []
        choices = []
        for tier_idx, option_idx in enumerate(tier_indexes):
            options = tier_variations[tier_idx].get("options") if tier_idx < len(tier_variations) else []
            if isinstance(options, list) and 0 <= int(option_idx) < len(options):
                choices.append(_tier_option_text(options[int(option_idx)]))
        variants.append({
            "index": idx,
            "name": variant_name,
            "button_name": f"{variant_name} (còn {stock})" if stock is not None else variant_name,
            "choices": choices,
            "model_id": str(raw_variant.get("model_id") or "").strip() or None,
            "stock": stock,
            "in_stock": in_stock,
            "price": price,
            "price_before_discount": price_before_discount,
        })

    variant_groups: List[dict] = []
    raw_groups = data.get("nhom_phan_loai") if isinstance(data.get("nhom_phan_loai"), list) else []
    for idx, raw_group in enumerate(raw_groups):
        if not isinstance(raw_group, dict):
            continue
        raw_options = raw_group.get("lua_chon") if isinstance(raw_group.get("lua_chon"), list) else []
        options = _unique_texts([_variant_option_name(option) for option in raw_options])
        if options:
            variant_groups.append({
                "index": idx,
                "name": str(raw_group.get("ten") or f"Phân loại {idx + 1}").strip(),
                "options": options,
            })

    if not variant_groups and variants:
        max_choice_count = max((len(variant.get("choices") or []) for variant in variants), default=1)
        for level in range(max_choice_count):
            options = _unique_texts([
                (variant.get("choices") or [])[level]
                for variant in variants
                if len(variant.get("choices") or []) > level
            ])
            if options:
                variant_groups.append({
                    "index": level,
                    "name": "Phân loại" if max_choice_count == 1 else f"Phân loại {level + 1}",
                    "options": options,
                })

    name = str(data.get("ten_san_pham") or f"Link {fallback_index}").strip()
    return {
        "original_link": raw_url,
        "url": final_url or raw_url,
        "product_name": name,
        "name": name,
        "shop_id": product_ref.get("shop_id"),
        "item_id": product_ref.get("item_id"),
        "models": variants,
        "variants": variants,
        "variant_groups": variant_groups,
        "variant_source": "shopee_direct",
        "raw_variant_total": data.get("tong_so_phan_loai", len(variants)),
        "price_min": data.get("gia_thap_nhat"),
        "price_max": data.get("gia_cao_nhat"),
        "total_stock": data.get("ton_kho", data.get("tong_so_luong_con_lai")),
        "currency": data.get("don_vi_tien") or "VND",
    }

async def fetch_variants_api_product(raw_url: str, fallback_index: int = 1) -> Tuple[bool, Any]:
    ok, payload = await scan_shopee_product_from_link(0, raw_url)
    if ok and isinstance(payload, dict):
        return True, normalize_scanned_order_product(payload, raw_url, fallback_index)
    return False, payload or "Chrome nội bộ không lấy được dữ liệu sản phẩm"

async def fetch_variants_api_products_bulk(links: List[str]) -> List[Tuple[bool, Any]]:
    results: List[Tuple[bool, Any]] = []
    for index, link in enumerate(links, 1):
        try:
            ok, payload = await scan_shopee_product_from_link(0, link)
            if ok and isinstance(payload, dict):
                results.append((True, normalize_scanned_order_product(payload, link, index)))
            else:
                results.append((False, payload))
        except Exception as exc:
            logger.warning("Lỗi quét sản phẩm nội bộ %s/%s: %s", index, len(links), exc)
            results.append((False, str(exc)))
    return results

def normalize_scanned_order_product(product: dict, raw_url: str, fallback_index: int = 1) -> dict:
    normalized = dict(product or {})
    name = str(normalized.get("product_name") or normalized.get("name") or f"Link {fallback_index}").strip()
    normalized["original_link"] = raw_url
    normalized["url"] = str(normalized.get("url") or raw_url)
    normalized["product_name"] = name
    normalized["name"] = name

    models = normalized.get("models") if isinstance(normalized.get("models"), list) else []
    variants: List[dict] = []
    for idx, model in enumerate(models):
        if not isinstance(model, dict):
            continue
        model_name = str(model.get("name") or model.get("button_name") or "").strip()
        is_default_model = model_name.casefold() in {"mặc định", "mac dinh", "default"}
        if not model_name or (is_default_model and model.get("price") is None and model.get("stock") is None):
            continue
        tier_indexes = model.get("tier_indexes") or []
        tier_variations = normalized.get("tier_variations") or []
        choices = []
        for tier_idx, option_idx in enumerate(tier_indexes):
            options = tier_variations[tier_idx].get("options") if tier_idx < len(tier_variations) else []
            if isinstance(options, list) and 0 <= int(option_idx) < len(options):
                choices.append(_tier_option_text(options[int(option_idx)]))
        variants.append({
            "index": idx,
            "name": model_name,
            "button_name": model.get("button_name") or model_name,
            "choices": choices or [model_name],
            "model_id": model.get("model_id"),
            "stock": model.get("stock"),
            "in_stock": model.get("in_stock", model.get("stock") != 0),
            "price": model.get("price"),
            "price_before_discount": model.get("price_before_discount"),
            "tier_indexes": tier_indexes,
        })
    normalized["variants"] = variants
    tier_variations = normalized.get("tier_variations") or []
    normalized["variant_groups"] = [
        {
            "index": idx,
            "name": str(group.get("name") or f"Phân loại {idx + 1}"),
            "options": [_tier_option_text(option) for option in group.get("options") or []],
        }
        for idx, group in enumerate(tier_variations)
        if isinstance(group, dict)
    ] or ([{
        "index": 0,
        "name": "Phân loại",
        "options": [variant["name"] for variant in variants],
    }] if variants else [])
    normalized["variant_source"] = normalized.get("variant_source") or "shopee_direct"
    return normalized

async def fetch_order_product_from_link(user_id: int, raw_url: str, fallback_index: int = 1) -> Tuple[bool, Any]:
    ok, payload = await scan_shopee_product_from_link(user_id, raw_url)
    if ok and isinstance(payload, dict):
        return True, normalize_scanned_order_product(payload, raw_url, fallback_index)
    return False, payload or "Chrome nội bộ không lấy được dữ liệu sản phẩm"

def make_manual_order_product(raw_url: str, idx: int, warning: str = "") -> dict:
    return {
        "original_link": raw_url,
        "url": raw_url,
        "product_name": f"Link {idx}",
        "name": f"Link {idx}",
        "shop_id": None,
        "item_id": None,
        "models": [],
        "variants": [],
        "variant_groups": [],
        "scan_warning": warning,
    }

def option_button_rows(
    options: List[str],
    callback_prefix: str,
    max_label: int = 42,
    button_labels: Optional[List[str]] = None,
) -> List[List[InlineKeyboardButton]]:
    rows: List[List[InlineKeyboardButton]] = []
    current_row: List[InlineKeyboardButton] = []
    for idx, option in enumerate(options):
        raw_label = button_labels[idx] if button_labels and idx < len(button_labels) else option
        label = short_button_text(raw_label, max_label)
        button = InlineKeyboardButton(label, callback_data=f"{callback_prefix}_{idx}")
        if len(label) > 24:
            if current_row:
                rows.append(current_row)
                current_row = []
            rows.append([button])
            continue
        current_row.append(button)
        if len(current_row) == 2:
            rows.append(current_row)
            current_row = []
    if current_row:
        rows.append(current_row)
    return rows

def product_variant_matches(product: dict, selected_choices: List[str]) -> List[dict]:
    matches: List[dict] = []
    for variant in product.get("variants") or []:
        choices = variant.get("choices") or []
        if len(choices) < len(selected_choices):
            continue
        if all(str(choices[idx]) == str(choice) for idx, choice in enumerate(selected_choices)):
            matches.append(variant)
    return matches

def variant_is_available(variant: dict) -> bool:
    if variant.get("in_stock") is False:
        return False
    stock = variant.get("stock")
    if stock is None:
        return True
    try:
        return int(stock) > 0
    except (TypeError, ValueError):
        return True

def product_has_available_variants(product: dict) -> bool:
    variants = product.get("variants") or []
    return bool(variants) and any(variant_is_available(variant) for variant in variants)

def product_variant_options(product: dict, step: int) -> List[str]:
    selected_choices = product.get("selected_variant_choices") or []
    matches = [
        variant
        for variant in product_variant_matches(product, selected_choices)
        if variant_is_available(variant)
    ]
    available = _unique_texts([
        (variant.get("choices") or [])[step]
        for variant in matches
        if len(variant.get("choices") or []) > step
    ])
    groups = product.get("variant_groups") or []
    if step < len(groups):
        group_order = groups[step].get("options") or []
        ordered = [option for option in group_order if option in available]
        extras = [option for option in available if option not in ordered]
        return ordered + extras
    return available

def product_variant_option_stock(product: dict, step: int, option: str) -> Optional[int]:
    selected_choices = list(product.get("selected_variant_choices") or [])
    if step != len(selected_choices):
        return None
    matches = [
        variant
        for variant in product_variant_matches(product, selected_choices + [option])
        if variant_is_available(variant)
    ]
    if not matches:
        return 0
    stocks = [variant.get("stock") for variant in matches]
    if any(stock is None for stock in stocks):
        return None
    try:
        return sum(max(0, int(stock)) for stock in stocks)
    except (TypeError, ValueError):
        return None

def product_variant_button_labels(product: dict, step: int, options: List[str]) -> List[str]:
    labels: List[str] = []
    for option in options:
        stock = product_variant_option_stock(product, step, option)
        if stock is None:
            labels.append(option)
            continue
        suffix = f" • còn {stock}"
        labels.append(f"{short_button_text(option, max(8, 42 - len(suffix)))}{suffix}")
    return labels

def current_variant_group_name(product: dict, step: int) -> str:
    groups = product.get("variant_groups") or []
    if step < len(groups):
        return str(groups[step].get("name") or f"Phân loại {step + 1}").strip()
    return f"Phân loại {step + 1}"

def selected_variant_label(product: dict) -> str:
    choices = product.get("selected_variant_choices") or []
    if choices:
        return " / ".join(str(choice) for choice in choices)
    return ""

def find_selected_variant(product: dict) -> Optional[dict]:
    selected_choices = product.get("selected_variant_choices") or []
    if not selected_choices:
        return None
    matches = [
        variant
        for variant in product_variant_matches(product, selected_choices)
        if variant_is_available(variant)
    ]
    exact_matches = [
        variant for variant in matches
        if len(variant.get("choices") or []) == len(selected_choices) and variant_is_available(variant)
    ]
    if exact_matches:
        return exact_matches[0]
    return matches[0] if len(matches) == 1 else None

def find_product_variant_by_text(product: dict, text: str) -> Optional[dict]:
    wanted = str(text or "").strip().casefold()
    if not wanted:
        return None
    for variant in product.get("variants") or []:
        candidates = [
            variant.get("name"),
            " / ".join(str(choice) for choice in variant.get("choices") or []),
            ", ".join(str(choice) for choice in variant.get("choices") or []),
        ]
        if wanted in {str(candidate or "").strip().casefold() for candidate in candidates}:
            return variant
    return None

def apply_selected_product_variant(product: dict, variant: Optional[dict] = None) -> None:
    if variant:
        model_name = str(variant.get("name") or ", ".join(variant.get("choices") or []) or "Mặc định")
        product["selected_model_name"] = model_name
        product["selected_model_id"] = variant.get("model_id")
        product["selected_model_index"] = variant.get("index", 0)
        product["selected_variant_choices"] = variant.get("choices") or product.get("selected_variant_choices") or []
        product["selected_stock"] = variant.get("stock")
        product["selected_unit_price"] = variant.get("price")
        product["selected_price_before_discount"] = variant.get("price_before_discount")
        product["selected_tier_indexes"] = variant.get("tier_indexes") or []
        return

    label = selected_variant_label(product) or "Mặc định"
    product["selected_model_name"] = label
    product["selected_model_id"] = None
    product["selected_model_index"] = 0
    product["selected_stock"] = None
    product["selected_unit_price"] = None
    product["selected_price_before_discount"] = None
    product["selected_tier_indexes"] = []

async def refresh_selected_variation_pricing(product: dict, quantity: int = 1) -> bool:
    shop_id = str(product.get("shop_id") or "")
    item_id = str(product.get("item_id") or "")
    tier_indexes = product.get("selected_tier_indexes") or []
    if not shop_id or not item_id or not tier_indexes:
        return False
    try:
        cookie_doc = await get_global_shopee_cookie_doc(include_expired=True)
        cookie = str((cookie_doc or {}).get("cookie") or "")
        if not cookie:
            return False
        from shopee_product_pc import select_product_variation

        payload = await select_product_variation(
            shop_id,
            item_id,
            {str(idx): int(value) for idx, value in enumerate(tier_indexes)},
            max(1, int(quantity)),
            normalize_browser_cookie_string(cookie),
            find_local_chrome_path(),
        )
        data = payload.get("data") or {}
        product_price = data.get("product_price") or {}
        selected = data.get("selected_variation") or {}
        price = _deep_shopee_price(product_price.get("price"))
        price_before = _deep_shopee_price(product_price.get("price_before_discount"))
        stock = data.get("stock")
        if stock is None:
            stock = selected.get("max_quantity")
        if price is not None:
            product["selected_unit_price"] = price
        if price_before is not None:
            product["selected_price_before_discount"] = price_before
        if stock is not None:
            product["selected_stock"] = max(0, int(stock))
        product["variation_price_source"] = "select_variation_pc"
        return price is not None
    except Exception as exc:
        logger.warning("Không cập nhật được giá phân loại qua select_variation_pc: %s", exc)
        return False

def empty_discount_rule() -> dict:
    return {"type": "none", "raw": "0"}

def _parse_discount_amount_token(token: str) -> Optional[int]:
    value = str(token or "").strip().lower()
    if not value:
        return None
    is_vnd = "đ" in value or "vnd" in value
    value = value.replace("vnd", "").replace("đ", "").replace("k", "").strip()
    value = re.sub(r"[.,\s]", "", value)
    if not value.isdigit():
        return None
    amount = int(value)
    return amount if is_vnd else amount * 1000

def parse_discount_rule(raw_value: Any) -> Tuple[Optional[dict], str]:
    if isinstance(raw_value, dict):
        rule_type = str(raw_value.get("type") or "none").strip().lower()
        if rule_type == "fixed":
            try:
                amount = max(0, int(raw_value.get("amount") or 0))
            except (TypeError, ValueError):
                return None, "Số tiền giảm cố định không hợp lệ"
            return {"type": "fixed" if amount else "none", "amount": amount, "raw": str(raw_value.get("raw") or "")}, ""
        if rule_type == "percent":
            try:
                percent = float(raw_value.get("percent") or 0)
                max_amount = max(0, int(raw_value.get("max_amount") or 0))
            except (TypeError, ValueError):
                return None, "Phần trăm giảm không hợp lệ"
            if percent <= 0 or percent > 100:
                return None, "Phần trăm giảm phải lớn hơn 0 và không vượt quá 100%"
            return {
                "type": "percent",
                "percent": percent,
                "max_amount": max_amount,
                "raw": str(raw_value.get("raw") or ""),
            }, ""
        return empty_discount_rule(), ""

    raw = str(raw_value or "").strip()
    if not raw or raw in {"0", "0k", "0đ", "0 vnd"}:
        return empty_discount_rule(), ""

    percent_match = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*%\s*(.*?)\s*", raw)
    if percent_match:
        try:
            percent = float(percent_match.group(1).replace(",", "."))
        except ValueError:
            return None, "Phần trăm giảm không hợp lệ"
        if percent <= 0 or percent > 100:
            return None, "Phần trăm giảm phải lớn hơn 0 và không vượt quá 100%"
        cap_token = percent_match.group(2).strip()
        max_amount = _parse_discount_amount_token(cap_token) if cap_token else 0
        if cap_token and max_amount is None:
            return None, "Mức giảm tối đa không hợp lệ"
        return {
            "type": "percent",
            "percent": percent,
            "max_amount": max_amount or 0,
            "raw": raw,
        }, ""

    amount = _parse_discount_amount_token(raw)
    if amount is None:
        return None, "Mã giảm không hợp lệ. Dùng dạng 100, 35% hoặc 35% 300"
    return {"type": "fixed" if amount else "none", "amount": amount, "raw": raw}, ""

def normalize_discount_rule(raw_value: Any) -> dict:
    rule, _ = parse_discount_rule(raw_value)
    return rule or empty_discount_rule()

def infer_discount_rule_from_product(product: dict) -> dict:
    if product.get("discount_rule") is not None:
        return normalize_discount_rule(product.get("discount_rule"))
    product_name = str(product.get("name") or "")
    match = re.search(r"\bm[aã]\s*(\d+)\s*k\b", product_name, flags=re.I)
    if match:
        return {
            "type": "fixed",
            "amount": int(match.group(1)) * 1000,
            "raw": match.group(1),
            "inferred_from_name": True,
        }
    return empty_discount_rule()

def format_discount_rule(rule_value: Any) -> str:
    rule = normalize_discount_rule(rule_value)
    if rule.get("type") == "fixed":
        return f"Giảm {int(rule.get('amount') or 0):,}đ"
    if rule.get("type") == "percent":
        percent = float(rule.get("percent") or 0)
        percent_text = f"{percent:g}%"
        max_amount = int(rule.get("max_amount") or 0)
        return f"Giảm {percent_text}, tối đa {max_amount:,}đ" if max_amount else f"Giảm {percent_text}"
    return "Không giảm"

def calculate_discount_amount(subtotal: int, rule_value: Any) -> int:
    subtotal = max(0, int(subtotal or 0))
    rule = normalize_discount_rule(rule_value)
    if rule.get("type") == "fixed":
        return min(subtotal, max(0, int(rule.get("amount") or 0)))
    if rule.get("type") == "percent":
        discount = int(subtotal * float(rule.get("percent") or 0) / 100)
        max_amount = max(0, int(rule.get("max_amount") or 0))
        if max_amount:
            discount = min(discount, max_amount)
        return min(subtotal, max(0, discount))
    return 0

def apply_product_discount_pricing(product: dict, quantity: Optional[int] = None) -> None:
    if quantity is None:
        quantity = int(product.get("quantity") or 1)
    quantity = max(1, int(quantity))
    unit_price = product.get("selected_unit_price")
    if unit_price is None:
        product["quantity"] = quantity
        product.pop("subtotal", None)
        product.pop("discount_amount", None)
        product.pop("cod_amount", None)
        return
    unit_price = max(0, int(unit_price))
    subtotal = unit_price * quantity
    rule = normalize_discount_rule(product.get("discount_rule"))
    discount_amount = calculate_discount_amount(subtotal, rule)
    product.update({
        "quantity": quantity,
        "selected_unit_price": unit_price,
        "subtotal": subtotal,
        "discount_rule": rule,
        "discount_amount": discount_amount,
        "cod_amount": max(0, subtotal - discount_amount),
    })

def product_pricing_text(product: dict, quantity: Optional[int] = None, include_cod: bool = True) -> str:
    if quantity is not None:
        apply_product_discount_pricing(product, quantity)
    unit_price = product.get("selected_unit_price")
    if unit_price is None:
        return ""
    quantity_value = max(1, int(product.get("quantity") or quantity or 1))
    stock = product.get("selected_stock")
    stock_line = f"\n{H_BOX} Còn lại: <b>{int(stock):,} sản phẩm</b>" if stock is not None else ""
    subtotal = int(product.get("subtotal") or int(unit_price) * quantity_value)
    discount_amount = int(product.get("discount_amount") or 0)
    cod_amount = int(product.get("cod_amount") if product.get("cod_amount") is not None else subtotal - discount_amount)
    discount_line = ""
    if normalize_discount_rule(product.get("discount_rule")).get("type") != "none":
        voucher_name = str(product.get("discount_name") or "").strip()
        voucher_prefix = f"{html.escape(voucher_name)} - " if voucher_name else ""
        discount_line = (
            f"\n{H_FLY_MONEY} {voucher_prefix}{html.escape(format_discount_rule(product.get('discount_rule')))}: "
            f"<b>-{discount_amount:,}đ</b>"
        )
    subtotal_line = f"\n{H_MONEY} Thành tiền: <b>{subtotal:,}đ</b>" if quantity_value > 1 else ""
    cod_line = f"\n{H_MONEY} Tiền COD phải trả: <b>{cod_amount:,}đ</b>" if include_cod else ""
    return (
        f"\n{H_MONEY} Giá phân loại: <b>{int(unit_price):,}đ</b>"
        f"{stock_line}{subtotal_line}{discount_line}"
        f"{cod_line}"
    )

def product_quantity_keyboard(user_id: int, max_quantity: Optional[int] = None) -> InlineKeyboardMarkup:
    quick_buttons = [
        InlineKeyboardButton(str(qty), callback_data=f"oq_{qty}")
        for qty in ORDER_QUICK_QTY_OPTIONS
        if qty <= ORDER_MAX_QTY_PER_ITEM and (max_quantity is None or qty <= max_quantity)
    ]
    rows = []
    if quick_buttons:
        rows.append(quick_buttons)
    rows.append([InlineKeyboardButton("Số khác", callback_data="oq_other")])
    rows.append([InlineKeyboardButton("  Hủy form", callback_data=f"cancel_order_{user_id}")])
    return InlineKeyboardMarkup(rows)

def is_product_id_url(url: str) -> bool:
    return bool(re.search(r"/product/\d+/\d+|(?:^|[./_-])i\.\d+\.\d+", str(url or ""), flags=re.I))

def compact_product_url(primary_url: str, fallback_url: str = "") -> str:
    primary = str(primary_url or "").strip()
    fallback = str(fallback_url or "").strip()
    if primary and not is_product_id_url(primary):
        return primary
    if fallback and not is_product_id_url(fallback):
        return fallback
    return primary or fallback

def order_item_display_url(item: dict) -> str:
    return compact_product_url(item.get("original_link") or "", item.get("link") or item.get("resolved_link") or "")

def product_display_url(product: dict) -> str:
    return compact_product_url(product.get("original_link") or "", product.get("url") or "")

def compact_product_link_html(url: str, label: str = "Mở link") -> str:
    value = str(url or "").strip()
    escaped_url = html.escape(value, quote=True)
    if not value:
        return html.escape(label)
    if is_product_id_url(value):
        return f"<a href=\"{escaped_url}\">{html.escape(label)}</a>"
    return f"<a href=\"{escaped_url}\">{html.escape(value)}</a>"

def build_order_products_summary(products: List[dict]) -> str:
    lines = []
    total_subtotal = 0
    total_discount = 0
    total_cod = 0
    priced_count = 0
    for idx, product in enumerate(products, 1):
        apply_product_discount_pricing(product, int(product.get("quantity") or 1))
        product_name = html.escape(str(product.get("product_name") or product.get("name") or f"Link {idx}"))
        model_name = html.escape(str(product.get("selected_model_name") or "Mặc định"))
        quantity = html.escape(str(product.get("quantity") or 1))
        url = html.escape(product_display_url(product), quote=True)
        lines.append(
            f"{H_LINK} <a href=\"{url}\">Link {idx}</a>\n"
            f"{H_CART} SP: <b>{product_name}</b>\n"
            f"{H_TAG} Loại: <b>{model_name}</b>\n"
            f"{H_BOX} Số lượng: <b>{quantity}</b>"
            f"{product_pricing_text(product)}"
        )
        if product.get("selected_unit_price") is not None:
            priced_count += 1
            total_subtotal += int(product.get("subtotal") or 0)
            total_discount += int(product.get("discount_amount") or 0)
            total_cod += int(product.get("cod_amount") or 0)
    if priced_count:
        lines.append(
            f"{H_MONEY} <b>TỔNG TIỀN SẢN PHẨM: {total_subtotal:,}đ</b>\n"
            f"{H_FLY_MONEY} <b>TỔNG TIỀN GIẢM: -{total_discount:,}đ</b>\n"
            f"{H_MONEY} <b>TỔNG COD ĐƠN HÀNG: {total_cod:,}đ</b>"
        )
    return "\n\n".join(lines)

def build_admin_items_text(items: List[dict]) -> str:
    lines = []
    for idx, item in enumerate(items, 1):
        link_html = compact_product_link_html(order_item_display_url(item))
        parts = [f"{H_LINK} Link {idx}: {link_html}"]
        meta = build_item_product_meta(item)
        if meta:
            parts.append(meta)
        lines.append("\n".join(parts))
    return "\n\n".join(lines)

def build_order_items_summary(items: List[dict]) -> str:
    lines = []
    for idx, item in enumerate(items, 1):
        item_url = html.escape(order_item_display_url(item), quote=True)
        meta = build_item_product_meta(item)
        if item_url:
            header = f"{H_LINK} <a href=\"{item_url}\">Link {idx}</a>"
        else:
            header = f"{H_LINK} Link {idx}"
        lines.append(f"{header}\n{meta}" if meta else header)
    return "\n\n".join(lines)

def build_item_product_meta(item: dict, include_cod: bool = True) -> str:
    parts = []
    if item.get("product_name"):
        parts.append(f"{H_CART} SP: <b>{html.escape(str(item.get('product_name')))}</b>")
    if item.get("model_name"):
        parts.append(f"{H_TAG} Loại: <b>{html.escape(str(item.get('model_name')))}</b>")
    if item.get("quantity"):
        parts.append(f"{H_BOX} SL: <b>{html.escape(str(item.get('quantity')))}</b>")
    unit_price = item.get("unit_price")
    if unit_price is not None:
        parts.append(f"{H_MONEY} Giá phân loại: <b>{int(unit_price):,}đ</b>")
    if item.get("discount_amount"):
        voucher_name = str(item.get("discount_name") or "").strip()
        voucher_prefix = f"{html.escape(voucher_name)} - " if voucher_name else ""
        parts.append(
            f"{H_FLY_MONEY} {voucher_prefix}{html.escape(format_discount_rule(item.get('discount_rule')))}: "
            f"<b>-{int(item.get('discount_amount') or 0):,}đ</b>"
        )
    cod_amount = item.get("cod_amount")
    if include_cod and cod_amount is not None:
        parts.append(f"{H_MONEY} Tiền COD phải trả: <b>{int(cod_amount):,}đ</b>")
    return "\n".join(parts)

def extract_account_display_name(acc_data: str) -> str:
    first_line = next((line.strip() for line in str(acc_data or "").splitlines() if line.strip()), "")
    if not first_line:
        return "N/A"
    for separator in ("|", ":", ";", ","):
        if separator in first_line:
            return first_line.split(separator, 1)[0].strip() or first_line
    return first_line.split()[0].strip() if first_line.split() else first_line

def build_user_message_reference(user_id: Any, chat_id: Any = None, message_id: Any = None) -> str:
    try:
        chat_int = int(chat_id) if chat_id is not None else 0
    except Exception:
        chat_int = 0
    if chat_int < -1000000000000 and message_id:
        internal_id = str(abs(chat_int))[3:]
        return f"https://t.me/c/{internal_id}/{message_id}"
    return f"tg://user?id={user_id}"

def account_search_text(account: dict) -> str:
    return "\n".join(
        str(account.get(key) or "")
        for key in ("name", "acc_data", "email_data", "raw", "data")
    ).lower()

def find_matching_delivered_accounts(order: dict, keyword: str) -> List[dict]:
    needle = str(keyword or "").strip().lower()
    if not needle:
        return []

    matches: List[dict] = []
    for account in order.get("delivered_accounts") or []:
        if isinstance(account, dict) and needle in account_search_text(account):
            matches.append(account)
    if matches:
        return matches

    content = str(order.get("delivered_file_content") or "").lower()
    if needle and needle in content:
        return [{"name": keyword, "raw": "Tìm thấy trong nội dung file đã lưu"}]
    return []

async def admin_search_account_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_chat.type != "private" or not is_main_admin(update.effective_user.id):
        await update.message.reply_text(f"{H_WARN} Chỉ admin chính được tìm tài khoản đã gửi.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    await update.message.reply_text(
        f"{H_SEARCH} <b>TÌM TÀI KHOẢN ĐÃ GỬI</b>\n\n"
        f"{H_ARROW} Gửi tên tài khoản, username, email hoặc một đoạn trong file đã giao cho khách:",
        parse_mode=ParseMode.HTML
    )
    return States.ADMIN_SEARCH_ACCOUNT

async def admin_search_account_process(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_chat.type != "private" or not is_main_admin(update.effective_user.id):
        return ConversationHandler.END

    keyword = update.message.text.strip()
    if len(keyword) < 2:
        await update.message.reply_text(f"{H_WARN} Từ khóa quá ngắn. Nhập ít nhất 2 ký tự:", parse_mode=ParseMode.HTML)
        return States.ADMIN_SEARCH_ACCOUNT

    msg = await update.message.reply_text(f"{H_WAIT} Đang lục soát các file tài khoản đã gửi...", parse_mode=ParseMode.HTML)
    regex = {"$regex": re.escape(keyword), "$options": "i"}
    query = {
        "type": ProductType.ACC,
        "$or": [
            {"delivered_accounts.name": regex},
            {"delivered_accounts.acc_data": regex},
            {"delivered_accounts.email_data": regex},
            {"delivered_accounts.raw": regex},
            {"delivered_file_content": regex},
        ],
    }
    orders = await orders_col.find(query).sort("delivered_at", -1).limit(20).to_list(20)

    if not orders:
        await msg.edit_text(
            f"{H_WARN} <b>CHƯA TÌM THẤY</b>\n\n"
            f"Không có file đã lưu nào chứa: <code>{html.escape(keyword)}</code>\n"
            f"<i>Lưu ý: bot chỉ tìm được các file được giao sau khi chức năng lưu lịch sử này được bật.</i>",
            parse_mode=ParseMode.HTML
        )
        return ConversationHandler.END

    lines = [
        f"{H_TICK} <b>ĐÃ TÌM THẤY {len(orders)} ĐƠN</b>",
        f"{H_SEARCH} Từ khóa: <code>{html.escape(keyword)}</code>",
        "",
    ]
    for idx, order in enumerate(orders, 1):
        matches = find_matching_delivered_accounts(order, keyword)
        match_names = []
        for account in matches[:5]:
            name = account.get("name") or extract_account_display_name(account.get("acc_data") or account.get("raw") or "")
            match_names.append(html.escape(str(name or "N/A")))
        if len(matches) > 5:
            match_names.append(f"+{len(matches) - 5} dòng khác")

        user_id = order.get("user_id")
        chat_id = order.get("delivery_chat_id") or order.get("chat_id")
        message_id = order.get("delivery_user_message_id")
        user_link = build_user_message_reference(user_id, chat_id, message_id)
        delivered_at = normalize_vn_datetime(order.get("delivered_at"))
        delivered_text = delivered_at.strftime("%d/%m/%Y %H:%M") if delivered_at else "N/A"

        lines.append(
            f"{idx}. <b>{html.escape(str(order.get('product_name') or 'ACC'))}</b>\n"
            f"{H_TAG} Đơn: <code>{html.escape(str(order.get('order_id') or 'N/A'))}</code>\n"
            f"{H_USER} UID: <code>{html.escape(str(user_id or 'N/A'))}</code> - <a href=\"{user_link}\">mở user</a>\n"
            f"{H_NOTE} File msg_id: <code>{html.escape(str(message_id or 'N/A'))}</code>\n"
            f"{H_TIME} Đã gửi: <code>{delivered_text}</code>\n"
            f"{H_BOX} Khớp: {', '.join(match_names) if match_names else 'Có trong file'}"
        )

    text = "\n\n".join(lines)
    if len(text) > 3900:
        text = text[:3900] + "\n\n... Kết quả còn nữa, hãy nhập từ khóa cụ thể hơn."
    await msg.edit_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    return ConversationHandler.END

async def create_shopee_qr_session(user_id: int) -> Tuple[bool, str, str]:
    try:
        payload = {
            "user_id": user_id,
            "device_name": SHOPEE_QR_DEVICE_NAME,
            "deviceName": SHOPEE_QR_DEVICE_NAME,
            "device": SHOPEE_QR_DEVICE_NAME,
            "browser": "Chrome",
            "os": "Windows",
            "platform": "Windows",
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
            "source": "telegram_bot",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(f"{SHOPEE_QR_API_BASE}/api/qr/create", json=payload)
        if response.status_code != 200:
            return False, f"API error: {response.status_code}", ""
        data = response.json()
        if not data.get("success"):
            return False, data.get("error", "Create QR failed"), ""
        session_id = str(data.get("session_id") or data.get("sid") or "")
        qr_image = str(data.get("qr_image") or data.get("qr") or "").replace("data:image/png;base64,", "")
        if not session_id or not qr_image:
            return False, "QR API trả dữ liệu thiếu session_id/qr_image", ""
        return True, session_id, qr_image
    except Exception as e:
        return False, str(e), ""

async def check_shopee_qr_status(session_id: str) -> Tuple[bool, str, bool, Optional[str], Optional[str]]:
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            response = await client.get(f"{SHOPEE_QR_API_BASE}/api/qr/status/{session_id}")
        if response.status_code != 200:
            return False, f"API_ERROR_{response.status_code}", False, None, None
        data = response.json()
        if not data.get("success"):
            return False, data.get("status", "UNKNOWN"), False, None, None
        return (
            True,
            str(data.get("status", "")),
            bool(data.get("has_token", False)),
            cookie_string_from_qr_response(data) or data.get("cookie_st"),
            data.get("cookie_f"),
        )
    except Exception:
        return False, "CHECK_ERROR", False, None, None

async def get_shopee_qr_cookie(
    session_id: str,
    fallback_cookie_st: Optional[str] = None,
    fallback_cookie_f: Optional[str] = None,
) -> Tuple[bool, str, Optional[str], Optional[dict]]:
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            response = await client.post(f"{SHOPEE_QR_API_BASE}/api/qr/login/{session_id}")
        if response.status_code != 200:
            return False, f"API error: {response.status_code}", None, None
        data = response.json()
        if not data.get("success"):
            return False, data.get("error", "Login failed"), None, None
        cookie_st = cookie_string_from_qr_response(data, fallback_cookie_st, fallback_cookie_f)
        cookie_f = data.get("cookie_f") or data.get("spc_f") or fallback_cookie_f
        if not cookie_st:
            return False, "QR API không trả cookie", None, None
        full_cookie = await hydrate_shopee_cookie(cookie_st, cookie_f)
        spc_f_value = get_cookie_value(full_cookie, "SPC_F") or ""
        user_info = await get_shopee_account_info(full_cookie)
        return True, full_cookie, f"SPC_F={spc_f_value}" if spc_f_value else cookie_f, user_info
    except Exception as e:
        return False, str(e), None, None

def new_qr_callback_token(session_id: str) -> str:
    token = "".join(random.choice(string.ascii_letters + string.digits) for _ in range(16))
    SHOPEE_QR_CALLBACKS[token] = session_id
    return token

def resolve_qr_callback_token(token: str) -> str:
    return SHOPEE_QR_CALLBACKS.get(token, token)

def forget_shopee_qr_session(session_id: str) -> None:
    session = SHOPEE_QR_SESSIONS.pop(session_id, None)
    token = session.get("callback_token") if session else None
    if token:
        SHOPEE_QR_CALLBACKS.pop(token, None)

def shopee_qr_keyboard(callback_token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("  Kiểm tra QR", callback_data=f"shopee_qr_check_{callback_token}"),
        InlineKeyboardButton("  Hủy QR", callback_data=f"shopee_qr_cancel_{callback_token}"),
    ]])

def remove_shopee_qr_jobs(context: ContextTypes.DEFAULT_TYPE, session_id: str) -> None:
    if not context.job_queue:
        return
    for job in context.job_queue.get_jobs_by_name(f"shopee_qr_{session_id}"):
        job.schedule_removal()

async def delete_shopee_qr_message(context: ContextTypes.DEFAULT_TYPE, session: dict) -> None:
    qr_message_id = session.get("qr_message_id")
    if not qr_message_id:
        return
    try:
        await context.bot.delete_message(chat_id=session["chat_id"], message_id=qr_message_id)
    except Exception:
        pass

async def deliver_shopee_qr_cookie(context: ContextTypes.DEFAULT_TYPE, session_id: str) -> str:
    session = SHOPEE_QR_SESSIONS.get(session_id)
    if not session or session.get("cancelled"):
        remove_shopee_qr_jobs(context, session_id)
        return "cancelled"
    if session.get("delivering"):
        return "pending"
    if time.time() - float(session.get("created", 0)) > SHOPEE_QR_TIMEOUT:
        await delete_shopee_qr_message(context, session)
        await context.bot.send_message(
            chat_id=session["chat_id"],
            text=f"{H_WARN} QR Shopee đã hết hạn. Vui lòng tạo mã mới.",
            parse_mode=ParseMode.HTML
        )
        forget_shopee_qr_session(session_id)
        remove_shopee_qr_jobs(context, session_id)
        return "expired"

    ok, status, has_token, status_cookie_st, status_cookie_f = await check_shopee_qr_status(session_id)
    status_upper = (status or "").strip().upper()
    if not ok and status_upper in {"NOT_FOUND", "EXPIRED"}:
        await delete_shopee_qr_message(context, session)
        forget_shopee_qr_session(session_id)
        remove_shopee_qr_jobs(context, session_id)
        return "expired"
    if not (ok and (has_token or status_upper in SHOPEE_QR_SCANNED_STATUSES or (status_upper and status_upper not in SHOPEE_QR_PENDING_STATUSES))):
        return "pending"

    session["delivering"] = True
    try:
        ok_cookie, cookie_st, cookie_f, user_info = await get_shopee_qr_cookie(session_id, status_cookie_st, status_cookie_f)
        if not ok_cookie:
            session["delivering"] = False
            session["last_error"] = cookie_st
            return "error"

        full_cookie = merge_shopee_cookies(cookie_st, cookie_f)
        spc_st_line = format_spc_st_cookie_only(full_cookie) or format_spc_st_cookie_only(cookie_st)
        if not spc_st_line:
            session["delivering"] = False
            session["last_error"] = "QR API không trả SPC_ST"
            return "error"
        session_mode = session.get("mode", "user_cookie")
        if session_mode == "global_scan_cookie":
            await save_global_shopee_scan_cookie(cookie_st, cookie_f, user_info)
        else:
            await save_user_shopee_cookie(session["user_id"], cookie_st, cookie_f, user_info)
        await delete_shopee_qr_message(context, session)
        text = f"<code>{html.escape(spc_st_line)}</code>"
        await context.bot.send_message(chat_id=session["chat_id"], text=text, parse_mode=ParseMode.HTML)
        forget_shopee_qr_session(session_id)
        remove_shopee_qr_jobs(context, session_id)
        return "done"
    finally:
        if session_id in SHOPEE_QR_SESSIONS:
            SHOPEE_QR_SESSIONS[session_id]["delivering"] = False

async def shopee_qr_watch_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    session_id = str(context.job.data)
    result = await deliver_shopee_qr_cookie(context, session_id)
    if result in {"done", "expired", "cancelled"}:
        context.job.schedule_removal()

async def shopee_cookie_qr_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
        msg_ref = update.callback_query.message
    else:
        msg_ref = update.message

    user_id = update.effective_user.id
    status_msg = await msg_ref.reply_text(f"{H_WAIT} Đang tạo QR Shopee lấy SPC_ST...", parse_mode=ParseMode.HTML)
    ok, session_id, qr_image = await create_shopee_qr_session(user_id)
    if not ok:
        await status_msg.edit_text(f"{H_WARN} Không tạo được QR: <code>{html.escape(session_id)}</code>", parse_mode=ParseMode.HTML)
        return

    callback_token = new_qr_callback_token(session_id)
    SHOPEE_QR_SESSIONS[session_id] = {
        "user_id": user_id,
        "chat_id": msg_ref.chat_id,
        "mode": "global_scan_cookie" if is_main_admin(user_id) else "user_cookie",
        "created": time.time(),
        "cancelled": False,
        "delivering": False,
        "callback_token": callback_token,
    }

    caption = (
        f"{H_LINK} <b>QR LẤY SPC_ST SHOPEE</b>\n\n"
        f"{H_DOT} Mở app Shopee và quét QR này bằng tính năng quét mã trong app.\n"
        f"{H_TIME} QR có hiệu lực khoảng <b>{SHOPEE_QR_TIMEOUT // 60} phút</b>.\n"
        f"{H_BULB} Sau khi xác nhận, bot sẽ trả về SPC_ST và tự xoá QR."
    )
    try:
        image_bytes = base64.b64decode(qr_image)
        photo = io.BytesIO(image_bytes)
        photo.name = f"shopee_qr_{session_id}.png"
        qr_msg = await context.bot.send_photo(
            chat_id=msg_ref.chat_id,
            photo=photo,
            caption=caption,
            reply_markup=shopee_qr_keyboard(callback_token),
            parse_mode=ParseMode.HTML
        )
        SHOPEE_QR_SESSIONS[session_id]["qr_message_id"] = qr_msg.message_id
        try:
            await status_msg.delete()
        except Exception:
            pass
    except Exception as e:
        logger.warning(f"Lỗi gửi ảnh QR Shopee: {e}")
        await status_msg.edit_text(f"{H_WARN} Không hiển thị được ảnh QR. Vui lòng thử lại.", parse_mode=ParseMode.HTML)
        forget_shopee_qr_session(session_id)
        return

    if SHOPEE_QR_AUTO_POLL and context.job_queue:
        context.job_queue.run_repeating(
            shopee_qr_watch_job,
            interval=SHOPEE_QR_POLL_INTERVAL,
            first=SHOPEE_QR_POLL_INTERVAL,
            name=f"shopee_qr_{session_id}",
            data=session_id
        )

async def shopee_qr_check_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    token = query.data.replace("shopee_qr_check_", "", 1)
    session_id = resolve_qr_callback_token(token)
    session = SHOPEE_QR_SESSIONS.get(session_id)
    if not session or session.get("user_id") != update.effective_user.id:
        await query.answer("QR không tồn tại hoặc không thuộc tài khoản của bạn.", show_alert=True)
        return
    await query.answer("⌛ Đang kiểm tra QR...")
    result = await deliver_shopee_qr_cookie(context, session_id)
    if result == "pending":
        await query.message.reply_text(f"{H_WAIT} QR chưa được quét/xác nhận. Hãy quét trên app Shopee rồi bấm kiểm tra lại.", parse_mode=ParseMode.HTML)
    elif result == "error":
        err = html.escape(str(SHOPEE_QR_SESSIONS.get(session_id, {}).get("last_error", "Không rõ lỗi")))
        await query.message.reply_text(f"{H_WARN} Đã quét nhưng chưa lấy được cookie: <code>{err}</code>", parse_mode=ParseMode.HTML)

async def shopee_qr_cancel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    token = query.data.replace("shopee_qr_cancel_", "", 1)
    session_id = resolve_qr_callback_token(token)
    session = SHOPEE_QR_SESSIONS.get(session_id)
    if not session or session.get("user_id") != update.effective_user.id:
        await query.answer("QR không tồn tại hoặc không thuộc tài khoản của bạn.", show_alert=True)
        return
    session["cancelled"] = True
    await delete_shopee_qr_message(context, session)
    forget_shopee_qr_session(session_id)
    remove_shopee_qr_jobs(context, session_id)
    await query.answer("Đã hủy QR.")
    await query.message.reply_text(f"{H_TICK} Đã hủy QR Shopee. Bạn có thể tạo mã mới khi cần.", parse_mode=ParseMode.HTML)

# ==========================================================
# LỌC SỐ SHOPEE — playwright_pc giống lol_1.py (browser mở 1 lần)
# ==========================================================

def is_shopee_account_api_blocked(data: dict) -> bool:
    text = f"{data.get('error') or ''} {data.get('message') or ''} {data.get('http_status') or ''}"
    for attempt in data.get("attempts") or []:
        text += f" {attempt.get('error') or ''}"
    return bool(re.search(r"90309999|HTTP\s*40[13]|\b40[13]\b|Shopee chặn|captcha|forbidden|blocked", text, flags=re.I))

def webcheck_headers() -> Dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    if WEBCHECK_BOT_API_TOKEN:
        headers["x-bot-api-token"] = WEBCHECK_BOT_API_TOKEN
    return headers

async def call_webcheck_api(path: str, payload: dict, timeout: Optional[float] = None) -> dict:
    url = f"{WEBCHECK_API_BASE}/{path.lstrip('/')}"
    total_timeout = float(timeout or 45.0)
    request_timeout = httpx.Timeout(
        total_timeout,
        connect=min(5.0, max(0.4, total_timeout * 0.35)),
        read=total_timeout,
        write=min(10.0, max(0.6, total_timeout * 0.5)),
        pool=min(5.0, max(0.3, total_timeout * 0.25)),
    )
    try:
        async with httpx.AsyncClient(timeout=request_timeout) as client:
            response = await client.post(url, json=payload, headers=webcheck_headers())
            try:
                data = response.json()
            except Exception:
                data = {"success": False, "error": response.text[:300]}
            if response.status_code >= 400 and "success" not in data:
                data["success"] = False
            data.setdefault("http_status", response.status_code)
            return data
    except httpx.ConnectError:
        return {
            "success": False,
            "error": f"Không kết nối được Web API: {url}. Kiểm tra WEBCHECK_API_BASE hoặc deploy API.",
            "http_status": 0,
        }
    except httpx.TimeoutException:
        return {
            "success": False,
            "error": f"Web API phản hồi quá chậm: {url}",
            "http_status": 0,
        }
    except httpx.HTTPError as e:
        return {
            "success": False,
            "error": f"Lỗi Web API: {type(e).__name__}: {str(e)[:160]}",
            "http_status": 0,
        }

def build_webcheck_shopee_check_payload(
    target: str,
    telegram_id: Optional[int] = None,
    fast_status: Optional[bool] = None,
) -> dict:
    payload = {
        "target": target,
        "allSessions": False,
        "useAllDatabase": True,
        "useProxy": True,
        "maxSessions": max(1, int(SHOPEE_CHECK_WEB_MAX_SESSIONS or 3)),
        "fastStatus": SHOPEE_CHECK_WEB_FAST_STATUS if fast_status is None else bool(fast_status),
        "browserFallback": True,
        "skipDirectHttp": False,
        "browserSessions": 1,
    }
    if WEBCHECK_SESSION_TELEGRAM_ID:
        payload["telegramId"] = WEBCHECK_SESSION_TELEGRAM_ID
    elif telegram_id:
        payload["telegramId"] = str(telegram_id)
    return payload

def normalize_phone_digits(value: str) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if not digits:
        return ""
    if digits.startswith("84") and len(digits) == 11:
        return "0" + digits[2:]
    if len(digits) == 9 and digits[0] in "35789":
        return "0" + digits
    return digits

def looks_like_vn_phone(value: str) -> bool:
    digits = normalize_phone_digits(value)
    return bool(re.fullmatch(r"0[35789]\d{8}", digits) or re.fullmatch(r"84[35789]\d{8}", re.sub(r"\D", "", str(value or ""))))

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

def extract_shopee_lookup_targets(text: str) -> List[str]:
    raw = str(text or "").strip()
    if not raw:
        return []
    prefixed = re.match(
        r"^(?:/check_sdt|/checksdt|/sdt|/check_mail|/checkmail|/mail|/email|"
        r"check\s*sdt|check\s*số|check\s*mail|check\s*email|loc\s*so|lọc\s*số|sdt|mail|email)\s+(.+)$",
        raw,
        flags=re.I | re.S,
    )
    if prefixed:
        raw = prefixed.group(1).strip()
    if looks_like_vn_phone(raw):
        return [normalize_phone_digits(raw)]
    if looks_like_email(raw):
        return [raw.lower()]

    parts = [part.strip(" \t\r\n,;<>[](){}\"'") for part in re.split(r"[\s,;]+", raw)]
    targets: List[str] = []
    for part in parts:
        if not part:
            continue
        if looks_like_vn_phone(part):
            targets.append(normalize_phone_digits(part))
        elif looks_like_email(part):
            targets.append(part.lower())
        else:
            return []
    return targets

def extract_shopee_lookup_from_text(text: str) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    targets = extract_shopee_lookup_targets(raw)
    if targets:
        return targets[0]
    prefixed = re.match(
        r"^(?:/check_sdt|/checksdt|/sdt|/check_mail|/checkmail|/mail|/email|"
        r"check\s*sdt|check\s*số|check\s*mail|check\s*email|loc\s*so|lọc\s*số|sdt|mail|email)\s+(.+)$",
        raw,
        flags=re.I | re.S,
    )
    if not prefixed:
        return ""
    target = prefixed.group(1).strip()
    if looks_like_email(target):
        return target.lower()
    if looks_like_vn_phone(target):
        return normalize_phone_digits(target)
    phone_match = re.search(r"(?:\+?84|0)[\s.\-()]?[35789](?:[\s.\-()]?\d){8}", target)
    if phone_match:
        return normalize_phone_digits(phone_match.group(0))
    username_match = re.search(r"[A-Za-z0-9_.-]{4,64}", target)
    return username_match.group(0) if username_match else ""

def format_shopee_check_wait_message(target: str) -> str:
    ready = is_shopee_browser_check_ready()
    if SHOPEE_CHECK_WEB_FIRST and SHOPEE_CHECK_WEB_FALLBACK:
        ready_note = "đang gọi Web API Shopee"
    elif SHOPEE_CHECK_SUBPROCESS:
        ready_count = SHOPEE_CHECK_WORKER.ready_count if SHOPEE_CHECK_WORKER else 0
        ready_note = (
            f"browser pool {ready_count}/{SHOPEE_BROWSER_POOL_SIZE} sẵn sàng"
            if ready
            else f"đang mở browser pool 0/{SHOPEE_BROWSER_POOL_SIZE}"
        )
    else:
        ready_note = "browser sẵn sàng" if ready else "đang mở browser nền"
    return f"{H_WAIT} <b>Đang check Shopee cho</b> <code>{html.escape(str(target))}</code>...\n{H_GEAR} <i>{ready_note}</i>"

def format_shopee_batch_result_line(target: str, data: dict) -> str:
    safe_target = html.escape(str(target))
    if not data.get("success"):
        error = html.escape(compact_shopee_check_error(data.get("error")))
        return f"{H_WARN} <code>{safe_target}</code> - Lỗi: <code>{error}</code>"

    result = data.get("result") or {}
    exists = bool(result.get("exists"))
    status = result.get("status")
    status_text = str(result.get("status_text") or "")
    if not exists:
        return f"{H_BAN} <code>{safe_target}</code> - Chưa liên kết Shopee"

    label = "Bị khóa F02" if status == 2 or status_text == "locked_f02" else "Đã liên kết Shopee"
    details = []
    username = result.get("username_masked") or result.get("user_masked") or result.get("user")
    phone = result.get("phone_masked")
    email_mask = result.get("email_masked") or result.get("mail_masked") or result.get("mail")
    if username:
        details.append(f"User: <code>{html.escape(str(username))}</code>")
    if phone:
        details.append(f"SDT: <code>{html.escape(str(phone))}</code>")
    if email_mask:
        details.append(f"Email: <code>{html.escape(str(email_mask))}</code>")
    elif result.get("email_hidden_by_shopee"):
        details.append("Email: <i>đã liên kết nhưng bị ẩn</i>")
    recover_icon = H_RECOVER_OK if result.get("recoverable") else H_RECOVER_NO
    recover_text = "Lấy lại được" if result.get("recoverable") else "Không lấy lại được/thiếu mask"
    details.append(f"{recover_icon} Khả năng: {recover_text}")
    detail_text = f"\n   {' | '.join(details)}" if details else ""
    icon = H_RECOVER_NO if label == "Bị khóa F02" else H_TICK
    return f"{icon} <code>{safe_target}</code> - {label}{detail_text}"

def format_shopee_batch_progress(
    targets: List[str],
    results: Dict[int, dict],
    *,
    limited_count: int = 0,
) -> str:
    total = len(targets)
    done = len(results)
    ok = sum(1 for data in results.values() if data.get("success"))
    fail = done - ok
    queued = max(0, total - done)
    lines = [
        f"{H_SEARCH} <b>CHECK SHOPEE SĐT / EMAIL</b>",
        f"{H_CHART} Tiến độ: <b>{change_mail_progress_bar(done, total)}</b>",
        f"{H_TICK} Đã xử lý: <b>{done}/{total}</b> | OK: <b>{ok}</b> | Lỗi: <b>{fail}</b> | Chờ: <b>{queued}</b>",
    ]
    if limited_count:
        lines.append(f"{H_NOTE} Đã giới hạn <b>{total}</b> mục; bỏ qua <b>{limited_count}</b> mục vượt giới hạn.")
    lines.append("")
    lines.append("<b>Kết quả:</b>")
    for index, target in enumerate(targets):
        data = results.get(index)
        if data is None:
            lines.append(f"{H_WAIT} <code>{html.escape(str(target))}</code> - Đang chờ")
        else:
            lines.append(format_shopee_batch_result_line(target, data))
    return "\n".join(lines)

def compact_shopee_check_error(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return "API lỗi"
    if (
        "Executable doesn't exist" in text
        or "playwright install" in text
        or "browser_missing_executable" in text
    ):
        return "Thiếu Chromium trên web API; deploy lại webcheck đã kèm @sparticuz/chromium."
    return text.splitlines()[0][:220]

def format_shopee_account_check_result(target: str, data: dict) -> str:
    attempts = data.get("attempts") or []
    elapsed = data.get("elapsed_seconds")
    if elapsed is None and data.get("elapsed_ms") is not None:
        try:
            elapsed = round(float(data.get("elapsed_ms")) / 1000, 3)
        except Exception:
            elapsed = None
    elapsed_text = f"{float(elapsed):.2f}s" if isinstance(elapsed, (int, float)) else "N/A"
    fallback = str(data.get("fallback") or "local")
    browser_ready = is_shopee_browser_check_ready()
    ok_count = sum(1 for a in attempts if a.get("success"))

    if data.get("warming"):
        return (
            f"{H_WAIT} <b>ĐANG CHUẨN BỊ CHECK:</b> <code>{html.escape(str(target))}</code>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"{H_GEAR} <b>Trạng thái:</b> Đang mở lại browser Shopee nền\n"
            f"{H_TIME} <b>Tốc độ phản hồi:</b> <code>{html.escape(elapsed_text)}</code>\n"
            f"{H_CHART} <b>Ready:</b> <b>{'ON' if browser_ready else 'OFF'}</b>\n"
            f"{H_NOTE} <i>Bot sẽ tự thử lại ngay, không cần gửi lại số.</i>"
        )

    if not data.get("success"):
        first_errors = [
            f"{a.get('source') or 'attempt'}: {compact_shopee_check_error(a.get('error'))}"
            for a in attempts[:4]
            if a.get("error")
        ]
        detail = "\n".join(f"{H_WARN} <code>{html.escape(str(x))}</code>" for x in first_errors)
        detail_block = f"\n{detail}" if detail else ""
        retry_block = ""
        if data.get("background_retry"):
            retry_attempt = data.get("retry_attempt") or 0
            retry_delay = data.get("retry_delay")
            retry_delay_text = f"{float(retry_delay):.1f}s" if isinstance(retry_delay, (int, float)) else "vài giây"
            retry_block = (
                f"\n{H_GEAR} <b>Retry nền:</b> <code>lần {retry_attempt} | ngủ {html.escape(retry_delay_text)}</code>"
                f"\n{H_NOTE} <i>Bot vẫn nhận lệnh khác bình thường.</i>"
            )
        return (
            f"{H_WARN} <b>KHÔNG CHECK ĐƯỢC:</b> <code>{html.escape(str(target))}</code>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"{H_BAN} <b>Trạng thái:</b> Shopee chưa trả được kết quả\n"
            f"{H_NOTE} <b>Lỗi:</b> <code>{html.escape(compact_shopee_check_error(data.get('error')))}</code>\n"
            f"{H_GEAR} <b>Engine:</b> <code>{html.escape(fallback)}</code> | Ready: <b>{'ON' if browser_ready else 'OFF'}</b>\n"
            f"{H_TIME} <b>Tốc độ:</b> <code>{html.escape(elapsed_text)}</code>\n"
            f"{H_CHART} <b>Attempts:</b> <code>{ok_count}/{len(attempts)}</code>"
            f"{detail_block}"
            f"{retry_block}"
        )

    result = data.get("result") or {}
    exists = bool(result.get("exists"))
    status_text = str(result.get("status_text") or "")
    status = result.get("status")
    partial = bool(result.get("partial") or result.get("fast_status") or data.get("partial"))
    session = result.get("session") or data.get("session") or {}

    if not exists:
        status_line = f"{H_BAN} <b>Trạng thái:</b> Chưa liên kết Shopee"
        recover_line = f"{H_RECOVER_NO} <b>Khả năng:</b> Không có dữ liệu khôi phục"
    elif status_text == "locked_f02" or status == 2:
        status_line = f"{H_RECOVER_NO} <b>Trạng thái:</b> Bị khóa F02"
        if partial:
            recover_line = f"{H_WAIT} <b>Khả năng:</b> Đang lấy thêm SDT/email..."
        else:
            recover_line = f"{H_RECOVER_OK if result.get('recoverable') else H_RECOVER_NO} <b>Khả năng:</b> {'Lấy lại được' if result.get('recoverable') else 'Không lấy lại được'}"
    else:
        status_line = f"{H_TICK} <b>Trạng thái:</b> Đã liên kết Shopee"
        if partial:
            recover_line = f"{H_WAIT} <b>Khả năng:</b> Đang lấy thêm SDT/email..."
        else:
            recover_line = f"{H_RECOVER_OK if result.get('recoverable') else H_RECOVER_NO} <b>Khả năng:</b> {'Lấy lại được' if result.get('recoverable') else 'Không lấy lại được/thiếu mask'}"

    lines = [
        f"{H_BOX} <b>KẾT QUẢ:</b> <code>{html.escape(str(target))}</code>",
        "━━━━━━━━━━━━━━━━━",
        status_line,
        f"{H_TIME} <b>Tốc độ:</b> <code>{html.escape(elapsed_text)}</code>",
        recover_line,
    ]

    username = result.get("username_masked") or result.get("user_masked") or result.get("user")
    phone = result.get("phone_masked")
    email_mask = result.get("email_masked") or result.get("mail_masked") or result.get("mail")
    if username:
        lines.append(f"{H_DOT} Username: <code>{html.escape(str(username))}</code>")
    if phone:
        lines.append(f"{H_DOT} SDT: <code>{html.escape(str(phone))}</code>")
    if email_mask:
        lines.append(f"{H_NOTE} Email: <code>{html.escape(str(email_mask))}</code>")
    elif result.get("email_hidden_by_shopee"):
        lines.append(f"{H_NOTE} Email: <i>Có liên kết nhưng Shopee ẩn mask</i>")

    lines.append("")
    if session.get("source"):
        worker_text = f" | Browser: <code>#{html.escape(str(session.get('worker_slot')))}</code>" if session.get("worker_slot") else ""
        lines.append(f"{H_SEARCH} Session: <code>{html.escape(str(session.get('source')))}</code>{worker_text}")
    lines.append(f"{H_CHART} Attempts: <code>{ok_count}/{len(attempts)}</code>")

    return "\n".join(lines)

def shopee_lookup_cache_key(target: str) -> str:
    value = str(target or "").strip().lower()
    return normalize_phone_digits(value) if looks_like_vn_phone(value) else value

def is_partial_shopee_lookup(data: Optional[dict]) -> bool:
    result = (data or {}).get("result") if isinstance(data, dict) else {}
    if not isinstance(result, dict):
        result = {}
    return bool((data or {}).get("partial") or result.get("partial") or result.get("fast_status"))

def get_cached_shopee_lookup(target: str, *, require_full: bool = False) -> Optional[dict]:
    return None
    if SHOPEE_CHECK_CACHE_TTL <= 0:
        return None
    key = shopee_lookup_cache_key(target)
    cached = SHOPEE_LOOKUP_CACHE.get(key)
    if not cached:
        return None
    ts, data = cached
    if time.time() - ts > SHOPEE_CHECK_CACHE_TTL:
        SHOPEE_LOOKUP_CACHE.pop(key, None)
        return None
    if require_full and is_partial_shopee_lookup(data):
        return None
    result = dict(data)
    result["cached"] = True
    return result

def set_cached_shopee_lookup(target: str, data: dict) -> None:
    return
    if SHOPEE_CHECK_CACHE_TTL <= 0 or not data.get("success"):
        return
    key = shopee_lookup_cache_key(target)
    existing = SHOPEE_LOOKUP_CACHE.get(key)
    if existing and not is_partial_shopee_lookup(existing[1]) and is_partial_shopee_lookup(data):
        return
    if len(SHOPEE_LOOKUP_CACHE) > 500:
        oldest = sorted(SHOPEE_LOOKUP_CACHE.items(), key=lambda item: item[1][0])[:100]
        for key, _ in oldest:
            SHOPEE_LOOKUP_CACHE.pop(key, None)
    SHOPEE_LOOKUP_CACHE[key] = (time.time(), dict(data))

def shopee_lookup_persisted_cache_key(target: str) -> str:
    value = str(target or "").strip().lower()
    if looks_like_vn_phone(value):
        return f"phone:{normalize_phone_digits(value)}"
    if looks_like_email(value):
        return f"email:{value}"
    return f"username:{value}"

def shopee_lookup_persisted_cache_keys(target: str) -> List[str]:
    value = str(target or "").strip().lower()
    keys: List[str] = []

    def _add(key: str) -> None:
        if key and key not in keys:
            keys.append(key)

    primary = shopee_lookup_persisted_cache_key(value)
    _add(primary)
    if looks_like_vn_phone(value):
        normalized = normalize_phone_digits(value)
        digits = re.sub(r"\D", "", value)
        _add(f"phone:{value}")
        _add(f"phone:{normalized}")
        if normalized.startswith("0"):
            _add(f"phone:84{normalized[1:]}")
            _add(f"phone:+84{normalized[1:]}")
        if digits:
            _add(f"phone:{digits}")
    else:
        _add(f"raw:{value}")
    return keys

async def get_persisted_cached_shopee_lookup(target: str, *, require_full: bool = False) -> Optional[dict]:
    return None
    if not (SHOPEE_CHECK_DB_CACHE and client is not None and SHOPEE_CHECK_DB_CACHE_TTL > 0):
        return None
    keys = shopee_lookup_persisted_cache_keys(target)
    if not keys:
        return None
    now = datetime.utcnow()
    for db_name in get_webcheck_database_names():
        try:
            collection = client[db_name][SHOPEE_CHECK_DB_CACHE_COLLECTION]
            cursor = (
                collection
                .find({"key": {"$in": keys}, "expiresAt": {"$gt": now}})
                .sort("updatedAt", -1)
                .limit(max(1, len(keys)))
            )
            async for cached in cursor:
                data = cached.get("data") if isinstance(cached, dict) else None
                if not isinstance(data, dict) or not data.get("success"):
                    continue
                if require_full and is_partial_shopee_lookup(data):
                    continue
                result = dict(data)
                result["cached"] = result.get("cached") or "db"
                result["cache_db"] = db_name
                set_cached_shopee_lookup(target, result)
                return result
        except Exception as e:
            logger.debug("Không đọc được cache Shopee DB %s: %s", db_name, e)
    return None

async def set_persisted_cached_shopee_lookup(target: str, data: dict) -> None:
    return
    if not (SHOPEE_CHECK_DB_CACHE and client is not None and SHOPEE_CHECK_DB_CACHE_TTL > 0 and isinstance(data, dict) and data.get("success")):
        return
    key = shopee_lookup_persisted_cache_key(target)
    if not key:
        return
    payload = dict(data)
    payload.pop("cache_db", None)
    now = datetime.utcnow()
    expires_at = now + timedelta(seconds=max(30.0, float(SHOPEE_CHECK_DB_CACHE_TTL)))
    partial = is_partial_shopee_lookup(payload)
    written = 0
    for db_name in get_webcheck_database_names():
        try:
            collection = client[db_name][SHOPEE_CHECK_DB_CACHE_COLLECTION]
            existing = await collection.find_one({"key": key}, {"partial": 1, "data": 1})
            if existing and not is_partial_shopee_lookup(existing.get("data")) and partial:
                written += 1
                continue
            await collection.update_one(
                {"key": key},
                {
                    "$set": {
                        "key": key,
                        "data": payload,
                        "partial": partial,
                        "updatedAt": now,
                        "expiresAt": expires_at,
                    }
                },
                upsert=True,
            )
            written += 1
        except Exception as e:
            logger.debug("Không ghi được cache Shopee DB %s: %s", db_name, e)
        if written >= 3:
            break

def should_continue_shopee_lookup_retry(data: dict) -> bool:
    return False
    if not SHOPEE_CHECK_UNTIL_SUCCESS or not isinstance(data, dict):
        return False
    if data.get("success"):
        return False
    text = f"{data.get('error') or ''} {data.get('message') or ''} {data.get('http_status') or ''}"
    for attempt in data.get("attempts") or []:
        text += f" {attempt.get('source') or ''} {attempt.get('error') or ''}"
    return bool(
        data.get("warming")
        or not (data.get("attempts") or [])
        or re.search(r"90309999|HTTP\s*40[13]|\b40[13]\b|captcha|forbidden|blocked|timeout|quá chậm|worker|browser|direct_", text, flags=re.I)
    )

def next_shopee_lookup_retry_delay(attempt: int) -> float:
    base = max(0.5, float(SHOPEE_CHECK_RETRY_BASE_DELAY))
    cap = max(base, float(SHOPEE_CHECK_RETRY_MAX_DELAY))
    step = min(8, max(0, attempt - 1))
    delay = min(cap, base * (1.35 ** step))
    return delay + random.uniform(0, min(0.35, delay * 0.2))

def normalize_shopee_lookup_payload(target: str) -> dict:
    _load_shopee_pc_module()
    if _shopee_pc_normalize_input:
        return _shopee_pc_normalize_input(target)
    if looks_like_email(target):
        return {"username": "", "phone": "", "email": str(target).strip()}
    if looks_like_vn_phone(target):
        digits = re.sub(r"\D", "", str(target))
        if digits.startswith("0"):
            digits = "84" + digits[1:]
        return {"username": "", "phone": digits, "email": ""}
    return {"username": str(target).strip(), "phone": "", "email": ""}

def shopee_lookup_result_from_raw(target: str, d1: dict, d2: Optional[dict] = None, d1_s1: Optional[dict] = None) -> dict:
    _load_shopee_pc_module()
    if _shopee_pc_to_bot_result:
        return _shopee_pc_to_bot_result(
            target,
            True,
            d1,
            d2 or {},
            d1_s1 or {},
            looks_like_vn_phone,
            looks_like_email,
        )
    data = d1.get("data") or {}
    user = data.get("user") or {}
    status = int(user.get("status") or data.get("status") or 0)
    exists = bool(data.get("exist"))
    return {
        "success": True,
        "input": target,
        "result": {
            "exists": exists,
            "status": status,
            "status_text": "linked" if exists and status == 1 else ("locked_f02" if exists and status == 2 else "not_linked"),
            "recoverable": bool(data.get("masked_phone") or data.get("masked_email")),
            "username_masked": user.get("username") or "",
            "phone_masked": data.get("masked_phone") or "",
            "email_masked": data.get("masked_email") or "",
            "method": "httpx_fast",
            "session": {"source": "httpx_fast", "username": "global_cookie"},
        },
        "session": {"source": "httpx_fast", "username": "global_cookie"},
        "attempts": [{"source": "httpx_fast", "success": True, "error": ""}],
    }

def normalize_local_check_cookie(cookie: str) -> str:
    value = str(cookie or "").replace("\r", ";").replace("\n", ";").strip()
    if value and "=" not in value and ";" not in value:
        value = f"SPC_ST={value}"
    return normalize_browser_cookie_string(value)

def build_proxy_safe_shopee_check_cookie(cookie: str) -> str:
    cookie_map = parse_cookie_string(normalize_local_check_cookie(cookie))
    csrf_token = str(cookie_map.get("csrftoken") or "").strip() or secrets.token_hex(16)
    return serialize_cookie_map({"csrftoken": csrf_token, "language": "vi"})

def local_check_candidate_label(candidate: dict) -> str:
    for key in ("username", "account_id", "source"):
        value = str(candidate.get(key) or "").strip()
        if value:
            return value
    return "local_session"

def local_check_cookie_key(cookie: str, fallback: str = "") -> str:
    normalized = normalize_local_check_cookie(cookie)
    spc_st = get_cookie_value(normalized, "SPC_ST") or ""
    return f"spc_st:{spc_st}" if spc_st else (normalized or fallback)

SHOPEE_COOKIE_TEXT_KEYS = {
    "SPC_ST",
    "SPC_F",
    "SPC_EC",
    "SPC_R_T_ID",
    "SPC_R_T_IV",
    "SPC_SI",
    "SPC_T_ID",
    "SPC_T_IV",
    "SPC_U",
    "SPC_CLIENTID",
    "SPC_SEC_SI",
    "REC_T_ID",
    "csrftoken",
    "language",
    "shopee_webUnique_ccd",
    "shopee_webunique_ccd",
    "af-ac-enc-dat",
    "d-nonptcha-sync",
    "x-sap-ri",
    "x-sap-sec",
}
SHOPEE_COOKIE_TEXT_KEY_LOWER = {key.lower() for key in SHOPEE_COOKIE_TEXT_KEYS}
SHOPEE_COOKIE_PAIR_RE = re.compile(
    r"(?i)\b("
    r"SPC_[A-Za-z0-9_]+|REC_T_ID|csrftoken|language|"
    r"shopee_webUnique_ccd|shopee_webunique_ccd|"
    r"af-ac-enc-dat|d-nonptcha-sync|x-sap-ri|x-sap-sec"
    r")\s*[:=]\s*['\"]?([^;|,\s'\"]+)"
)

def extract_shopee_cookie_from_text(value: Any) -> str:
    text = str(value or "")
    if "spc_st" not in text.lower():
        return ""

    cookie_map: Dict[str, str] = {}
    normalized = text.replace("\r", ";").replace("\n", ";")
    for key, val in parse_cookie_string(normalized).items():
        lowered = key.lower()
        if lowered.startswith("spc_") or lowered in SHOPEE_COOKIE_TEXT_KEY_LOWER:
            cookie_map[key] = val

    for match in SHOPEE_COOKIE_PAIR_RE.finditer(normalized):
        key = match.group(1).strip()
        val = match.group(2).strip().strip("'\"")
        if key and val:
            cookie_map[key] = val

    if not any(str(key).lower() == "spc_st" for key in cookie_map):
        return ""
    cookie_map.setdefault("language", "vi")
    return serialize_cookie_map(cookie_map)

def extract_shopee_cookie_from_doc(doc: Any, depth: int = 0) -> str:
    if depth > 3 or doc is None:
        return ""
    if isinstance(doc, str):
        return extract_shopee_cookie_from_text(doc)
    if isinstance(doc, dict):
        cookies = doc.get("cookies")
        if isinstance(cookies, dict):
            cookie = serialize_cookie_map({str(key): str(value) for key, value in cookies.items() if value})
            if is_shopee_session_cookie(cookie):
                return normalize_local_check_cookie(cookie)
        for key in (
            "cookie",
            "shopee_cookie",
            "full_cookie",
            "cookie_string",
            "cookie_full",
            "cookies_string",
            "acc_data",
            "raw",
            "data",
            "email_data",
            "rawInput",
        ):
            cookie = extract_shopee_cookie_from_doc(doc.get(key), depth + 1)
            if cookie:
                return cookie
        for value in doc.values():
            cookie = extract_shopee_cookie_from_doc(value, depth + 1)
            if cookie:
                return cookie
    elif isinstance(doc, (list, tuple)):
        for item in doc[:20]:
            cookie = extract_shopee_cookie_from_doc(item, depth + 1)
            if cookie:
                return cookie
    return ""

def shopee_stock_doc_label(doc: dict) -> str:
    for key in ("name", "username", "acc_data", "raw", "data", "email_data"):
        value = str(doc.get(key) or "").strip()
        if value:
            return extract_account_display_name(value)[:80]
    return "stock_account"

def shopee_check_candidate_key(candidate: dict) -> str:
    cookie = normalize_local_check_cookie(candidate.get("cookie") or "")
    proxy = format_proxy_url(candidate.get("proxy") or "") if SHOPEE_CHECK_USE_STORED_PROXY else ""
    suffix = f"{candidate.get('source')}:{candidate.get('account_id')}:{proxy}"
    return local_check_cookie_key(cookie, suffix)

def cleanup_shopee_check_bad_cache(cache: Dict[str, Tuple[float, str]], ttl: float) -> None:
    if ttl <= 0:
        cache.clear()
        return
    now_ts = time.time()
    for key, (marked_at, _reason) in list(cache.items()):
        if now_ts - marked_at > ttl:
            cache.pop(key, None)

def is_shopee_check_candidate_blocked(candidate: dict, cache: Dict[str, Tuple[float, str]], ttl: float) -> bool:
    cleanup_shopee_check_bad_cache(cache, ttl)
    key = shopee_check_candidate_key(candidate)
    return bool(key and key in cache)

def mark_shopee_check_candidate_bad(candidate: dict, cache: Dict[str, Tuple[float, str]], reason: str) -> None:
    key = shopee_check_candidate_key(candidate)
    if not key:
        return
    cache[key] = (time.time(), str(reason or "session_failed")[:180])
    if len(cache) > 500:
        oldest = sorted(cache.items(), key=lambda item: item[1][0])[:120]
        for cache_key, _ in oldest:
            cache.pop(cache_key, None)

def clear_shopee_check_candidate_bad(candidate: dict, cache: Dict[str, Tuple[float, str]]) -> None:
    key = shopee_check_candidate_key(candidate)
    if key:
        cache.pop(key, None)

async def persist_hydrated_shopee_check_cookie(candidate: dict, browser_cookie: str) -> bool:
    new_cookie = normalize_browser_cookie_string(browser_cookie or "")
    if not candidate or not new_cookie or not is_shopee_session_cookie(new_cookie):
        return False

    old_cookie = merge_shopee_cookies(candidate.get("cookie") or "", candidate.get("cookie_f") or "")
    old_spc_st = get_cookie_value(old_cookie, "SPC_ST") or ""
    new_spc_st = get_cookie_value(new_cookie, "SPC_ST") or ""
    if old_spc_st and new_spc_st and old_spc_st != new_spc_st:
        return False

    if (
        normalize_browser_cookie_string(old_cookie) == new_cookie
        or shopee_cookie_security_score(new_cookie) < shopee_cookie_security_score(old_cookie)
    ):
        return False

    old_key = local_check_cookie_key(old_cookie)
    if old_key:
        SHOPEE_CHECK_HYDRATED_COOKIE_CACHE[old_key] = (time.time(), new_cookie)
    candidate["cookie"] = new_cookie
    new_spc_f = get_cookie_value(new_cookie, "SPC_F") or ""
    if new_spc_f:
        candidate["cookie_f"] = f"SPC_F={new_spc_f}"
    clear_shopee_check_candidate_bad(candidate, SHOPEE_CHECK_DIRECT_BAD_CACHE)
    clear_shopee_check_candidate_bad(candidate, SHOPEE_CHECK_BROWSER_BAD_CACHE)
    SHOPEE_CHECK_BROWSER_COOKIE_CACHE.clear()

    spc_f_value = get_cookie_value(new_cookie, "SPC_F") or ""
    update_fields = {
        "cookie": new_cookie,
        "cookie_f": f"SPC_F={spc_f_value}" if spc_f_value else str(candidate.get("cookie_f") or ""),
        "hydrated_at": datetime.now(VN_TZ),
        "cookie_hydration_version": 3,
        "cookie_keys": shopee_cookie_keys(new_cookie),
    }

    source = str(candidate.get("source") or "")
    account_id = str(candidate.get("account_id") or "").strip()
    try:
        if source == "global_cookie" and settings_col is not None:
            await settings_col.update_one({"_id": SHOPEE_GLOBAL_COOKIE_SETTING_ID}, {"$set": update_fields})
            return True

        if source.startswith("account:") and client is not None and account_id:
            db_name = source.split(":", 1)[1].strip()
            cols = [client[db_name]["accounts"]] if db_name else shopee_session_account_cols
            queries = []
            if ObjectId.is_valid(account_id):
                queries.append({"_id": ObjectId(account_id)})
            queries.append({"_id": account_id})
            for col in cols:
                for query in queries:
                    result = await col.update_one(query, {"$set": update_fields})
                    if getattr(result, "matched_count", 0):
                        return True
    except Exception as exc:
        logger.debug("Không lưu được cookie Shopee đã hydrate: %s", exc)
    return False

def is_direct_session_failure(error: str) -> bool:
    return bool(re.search(r"90309999|HTTP\s*40[13]|\b40[13]\b|captcha|forbidden|blocked|deny|request_timeout|timeout", str(error or ""), re.I))

def is_browser_session_failure(error: str) -> bool:
    return bool(re.search(r"missing_cookie|cookie rỗng|session thiếu|SPC_ST|is_login|unauthori[sz]ed|login|expired|page_error", str(error or ""), re.I))

def is_shopee_browser_transport_failure(data: dict) -> bool:
    text = f"{data.get('error') or ''} {data.get('message') or ''} {data.get('http_status') or ''}"
    for attempt in data.get("attempts") or []:
        text += f" {attempt.get('error') or ''}"
    return bool(re.search(
        r"10002|90309999|HTTP\s*40[13]|\b40[13]\b|worker.*timeout|fetch_timeout|fetch_error|"
        r"page_error|browser_origin_unreachable|ERR_(?:PROXY|TUNNEL|CONNECTION)|captcha|forbidden|blocked",
        text,
        flags=re.I,
    ))

async def hydrate_local_check_cookie_cached(cookie: str, cookie_f: Optional[str] = None) -> str:
    raw_cookie = merge_shopee_cookies(normalize_local_check_cookie(cookie), cookie_f)
    key = local_check_cookie_key(raw_cookie)
    now_ts = time.time()
    cached = SHOPEE_CHECK_HYDRATED_COOKIE_CACHE.get(key)
    if cached and now_ts - cached[0] <= SHOPEE_CHECK_HYDRATED_COOKIE_TTL:
        return cached[1]

    if SHOPEE_CHECK_HYDRATE_TIMEOUT <= 0 or not missing_shopee_scan_cookie_keys(raw_cookie):
        full_cookie = raw_cookie
    else:
        try:
            full_cookie = await asyncio.wait_for(
                hydrate_shopee_cookie(raw_cookie, cookie_f),
                timeout=SHOPEE_CHECK_HYDRATE_TIMEOUT,
            )
        except Exception as e:
            logger.debug("Hydrate cookie check SĐT chưa xong, dùng cookie hiện có: %s", e)
            full_cookie = raw_cookie

    if len(SHOPEE_CHECK_HYDRATED_COOKIE_CACHE) > 300:
        oldest = sorted(SHOPEE_CHECK_HYDRATED_COOKIE_CACHE.items(), key=lambda item: item[1][0])[:80]
        for cache_key, _ in oldest:
            SHOPEE_CHECK_HYDRATED_COOKIE_CACHE.pop(cache_key, None)
    SHOPEE_CHECK_HYDRATED_COOKIE_CACHE[key] = (now_ts, full_cookie)
    return full_cookie

def push_local_check_candidate(
    candidates: List[dict],
    seen: set,
    candidate: dict,
    limit: int,
    *,
    include_direct_bad: bool = False,
    include_browser_bad: bool = False,
) -> None:
    if len(candidates) >= limit:
        return
    cookie = normalize_local_check_cookie(candidate.get("cookie") or "")
    if not cookie or not is_shopee_session_cookie(cookie):
        return
    key = local_check_cookie_key(cookie, f"{candidate.get('source')}:{candidate.get('account_id')}")
    if key in seen:
        return
    candidate_for_check = dict(candidate)
    candidate_for_check["cookie"] = cookie
    if not include_direct_bad and is_shopee_check_candidate_blocked(candidate_for_check, SHOPEE_CHECK_DIRECT_BAD_CACHE, SHOPEE_CHECK_DIRECT_BAD_TTL):
        return
    if not include_browser_bad and is_shopee_check_candidate_blocked(candidate_for_check, SHOPEE_CHECK_BROWSER_BAD_CACHE, SHOPEE_CHECK_BROWSER_BAD_TTL):
        return
    seen.add(key)
    item = candidate_for_check
    item["cookie"] = cookie
    item["_check_key"] = key
    candidates.append(item)

def format_proxy_url(proxy: str, proxy_type: str = "http") -> str:
    raw = str(proxy or "").strip()
    if not raw:
        return ""
    protocol_match = re.match(r"^(https?|socks[45])://", raw, flags=re.I)
    protocol = protocol_match.group(1).lower() if protocol_match else (proxy_type or "http")
    clean = re.sub(r"^(https?|socks[45])://", "", raw, flags=re.I)
    parts = [part.strip() for part in clean.split(":")]
    if len(parts) == 4:
        return f"{protocol}://{urllib.parse.quote(parts[2], safe='')}:{urllib.parse.quote(parts[3], safe='')}@{parts[0]}:{parts[1]}"
    if len(parts) == 2:
        return f"{protocol}://{parts[0]}:{parts[1]}"
    return f"{protocol}://{clean}"

def order_shopee_check_candidates(candidates: List[dict]) -> List[dict]:
    if not (SHOPEE_CHECK_USE_STORED_PROXY and SHOPEE_CHECK_PREFER_PROXY):
        return candidates
    return sorted(candidates, key=lambda item: (0 if item.get("proxy") else 1, str(item.get("source") or "")))

def shopee_account_doc_label(doc: dict) -> str:
    info = doc.get("accountInfo") or doc.get("account_info") or {}
    for value in (
        doc.get("username"),
        info.get("username") if isinstance(info, dict) else "",
        info.get("userid") if isinstance(info, dict) else "",
        doc.get("phoneHint"),
    ):
        value = str(value or "").strip()
        if value:
            return value[:80]
    return "account_session"

async def get_random_database_shopee_check_candidate(*, include_browser_bad: bool = False) -> Dict[str, Any]:
    collections = list(shopee_session_account_cols)
    random.shuffle(collections)
    projection = {
        "cookie": 1,
        "cookie_f": 1,
        "spc_f": 1,
        "username": 1,
        "accountInfo": 1,
        "account_info": 1,
        "phoneHint": 1,
    }
    ranked: List[Tuple[int, int, float, dict]] = []
    for col in collections:
        try:
            docs = await (
                col.find({"cookie": {"$type": "string", "$regex": "SPC_ST=", "$options": "i"}}, projection)
                .limit(250)
                .to_list(250)
            )
        except Exception as e:
            logger.debug("Không lấy được session Shopee từ database: %s", e)
            continue
        db_name = ""
        try:
            db_name = col.database.name
        except Exception:
            pass
        for doc in docs:
            candidate = {
                "source": f"account:{db_name}" if db_name else "account",
                "account_id": str(doc.get("_id") or ""),
                "username": shopee_account_doc_label(doc),
                "cookie": doc.get("cookie") or "",
                "cookie_f": doc.get("cookie_f") or doc.get("spc_f") or "",
            }
            candidates: List[dict] = []
            push_local_check_candidate(
                candidates,
                set(),
                candidate,
                1,
                include_direct_bad=True,
                include_browser_bad=include_browser_bad,
            )
            if not candidates:
                continue
            full_cookie = merge_shopee_cookies(candidate["cookie"], candidate["cookie_f"])
            ranked.append((
                shopee_cookie_security_score(full_cookie),
                len(shopee_cookie_keys(full_cookie)),
                random.random(),
                candidates[0],
            ))
    if not ranked:
        return {}
    ranked.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return ranked[0][3]

async def get_local_shopee_check_candidates(
    limit: Optional[int] = None,
    *,
    include_direct_bad: bool = False,
    include_browser_bad: bool = False,
) -> List[dict]:
    max_items = max(1, int(limit or SHOPEE_CHECK_LOCAL_MAX_SESSIONS))
    candidates: List[dict] = []
    seen: set = set()

    if settings_col is not None:
        try:
            doc = await settings_col.find_one({"_id": SHOPEE_GLOBAL_COOKIE_SETTING_ID}, {
                "cookie": 1,
                "cookie_f": 1,
                "account_info": 1,
                "expires_at": 1,
            })
            if doc:
                expires_at = normalize_vn_datetime(doc.get("expires_at"))
                if not expires_at or expires_at >= datetime.now(VN_TZ):
                    info = doc.get("account_info") or {}
                    push_local_check_candidate(candidates, seen, {
                        "source": "global_cookie",
                        "username": str(info.get("username") or info.get("userid") or "global_cookie") if isinstance(info, dict) else "global_cookie",
                        "cookie": doc.get("cookie") or "",
                        "cookie_f": doc.get("cookie_f") or "",
                        "account_id": SHOPEE_GLOBAL_COOKIE_SETTING_ID,
                    }, max_items, include_direct_bad=include_direct_bad, include_browser_bad=include_browser_bad)
        except Exception as e:
            logger.warning("Không đọc được global Shopee cookie cho check SĐT: %s", e)

    env_cookie = os.getenv("SHOPEE_CHECK_COOKIE", "")
    push_local_check_candidate(candidates, seen, {
        "source": "env_cookie",
        "username": "SHOPEE_CHECK_COOKIE",
        "cookie": env_cookie,
        "account_id": "env",
    }, max_items, include_direct_bad=include_direct_bad, include_browser_bad=include_browser_bad)

    if len(candidates) >= max_items:
        return order_shopee_check_candidates(candidates)[:max_items]

    projection = {
        "cookie": 1,
        "cookie_f": 1,
        "spc_f": 1,
        "cookies": 1,
        "username": 1,
        "accountInfo": 1,
        "account_info": 1,
        "rawInput": 1,
        "phoneHint": 1,
        "proxy": 1,
        "lastChecked": 1,
        "productInspectLastUsedAt": 1,
    }
    query = {"cookie": {"$regex": "SPC_ST=", "$options": "i"}}
    per_collection = max_items * 2
    for col in shopee_session_account_cols:
        if len(candidates) >= max_items:
            break
        try:
            docs = await (
                col.find(query, projection)
                .sort([("productInspectLastUsedAt", -1), ("lastChecked", -1), ("_id", -1)])
                .limit(per_collection)
                .to_list(length=per_collection)
            )
        except Exception as e:
            logger.debug("Không đọc được accounts local để check SĐT: %s", e)
            continue

        db_name = ""
        try:
            db_name = col.database.name
        except Exception:
            db_name = ""
        for doc in docs:
            if len(candidates) >= max_items:
                break
            push_local_check_candidate(candidates, seen, {
                "source": f"account:{db_name}" if db_name else "account",
                "account_id": str(doc.get("_id") or ""),
                "username": shopee_account_doc_label(doc),
                "cookie": doc.get("cookie") or "",
                "cookie_f": doc.get("cookie_f") or doc.get("spc_f") or "",
                "proxy": doc.get("proxy") or "",
            }, max_items, include_direct_bad=include_direct_bad, include_browser_bad=include_browser_bad)

    if accounts_col is not None and len(candidates) < max_items:
        stock_projection = {
            "cookie": 1,
            "shopee_cookie": 1,
            "full_cookie": 1,
            "cookie_string": 1,
            "cookie_full": 1,
            "cookies_string": 1,
            "cookies": 1,
            "cookie_f": 1,
            "spc_f": 1,
            "username": 1,
            "name": 1,
            "acc_data": 1,
            "raw": 1,
            "data": 1,
            "email_data": 1,
            "status": 1,
            "imported_at": 1,
            "created_at": 1,
        }
        stock_limit = max(80, max_items * 20)
        try:
            stock_docs = await (
                accounts_col.find({}, stock_projection)
                .sort([("_id", -1)])
                .limit(stock_limit)
                .to_list(length=stock_limit)
            )
        except Exception as e:
            logger.debug("Không đọc được kho accounts để lấy session check SĐT: %s", e)
            stock_docs = []

        for doc in stock_docs:
            if len(candidates) >= max_items:
                break
            cookie = extract_shopee_cookie_from_doc(doc)
            if not cookie:
                continue
            push_local_check_candidate(candidates, seen, {
                "source": "stock:accounts",
                "account_id": str(doc.get("_id") or ""),
                "username": shopee_stock_doc_label(doc),
                "cookie": cookie,
                "cookie_f": doc.get("cookie_f") or doc.get("spc_f") or "",
            }, max_items, include_direct_bad=include_direct_bad, include_browser_bad=include_browser_bad)

    return order_shopee_check_candidates(candidates)[:max_items]

def attach_local_check_session(data: dict, candidate: dict, method: str) -> dict:
    result = dict(data or {})
    session = {
        "source": candidate.get("source") or method,
        "account_id": candidate.get("account_id") or "",
        "username": local_check_candidate_label(candidate),
    }
    if SHOPEE_CHECK_USE_STORED_PROXY and candidate.get("proxy"):
        session["proxy"] = mask_proxy_url(str(candidate.get("proxy") or ""))
    detail = result.get("result")
    if isinstance(detail, dict):
        detail["method"] = method
        detail["session"] = session
    result["session"] = session
    result["attempts"] = [{
        "source": method,
        "account_id": session.get("account_id"),
        "username": session.get("username"),
        "success": True,
        "error": "",
    }]
    return result

async def check_shopee_lookup_with_candidate(target: str, candidate: dict) -> dict:
    cookie = await hydrate_local_check_cookie_cached(
        candidate.get("cookie") or "",
        candidate.get("cookie_f") or "",
    )
    label = local_check_candidate_label(candidate)
    if not _load_shopee_pc_module(force_retry=True):
        detail = f": {_CHECK_PC_IMPORT_ERROR}" if _CHECK_PC_IMPORT_ERROR else ""
        return {"success": False, "error": f"missing shopee_check_pc{detail}", "attempts": []}

    async def _cookie():
        return cookie

    proxy_url = format_proxy_url(candidate.get("proxy") or "") if SHOPEE_CHECK_USE_STORED_PROXY else ""
    try:
        data = await _shopee_pc_check(
            target,
            _cookie,
            chrome_path=find_local_chrome_path() or "",
            headless=True,
            looks_phone_fn=looks_like_vn_phone,
            looks_email_fn=looks_like_email,
            allow_browser_fallback=True,
            fast_status=False,
            proxy_raw=proxy_url,
        )
        if data.get("success"):
            clear_shopee_check_candidate_bad(candidate, SHOPEE_CHECK_BROWSER_BAD_CACHE)
            return attach_local_check_session(data, candidate, "playwright_pc")
        if is_browser_session_failure(data.get("error") or ""):
            mark_shopee_check_candidate_bad(candidate, SHOPEE_CHECK_BROWSER_BAD_CACHE, data.get("error") or "browser_failed")
        attempt = {"source": "playwright_pc", "username": label, "success": False, "error": data.get("error") or "playwright_pc"}
        if proxy_url:
            attempt["proxy"] = mask_proxy_url(proxy_url)
        return {"success": False, "error": data.get("error") or "playwright_pc", "attempts": [attempt]}
    except Exception as e:
        error = str(e)[:180]
        if is_browser_session_failure(error):
            mark_shopee_check_candidate_bad(candidate, SHOPEE_CHECK_BROWSER_BAD_CACHE, error)
        return {"success": False, "error": error, "attempts": [{"source": "playwright_pc", "username": label, "success": False, "error": error}]}

    if False:
        try:
            proxy_url = format_proxy_url(candidate.get("proxy") or "") if SHOPEE_CHECK_USE_STORED_PROXY else ""
            ok, method, d1, d2, d1_s1 = False, "disabled", {}, {}, {}
            if ok:
                clear_shopee_check_candidate_bad(candidate, SHOPEE_CHECK_DIRECT_BAD_CACHE)
                data = shopee_lookup_result_from_raw(target, d1, d2, d1_s1)
                return attach_local_check_session(data, candidate, method)
            error = str(d1.get("error_msg") or d1.get("message") or d1.get("error") or method or "http_fast")
            if is_direct_session_failure(error):
                mark_shopee_check_candidate_bad(candidate, SHOPEE_CHECK_DIRECT_BAD_CACHE, error)
            attempt = {"source": method or "http_fast", "username": label, "success": False, "error": error}
            if proxy_url:
                attempt["proxy"] = mask_proxy_url(proxy_url)
            return {"success": False, "error": error, "attempts": [attempt]}
        except Exception as e:
            error = str(e)[:180]
            if is_direct_session_failure(error):
                mark_shopee_check_candidate_bad(candidate, SHOPEE_CHECK_DIRECT_BAD_CACHE, error)
            attempt = {"source": "http_fast", "username": label, "success": False, "error": error}
            if SHOPEE_CHECK_USE_STORED_PROXY and candidate.get("proxy"):
                attempt["proxy"] = mask_proxy_url(format_proxy_url(candidate.get("proxy") or ""))
            return {"success": False, "error": error, "attempts": [attempt]}

    return await check_shopee_lookup_fast_http(target, cookie_override=cookie, session_label=label)

async def check_shopee_lookup_fast_http(target: str, cookie_override: Optional[str] = None, session_label: str = "global_cookie") -> dict:
    return {"success": False, "error": "direct_http_disabled", "attempts": [{"source": "http_disabled", "success": False, "error": "disabled"}]}
    cookie = cookie_override or await get_global_shopee_scan_cookie() or os.getenv("SHOPEE_CHECK_COOKIE", "")
    if not cookie:
        return {"success": False, "error": "Chưa có cookie check Shopee", "attempts": [{"source": "httpx_fast", "success": False, "error": "missing_cookie"}]}

    payload = normalize_shopee_lookup_payload(target)
    headers = build_shopee_headers(cookie, referer="https://shopee.vn/buyer/login", api_source="pc")
    headers.setdefault("af-ac-enc-dat", "null")
    body1 = {
        "username": payload.get("username") or "",
        "phone": payload.get("phone") or "",
        "email": payload.get("email") or "",
        "scenario": 3,
        "client_type": 1,
        "support_login_methods": [1, 2, 4, 5, 7, 9, 11, 12, 13, 14],
    }
    timeout_value = min(max(0.6, float(SHOPEE_CHECK_FAST_TIMEOUT)), max(0.6, float(SHOPEE_CHECK_FAST_TIMEOUT_MAX)))
    request_timeout = httpx.Timeout(
        timeout_value,
        connect=min(0.6, timeout_value),
        read=timeout_value,
        write=min(0.6, timeout_value),
        pool=0.3,
    )
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=request_timeout, follow_redirects=True) as client:
            response = await client.post(
                "https://shopee.vn/api/v4/account/basic/check_account_exist",
                headers=headers,
                json=body1,
            )
            d1 = response.json()
            if d1.get("error") != 0:
                return {
                    "success": False,
                    "error": f"httpx_fast:{d1.get('error')}",
                    "http_status": response.status_code,
                    "attempts": [{"source": "httpx_fast", "success": False, "error": str(d1.get("error"))}],
                }

            d2 = {}
            nonce = (d1.get("data") or {}).get("acct_nonce")
            remaining = timeout_value - (time.perf_counter() - started)
            if nonce and remaining > 0.35:
                step2_body = {
                    "acct_nonce": nonce,
                    "support_login_methods": [1, 2, 4, 5, 7, 9, 11, 12, 13, 14],
                    "client_info": {
                        "device_model": "SM-G991B",
                        "client_type": 1,
                        "os_version": "13",
                        "device_fingerprint": "",
                    },
                }
                try:
                    step2_response = await asyncio.wait_for(
                        client.post(
                            "https://shopee.vn/api/v4/account/get_user_login_methods",
                            headers=headers,
                            json=step2_body,
                        ),
                        timeout=remaining,
                    )
                    d2 = step2_response.json()
                except Exception:
                    d2 = {}

            result = shopee_lookup_result_from_raw(target, d1, d2, {})
            result["fast_path"] = "httpx_fast"
            result = attach_local_check_session(
                result,
                {"source": "httpx_fast", "username": session_label, "cookie": cookie},
                "httpx_fast",
            )
            return result
    except httpx.TimeoutException:
        return {"success": False, "error": "httpx_fast_timeout", "attempts": [{"source": "httpx_fast", "success": False, "error": "timeout"}]}
    except Exception as e:
        return {"success": False, "error": f"httpx_fast:{str(e)[:120]}", "attempts": [{"source": "httpx_fast", "success": False, "error": str(e)[:120]}]}

async def get_shopee_check_browser_cookie_cached(force_refresh: bool = False) -> Tuple[str, Dict[str, Any]]:
    now_ts = time.time()
    cached_cookie = str(SHOPEE_CHECK_BROWSER_COOKIE_CACHE.get("cookie") or "")
    cached_candidate = SHOPEE_CHECK_BROWSER_COOKIE_CACHE.get("candidate") or {}
    cached_ts = float(SHOPEE_CHECK_BROWSER_COOKIE_CACHE.get("ts") or 0)
    if (
        not force_refresh
        and cached_cookie
        and now_ts - cached_ts <= max(1.0, SHOPEE_CHECK_BROWSER_COOKIE_CACHE_TTL)
    ):
        return cached_cookie, dict(cached_candidate)

    candidate: Dict[str, Any] = {}
    cookie = ""
    if SHOPEE_CHECK_PREFER_DATABASE_SESSION:
        candidate = await get_random_database_shopee_check_candidate()
    if candidate:
        cookie = await hydrate_local_check_cookie_cached(
            candidate.get("cookie") or "",
            candidate.get("cookie_f") or "",
        )
    if not cookie:
        cookie = await get_global_shopee_scan_cookie() or os.getenv("SHOPEE_CHECK_COOKIE", "")
        if cookie:
            candidate = {"source": "global_cookie", "username": "global_cookie", "cookie": cookie}
    if not cookie:
        candidates = await get_local_shopee_check_candidates(limit=1, include_direct_bad=True)
        if candidates:
            candidate = candidates[0]
            cookie = await hydrate_local_check_cookie_cached(
                candidate.get("cookie") or "",
                candidate.get("cookie_f") or "",
            )

    if cookie:
        SHOPEE_CHECK_BROWSER_COOKIE_CACHE.clear()
        SHOPEE_CHECK_BROWSER_COOKIE_CACHE.update({
            "ts": now_ts,
            "cookie": cookie,
            "candidate": dict(candidate),
        })
    return cookie, dict(candidate)

async def check_shopee_lookup_local_browser(target: str, fast_status: Optional[bool] = None) -> dict:
    use_fast_status = SHOPEE_CHECK_FAST_STATUS if fast_status is None else bool(fast_status)
    if not SHOPEE_CHECK_SUBPROCESS and not _load_shopee_pc_module(force_retry=True):
        detail = f": {_CHECK_PC_IMPORT_ERROR}" if _CHECK_PC_IMPORT_ERROR else ""
        return {"success": False, "error": f"Không có module shopee_check_pc{detail}", "attempts": []}

    browser_candidate: Dict[str, Any] = {}
    if SHOPEE_CHECK_SUBPROCESS:
        attempts: List[dict] = []
        last_data: dict = {}
        proxy_attempts = SHOPEE_CHECK_PROXY_RETRY_ATTEMPTS if SHOPEE_CHECK_USE_MONGO_PROXY else 0
        total_attempts = max(1, proxy_attempts + SHOPEE_CHECK_DATABASE_SESSION_ATTEMPTS)
        for retry_index in range(total_attempts):
            cookie, browser_candidate = await get_shopee_check_browser_cookie_cached(force_refresh=retry_index > 0)
            if not cookie:
                if not SHOPEE_CHECK_COOKIELESS_BROWSER:
                    return {"success": False, "error": "Chưa có cookie/session Shopee để check", "attempts": attempts}
                cookie, browser_candidate = "", {}
            proxy_url = await get_shopee_check_proxy() if retry_index < proxy_attempts else ""
            if retry_index < proxy_attempts and not proxy_url and SHOPEE_CHECK_USE_STORED_PROXY:
                proxy_url = format_proxy_url(browser_candidate.get("proxy") or "")
            request_cookie = build_proxy_safe_shopee_check_cookie(cookie) if proxy_url else cookie
            try:
                data = await get_shopee_check_worker().request(
                    {
                        "op": "check",
                        "target": target,
                        "cookie": request_cookie,
                        "chrome_path": find_local_chrome_path() or "",
                        "fast_status": use_fast_status,
                        "proxy": proxy_url,
                    },
                    timeout=min(
                        max(4.0, float(SHOPEE_CHECK_WORKER_TIMEOUT)),
                        max(6.0, float(SHOPEE_CHECK_PROXY_ATTEMPT_TIMEOUT)),
                    ),
                )
            except TimeoutError as e:
                err = str(e)[:180] or "Shopee worker timeout"
                data = {
                    "success": False,
                    "error": err,
                    "attempts": [{"source": "worker_timeout", "username": "browser_worker", "success": False, "error": "timeout"}],
                }
            except Exception as e:
                err = str(e)[:180] or type(e).__name__
                data = {
                    "success": False,
                    "error": f"worker:{err}",
                    "attempts": [{"source": "worker", "username": "browser_worker", "success": False, "error": err}],
                }

            data.pop("id", None)
            for item in data.get("attempts") or []:
                attempt_item = dict(item)
                if proxy_url:
                    attempt_item["proxy"] = mask_proxy_url(proxy_url)
                attempts.append(attempt_item)
            data["attempts"] = attempts
            last_data = data

            browser_cookie = str(data.get("cookie_string") or data.get("browser_cookie") or "")
            if browser_cookie and browser_candidate and not use_fast_status and not proxy_url:
                await persist_hydrated_shopee_check_cookie(browser_candidate, browser_cookie)
            if data.get("success"):
                if browser_candidate:
                    session = {
                        "source": browser_candidate.get("source") or "browser_worker",
                        "account_id": browser_candidate.get("account_id") or "",
                        "username": local_check_candidate_label(browser_candidate),
                        "worker_slot": data.get("worker_slot") or "",
                    }
                    if proxy_url:
                        session["proxy"] = mask_proxy_url(proxy_url)
                    data["session"] = session
                    if isinstance(data.get("result"), dict):
                        data["result"]["session"] = session
                return data

            retryable = is_shopee_browser_transport_failure(data)
            if retryable:
                await invalidate_shopee_check_proxy(proxy_url, data.get("error") or "browser_transport_failure")
                if not proxy_url and browser_candidate:
                    mark_shopee_check_candidate_bad(
                        browser_candidate,
                        SHOPEE_CHECK_BROWSER_BAD_CACHE,
                        data.get("error") or "browser_session_blocked",
                    )
                SHOPEE_CHECK_BROWSER_COOKIE_CACHE.clear()
                if retry_index + 1 < total_attempts:
                    await asyncio.sleep(min(0.8, 0.2 * (retry_index + 1)))
                    continue
            if browser_candidate and is_browser_session_failure(data.get("error") or ""):
                mark_shopee_check_candidate_bad(browser_candidate, SHOPEE_CHECK_BROWSER_BAD_CACHE, data.get("error") or "browser_failed")
                SHOPEE_CHECK_BROWSER_COOKIE_CACHE.clear()
            return data
        return last_data

    cookie, browser_candidate = await get_shopee_check_browser_cookie_cached()
    if not cookie and not SHOPEE_CHECK_COOKIELESS_BROWSER:
        return {"success": False, "error": "missing_cookie", "attempts": []}
    account_stored_proxy = format_proxy_url((browser_candidate or {}).get("proxy") or (browser_candidate or {}).get("formattedProxy") or "")
    proxy_url = account_stored_proxy or (await get_shopee_check_proxy())
    request_cookie = build_proxy_safe_shopee_check_cookie(cookie) if proxy_url else cookie

    async def _cookie():
        return request_cookie

    data = await _shopee_pc_check(
        target,
        _cookie,
        chrome_path=find_local_chrome_path() or "",
        headless=True,
        looks_phone_fn=looks_like_vn_phone,
        looks_email_fn=looks_like_email,
        allow_browser_fallback=True,
        fast_status=use_fast_status,
        proxy_raw=proxy_url,
    )
    browser_cookie = str(data.get("cookie_string") or data.get("browser_cookie") or "")
    if browser_cookie and browser_candidate and not proxy_url:
        await persist_hydrated_shopee_check_cookie(browser_candidate, browser_cookie)
    if data.get("success") and browser_candidate:
        clear_shopee_check_candidate_bad(browser_candidate, SHOPEE_CHECK_BROWSER_BAD_CACHE)
        session = {
            "source": browser_candidate.get("source") or "browser_fallback",
            "account_id": browser_candidate.get("account_id") or "",
            "username": local_check_candidate_label(browser_candidate),
        }
        if proxy_url:
            session["proxy"] = mask_proxy_url(proxy_url)
        data["session"] = session
        if isinstance(data.get("result"), dict):
            data["result"]["session"] = session
    elif browser_candidate and is_browser_session_failure(data.get("error") or ""):
        mark_shopee_check_candidate_bad(browser_candidate, SHOPEE_CHECK_BROWSER_BAD_CACHE, data.get("error") or "browser_failed")
        SHOPEE_CHECK_BROWSER_COOKIE_CACHE.clear()
    if is_shopee_browser_transport_failure(data):
        await invalidate_shopee_check_proxy(proxy_url, data.get("error") or "browser_transport_failure")
    return data

async def check_shopee_lookup_local_once(target: str) -> dict:
    candidates = await get_local_shopee_check_candidates()
    if not candidates:
        return {
            "success": False,
            "retryable": False,
            "error": "Không có session/cookie Shopee local để check. Admin cần quét QR hoặc lưu account có SPC_ST.",
            "attempts": [],
        }

    attempts: List[dict] = []
    batch_size = max(1, int(SHOPEE_CHECK_SESSION_BATCH_SIZE))
    last_error = ""
    for start in range(0, len(candidates), batch_size):
        batch = candidates[start:start + batch_size]
        tasks = [asyncio.create_task(check_shopee_lookup_with_candidate(target, candidate)) for candidate in batch]
        try:
            for finished in asyncio.as_completed(tasks):
                try:
                    data = await finished
                except Exception as e:
                    data = {"success": False, "error": str(e)[:180], "attempts": []}
                attempts.extend(data.get("attempts") or [])
                if data.get("success"):
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    data["attempts"] = attempts or data.get("attempts") or []
                    data["local_session_count"] = len(candidates)
                    return data
                last_error = str(data.get("error") or last_error or "")
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    blocked_count = sum(1 for attempt in attempts if re.search(r"90309999|captcha|forbidden|blocked|blocked_cache|HTTP\s*40[13]", str(attempt.get("error") or ""), re.I))
    error = last_error or "Tất cả session local đều chưa trả được dữ liệu Shopee"
    if blocked_count and blocked_count >= len(attempts):
        error = "Shopee đang chặn toàn bộ session local (403). Bot đã dừng retry để không spam API; hãy đổi/làm mới session hoặc IP."
    return {
        "success": False,
        "retryable": not (blocked_count and blocked_count >= len(attempts)),
        "error": error,
        "attempts": attempts,
        "local_session_count": len(candidates),
    }

def prepend_shopee_lookup_attempts(data: dict, attempts: List[dict]) -> dict:
    result = dict(data or {})
    previous = list(attempts or [])
    current = list(result.get("attempts") or [])
    if previous or current:
        result["attempts"] = previous + current
    return result

def shopee_check_warming_result(
    target: str,
    reason: str = "",
    *,
    source: str = "browser_warming",
    timeout: Optional[float] = None,
) -> dict:
    if not reason:
        reason = "Browser Shopee đang khởi động nền; bot sẽ tự thử lại ngay."
    if timeout is not None:
        reason = f"Browser Shopee chưa sẵn sàng sau {timeout:.1f}s; bot đang giữ worker chạy nền."
    return {
        "success": False,
        "retryable": True,
        "warming": True,
        "fallback": source,
        "error": reason,
        "attempts": [{
            "source": source,
            "username": "browser_worker",
            "success": False,
            "error": "warming",
        }],
    }

def is_shopee_browser_check_ready() -> bool:
    if SHOPEE_CHECK_SUBPROCESS and SHOPEE_CHECK_WORKER:
        return bool(SHOPEE_CHECK_WORKER.ready)
    if not _is_shopee_pc_ready and not _load_shopee_pc_module():
        return False
    try:
        return bool(_is_shopee_pc_ready())
    except Exception:
        return False

async def check_shopee_lookup_after_local_failure(
    target: str,
    local_data: Optional[dict] = None,
    telegram_id: Optional[int] = None,
    browser_task: Optional[asyncio.Task] = None,
    fast_status: Optional[bool] = None,
) -> dict:
    local_data = dict(local_data or {})
    local_attempts = list(local_data.get("attempts") or [])
    local_blocked = is_shopee_account_api_blocked(local_data)

    payload = build_webcheck_shopee_check_payload(target, telegram_id, fast_status)

    browser_data: dict = {}
    tried_ready_browser = False

    async def _await_browser_fallback(source: str) -> dict:
        try:
            if browser_task:
                return await browser_task
            return await check_shopee_lookup_local_browser(target, fast_status=fast_status)
        except Exception as e:
            return {
                "success": False,
                "error": str(e)[:180],
                "attempts": [{
                    "source": source,
                    "username": "browser_fallback",
                    "success": False,
                    "error": str(e)[:180],
                }],
            }

    if SHOPEE_ACCOUNT_BROWSER_FALLBACK and (browser_task or is_shopee_browser_check_ready()):
        tried_ready_browser = True
        browser_data = await _await_browser_fallback("browser_ready")
        if browser_data.get("success"):
            browser_data = prepend_shopee_lookup_attempts(browser_data, local_attempts)
            browser_data["fallback"] = browser_data.get("fallback") or "browser_ready"
            return browser_data

    web_data: dict = {}
    web_blocked = False
    # The web API runs from a different IP/fingerprint than the headless browser,
    # so it is the natural recovery when the browser is blocked (90309999). Try
    # it whenever the web fallback is enabled; only skip when explicitly told to
    # suppress it for a local block AND we are not configured to use it on block.
    should_try_web = SHOPEE_CHECK_WEB_FALLBACK and (
        SHOPEE_CHECK_WEB_ON_BLOCK
        or not (local_blocked and SHOPEE_CHECK_SKIP_WEB_WHEN_LOCAL_BLOCKED)
    )
    if should_try_web:
        web_data = {"success": False, "error": "webcheck_disabled", "attempts": []}
        web_data = prepend_shopee_lookup_attempts(web_data, local_attempts)
        web_blocked = is_shopee_account_api_blocked(web_data)
        if web_data.get("success"):
            if browser_task and not browser_task.done():
                browser_task.cancel()
            web_data["fallback"] = "web_api"
            return web_data

    if not SHOPEE_ACCOUNT_BROWSER_FALLBACK:
        if browser_task and not browser_task.done():
            browser_task.cancel()
        return web_data if web_data else local_data

    if not tried_ready_browser:
        browser_data = await _await_browser_fallback("browser")

    if browser_data.get("success"):
        browser_data = prepend_shopee_lookup_attempts(browser_data, web_data.get("attempts") or local_attempts)
        browser_data["fallback"] = "browser"
        return browser_data

    result = dict(web_data if web_data else local_data)
    attempts = list(result.get("attempts") or [])
    browser_attempts = list(browser_data.get("attempts") or [])
    if browser_attempts:
        attempts.extend(browser_attempts)
    elif browser_data.get("error"):
        attempts.append({
            "source": "browser",
            "username": "browser_fallback",
            "success": False,
            "error": browser_data.get("error"),
        })
    if attempts:
        result["attempts"] = attempts
    if local_blocked or web_blocked:
        result["error"] = f"Shopee chặn API check tài khoản; browser fallback chưa qua: {browser_data.get('error') or 'không rõ lỗi'}"
    return result

class ShopeeCheckWorkerClient:
    def __init__(self, slot: int = 0) -> None:
        self.slot = slot
        self.process: Optional[asyncio.subprocess.Process] = None
        self.pending: Dict[str, asyncio.Future] = {}
        self.request_id = itertools.count(1)
        self.start_lock: Optional[asyncio.Lock] = None
        self.request_lock: Optional[asyncio.Lock] = None
        self.write_lock: Optional[asyncio.Lock] = None
        self.reader_task: Optional[asyncio.Task] = None
        self.stderr_task: Optional[asyncio.Task] = None
        self.ready = False
        self.consecutive_timeouts = 0

    def _lock(self, attr: str) -> asyncio.Lock:
        lock = getattr(self, attr)
        if lock is None:
            lock = asyncio.Lock()
            setattr(self, attr, lock)
        return lock

    async def ensure_started(self) -> None:
        async with self._lock("start_lock"):
            if self.process and self.process.returncode is None:
                return
            await self.close(kill=True)
            base_dir = os.path.dirname(os.path.abspath(__file__))
            light_worker_path = os.path.join(base_dir, "shopee_check_worker.py")
            if os.path.exists(light_worker_path):
                worker_cmd = [sys.executable, light_worker_path]
            else:
                worker_cmd = [sys.executable, os.path.abspath(__file__), "--shopee-check-worker"]
            env = os.environ.copy()
            env["BOT_TOKEN"] = ""
            env["MONGO_URI"] = ""
            env["BANK_TOKEN"] = ""
            env["SHOPEE_WORKER_MODE"] = "1"
            env["SHOPEE_CHECK_SUBPROCESS"] = "false"
            env["SHOPEE_WORKER_CONCURRENCY"] = "1"
            env["SHOPEE_BROWSER_PAGE_CONCURRENCY"] = "1"
            env["SHOPEE_BROWSER_WORKER_SLOT"] = str(self.slot)
            env.setdefault("RENDER", "true" if IS_RENDER_RUNTIME else "false")
            env.setdefault("SHOPEE_BROWSER_SINGLE_PROCESS", "false")
            env.setdefault("SHOPEE_BROWSER_NAV_TIMEOUT", "0")
            env.setdefault("SHOPEE_BROWSER_LAUNCH_TIMEOUT", "10")
            preexec_fn = None
            if os.name != "nt" and SHOPEE_CHECK_WORKER_NICE and hasattr(os, "nice"):
                nice_value = int(SHOPEE_CHECK_WORKER_NICE)
                preexec_fn = lambda: os.nice(nice_value)
            self.process = await asyncio.create_subprocess_exec(
                *worker_cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=base_dir,
                env=env,
                preexec_fn=preexec_fn,
            )
            self.reader_task = asyncio.create_task(self._reader_loop())
            self.stderr_task = asyncio.create_task(self._stderr_loop())

    async def _reader_loop(self) -> None:
        assert self.process and self.process.stdout
        try:
            while True:
                line = await self.process.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                try:
                    data = json.loads(text)
                except Exception as exc:
                    start = text.find("{")
                    end = text.rfind("}")
                    if start >= 0 and end > start:
                        try:
                            data = json.loads(text[start:end + 1])
                        except Exception:
                            logger.warning("Shopee worker trả JSON lỗi: %s", exc)
                            continue
                    else:
                        logger.warning("Shopee worker trả JSON lỗi: %s", exc)
                        continue
                req_id = str(data.get("id") or "")
                fut = self.pending.pop(req_id, None)
                if fut and not fut.done():
                    fut.set_result(data)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Shopee worker reader lỗi: %s", exc)
        finally:
            self.ready = False
            for fut in list(self.pending.values()):
                if not fut.done():
                    fut.set_exception(RuntimeError("Shopee worker đã dừng"))
            self.pending.clear()

    async def _stderr_loop(self) -> None:
        if not self.process or not self.process.stderr:
            return
        try:
            while True:
                line = await self.process.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    logger.info("Shopee worker %s: %s", self.slot, text[:400])
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def request(self, payload: Dict[str, Any], timeout: float = 0) -> dict:
        async with self._lock("request_lock"):
            return await self._request_unlocked(payload, timeout=timeout)

    async def _request_unlocked(self, payload: Dict[str, Any], timeout: float = 0) -> dict:
        await self.ensure_started()
        if not self.process or not self.process.stdin:
            raise RuntimeError("Không mở được Shopee worker")
        req_id = str(next(self.request_id))
        payload = dict(payload)
        payload["id"] = req_id
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.pending[req_id] = fut
        raw = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            async with self._lock("write_lock"):
                self.process.stdin.write(raw)
                await self.process.stdin.drain()
            if timeout and float(timeout) > 0:
                data = await asyncio.wait_for(fut, timeout=max(0.8, float(timeout)))
            else:
                data = await fut
            self.ready = bool(data.get("ready") or data.get("success"))
            self.consecutive_timeouts = 0
            return data
        except asyncio.CancelledError:
            self.pending.pop(req_id, None)
            if not fut.done():
                fut.cancel()
            await self.close(kill=True)
            raise
        except asyncio.TimeoutError:
            self.pending.pop(req_id, None)
            self.consecutive_timeouts += 1
            self.ready = False
            await self.close(kill=True)
            raise TimeoutError(f"Shopee worker timeout {float(timeout):.1f}s")
        except Exception as exc:
            self.pending.pop(req_id, None)
            if self.process and (
                self.process.returncode is not None
                or re.search(r"worker đã dừng|broken pipe|connection lost|closed", str(exc), flags=re.I)
            ):
                await self.close(kill=True)
            raise

    async def close(self, kill: bool = False) -> None:
        tasks = [task for task in (self.reader_task, self.stderr_task) if task and not task.done()]
        if self.process and self.process.stdin:
            try:
                self.process.stdin.close()
            except Exception:
                pass
        if self.process and self.process.returncode is None:
            try:
                if kill:
                    self.process.kill()
                else:
                    self.process.terminate()
                await asyncio.wait_for(self.process.wait(), timeout=2.0)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass
        if tasks:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.reader_task = None
        self.stderr_task = None
        self.process = None
        self.ready = False

class ShopeeCheckWorkerPool:
    def __init__(self, size: int) -> None:
        self.size = max(1, int(size))
        self.workers: List[ShopeeCheckWorkerClient] = []
        self.available: Optional[asyncio.Queue] = None
        self.init_lock: Optional[asyncio.Lock] = None

    @property
    def ready(self) -> bool:
        return any(worker.ready for worker in self.workers)

    @property
    def ready_count(self) -> int:
        return sum(1 for worker in self.workers if worker.ready)

    async def ensure_initialized(self) -> None:
        if self.available is not None and len(self.workers) == self.size:
            return
        if self.init_lock is None:
            self.init_lock = asyncio.Lock()
        async with self.init_lock:
            if self.available is not None and len(self.workers) == self.size:
                return
            self.workers = [ShopeeCheckWorkerClient(slot=index + 1) for index in range(self.size)]
            self.available = asyncio.Queue(maxsize=self.size)
            for worker in self.workers:
                self.available.put_nowait(worker)

    async def warmup_all(self, payload: Dict[str, Any], timeout: float) -> dict:
        await self.ensure_initialized()
        warmup_workers = self.workers[:SHOPEE_CHECK_WARMUP_WORKERS]

        async def warm(worker: ShopeeCheckWorkerClient) -> dict:
            # Tránh spike CPU khi khởi động đồng thời toàn bộ Chromium.
            await asyncio.sleep(max(0, worker.slot - 1) * 0.2)
            return await worker.request(payload, timeout=timeout)

        results = await asyncio.gather(*(warm(worker) for worker in warmup_workers), return_exceptions=True)
        ready_count = sum(
            1 for result in results
            if isinstance(result, dict) and (result.get("ok") or result.get("ready"))
        )
        return {
            "ok": ready_count > 0,
            "ready": ready_count > 0,
            "workers_ready": ready_count,
            "workers_total": self.size,
        }

    async def request(self, payload: Dict[str, Any], timeout: float = 0) -> dict:
        op = str(payload.get("op") or "").strip().lower()
        if op == "warmup":
            return await self.warmup_all(payload, timeout=max(8.0, float(timeout or SHOPEE_CHECK_WARMUP_TIMEOUT)))

        await self.ensure_initialized()
        assert self.available is not None
        worker = await self.available.get()
        try:
            result = await worker.request(payload, timeout=timeout)
            result["worker_slot"] = worker.slot
            result["workers_ready"] = self.ready_count
            result["workers_total"] = self.size
            return result
        finally:
            self.available.put_nowait(worker)

    async def close(self, kill: bool = False) -> None:
        await self.ensure_initialized()
        await asyncio.gather(*(worker.close(kill=kill) for worker in self.workers), return_exceptions=True)

def get_shopee_check_worker() -> ShopeeCheckWorkerPool:
    global SHOPEE_CHECK_WORKER
    if SHOPEE_CHECK_WORKER is None:
        SHOPEE_CHECK_WORKER = ShopeeCheckWorkerPool(SHOPEE_BROWSER_POOL_SIZE)
    return SHOPEE_CHECK_WORKER

def get_shopee_check_semaphore() -> asyncio.Semaphore:
    global SHOPEE_CHECK_SEMAPHORE
    if SHOPEE_CHECK_SEMAPHORE is None:
        SHOPEE_CHECK_SEMAPHORE = asyncio.Semaphore(max(1, SHOPEE_CHECK_CONCURRENCY))
    return SHOPEE_CHECK_SEMAPHORE

def schedule_shopee_check_warmup() -> Optional[asyncio.Task]:
    global SHOPEE_CHECK_WARMUP_TASK
    if not SHOPEE_CHECK_WARMUP:
        return None
    if not SHOPEE_CHECK_SUBPROCESS and not _load_shopee_pc_module():
        return None
    if SHOPEE_CHECK_WARMUP_TASK and not SHOPEE_CHECK_WARMUP_TASK.done():
        return SHOPEE_CHECK_WARMUP_TASK
    SHOPEE_CHECK_WARMUP_TASK = asyncio.create_task(ensure_shopee_check_ready_with_retries())
    return SHOPEE_CHECK_WARMUP_TASK

def consume_task_exception(task: asyncio.Task) -> None:
    try:
        task.exception()
    except asyncio.CancelledError:
        pass
    except Exception:
        pass

async def check_shopee_lookup_web_first(
    target: str,
    telegram_id: Optional[int] = None,
    fast_status: Optional[bool] = None,
) -> Optional[dict]:
    return None
    """Call the web API directly (Vercel IP + DB sessions). Returns the result
    dict on success, or None when it could not produce a usable answer (so the
    caller falls back to the browser path)."""
    payload = build_webcheck_shopee_check_payload(target, telegram_id, fast_status)
    last_data: Optional[dict] = None
    attempts = max(1, int(SHOPEE_CHECK_WEB_RETRIES or 1))
    for attempt in range(1, attempts + 1):
        try:
            api_timeout = 7.5 if (fast_status is None or bool(fast_status)) else max(10.0, float(SHOPEE_CHECK_WEB_FALLBACK_TIMEOUT))
            data = {"success": False, "error": "webcheck_disabled", "attempts": []}
        except Exception as e:
            logger.warning("Web-first check lỗi: %s", e)
            data = {
                "success": False,
                "error": f"Web API exception: {str(e)[:160]}",
                "attempts": [{"source": "web_api", "success": False, "error": str(e)[:180]}],
            }
        if isinstance(data, dict):
            data["fallback"] = data.get("fallback") or "web_api"
            if not data.get("attempts") and data.get("error"):
                data["attempts"] = [{"source": "web_api", "success": False, "error": str(data.get("error"))[:180]}]
            if attempt > 1:
                data["web_retry_attempt"] = attempt
            if data.get("success"):
                return data
            last_data = data
            if attempt < attempts and is_shopee_account_api_blocked(data):
                await asyncio.sleep(min(1.5, 0.45 * attempt))
                continue
            break
    return last_data

async def _check_shopee_lookup_primary_impl(
    target: str,
    telegram_id: Optional[int] = None,
    fast_status: Optional[bool] = None,
) -> dict:
    """Check Shopee bằng cách chạy SONG SONG mọi phương thức rồi lấy kết quả
    THÀNH CÔNG đầu tiên.

    Thiết kế mới (sửa lỗi kẹt "ĐANG CHUẨN BỊ CHECK"):
      • Chạy đồng thời các nguồn đang bật: direct-HTTP qua session local đã
        đăng nhập và headless browser. Web API vẫn chỉ tham gia nếu bật lại
        SHOPEE_CHECK_WEB_FALLBACK trong code.
      • Trả về NGAY khi có nguồn đầu tiên thành công → tốc độ nhanh.
      • LUÔN trả về kết quả dứt khoát trong giới hạn thời gian; KHÔNG bao giờ
        trả "warming" cho người dùng nên không còn vòng lặp 76s.
      • Mọi nguồn parse cùng một response Shopee nên kết quả không lệch nhau.
    """
    use_fast_status = SHOPEE_CHECK_FAST_STATUS if fast_status is None else bool(fast_status)
    cached = get_cached_shopee_lookup(target, require_full=not use_fast_status)
    if cached:
        return cached

    web_first_data: Optional[dict] = None
    if SHOPEE_CHECK_WEB_FIRST and SHOPEE_CHECK_WEB_FALLBACK:
        web_first_data = await check_shopee_lookup_web_first(target, telegram_id, fast_status=use_fast_status)
        if isinstance(web_first_data, dict) and web_first_data.get("success"):
            web_first_data["round"] = 0
            web_first_data["fallback"] = web_first_data.get("fallback") or "web_api"
            set_cached_shopee_lookup(target, web_first_data)
            return web_first_data

    if SHOPEE_ACCOUNT_BROWSER_FALLBACK and not SHOPEE_CHECK_SUBPROCESS:
        _load_shopee_pc_module()
    browser_available = SHOPEE_ACCOUNT_BROWSER_FALLBACK and (_shopee_pc_check or SHOPEE_CHECK_SUBPROCESS)
    browser_ready = SHOPEE_ACCOUNT_BROWSER_FALLBACK and is_shopee_browser_check_ready()
    render_local_first = bool(SHOPEE_CHECK_RENDER_LOCAL_FIRST and browser_available)

    tasks: Dict[str, asyncio.Task] = {}
    # Local candidate checks also use Playwright. Racing them with every
    # candidate multiplies Chrome launches by target_count * candidate_count and
    # can exhaust Windows pagefile. Use the bounded independent browser-worker
    # pool when available; only fall back to candidate rotation when it is not.
    if browser_available:
        tasks["browser"] = asyncio.create_task(check_shopee_lookup_local_browser(target, fast_status=use_fast_status))
    else:
        tasks["local"] = asyncio.create_task(check_shopee_lookup_local_once(target))
    if (
        SHOPEE_CHECK_WEB_FALLBACK
        and not web_first_data
        and (SHOPEE_CHECK_ALLOW_WEB_RACE or not render_local_first)
        and not (browser_ready and SHOPEE_CHECK_SKIP_WEB_WHEN_BROWSER_READY)
    ):
        tasks["web"] = asyncio.create_task(check_shopee_lookup_web_first(target, telegram_id, fast_status=use_fast_status))
    if not tasks:
        tasks["local"] = asyncio.create_task(check_shopee_lookup_local_once(target))

    for task in tasks.values():
        task.add_done_callback(consume_task_exception)
    task_source = {task: source for source, task in tasks.items()}

    # Ngân sách thời gian cho 1 lần check (chỉ là cận trên khi KHÔNG có nguồn
    # nào thành công sớm). Browser lạnh được để chạy nền thay vì kéo response
    # người dùng tới worker timeout.
    web_budget = max(0.5, float(SHOPEE_CHECK_WEB_FALLBACK_TIMEOUT)) if "web" in tasks else 0.0
    local_budget = min(max(0.8, float(SHOPEE_CHECK_QUICK_BUDGET)), 3.0) if "local" in tasks else 0.0
    quick_budget = max(0.8, min(max(0.8, float(SHOPEE_CHECK_QUICK_BUDGET)), 3.0), web_budget, local_budget)
    cold_browser_race = "browser" in tasks and not browser_ready and bool(set(tasks) - {"browser"})
    if "browser" in tasks and browser_ready:
        budget = max(quick_budget, max(4.0, float(SHOPEE_CHECK_WORKER_TIMEOUT)) + 1.0)
    elif cold_browser_race:
        cold_limit = SHOPEE_CHECK_FAST_STATUS_COLD_TIMEOUT if use_fast_status else SHOPEE_CHECK_COLD_BROWSER_TIMEOUT
        budget = max(quick_budget, max(0.8, float(cold_limit)))
    elif "browser" in tasks:
        budget = max(4.0, float(SHOPEE_CHECK_WORKER_TIMEOUT)) + 1.0
    else:
        budget = quick_budget
    loop = asyncio.get_event_loop()
    started_at = loop.time()
    deadline = started_at + budget
    cold_browser_deadline = (
        started_at + max(0.8, float(SHOPEE_CHECK_COLD_BROWSER_TIMEOUT))
        if cold_browser_race else None
    )

    best_failure: Optional[dict] = web_first_data if isinstance(web_first_data, dict) else None
    best_failure_source = "web" if best_failure else ""
    blocked_seen = bool(best_failure and is_shopee_account_api_blocked(best_failure))
    pending = set(tasks.values())

    def _strip_warming(data: dict) -> dict:
        cleaned = dict(data or {})
        cleaned["success"] = False
        cleaned.pop("warming", None)
        cleaned.pop("retryable", None)
        return cleaned

    def _failure_has_detail(data: Optional[dict]) -> bool:
        if not isinstance(data, dict):
            return False
        if str(data.get("error") or "").strip():
            return True
        return any(str(item.get("error") or "").strip() for item in data.get("attempts") or [])

    def _should_replace_failure(source: str, data: dict) -> bool:
        if best_failure is None:
            return True
        if _failure_has_detail(best_failure) and not _failure_has_detail(data):
            return False
        if data.get("attempts") and not (best_failure.get("attempts")):
            return True
        if best_failure_source == "web" and source in {"local", "browser"}:
            return True
        return False

    try:
        while pending:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            done, pending = await asyncio.wait(
                pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                break
            for finished in done:
                source = task_source.get(finished, "race")
                try:
                    data = finished.result()
                except asyncio.CancelledError:
                    continue
                except Exception as e:
                    data = {
                        "success": False,
                        "error": str(e)[:180],
                        "attempts": [{"source": source, "success": False, "error": str(e)[:180]}],
                    }
                if not data:
                    continue
                if data.get("success"):
                    for other in pending:
                        other.cancel()
                    data = dict(data)
                    data["round"] = 0
                    data["fallback"] = data.get("fallback") or source
                    set_cached_shopee_lookup(target, data)
                    return data
                # Browser nguội trả "warming": bỏ qua, chờ nguồn khác trả lời.
                if data.get("warming"):
                    continue
                if is_shopee_account_api_blocked(data):
                    blocked_seen = True
                if _should_replace_failure(source, data):
                    best_failure = data
                    best_failure_source = source
            if (
                cold_browser_deadline is not None
                and pending
                and all(task_source.get(task) == "browser" for task in pending)
                and best_failure is not None
            ):
                if blocked_seen and SHOPEE_CHECK_WAIT_BROWSER_ON_BLOCK:
                    browser_block_budget = min(
                        max(4.0, float(SHOPEE_CHECK_BLOCKED_BROWSER_TIMEOUT)),
                        max(4.0, float(SHOPEE_CHECK_WORKER_TIMEOUT)),
                    )
                    deadline = max(deadline, started_at + browser_block_budget)
                else:
                    deadline = min(deadline, cold_browser_deadline)
    finally:
        # Không để browser task quá hạn tiếp tục chạy nền. Khi người dùng gửi
        # liên tục, các task bị bỏ lại sẽ tích lũy và làm CPU/pagefile tăng vọt.
        for task in pending:
            if not task.done():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    # Không nguồn nào thành công trong ngân sách → trả lỗi RÕ RÀNG (không warming).
    if not browser_ready:
        schedule_shopee_check_warmup()

    result = _strip_warming(best_failure or {
        "success": False,
        "error": "Tất cả phương thức check Shopee đều chưa trả được dữ liệu.",
        "attempts": [],
    })
    if blocked_seen and is_shopee_account_api_blocked(result):
        result["error"] = (
            "Shopee đang chặn IP/session hiện tại (mã 90309999/403). "
            "Hãy làm mới cookie/session (quét QR) hoặc đổi IP/proxy rồi thử lại."
        )
    result.setdefault("fallback", "race")
    return result

async def check_shopee_lookup_primary(
    target: str,
    telegram_id: Optional[int] = None,
    fast_status: Optional[bool] = None,
) -> dict:
    key = shopee_lookup_cache_key(target)
    use_fast_status = SHOPEE_CHECK_FAST_STATUS if fast_status is None else bool(fast_status)
    cached = get_cached_shopee_lookup(target, require_full=not use_fast_status)
    if cached:
        return cached
    db_cached = await get_persisted_cached_shopee_lookup(target, require_full=not use_fast_status)
    if db_cached:
        return db_cached
    inflight_key = key if use_fast_status else f"{key}:full"
    current = SHOPEE_LOOKUP_INFLIGHT.get(inflight_key)
    if current:
        # Cùng một số đang được check → bám theo task đang chạy để lấy đúng kết
        # quả thay vì gọi trùng. Impl mới đã tự giới hạn thời gian nên cứ chờ
        # tới khi có kết quả dứt khoát (không trả "warming" nữa).
        try:
            data = dict(await asyncio.shield(current))
            if data.get("success"):
                set_cached_shopee_lookup(target, data)
                await set_persisted_cached_shopee_lookup(target, data)
            return data
        except asyncio.CancelledError:
            raise
        except Exception as e:
            SHOPEE_LOOKUP_INFLIGHT.pop(inflight_key, None)
            err = str(e)[:180] or type(e).__name__
            return {
                "success": False,
                "error": err,
                "attempts": [{
                    "source": "inflight",
                    "username": "browser_fallback",
                    "success": False,
                    "error": err,
                }],
            }
        finally:
            if current.done() and SHOPEE_LOOKUP_INFLIGHT.get(inflight_key) is current:
                SHOPEE_LOOKUP_INFLIGHT.pop(inflight_key, None)

    async def _bounded_check() -> dict:
        async with get_shopee_check_semaphore():
            return await _check_shopee_lookup_primary_impl(target, telegram_id, fast_status=use_fast_status)

    task = asyncio.create_task(_bounded_check())
    SHOPEE_LOOKUP_INFLIGHT[inflight_key] = task
    try:
        data = dict(await task)
        if data.get("success"):
            set_cached_shopee_lookup(target, data)
            await set_persisted_cached_shopee_lookup(target, data)
        return data
    finally:
        if SHOPEE_LOOKUP_INFLIGHT.get(inflight_key) is task:
            SHOPEE_LOOKUP_INFLIGHT.pop(inflight_key, None)

async def ensure_shopee_check_ready_once() -> bool:
    async def _cookie():
        cookie, _candidate = await get_shopee_check_browser_cookie_cached()
        return cookie

    try:
        # Cookie-first warmup so the warmed session already carries a real
        # logged-in cookie (matches the check path and reduces 90309999 blocks).
        cookie = await _cookie()
        if not cookie and not SHOPEE_CHECK_COOKIELESS_BROWSER:
            logger.warning("Không warm-up Shopee check vì chưa có cookie/session.")
            return False
        proxy_url = await get_shopee_check_proxy()
        warmup_cookie = build_proxy_safe_shopee_check_cookie(cookie) if proxy_url else cookie
        if SHOPEE_CHECK_SUBPROCESS:
            data = await get_shopee_check_worker().request(
                {
                    "op": "warmup",
                    "cookie": warmup_cookie,
                    "chrome_path": find_local_chrome_path() or "",
                    "proxy": proxy_url,
                },
                timeout=max(8.0, float(SHOPEE_CHECK_WARMUP_TIMEOUT)),
            )
            ok = bool(data.get("ok") or data.get("ready"))
            if ok:
                logger.info("Shopee check worker đã warm-up xong.")
            return ok
        if not _load_shopee_pc_module(force_retry=True):
            logger.warning("Không import được shopee_check_pc để warm-up: %s", _CHECK_PC_IMPORT_ERROR)
            return False
        await asyncio.wait_for(
            _warmup_shopee_pc(
                lambda: warmup_cookie,
                chrome_path=find_local_chrome_path() or "",
                headless=True,
                proxy_raw=proxy_url,
            ),
            timeout=max(8.0, float(SHOPEE_CHECK_WARMUP_TIMEOUT)),
        )
        logger.info("Shopee check browser đã warm-up xong.")
        return True
    except Exception as e:
        logger.warning(f"Warm-up Shopee check không hoàn tất: {e}")
        return False

async def ensure_shopee_check_ready_with_retries() -> bool:
    attempts = max(1, int(SHOPEE_CHECK_STARTUP_RETRIES or 1))
    for attempt in range(1, attempts + 1):
        if await ensure_shopee_check_ready_once():
            return True
        if attempt < attempts:
            await asyncio.sleep(max(0.2, float(SHOPEE_CHECK_STARTUP_RETRY_DELAY)))
    return False

async def warmup_shopee_check_worker(app: Application) -> None:
    if not SHOPEE_CHECK_WARMUP:
        return
    if not SHOPEE_CHECK_SUBPROCESS and not _load_shopee_pc_module():
        return
    await ensure_shopee_check_ready_with_retries()

async def delayed_shopee_check_warmup_worker(app: Application) -> None:
    await asyncio.sleep(max(0.0, float(SHOPEE_CHECK_BACKGROUND_WARMUP_DELAY)))
    await warmup_shopee_check_worker(app)

async def shopee_check_keepalive_worker(app: Application) -> None:
    if not SHOPEE_CHECK_KEEPALIVE or not SHOPEE_CHECK_WARMUP:
        return
    if not SHOPEE_CHECK_SUBPROCESS and not _load_shopee_pc_module():
        return
    interval = max(5.0, float(SHOPEE_CHECK_KEEPALIVE_INTERVAL))
    async def _cookie():
        cookie, _candidate = await get_shopee_check_browser_cookie_cached()
        return cookie

    while True:
        try:
            if _keepalive_shopee_pc and is_shopee_browser_check_ready():
                ok = await asyncio.wait_for(
                    _keepalive_shopee_pc(_cookie, chrome_path=find_local_chrome_path() or "", headless=True),
                    timeout=max(3.0, float(SHOPEE_ACCOUNT_BROWSER_TIMEOUT), float(SHOPEE_CHECK_LOCAL_TIMEOUT)),
                )
                if not ok:
                    SHOPEE_CHECK_BROWSER_COOKIE_CACHE.clear()
                    await ensure_shopee_check_ready_with_retries()
            else:
                await ensure_shopee_check_ready_with_retries()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("Shopee check keepalive lỗi: %s", e)
        await asyncio.sleep(interval)


async def run_startup_verification(app: Application) -> None:
    # Đợi bot và database ổn định
    await asyncio.sleep(8.0)
    logger.info("Bắt đầu chạy thử check 10 số điện thoại...")
    test_numbers = [
        "0987654321", "0901234567", "0912345678", "0934567890", "0976543210",
        "0981112222", "0963334444", "0975556666", "0987778888", "0909990000"
    ]
    
    lines = [
        "🧪 <b>BẢN TEST THỬ 10 SỐ ĐIỆN THOẠI</b>",
        "━━━━━━━━━━━━━━━━━"
    ]
    
    for i, num in enumerate(test_numbers, 1):
        try:
            logger.info(f"Đang check thử số {i}/10: {num}")
            data = await check_shopee_lookup_primary(num, fast_status=True)
            success = data.get("success", False)
            if success:
                result = data.get("result") or data
                exist = result.get("exist") or False
                if exist:
                    user = result.get("user") or {}
                    username = user.get("username") or ""
                    status = user.get("status")
                    status_text = "F02" if status == 2 else "Live"
                    masked_phone = result.get("masked_phone") or user.get("masked_phone") or ""
                    masked_email = result.get("masked_email") or user.get("masked_email") or ""
                    lines.append(f"{i}. <code>{num}</code>: ✅ Đã liên kết ({status_text}) | 👤 {username} | 📞 {masked_phone} | ✉️ {masked_email}")
                else:
                    lines.append(f"{i}. <code>{num}</code>: 🧼 Chưa liên kết")
            else:
                err = data.get("error") or "Lỗi không xác định"
                lines.append(f"{i}. <code>{num}</code>: ❌ Lỗi: <code>{err[:100]}</code>")
        except Exception as e:
            lines.append(f"{i}. <code>{num}</code>: ❌ Exception: <code>{str(e)[:100]}</code>")
        await asyncio.sleep(1.0)
        
    lines.append("━━━━━━━━━━━━━━━━━")
    lines.append("🤖 <i>Bot đã vận hành bình thường!</i>")
    
    report_text = "\n".join(lines)
    
    if MAIN_ADMIN_ID:
        try:
            await app.bot.send_message(
                chat_id=MAIN_ADMIN_ID,
                text=report_text,
                parse_mode=ParseMode.HTML
            )
            logger.info("Đã gửi báo cáo test 10 số cho admin chính.")
        except Exception as e:
            logger.error(f"Lỗi khi gửi báo cáo cho admin chính: {e}")

async def bot_post_init(app: Application) -> None:
    global BOT_POST_INIT_DONE, SHOPEE_CHECK_KEEPALIVE_TASK
    if BOT_POST_INIT_DONE:
        return
    BOT_POST_INIT_DONE = True
    await init_db(app)
    if SHOPEE_CHECK_WARMUP and SHOPEE_CHECK_STARTUP_WAIT_READY and not IS_RENDER_RUNTIME:
        await ensure_shopee_check_ready_with_retries()
    if SHOPEE_CHECK_WARMUP and SHOPEE_CHECK_KEEPALIVE:
        if not SHOPEE_CHECK_KEEPALIVE_TASK or SHOPEE_CHECK_KEEPALIVE_TASK.done():
            SHOPEE_CHECK_KEEPALIVE_TASK = app.create_task(shopee_check_keepalive_worker(app))
    elif SHOPEE_CHECK_WARMUP and SHOPEE_CHECK_BACKGROUND_WARMUP:
        app.create_task(delayed_shopee_check_warmup_worker(app))
    elif SHOPEE_CHECK_WARMUP:
        app.create_task(warmup_shopee_check_worker(app))



async def auto_check_sdt_message(update: Update, context: ContextTypes.DEFAULT_TYPE, target: Any) -> bool:
    if not target:
        return False
    raw_targets = target if isinstance(target, list) else [str(target)]
    targets = [str(item).strip() for item in raw_targets if str(item or "").strip()]
    if not targets:
        return False
    limited_count = max(0, len(targets) - SHOPEE_CHECK_BATCH_MAX)
    targets = targets[:SHOPEE_CHECK_BATCH_MAX]
    chat_id = update.effective_chat.id if update.effective_chat else update.message.chat_id
    user_id = update.effective_user.id if update.effective_user else chat_id

    active_batch_size = SHOPEE_ACTIVE_BATCH_USERS.get(user_id)
    if active_batch_size:
        if not SHOPEE_BATCH_BLOCK_NOTIFIED_USERS.get(user_id):
            SHOPEE_BATCH_BLOCK_NOTIFIED_USERS[user_id] = True
            try:
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=(
                        f"{H_WARN} Bạn đang có một lượt check <b>{active_batch_size}</b> SĐT/email chạy song song.\n"
                        f"{H_WAIT} Vui lòng chờ lượt hiện tại hoàn tất rồi gửi lượt check tiếp theo."
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except Exception as exc:
                logger.warning("Không gửi được cảnh báo khóa batch Shopee cho user %s: %s", user_id, exc)
        return True

    if len(targets) == 1:
        single_target = targets[0]
        msg = await context.bot.send_message(
            chat_id=chat_id,
            text=format_shopee_check_wait_message(single_target),
            parse_mode=ParseMode.HTML,
        )

        async def run_single_check() -> None:
            try:
                started = time.perf_counter()
                data = await check_shopee_lookup_primary(
                    single_target,
                    update.effective_user.id if update.effective_user else None,
                    fast_status=False,
                )
                data["elapsed_seconds"] = round(time.perf_counter() - started, 3)
                data["elapsed_ms"] = int(data["elapsed_seconds"] * 1000)
                await msg.edit_text(
                    format_shopee_account_check_result(single_target, data),
                    parse_mode=ParseMode.HTML,
                )
            except Exception as e:
                logger.error(f"Lỗi check Shopee: {e}", exc_info=True)
                await msg.edit_text(
                    f"{H_WARN} <b>Lỗi check Shopee:</b> <code>{html.escape(str(e)[:180])}</code>",
                    parse_mode=ParseMode.HTML,
                )

        try:
            if context.application:
                context.application.create_task(run_single_check())
            else:
                asyncio.create_task(run_single_check())
        except Exception as e:
            logger.error(f"Không tạo được task check Shopee: {e}", exc_info=True)
            await msg.edit_text(
                f"{H_WARN} <b>Lỗi check Shopee:</b> <code>{html.escape(str(e)[:180])}</code>",
                parse_mode=ParseMode.HTML,
            )
        return True

    # Claim before the first await so concurrent Telegram updates from the same
    # user cannot start another check while this multi-target batch is active.
    SHOPEE_ACTIVE_BATCH_USERS[user_id] = len(targets)
    SHOPEE_BATCH_BLOCK_NOTIFIED_USERS.pop(user_id, None)
    try:
        msg = await context.bot.send_message(
            chat_id=chat_id,
            text=format_shopee_batch_progress(targets, {}, limited_count=limited_count),
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        SHOPEE_ACTIVE_BATCH_USERS.pop(user_id, None)
        SHOPEE_BATCH_BLOCK_NOTIFIED_USERS.pop(user_id, None)
        raise

    async def run_check() -> None:
        results: Dict[int, dict] = {}
        tasks: List[asyncio.Task] = []
        last_progress_edit = time.monotonic()

        async def check_one(index: int, item: str) -> Tuple[int, dict]:
            try:
                data = await check_shopee_lookup_primary(
                    item,
                    user_id,
                    fast_status=False,
                )
                return index, data
            except Exception as exc:
                logger.error("Lỗi check Shopee %s: %s", item, exc, exc_info=True)
                return index, {
                    "success": False,
                    "error": str(exc)[:180],
                    "attempts": [{"source": "batch", "success": False, "error": str(exc)[:180]}],
                }

        async def edit_progress(force: bool = False) -> None:
            nonlocal last_progress_edit
            now = time.monotonic()
            if not force and now - last_progress_edit < 1.0:
                return
            try:
                await msg.edit_text(
                    format_shopee_batch_progress(targets, results, limited_count=limited_count),
                    parse_mode=ParseMode.HTML,
                )
                last_progress_edit = time.monotonic()
            except Exception as exc:
                # Telegram Flood Control or network errors must not stop the
                # underlying checks or release the user's batch lock early.
                logger.warning("Không cập nhật được tiến độ batch Shopee của user %s: %s", user_id, exc)

        try:
            tasks = [asyncio.create_task(check_one(index, item)) for index, item in enumerate(targets)]
            for finished in asyncio.as_completed(tasks):
                index, data = await finished
                results[index] = data
                await edit_progress(force=len(results) == len(targets))
        except Exception as e:
            logger.error(f"Lỗi batch check Shopee: {e}", exc_info=True)
            await edit_progress(force=True)
        finally:
            unfinished = [task for task in tasks if not task.done()]
            for task in unfinished:
                task.cancel()
            if unfinished:
                await asyncio.gather(*unfinished, return_exceptions=True)
            SHOPEE_ACTIVE_BATCH_USERS.pop(user_id, None)
            SHOPEE_BATCH_BLOCK_NOTIFIED_USERS.pop(user_id, None)

    try:
        if context.application:
            context.application.create_task(run_check())
        else:
            asyncio.create_task(run_check())
    except Exception as e:
        SHOPEE_ACTIVE_BATCH_USERS.pop(user_id, None)
        SHOPEE_BATCH_BLOCK_NOTIFIED_USERS.pop(user_id, None)
        logger.error(f"Không tạo được task check Shopee: {e}", exc_info=True)
        await msg.edit_text(
            f"{H_WARN} <b>Lỗi check Shopee:</b> <code>{html.escape(str(e)[:180])}</code>",
            parse_mode=ParseMode.HTML
        )
    return True

async def loc_so_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text(
        f"{H_SEARCH} <b>LỌC SỐ SHOPEE</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"{H_ARROW} Vui lòng nhập SĐT, email hoặc username bạn muốn kiểm tra.\n"
        f"{H_NOTE} Có thể gửi tối đa <b>{SHOPEE_CHECK_BATCH_MAX}</b> SĐT/email, cách nhau bằng xuống dòng hoặc khoảng trắng.",
        parse_mode=ParseMode.HTML
    )
    return States.LOC_SO_NHAP_SO

async def loc_so_process(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_input = update.message.text.strip()
    targets = extract_shopee_lookup_targets(user_input)
    target = targets or extract_shopee_lookup_from_text(user_input) or user_input
    if not target:
        await update.message.reply_text(f"{H_WARN} <b>Vui lòng nhập SĐT/email hợp lệ!</b>", parse_mode=ParseMode.HTML)
        return States.LOC_SO_NHAP_SO
    await auto_check_sdt_message(update, context, target)
    return ConversationHandler.END

async def check_sdt_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    raw_text = update.message.text or ""
    targets = extract_shopee_lookup_targets(raw_text)
    target: Any = targets or extract_shopee_lookup_from_text(raw_text)
    if not target and context.args:
        args_text = " ".join(context.args)
        target = extract_shopee_lookup_targets(args_text) or extract_shopee_lookup_from_text(args_text) or args_text.strip()
    if not target:
        await update.message.reply_text(
            f"{H_SEARCH} Gửi SĐT/email sau lệnh, ví dụ: <code>/sdt 0987654321</code> hoặc <code>/mail user@gmail.com</code>",
            parse_mode=ParseMode.HTML
        )
        return
    await auto_check_sdt_message(update, context, target)

# ==========================================================
# [7] LỆNH CƠ BẢN, THÔNG TIN TÀI KHOẢN & MENU CHÍNH
# ==========================================================
def get_webcheck_database_names() -> List[str]:
    try:
        parsed_mongo_db = urllib.parse.urlparse(MONGO_URI).path.strip("/").split("?")[0]
    except Exception:
        parsed_mongo_db = ""
    names: List[str] = []
    for name in (
        os.getenv("WEBCHECK_DB_NAME", ""),
        SHOPEE_SESSION_DB_NAME,
        parsed_mongo_db,
        "shopee_web",
        "test",
        BOT_DATABASE_NAME,
        "shop_database",
    ):
        name = str(name or "").strip()
        if name and name not in names:
            names.append(name)
    return names

def create_webcheck_session_token() -> str:
    return os.urandom(32).hex()

def hash_webcheck_session_token(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()

async def confirm_webcheck_telegram_login(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not context.args:
        return False
    arg = str(context.args[0] or "").strip()
    match = re.fullmatch(r"login_([a-zA-Z0-9]+)", arg)
    if not match or not update.effective_user:
        return False

    code = match.group(1).upper()
    now = datetime.utcnow()
    telegram_id = str(update.effective_user.id)
    username = update.effective_user.username or ""
    first_name = update.effective_user.first_name or ""
    last_name = update.effective_user.last_name or ""

    for db_name in get_webcheck_database_names():
        try:
            web_db = client[db_name]
            login_codes = web_db["telegramlogincodes"]
            telegram_users = web_db["telegramusers"]
            pending_code = await login_codes.find_one({
                "code": code,
                "status": "pending",
                "expiresAt": {"$gt": now},
            })
            if not pending_code:
                continue

            session_token = create_webcheck_session_token()
            await telegram_users.update_one(
                {"telegramId": telegram_id},
                {
                    "$set": {
                        "telegramId": telegram_id,
                        "username": username,
                        "firstName": first_name,
                        "lastName": last_name,
                        "photoUrl": "",
                        "verified": True,
                        "sessionTokenHash": hash_webcheck_session_token(session_token),
                        "sessionCreatedAt": now,
                        "lastSeen": now,
                    },
                    "$setOnInsert": {"createdAt": now},
                },
                upsert=True,
            )
            updated = await login_codes.update_one(
                {"_id": pending_code["_id"], "status": "pending"},
                {
                    "$set": {
                        "status": "confirmed",
                        "telegramId": telegram_id,
                        "username": username,
                        "firstName": first_name,
                        "lastName": last_name,
                        "sessionToken": session_token,
                        "updateId": update.update_id,
                        "usedAt": now,
                    }
                },
            )
            if updated.modified_count:
                if update.message:
                    await update.message.reply_text("Đăng nhập TrackShopee thành công. Quay lại web để tiếp tục.")
                return True
        except Exception as exc:
            logger.warning("Không xác nhận được Telegram web login ở DB %s: %s", db_name, exc)

    if update.message:
        await update.message.reply_text("Mã đăng nhập TrackShopee không tồn tại hoặc đã hết hạn. Hãy tạo QR mới trên web.")
    return True

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if await confirm_webcheck_telegram_login(update, context):
        return ConversationHandler.END

    args = context.args
    ref_id = None
    if args and args[0].isdigit():
        ref_id = int(args[0])

    await save_user(update.effective_user, ref_id)
    chat_type = update.effective_chat.type
    is_private = (chat_type == 'private')

    if update.effective_user.id in ADMIN_IDS and is_private:
        view_mode = context.user_data.get('view_mode', 'admin')
    else: view_mode = 'user'

    await cleanup_messages(context, update.effective_chat.id)
    context.user_data.clear()

    if is_private:
        guide_text = f"{H_BULB} <b>MẸO NHỎ:</b> Nhấn vào <b>biểu tượng 🎛 (4 ô vuông)</b> ở góc phải ô nhập tin nhắn để mở menu nhé!"
        try:
            guide_image_path = os.path.join(BASE_DIR, "huong_dan.jpeg")
            if os.path.exists(guide_image_path):
                with open(guide_image_path, "rb") as photo:
                    await context.bot.send_photo(chat_id=update.effective_chat.id, photo=photo, caption=guide_text, parse_mode=ParseMode.HTML)
            else: await context.bot.send_message(chat_id=update.effective_chat.id, text=guide_text, parse_mode=ParseMode.HTML)
        except Exception: pass

    if update.effective_user.id in ADMIN_IDS and view_mode == 'admin' and is_private:
        keyboard = [
            [KeyboardButton("📋 Quản lý đơn hàng"), KeyboardButton("✅ Đơn hoàn thành")],
            [KeyboardButton("🚚 Nhập Mã Vận Đơn"), KeyboardButton("🔄 Cập nhật Lộ trình")],
            [KeyboardButton("📊 Thống kê doanh thu"), KeyboardButton("⚙️ Quản lý sản phẩm")],
            [KeyboardButton("📢 Gửi thông báo"), KeyboardButton("👤 Trải nghiệm User")],
            [KeyboardButton("🚫 Ban User"), KeyboardButton("🧰 Tiện ích")]
        ]
        if is_main_admin(update.effective_user.id):
            keyboard.insert(3, [KeyboardButton("🔎 Tìm tài khoản"), KeyboardButton("🔑 Proxy Kiot")])
        text = f"{H_TICK} <b>BẢNG ĐIỀU KHIỂN CHUYÊN NGHIỆP</b>\nChọn chức năng bên dưới để thao tác:"
    else:
        user_doc = await users_col.find_one({"user_id": update.effective_user.id})
        notify_enabled = user_doc.get("notify_tracking", True) if user_doc else True
        balance = user_doc.get("balance", 0) if user_doc else 0

        toggle_btn = KeyboardButton("🔕 Tắt TB Lộ Trình") if notify_enabled else KeyboardButton("🔔 Bật TB Lộ Trình")
        mini_app_btn = KeyboardButton("🌐 Xem Đơn (Mini App)")

        keyboard = [
            [KeyboardButton("🛍 Đặt đơn mới"), KeyboardButton("🛒 Các sản phẩm khác")],
            [KeyboardButton("📦 Đơn hàng của tôi"), KeyboardButton("👤 Thông tin tài khoản")],
            [KeyboardButton("💳 Nạp tiền"), KeyboardButton("📦 Kiểm tra mã VĐ riêng")],
            [KeyboardButton("📍 Cập nhật địa chỉ giao hàng"), KeyboardButton("🔎 Lọc số Shopee")],
            [KeyboardButton("🧰 Tiện ích")],
            [toggle_btn, mini_app_btn],
            [KeyboardButton("💬 Hỗ trợ")]
        ]
        if update.effective_user.id in ADMIN_IDS and is_private: keyboard.append([KeyboardButton("👑 Quay lại Admin")])

        ref_link = f"https://t.me/{context.bot.username}?start={update.effective_user.id}"

        text = (
            f"{H_TADA} <b>CHÀO MỪNG {html.escape(update.effective_user.full_name).upper()}</b>\n\n"
            f"{H_MONEY} <b>Số dư hiện tại:</b> {balance:,}đ\n"
            f"{H_LINK} <b>Link giới thiệu:</b> <code>{ref_link}</code>\n"
            f"<i>(Giới thiệu bạn bè người mới bằng link trên, bạn sẽ được cộng 15% hoa hồng vào số dư mỗi khi họ thanh toán!)</i>\n\n"
            f"Dịch vụ đặt hộ đơn hàng tự động & Cung cấp tài nguyên Shopee.\n"
            f"📌 Nhấn <b>🛍 Đặt đơn mới</b> để tạo đơn.\n\n"
            f"{H_ARROW} <b>Yêu cầu hỗ trợ:</b> Bấm vào nút bên dưới để gặp nhân viên hỗ trợ.\n"
            f"🔥 <b>Nhóm Chat:</b> https://t.me/shopeebot123"
        )

    await context.bot.send_message(chat_id=update.effective_chat.id, text=text, reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True, selective=True), parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    return ConversationHandler.END

async def thong_tin_tai_khoan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    user_doc = await users_col.find_one({"user_id": user_id})

    balance = user_doc.get("balance", 0) if user_doc else 0
    total_refs = await users_col.count_documents({"referrer_id": user_id})
    ref_link = f"https://t.me/{context.bot.username}?start={user_id}"

    total_orders = await orders_col.count_documents({"user_id": user_id, "type": {"$in": [ProductType.ORDER, ProductType.ACC, ProductType.TUT]}})

    text = (
        f"{H_USER} <b>THÔNG TIN TÀI KHOẢN</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"{H_USER} Tên: <b>{html.escape(update.effective_user.full_name)}</b>\n"
        f"🆔 ID: <code>{user_id}</code>\n"
        f"{H_CHAT_NEW} Username: @{update.effective_user.username if update.effective_user.username else 'Không có'}\n\n"
        f"{H_MONEY} <b>Số dư hiện tại:</b> {balance:,} VNĐ\n"
        f"{H_BAG} <b>Tổng đơn đã đặt:</b> {total_orders} đơn\n\n"
        f"{H_LINK} <b>Link giới thiệu:</b> <code>{ref_link}</code>\n"
        f"👥 <b>Đã mời:</b> {total_refs} người\n"
        f"<i>(Nhận ngay 15% hoa hồng cộng vào số dư khi người bạn giới thiệu thanh toán thành công dịch vụ trên bot!)</i>"
    )

    await update.message.reply_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)

async def open_mini_app(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_type = update.effective_chat.type
    if chat_type == 'private':
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("  MỞ MINI APP XEM ĐƠN", web_app=WebAppInfo(url="https://hoangngocnguyen.id.vn/"))]])
        await update.message.reply_text(f"{H_DOWN} <b>Bấm vào nút dưới đây để mở giao diện quản lý đơn hàng:</b>", reply_markup=kb, parse_mode=ParseMode.HTML)
    else:
        bot_username = context.bot.username
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("  Nhắn tin riêng cho Bot", url=f"https://t.me/{bot_username}")]])
        await update.message.reply_text(f"{H_WARN} <b>LƯU Ý:</b>\nChính sách của Telegram chỉ cho phép mở Mini App trong <b>Tin nhắn riêng (Inbox)</b> với Bot.\n\n{H_ARROW} Vui lòng bấm vào nút dưới đây để chuyển sang nhắn tin riêng với Bot và mở Mini App nhé:", reply_markup=kb, parse_mode=ParseMode.HTML)

async def switch_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != 'private': return
    context.user_data['view_mode'] = 'user' if "Trải nghiệm User" in update.message.text else 'admin'
    await start(update, context)

async def toggle_notification(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    new_status = True if "🔔 Bật" in update.message.text else False
    await users_col.update_one({"user_id": update.effective_user.id}, {"$set": {"notify_tracking": new_status}})
    status_msg = "bật" if new_status else "tắt"
    await update.message.reply_text(f"{H_TICK} Đã <b>{status_msg}</b> nhận thông báo lộ trình đơn hàng tự động!", parse_mode=ParseMode.HTML)
    await start(update, context)

async def ho_tro(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    kb = []
    if not ADMIN_IDS or ADMIN_IDS == [0]:
        kb.append([InlineKeyboardButton("  Nhắn tin cho Admin", url="https://t.me/chamayluon")])
    else:
        for i, admin_id in enumerate(ADMIN_IDS):
            user_doc = await users_col.find_one({"user_id": admin_id})
            url = f"https://t.me/{user_doc['username']}" if user_doc and user_doc.get("username") else f"tg://user?id={admin_id}"
            label = "Admin Chính" if i == 0 else f"CTV {i}"
            kb.append([InlineKeyboardButton(f"  {label}", url=url)])
    await update.message.reply_text(f"{H_USER} <b>YÊU CẦU HỖ TRỢ</b>\n\nVui lòng chọn Admin hoặc CTV bên dưới để liên hệ trực tiếp:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)

# ==========================================================
# [NÂNG CẤP] CHỨC NĂNG NẠP TIỀN
# ==========================================================
async def nap_tien_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg = await update.message.reply_text(
        f"{H_MONEY} <b>NẠP TIỀN VÀO SỐ DƯ</b>\n\n"
        f"Vui lòng nhập <b>số tiền</b> bạn muốn nạp (Ví dụ: 10000).\n"
        f"<i>{H_WARN} Tối thiểu 10.000 VNĐ. Nhấn /cancel để hủy.</i>",
        parse_mode=ParseMode.HTML
    )
    context.user_data['cleanup_msgs'] = [msg.message_id]
    return States.NHAP_TIEN_NAP

async def nap_tien_process(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        amount = int(update.message.text.replace(".", "").replace(",", "").strip())
        if amount < 10000: raise ValueError
    except ValueError:
        msg = await update.message.reply_text(f"{H_WARN} Số tiền không hợp lệ. Vui lòng nhập số lớn hơn hoặc bằng 10000:", parse_mode=ParseMode.HTML)
        context.user_data.setdefault('cleanup_msgs', []).extend([update.message.message_id, msg.message_id])
        return States.NHAP_TIEN_NAP

    await cleanup_messages(context, update.effective_chat.id)
    order_id = gen_order_id("NAP")
    user = update.effective_user

    await orders_col.insert_one({
        "order_id": order_id, "user_id": user.id, "chat_id": update.effective_chat.id,
        "user_name": html.escape(user.full_name), "username": user.username,
        "product_name": "Nạp tiền vào số dư", "price": amount,
        "type": ProductType.TOPUP, "status": OrderStatus.WAIT_BILL, "created_at": datetime.now(VN_TZ)
    })

    qr_url = f"https://img.vietqr.io/image/{BANK_ID}-{BANK_ACC}-compact2.png?amount={amount}&addInfo={order_id}&accountName={urllib.parse.quote(BANK_NAME)}"
    bill_txt = (
        f"{H_MONEY} <b>YÊU CẦU NẠP TIỀN</b>\n"
        f"{H_TAG} Mã Nạp: <code>{order_id}</code>\n"
        f"{H_MONEY} Số tiền: <b>{amount:,} VNĐ</b>\n\n"
        f"⚡️ <b>HỆ THỐNG DUYỆT NẠP TỰ ĐỘNG</b>\n"
        f"{H_ARROW} Hãy quét mã QR bên dưới hoặc chuyển khoản chính xác nội dung: <code>{order_id}</code>\n"
        f"<i>(Tiền sẽ tự động cộng vào số dư ngay khi Bot nhận được từ ngân hàng)</i>"
    )
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("  Hủy giao dịch", callback_data=f"cancel_order_{user.id}")]])

    # Xử lý dự phòng (Fallback) khi API VietQR bị lỗi/chậm
    try:
        msg = await update.message.reply_photo(photo=qr_url, caption=bill_txt, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Lỗi tải ảnh QR VietQR (Nạp tiền): {e}")
        fallback_txt = bill_txt + f"\n\n{H_WARN} <i>Hệ thống tạo ảnh QR đang quá tải, bạn vui lòng tự chuyển khoản theo thông tin dưới đây:\n🏦 Ngân hàng: <b>{BANK_ID}</b>\n💳 STK: <b>{BANK_ACC}</b>\n👤 Tên: <b>{BANK_NAME}</b></i>"
        msg = await update.message.reply_text(text=fallback_txt, reply_markup=kb, parse_mode=ParseMode.HTML)

    await orders_col.update_one({"order_id": order_id}, {"$set": {"bill_msg_id": msg.message_id}})
    _register_bill_jobs(context, update.effective_chat.id, user.id, order_id)
    return States.GUI_BILL

# ==========================================================
# [NÂNG CẤP] TRACKING MÃ VĐ RIÊNG CỦA USER
# ==========================================================
def user_tracking_menu_markup(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Thống kê mã VĐ", callback_data=f"user_track_stats_{user_id}")],
        [InlineKeyboardButton("➕ Thêm mã VĐ mới", callback_data=f"user_track_add_{user_id}")],
    ])

def user_tracking_add_prompt_text() -> str:
    return (
        f"{H_BOX} <b>THÊM MÃ VẬN ĐƠN CÁ NHÂN</b>\n\n"
        f"{H_ARROW} Vui lòng nhập <b>Mã Vận Đơn</b> (SPX hoặc GHN) mà bạn muốn theo dõi:\n"
        f"<i>(Nhấn /cancel để hủy)</i>"
    )

async def user_tracking_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg = await update.message.reply_text(
        f"{H_BOX} <b>KIỂM TRA MÃ VẬN ĐƠN RIÊNG</b>\n\n"
        f"{H_ARROW} Chọn chức năng bạn muốn dùng:",
        parse_mode=ParseMode.HTML,
        reply_markup=user_tracking_menu_markup(update.effective_user.id)
    )
    context.user_data['cleanup_msgs'] = [msg.message_id]
    return States.USER_NHAP_MA_TRACKING

async def user_tracking_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    parts = str(query.data or "").split("_")
    owner_id = int(parts[-1]) if parts and parts[-1].isdigit() else None
    if owner_id != update.effective_user.id:
        await query.answer("⚠️ Bạn không có quyền thao tác trên nút này!", show_alert=True)
        return States.USER_NHAP_MA_TRACKING

    action = parts[2] if len(parts) >= 3 else ""
    context.user_data.setdefault('cleanup_msgs', []).append(query.message.message_id)
    if action == "stats":
        await query.answer()
        await query.edit_message_text(
            await build_direct_tracking_stats_message(update.effective_user.id),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("➕ Thêm mã VĐ mới", callback_data=f"user_track_add_{update.effective_user.id}")
            ]])
        )
        return States.USER_NHAP_MA_TRACKING

    if action == "add":
        await query.answer()
        await query.edit_message_text(user_tracking_add_prompt_text(), parse_mode=ParseMode.HTML)
        return States.USER_NHAP_MA_TRACKING

    await query.answer("Nút không hợp lệ.", show_alert=True)
    return States.USER_NHAP_MA_TRACKING

async def user_tracking_nhap_ma(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    tracking_code = extract_tracking_code(update.message.text.strip())
    carrier = detect_carrier(tracking_code)

    if not tracking_code or carrier == Carrier.NONE:
        msg = await update.message.reply_text(f"{H_WARN} Mã vận đơn không hợp lệ! Vui lòng nhập đúng mã SPX hoặc GHN (VD: GY123456):", parse_mode=ParseMode.HTML)
        context.user_data.setdefault('cleanup_msgs', []).extend([update.message.message_id, msg.message_id])
        return States.USER_NHAP_MA_TRACKING

    context.user_data['temp_vd_code'] = tracking_code
    context.user_data['temp_vd_carrier'] = carrier
    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)

    kb = InlineKeyboardMarkup([[InlineKeyboardButton("Bỏ qua ghi chú", callback_data="skip_user_tracking_note")]])
    msg = await update.message.reply_text(
        f"{H_TICK} Nhận diện mã <b>{carrier}</b> hợp lệ: <code>{tracking_code}</code>\n\n"
        f"{H_NOTE} Vui lòng nhập <b>Ghi chú</b> ngắn gọn cho mã này (VD: Mua tai nghe...) hoặc bấm bỏ qua:",
        reply_markup=kb,
        parse_mode=ParseMode.HTML
    )
    context.user_data['cleanup_msgs'].append(msg.message_id)
    return States.USER_NHAP_GHI_CHU_TRACKING

async def user_tracking_nhap_ghi_chu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    note = html.escape(update.message.text.strip())
    tracking_code = context.user_data['temp_vd_code']
    carrier = context.user_data['temp_vd_carrier']
    user = update.effective_user
    order_id = gen_order_id("VD")

    await cleanup_messages(context, update.effective_chat.id)

    items = [{
        "link": "", "spx_code": tracking_code, "carrier": carrier,
        "tracking_history": [], "spx_stage": "", "advance_payment": 0,
        "last_notified_time_raw": 0, "last_notified_desc": ""
    }]

    await orders_col.insert_one({
        "order_id": order_id, "user_id": user.id, "chat_id": update.effective_chat.id,
        "user_name": html.escape(user.full_name), "username": user.username,
        "product_name": "Theo dõi VĐ Cá Nhân", "price": 0, "note": note,
        "type": ProductType.TRACKING_ONLY, "status": OrderStatus.APPROVED, "items": items, "created_at": datetime.now(VN_TZ)
    })

    await update.message.reply_text(
        f"{H_TICK} <b>Đã thêm thành công!</b>\n"
        f"{H_TRAIN} Trạng thái vận chuyển: <b>Đang cập nhật</b>\n"
        f"Bot sẽ tự động quét trạng thái và báo ngay khi có cập nhật mới.",
        parse_mode=ParseMode.HTML,
    )

    asyncio.create_task(process_single_order_tracking(context, await orders_col.find_one({"order_id": order_id}), force_notify=True))
    context.user_data.clear()
    return ConversationHandler.END

async def user_tracking_skip_ghi_chu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    tracking_code = context.user_data['temp_vd_code']
    carrier = context.user_data['temp_vd_carrier']
    user = update.effective_user
    order_id = gen_order_id("VD")

    await cleanup_messages(context, update.effective_chat.id)

    items = [{
        "link": "", "spx_code": tracking_code, "carrier": carrier,
        "tracking_history": [], "spx_stage": "", "advance_payment": 0,
        "last_notified_time_raw": 0, "last_notified_desc": ""
    }]

    await orders_col.insert_one({
        "order_id": order_id, "user_id": user.id, "chat_id": update.effective_chat.id,
        "user_name": html.escape(user.full_name), "username": user.username,
        "product_name": "Theo dõi VĐ Cá Nhân", "price": 0, "note": "Không có",
        "type": ProductType.TRACKING_ONLY, "status": OrderStatus.APPROVED, "items": items, "created_at": datetime.now(VN_TZ)
    })

    await update.callback_query.message.reply_text(
        f"{H_TICK} <b>Đã thêm thành công!</b>\n"
        f"{H_TRAIN} Trạng thái vận chuyển: <b>Đang cập nhật</b>\n"
        f"Bot sẽ tự động quét trạng thái và báo ngay khi có cập nhật mới.",
        parse_mode=ParseMode.HTML,
    )

    asyncio.create_task(process_single_order_tracking(context, await orders_col.find_one({"order_id": order_id}), force_notify=True))
    context.user_data.clear()
    return ConversationHandler.END

# ==========================================================
# [8] CẬP NHẬT ĐỊA CHỈ GIAO HÀNG
# ==========================================================
async def cap_nhat_dia_chi_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    active_orders = await orders_col.find({"user_id": user_id, "type": ProductType.ORDER, "status": {"$nin": [OrderStatus.COMPLETED, OrderStatus.CANCELLED]}}).to_list(100)
    if not active_orders:
        await update.message.reply_text(f"{H_WARN} Bạn không có đơn hàng vật lý nào đang xử lý để cập nhật địa chỉ.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    kb = [[InlineKeyboardButton(f"  {o['order_id']} - {o['product_name'][:20]}", callback_data=f"updaddr_{o['order_id']}")] for o in active_orders]
    kb.append([InlineKeyboardButton("  Hủy", callback_data="cancel_updaddr")])
    msg = await update.message.reply_text(f"{H_DOWN} Vui lòng chọn đơn hàng bạn muốn cập nhật địa chỉ:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    context.user_data['cleanup_msgs'] = [msg.message_id]
    return States.CHON_DON_CAP_NHAT

async def chon_don_cap_nhat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    order_id = query.data.split('_')[1]
    order = await orders_col.find_one({"order_id": order_id})
    if not order:
        await query.edit_message_text(f"{H_WARN} Đơn hàng không tồn tại hoặc đã hoàn thành.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    context.user_data['upd_order_id'] = order_id
    context.user_data['old_address'] = order.get('address', '')
    msg = await query.edit_message_text(f"{H_WAIT} Đang cập nhật địa chỉ cho đơn <b>{order_id}</b>.\n\n{H_PIN} <b>BƯỚC 1/3:</b> Vui lòng nhập <b>TỈNH / THÀNH PHỐ</b>:", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("  Hủy", callback_data="cancel_updaddr")]]), parse_mode=ParseMode.HTML)
    context.user_data['cleanup_msgs'] = [msg.message_id]
    return States.UPD_TINH

async def upd_nhan_tinh(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data['upd_tinh'] = html.escape(update.message.text.strip())
    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)
    msg = await update.message.reply_text(f"{H_PIN} <b>BƯỚC 2/3:</b> Vui lòng nhập <b>PHƯỜNG / XÃ</b>:", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("  Hủy", callback_data="cancel_updaddr")]]), parse_mode=ParseMode.HTML)
    context.user_data['cleanup_msgs'].append(msg.message_id)
    return States.UPD_XA

async def upd_nhan_xa(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data['upd_xa'] = html.escape(update.message.text.strip())
    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)
    msg = await update.message.reply_text(f"{H_PIN} <b>BƯỚC 3/3:</b> Nhập <b>SỐ NHÀ HOẶC ĐỊA CHỈ CỤ THỂ</b>:", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("  Hủy", callback_data="cancel_updaddr")]]), parse_mode=ParseMode.HTML)
    context.user_data['cleanup_msgs'].append(msg.message_id)
    return States.UPD_DUONG

async def upd_nhan_duong(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    new_address = f"{html.escape(update.message.text.strip())}, {context.user_data['upd_xa']}, {context.user_data['upd_tinh']}"
    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)
    order_id = context.user_data['upd_order_id']
    old_address = context.user_data['old_address']

    await orders_col.update_one({"order_id": order_id}, {"$set": {"address": new_address}})
    await update.message.reply_text(f"{H_TICK} Đã cập nhật địa chỉ thành công cho đơn <b>{order_id}</b>.\n{H_PIN} Địa chỉ mới: <code>{new_address}</code>", parse_mode=ParseMode.HTML)

    now_vn = datetime.now(VN_TZ).strftime('%H:%M:%S %d/%m/%Y')
    admin_msg = f"{H_ALARM} <b>[THAY ĐỔI ĐỊA CHỈ GIAO HÀNG]</b>\n{H_TAG} Mã đơn: <code>{order_id}</code>\n{H_USER} Khách: <a href='tg://user?id={update.effective_user.id}'>{update.effective_user.full_name}</a>\n{H_TIME} Thời gian: <code>{now_vn}</code>\n━━━━━━━━━━━━━━━━━\n❌ <b>ĐC cũ:</b> <code>{old_address}</code>\n{H_TICK} <b>ĐC mới:</b> <code>{new_address}</code>"
    for admin_id in ADMIN_IDS:
        try: await context.bot.send_message(chat_id=admin_id, text=admin_msg, parse_mode=ParseMode.HTML)
        except: pass
    await cleanup_messages(context, update.effective_chat.id)
    context.user_data.clear()
    return ConversationHandler.END


# ==========================================================
# [9] LUỒNG ĐẶT ĐƠN & MUA TÀI KHOẢN/TUT (USER) VÀ CHỌN THANH TOÁN
# ==========================================================
SALE_PRODUCT_TYPES = [ProductType.ACC, ProductType.TUT]

def _admin_id_values() -> List[Any]:
    values: List[Any] = []
    for admin_id in ADMIN_IDS:
        values.append(admin_id)
        values.append(str(admin_id))
    return list(dict.fromkeys(values))

def _is_admin_user_id(user_id: Any) -> bool:
    try:
        return int(user_id) in ADMIN_IDS
    except Exception:
        return str(user_id) in {str(admin_id) for admin_id in ADMIN_IDS}

def _non_admin_user_filter() -> dict:
    admin_values = _admin_id_values()
    return {"user_id": {"$nin": admin_values}} if admin_values else {}

def sale_order_quantity(order: dict) -> int:
    if order.get("type") == ProductType.ACC:
        try:
            return max(1, int(order.get("qty", 1)))
        except Exception:
            return 1
    return 1

def product_fallback_key(product_type: str, product_name: str) -> Tuple[str, str]:
    return (str(product_type or ""), str(product_name or ""))

async def get_product_sales_totals(products: List[dict]) -> Dict[str, int]:
    if not products:
        return {}

    product_ids = [str(p.get("_id")) for p in products if p.get("_id")]
    product_names = [str(p.get("name") or "") for p in products if p.get("name")]
    product_types = list({str(p.get("type") or ProductType.ORDER) for p in products})

    match = {
        "status": OrderStatus.COMPLETED,
        "type": {"$in": product_types},
        "$or": [
            {"product_id": {"$in": product_ids}},
            {"product_name": {"$in": product_names}},
        ],
        **_non_admin_user_filter(),
    }
    pipeline = [
        {"$match": match},
        {"$group": {
            "_id": {
                "product_id": "$product_id",
                "product_name": "$product_name",
                "type": "$type",
            },
            "sold": {
                "$sum": {
                    "$cond": [
                        {"$eq": ["$type", ProductType.ACC]},
                        {"$ifNull": ["$qty", 1]},
                        1,
                    ]
                }
            },
        }},
    ]

    sales_by_id: Dict[str, int] = {}
    sales_by_key: Dict[Tuple[str, str], int] = {}
    async for row in orders_col.aggregate(pipeline):
        group = row.get("_id") or {}
        sold = int(row.get("sold") or 0)
        product_id = str(group.get("product_id") or "")
        if product_id:
            sales_by_id[product_id] = sales_by_id.get(product_id, 0) + sold
        else:
            key = product_fallback_key(group.get("type"), group.get("product_name"))
            sales_by_key[key] = sales_by_key.get(key, 0) + sold

    result: Dict[str, int] = {}
    for product in products:
        product_id = str(product.get("_id"))
        key = product_fallback_key(product.get("type", ProductType.ORDER), product.get("name", ""))
        result[product_id] = sales_by_id.get(product_id, 0) + sales_by_key.get(key, 0)
    return result

async def get_product_sold_count(product: dict) -> int:
    return (await get_product_sales_totals([product])).get(str(product.get("_id")), 0)

def sale_datetime(order: dict) -> Optional[datetime]:
    for key in ("sale_completed_at", "delivered_at", "completed_at", "created_at"):
        value = order.get(key)
        if isinstance(value, datetime):
            return value.replace(tzinfo=timezone.utc).astimezone(VN_TZ) if value.tzinfo is None else value.astimezone(VN_TZ)
    oid = order.get("_id")
    if isinstance(oid, ObjectId):
        return oid.generation_time.astimezone(VN_TZ)
    return None

def format_sale_datetime(order: dict) -> str:
    dt = sale_datetime(order)
    return dt.strftime("%H:%M:%S %d/%m/%Y") if dt else "Không rõ thời gian"

async def record_product_sale_once(order: dict) -> None:
    if order.get("type") not in SALE_PRODUCT_TYPES:
        return

    order_id = order.get("order_id")
    user_id = order.get("user_id") or 0
    now_vn = datetime.now(VN_TZ)
    qty = sale_order_quantity(order)

    if _is_admin_user_id(user_id):
        await orders_col.update_one(
            {"order_id": order_id, "sale_recorded": {"$ne": True}},
            {"$set": {
                "sale_recorded": True,
                "sale_ignored_admin": True,
                "sale_completed_at": now_vn,
                "sale_quantity": 0,
            }},
        )
        return

    updated = await orders_col.update_one(
        {"order_id": order_id, "sale_recorded": {"$ne": True}},
        {"$set": {
            "sale_recorded": True,
            "sale_completed_at": now_vn,
            "sale_quantity": qty,
        }},
    )
    if updated.modified_count == 0:
        return

    product_id = str(order.get("product_id") or "")
    product_filter = None
    if product_id:
        try:
            product_filter = {"_id": ObjectId(product_id)}
        except Exception:
            product_filter = None
    if not product_filter:
        product_filter = {"name": order.get("product_name"), "type": order.get("type")}
    await products_col.update_one(
        product_filter,
        {"$inc": {"sold_count": qty}, "$set": {"last_sold_at": now_vn}},
    )

async def build_other_products_menu(user_id: int) -> Tuple[str, InlineKeyboardMarkup]:
    products = await products_col.find({"type": {"$in": SALE_PRODUCT_TYPES}}).to_list(100)
    if not products:
        return f"{H_WARN} Hiện tại chưa có sản phẩm nào khác.", InlineKeyboardMarkup([])

    sales = await get_product_sales_totals(products)
    kb = [[InlineKeyboardButton("🕘 Lịch sử bán gần nhất", callback_data=f"sales_recent_{user_id}")]]
    for p in products:
        sold = sales.get(str(p["_id"]), 0)
        if p["type"] == ProductType.ACC:
            stock = await accounts_col.count_documents({"product_id": str(p["_id"]), "status": "available"})
            label = f"{p['name']} - {p['price']:,}đ (Kho: {stock} | Đã bán: {sold})"
        else:
            label = f"[TUT] {p['name']} - {p['price']:,}đ (Đã bán: {sold})"
        kb.append([InlineKeyboardButton(label, callback_data=f"buy_{p['_id']}_{user_id}")])

    text = f"{H_BOX} <b>CÁC SẢN PHẨM & TÀI KHOẢN KHÁC:</b>"
    return text, InlineKeyboardMarkup(kb)

async def hien_thi_san_pham_khac(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text, kb = await build_other_products_menu(update.effective_user.id)
    if not kb.inline_keyboard:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    await update.message.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    return ConversationHandler.END

async def product_sales_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    parts = query.data.split("_")
    target_user_id = parts[-1] if parts else ""
    if target_user_id != str(update.effective_user.id):
        await query.answer("⚠️ Bạn không có quyền bấm nút này!", show_alert=True)
        return

    await query.answer()
    if query.data.startswith("products_other_back_"):
        text, kb = await build_other_products_menu(update.effective_user.id)
        await query.edit_message_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        return

    text = await build_recent_sales_history_text()
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Quay lại danh sách sản phẩm", callback_data=f"products_other_back_{update.effective_user.id}")]])
    await query.edit_message_text(text, reply_markup=kb, parse_mode=ParseMode.HTML, disable_web_page_preview=True)

async def build_recent_sales_history_text(limit: int = 5) -> str:
    query_filter = {
        "status": OrderStatus.COMPLETED,
        "type": {"$in": SALE_PRODUCT_TYPES},
        **_non_admin_user_filter(),
    }
    orders = await orders_col.find(query_filter).sort([
        ("sale_completed_at", -1),
        ("delivered_at", -1),
        ("created_at", -1),
        ("_id", -1),
    ]).limit(max(20, limit)).to_list(max(20, limit))
    orders = sorted(orders, key=lambda order: sale_datetime(order) or datetime.min.replace(tzinfo=VN_TZ), reverse=True)[:limit]

    if not orders:
        return f"{H_TIME} <b>LỊCH SỬ BÁN GẦN NHẤT</b>\n━━━━━━━━━━━━━━━━━\n<i>Chưa có lượt mua nào từ user.</i>"

    lines = [f"{H_TIME} <b>LỊCH SỬ BÁN GẦN NHẤT</b>", "━━━━━━━━━━━━━━━━━"]
    for idx, order in enumerate(orders, 1):
        buyer_id = int(order.get("user_id") or 0)
        buyer_name = html.escape(html.unescape(str(order.get("user_name") or order.get("username") or buyer_id)))
        buyer_link = f"<a href='tg://user?id={buyer_id}'>{buyer_name}</a>"
        qty_text = f" x{sale_order_quantity(order)}" if order.get("type") == ProductType.ACC else ""
        type_text = "ACC" if order.get("type") == ProductType.ACC else "TUT"
        lines.append(
            f"{idx}. <code>{format_sale_datetime(order)}</code>\n"
            f"{H_BOX} [{type_text}] <b>{html.escape(str(order.get('product_name') or 'Sản phẩm'))}</b>{qty_text}\n"
            f"{H_USER} Người mua: {buyer_link}"
        )
    return "\n\n".join(lines)

async def hien_thi_san_pham(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    products = await products_col.find({"type": ProductType.ORDER}).to_list(100)
    products = [p for p in products if "voucher" not in str(p.get("name", "")).lower()]
    if not products:
        await update.message.reply_text(f"{H_WARN} Shop đang cập nhật dịch vụ đặt đơn.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    uid = update.effective_user.id
    kb = [[InlineKeyboardButton(
        f"  {p['name']} - {p['price']:,}đ | {format_discount_rule(p.get('discount_rule'))}",
        callback_data=f"buy_{p['_id']}_{uid}",
    )] for p in products]
    await update.message.reply_text(f"{H_CART} <b>CHỌN GÓI DỊCH VỤ ĐẶT ĐƠN:</b>", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    return ConversationHandler.END

async def chon_ma(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    parts = query.data.split('_')
    if len(parts) >= 3 and parts[2] != str(update.effective_user.id):
        await query.answer("⚠️ Bạn không có quyền bấm nút này!", show_alert=True)
        return

    await query.answer()
    product = await products_col.find_one({"_id": ObjectId(parts[1])})
    if not product:
        await query.edit_message_text(f"{H_WARN} Sản phẩm không tồn tại.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    p_type = product.get('type', ProductType.ORDER)
    buy_note = product.get('buy_note', '')
    context.user_data.update({
        'p_id': str(product['_id']), 'p_name': product['name'], 'p_price': product['price'],
        'p_type': p_type, 'p_tut_link': product.get('tut_link', ''), 'buy_note': buy_note,
        'p_discount_rule': infer_discount_rule_from_product(product),
    })

    uid = update.effective_user.id
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("  Hủy", callback_data=f"cancel_order_{uid}")]])

    note_str = f"\n\n{H_NOTE} <b>LƯU Ý TỪ ADMIN:</b>\n<i>{buy_note}</i>" if buy_note else ""

    if p_type == ProductType.ACC:
        stock = await accounts_col.count_documents({"product_id": str(product['_id']), "status": "available"})
        sold_count = await get_product_sold_count(product)
        if stock == 0:
            await query.edit_message_text(f"{H_WARN} Rất tiếc, sản phẩm này hiện đang hết hàng. Vui lòng quay lại sau!", parse_mode=ParseMode.HTML)
            return ConversationHandler.END

        context.user_data['max_stock'] = stock

        msg_text = (
            f"{H_BOX} Bạn chọn: <b>{product['name']}</b>\n"
            f"{H_MONEY} Giá: <b>{product['price']:,}đ / acc</b>\n\n"
            f"🛒 Kho: <b>{stock} acc</b>\n"
            f"📊 Đã bán: <b>{sold_count} acc</b>"
            f"{note_str}\n\n"
            f"{H_ARROW} Nhập <b>SỐ LƯỢNG</b> bạn muốn mua:"
        )
        msg = await query.edit_message_text(msg_text, reply_markup=kb, parse_mode=ParseMode.HTML)
        context.user_data['cleanup_msgs'] = [msg.message_id]
        return States.CHON_SL_ACC

    elif p_type == ProductType.TUT:
        return await xac_nhan_mua_tut(update, context)

    else:
        msg_text = (
            f"{H_BOX} Bạn chọn: <b>{product['name']}</b>"
            f"\n{H_FLY_MONEY} Mã giảm áp dụng: <b>{html.escape(format_discount_rule(context.user_data.get('p_discount_rule')))}</b>"
            f"{note_str}\n\n"
            f"{H_PIN} <b>BƯỚC 1/6:</b> Gửi <b>LINK SẢN PHẨM</b> muốn mua.\n"
            f"<i>{H_BULB} Dán nhiều link nếu cần. Bot sẽ hỏi <b>loại sản phẩm</b> và <b>số lượng</b> cho từng link.</i>:"
        )
        msg = await query.edit_message_text(msg_text, reply_markup=kb, parse_mode=ParseMode.HTML)
        context.user_data['cleanup_msgs'] = [msg.message_id]
        return States.CHON_LINK

def build_payment_method_view(
    user_id: int,
    order_id: str,
    price: int,
    balance: int = 0,
    qr_only: bool = False,
) -> Tuple[str, InlineKeyboardMarkup]:
    payment_prompt = (
        f"{H_ARROW} <b>Đơn TUT bắt buộc thanh toán qua QR ngân hàng.</b>"
        if qr_only
        else f"{H_ARROW} <b>Vui lòng chọn phương thức thanh toán:</b>"
    )
    text = (
        f"🛒 <b>XÁC NHẬN THANH TOÁN ĐƠN HÀNG</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"{H_TAG} Mã đơn: <code>{order_id}</code>\n"
        f"{H_MONEY} Cần thanh toán: <b>{price:,} VNĐ</b>\n\n"
        f"{payment_prompt}"
    )

    kb = []
    if not qr_only:
        kb.append([InlineKeyboardButton(f"💳 Bằng Số dư (Hiện có: {balance:,}đ)", callback_data=f"bal_pay_{order_id}")])
    kb.extend([
        [InlineKeyboardButton("🏦 Thanh toán QR Ngân Hàng", callback_data=f"qr_pay_{order_id}")],
        [InlineKeyboardButton(" Hủy đơn hàng", callback_data=f"cancel_order_{user_id}")]
    ])
    return text, InlineKeyboardMarkup(kb)

# Cổng chung: Xử lý hiển thị Phương thức thanh toán
async def render_payment_method(update: Update, context: ContextTypes.DEFAULT_TYPE, order_id: str, price: int, is_callback=False, qr_only: bool = False):
    user_id = update.effective_user.id
    balance = 0
    if not qr_only:
        user_doc = await users_col.find_one({"user_id": user_id})
        balance = user_doc.get("balance", 0) if user_doc else 0

    text, reply_markup = build_payment_method_view(user_id, order_id, price, balance=balance, qr_only=qr_only)

    if is_callback:
        msg = await update.callback_query.edit_message_text(text, reply_markup=reply_markup, parse_mode=ParseMode.HTML)
    else:
        msg = await update.message.reply_text(text, reply_markup=reply_markup, parse_mode=ParseMode.HTML)

    await orders_col.update_one({"order_id": order_id}, {"$set": {"bill_msg_id": msg.message_id}})
    _register_bill_jobs(context, update.effective_chat.id, user_id, order_id)
    return States.CHON_THANH_TOAN

# --- ACC FLOW ---
async def nhan_so_luong_acc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        qty = int(update.message.text.strip())
        if qty <= 0: raise ValueError
    except ValueError:
        msg = await update.message.reply_text(f"{H_WARN} Số lượng không hợp lệ. Vui lòng nhập số nguyên dương lớn hơn 0:", parse_mode=ParseMode.HTML)
        context.user_data.setdefault('cleanup_msgs', []).extend([update.message.message_id, msg.message_id])
        return States.CHON_SL_ACC

    max_stock = context.user_data.get('max_stock', 0)
    if qty > max_stock:
        msg = await update.message.reply_text(f"{H_WARN} Kho chỉ còn {max_stock} tài khoản. Vui lòng nhập số lượng nhỏ hơn hoặc bằng {max_stock}:", parse_mode=ParseMode.HTML)
        context.user_data.setdefault('cleanup_msgs', []).extend([update.message.message_id, msg.message_id])
        return States.CHON_SL_ACC

    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)
    await cleanup_messages(context, update.effective_chat.id)

    order_id = gen_order_id("ACC")
    total_price = context.user_data['p_price'] * qty
    user = update.effective_user
    context.user_data['order_id'] = order_id

    await orders_col.insert_one({
        "order_id": order_id, "user_id": user.id, "chat_id": update.effective_chat.id,
        "user_name": html.escape(user.full_name), "username": user.username,
        "product_id": context.user_data['p_id'], "product_name": context.user_data['p_name'], "price": total_price, "qty": qty,
        "type": ProductType.ACC, "status": OrderStatus.WAIT_BILL, "created_at": datetime.now(VN_TZ)
    })
    return await render_payment_method(update, context, order_id, total_price, is_callback=False)

# --- TUT FLOW ---
async def xac_nhan_mua_tut(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    order_id = gen_order_id("TUT")
    total_price = context.user_data['p_price']
    user = update.effective_user
    context.user_data['order_id'] = order_id

    await orders_col.insert_one({
        "order_id": order_id, "user_id": user.id, "chat_id": update.effective_chat.id,
        "user_name": html.escape(user.full_name), "username": user.username,
        "product_id": context.user_data['p_id'], "product_name": context.user_data['p_name'], "price": total_price,
        "tut_link": context.user_data['p_tut_link'], "type": ProductType.TUT, "status": OrderStatus.WAIT_BILL, "created_at": datetime.now(VN_TZ)
    })
    return await render_payment_method(update, context, order_id, total_price, is_callback=True, qr_only=True)

# --- ORDER FLOW ---
def format_shopee_scan_error(error: Any) -> str:
    if error == "ADMIN_COOKIE_MISSING":
        return "Bot chưa có cookies Shopee quét link. Admin chính cần vào Gán Cookies để cập nhật."
    if error == "ADMIN_COOKIE_EXPIRED":
        return "Cookies Shopee quét link đã hết hạn. Admin chính cần quét QR lấy cookies mới."
    if error == "COOKIE_EXPIRED":
        return "Cookies Shopee quét link đã hết hạn hoặc không hợp lệ. Admin chính cần quét QR lấy cookies mới."
    if error == "TIMEOUT":
        return "Shopee phản hồi chậm, vui lòng thử lại sau."
    if isinstance(error, str) and error.startswith("HTTP_"):
        return f"Shopee trả lỗi {error.replace('HTTP_', '')}."
    if isinstance(error, dict) and error.get("type") == "SHOPEE_API_ERROR":
        endpoint = error.get("endpoint") or "PDP"
        status_code = error.get("status_code") or "N/A"
        error_code = error.get("error_code") or "N/A"
        tracking_id = error.get("tracking_id") or "N/A"
        missing_keys = error.get("missing_cookie_keys") or []
        missing_text = f" Thiếu cookie: {', '.join(missing_keys)}." if missing_keys else ""
        if str(error_code) == "90309999" or status_code in (401, 403):
            return (
                f"Shopee chặn API {endpoint} (HTTP {status_code}, error {error_code})."
                f"{missing_text} Cần cookie Shopee web còn sống kèm header bảo vệ của phiên trình duyệt. Tracking: {tracking_id}."
            )
        detail = error.get("detail") or error.get("error_msg") or "Không có dữ liệu sản phẩm"
        return f"Shopee API {endpoint} lỗi HTTP {status_code}, error {error_code}: {detail}. Tracking: {tracking_id}."
    if isinstance(error, dict) and error.get("type") == "SHOPEE_BROWSER_ERROR":
        code = error.get("error") or "BROWSER_FETCH_FAILED"
        if code == "CHROME_NOT_FOUND":
            chrome_path = error.get("chrome_path") or find_local_chrome_path()
            if chrome_path:
                return f"Bot tìm thấy Chrome tại {chrome_path} nhưng helper đang chạy bản cũ/chưa nhận path. Hãy restart bot để nạp helper mới."
            return "Máy chạy bot chưa có Chrome để quét phân loại Shopee qua trình duyệt."
        if code == "NODE_NOT_FOUND":
            return "Máy chạy bot chưa có Node.js để chạy Chrome helper quét phân loại Shopee."
        if code == "TIMEOUT":
            return "Trang Shopee tải quá lâu trên Render, bot chưa đọc được vùng phân loại."
        last_api_error = error.get("last_api_error") or {}
        api_code = last_api_error.get("error_code") if isinstance(last_api_error, dict) else ""
        tracking_id = last_api_error.get("tracking_id") if isinstance(last_api_error, dict) else ""
        missing_keys = error.get("missing_cookie_keys") or []
        missing_text = f" Thiếu cookie: {', '.join(missing_keys)}." if missing_keys else ""
        tracking_text = f" Tracking: {tracking_id}." if tracking_id else ""
        api_text = f" API error {api_code}." if api_code else ""
        return f"Chrome đã mở Shopee nhưng chưa lấy được phân loại ({code}).{api_text}{missing_text}{tracking_text}"
    return str(error or "Không lấy được thông tin sản phẩm.")

def is_cookie_related_shopee_error(error: Any) -> bool:
    if error in {"ADMIN_COOKIE_MISSING", "ADMIN_COOKIE_EXPIRED", "COOKIE_EXPIRED"}:
        return True
    if isinstance(error, dict) and error.get("type") == "SHOPEE_API_ERROR":
        status_code = error.get("status_code")
        error_code = str(error.get("error_code") or "")
        return status_code in (401, 403) or error_code == "90309999" or bool(error.get("missing_cookie_keys"))
    if isinstance(error, dict) and error.get("type") == "SHOPEE_BROWSER_ERROR":
        last_api_error = error.get("last_api_error") or {}
        error_code = str(last_api_error.get("error_code") or "") if isinstance(last_api_error, dict) else ""
        return error_code == "90309999" or bool(error.get("missing_cookie_keys"))
    return False

def apply_selected_product_model(product: dict, model: dict) -> None:
    product["selected_model_name"] = str(model.get("name") or "Mặc định")
    product["selected_model_id"] = model.get("model_id")
    product["selected_model_index"] = model.get("index", 0)

def current_order_product(context: ContextTypes.DEFAULT_TYPE) -> Tuple[List[dict], int, Optional[dict]]:
    products = context.user_data.get("order_products") or []
    current_idx = int(context.user_data.get("current_product_index", 0))
    product = products[current_idx] if current_idx < len(products) else None
    return products, current_idx, product

def remember_cleanup_msg(context: ContextTypes.DEFAULT_TYPE, msg: Any) -> None:
    message_id = getattr(msg, "message_id", None)
    if message_id:
        context.user_data.setdefault("cleanup_msgs", []).append(message_id)

async def prompt_current_product_quantity(update: Update, context: ContextTypes.DEFAULT_TYPE, msg_ref=None) -> int:
    products, current_idx, product = current_order_product(context)
    if not product:
        await (msg_ref or update.effective_message).reply_text(f"{H_WARN} Phiên đặt hàng đã hết hạn. Vui lòng tạo lại đơn.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    model_name = html.escape(str(product.get("selected_model_name") or "Mặc định"))
    product_name = html.escape(str(product.get("product_name") or product.get("name") or f"Link {current_idx + 1}"))
    apply_product_discount_pricing(product, 1)
    pricing_text = product_pricing_text(product)
    selected_stock = product.get("selected_stock")
    text = (
        f"{H_TICK} <b>Đã chọn phân loại cho link {current_idx + 1}/{len(products)}</b>\n"
        f"{H_CART} SP: <b>{product_name}</b>\n"
        f"{H_TAG} Loại: <b>{model_name}</b>{pricing_text}\n\n"
        f"{H_ARROW} Chọn <b>số lượng</b> hoặc bấm <b>Số khác</b> để tự nhập:"
    )
    reply_markup = product_quantity_keyboard(update.effective_user.id, selected_stock)
    if update.callback_query:
        msg = await update.callback_query.edit_message_text(text, reply_markup=reply_markup, parse_mode=ParseMode.HTML)
    else:
        msg = await (msg_ref or update.message).reply_text(text, reply_markup=reply_markup, parse_mode=ParseMode.HTML)
    remember_cleanup_msg(context, msg)
    return States.CHON_SO_LUONG

async def prompt_product_variant_step(update: Update, context: ContextTypes.DEFAULT_TYPE, msg_ref=None) -> int:
    products, current_idx, product = current_order_product(context)
    if not product:
        await (msg_ref or update.effective_message).reply_text(f"{H_WARN} Phiên đặt hàng đã hết hạn. Vui lòng tạo lại đơn.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    step = len(product.get("selected_variant_choices") or [])
    options = product_variant_options(product, step)
    if not options:
        if product.get("variants") and not product_has_available_variants(product):
            text = (
                f"{H_WARN} <b>Sản phẩm này hiện đã hết hàng ở tất cả phân loại.</b>\n"
                f"{H_ARROW} Vui lòng huỷ form và chọn link sản phẩm khác."
            )
            markup = product_cancel_keyboard(update.effective_user.id)
            if update.callback_query:
                await update.callback_query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
            else:
                await (msg_ref or update.message).reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
            return States.CHON_PHAN_LOAI
        apply_selected_product_variant(product, find_selected_variant(product))
        return await prompt_current_product_quantity(update, context, msg_ref)

    link_url = html.escape(product_display_url(product), quote=True)
    product_name = html.escape(str(product.get("product_name") or product.get("name") or f"Link {current_idx + 1}"))
    selected_text = selected_variant_label(product)
    selected_line = f"\n{H_TAG} Đã chọn: <b>{html.escape(selected_text)}</b>" if selected_text else ""
    group_name = html.escape(current_variant_group_name(product, step))
    text = (
        f"{H_TAG} <b>BƯỚC 2/6: CHỌN PHÂN LOẠI SẢN PHẨM</b>\n"
        f"{H_LINK} <a href=\"{link_url}\">Link {current_idx + 1}/{len(products)}</a>\n"
        f"{H_CART} SP: <b>{product_name}</b>{selected_line}\n\n"
        f"{H_ARROW} Chọn <b>{group_name}</b>:"
    )
    rows = option_button_rows(
        options,
        f"ov_{step}",
        button_labels=product_variant_button_labels(product, step, options),
    )
    if step > 0:
        rows.append([InlineKeyboardButton("Chọn lại bước trước", callback_data="ov_back")])
    rows.append([InlineKeyboardButton("  Hủy form", callback_data=f"cancel_order_{update.effective_user.id}")])
    reply_markup = InlineKeyboardMarkup(rows)

    if update.callback_query:
        msg = await update.callback_query.edit_message_text(text, reply_markup=reply_markup, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    else:
        msg = await (msg_ref or update.message).reply_text(text, reply_markup=reply_markup, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    remember_cleanup_msg(context, msg)
    return States.CHON_PHAN_LOAI

async def prompt_current_product_model(update: Update, context: ContextTypes.DEFAULT_TYPE, msg_ref=None) -> int:
    products = context.user_data.get("order_products") or []
    current_idx = int(context.user_data.get("current_product_index", 0))
    if current_idx >= len(products):
        await (msg_ref or update.effective_message).reply_text(
            f"{H_TICK} Đã nhập xong phân loại sản phẩm.",
            parse_mode=ParseMode.HTML
        )
        return await prompt_address_version(update, context, "order", msg_ref)

    product = products[current_idx]
    product["selected_variant_choices"] = []
    product.pop("selected_model_name", None)
    product.pop("selected_model_id", None)
    product.pop("selected_model_index", None)
    if product_variant_options(product, 0):
        return await prompt_product_variant_step(update, context, msg_ref)
    if product.get("variants") and not product_has_available_variants(product):
        return await prompt_product_variant_step(update, context, msg_ref)

    link_url = html.escape(product_display_url(product), quote=True)
    product_name = html.escape(str(product.get("product_name") or product.get("name") or f"Link {current_idx + 1}"))
    warning = product.get("scan_warning")
    warning_line = f"\n{H_WARN} <i>{html.escape(str(warning))}</i>\n" if warning else "\n"
    text = (
        f"{H_TAG} <b>BƯỚC 2/6: NHẬP PHÂN LOẠI SẢN PHẨM</b>\n"
        f"{H_LINK} <a href=\"{link_url}\">Link {current_idx + 1}/{len(products)}</a>\n\n"
        f"{H_CART} SP: <b>{product_name}</b>{warning_line}"
        f"{H_ARROW} Gửi <b>loại sản phẩm</b> cho link này.\n"
        f"<i>Ví dụ: 300GR BÁNH, size M màu đen, combo 2 món...</i>"
    )
    if update.callback_query:
        msg = await update.callback_query.edit_message_text(
            text,
            reply_markup=product_cancel_keyboard(update.effective_user.id),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True
        )
    else:
        msg = await (msg_ref or update.message).reply_text(
            text,
            reply_markup=product_cancel_keyboard(update.effective_user.id),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True
        )
    context.user_data.setdefault("cleanup_msgs", []).append(msg.message_id)
    return States.CHON_PHAN_LOAI

async def chon_phan_loai_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    data = query.data
    products, current_idx, product = current_order_product(context)
    if not product:
        await query.answer("Phiên đặt hàng đã hết hạn.", show_alert=True)
        return ConversationHandler.END

    if data == "ov_back":
        selected_choices = product.get("selected_variant_choices") or []
        if selected_choices:
            product["selected_variant_choices"] = selected_choices[:-1]
        await query.answer()
        return await prompt_product_variant_step(update, context)

    parts = data.split("_")
    if len(parts) != 3:
        await query.answer("Nút phân loại không hợp lệ.", show_alert=True)
        return States.CHON_PHAN_LOAI
    try:
        step = int(parts[1])
        option_idx = int(parts[2])
    except ValueError:
        await query.answer("Nút phân loại không hợp lệ.", show_alert=True)
        return States.CHON_PHAN_LOAI

    selected_choices = product.get("selected_variant_choices") or []
    if step != len(selected_choices):
        await query.answer("Lựa chọn này đã cũ, vui lòng bấm lại theo màn hình hiện tại.", show_alert=True)
        return States.CHON_PHAN_LOAI

    options = product_variant_options(product, step)
    if option_idx < 0 or option_idx >= len(options):
        await query.answer("Phân loại không còn hợp lệ.", show_alert=True)
        return States.CHON_PHAN_LOAI

    selected_choices.append(options[option_idx])
    product["selected_variant_choices"] = selected_choices
    matches = product_variant_matches(product, selected_choices)
    if not matches:
        await query.answer("Không tìm thấy phân loại khớp.", show_alert=True)
        product["selected_variant_choices"] = selected_choices[:-1]
        return States.CHON_PHAN_LOAI

    await query.answer()
    next_options = product_variant_options(product, len(selected_choices))
    if next_options:
        return await prompt_product_variant_step(update, context)

    apply_selected_product_variant(product, find_selected_variant(product))
    return await prompt_current_product_quantity(update, context)

async def nhan_phan_loai_san_pham(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    model_name = update.message.text.strip()
    if not model_name:
        msg = await update.message.reply_text(
            f"{H_WARN} Phân loại không được để trống. Vui lòng nhập lại:",
            parse_mode=ParseMode.HTML
        )
        context.user_data.setdefault("cleanup_msgs", []).extend([update.message.message_id, msg.message_id])
        return States.CHON_PHAN_LOAI

    submitted_links = extract_shopee_product_links(model_name)
    if submitted_links:
        products = context.user_data.get("order_products") or []
        current_idx = int(context.user_data.get("current_product_index", 0))
        if current_idx >= len(products):
            await update.message.reply_text(f"{H_WARN} Phiên đặt hàng đã hết hạn. Vui lòng tạo lại đơn.", parse_mode=ParseMode.HTML)
            return ConversationHandler.END

        link = submitted_links[0]
        progress = await update.message.reply_text(
            f"{H_WAIT} Đây là link sản phẩm, bot đang tự quét lại phân loại...",
            parse_mode=ParseMode.HTML,
        )
        context.user_data.setdefault("cleanup_msgs", []).extend([update.message.message_id, progress.message_id])
        ok, payload = await fetch_order_product_from_link(update.effective_user.id, link, current_idx + 1)
        if ok and isinstance(payload, dict):
            payload["discount_rule"] = normalize_discount_rule(context.user_data.get("p_discount_rule"))
            products[current_idx] = payload
            product_links = context.user_data.get("product_links") or []
            if current_idx < len(product_links):
                product_links[current_idx] = link
            await progress.edit_text(
                f"{H_TICK} Đã quét lại link. Bot sẽ hiển thị phân loại vừa lấy được.",
                parse_mode=ParseMode.HTML,
            )
            return await prompt_current_product_model(update, context, progress)

        await progress.edit_text(
            f"{H_WARN} Bot đã tự thử lại nhưng vẫn chưa lấy được phân loại.\n"
            f"<i>{html.escape(str(payload or 'Không rõ lỗi')[:300])}</i>\n\n"
            f"{H_ARROW} Vui lòng nhập tên phân loại thủ công, không gửi lại link.",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return States.CHON_PHAN_LOAI

    if len(model_name) > 120:
        msg = await update.message.reply_text(
            f"{H_WARN} Phân loại quá dài. Vui lòng nhập ngắn hơn 120 ký tự:",
            parse_mode=ParseMode.HTML
        )
        context.user_data.setdefault("cleanup_msgs", []).extend([update.message.message_id, msg.message_id])
        return States.CHON_PHAN_LOAI

    products = context.user_data.get("order_products") or []
    current_idx = int(context.user_data.get("current_product_index", 0))
    if current_idx >= len(products):
        await update.message.reply_text(f"{H_WARN} Phiên đặt hàng đã hết hạn. Vui lòng tạo lại đơn.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    product = products[current_idx]
    if product.get("variants"):
        matched_variant = find_product_variant_by_text(product, model_name)
        if matched_variant and variant_is_available(matched_variant):
            apply_selected_product_variant(product, matched_variant)
            context.user_data.setdefault("cleanup_msgs", []).append(update.message.message_id)
            return await prompt_current_product_quantity(update, context, update.message)
        warning = "Phân loại này đã hết hàng." if matched_variant else "Vui lòng chọn phân loại còn hàng bằng các nút."
        await update.message.reply_text(f"{H_WARN} {warning}", parse_mode=ParseMode.HTML)
        return await prompt_product_variant_step(update, context, update.message)

    product["selected_model_name"] = model_name
    product["selected_model_id"] = None
    product["selected_model_index"] = 0
    product["models"] = [{"index": 0, "name": model_name, "button_name": model_name, "model_id": None, "stock": None}]
    context.user_data.setdefault("cleanup_msgs", []).append(update.message.message_id)
    return await prompt_current_product_quantity(update, context, update.message)

async def complete_current_product_quantity(update: Update, context: ContextTypes.DEFAULT_TYPE, quantity: int) -> int:
    products, current_idx, product = current_order_product(context)
    if not product:
        msg_ref = update.callback_query.message if update.callback_query else update.message
        await msg_ref.reply_text(f"{H_WARN} Phiên đặt hàng đã hết hạn. Vui lòng tạo lại đơn.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    await refresh_selected_variation_pricing(product, quantity)
    selected_stock = product.get("selected_stock")
    if selected_stock is not None and quantity > int(selected_stock):
        msg_ref = update.callback_query.message if update.callback_query else update.message
        await msg_ref.reply_text(
            f"{H_WARN} Phân loại này chỉ còn <b>{int(selected_stock):,}</b> sản phẩm. Vui lòng chọn số lượng nhỏ hơn:",
            parse_mode=ParseMode.HTML,
        )
        return States.CHON_SO_LUONG

    apply_product_discount_pricing(product, quantity)
    if update.message:
        context.user_data.setdefault("cleanup_msgs", []).append(update.message.message_id)
    context.user_data["current_product_index"] = current_idx + 1

    if context.user_data["current_product_index"] < len(products):
        calculation_msg = await update.effective_chat.send_message(
            f"{H_TICK} <b>Đã tính tiền link {current_idx + 1}</b>\n"
            f"{H_CART} SP: <b>{html.escape(str(product.get('product_name') or product.get('name') or f'Link {current_idx + 1}'))}</b>\n"
            f"{H_TAG} Loại: <b>{html.escape(str(product.get('selected_model_name') or 'Mặc định'))}</b>\n"
            f"{H_BOX} Số lượng: <b>{quantity}</b>"
            f"{product_pricing_text(product)}",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        remember_cleanup_msg(context, calculation_msg)
        if update.callback_query:
            return await prompt_current_product_model(update, context)
        msg = await update.message.reply_text(
            f"{H_TICK} Đã lưu số lượng <b>{quantity}</b> cho link {current_idx + 1}.\n{H_ARROW} Tiếp tục chọn phân loại cho link kế tiếp.",
            parse_mode=ParseMode.HTML
        )
        context.user_data.setdefault("cleanup_msgs", []).append(msg.message_id)
        return await prompt_current_product_model(update, context, msg)

    summary = build_order_products_summary(products)
    text = (
        f"{H_TICK} <b>Đã tính xong sản phẩm hiện tại</b>\n\n{summary}\n\n"
        f"{H_ARROW} Bạn có muốn nhập thêm link sản phẩm không?"
    )
    more_links_keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("Thêm link sản phẩm", callback_data="order_more_yes")],
        [InlineKeyboardButton("Không, tiếp tục nhập địa chỉ", callback_data="order_more_no")],
    ])
    if update.callback_query:
        msg = await update.callback_query.edit_message_text(
            text,
            reply_markup=more_links_keyboard,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True
        )
    else:
        msg = await update.message.reply_text(
            text,
            reply_markup=more_links_keyboard,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True
        )
    context.user_data.setdefault("cleanup_msgs", []).append(msg.message_id)
    return States.CHON_THEM_LINK

async def order_more_link_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if query.data == "order_more_no":
        return await prompt_address_version(update, context, "order", query.message)
    await query.edit_message_text(
        f"{H_LINK} Gửi thêm một hoặc nhiều <b>link sản phẩm Shopee</b>:",
        reply_markup=product_cancel_keyboard(update.effective_user.id),
        parse_mode=ParseMode.HTML,
    )
    return States.CHON_THEM_LINK

async def nhan_them_link_san_pham(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    links = extract_shopee_product_links(update.message.text or "")
    if not links:
        await update.message.reply_text(f"{H_WARN} Vui lòng gửi ít nhất một link Shopee hợp lệ.", parse_mode=ParseMode.HTML)
        return States.CHON_THEM_LINK
    progress = await update.message.reply_text(f"{H_WAIT} Đang kiểm tra thêm <b>{len(links)}</b> link...", parse_mode=ParseMode.HTML)
    products = context.user_data.setdefault("order_products", [])
    start_index = len(products)
    results = await fetch_variants_api_products_bulk(links)
    for offset, (link, result) in enumerate(zip(links, results), 1):
        ok, payload = result
        if not ok or not isinstance(payload, dict):
            payload = make_manual_order_product(link, start_index + offset, str(payload or "Không lấy được dữ liệu tự động."))
        payload["discount_rule"] = normalize_discount_rule(context.user_data.get("p_discount_rule"))
        payload["discount_name"] = str(context.user_data.get("p_name") or "")
        products.append(payload)
        context.user_data.setdefault("product_links", []).append(link)
    context.user_data["current_product_index"] = start_index
    await progress.edit_text(f"{H_TICK} Đã thêm <b>{len(links)}</b> link. Tiếp tục chọn phân loại.", parse_mode=ParseMode.HTML)
    return await prompt_current_product_model(update, context, progress)

async def chon_so_luong_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    data = query.data
    if data == "oq_other":
        await query.answer()
        msg = await query.edit_message_text(
            f"{H_BOX} Nhập <b>số lượng</b> bạn muốn mua bằng số từ <b>1</b> đến <b>{ORDER_MAX_QTY_PER_ITEM}</b>:",
            reply_markup=product_cancel_keyboard(update.effective_user.id),
            parse_mode=ParseMode.HTML
        )
        remember_cleanup_msg(context, msg)
        return States.CHON_SO_LUONG

    try:
        quantity = int(data.split("_", 1)[1])
        if quantity < 1 or quantity > ORDER_MAX_QTY_PER_ITEM:
            raise ValueError
    except Exception:
        await query.answer("Số lượng không hợp lệ.", show_alert=True)
        return States.CHON_SO_LUONG

    await query.answer(f"Đã chọn {quantity}")
    return await complete_current_product_quantity(update, context, quantity)

async def nhan_so_luong_san_pham(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw_qty = update.message.text.strip()
    try:
        quantity = int(raw_qty)
        if quantity < 1 or quantity > ORDER_MAX_QTY_PER_ITEM:
            raise ValueError
    except ValueError:
        msg = await update.message.reply_text(
            f"{H_WARN} Số lượng không hợp lệ. Vui lòng nhập số từ <b>1</b> đến <b>{ORDER_MAX_QTY_PER_ITEM}</b>:",
            parse_mode=ParseMode.HTML
        )
        context.user_data.setdefault("cleanup_msgs", []).extend([update.message.message_id, msg.message_id])
        return States.CHON_SO_LUONG

    return await complete_current_product_quantity(update, context, quantity)

async def nhan_link(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw_text = update.message.text.strip()
    links = extract_shopee_product_links(raw_text)
    if not links:
        msg = await update.message.reply_text(f"{H_WARN} Vui lòng gửi ít nhất 1 link Shopee hợp lệ:", parse_mode=ParseMode.HTML)
        context.user_data.setdefault('cleanup_msgs', []).extend([update.message.message_id, msg.message_id])
        return States.CHON_LINK

    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)
    scan_msg = await update.message.reply_text(
        f"{H_WAIT} Đã nhận <b>{len(links)}</b> link. Bot đang lấy tên sản phẩm và phân loại...",
        parse_mode=ParseMode.HTML
    )
    context.user_data.setdefault('cleanup_msgs', []).append(scan_msg.message_id)

    # API server xử lý tuần tự trên cùng một phiên Chrome; không quét song song từng link.
    scan_results = await fetch_variants_api_products_bulk(links)
    order_products = []
    variant_ready_count = 0
    failed_count = 0
    for idx, (link, result) in enumerate(zip(links, scan_results), 1):
        ok, payload = result
        if ok and isinstance(payload, dict):
            payload["discount_rule"] = normalize_discount_rule(context.user_data.get("p_discount_rule"))
            payload["discount_name"] = str(context.user_data.get("p_name") or "")
            order_products.append(payload)
            if payload.get("variants"):
                variant_ready_count += 1
            continue
        manual_product = make_manual_order_product(link, idx, str(payload or "Không lấy được phân loại tự động, vui lòng nhập tay."))
        manual_product["discount_rule"] = normalize_discount_rule(context.user_data.get("p_discount_rule"))
        manual_product["discount_name"] = str(context.user_data.get("p_name") or "")
        order_products.append(manual_product)
        failed_count += 1

    discount_rule = normalize_discount_rule(context.user_data.get("p_discount_rule"))
    for product in order_products:
        product["discount_rule"] = discount_rule
        product["discount_name"] = str(context.user_data.get("p_name") or "")

    context.user_data['product_links'] = links
    context.user_data['order_products'] = order_products
    context.user_data['current_product_index'] = 0
    status_parts = [f"{H_TICK} Đã nhận <b>{len(links)}</b> link."]
    if variant_ready_count:
        status_parts.append(f"{H_TAG} Tự động đọc được phân loại cho <b>{variant_ready_count}</b> link.")
    if failed_count:
        status_parts.append(f"{H_WARN} <b>{failed_count}</b> link sẽ nhập phân loại thủ công nếu API chưa đọc được.")
    status_parts.append(f"{H_ARROW} Bắt đầu chọn phân loại và số lượng cho từng link.")
    msg = await scan_msg.edit_text(
        "\n".join(status_parts),
        parse_mode=ParseMode.HTML
    )
    remember_cleanup_msg(context, msg)
    return await prompt_current_product_model(update, context, msg)

async def nhan_tinh(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)
    msg = await update.message.reply_text(
        f"{H_WARN} Không nhập tỉnh/phường xã thủ công ở bước này. Hãy chọn bằng nút 2026 hoặc Cũ để tránh nhập sai danh mục.",
        parse_mode=ParseMode.HTML,
    )
    context.user_data['cleanup_msgs'].append(msg.message_id)
    return await prompt_address_version(update, context, "order", msg)

async def nhan_xa(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)
    msg = await update.message.reply_text(
        f"{H_WARN} Không nhập phường/xã thủ công. Hãy chọn lại bằng danh mục 2026 hoặc Cũ.",
        parse_mode=ParseMode.HTML,
    )
    context.user_data['cleanup_msgs'].append(msg.message_id)
    return await prompt_address_version(update, context, "order", msg)

async def nhan_duong(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    detail = html.escape(update.message.text.strip())
    suffix = context.user_data.get("address_suffix")
    if not suffix:
        suffix = ", ".join(
            part for part in [
                context.user_data.get("xa", ""),
                context.user_data.get("district", ""),
                context.user_data.get("tinh", ""),
            ]
            if part
        )
    context.user_data['address'] = f"{detail}, {suffix}" if suffix else detail
    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("  Hủy", callback_data=f"cancel_order_{update.effective_user.id}")]])
    msg = await update.message.reply_text(f"{H_PIN} <i>Địa chỉ: {context.user_data['address']}</i>\n\n{H_USER} <b>BƯỚC 6/6:</b> Nhập <b>HỌ VÀ TÊN</b> người nhận hàng:", reply_markup=kb, parse_mode=ParseMode.HTML)
    context.user_data['cleanup_msgs'].append(msg.message_id)
    return States.CHON_TEN_NGUOI_NHAN

async def nhan_ghi_chu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data['note'] = html.escape(update.message.text.strip())
    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("  Hủy", callback_data=f"cancel_order_{update.effective_user.id}")]])
    msg = await update.message.reply_text(f"{H_NOTE} <i>Ghi chú đã nhập.</i>\n\n{H_USER} <b>BƯỚC 6/6:</b> Nhập <b>HỌ VÀ TÊN</b> người nhận hàng:", reply_markup=kb, parse_mode=ParseMode.HTML)
    context.user_data['cleanup_msgs'].append(msg.message_id)
    return States.CHON_TEN_NGUOI_NHAN

async def nhan_ten_nguoi_nhan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data['receiver_name'] = html.escape(update.message.text.strip())
    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("  Hủy", callback_data=f"cancel_order_{update.effective_user.id}")]])
    msg = await update.message.reply_text(f"{H_USER} <i>Người nhận: <code>{context.user_data['receiver_name']}</code></i>\n\n{H_CALL} Nhập <b>SỐ ĐIỆN THOẠI</b> của bạn:", reply_markup=kb, parse_mode=ParseMode.HTML)
    context.user_data['cleanup_msgs'].append(msg.message_id)
    return States.CHON_SDT

async def nhan_sdt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    phone = update.message.text.strip()
    if not re.match(r"^(0|\+84)[3|5|7|8|9][0-9]{8}$", phone):
        msg = await update.message.reply_text(f"{H_WARN} SĐT không hợp lệ! Vui lòng nhập lại:", parse_mode=ParseMode.HTML)
        context.user_data.setdefault('cleanup_msgs', []).extend([update.message.message_id, msg.message_id])
        return States.CHON_SDT

    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)
    await cleanup_messages(context, update.effective_chat.id)

    order_id = gen_order_id("DH")
    data, user = context.user_data, update.effective_user
    context.user_data['order_id'] = order_id

    if data.get('order_products'):
        items = []
        for product in data['order_products']:
            apply_product_discount_pricing(product, int(product.get("quantity") or 1))
            display_link = product_display_url(product)
            cod_amount = product.get("cod_amount")
            items.append({
                "link": display_link,
                "original_link": product.get("original_link", ""),
                "resolved_link": product.get("url", ""),
                "shop_id": product.get("shop_id"),
                "item_id": product.get("item_id"),
                "product_name": product.get("product_name"),
                "model_name": product.get("selected_model_name", "Mặc định"),
                "model_id": product.get("selected_model_id"),
                "model_index": product.get("selected_model_index", 0),
                "variant_choices": product.get("selected_variant_choices", []),
                "quantity": product.get("quantity", 1),
                "unit_price": product.get("selected_unit_price"),
                "gia_phan_loai": product.get("selected_unit_price"),
                "price_before_discount": product.get("selected_price_before_discount"),
                "stock_at_order": product.get("selected_stock"),
                "subtotal": product.get("subtotal"),
                "thanh_tien_san_pham": product.get("subtotal"),
                "discount_rule": normalize_discount_rule(product.get("discount_rule")),
                "discount_name": str(product.get("discount_name") or data.get("p_name") or ""),
                "discount_amount": int(product.get("discount_amount") or 0),
                "tien_giam": int(product.get("discount_amount") or 0),
                "cod_amount": int(cod_amount) if cod_amount is not None else 0,
                "tien_cod_phai_tra": int(cod_amount) if cod_amount is not None else 0,
                "spx_code": None,
                "carrier": Carrier.NONE,
                "tracking_history": [],
                "spx_stage": "",
                "advance_payment": int(cod_amount) if cod_amount is not None else 0,
                "last_notified_time_raw": 0,
                "last_notified_desc": ""
            })
        order_note = data.get('note', '')
    else:
        items = [{"link": link, "spx_code": None, "carrier": Carrier.NONE, "tracking_history": [], "spx_stage": "", "advance_payment": 0, "cod_amount": 0, "tien_cod_phai_tra": 0, "last_notified_time_raw": 0, "last_notified_desc": ""} for link in data.get('product_links', [])]
        order_note = data.get('note', '')

    total_product_amount = sum(int(item.get("subtotal") or 0) for item in items)
    total_discount_amount = sum(int(item.get("discount_amount") or 0) for item in items)
    total_cod_amount = sum(int(item.get("cod_amount") or 0) for item in items)
    await orders_col.insert_one({
        "order_id": order_id, "user_id": user.id, "chat_id": update.effective_chat.id,
        "user_name": html.escape(user.full_name), "username": user.username,
        "receiver_name": data.get('receiver_name', 'Không có'), "product_id": data.get('p_id'),
        "product_name": data['p_name'], "price": data['p_price'],
        "address": data['address'], "note": order_note, "phone": html.escape(phone),
        "discount_rule": normalize_discount_rule(data.get("p_discount_rule")),
        "total_product_amount": total_product_amount,
        "tong_tien_san_pham": total_product_amount,
        "total_discount_amount": total_discount_amount,
        "tong_tien_giam": total_discount_amount,
        "total_cod_amount": total_cod_amount,
        "cod_amount": total_cod_amount,
        "tong_tien_cod_phai_tra": total_cod_amount,
        "type": ProductType.ORDER, "status": OrderStatus.WAIT_BILL, "items": items, "created_at": datetime.now(VN_TZ)
    })
    return await render_payment_method(update, context, order_id, data['p_price'], is_callback=False)

# --- HANDLER: XỬ LÝ CHỌN CÁCH THANH TOÁN ---
def generate_bill_caption(order: dict) -> str:
    o_type = order.get('type')
    order_id = order['order_id']
    price = order['price']

    if o_type == ProductType.ACC:
        qty = order.get('qty', 1)
        return f"{H_TICK} <b>ĐANG CHỜ THANH TOÁN</b>\n{H_TAG} Mã đơn: <code>{order_id}</code>\n{H_BOX} Sản phẩm: <b>{order['product_name']}</b>\n{H_LINK} Số lượng: <b>{qty}</b>\n{H_MONEY} Cần thanh toán: <b>{price:,} VNĐ</b>\n\n⚡️ <b>HỆ THỐNG DUYỆT TỰ ĐỘNG</b>\n{H_ARROW} Vui lòng quét mã QR bên dưới. Nội dung chuyển khoản BẮT BUỘC là: <code>{order_id}</code>\n<i>(Bot sẽ tự động gửi File Tài Khoản cho bạn ngay sau khi nhận được tiền)</i>"
    elif o_type == ProductType.TUT:
        return f"{H_TICK} <b>ĐANG CHỜ THANH TOÁN</b>\n{H_TAG} Mã đơn: <code>{order_id}</code>\n{H_BOX} Sản phẩm: <b>{order['product_name']}</b>\n{H_MONEY} Cần thanh toán: <b>{price:,} VNĐ</b>\n\n⚡️ <b>HỆ THỐNG DUYỆT TỰ ĐỘNG</b>\n{H_ARROW} Quét mã QR bên dưới, Nội dung chuyển khoản BẮT BUỘC: <code>{order_id}</code>\n<i>(Sau khi nhận tiền, bot sẽ tự động duyệt bạn vào kênh Private)</i>"
    else:
        items_summary = build_order_items_summary(order.get('items') or [])
        products_part = f"{items_summary}\n" if items_summary else ""
        note_part = f"{H_NOTE} Ghi chú: <b>{html.escape(str(order.get('note')))}</b>\n" if order.get('note') else ""
        return f"{H_TICK} <b>ĐANG CHỜ THANH TOÁN</b>\n{H_TAG} Mã đơn: <code>{order_id}</code>\n{products_part}{H_USER} Người nhận: <code>{order.get('receiver_name', '')}</code>\n{H_PIN} Giao tới: <code>{order.get('address','')}</code>\n{note_part}{H_MONEY} Cần thanh toán: <b>{price:,} VNĐ</b>\n\n⚡️ <b>HỆ THỐNG DUYỆT ĐƠN TỰ ĐỘNG</b>\n{H_ARROW} Vui lòng quét mã QR bên dưới. Nội dung chuyển khoản BẮT BUỘC là: <code>{order_id}</code>\n\n{H_DOWN} <i>Nếu không quét được mã, bạn có thể chuyển khoản thủ công và GỬI ẢNH CHUYỂN KHOẢN vào đây để Admin duyệt.</i>"

async def xu_ly_thanh_toan_qr(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    order_id = query.data.split('_')[2]
    user_id = update.effective_user.id

    order = await orders_col.find_one({"order_id": order_id, "user_id": user_id})
    if not order or order.get('status') != OrderStatus.WAIT_BILL:
        await query.edit_message_text(f"{H_WARN} Đơn hàng không hợp lệ hoặc đã được xử lý.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    price = order['price']
    qr_url = f"https://img.vietqr.io/image/{BANK_ID}-{BANK_ACC}-compact2.png?amount={price}&addInfo={order_id}&accountName={urllib.parse.quote(BANK_NAME)}"
    bill_txt = generate_bill_caption(order)
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("  Hủy đơn", callback_data=f"cancel_order_{user_id}")]])

    # Cố gắng xoá tin nhắn menu phương thức thanh toán
    try:
        await query.message.delete()
    except Exception:
        pass

    # Xử lý dự phòng (Fallback) khi API VietQR bị lỗi/chậm
    try:
        msg = await context.bot.send_photo(chat_id=query.message.chat_id, photo=qr_url, caption=bill_txt, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Lỗi tải ảnh QR VietQR (Thanh toán): {e}")
        fallback_txt = bill_txt + f"\n\n{H_WARN} <i>Hệ thống tạo ảnh QR đang quá tải, bạn vui lòng tự chuyển khoản theo thông tin dưới đây:\n🏦 Ngân hàng: <b>{BANK_ID}</b>\n💳 STK: <b>{BANK_ACC}</b>\n👤 Tên: <b>{BANK_NAME}</b></i>"
        msg = await context.bot.send_message(chat_id=query.message.chat_id, text=fallback_txt, reply_markup=kb, parse_mode=ParseMode.HTML)

    await orders_col.update_one({"order_id": order_id}, {"$set": {"bill_msg_id": msg.message_id}})
    return States.GUI_BILL

async def xu_ly_thanh_toan_sodu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    order_id = query.data.split('_')[2]
    user_id = update.effective_user.id

    order = await orders_col.find_one({"order_id": order_id, "user_id": user_id})
    if not order or order.get('status') != OrderStatus.WAIT_BILL:
        await query.answer("⚠️ Đơn hàng không hợp lệ hoặc đã xử lý.", show_alert=True)
        return ConversationHandler.END

    if order.get('type') == ProductType.TUT:
        await query.answer("Đơn TUT bắt buộc thanh toán qua QR ngân hàng.", show_alert=True)
        text, reply_markup = build_payment_method_view(user_id, order_id, order['price'], qr_only=True)
        try:
            await query.edit_message_text(text, reply_markup=reply_markup, parse_mode=ParseMode.HTML)
        except Exception:
            pass
        return States.CHON_THANH_TOAN

    price = order['price']
    user_doc = await users_col.find_one({"user_id": user_id})
    balance = user_doc.get("balance", 0) if user_doc else 0

    if balance < price:
        await query.answer("❌ Số dư của bạn không đủ để thanh toán. Vui lòng Nạp thêm tiền hoặc chọn Chuyển khoản QR!", show_alert=True)
        return States.CHON_THANH_TOAN

    await query.answer("✅ Thanh toán bằng Số dư thành công!")
    await users_col.update_one({"user_id": user_id}, {"$inc": {"balance": -price}})

    await query.edit_message_text(f"{H_TICK} <b>ĐÃ THANH TOÁN BẰNG SỐ DƯ</b>\n{H_TAG} Mã đơn: <code>{order_id}</code>\n{H_MONEY} Số tiền đã trừ: <b>{price:,} VNĐ</b>\n\n<i>Hệ thống đang tự động xử lý đơn hàng của bạn...</i>", parse_mode=ParseMode.HTML)

    asyncio.create_task(process_successful_payment(context, order, amount_in=price))
    context.user_data.clear()
    return ConversationHandler.END

# --- JOBS CHỜ BILL & XỬ LÝ HÌNH ẢNH BILL CŨ ---
def _register_bill_jobs(context, chat_id, user_id, order_id):
    if context.job_queue:
        context.job_queue.run_once(remind_bill_job, 180, data={"chat_id": chat_id, "order_id": order_id, "time_str": "3"}, name=f"remind_3m_{order_id}")
        context.job_queue.run_once(remind_bill_job, 480, data={"chat_id": chat_id, "order_id": order_id, "time_str": "8"}, name=f"remind_8m_{order_id}")
        context.job_queue.run_once(cancel_bill_job, 600, data={"chat_id": chat_id, "user_id": user_id, "order_id": order_id}, name=f"cancel_{order_id}")

async def remind_bill_job(context: ContextTypes.DEFAULT_TYPE):
    data = context.job.data
    order = await orders_col.find_one({"order_id": data['order_id']})
    if order and order.get('status') == OrderStatus.WAIT_BILL:
        try: await context.bot.send_message(chat_id=data['chat_id'], text=f"{H_TIME} <b>NHẮC NHỞ:</b> Đã {data.get('time_str', '3')} phút trôi qua, bạn nhớ hoàn tất thanh toán để hệ thống lên đơn <code>{data['order_id']}</code> nhé!", parse_mode=ParseMode.HTML)
        except Exception: pass

async def cancel_bill_job(context: ContextTypes.DEFAULT_TYPE):
    data = context.job.data
    order_id = data['order_id']
    order = await orders_col.find_one({"order_id": order_id})
    if order and order.get('status') == OrderStatus.WAIT_BILL:
        await orders_col.delete_one({"order_id": order_id})
        try:
            msg_id = order.get('bill_msg_id')
            if msg_id:
                try:
                    await context.bot.edit_message_caption(
                        chat_id=data['chat_id'],
                        message_id=msg_id,
                        caption=f"{H_BAN} <b>ĐƠN HÀNG ĐÃ BỊ HỦY</b>\nMã đơn: <code>{order_id}</code>\nLý do: Hết thời gian chờ thanh toán (10 phút).",
                        parse_mode=ParseMode.HTML,
                        reply_markup=None
                    )
                except Exception:
                    await context.bot.edit_message_text(
                        chat_id=data['chat_id'],
                        message_id=msg_id,
                        text=f"{H_BAN} <b>ĐƠN HÀNG ĐÃ BỊ HỦY</b>\nMã đơn: <code>{order_id}</code>\nLý do: Hết thời gian chờ thanh toán (10 phút).",
                        parse_mode=ParseMode.HTML,
                        reply_markup=None
                    )
            await context.bot.send_message(chat_id=data['chat_id'], text=f"{H_BAN} <b>HỦY TỰ ĐỘNG:</b> Đơn hàng <code>{order_id}</code> đã bị hủy do quá 10 phút không thanh toán.", parse_mode=ParseMode.HTML)
            user_data = context.application.user_data.get(data.get('user_id'))
            if user_data and user_data.get('order_id') == order_id: user_data.clear()
        except Exception: pass

async def nhan_bill(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    order_id = context.user_data.get('order_id')
    if not order_id:
        context.user_data.clear()
        return ConversationHandler.END

    order = await orders_col.find_one({"order_id": order_id})

    if not order or order.get('status') != OrderStatus.WAIT_BILL:
        context.user_data.clear()
        await update.message.reply_text("✅ <b>Hệ thống đã tự động nhận diện thanh toán cho đơn trước đó!</b>\n👉 Bot đã đóng phiên chờ Bill.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    if not update.message.photo:
        await update.message.reply_text(f"{H_WARN} Vui lòng gửi bằng HÌNH ẢNH Bill thanh toán!", parse_mode=ParseMode.HTML)
        return States.GUI_BILL

    if context.job_queue:
        for j_name in [f"remind_3m_{order_id}", f"remind_8m_{order_id}", f"cancel_{order_id}"]:
            for job in context.job_queue.get_jobs_by_name(j_name): job.schedule_removal()

    photo_file_id = update.message.photo[-1].file_id
    await orders_col.update_one({"order_id": order_id}, {"$set": {"status": OrderStatus.WAIT_ADMIN}})
    await update.message.reply_text(f"{H_TICK} Đã gửi Bill! Đơn <code>{order_id}</code> đang chờ duyệt.", parse_mode=ParseMode.HTML)

    user_full_name = order.get('user_name', 'Khách')
    nguoi_dat = f"<a href='tg://user?id={order['user_id']}'>{user_full_name}</a>"

    if order.get('type') == ProductType.ACC:
        admin_msg = f"{H_ALARM} <b>ĐƠN MUA ACC: <code>{order_id}</code></b>\nKhách: <b>{nguoi_dat}</b>\nSP: <b>{order['product_name']}</b>\nSL: <b>{order.get('qty', 1)}</b>\nTiền: <b>{order['price']:,}đ</b>"
    elif order.get('type') == ProductType.TUT:
        admin_msg = f"{H_ALARM} <b>ĐƠN MUA TUT: <code>{order_id}</code></b>\nKhách: <b>{nguoi_dat}</b>\nSP: <b>{order['product_name']}</b>\nTiền: <b>{order['price']:,}đ</b>"
    elif order.get('type') == ProductType.TOPUP:
        admin_msg = f"{H_ALARM} <b>ĐƠN NẠP TIỀN: <code>{order_id}</code></b>\nKhách: <b>{nguoi_dat}</b>\nTiền nạp: <b>{order['price']:,}đ</b>"
    else:
        order = migrate_order_to_multi_link(order)
        links_text = build_admin_items_text(order['items'])
        admin_msg = f"{H_ALARM} <b>ĐƠN ĐẶT HÀNG: <code>{order_id}</code></b>\nKhách: <b>{nguoi_dat}</b>\nSP: <b>{order['product_name']}</b>\n{links_text}\nTiền DV: <b>{order['price']:,}đ</b>\nSĐT: <code>{order.get('phone')}</code>\nĐịa chỉ: <code>{order.get('address')}</code>"

    admin_kb = [[
        InlineKeyboardButton("  Duyệt", callback_data=f"admin_approve_{order_id}"),
        InlineKeyboardButton("  Hủy", callback_data=f"admin_reject_start_{order_id}")
    ]]

    for admin_id in ADMIN_IDS:
        asyncio.create_task(send_photo_notification(
            context,
            admin_id,
            photo_file_id,
            admin_msg,
            reply_markup=InlineKeyboardMarkup(admin_kb),
        ))

    context.user_data.clear()
    return ConversationHandler.END


# ==========================================================
# [10] XỬ LÝ THANH TOÁN & QUẢN LÝ ĐƠN (ADMIN)
# ==========================================================
def should_award_referral_commission(order: dict) -> bool:
    order_id = str(order.get("order_id") or "").upper()
    o_type = order.get("type", ProductType.ORDER)
    if o_type in [ProductType.TOPUP, ProductType.TRACKING_ONLY]:
        return False
    if order_id.startswith("NAP") or str(order.get("product_name") or "").strip().lower() == "nạp tiền vào số dư":
        return False
    return o_type in [ProductType.ORDER, ProductType.ACC, ProductType.TUT]

async def award_referral_commission_once(context: ContextTypes.DEFAULT_TYPE, order: dict) -> None:
    if not should_award_referral_commission(order):
        return

    order_id = order.get("order_id")
    user_id = order.get("user_id")
    user_doc = await users_col.find_one({"user_id": user_id})
    ref_id = user_doc.get("referrer_id") if user_doc else None
    if not ref_id or str(ref_id) == str(user_id):
        return

    try:
        commission = int(int(order.get("price", 0)) * 0.15)
    except Exception:
        commission = 0
    if commission <= 0:
        return

    lock_result = await orders_col.update_one(
        {"order_id": order_id, "commission_paid": {"$ne": True}},
        {"$set": {
            "commission_paid": True,
            "commission_referrer_id": ref_id,
            "commission_amount": commission,
            "commission_paid_at": datetime.now(VN_TZ),
        }}
    )
    if lock_result.modified_count == 0:
        return

    await users_col.update_one({"user_id": ref_id}, {"$inc": {"balance": commission}})
    ref_doc = await users_col.find_one({"user_id": ref_id})
    new_bal = ref_doc.get("balance", 0) if ref_doc else commission
    asyncio.create_task(send_user_notification(
        context,
        ref_id,
        f"{H_GIFT} <b>HOA HỒNG NHẬN ĐƯỢC!</b>\n"
        f"Người bạn mời vừa thanh toán dịch vụ.\n"
        f"🎁 Bạn nhận được <b>{commission:,}đ</b> (15%)!\n"
        f"💳 Số dư hiện tại: <b>{new_bal:,}đ</b>\n"
        f"<i>(Số tiền này có thể dùng để thanh toán mọi dịch vụ trên bot)</i>"
    ))

async def process_successful_payment(context: ContextTypes.DEFAULT_TYPE, order: dict, amount_in: int = 0):
    order_id = order['order_id']
    user_id = order['user_id']
    chat_id = order['chat_id']
    o_type = order.get('type', ProductType.ORDER)

    if order.get('bill_msg_id'):
        try:
            await context.bot.edit_message_caption(
                chat_id=chat_id,
                message_id=order['bill_msg_id'],
                caption=f"{H_TICK} <b>ĐÃ THANH TOÁN THÀNH CÔNG</b>\nMã đơn: <code>{order_id}</code>\nSố tiền: <b>{order['price']:,} VNĐ</b>\n\n<i>Hệ thống đã ghi nhận thanh toán của bạn.</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=None
            )
        except Exception:
            try:
                await context.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=order['bill_msg_id'],
                    text=f"{H_TICK} <b>ĐÃ THANH TOÁN THÀNH CÔNG</b>\nMã đơn: <code>{order_id}</code>\nSố tiền: <b>{order['price']:,} VNĐ</b>\n\n<i>Hệ thống đã ghi nhận thanh toán của bạn.</i>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=None
                )
            except Exception: pass

    await award_referral_commission_once(context, order)

    # Xử lý Logic từng loại đơn
    if o_type == ProductType.TOPUP:
        actual_topup = amount_in if amount_in > 0 else order['price']
        await users_col.update_one({"user_id": user_id}, {"$inc": {"balance": actual_topup}})
        await orders_col.update_one({"order_id": order_id}, {"$set": {"status": OrderStatus.COMPLETED}})

        user_doc_updated = await users_col.find_one({"user_id": user_id})
        new_balance = user_doc_updated.get("balance", 0)
        msg = f"{H_TADA} {H_TICK} <b>NẠP TIỀN THÀNH CÔNG!</b>\nBạn vừa nạp <b>{actual_topup:,}đ</b> vào tài khoản.\n{H_MONEY} Số dư hiện tại: <b>{new_balance:,}đ</b>"
        asyncio.create_task(send_user_notification(context, chat_id, msg))

    elif o_type == ProductType.ACC:
        qty = order.get('qty', 1)
        accs = await accounts_col.find({"product_id": order['product_id'], "status": "available"}).limit(qty).to_list(qty)

        if len(accs) < qty:
            asyncio.create_task(send_user_notification(context, chat_id, f"{H_WARN} Đơn <code>{order_id}</code> đã thanh toán nhưng kho không đủ số lượng. Vui lòng liên hệ Admin để nhận lại tiền!"))
            return

        acc_ids = [a['_id'] for a in accs]
        await accounts_col.delete_many({"_id": {"$in": acc_ids}})
        await orders_col.update_one({"order_id": order_id}, {"$set": {"status": OrderStatus.COMPLETED}})
        await record_product_sale_once(order)

        # TẠO NỘI DUNG FILE TXT XUẤT CHO KHÁCH
        content = "🎉 CẢM ƠN BẠN ĐÃ MUA TÀI KHOẢN TẠI HỆ THỐNG!\n"
        content += f"📅 Ngày giao dịch: {datetime.now(VN_TZ).strftime('%H:%M:%S %d/%m/%Y')}\n"
        content += "Chúc bạn một ngày làm việc hiệu quả ❤️\n"
        content += "━━━━━━━━━━━━━━━━━━━\n\n"
        delivered_account_names: List[str] = []
        delivered_accounts: List[dict] = []
        # CHỮ FOR PHẢI THẲNG HÀNG VỚI CHỮ CONTENT Ở TRÊN
        for i, a in enumerate(accs):
            acc_data = a.get('acc_data', '')
            email_data = a.get('email_data', '')

            # Quét lại lần nữa nếu dữ liệu cũ chưa được tách
            if not acc_data and 'data' in a:
                acc_data, email_data, _ = split_account_email_data(a['data'])

            display_name = extract_account_display_name(acc_data)
            delivered_account_names.append(display_name)
            delivered_accounts.append({
                "index": i + 1,
                "name": display_name,
                "acc_data": acc_data,
                "email_data": email_data,
                "raw": a.get("data") or acc_data,
            })
            content += f"--- [ ACCOUNT {i+1} ] ---\n"
            content += f"📌 TÀI KHOẢN:\n{acc_data}\n"
            if email_data:
                content += f"\n📧 EMAIL & KHÔI PHỤC:\n{email_data}\n"
            content += "━━━━━━━━━━━━━━━━━━━\n\n"


        file_obj = io.BytesIO(content.encode('utf-8'))
        file_obj.name = f"Accounts_{order_id}.txt"

        # GET BUY NOTE
        product_info = await products_col.find_one({"_id": ObjectId(order['product_id'])})
        buy_note = product_info.get('buy_note', '') if product_info else ''

        # TẠO TIN NHẮN HƯỚNG DẪN SIÊU ĐẸP
        caption_text = (
            f"{H_TADA} {H_TICK} <b>GIAO TÀI KHOẢN THÀNH CÔNG!</b>\n"
            f"Đơn hàng <code>{order_id}</code> hoàn tất.\n"
            f"{H_DOWN} Đây là file chứa <b>{qty}</b> tài khoản của bạn đã được sắp xếp gọn gàng.\n\n"
        )
        if buy_note:
            caption_text += f"━━━━━━━━━━━━━━━━━━━\n{H_NOTE} <b>LƯU Ý TỪ ADMIN:</b>\n<i>{buy_note}</i>\n\n"

        caption_text += (
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"{H_BULB} <b>HƯỚNG DẪN ĐỌC MAIL (OUTLOOK/HOTMAIL) và Code 2FA:</b>\n"
            f"<i>Để lấy mã xác nhận (OTP) nhanh chóng, bạn có thể dùng Công cụ đọc Mail VIP của hệ thống:</i>\n\n"
            f"{H_DOT} <b>Cách 1:</b> Bấm vào nút <b>Mini App (4 ô vuông)</b> ở góc trái, bên cạnh thanh nhắn tin.\n"
            f"{H_DOT} <b>Cách 2:</b> <a href='https://docmailvip.vercel.app/'>Truy cập trực tiếp qua Web</a>\n"
        )

        delivery_update = {
            "delivered_accounts": delivered_accounts,
            "delivered_account_names": delivered_account_names,
            "delivered_file_content": content,
            "delivery_chat_id": chat_id,
            "delivered_at": datetime.now(VN_TZ),
        }
        await orders_col.update_one({"order_id": order_id}, {"$set": delivery_update})

        user_file_message_id = None
        try:
            sent_doc = await context.bot.send_document(
                chat_id=chat_id, document=InputFile(file_obj),
                caption=caption_text, parse_mode=ParseMode.HTML
            )
            user_file_message_id = sent_doc.message_id
            await orders_col.update_one(
                {"order_id": order_id},
                {"$set": {"delivery_user_message_id": user_file_message_id}}
            )
        except Exception as e:
            logger.error(f"Lỗi gửi file Account: {e}")

        if MAIN_ADMIN_ID:
            try:
                admin_file_obj = io.BytesIO(content.encode('utf-8'))
                admin_file_obj.name = f"Admin_Copy_{order_id}.txt"
                user_label = f"{order.get('user_name', 'Khách')} ({user_id})"
                name_lines = [f"{idx}. {html.escape(name)}" for idx, name in enumerate(delivered_account_names, 1)] or ["N/A"]
                admin_caption = (
                    f"{H_ALARM} <b>ACC ĐÃ GỬI CHO KHÁCH</b>\n"
                    f"{H_TAG} Đơn: <code>{order_id}</code>\n"
                    f"{H_USER} Khách: <code>{html.escape(str(user_label))}</code>\n"
                    f"{H_BOX} Sản phẩm: <b>{html.escape(str(order.get('product_name', 'ACC')))}</b>"
                )
                admin_copy_msg = await context.bot.send_document(
                    chat_id=MAIN_ADMIN_ID,
                    document=InputFile(admin_file_obj),
                    caption=admin_caption,
                    parse_mode=ParseMode.HTML
                )
                await orders_col.update_one(
                    {"order_id": order_id},
                    {"$set": {"delivery_admin_copy_message_id": admin_copy_msg.message_id}}
                )
                chunk = ""
                chunk_index = 1
                for line in name_lines:
                    if len(chunk) + len(line) + 1 > 3500:
                        await context.bot.send_message(
                            chat_id=MAIN_ADMIN_ID,
                            text=f"{H_DOWN} <b>Tên tài khoản đã gửi</b> ({chunk_index}):\n{chunk}",
                            parse_mode=ParseMode.HTML
                        )
                        chunk = ""
                        chunk_index += 1
                    chunk += line + "\n"
                if chunk:
                    await context.bot.send_message(
                        chat_id=MAIN_ADMIN_ID,
                        text=f"{H_DOWN} <b>Tên tài khoản đã gửi</b> ({chunk_index}):\n{chunk}",
                        parse_mode=ParseMode.HTML
                    )
            except Exception as e:
                logger.error(f"Lỗi gửi bản sao file Account cho admin chính: {e}")

    elif o_type == ProductType.TUT:
        await orders_col.update_one({"order_id": order_id}, {"$set": {"status": OrderStatus.COMPLETED}})
        await record_product_sale_once(order)
        product_info = await products_col.find_one({"name": order['product_name'], "type": ProductType.TUT})
        buy_note = product_info.get('buy_note', '') if product_info else ''

        msg = f"{H_TADA} {H_TICK} <b>ĐÃ MỞ KHÓA TRUY CẬP!</b>\nBạn đã mua quyền truy cập Tut: <b>{order['product_name']}</b>.\n\n"
        if buy_note:
            msg += f"{H_NOTE} <b>LƯU Ý:</b>\n<i>{buy_note}</i>\n\n"
        msg += f"{H_ARROW} <b>BƯỚC TIẾP THEO:</b> Nhấn vào link bên dưới và ấn <b>Tham gia (Join Request)</b>. Bot sẽ tự động duyệt bạn vào nhóm ngay lập tức!\n\n{H_LINK} Link tham gia: {order.get('tut_link')}"
        asyncio.create_task(send_user_notification(context, chat_id, msg))

    else:
        await orders_col.update_one({"order_id": order_id}, {"$set": {"status": OrderStatus.APPROVED}})
        user_msg = f"{H_TADA} {H_TICK} <b>ĐÃ LÊN ĐƠN!</b>\nĐơn hàng <code>{order_id}</code> của bạn đã được phê duyệt. Vui lòng chờ Admin xử lý nhé!"
        asyncio.create_task(send_user_notification(context, chat_id, user_msg))

async def build_admin_order_panel(order_id: str) -> Tuple[str, InlineKeyboardMarkup]:
    order = await orders_col.find_one({"order_id": order_id})
    if not order: return None, None

    if order.get('type', ProductType.ORDER) != ProductType.ORDER and not order_id.startswith("DH"):
        return f"Mã đơn: <code>{order_id}</code>\nSản phẩm: {order['product_name']}\nTrạng thái: <b>{order.get('status', 'Chưa rõ')}</b>\n<i>Đây là đơn Mua Hàng Số hoặc Nạp Tiền.</i>", InlineKeyboardMarkup([[InlineKeyboardButton("  Xóa Đơn", callback_data="admin_reject_btn")]])

    order = migrate_order_to_multi_link(order)
    items = order.get('items', [])
    kb = []
    is_single = len(items) == 1
    text = f"Mã đơn: <code>{order_id}</code>\nSản phẩm: {order['product_name']}\n📍 Trạng thái chung: <b>{order.get('status', 'Chưa rõ')}</b>\n\n"

    for i, it in enumerate(items):
        code_label = it.get('spx_code') or "Chưa có"
        carrier_label = it.get('carrier', '')
        if carrier_label != Carrier.NONE and carrier_label != "": code_label = f"{carrier_label}: {code_label}"
        link_title = "Sản phẩm" if is_single else f"Link {i+1}"
        item_url = html.escape(order_item_display_url(it), quote=True)
        item_meta = build_item_product_meta(it, include_cod=False)
        text += f"{H_DIAMOND} <b>{link_title}:</b> <a href='{item_url}'>Mở Web</a>\n"
        if item_meta:
            text += f"{item_meta}\n"
        text += f"   ↳ Mã VĐ: <code>{code_label}</code>\n"
        if it.get('shopee_order_id'):
            text += f"   ↳ Shopee order_id: <code>{html.escape(str(it.get('shopee_order_id')))}</code>\n"
        cod_amount = item_cod_amount(it)
        text += f"   ↳ Tiền COD phải trả: <b>{cod_amount:,}đ</b>\n"
        btn_text = "  Cập nhật COD & Mã" if is_single else f"  Nhập COD & Mã (Link {i+1})"
        kb.append([InlineKeyboardButton(btn_text, callback_data=f"admin_process_link_{i}")])

    text += f"\n{H_DOWN} <b>Chọn Thao Tác:</b>"
    kb.append([InlineKeyboardButton("  Đánh dấu Hoàn thành toàn bộ", callback_data=f"track_{OrderStatus.COMPLETED}")])
    kb.append([InlineKeyboardButton("  Hủy toàn bộ đơn", callback_data="admin_reject_btn")])
    return text, InlineKeyboardMarkup(kb)

async def update_tracking_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != 'private': return ConversationHandler.END
    await update.message.reply_text("🚚 Nhập <b>Mã Đơn Hàng</b> cần thao tác (VD: DH12345):", parse_mode=ParseMode.HTML)
    return States.NHAP_MA_DON

async def nhan_ma_don_tracking(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    order_id = update.message.text.strip().upper()
    order = await orders_col.find_one({"order_id": order_id})
    if not order:
        await update.message.reply_text("❌ Không tìm thấy mã đơn hàng này.")
        return States.NHAP_MA_DON

    context.user_data['tracking_order_id'] = order_id

    o_type = order.get('type', ProductType.ORDER)
    if o_type != ProductType.ORDER and not order_id.startswith("DH"):
        text, kb = await build_admin_order_panel(order_id)
        await update.message.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        return States.NHAP_LO_TRINH

    order = migrate_order_to_multi_link(order)
    items = order.get('items', [])
    is_single = len(items) == 1

    if is_single:
        context.user_data['current_item_index'] = 0
        current_adv = item_cod_amount(items[0])
        context.user_data['temp_current_adv'] = current_adv
        context.user_data['temp_is_single'] = True
        kb = []
        if current_adv > 0: kb.append([InlineKeyboardButton(f"  Bỏ qua (Giữ nguyên {current_adv:,}đ)", callback_data="skip_payment")])
        else: kb.append([InlineKeyboardButton("  Bỏ qua (0đ)", callback_data="skip_payment")])

        await update.message.reply_text(f"{H_NOTE} <b>Đơn: {order_id} (1 Link duy nhất)</b>\n\n{H_FLY_MONEY} Vui lòng nhập <b>TIỀN COD PHẢI TRẢ</b>\n<i>(Bot đã tự tính: <b>{current_adv:,}đ</b>. Admin có thể nhập số mới, ví dụ: 150000, hoặc bấm Bỏ qua để giữ nguyên)</i>:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        return States.NHAP_TIEN_TRUOC
    else:
        text, kb = await build_admin_order_panel(order_id)
        await update.message.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        return States.NHAP_LO_TRINH

async def admin_reject_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    order_id = query.data.split('_')[-1] if query.data.startswith("admin_reject_start_") else context.user_data.get('tracking_order_id')
    context.user_data['tracking_order_id'] = order_id
    await query.message.edit_reply_markup(reply_markup=None)
    kb = [[InlineKeyboardButton("  Bỏ qua (Không lý do)", callback_data="admin_reject_noreason")]]
    msg = await query.message.reply_text(f"{H_NOTE} Nhập <b>lý do hủy</b> cho đơn <code>{order_id}</code>:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    context.user_data['reject_msg_id'] = msg.message_id
    return States.NHAP_LY_DO_HUY

async def admin_process_reject_reason(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    order_id = context.user_data.get('tracking_order_id')
    if update.callback_query and update.callback_query.data == "admin_reject_noreason":
        await update.callback_query.answer()
        reason = "Không có lý do cụ thể"
        msg_ref = update.callback_query.message
        await msg_ref.edit_reply_markup(reply_markup=None)
    else:
        reason = update.message.text.strip()
        msg_ref = update.message
        try: await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=context.user_data.get('reject_msg_id'))
        except: pass

    order = await orders_col.find_one({"order_id": order_id})
    if order:
        user_mention = f"<a href='tg://user?id={order['user_id']}'>{order['user_name']}</a>"
        asyncio.create_task(send_user_notification(context, order.get('chat_id', order['user_id']), f"{H_WARN} Khách hàng {user_mention}, Đơn <code>{order_id}</code> đã bị hủy.\nLý do từ Admin: {html.escape(reason)}"))
        await orders_col.delete_one({"order_id": order_id})
        await msg_ref.reply_text(f"{H_TICK} Đã hủy vĩnh viễn đơn <code>{order_id}</code>.\nLý do: <i>{html.escape(reason)}</i>", parse_mode=ParseMode.HTML)

    await cleanup_messages(context, update.effective_chat.id)
    context.user_data.pop('tracking_order_id', None)
    context.user_data.pop('reject_msg_id', None)
    return ConversationHandler.END

async def admin_approve_order(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    order_id = query.data.split('_')[-1]
    order = await orders_col.find_one({"order_id": order_id})
    if order and order.get('status') in [OrderStatus.WAIT_ADMIN, OrderStatus.WAIT_BILL]:
        asyncio.create_task(process_successful_payment(context, order, amount_in=order.get('price', 0)))
        await query.edit_message_caption(caption=f"Đơn: <b>{order_id}</b>\nTrạng thái: {H_TICK} <b>ĐÃ DUYỆT</b>", parse_mode=ParseMode.HTML)
    else:
        await query.edit_message_caption(caption=f"Đơn: <b>{order_id}</b>\nTrạng thái: {H_TICK} <b>ĐÃ XỬ LÝ TỪ TRƯỚC</b>", parse_mode=ParseMode.HTML)

async def admin_ask_advance_payment(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    item_index = int(query.data.split('_')[-1])
    context.user_data['current_item_index'] = item_index
    order_id = context.user_data.get('tracking_order_id')

    order = await orders_col.find_one({"order_id": order_id})
    current_adv = 0
    is_single = True

    if order and 'items' in order:
        items = order['items']
        is_single = len(items) == 1
        if item_index < len(items): current_adv = item_cod_amount(items[item_index])

    context.user_data['temp_current_adv'] = current_adv
    context.user_data['temp_is_single'] = is_single
    await query.message.edit_reply_markup(reply_markup=None)

    kb = []
    if current_adv > 0: kb.append([InlineKeyboardButton(f"  Bỏ qua (Giữ nguyên {current_adv:,}đ)", callback_data="skip_payment")])
    elif current_adv == 0: kb.append([InlineKeyboardButton("  Bỏ qua (0đ)", callback_data="skip_payment")])

    link_text = "" if is_single else f" cho <b>Link {item_index + 1}</b>"
    await query.message.reply_text(f"{H_FLY_MONEY} Vui lòng nhập <b>TIỀN COD PHẢI TRẢ</b>{link_text}\n<i>(Bot đã tự tính: <b>{current_adv:,}đ</b>. Admin có thể nhập số mới, ví dụ: 150000, hoặc bấm Bỏ qua để giữ nguyên)</i>:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    return States.NHAP_TIEN_TRUOC

async def admin_process_advance_payment(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.callback_query and update.callback_query.data == "skip_payment":
        await update.callback_query.answer()
        advance_payment = context.user_data.get('temp_current_adv', 0)
        msg_reply = update.callback_query.message
        await msg_reply.edit_reply_markup(reply_markup=None)
    else:
        try:
            advance_payment = int(update.message.text.replace(".", "").replace(",", "").strip())
            if advance_payment < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(f"{H_WARN} Giá trị không hợp lệ. Vui lòng chỉ nhập BẰNG SỐ (VD: 150000):", parse_mode=ParseMode.HTML)
            return States.NHAP_TIEN_TRUOC
        msg_reply = update.message

    context.user_data['temp_advance_payment'] = advance_payment
    item_index = context.user_data.get('current_item_index', 0)
    is_single = context.user_data.get('temp_is_single', True)

    kb = [[InlineKeyboardButton("  Chưa có mã (Bỏ qua)", callback_data="skip_tracking")]]
    link_text = "" if is_single else f" cho Link {item_index+1}"
    await msg_reply.reply_text(
        f"{H_TICK} Đã ghi nhận tiền COD phải trả: <b>{advance_payment:,}đ</b>{link_text}.\n\n"
        f"{H_TAG} Tiếp theo, hãy nhập <b>Mã Vận Đơn (SPX/GHN)</b> hoặc <b>Shopee order_id</b>.\n"
        f"<i>(Shopee order_id là dãy số dùng cho API get_tracking_info. Hoặc bấm nút dưới nếu đơn chưa có mã)</i>:",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.HTML,
    )
    return States.NHAP_MA_SPX

async def admin_process_spx(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    order_id = context.user_data.get('tracking_order_id')
    item_index = context.user_data.get('current_item_index', 0)
    advance_payment = context.user_data.get('temp_advance_payment', 0)
    is_single = context.user_data.get('temp_is_single', True)

    spx_code = None
    shopee_order_id = None
    carrier = Carrier.NONE
    skip_code = False

    if update.callback_query and update.callback_query.data == "skip_tracking":
        await update.callback_query.answer()
        await update.callback_query.message.edit_reply_markup(reply_markup=None)
        skip_code = True
        msg_reply = update.callback_query.message
    else:
        raw_text = update.message.text.strip()
        msg_reply = update.message
        if raw_text.lower() not in ['bỏ qua', 'chưa có', 'không có']:
            spx_code = extract_tracking_code(raw_text)
            shopee_order_id = extract_shopee_order_id(raw_text)
            if spx_code:
                carrier = detect_carrier(spx_code)
            elif not shopee_order_id:
                await update.message.reply_text(
                    f"{H_WARN} Mã không hợp lệ. Hãy nhập mã SPX/GHN hoặc Shopee order_id dạng số:",
                    parse_mode=ParseMode.HTML,
                )
                return States.NHAP_MA_SPX
        else: skip_code = True

    order = await orders_col.find_one({"order_id": order_id})
    if order:
        order = migrate_order_to_multi_link(order)
        items = order['items']

        if not skip_code:
            if spx_code:
                items[item_index]['spx_code'] = spx_code
                items[item_index]['carrier'] = carrier
            if shopee_order_id:
                items[item_index]['shopee_order_id'] = shopee_order_id
                if not items[item_index].get('carrier') or items[item_index].get('carrier') == Carrier.NONE:
                    items[item_index]['carrier'] = Carrier.SHOPEE
        items[item_index]['advance_payment'] = advance_payment
        items[item_index]['cod_amount'] = advance_payment
        items[item_index]['tien_cod_phai_tra'] = advance_payment
        items[item_index]['cod_admin_adjusted'] = True
        items[item_index]['cod_admin_adjusted_at'] = datetime.now(VN_TZ)

        new_root_status = order['status']
        if new_root_status in [OrderStatus.WAIT_ADMIN, OrderStatus.WAIT_BILL]: new_root_status = OrderStatus.APPROVED

        total_cod_amount = sum(item_cod_amount(item) for item in items)
        await orders_col.update_one(
            {"order_id": order_id},
            {"$set": {
                "items": items,
                "status": new_root_status,
                "total_cod_amount": total_cod_amount,
                "cod_amount": total_cod_amount,
                "tong_tien_cod_phai_tra": total_cod_amount,
            }},
        )

        link_text = "" if is_single else f" CHO LINK {item_index+1}"
        await msg_reply.reply_text(f"{H_TICK} <b>Đã lưu thông tin{link_text} thành công!</b>\n", parse_mode=ParseMode.HTML)

        user_mention = f"<a href='tg://user?id={order['user_id']}'>{order['user_name']}</a>"
        current_shipping_stage = items[item_index].get('spx_stage') or "Đang cập nhật"
        user_msg = (
            f"{H_BOX} <b>[CẬP NHẬT ĐƠN HÀNG]</b>\n"
            f"{H_USER} Khách hàng: {user_mention}\n"
            f"{H_TRAIN} Trạng thái vận chuyển: <b>{html.escape(str(current_shipping_stage))}</b>\n\n"
        )

        if is_single:
            it = items[0]
            cd_str = f"<code>{it.get('spx_code')}</code>" if it.get('spx_code') else "<i>Chưa có</i>"
            item_url = html.escape(order_item_display_url(it), quote=True)
            user_msg += f"{H_LINK} <b>Sản phẩm:</b> <a href='{item_url}'>Xem chi tiết</a>\n{H_TAG} Mã vận đơn: {cd_str}\n{H_MONEY} <b>TIỀN COD PHẢI TRẢ: {item_cod_amount(it):,} VNĐ</b>\n💳 <i>(Vui lòng chuẩn bị đúng số tiền COD khi nhận hàng)</i>"
        else:
            user_msg += f"<b>CHI TIẾT THANH TOÁN TỪNG LINK:</b>\n"
            total_advance = 0
            for i, it in enumerate(items):
                adv = item_cod_amount(it)
                total_advance += adv
                cd_str = f"Mã VĐ: <code>{it.get('spx_code')}</code>" if it.get('spx_code') else "<i>Chưa có mã vận chuyển</i>"
                user_msg += f"{H_LINK} <b>Link {i+1}:</b> {cd_str}\n   ↳ Tiền COD phải trả: <b>{adv:,} VNĐ</b>\n\n"
            user_msg += f"━━━━━━━━━━━━━━━━━\n{H_MONEY} <b>TỔNG TIỀN COD PHẢI TRẢ: {total_advance:,} VNĐ</b>\n💳 <i>(Vui lòng chuẩn bị đúng số tiền COD khi nhận hàng)</i>"

        asyncio.create_task(send_user_notification(context, order.get('chat_id', order['user_id']), user_msg))
        if spx_code or shopee_order_id:
            asyncio.create_task(process_single_order_tracking(context, await orders_col.find_one({"order_id": order_id}), force_notify=False))

        text, kb = await build_admin_order_panel(order_id)
        await msg_reply.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML, disable_web_page_preview=True)

    context.user_data.pop('temp_advance_payment', None)
    context.user_data.pop('temp_is_single', None)
    context.user_data.pop('temp_current_adv', None)
    return States.NHAP_LO_TRINH

async def nhan_trang_thai_tracking(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    order_id, new_status = context.user_data.get('tracking_order_id'), query.data.replace('track_', '')
    order = await orders_col.find_one({"order_id": order_id})
    if order:
        if order.get('status') == new_status:
            await query.edit_message_text(f"{H_WARN} Đơn <code>{order_id}</code> hiện đã ở trạng thái: <b>{new_status}</b>.", parse_mode=ParseMode.HTML)
        else:
            await orders_col.update_one({"order_id": order_id}, {"$set": {"status": new_status}})
            await query.edit_message_text(f"{H_TICK} Đã cập nhật TOÀN BỘ ĐƠN <code>{order_id}</code> thành: {new_status}", parse_mode=ParseMode.HTML)
            user_mention = f"<a href='tg://user?id={order['user_id']}'>{order['user_name']}</a>"
            asyncio.create_task(send_user_notification(context, order.get('chat_id', order['user_id']), f"🔔 Khách hàng {user_mention}, toàn bộ đơn <code>{order_id}</code>: <b>{new_status}</b>"))
    return ConversationHandler.END


# ==========================================================
# [11] HIỂN THỊ GIAO DIỆN CHUẨN MỰC & PHÂN TRANG
# ==========================================================
TELEGRAM_HTML_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "span", "tg-spoiler", "a", "code", "pre", "blockquote", "tg-emoji"}
TELEGRAM_HTML_ATTRS = {
    "a": {"href"},
    "span": {"class"},
    "tg-emoji": {"emoji-id"},
    "blockquote": {"expandable"},
    "code": {"class"},
}

class TelegramHTMLSanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.open_tags: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag = str(tag or "").lower()
        if tag not in TELEGRAM_HTML_TAGS:
            self.parts.append(html.escape(self.get_starttag_text() or "", quote=False))
            return
        allowed_attrs = TELEGRAM_HTML_ATTRS.get(tag, set())
        safe_attrs = []
        for key, value in attrs:
            key = str(key or "").lower()
            if key not in allowed_attrs or value is None:
                continue
            safe_attrs.append(f'{key}="{html.escape(str(value), quote=True)}"')
        attrs_text = f" {' '.join(safe_attrs)}" if safe_attrs else ""
        self.parts.append(f"<{tag}{attrs_text}>")
        self.open_tags.append(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = str(tag or "").lower()
        if tag not in TELEGRAM_HTML_TAGS or tag not in self.open_tags:
            self.parts.append(html.escape(f"</{tag}>", quote=False))
            return
        while self.open_tags:
            opened = self.open_tags.pop()
            self.parts.append(f"</{opened}>")
            if opened == tag:
                break

    def handle_data(self, data: str) -> None:
        self.parts.append(html.escape(str(data or ""), quote=False))

    def handle_entityref(self, name: str) -> None:
        self.parts.append(html.escape(f"&{name};", quote=False))

    def handle_charref(self, name: str) -> None:
        self.parts.append(html.escape(f"&#{name};", quote=False))

    def close(self) -> None:
        super().close()
        while self.open_tags:
            self.parts.append(f"</{self.open_tags.pop()}>")

def sanitize_telegram_html(text: Any) -> str:
    sanitizer = TelegramHTMLSanitizer()
    try:
        sanitizer.feed(str(text or ""))
        sanitizer.close()
        safe_text = "".join(sanitizer.parts)
        empty_tag_pattern = re.compile(
            r"<(b|strong|i|em|u|ins|s|strike|del|span|tg-spoiler|a|code|pre|blockquote|tg-emoji)(?:\s[^>]*)?>\s*</\1>",
            flags=re.I,
        )
        while empty_tag_pattern.search(safe_text):
            safe_text = empty_tag_pattern.sub("", safe_text)
        return safe_text
    except Exception:
        return html.escape(str(text or ""), quote=False)

def format_tracking_description_html(text: Any) -> str:
    raw = str(text or "").strip()
    raw = re.sub(
        r"&lt;(/?tg-emoji\b.*?)&gt;",
        lambda match: f"<{html.unescape(match.group(1))}>",
        raw,
        flags=re.I,
    )
    return sanitize_telegram_html(raw)

def telegram_html_to_plain_text(text: Any) -> str:
    without_tags = re.sub(r"</?[^>]+>", "", str(text or ""))
    return html.unescape(without_tags)

def is_telegram_entity_error(exc: Exception) -> bool:
    return bool(re.search(
        r"entity[_ ]text[_ ]invalid|can't parse entities|unsupported start tag|entity text is empty",
        str(exc),
        flags=re.I,
    ))

async def send_telegram_html_message(bot: Any, chat_id: int, text: Any, **kwargs: Any) -> Any:
    kwargs.pop("parse_mode", None)
    safe_text = sanitize_telegram_html(text)
    try:
        return await bot.send_message(
            chat_id=chat_id,
            text=safe_text,
            parse_mode=ParseMode.HTML,
            **kwargs,
        )
    except Exception as exc:
        if not is_telegram_entity_error(exc):
            raise
        logger.warning("Nội dung send_message có HTML không hợp lệ, fallback plain text: %s", exc)
        return await bot.send_message(
            chat_id=chat_id,
            text=telegram_html_to_plain_text(safe_text),
            **kwargs,
        )

async def send_telegram_html_photo(bot: Any, chat_id: int, photo: Any, caption: Any, **kwargs: Any) -> Any:
    kwargs.pop("parse_mode", None)
    safe_caption = sanitize_telegram_html(caption)
    try:
        return await bot.send_photo(
            chat_id=chat_id,
            photo=photo,
            caption=safe_caption,
            parse_mode=ParseMode.HTML,
            **kwargs,
        )
    except Exception as exc:
        if not is_telegram_entity_error(exc):
            raise
        logger.warning("Caption send_photo có HTML không hợp lệ, fallback plain text: %s", exc)
        return await bot.send_photo(
            chat_id=chat_id,
            photo=photo,
            caption=telegram_html_to_plain_text(safe_caption),
            **kwargs,
        )

async def edit_order_page_message(query: Any, text: str, kb: Any) -> None:
    safe_text = sanitize_telegram_html(text)
    try:
        await query.edit_message_text(
            safe_text,
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    except Exception as exc:
        if not is_telegram_entity_error(exc):
            raise
        logger.warning("Trang đơn hàng có HTML không hợp lệ, fallback plain text: %s", exc)
        await query.edit_message_text(
            telegram_html_to_plain_text(safe_text),
            reply_markup=kb,
            disable_web_page_preview=True,
        )

async def send_order_page_message(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str, kb: Any) -> None:
    await send_telegram_html_message(
        context.bot,
        chat_id=chat_id,
        text=text,
        reply_markup=kb,
        disable_web_page_preview=True,
    )

def build_order_query_filter(user_id: int, is_completed: bool = False, filter_type: str = 'all') -> dict:
    query_filter = {} if user_id in ADMIN_IDS else {"user_id": user_id}

    if is_completed:
        query_filter["status"] = OrderStatus.COMPLETED
        return query_filter

    if user_id in ADMIN_IDS:
        query_filter["status"] = {"$nin": [OrderStatus.COMPLETED, OrderStatus.WAIT_BILL]}
    else:
        query_filter["status"] = {"$ne": OrderStatus.COMPLETED}

    if filter_type in {"with_code", "without_code"}:
        code_exists = {"$nin": [None, "", "None"]}
        no_code_values = {"$in": [None, "", "None"]}
        type_filter = {"$or": [
            {"type": {"$in": [ProductType.ORDER, ProductType.TRACKING_ONLY]}},
            {"type": {"$exists": False}},
        ]}

        if filter_type == "with_code":
            query_filter["$and"] = [
                type_filter,
                {"$or": [
                    {"items": {"$elemMatch": {"spx_code": code_exists}}},
                    {"items": {"$elemMatch": {"shopee_order_id": code_exists}}},
                    {"spx_code": code_exists},
                    {"shopee_order_id": code_exists},
                ]},
            ]
        else:
            query_filter["$and"] = [
                type_filter,
                {"items": {"$not": {"$elemMatch": {"spx_code": code_exists}}}},
                {"items": {"$not": {"$elemMatch": {"shopee_order_id": code_exists}}}},
                {"$or": [{"spx_code": {"$exists": False}}, {"spx_code": no_code_values}]},
                {"$or": [{"shopee_order_id": {"$exists": False}}, {"shopee_order_id": no_code_values}]},
            ]

    return query_filter

def format_multi_order_ui(order: dict, user_id: int, stt: int) -> Tuple[str, bool]:
    stt_text = f"{H_DIAMOND} <b>STT: {stt}</b> | "
    reason = f" (Lý do: {order.get('cancel_reason')})" if order['status'] == OrderStatus.CANCELLED and order.get('cancel_reason') else ""
    has_active = False

    nguoi_dat_text = ""
    if user_id in ADMIN_IDS:
        order_username = order.get('username')
        user_full_name = order.get('user_name', 'Khách')
        nguoi_dat = f"<a href='https://t.me/{order_username}'>{user_full_name}</a>" if order_username else f"<a href='tg://user?id={order['user_id']}'>{user_full_name}</a>"
        nguoi_dat_text = f"{H_USER} Người đặt: <b>{nguoi_dat}</b>\n"

    o_type = order.get('type', ProductType.ORDER)
    if o_type == ProductType.ACC:
        text_block = f"{stt_text}{H_TAG} <code>{order['order_id']}</code> | {H_MONEY} <b>{order['price']:,}đ</b>\n{H_BOX} [ACC] {order['product_name']} (x{order.get('qty', 1)})\n{nguoi_dat_text}{H_TRAIN} Hệ thống: <b>{order['status']}{reason}</b>\n━━━━━━━━━━━━━━━━━"
        return text_block, False
    elif o_type == ProductType.TUT:
        text_block = f"{stt_text}{H_TAG} <code>{order['order_id']}</code> | {H_MONEY} <b>{order['price']:,}đ</b>\n{H_BOX} [TUT] {order['product_name']}\n{nguoi_dat_text}{H_LINK} Link: {order.get('tut_link')}\n{H_TRAIN} Hệ thống: <b>{order['status']}{reason}</b>\n━━━━━━━━━━━━━━━━━"
        return text_block, False
    elif o_type == ProductType.TOPUP:
        text_block = f"{stt_text}{H_TAG} <code>{order['order_id']}</code> | {H_MONEY} Nạp: <b>{order['price']:,}đ</b>\n{H_BOX} {order['product_name']}\n{nguoi_dat_text}{H_TRAIN} Trạng thái: <b>{order['status']}</b>\n━━━━━━━━━━━━━━━━━"
        return text_block, False

    order = migrate_order_to_multi_link(order)
    items = order.get('items', [])
    note_text = f"{H_NOTE} Ghi chú: <b>{html.escape(str(order.get('note', 'Không')))}</b>\n" if order.get('note') else ""
    order_reference = f"{H_TAG} <code>{order['order_id']}</code>"

    if len(items) == 1:
        it = items[0]
        spx = str(it.get('spx_code', '')) if it.get('spx_code') else ""
        shopee_order_id = str(it.get('shopee_order_id', '')) if it.get('shopee_order_id') else ""
        carrier = it.get('carrier', '') if (spx or shopee_order_id) else ""
        adv = item_cod_amount(it)
        adv_info = f"{H_FLY_MONEY} Tiền COD phải trả: <b>{adv:,}đ</b>\n" if o_type != ProductType.TRACKING_ONLY else ""

        spx_info = ""
        tracking_desc = ""

        if spx:
            spx_url = f"https://donhang.ghn.vn/?order_code={spx}" if carrier == Carrier.GHN else f"https://tramavandon.com/spx/?tracking_number={spx}"
            spx_info = f"{H_TAG} Mã {carrier}: <code>{spx}</code> (<a href='{spx_url}'>Tra cứu</a>)\n"
        elif shopee_order_id:
            spx_info = f"{H_TAG} Nguồn lộ trình: <b>Shopee</b> (<a href='https://shopee.vn/user/purchase/'>Mở Shopee</a>)\n"

        if spx or shopee_order_id:
            has_active = True
            p_bar = draw_progress_bar(it.get('spx_stage', 'Chờ lấy hàng'))
            db_history = it.get('tracking_history', [])
            if db_history:
                source_label = carrier if carrier and carrier != Carrier.NONE else Carrier.SHOPEE
                desc_html = format_tracking_description_html(db_history[0].get('description', ''))
                tracking_desc = f"{H_CHART} Tiến độ:\n{p_bar}\n{H_TIME} Cập nhật lúc: <code>{html.escape(str(db_history[0].get('time', '')))}</code>\n{H_PIN} Trạng thái {html.escape(str(source_label))}:\n↳ {desc_html}\n"
            else:
                tracking_desc = f"{H_CHART} Tiến độ:\n{p_bar}\n{H_PIN} Trạng thái: <i>Hệ thống ĐVVC chưa có dữ liệu...</i>\n"

        last_scan_str = ""
        if order.get('last_auto_scan'):
            scan_time_utc = order['last_auto_scan']
            scan_time_vn = scan_time_utc.replace(tzinfo=timezone.utc).astimezone(VN_TZ) if scan_time_utc.tzinfo is None else scan_time_utc.astimezone(VN_TZ)
            last_scan_str = f"<i>{H_TIME} Hệ thống quét lần cuối: {scan_time_vn.strftime('%H:%M:%S %d/%m/%Y')}</i>\n"

        if o_type != ProductType.TRACKING_ONLY:
            item_url = html.escape(order_item_display_url(it), quote=True)
            item_meta = build_item_product_meta(it, include_cod=False)
            product_str = f"{H_LINK} Yêu cầu: <a href='{item_url}'>Xem Web</a>\n"
            if item_meta:
                product_str += f"{item_meta}\n"
        else:
            product_str = ""
        receiver_str = f"{H_USER} Nhận: <code>{order.get('receiver_name', 'Không rõ')}</code> - {H_CALL} SĐT: <code>{order.get('phone')}</code>\n{H_PIN} ĐC: <code>{order.get('address')}</code>\n" if o_type != ProductType.TRACKING_ONLY else ""
        price_str = f"| {H_MONEY} DV: <b>{order['price']:,}đ</b>\n" if o_type != ProductType.TRACKING_ONLY else "\n"

        text_block = f"{stt_text}{order_reference} {price_str}{H_BOX} {order['product_name']}\n{product_str}{nguoi_dat_text}{receiver_str}{note_text}{adv_info}{H_TRAIN} Hệ thống: <b>{order['status']}{reason}</b>\n{last_scan_str}{spx_info}{tracking_desc}━━━━━━━━━━━━━━━━━"
        return text_block, has_active
    else:
        items_ui = ""
        total_adv = 0
        for i, it in enumerate(items):
            spx = str(it.get('spx_code', '')) if it.get('spx_code') else ""
            shopee_order_id = str(it.get('shopee_order_id', '')) if it.get('shopee_order_id') else ""
            carrier = it.get('carrier', '') if (spx or shopee_order_id) else ""
            adv = item_cod_amount(it)
            total_adv += adv

            if not spx and not shopee_order_id:
                spx_label = "<i>Chưa có</i>"
                p_bar = draw_progress_bar("Chờ lấy hàng")
                time_txt, desc = "", "<i>Đang chờ Admin gán mã</i>"
                carrier_name = "Vận đơn"
            else:
                has_active = True
                if spx:
                    spx_url = f"https://donhang.ghn.vn/?order_code={spx}" if carrier == Carrier.GHN else f"https://tramavandon.com/spx/?tracking_number={spx}"
                    spx_label = f"<code>{spx}</code> (<a href='{spx_url}'>Tra cứu</a>)"
                    carrier_name = carrier
                else:
                    spx_label = "<a href='https://shopee.vn/user/purchase/'>Mở Shopee</a>"
                    carrier_name = Carrier.SHOPEE
                p_bar = draw_progress_bar(it.get('spx_stage', 'Chờ lấy hàng'))
                db_history = it.get('tracking_history', [])
                if db_history: time_txt, desc = db_history[0].get('time', ''), db_history[0].get('description', '')
                else: time_txt, desc = "", "<i>Hệ thống ĐVVC chưa có dữ liệu...</i>"

            item_url = html.escape(order_item_display_url(it), quote=True)
            item_meta = build_item_product_meta(it, include_cod=False)
            items_ui += f"🔸 <b>Link {i+1}:</b> <a href='{item_url}'>Xem Web</a>\n"
            if item_meta:
                items_ui += f"{item_meta}\n"
            items_ui += f"{H_TAG} Mã {carrier_name}: {spx_label}\n{H_FLY_MONEY} Tiền COD phải trả: <b>{adv:,}đ</b>\n{H_CHART} Tiến độ:\n{p_bar}\n"
            desc_html = format_tracking_description_html(desc)
            if time_txt: items_ui += f"{H_TIME} <code>{html.escape(str(time_txt))}</code>\n{H_PIN} {desc_html}\n"
            else: items_ui += f"{H_PIN} {desc_html}\n"
            items_ui += "------------------------\n"

        clean_items_ui = items_ui.strip('- \n')
        total_adv_ui = f"{H_MONEY} Tổng tiền COD phải trả: <b>{total_adv:,}đ</b>\n"

        last_scan_str = ""
        if order.get('last_auto_scan'):
            scan_time_utc = order['last_auto_scan']
            scan_time_vn = scan_time_utc.replace(tzinfo=timezone.utc).astimezone(VN_TZ) if scan_time_utc.tzinfo is None else scan_time_utc.astimezone(VN_TZ)
            last_scan_str = f"<i>{H_TIME} Hệ thống quét lần cuối: {scan_time_vn.strftime('%H:%M:%S %d/%m/%Y')}</i>\n"

        text_block = f"{stt_text}{order_reference} | {H_MONEY} DV: <b>{order['price']:,}đ</b>\n{H_BOX} {order['product_name']}\n{nguoi_dat_text}{H_USER} Nhận: <code>{order.get('receiver_name', 'Không rõ')}</code> - {H_CALL} SĐT: <code>{order.get('phone')}</code>\n{H_PIN} ĐC: <code>{order.get('address')}</code>\n{note_text}{total_adv_ui}{H_TRAIN} <b>Hệ thống chung: {order['status']}{reason}</b>\n{last_scan_str}━━━━━━━━━━━━━━━━━\n{clean_items_ui}\n━━━━━━━━━━━━━━━━━"
        return text_block, has_active

async def build_order_page(user_id: int, page: int, is_completed: bool = False, filter_type: str = 'all'):
    query_filter = build_order_query_filter(user_id, is_completed=is_completed, filter_type=filter_type)

    total_orders = await orders_col.count_documents(query_filter)
    total_pages = (total_orders + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE

    if is_completed: title_text = f"{H_TICK} <b>CÁC ĐƠN HÀNG ĐÃ HOÀN THÀNH</b>\n\n"
    else:
        if filter_type == 'with_code': title_text = "📋 <b>ĐƠN ĐÃ GẮN MÃ VẬN ĐƠN</b>\n\n"
        elif filter_type == 'without_code': title_text = f"{H_TIME} <b>ĐƠN CHƯA GẮN MÃ VẬN ĐƠN</b>\n\n"
        else: title_text = "📋 <b>QUẢN LÝ ĐƠN HÀNG</b>\n\n" if user_id in ADMIN_IDS else f"{H_BOX} <b>ĐƠN HÀNG CỦA BẠN</b>\n\n"

    if total_pages == 0: return sanitize_telegram_html(title_text + "<i>Chưa có đơn hàng nào.</i>"), None

    orders = await orders_col.find(query_filter).sort("_id", -1).skip(page * ITEMS_PER_PAGE).limit(ITEMS_PER_PAGE).to_list(ITEMS_PER_PAGE)
    lines, kb = [], []
    global_has_active = False

    for idx, o in enumerate(orders):
        stt = page * ITEMS_PER_PAGE + idx + 1
        text_chunk, has_active = format_multi_order_ui(o, user_id, stt)
        lines.append(text_chunk)
        if has_active and o['status'] not in [OrderStatus.COMPLETED, OrderStatus.CANCELLED]: global_has_active = True

    nav_row = []
    uid = user_id
    if page > 0: nav_row.append(InlineKeyboardButton("Trước", callback_data=f"page_{page-1}_{uid}"))
    nav_row.append(InlineKeyboardButton(f"Trang {page+1}/{total_pages}", callback_data=f"noop_{uid}"))
    if page < total_pages - 1: nav_row.append(InlineKeyboardButton("Sau", callback_data=f"page_{page+1}_{uid}"))
    if nav_row: kb.append(nav_row)

    if not is_completed:
        if global_has_active: kb.append([InlineKeyboardButton("Làm mới lộ trình tất cả đơn", callback_data=f"force_update_tracking_{uid}")])
        if user_id in ADMIN_IDS: kb.append([InlineKeyboardButton("  Hủy đơn hàng", callback_data="admin_list_cancel_btn")])
        else: kb.append([InlineKeyboardButton("  Hủy đơn hàng", callback_data=f"user_list_cancel_btn_{uid}")])

    return sanitize_telegram_html(title_text + "\n".join(lines)), InlineKeyboardMarkup(kb) if kb else None

async def xem_don_hang(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    kb = [
        [InlineKeyboardButton("  Đơn đã gắn mã", callback_data=f"filter_with_code_{user_id}")],
        [InlineKeyboardButton("  Đơn chưa gắn mã", callback_data=f"filter_without_code_{user_id}")]
    ]
    await update.message.reply_text(f"{H_DOWN} Vui lòng chọn loại đơn hàng bạn muốn xem:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)

async def handle_order_filter(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    parts = query.data.split('_')
    if parts[-1] != str(update.effective_user.id):
        await query.answer("⚠️ Bạn không có quyền thao tác trên nút này!", show_alert=True)
        return

    await query.answer()
    filter_type = 'with_code' if 'with_code' in query.data else 'without_code'
    context.user_data['viewing_completed'] = False
    context.user_data['current_page'] = 0
    context.user_data['order_filter'] = filter_type

    text, kb = await build_order_page(update.effective_user.id, 0, is_completed=False, filter_type=filter_type)
    await edit_order_page_message(query, text, kb)

async def xem_don_hoan_thanh(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data['viewing_completed'] = True
    context.user_data['current_page'] = 0
    context.user_data['order_filter'] = 'all'
    text, kb = await build_order_page(update.effective_user.id, 0, is_completed=True, filter_type='all')
    await send_order_page_message(context, update.effective_chat.id, text, kb)

async def handle_pagination(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    parts = query.data.split('_')
    if parts[-1] != str(update.effective_user.id):
        await query.answer("⚠️ Bạn không có quyền thao tác trên nút này!", show_alert=True)
        return

    if query.data.startswith("noop"): return await query.answer()

    await query.answer()
    page = int(parts[1])
    context.user_data['current_page'] = page
    is_completed = context.user_data.get('viewing_completed', False)
    filter_type = context.user_data.get('order_filter', 'all')

    text, kb = await build_order_page(update.effective_user.id, page, is_completed, filter_type=filter_type)
    await edit_order_page_message(query, text, kb)

async def force_update_tracking_btn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    parts = query.data.split('_')
    if parts[-1] != str(update.effective_user.id):
        await query.answer("⚠️ Bạn không có quyền thao tác trên nút này!", show_alert=True)
        return

    await query.answer("⌛ Đang quét lại dữ liệu hệ thống SPX và GHN. Vui lòng đợi...", show_alert=False)

    user_id = update.effective_user.id
    query_filter = {"status": {"$nin": [OrderStatus.COMPLETED, OrderStatus.CANCELLED]}}
    if user_id not in ADMIN_IDS: query_filter["user_id"] = user_id

    active_orders = await orders_col.find(query_filter).to_list(None)
    updated = 0
    for order in active_orders:
        changed = await process_single_order_tracking(context, order, force_notify=False)
        if changed: updated += 1

    page = context.user_data.get('current_page', 0)
    is_completed = context.user_data.get('viewing_completed', False)
    filter_type = context.user_data.get('order_filter', 'all')

    text, kb = await build_order_page(user_id, page, is_completed, filter_type=filter_type)
    try: await edit_order_page_message(query, text, kb)
    except Exception: pass

    if updated > 0: await query.answer(f"✅ Đã cập nhật xong! {updated} đơn có tiến trình mới.", show_alert=True)
    else: await query.answer("⚠️ Đã quét xong. Không có đơn nào thay đổi trạng thái.", show_alert=True)

async def admin_force_update_all_spx(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != 'private': return
    msg = await update.message.reply_text(f"{H_WAIT} Đang lấy dữ liệu từ nhà vận chuyển. Vui lòng đợi...", parse_mode=ParseMode.HTML)

    query = {"status": {"$nin": [OrderStatus.COMPLETED, OrderStatus.CANCELLED]}}
    active_orders = await orders_col.find(query).to_list(None)

    if not active_orders: return await msg.edit_text("✅ Hệ thống hiện không có đơn hàng đang giao để cập nhật.")

    updated_count = 0
    for order in active_orders:
        changed = await process_single_order_tracking(context, order, force_notify=False)
        if changed: updated_count += 1
        await asyncio.sleep(1)

    await msg.edit_text(f"{H_TICK} <b>Hoàn tất cập nhật hệ thống!</b>\nĐã quét kiểm tra <b>{len(active_orders)}</b> đơn.\nCó <b>{updated_count}</b> đơn có lộ trình thay đổi mới.", parse_mode=ParseMode.HTML)


# ==========================================================
# [12] THỐNG KÊ, HỦY ĐƠN & THÔNG BÁO & BAN USER
# ==========================================================
async def thong_ke_doanh_thu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != 'private': return

    pipeline = [
        {"$match": {"status": {"$nin": [OrderStatus.CANCELLED, OrderStatus.WAIT_ADMIN, OrderStatus.WAIT_BILL]}}},
        {"$group": {
            "_id": None,
            "total_revenue": {"$sum": "$price"},
            "total_orders": {"$sum": 1},
            "acc_sold": {"$sum": {"$cond": [{"$eq": ["$type", ProductType.ACC]}, "$qty", 0]}},
            "acc_revenue": {"$sum": {"$cond": [{"$eq": ["$type", ProductType.ACC]}, "$price", 0]}}
        }}
    ]
    res = await orders_col.aggregate(pipeline).to_list(1)

    if res:
        rev = res[0].get('total_revenue', 0)
        count = res[0].get('total_orders', 0)
        acc_sold = res[0].get('acc_sold', 0)
        acc_rev = res[0].get('acc_revenue', 0)
    else:
        rev, count, acc_sold, acc_rev = 0, 0, 0, 0

    users_count = await users_col.count_documents({})

    text = (
        f"📊 <b>BÁO CÁO KINH DOANH</b>\n"
        f"━━━━━━━━━━━━━━━\n"
        f"{H_USER} Tổng khách hàng: <b>{users_count}</b> người\n"
        f"{H_TICK} Tổng số đơn xử lý: <b>{count}</b> đơn\n\n"
        f"{H_BOX} <b>THỐNG KÊ TÀI KHOẢN (ACC):</b>\n"
        f"  ↳ Số lượng đã bán: <b>{acc_sold}</b> Acc\n"
        f"  ↳ Doanh thu từ Acc: <b>{acc_rev:,} VNĐ</b>\n\n"
        f"{H_MONEY} <b>TỔNG DOANH THU TOÀN BỘ: {rev:,} VNĐ</b>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)

async def ban_user_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != 'private': return ConversationHandler.END
    await update.message.reply_text(f"{H_BAN} <b>CHẶN NGƯỜI DÙNG & TRỤC XUẤT</b>\n\nNhập <b>Username</b> (ví dụ: <code>@nguyenvana</code>) hoặc <b>ID</b> của người dùng muốn chặn:\n<i>(Gõ /cancel để thoát)</i>", parse_mode=ParseMode.HTML)
    return States.NHAP_USERNAME_BAN

async def ban_user_process(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    target = update.message.text.strip().replace('@', '')
    if target.isdigit(): user = await users_col.find_one({"user_id": int(target)})
    else: user = await users_col.find_one({"username": re.compile(f"^{target}$", re.IGNORECASE)})

    if not user:
        await update.message.reply_text(f"❌ <b>Không tìm thấy</b> người dùng này trong hệ thống. Vui lòng nhập lại chính xác Username hoặc ID:", parse_mode=ParseMode.HTML)
        return States.NHAP_USERNAME_BAN

    target_id = user['user_id']
    if target_id in ADMIN_IDS:
        await update.message.reply_text(f"{H_WARN} Không thể chặn tài khoản Quản trị viên (Admin)!", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    await users_col.update_one({"user_id": target_id}, {"$set": {"is_banned": True}})
    deleted_orders = await orders_col.delete_many({"user_id": target_id})
    groups = await groups_col.find({}).to_list(None)
    kicked_count = 0
    for grp in groups:
        try:
            await context.bot.ban_chat_member(chat_id=grp['chat_id'], user_id=target_id)
            kicked_count += 1
        except Exception: pass

    await update.message.reply_text(f"{H_TICK} <b>ĐÃ BAN & TRỤC XUẤT THÀNH CÔNG!</b>\n{H_USER} Người dùng: <b>{html.escape(user.get('full_name', target))}</b>\n🗑 Đã xóa sạch <b>{deleted_orders.deleted_count}</b> đơn hàng.\n👢 Đã cấm và Kick khỏi <b>{kicked_count}</b> nhóm Telegram.", parse_mode=ParseMode.HTML)
    return ConversationHandler.END

def extract_order_id_reference(text: str) -> str:
    raw = str(text or "").strip().upper()
    match = re.search(r"\b(?:DH|ACC|TUT|NAP|VD|VN)[A-Z0-9]{4,}\b", raw)
    return match.group(0) if match else ""

async def resolve_cancel_order_reference(
    raw_text: str,
    context: ContextTypes.DEFAULT_TYPE,
    actor_user_id: int,
    is_admin: bool,
) -> Tuple[Optional[dict], str, str]:
    raw = str(raw_text or "").strip()
    order_id = extract_order_id_reference(raw)

    if order_id:
        query = {"order_id": order_id}
        if not is_admin:
            query["user_id"] = actor_user_id
        order = await orders_col.find_one(query)
        if not order:
            return None, "code", f"Không tìm thấy đơn <code>{html.escape(order_id)}</code>."
        if not is_admin and order.get("status") == OrderStatus.COMPLETED:
            return None, "code", f"Đơn <code>{html.escape(order_id)}</code> đã hoàn thành nên không thể hủy."
        return order, "code", order_id

    if not raw.isdigit():
        return None, "invalid", "Vui lòng nhập <b>STT</b> hoặc <b>mã đơn</b> hợp lệ, ví dụ <code>4</code> hoặc <code>DH12345</code>."

    stt = int(raw)
    if stt <= 0:
        return None, "stt", "STT phải lớn hơn 0."

    filter_type = context.user_data.get("cancel_filter_type", context.user_data.get("order_filter", "all"))
    is_completed = bool(context.user_data.get("cancel_is_completed", False))
    query_filter = build_order_query_filter(actor_user_id, is_completed=is_completed, filter_type=filter_type)
    orders = await orders_col.find(query_filter).sort("_id", -1).skip(stt - 1).limit(1).to_list(1)
    if not orders:
        return None, "stt", f"Không tìm thấy đơn hàng với STT <b>{stt}</b> trong danh sách hiện tại."
    return orders[0], "stt", str(stt)

async def user_list_cancel_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    parts = query.data.split('_')
    if parts[-1] != str(update.effective_user.id):
        await query.answer("⚠️ Bạn không có quyền thao tác trên nút này!", show_alert=True)
        return ConversationHandler.END

    await query.answer()
    context.user_data["cancel_filter_type"] = context.user_data.get("order_filter", "all")
    context.user_data["cancel_is_completed"] = False
    msg = await query.message.reply_text(
        "Nhập <b>STT</b> hoặc <b>mã đơn hàng</b> muốn hủy (VD: <code>4</code> hoặc <code>DH12345</code>).\n<i>Gõ /cancel để thoát</i>:",
        parse_mode=ParseMode.HTML
    )
    context.user_data['cleanup_msgs'] = [msg.message_id]
    return States.USER_CANCEL_STT

async def user_list_cancel_process(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw_ref = update.message.text.strip()
    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)

    order, ref_type, detail = await resolve_cancel_order_reference(raw_ref, context, update.effective_user.id, is_admin=False)
    if not order:
        msg = await update.message.reply_text(f"{H_WARN} {detail}", parse_mode=ParseMode.HTML)
        context.user_data['cleanup_msgs'].append(msg.message_id)
        return States.USER_CANCEL_STT

    if order['status'] in [OrderStatus.WAIT_ADMIN, OrderStatus.APPROVED] or "đang" in order['status'].lower():
        for admin_id in ADMIN_IDS:
            try: await context.bot.send_message(admin_id, f"{H_WARN} Khách hàng đã chủ động hủy đơn <code>{order['order_id']}</code>.", parse_mode=ParseMode.HTML)
            except Exception: pass

    await orders_col.delete_one({"order_id": order['order_id']})
    ref_label = (
        f"STT {html.escape(detail)} (mã <code>{order['order_id']}</code>)"
        if ref_type == "stt"
        else f"mã <code>{order['order_id']}</code>"
    )
    await update.message.reply_text(f"{H_TICK} Đã hủy đơn hàng {ref_label} thành công!", parse_mode=ParseMode.HTML)
    await cleanup_messages(context, update.effective_chat.id)
    return ConversationHandler.END

async def admin_list_cancel_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS: return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    context.user_data["cancel_filter_type"] = context.user_data.get("order_filter", "all")
    context.user_data["cancel_is_completed"] = False
    msg = await query.message.reply_text(
        "Nhập <b>STT</b> hoặc <b>mã đơn hàng</b> muốn hủy (VD: <code>4</code> hoặc <code>DH12345</code>).\n<i>Gõ /cancel để thoát</i>:",
        parse_mode=ParseMode.HTML
    )
    context.user_data['cleanup_msgs'] = [msg.message_id]
    return States.ADMIN_CANCEL_ID

async def admin_list_cancel_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw_ref = update.message.text.strip()
    context.user_data.setdefault('cleanup_msgs', []).append(update.message.message_id)
    order, ref_type, detail = await resolve_cancel_order_reference(raw_ref, context, update.effective_user.id, is_admin=True)
    if not order:
        msg = await update.message.reply_text(f"{H_WARN} {detail}\nVui lòng nhập lại:", parse_mode=ParseMode.HTML)
        context.user_data['cleanup_msgs'].append(msg.message_id)
        return States.ADMIN_CANCEL_ID

    order_id = order["order_id"]
    context.user_data['tracking_order_id'] = order_id
    kb = [[InlineKeyboardButton("  Bỏ qua (Không lý do)", callback_data="admin_list_reject_noreason")]]
    msg = await update.message.reply_text(f"{H_NOTE} Nhập <b>lý do hủy</b> cho đơn <code>{order_id}</code>:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    context.user_data['reject_msg_id'] = msg.message_id
    return States.ADMIN_CANCEL_REASON

async def admin_list_cancel_reason(update: Update, context: ContextTypes.DEFAULT_TYPE):
    order_id = context.user_data.get('tracking_order_id')
    if update.callback_query and update.callback_query.data == "admin_list_reject_noreason":
        await update.callback_query.answer()
        reason = "Không có lý do cụ thể"
        msg_ref = update.callback_query.message
        await msg_ref.edit_reply_markup(reply_markup=None)
    else:
        reason = update.message.text.strip()
        msg_ref = update.message
        context.user_data.setdefault('cleanup_msgs', []).append(msg_ref.message_id)
        try: await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=context.user_data.get('reject_msg_id'))
        except: pass

    order = await orders_col.find_one({"order_id": order_id})
    if order:
        await send_user_notification(context, order['user_id'], f"{H_WARN} Đơn <code>{order_id}</code> đã bị hủy.\nLý do từ Admin: {html.escape(reason)}")
        await orders_col.delete_one({"order_id": order_id})
        await msg_ref.reply_text(f"{H_TICK} Đã hủy vĩnh viễn đơn <code>{order_id}</code>.\nLý do: <i>{html.escape(reason)}</i>", parse_mode=ParseMode.HTML)

    await cleanup_messages(context, update.effective_chat.id)
    context.user_data.pop('tracking_order_id', None)
    context.user_data.pop('reject_msg_id', None)
    return ConversationHandler.END

async def broadcast_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != 'private': return ConversationHandler.END
    await update.message.reply_text("📢 Nhập nội dung gửi cho khách (Gõ /cancel để hủy):", parse_mode=ParseMode.HTML)
    return States.BROADCAST_MSG

async def broadcast_send(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    message = update.message.text
    users = await users_col.find({}).to_list(None)
    success, fail = 0, 0
    await update.message.reply_text(f"{H_WAIT} Đang gửi tin nhắn tới {len(users)} người...", parse_mode=ParseMode.HTML)
    for u in users:
        if await send_user_notification(context, u['user_id'], f"{H_CHAT_NEW} <b>THÔNG BÁO TỪ SHOP:</b>\n\n{html.escape(message)}"): success += 1
        else: fail += 1
    await update.message.reply_text(f"{H_TICK} Hoàn tất! Thành công: {success} | Thất bại: {fail}")
    return ConversationHandler.END


# ==========================================================
# [13] ADMIN QUẢN LÝ SẢN PHẨM & NHẬP KHO AC
# ==========================================================
async def ql_san_pham_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != 'private': return
    products = await products_col.find({}).to_list(100)
    kb = [
        [InlineKeyboardButton("  THÊM SẢN PHẨM MỚI", callback_data="admin_add_product")],
        [InlineKeyboardButton("  📥 NHẬP KHO ACC", callback_data="admin_import_acc")],
        [InlineKeyboardButton("  ✏️ SỬA SP (Giá & Lưu ý)", callback_data="admin_edit_product")],
        [InlineKeyboardButton("  💸 SỬA GIÁ GIẢM MÃ ĐẶT ĐƠN", callback_data="admin_edit_discount")],
    ]
    for p in products:
        p_type = p.get('type', 'order')
        discount_text = f" | {format_discount_rule(p.get('discount_rule'))}" if p_type == ProductType.ORDER else ""
        label = f"Xóa: [{p_type.upper()}] {p['name']} ({p['price']:,}đ){discount_text}"
        kb.append([InlineKeyboardButton(f"  {label}", callback_data=f"admin_del_{p['_id']}")])
    await update.message.reply_text(f"{H_GEAR} <b>QUẢN LÝ SẢN PHẨM & DỊCH VỤ</b>", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)

async def xoa_san_pham(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    p_id = str(query.data.split('_')[-1])
    await products_col.delete_one({"_id": ObjectId(p_id)})
    await accounts_col.delete_many({"product_id": p_id})
    await query.edit_message_text(f"{H_TICK} Đã xóa dịch vụ thành công!", parse_mode=ParseMode.HTML)

async def them_sp_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    kb = [
        [InlineKeyboardButton("Đơn Đặt Hàng", callback_data="addtype_order")],
        [InlineKeyboardButton("Tài Khoản (Acc)", callback_data="addtype_acc")],
        [InlineKeyboardButton("Hướng Dẫn (Tut)", callback_data="addtype_tut")]
    ]
    await query.edit_message_text(f"{H_DOWN} Vui lòng <b>CHỌN LOẠI SẢN PHẨM</b> muốn thêm:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    return States.ADMIN_CHON_LOAI_SP

async def them_sp_chon_loai(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    context.user_data['new_p_type'] = query.data.split('_')[1]
    await query.edit_message_text("Nhập <b>TÊN SẢN PHẨM</b>:", parse_mode=ParseMode.HTML)
    return States.NHAP_TEN_SP

async def them_sp_ten(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data['new_p_name'] = html.escape(update.message.text)
    await update.message.reply_text("Nhập <b>GIÁ TIỀN</b> (Chỉ số, ví dụ 17000):", parse_mode=ParseMode.HTML)
    return States.NHAP_GIA_SP

async def them_sp_gia(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        price = int(update.message.text.replace(".", "").replace(",", ""))
        context.user_data['new_p_price'] = price
    except ValueError:
        await update.message.reply_text("❌ Giá không hợp lệ. Vui lòng nhập bằng số:")
        return States.NHAP_GIA_SP

    if context.user_data['new_p_type'] == ProductType.ORDER:
        await update.message.reply_text(
            f"{H_FLY_MONEY} Nhập <b>MÃ GIẢM</b> cho gói đặt đơn này:\n"
            f"• <code>100</code> = giảm thẳng 100.000đ\n"
            f"• <code>35%</code> = giảm 35%\n"
            f"• <code>35% 300</code> = giảm 35%, tối đa 300.000đ\n"
            f"• <code>0</code> = không giảm",
            parse_mode=ParseMode.HTML,
        )
        return States.NHAP_GIAM_GIA_SP
    if context.user_data['new_p_type'] == ProductType.TUT:
        await update.message.reply_text(f"{H_LINK} Vui lòng nhập <b>LINK KÊNH (Channel Link)</b> cho Tut này:\n<i>(Người dùng click vào link này sẽ được bot tự duyệt)</i>", parse_mode=ParseMode.HTML)
        return States.ADMIN_NHAP_TUT_LINK
    else:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("Bỏ qua", callback_data="skip_buy_note")]])
        await update.message.reply_text(f"{H_NOTE} Nhập <b>LƯU Ý KHI MUA (Buy Note)</b> cho sản phẩm này:\n<i>(Lưu ý này sẽ gửi kèm file/tin nhắn cho khách sau khi mua xong. Bấm \'Bỏ qua\' nếu không cần)</i>", reply_markup=kb, parse_mode=ParseMode.HTML)
        return States.NHAP_BUY_NOTE

async def them_sp_giam_gia(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    discount_rule, error = parse_discount_rule(update.message.text)
    if not discount_rule:
        await update.message.reply_text(f"{H_WARN} {html.escape(error)}. Vui lòng nhập lại:", parse_mode=ParseMode.HTML)
        return States.NHAP_GIAM_GIA_SP
    context.user_data["new_discount_rule"] = discount_rule
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("Bỏ qua", callback_data="skip_buy_note")]])
    await update.message.reply_text(
        f"{H_TICK} Đã ghi nhận: <b>{html.escape(format_discount_rule(discount_rule))}</b>\n\n"
        f"{H_NOTE} Nhập <b>LƯU Ý KHI MUA (Buy Note)</b> cho sản phẩm này:",
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )
    return States.NHAP_BUY_NOTE

async def them_sp_tut_link(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    tut_link = update.message.text.strip()
    context.user_data['new_tut_link'] = tut_link
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("Bỏ qua", callback_data="skip_buy_note")]])
    await update.message.reply_text(f"{H_NOTE} Nhập <b>LƯU Ý KHI MUA (Buy Note)</b> cho sản phẩm này:\n<i>(Bấm \'Bỏ qua\' nếu không cần)</i>", reply_markup=kb, parse_mode=ParseMode.HTML)
    return States.NHAP_BUY_NOTE

async def them_sp_buy_note(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.callback_query and update.callback_query.data == "skip_buy_note":
        await update.callback_query.answer()
        buy_note = ""
        msg_ref = update.callback_query.message
    else:
        buy_note = update.message.text.strip()
        msg_ref = update.message

    p_type = context.user_data['new_p_type']
    p_data = {
        "name": context.user_data['new_p_name'],
        "price": context.user_data['new_p_price'],
        "type": p_type,
        "buy_note": buy_note
    }
    if p_type == ProductType.ORDER:
        p_data["discount_rule"] = normalize_discount_rule(context.user_data.get("new_discount_rule"))
    if p_type == ProductType.TUT:
        p_data["tut_link"] = context.user_data.get('new_tut_link', '')

    await products_col.insert_one(p_data)
    discount_line = f"\nMã giảm: {html.escape(format_discount_rule(p_data.get('discount_rule')))}" if p_type == ProductType.ORDER else ""
    await msg_ref.reply_text(f"{H_TICK} Đã thêm SP: <b>{p_data['name']}</b> ({p_type})\nGiá: {p_data['price']:,}đ{discount_line}\nLưu ý: {buy_note or 'Không'}", parse_mode=ParseMode.HTML)
    context.user_data.clear()
    return ConversationHandler.END

async def edit_discount_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != "private":
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    products = await products_col.find({"type": ProductType.ORDER}).to_list(100)
    if not products:
        await query.edit_message_text(f"{H_WARN} Chưa có mã đặt đơn nào.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    kb = [[InlineKeyboardButton(
        f"{p['name']} | {format_discount_rule(p.get('discount_rule'))}",
        callback_data=f"editdiscount_{p['_id']}",
    )] for p in products]
    kb.append([InlineKeyboardButton("Hủy", callback_data="cancel_edit_discount")])
    await query.edit_message_text(
        f"{H_DOWN} Chọn <b>MÃ ĐẶT ĐƠN</b> cần sửa giá giảm:",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.HTML,
    )
    return States.EDIT_DISCOUNT_CHON_SP

async def edit_discount_choose_product(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != "private":
        return ConversationHandler.END
    query = update.callback_query
    if query.data == "cancel_edit_discount":
        await query.answer()
        await query.edit_message_text(f"{H_BAN} Đã hủy thao tác.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    await query.answer()
    p_id = query.data.split("_", 1)[1]
    product = await products_col.find_one({"_id": ObjectId(p_id), "type": ProductType.ORDER})
    if not product:
        await query.edit_message_text(f"{H_WARN} Mã đặt đơn không tồn tại.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    context.user_data["edit_discount_p_id"] = p_id
    context.user_data["edit_discount_p_name"] = product.get("name") or "Mã đặt đơn"
    await query.edit_message_text(
        f"{H_BOX} Đang sửa: <b>{html.escape(str(product.get('name') or ''))}</b>\n"
        f"{H_FLY_MONEY} Hiện tại: <b>{html.escape(format_discount_rule(product.get('discount_rule')))}</b>\n\n"
        f"{H_ARROW} Nhập mã giảm mới dạng <code>100</code>, <code>35%</code>, <code>35% 300</code> hoặc <code>0</code>:",
        parse_mode=ParseMode.HTML,
    )
    return States.EDIT_DISCOUNT_NHAP

async def edit_discount_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != "private":
        return ConversationHandler.END
    discount_rule, error = parse_discount_rule(update.message.text)
    if not discount_rule:
        await update.message.reply_text(f"{H_WARN} {html.escape(error)}. Vui lòng nhập lại:", parse_mode=ParseMode.HTML)
        return States.EDIT_DISCOUNT_NHAP
    p_id = context.user_data.get("edit_discount_p_id")
    if not p_id or not ObjectId.is_valid(str(p_id)):
        await update.message.reply_text(f"{H_WARN} Phiên sửa mã giảm đã hết hạn. Vui lòng mở lại Quản lý sản phẩm.", parse_mode=ParseMode.HTML)
        context.user_data.clear()
        return ConversationHandler.END
    result = await products_col.update_one(
        {"_id": ObjectId(p_id), "type": ProductType.ORDER},
        {"$set": {"discount_rule": discount_rule}},
    )
    if result.matched_count:
        await update.message.reply_text(
            f"{H_TICK} Đã cập nhật <b>{html.escape(str(context.user_data.get('edit_discount_p_name') or ''))}</b>:\n"
            f"{H_FLY_MONEY} {html.escape(format_discount_rule(discount_rule))}",
            parse_mode=ParseMode.HTML,
        )
    else:
        await update.message.reply_text(f"{H_WARN} Không tìm thấy mã đặt đơn cần sửa.", parse_mode=ParseMode.HTML)
    context.user_data.clear()
    return ConversationHandler.END

async def edit_sp_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    kb = [
        [InlineKeyboardButton("Tài Khoản (Acc)", callback_data="edittype_acc")],
        [InlineKeyboardButton("Hướng Dẫn (Tut)", callback_data="edittype_tut")],
        [InlineKeyboardButton("Đơn Đặt Hàng", callback_data="edittype_order")],
        [InlineKeyboardButton("Hủy", callback_data="cancel_edit")]
    ]
    await query.edit_message_text(f"{H_DOWN} Chọn <b>LOẠI SẢN PHẨM</b> cần sửa:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    return States.EDIT_CHON_LOAI

async def edit_sp_chon_loai(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query.data == "cancel_edit":
        await query.answer()
        await query.edit_message_text(f"{H_BAN} Đã hủy thao tác.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    await query.answer()
    p_type = query.data.split('_')[1]
    products = await products_col.find({"type": p_type}).to_list(100)
    if not products:
        await query.edit_message_text(f"{H_WARN} Không có sản phẩm nào trong mục này.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    kb = [[InlineKeyboardButton(f"  {p['name']} ({p.get('price',0):,}đ)", callback_data=f"editsp_{p['_id']}")] for p in products]
    kb.append([InlineKeyboardButton("Hủy", callback_data="cancel_edit")])
    await query.edit_message_text(f"{H_DOWN} Chọn <b>SẢN PHẨM</b> cần sửa:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    return States.EDIT_CHON_SP

async def edit_sp_chon_sp(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query.data == "cancel_edit":
        await query.answer()
        await query.edit_message_text(f"{H_BAN} Đã hủy thao tác.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    await query.answer()
    p_id = query.data.split('_')[1]
    product = await products_col.find_one({"_id": ObjectId(p_id)})
    if not product:
        await query.edit_message_text("Sản phẩm không tồn tại!")
        return ConversationHandler.END

    context.user_data['edit_p_id'] = p_id
    context.user_data['edit_p_name'] = product['name']

    old_note = product.get('buy_note', 'Không có')
    if not old_note: old_note = 'Không có'
    kb = [
        [InlineKeyboardButton("Giữ nguyên lưu ý", callback_data="skip_edit_note")],
        [InlineKeyboardButton("Hủy", callback_data="cancel_edit")]
    ]
    await query.edit_message_text(f"Đang sửa: <b>{product['name']}</b>\nLưu ý cũ: <i>{old_note}</i>\n\n{H_NOTE} Nhập <b>LƯU Ý MỚI</b> (hoặc bấm Giữ nguyên):", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    return States.EDIT_NHAP_NOTE

async def edit_sp_nhap_note(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.callback_query:
        if update.callback_query.data == "cancel_edit":
            await update.callback_query.answer()
            await update.callback_query.edit_message_text(f"{H_BAN} Đã hủy thao tác.", parse_mode=ParseMode.HTML)
            return ConversationHandler.END
        elif update.callback_query.data == "skip_edit_note":
            await update.callback_query.answer()
            context.user_data['new_edit_note'] = None
            msg_ref = update.callback_query.message
    else:
        context.user_data['new_edit_note'] = update.message.text
        msg_ref = update.message

    kb = [
        [InlineKeyboardButton("Giữ nguyên giá", callback_data="skip_edit_price")],
        [InlineKeyboardButton("Hủy", callback_data="cancel_edit")]
    ]

    product = await products_col.find_one({"_id": ObjectId(context.user_data['edit_p_id'])})
    old_price = product.get('price', 0)

    await msg_ref.reply_text(f"Giá hiện tại: <b>{old_price:,}đ</b>\n\n{H_MONEY} Nhập <b>GIÁ MỚI</b> (chỉ số, vd: 20000) hoặc bấm Giữ nguyên:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    return States.EDIT_NHAP_GIA

async def edit_sp_nhap_gia(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    update_fields = {}
    if update.callback_query:
        if update.callback_query.data == "cancel_edit":
            await update.callback_query.answer()
            await update.callback_query.edit_message_text(f"{H_BAN} Đã hủy thao tác.", parse_mode=ParseMode.HTML)
            return ConversationHandler.END
        elif update.callback_query.data == "skip_edit_price":
            await update.callback_query.answer()
            msg_ref = update.callback_query.message
    else:
        try:
            price = int(update.message.text.replace(".", "").replace(",", ""))
            update_fields['price'] = price
        except ValueError:
            await update.message.reply_text("❌ Giá không hợp lệ. Vui lòng nhập bằng số:")
            return States.EDIT_NHAP_GIA
        msg_ref = update.message

    if context.user_data.get('new_edit_note') is not None:
        update_fields['buy_note'] = context.user_data['new_edit_note']

    if update_fields:
        await products_col.update_one({"_id": ObjectId(context.user_data['edit_p_id'])}, {"$set": update_fields})
        await msg_ref.reply_text(f"{H_TICK} <b>Đã cập nhật thành công</b> sản phẩm: {context.user_data['edit_p_name']}!", parse_mode=ParseMode.HTML)
    else:
        await msg_ref.reply_text(f"{H_TICK} Không có thay đổi nào cho sản phẩm {context.user_data['edit_p_name']}.", parse_mode=ParseMode.HTML)

    context.user_data.clear()
    return ConversationHandler.END

async def nhap_acc_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    acc_products = await products_col.find({"type": ProductType.ACC}).to_list(100)
    if not acc_products:
        await query.edit_message_text(f"{H_WARN} Chưa có sản phẩm loại Tài Khoản (Acc). Hãy thêm sản phẩm trước!", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    kb = [[InlineKeyboardButton(f"  {p['name']}", callback_data=f"selacc_{p['_id']}")] for p in acc_products]
    await query.edit_message_text(f"{H_DOWN} Chọn Sản phẩm Acc bạn muốn nhập kho:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
    return States.ADMIN_CHON_SP_NHAP_ACC

async def nhap_acc_chon_sp(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    context.user_data['import_acc_pid'] = query.data.split('_')[1]

    text = (
        "📝 <b>BƯỚC TIẾP THEO: NHẬP DỮ LIỆU</b>\n\n"
        "Vui lòng cung cấp danh sách Account. Bạn có thể chọn 1 trong 2 cách:\n"
        "1️⃣ <b>Copy & Paste văn bản (Text)</b> trực tiếp vào đây.\n"
        "2️⃣ <b>Gửi File văn bản (.txt)</b> chứa danh sách.\n\n"
        f"<i>({H_BULB} Bot sẽ tự động quét, xoá mốc thời gian và bóc tách riêng biệt phần Tài Khoản & phần Email cho bạn)</i>"
    )

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("  Hủy nhập kho", callback_data="cancel_import_acc")]
    ])

    await query.edit_message_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    return States.ADMIN_NHAP_LIST_ACC

async def nhap_acc_process(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    pid = context.user_data.get('import_acc_pid')
    if not pid: return ConversationHandler.END

    # Gửi thông báo khởi tạo thanh tiến độ 0%
    status_msg = await update.message.reply_text(
        f"{H_WAIT} <b>Hệ thống đang tải và phân tích file dữ liệu...</b>\n\n"
        f"Tiến Độ: ░░░░░░░░░░ 0%\n"
        f"<i>Vui lòng chờ giây lát và không thao tác gì thêm!</i>",
        parse_mode=ParseMode.HTML
    )

    try:
        raw_text = await read_text_or_txt_document(update, context)
    except ValueError as e:
        await status_msg.edit_text(f"{H_WARN} {html.escape(str(e))}", parse_mode=ParseMode.HTML)
        return States.ADMIN_NHAP_LIST_ACC

    lines = [line.strip() for line in raw_text.split('\n') if line.strip()]

    acc_docs = []
    total_valid = 0
    total_lines = len(lines)
    last_reported_percent = 0 # Biến theo dõi để cập nhật thanh tiến độ

    for i, line in enumerate(lines):
        # NHỊP THỞ: Cứ quét 500 dòng thì cho bot nghỉ 0.1s để không bị đơ
        if i > 0 and i % 500 == 0:
            await asyncio.sleep(0.1)

        # CẬP NHẬT THANH TIẾN ĐỘ (Update mỗi khi tăng được 10% để tránh lỗi Spam API của Telegram)
        if total_lines > 0:
            current_percent = int((i + 1) / total_lines * 100)
            if current_percent >= last_reported_percent + 10 or (i == total_lines - 1 and current_percent > last_reported_percent):
                filled = current_percent // 10
                bar = '█' * filled + '░' * (10 - filled)
                try:
                    await status_msg.edit_text(
                        f"{H_WAIT} <b>Hệ thống đang tải và phân tích dữ liệu...</b>\n\n"
                        f"Tiến Độ: {bar} {current_percent}%\n"
                        f"Đã quét: <b>{i+1}/{total_lines}</b> dòng.\n"
                        f"<i>Vui lòng chờ giây lát...</i>",
                        parse_mode=ParseMode.HTML
                    )
                except Exception:
                    pass # Bỏ qua lỗi nếu Telegram phản hồi chậm
                last_reported_percent = current_percent

        # Bỏ qua các dòng chữ thừa không chứa dấu '|'
        if '|' not in line or len(line) < 10:
            continue

        acc_data, email_data, clean_line = split_account_email_data(line)

        acc_docs.append({
            "product_id": pid,
            "acc_data": acc_data,
            "email_data": email_data,
            "data": clean_line,
            "status": "available",
            "imported_at": datetime.now(VN_TZ)
        })

        # NẠP CUỐN CHIẾU: Đủ 1000 acc thì đẩy lên MongoDB 1 lần
        if len(acc_docs) >= 1000:
            await accounts_col.insert_many(acc_docs)
            total_valid += len(acc_docs)
            acc_docs.clear()

    # Nạp nốt số lượng acc bị lẻ ở cuối file
    if acc_docs:
        await accounts_col.insert_many(acc_docs)
        total_valid += len(acc_docs)

    # KẾT THÚC QUÁ TRÌNH NHẬP
    if total_valid > 0:
        await status_msg.edit_text(
            f"{H_TADA} {H_TICK} Nhập kho thành công <b>{total_valid}</b> tài khoản!\n"
            f"Tiến Độ: ██████████ 100%\n"
            f"<i>Hệ thống đã bóc tách chính xác Account & Email.</i>",
            parse_mode=ParseMode.HTML
        )

        product = await products_col.find_one({"_id": ObjectId(pid)})
        total_stock = await accounts_col.count_documents({"product_id": pid, "status": "available"})
        broadcast_msg = f"{H_NEW} <b>THÔNG BÁO CẬP NHẬT KHO TÀI KHOẢN</b>\n\nAdmin vừa cập nhật thêm <b>{total_valid}</b> tài khoản: <b>{product['name']}</b>.\n🛒 Số lượng Acc hiện còn trong kho: <b>{total_stock}</b>\n\n{H_ARROW} Nhanh tay vào mục <b>Mua Sản Phẩm</b> để chốt ngay nhé!"

        users = await users_col.find({}).to_list(None)
        for u in users:
            asyncio.create_task(send_user_notification(context, u['user_id'], broadcast_msg))
    else:
        await status_msg.edit_text(
            f"{H_WARN} Không nhận diện được tài khoản nào hợp lệ hoặc file trống.",
            parse_mode=ParseMode.HTML
        )

    context.user_data.clear()
    return ConversationHandler.END


def clean_change_mail_line(line: str) -> str:
    clean = re.sub(r'^\s*\d+[\).\-\s]+', '', str(line or '').strip())
    clean = clean.replace("SPC F=", "SPC_F=").replace("spc f=", "SPC_F=")
    clean = clean.replace("SPC ST=", "SPC_ST=").replace("spc st=", "SPC_ST=")
    clean = re.sub(r'\s+', ' ', clean)
    return clean.strip()

def extract_change_mail_entries(raw_text: str) -> List[str]:
    text = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
    entries: List[str] = []

    def push(value: str) -> None:
        cleaned = clean_change_mail_line(value)
        if cleaned and "|" in cleaned and re.search(r"[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}", cleaned):
            entries.append(cleaned)

    blocks = [
        block.strip()
        for block in re.split(r"-{2,}\s*\[\s*ACCOUNT\s+\d+\s*\]\s*-{2,}", text, flags=re.I)
        if block.strip()
    ]
    labeled_block = re.search(r"(?:📌\s*)?(?:TÀI KHOẢN|TAI KHOAN)\s*:|EMAIL\s*&\s*KH", text, flags=re.I)
    if len(blocks) > 1 or labeled_block:
        for block in blocks if len(blocks) > 1 else [text]:
            lines = [clean_change_mail_line(line) for line in block.splitlines()]
            lines = [line for line in lines if line]
            account_line = ""
            email_line = ""
            for line in lines:
                if "|" in line and re.search(r"SPC_F=|SPC_ST=", line, flags=re.I):
                    account_line = line
                if re.search(r"[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}", line):
                    email_line = line
                    if account_line:
                        break
            if account_line and re.search(r"[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}", account_line):
                push(account_line)
            elif account_line and email_line:
                push(f"{account_line}|{email_line}")

    for line in text.splitlines():
        cleaned = clean_change_mail_line(line)
        if "|" not in cleaned or "@" not in cleaned:
            continue
        if not re.search(r"SPC_F=|SPC_ST=", cleaned, flags=re.I):
            continue
        push(cleaned)

    return list(dict.fromkeys(entries))

def change_mail_item_dedupe_key(item: dict) -> str:
    email = str(item.get("newEmail") or "").strip().lower()
    cookie = str(item.get("cookie") or "")
    spc_st_match = re.search(r"SPC_ST=([^;|\s]+)", cookie, flags=re.I)
    if spc_st_match:
        account_key = f"spc_st:{spc_st_match.group(1)}"
    else:
        account_key = "|".join([
            str(item.get("username") or "").strip().lower(),
            normalize_phone_digits(str(item.get("phone") or "")),
            str(item.get("spcF") or "").strip(),
        ])
    return f"{account_key}|{email}"

def parse_change_mail_line(line: str) -> Tuple[Optional[dict], str]:
    raw_line = clean_change_mail_line(line)
    if not raw_line or "|" not in raw_line:
        return None, "Dòng không có dấu | hoặc quá ngắn"

    parts = [p.strip() for p in raw_line.split("|") if p.strip()]
    if len(parts) < 2:
        return None, "Thiếu dữ liệu"

    uuid_re = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
    parsed = {
        "rawLine": raw_line,
        "username": "",
        "password": "",
        "phone": "",
        "spcF": "",
        "cookie": "",
        "newEmail": "",
        "mailPassword": "",
        "mailRefreshToken": "",
        "mailClientId": "",
    }

    email_index = next((i for i, part in enumerate(parts) if re.fullmatch(r"[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}", part)), -1)

    for i, part in enumerate(parts):
        low = part.lower()
        normalized = part.replace("SPC F=", "SPC_F=")
        if "spc_st=" in low:
            parsed["cookie"] = normalized
        elif low.startswith("spc_f="):
            parsed["spcF"] = normalized
        elif not parsed["newEmail"] and re.fullmatch(r"[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}", part):
            parsed["newEmail"] = part
            if i + 1 < len(parts):
                parsed["mailPassword"] = parts[i + 1]
        elif not parsed["mailRefreshToken"] and (part.startswith("M.C") or (len(part) > 80 and "." in part)):
            parsed["mailRefreshToken"] = part
        elif not parsed["mailClientId"] and uuid_re.match(part):
            parsed["mailClientId"] = part
        elif not parsed["phone"] and looks_like_vn_phone(part):
            parsed["phone"] = normalize_phone_digits(part)
        elif not parsed["phone"] and re.fullmatch(r"\d{8,12}", part):
            parsed["phone"] = normalize_phone_digits(part)

    if email_index >= 4 and not parsed["cookie"] and parsed["spcF"]:
        parsed["username"] = parsed["username"] or parts[0]
        parsed["password"] = parsed["password"] or parts[1]
        parsed["phone"] = parsed["phone"] or normalize_phone_digits(parts[2])

    if not parsed["cookie"]:
        cookie_parts = [p for p in parts if "SPC_ST=" in p or "csrftoken=" in p or (";" in p and "SPC_" in p)]
        if cookie_parts:
            parsed["cookie"] = "; ".join(cookie_parts)

    if not parsed["username"] and parts and "@" not in parts[0] and not parts[0].upper().startswith("SPC_"):
        parsed["username"] = parts[0]
    if len(parts) > 1 and not parsed["password"] and not parts[1].upper().startswith("SPC_"):
        parsed["password"] = parts[1]

    if parsed["cookie"] and "SPC_ST=" not in parsed["cookie"]:
        parsed["cookie"] = ""

    if not parsed["newEmail"]:
        return None, "Thiếu mail mới"
    if not parsed["cookie"] and not (parsed["username"] and parsed["password"] and parsed["spcF"]):
        return None, "Thiếu SPC_ST hoặc bộ TK|MK|SPC_F"

    return parsed, ""

async def read_change_mail_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> str:
    return await read_text_or_txt_document(update, context)

def change_mail_progress_bar(done: int, total: int) -> str:
    if total <= 0:
        return "░░░░░░░░░░ 0%"
    percent = int(done / total * 100)
    filled = min(10, max(0, percent // 10))
    return f"{'█' * filled}{'░' * (10 - filled)} {percent}%"

def mask_proxy_url(proxy: str) -> str:
    value = str(proxy or "").strip()
    if not value:
        return ""
    return re.sub(r"://([^:/@]+):([^@]+)@", r"://\1:****@", value)

def short_spc_st(value: str) -> str:
    raw = str(value or "").strip()
    token = raw.split("=", 1)[1] if raw.upper().startswith("SPC_ST=") else raw
    if not token:
        return ""
    if len(token) <= 18:
        return raw if raw.upper().startswith("SPC_ST=") else f"SPC_ST={token}"
    return f"SPC_ST={token[:10]}...{token[-6:]}"

def normalize_result_spc_st(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    token = get_cookie_value(raw, "SPC_ST") if "SPC_ST=" in raw.upper() else raw
    return f"SPC_ST={token}" if token else ""

def extract_change_mail_spc_st(data: dict, item: dict) -> str:
    for key in ("spc_st", "spcSt", "SPC_ST", "cookie", "cookie_st"):
        spc_st = normalize_result_spc_st(data.get(key) if isinstance(data, dict) else "")
        if spc_st:
            return spc_st
    return normalize_result_spc_st(item.get("cookie") or "")

def change_mail_account_label(item: dict, data: Optional[dict] = None) -> str:
    data = data or {}
    for value in (data.get("username"), item.get("username"), item.get("phone"), "Cookie session"):
        value = str(value or "").strip()
        if value:
            return value
    return "Không rõ"

def extract_existing_email_from_account_info(info: Any, depth: int = 0) -> str:
    if depth > 8 or info is None:
        return ""
    if isinstance(info, str):
        text = info.strip()
        return text if "@" in text and len(text) >= 5 else ""
    if isinstance(info, list):
        for item in info:
            found = extract_existing_email_from_account_info(item, depth + 1)
            if found:
                return found
        return ""
    if isinstance(info, dict):
        for key in ("email", "masked_email", "email_mask", "maskedEmail", "emailAddress"):
            found = extract_existing_email_from_account_info(info.get(key), depth + 1)
            if found:
                return found
        for value in info.values():
            found = extract_existing_email_from_account_info(value, depth + 1)
            if found:
                return found
    return ""

async def find_saved_shopee_session_for_change_mail_item(item: dict) -> Optional[dict]:
    username = str(item.get("username") or "").strip()
    raw_line = str(item.get("rawLine") or "").strip()
    phone = str(item.get("phone") or "").strip()
    query_parts = []
    if username:
        query_parts.append({"username": username})
    if raw_line:
        query_parts.append({"rawInput": raw_line})
    if phone:
        query_parts.append({"phoneHint": phone})
    if not query_parts:
        return None
    query = {"cookie": {"$regex": "SPC_ST=", "$options": "i"}, "$or": query_parts}
    for col in shopee_session_account_cols:
        try:
            doc = await col.find_one(query, sort=[("_id", -1)])
            if doc:
                return doc
        except Exception:
            continue
    return None

async def get_existing_email_for_change_mail_item(item: dict) -> Tuple[str, str, str]:
    if item.get("cookie"):
        account_info = await get_shopee_account_info(item.get("cookie") or "")
        existing_email = extract_existing_email_from_account_info(account_info)
        return existing_email, item.get("cookie") or "", str((account_info or {}).get("username") or item.get("username") or "")

    saved = await find_saved_shopee_session_for_change_mail_item(item)
    if saved:
        existing_email = extract_existing_email_from_account_info(saved.get("accountInfo") or saved.get("account_info") or {})
        return existing_email, str(saved.get("cookie") or ""), str(saved.get("username") or item.get("username") or "")
    return "", "", str(item.get("username") or "")

async def get_existing_email_for_change_mail_item_safe(item: dict) -> Tuple[str, str, str, str]:
    try:
        existing_email, existing_cookie, existing_username = await asyncio.wait_for(
            get_existing_email_for_change_mail_item(item),
            timeout=max(3.0, CHANGE_MAIL_LOOKUP_TIMEOUT)
        )
        return existing_email, existing_cookie, existing_username, ""
    except asyncio.TimeoutError:
        return "", "", str(item.get("username") or ""), "Kiểm tra mail hiện có quá thời gian, chuyển sang API"
    except Exception as e:
        return "", "", str(item.get("username") or ""), f"Không kiểm tra được mail hiện có: {str(e)[:120]}"

def add_change_mail_event(batch: Optional[dict], text: str) -> None:
    if not batch:
        return
    events = batch.setdefault("events", [])
    events.append(str(text or ""))
    if len(events) > 8:
        del events[:-8]

def set_change_mail_job_progress(batch: Optional[dict], job_index: int, stage: int) -> None:
    if not batch:
        return
    total = int(batch.get("progress_total") or 0)
    if total <= 0:
        return
    stage_value = max(0, min(CHANGE_MAIL_STAGE_COUNT, int(stage or 0)))
    finished_stages = int(batch.get("done") or 0) * CHANGE_MAIL_STAGE_COUNT
    next_progress = min(total, finished_stages + stage_value)
    batch["progress_done"] = max(int(batch.get("progress_done") or 0), next_progress)

async def set_change_mail_status(context: Any, batch_id: str, text: str, force: bool = False) -> None:
    batch = CHANGE_MAIL_BATCHES.get(batch_id)
    if not batch:
        return
    batch["current"] = text
    add_change_mail_event(batch, text)
    await update_change_mail_batch_message(context, batch_id, force=force)

async def set_change_mail_job_status(
    context: Any,
    batch_id: str,
    job_index: int,
    stage: int,
    text: str,
    force: bool = False,
) -> None:
    batch = CHANGE_MAIL_BATCHES.get(batch_id)
    set_change_mail_job_progress(batch, job_index, stage)
    await set_change_mail_status(context, batch_id, text, force=force)

def change_mail_continue_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Tiếp tục add mail", callback_data="change_mail_continue")],
        [InlineKeyboardButton("🚫 Huỷ add mail đang chạy", callback_data="change_mail_cancel_active")]
    ])

def change_mail_batch_keyboard(batch_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🚫 Huỷ batch add mail", callback_data=f"change_mail_cancel_{batch_id}")]])

def change_mail_input_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🚫 Huỷ nhập add mail", callback_data="change_mail_cancel_input")]])

def format_change_mail_result_message(
    job: dict,
    data: dict,
    ok: bool,
    note: str,
    proxy_info: Optional[dict] = None,
    proxy: str = "",
) -> str:
    item = job.get("item") or {}
    proxy_info = proxy_info or {}
    email = html.escape(str(item.get("newEmail") or data.get("new_email") or ""))
    account = html.escape(change_mail_account_label(item, data))
    phone = html.escape(str(item.get("phone") or ""))
    spc_st = extract_change_mail_spc_st(data, item)
    spc_st_display = html.escape(spc_st or "Không có SPC_ST trả về")
    verify_link = ""
    skipped = bool(data.get("skipped") or data.get("already_has_email"))
    existing_email = html.escape(str(data.get("existing_email") or data.get("existing_email_masked") or ""))
    status = "Đã có mail - bỏ qua" if skipped else ("Đã thêm mail" if ok else "Lỗi add mail")
    change_id = html.escape(str(data.get("change_id") or data.get("changeId") or ""))
    step = html.escape(str(data.get("step") or ""))
    error_code = html.escape(str(data.get("error_code") or ""))
    fallback = data.get("fallback") or {}
    lines = [
        f"{H_NOTE} <b>ADD MAIL SHOPEE</b>",
        f"{H_USER} Tài khoản: <code>{account}</code>",
        f"{H_NOTE} Mail mới: <code>{email}</code>",
        f"{H_GEAR} Trạng thái: <b>{html.escape(status)}</b>",
        f"{H_BULB} Ghi chú: <code>{html.escape(str(note or ''))}</code>",
        "",
        f"{H_GEAR} Cookie SPC_ST:",
        f"<code>{spc_st_display}</code>",
    ]
    if skipped:
        lines.insert(4, f"{H_TICK} Kết quả: <code>Tài khoản đã có mail, đã bỏ qua</code>")
        if existing_email:
            lines.insert(5, f"{H_NOTE} Mail hiện có: <code>{existing_email}</code>")
    elif ok:
        lines.insert(4, f"{H_TICK} Kết quả: <code>API addmail đã báo thành công</code>")
    if phone:
        lines.insert(2, f"{H_CALL} SĐT: <code>{phone}</code>")
    if change_id:
        lines.append(f"{H_TAG} Change ID: <code>{change_id}</code>")
    if step:
        lines.append(f"{H_WARN} Step lỗi: <code>{step}</code>")
    if error_code:
        lines.append(f"{H_WARN} Mã lỗi: <code>{error_code}</code>")
    login_attempts = data.get("login_attempts") or []
    if login_attempts:
        last_attempt = login_attempts[-1] or {}
        lines.append(
            f"{H_GEAR} Login retry: <code>{len(login_attempts)} lần | "
            f"{html.escape(str(last_attempt.get('proxy') or 'direct'))}/"
            f"{html.escape(str(last_attempt.get('header') or 'header'))}"
            f"{' | mã ' + html.escape(str(last_attempt.get('error_code'))) if last_attempt.get('error_code') else ''}</code>"
        )
    if isinstance(fallback, dict) and fallback.get("attempted"):
        lines.append(
            f"{H_LINK} Fallback link: <code>{html.escape(str(fallback.get('step') or 'đã thử'))}"
            f"{' | ' + html.escape(str(fallback.get('error'))) if fallback.get('error') else ''}</code>"
        )
    elif data.get("fallback"):
        lines.append(f"{H_LINK} Fallback: <code>{html.escape(str(data.get('fallback')))}</code>")
    if data.get("email_link_variant"):
        lines.append(f"{H_LINK} Link variant: <code>{html.escape(str(data.get('email_link_variant')))}</code>")
    if verify_link:
        lines.append(f"{H_LINK} Link xác nhận: <code>{html.escape(verify_link)}</code>")
    login_ivs = data.get("login_ivs") or data.get("loginIvs") or {}
    if isinstance(login_ivs, dict) and login_ivs.get("method"):
        lines.append(f"{H_SEARCH} Login IVS: <code>{html.escape(str(login_ivs.get('method')))}</code>")
    if proxy_info.get("ip"):
        lines.append(f"{H_GEAR} Proxy IP: <code>{html.escape(str(proxy_info.get('ip')))}</code>")
    elif proxy:
        lines.append(f"{H_GEAR} Proxy: <code>{html.escape(mask_proxy_url(proxy))}</code>")
    return "\n".join(lines)

async def send_change_mail_result_message(
    context: Any,
    batch: Optional[dict],
    job: dict,
    data: dict,
    ok: bool,
    note: str,
    proxy_info: Optional[dict] = None,
    proxy: str = "",
) -> None:
    if not batch or not batch.get("chat_id"):
        return
    try:
        await asyncio.wait_for(
            context.bot.send_message(
                chat_id=batch["chat_id"],
                text=format_change_mail_result_message(job, data, ok, note, proxy_info, proxy),
                reply_markup=change_mail_continue_keyboard(),
                parse_mode=ParseMode.HTML
            ),
            timeout=20.0
        )
    except Exception as e:
        logger.warning(f"Không gửi được kết quả add mail riêng: {e}")

def format_change_mail_batch(batch: dict) -> str:
    total = int(batch.get("total") or 0)
    done = int(batch.get("done") or 0)
    progress_total = int(batch.get("progress_total") or total)
    progress_done = int(batch.get("progress_done") or done)
    ok = int(batch.get("ok") or 0)
    fail = int(batch.get("fail") or 0)
    skipped = int(batch.get("skip") or 0)
    cancelled = bool(batch.get("cancelled"))
    queued = 0 if cancelled else max(0, total - done)
    current = html.escape(str(batch.get("current") or "Đang chờ xử lý"))
    results = batch.get("results") or []
    last_lines = []
    for item in results[-5:]:
        icon = H_TICK if item.get("ok") else H_WARN
        email = html.escape(str(item.get("email") or ""))
        note = html.escape(str(item.get("note") or ""))[:180]
        line = f"{icon} <code>{email}</code> - {note}"
        if item.get("proxy_ip"):
            line += f"\n   {H_GEAR} Proxy IP: <code>{html.escape(str(item.get('proxy_ip')))}</code>"
        if item.get("spc_st"):
            line += f"\n   {H_TAG} SPC_ST: <code>{html.escape(short_spc_st(str(item.get('spc_st'))))}</code>"
        last_lines.append(line)
    last_text = "\n".join(last_lines) if last_lines else "<i>Chưa có kết quả.</i>"
    events = batch.get("events") or []
    event_text = "\n".join(f"{H_DOT} <code>{html.escape(str(event))}</code>" for event in events[-6:]) if events else "<i>Đang chờ job đầu tiên.</i>"
    batch_status_text = f"{H_BAN} Trạng thái batch: <b>Đã huỷ</b>\n" if cancelled else ""

    return (
        f"{H_NOTE} <b>HÀNG CHỜ ADD MAIL</b>\n"
        f"{H_TAG} Batch: <code>{html.escape(str(batch.get('batch_id') or ''))}</code>\n"
        f"{H_CHART} Tiến độ: <b>{change_mail_progress_bar(progress_done, progress_total)}</b>\n"
        f"{H_TICK} Đã xử lý: <b>{done}/{total}</b> | OK: <b>{ok}</b> | Skip: <b>{skipped}</b> | Lỗi: <b>{fail}</b> | Chờ: <b>{queued}</b>\n"
        f"{H_MONEY} Phí: <b>Miễn phí</b>\n"
        f"{H_WAIT} Đang chạy: <code>{current}</code>\n"
        f"{H_GEAR} Proxy: <b>{'Kiot' if batch.get('use_proxy') else 'Không dùng'}</b>\n"
        f"{batch_status_text}\n"
        f"<b>Trạng thái:</b>\n{event_text}\n\n"
        f"<b>5 kết quả gần nhất:</b>\n{last_text}"
    )

async def update_change_mail_batch_message(context: ContextTypes.DEFAULT_TYPE, batch_id: str, force: bool = False) -> None:
    batch = CHANGE_MAIL_BATCHES.get(batch_id)
    if not batch or not batch.get("message_id"):
        return
    now = time.time()
    if not force and now - float(batch.get("last_edit") or 0) < 2.5:
        return
    batch["last_edit"] = now
    try:
        await asyncio.wait_for(
            context.bot.edit_message_text(
                chat_id=batch["chat_id"],
                message_id=batch["message_id"],
                text=format_change_mail_batch(batch),
                parse_mode=ParseMode.HTML,
                reply_markup=None if batch.get("cancelled") else change_mail_batch_keyboard(batch_id)
            ),
            timeout=20.0
        )
    except Exception:
        pass

def is_change_mail_batch_active(batch: dict) -> bool:
    return bool(batch and not batch.get("cancelled") and int(batch.get("done") or 0) < int(batch.get("total") or 0))

async def cancel_change_mail_batch(context: Any, batch_id: str, reason: str = "Admin huỷ add mail") -> bool:
    batch = CHANGE_MAIL_BATCHES.get(batch_id)
    if not is_change_mail_batch_active(batch):
        return False
    batch["cancelled"] = True
    batch["current"] = reason
    batch["done"] = int(batch.get("total") or batch.get("done") or 0)
    batch["progress_done"] = int(batch.get("progress_total") or batch.get("progress_done") or 0)
    add_change_mail_event(batch, reason)
    await update_change_mail_batch_message(context, batch_id, force=True)
    return True

async def cancel_change_mail_batches_for_chat(context: Any, chat_id: int, reason: str = "Admin huỷ add mail") -> int:
    cancelled = 0
    for batch_id, batch in list(CHANGE_MAIL_BATCHES.items()):
        if int(batch.get("chat_id") or 0) != int(chat_id or 0):
            continue
        if await cancel_change_mail_batch(context, batch_id, reason):
            cancelled += 1
    return cancelled

async def change_mail_cancel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data or ""
    if data == "change_mail_cancel_input":
        context.user_data.pop("awaiting_change_mail", None)
        await query.answer("Đã huỷ nhập add mail.", show_alert=False)
        try:
            await query.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        return

    if data == "change_mail_cancel_active":
        count = await cancel_change_mail_batches_for_chat(context.application, update.effective_chat.id, "Người dùng bấm huỷ add mail")
    else:
        batch_id = data.replace("change_mail_cancel_", "", 1)
        batch = CHANGE_MAIL_BATCHES.get(batch_id) or {}
        if update.effective_user.id not in ADMIN_IDS and int(batch.get("owner_id") or 0) != int(update.effective_user.id):
            await query.answer("Bạn không có quyền huỷ batch này.", show_alert=True)
            return
        count = 1 if await cancel_change_mail_batch(context.application, batch_id, "Người dùng bấm huỷ batch add mail") else 0

    await query.answer("Đã huỷ add mail." if count else "Không có batch add mail đang chạy.", show_alert=True)

async def cancel_addmail_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    count = await cancel_change_mail_batches_for_chat(context.application, update.effective_chat.id, "Người dùng dùng /cancel_addmail")
    await update.message.reply_text(
        f"{H_TICK if count else H_WARN} {'Đã huỷ' if count else 'Không có'} <b>{count}</b> batch add mail đang chạy.",
        parse_mode=ParseMode.HTML
    )

async def change_mail_auto_cancel_on_new_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user:
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        return

    should_cancel = False
    if update.message and update.message.text:
        text = update.message.text.strip()
        should_cancel = text.startswith("/") or bool(re.match(r"^(📋|🚚|📈|📊|⚙️|📢|👤|🛍|📦|👑|🔄|💬|✅|🔕|🔔|🌐|📍|🚫|🛒|💳|🎁|🔑|🔎|📞|🎟️|📧|🧰)", text))
        if text.startswith("/changemail") or text.startswith("/addmail"):
            should_cancel = True
        if text.startswith("/cancel_addmail"):
            should_cancel = False
    elif update.callback_query:
        data = update.callback_query.data or ""
        should_cancel = not (data.startswith("change_mail_") or data == "util_add_mail")

    if should_cancel:
        await cancel_change_mail_batches_for_chat(context.application, update.effective_chat.id, "Tự huỷ vì người dùng bấm lệnh/menu khác")

async def get_change_mail_proxy_keys(user_id: int) -> List[str]:
    keys = await get_saved_kiot_proxy_keys()
    if not CHANGE_MAIL_USE_KIOT_PROXY:
        return []
    return keys

async def kiot_fetch_json(path: str, key: str) -> dict:
    url = f"{KIOT_PROXY_API_BASE}/{path}?key={urllib.parse.quote(str(key))}"
    if path == "new":
        url += "&region=random"
    async with httpx.AsyncClient(timeout=20.0) as http:
        response = await http.get(url)
        try:
            return response.json()
        except Exception:
            return {"success": False, "message": response.text[:200]}

def normalize_kiot_http_proxy(data: dict) -> str:
    if not isinstance(data, dict):
        return ""
    proxy = str(data.get("http") or data.get("httpProxy") or data.get("proxy") or "").strip()
    return proxy

def build_kiot_proxy_info(key: str, data: dict, source: str = "current") -> dict:
    proxy = normalize_kiot_http_proxy(data)
    return {
        "proxy": proxy,
        "key": mask_proxy_key(key),
        "source": source,
        "ip": str(data.get("realIpAddress") or data.get("ip") or "").strip(),
        "ttl": int(data.get("ttc") or 0),
        "location": str(data.get("location") or "").strip(),
    }

async def get_kiot_proxy_for_change_mail(context: Any, batch_id: str, keys: List[str]) -> dict:
    if not keys:
        return {}

    await set_change_mail_status(context, batch_id, f"Đang kiểm tra {len(keys)} key proxy Kiot", force=True)
    cursor = next(CHANGE_MAIL_PROXY_CURSOR) % len(keys)
    ordered = keys[cursor:] + keys[:cursor]
    best_wait = None

    for key in ordered:
        key_label = mask_proxy_key(key)
        try:
            await set_change_mail_status(context, batch_id, f"Kiểm tra proxy {key_label}", force=True)
            current = await kiot_fetch_json("current", key)
            if current.get("success"):
                data = current.get("data") or {}
                info = build_kiot_proxy_info(key, data, source="current")
                if info.get("proxy"):
                    await set_change_mail_status(
                        context,
                        batch_id,
                        f"Proxy OK {key_label} | IP {info.get('ip') or 'N/A'} | TTL {info.get('ttl', 0)}s",
                        force=True
                    )
                    return info

            wait_hint = int((current.get("data") or {}).get("ttc") or current.get("ttc") or 0) if isinstance(current, dict) else 0
            if wait_hint > 0:
                best_wait = min(best_wait, wait_hint) if best_wait is not None else wait_hint
                if wait_hint > CHANGE_MAIL_MAX_PROXY_WAIT:
                    add_change_mail_event(CHANGE_MAIL_BATCHES.get(batch_id), f"Proxy {key_label} phải đợi {wait_hint}s, bỏ qua để chạy nhanh")
                    continue

            await set_change_mail_status(context, batch_id, f"Lấy proxy mới {key_label}", force=True)
            new_data = await kiot_fetch_json("new", key)
            if new_data.get("success"):
                await asyncio.sleep(2)
                latest = await kiot_fetch_json("current", key)
                source_data = (latest.get("data") if latest.get("success") else new_data.get("data")) or {}
                info = build_kiot_proxy_info(key, source_data, source="new")
                if info.get("proxy"):
                    await set_change_mail_status(
                        context,
                        batch_id,
                        f"Proxy mới OK {key_label} | IP {info.get('ip') or 'N/A'} | TTL {info.get('ttl', 0)}s",
                        force=True
                    )
                    return info

            message = str(new_data.get("message") or new_data.get("error") or current.get("message") or "Không lấy được proxy")[:120]
            add_change_mail_event(CHANGE_MAIL_BATCHES.get(batch_id), f"Proxy {key_label} lỗi: {message}")
        except Exception as e:
            add_change_mail_event(CHANGE_MAIL_BATCHES.get(batch_id), f"Proxy {key_label} lỗi request: {str(e)[:80]}")
            continue

    if best_wait and best_wait <= CHANGE_MAIL_MAX_PROXY_WAIT:
        await set_change_mail_status(context, batch_id, f"Đợi proxy tối đa {best_wait}s", force=True)
        await asyncio.sleep(best_wait + min(CHANGE_MAIL_PROXY_WAIT_BUFFER, 2))
    await set_change_mail_status(context, batch_id, "Không có proxy dùng được, tiếp tục không proxy", force=True)
    return {}

def build_change_mail_api_payload(job: dict, proxy: str = "") -> dict:
    item = job["item"]
    payload = {
        "rawLine": item["rawLine"],
        "email": item["newEmail"],
        "useAllDatabase": True,
        "timeoutMs": int(max(30000, (CHANGE_MAIL_API_ATTEMPT_TIMEOUT - 8.0) * 1000)),
        "emailCheckTimeoutMs": int(max(5000, min(30000, CHANGE_MAIL_LOOKUP_TIMEOUT * 1000))),
    }
    if WEBCHECK_SESSION_TELEGRAM_ID:
        payload["telegramId"] = WEBCHECK_SESSION_TELEGRAM_ID
    if item.get("cookie"):
        payload["cookie"] = item["cookie"]
    else:
        payload["username"] = item["username"]
        payload["password"] = item["password"]
        payload["spcF"] = item["spcF"]
        payload["phone"] = item.get("phone") or ""
    if proxy:
        payload["proxy"] = proxy
        payload["proxyType"] = "http"
    return payload

def is_change_mail_api_retryable(data: dict) -> bool:
    text = f"{data.get('error') or ''} {data.get('message') or ''} {data.get('http_status') or ''}".lower()
    try:
        http_status = int(data.get("http_status") or 0)
    except Exception:
        http_status = 0
    return bool(
        data.get("timeout")
        or http_status in {0, 502, 503, 504}
        or re.search(r"quá thời gian|timeout|timed out|econn|socket|tunnel|bad gateway|service unavailable|gateway", text)
    )

async def call_change_mail_api_with_retries(
    application: Application,
    batch_id: str,
    job_index: int,
    payload: dict,
    email: str,
) -> dict:
    attempt_timeout = max(10.0, CHANGE_MAIL_API_ATTEMPT_TIMEOUT)
    last_data: dict = {}
    for attempt in range(1, CHANGE_MAIL_API_RETRIES + 1):
        if attempt > 1:
            await set_change_mail_job_status(
                application,
                batch_id,
                job_index,
                4,
                f"Thử lại API add mail {email} lần {attempt}/{CHANGE_MAIL_API_RETRIES}",
                force=True,
            )
        try:
            data = await asyncio.wait_for(
                call_webcheck_api("/shopee/email/add", payload, timeout=attempt_timeout),
                timeout=attempt_timeout + 8.0,
            )
        except asyncio.TimeoutError:
            data = {
                "success": False,
                "status": False,
                "timeout": True,
                "http_status": 0,
                "error": f"Web API add mail quá thời gian sau {attempt_timeout:.0f}s",
            }
        except Exception as e:
            data = {
                "success": False,
                "status": False,
                "http_status": 0,
                "error": f"Lỗi gọi Web API add mail: {str(e)[:160]}",
            }
        if isinstance(data.get("results"), list) and data["results"]:
            first_result = data["results"][0] or {}
            if isinstance(first_result, dict) and first_result.get("timeout"):
                data["timeout"] = True
                data.setdefault("error", first_result.get("message") or "Add mail Shopee quá thời gian")
        data["api_attempt"] = attempt
        data["api_attempts"] = CHANGE_MAIL_API_RETRIES
        last_data = data
        if attempt >= CHANGE_MAIL_API_RETRIES or not is_change_mail_api_retryable(data):
            return data
        add_change_mail_event(CHANGE_MAIL_BATCHES.get(batch_id), f"API add mail {email} lỗi tạm thời, thử lại lần {attempt + 1}")
        await asyncio.sleep(min(3, attempt))
    return last_data

def mask_proxy_key(key: str) -> str:
    value = str(key or "").strip()
    if len(value) <= 12:
        return value
    return f"{value[:6]}...{value[-4:]}"

async def get_saved_kiot_proxy_keys() -> List[str]:
    if settings_col is not None:
        try:
            doc = await settings_col.find_one({"_id": KIOT_PROXY_SETTING_ID})
            if doc is not None:
                keys = []
                for key in (doc or {}).get("keys", []):
                    key = str(key or "").strip()
                    if key and key not in keys:
                        keys.append(key)
                return keys
        except Exception as e:
            logger.warning(f"Không đọc được Kiot proxy settings: {e}")
    return list(KIOT_PROXY_KEYS)

async def save_kiot_proxy_keys(keys: List[str]) -> None:
    clean_keys = []
    for key in keys:
        value = str(key or "").strip()
        if value and value not in clean_keys:
            clean_keys.append(value)
    if settings_col is not None:
        await settings_col.update_one(
            {"_id": KIOT_PROXY_SETTING_ID},
            {"$set": {"keys": clean_keys, "updated_at": datetime.now(VN_TZ), "updated_by": MAIN_ADMIN_ID}},
            upsert=True
        )

async def check_kiot_proxy_key_status(key: str) -> dict:
    try:
        data = await kiot_fetch_json("current", key)
        if data.get("success"):
            proxy_data = data.get("data") or {}
            return {
                "ok": True,
                "key": key,
                "message": "Đang dùng được",
                "ttc": int(proxy_data.get("ttc") or 0),
                "http": proxy_data.get("http") or "",
                "socks5": proxy_data.get("socks5") or "",
                "location": proxy_data.get("location") or "",
                "ip": proxy_data.get("realIpAddress") or proxy_data.get("ip") or "",
            }
        return {
            "ok": False,
            "key": key,
            "message": data.get("message") or data.get("error") or "Key hết hạn hoặc chưa có proxy hiện tại",
            "code": data.get("code") or "",
        }
    except Exception as e:
        return {"ok": False, "key": key, "message": str(e)[:160], "code": "REQUEST_ERROR"}

async def build_kiot_proxy_status_text() -> str:
    keys = await get_saved_kiot_proxy_keys()
    if not keys:
        return (
            f"<b>KIOT PROXY</b>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"Chưa có key proxy nào.\n"
            f"Bấm <b>Thêm key</b> để lưu key KiotProxy dùng cho change mail."
        )

    lines = [
        f"<b>KIOT PROXY</b>",
        "━━━━━━━━━━━━━━━━━",
        f"Tổng key: <b>{len(keys)}</b>",
        "",
    ]
    for index, key in enumerate(keys, 1):
        status = await check_kiot_proxy_key_status(key)
        key_label = html.escape(mask_proxy_key(key))
        if status.get("ok"):
            proxy = html.escape(str(status.get("http") or ""))
            location = html.escape(str(status.get("location") or ""))
            ttc = int(status.get("ttc") or 0)
            lines.append(
                f"OK <b>{index}.</b> <code>{key_label}</code> - dùng được\n"
                f"   IP: <code>{html.escape(str(status.get('ip') or 'N/A'))}</code> | TTL: <b>{ttc}s</b>\n"
                f"   HTTP: <code>{proxy or 'N/A'}</code> {location}"
            )
        else:
            lines.append(
                f"Lỗi <b>{index}.</b> <code>{key_label}</code> - lỗi/hết hạn\n"
                f"   <code>{html.escape(str(status.get('message') or 'Không dùng được'))}</code>"
            )
    return "\n".join(lines)

def kiot_proxy_menu_keyboard(keys: Optional[List[str]] = None) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("Thêm key", callback_data="proxy_add"),
            InlineKeyboardButton("Kiểm tra", callback_data="proxy_refresh"),
        ]
    ]
    if keys:
        rows.append([
            InlineKeyboardButton("Lấy proxy mới", callback_data="proxy_new_menu"),
            InlineKeyboardButton("Xóa key", callback_data="proxy_delete_menu"),
        ])
        rows.append([InlineKeyboardButton("Out proxy", callback_data="proxy_out_menu")])
    return InlineKeyboardMarkup(rows)

async def show_kiot_proxy_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_main_admin(update.effective_user.id):
        if update.callback_query:
            await update.callback_query.answer("Chỉ admin chính được quản lý proxy.", show_alert=True)
        else:
            await update.message.reply_text(f"{H_WARN} Chỉ admin chính được quản lý proxy.", parse_mode=ParseMode.HTML)
        return
    keys = await get_saved_kiot_proxy_keys()
    text = await build_kiot_proxy_status_text()
    markup = kiot_proxy_menu_keyboard(keys)
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)

async def proxy_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not is_main_admin(update.effective_user.id):
        await query.answer("Chỉ admin chính được quản lý proxy.", show_alert=True)
        return ConversationHandler.END
    await query.answer()
    await query.message.reply_text(
        f"<b>THÊM KEY KIOT PROXY</b>\n"
        f"Gửi một hoặc nhiều key, mỗi dòng một key. Bot sẽ lưu ngay vào dữ liệu.",
        parse_mode=ParseMode.HTML
    )
    return States.ADMIN_PROXY_KEY_INPUT

async def proxy_add_process(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_main_admin(update.effective_user.id):
        await update.message.reply_text(f"{H_WARN} Chỉ admin chính được quản lý proxy.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    raw = update.message.text or ""
    new_keys = [
        item.strip()
        for item in re.split(r"[\s,]+", raw)
        if item.strip() and len(item.strip()) >= 12
    ]
    if not new_keys:
        await update.message.reply_text(f"{H_WARN} Không thấy key hợp lệ. Gửi lại key KiotProxy:", parse_mode=ParseMode.HTML)
        return States.ADMIN_PROXY_KEY_INPUT

    keys = await get_saved_kiot_proxy_keys()
    added = 0
    for key in new_keys:
        if key not in keys:
            keys.append(key)
            added += 1
    await save_kiot_proxy_keys(keys)
    await update.message.reply_text(
        f"{H_TICK} Đã lưu thêm <b>{added}</b> key proxy. {H_WAIT} Đang kiểm tra trạng thái...",
        parse_mode=ParseMode.HTML
    )
    await show_kiot_proxy_menu(update, context)
    return ConversationHandler.END

async def proxy_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data or ""
    if not is_main_admin(update.effective_user.id):
        await query.answer("Chỉ admin chính được quản lý proxy.", show_alert=True)
        return

    keys = await get_saved_kiot_proxy_keys()
    if data in {"proxy_refresh", "proxy_back"}:
        await show_kiot_proxy_menu(update, context)
        return

    if data == "proxy_delete_menu":
        await query.answer()
        rows = [
            [InlineKeyboardButton(f"{idx + 1}. {mask_proxy_key(key)}", callback_data=f"proxy_delete_{idx}")]
            for idx, key in enumerate(keys)
        ]
        rows.append([InlineKeyboardButton("Quay lại", callback_data="proxy_back")])
        await query.edit_message_text(
            f"<b>Chọn key proxy cần xóa</b>",
            reply_markup=InlineKeyboardMarkup(rows),
            parse_mode=ParseMode.HTML
        )
        return

    if data.startswith("proxy_delete_"):
        await query.answer()
        try:
            idx = int(data.rsplit("_", 1)[1])
            removed = keys.pop(idx)
            await save_kiot_proxy_keys(keys)
            await query.message.reply_text(
                f"{H_TICK} Đã xóa key <code>{html.escape(mask_proxy_key(removed))}</code> khỏi dữ liệu.",
                parse_mode=ParseMode.HTML
            )
        except Exception:
            await query.message.reply_text(f"{H_WARN} Không xóa được key này.", parse_mode=ParseMode.HTML)
        await show_kiot_proxy_menu(update, context)
        return

    if data == "proxy_new_menu":
        await query.answer()
        rows = [
            [InlineKeyboardButton(f"{idx + 1}. {mask_proxy_key(key)}", callback_data=f"proxy_new_{idx}")]
            for idx, key in enumerate(keys)
        ]
        rows.append([InlineKeyboardButton("Quay lại", callback_data="proxy_back")])
        await query.edit_message_text(
            f"<b>Chọn key để lấy proxy mới</b>",
            reply_markup=InlineKeyboardMarkup(rows),
            parse_mode=ParseMode.HTML
        )
        return

    if data.startswith("proxy_new_"):
        await query.answer("Đang yêu cầu proxy mới...", show_alert=False)
        try:
            idx = int(data.rsplit("_", 1)[1])
            key = keys[idx]
            result = await kiot_fetch_json("new", key)
            if not result.get("success"):
                await query.message.reply_text(
                    f"{H_WARN} Key <code>{html.escape(mask_proxy_key(key))}</code> không lấy được proxy mới:\n"
                    f"<code>{html.escape(str(result.get('message') or result.get('error') or result))}</code>",
                    parse_mode=ParseMode.HTML
                )
            else:
                await asyncio.sleep(5)
                status = await check_kiot_proxy_key_status(key)
                if status.get("ok"):
                    await query.message.reply_text(
                        f"{H_TICK} <b>Proxy mới đã sẵn sàng</b>\n"
                        f"Key: <code>{html.escape(mask_proxy_key(key))}</code>\n"
                        f"HTTP: <code>{html.escape(str(status.get('http') or ''))}</code>\n"
                        f"TTL: <b>{int(status.get('ttc') or 0)}s</b>",
                        parse_mode=ParseMode.HTML
                    )
                else:
                    await query.message.reply_text(
                        f"{H_WARN} Đã gọi lấy proxy mới nhưng chưa đọc được trạng thái: <code>{html.escape(str(status.get('message')))}</code>",
                        parse_mode=ParseMode.HTML
                    )
        except Exception as e:
            await query.message.reply_text(f"{H_WARN} Lỗi lấy proxy mới: <code>{html.escape(str(e)[:160])}</code>", parse_mode=ParseMode.HTML)
        await show_kiot_proxy_menu(update, context)
        return

    if data == "proxy_out_menu":
        await query.answer()
        rows = [
            [InlineKeyboardButton(f"{idx + 1}. {mask_proxy_key(key)}", callback_data=f"proxy_out_{idx}")]
            for idx, key in enumerate(keys)
        ]
        rows.append([InlineKeyboardButton("Quay lại", callback_data="proxy_back")])
        await query.edit_message_text(
            f"<b>Chọn key để out proxy hiện tại</b>",
            reply_markup=InlineKeyboardMarkup(rows),
            parse_mode=ParseMode.HTML
        )
        return

    if data.startswith("proxy_out_"):
        await query.answer("Đang out proxy...", show_alert=False)
        try:
            idx = int(data.rsplit("_", 1)[1])
            key = keys[idx]
            result = await kiot_fetch_json("out", key)
            if result.get("success"):
                await query.message.reply_text(
                    f"{H_TICK} Đã out proxy cho key <code>{html.escape(mask_proxy_key(key))}</code>.",
                    parse_mode=ParseMode.HTML
                )
            else:
                await query.message.reply_text(
                    f"{H_WARN} Không out được key <code>{html.escape(mask_proxy_key(key))}</code>:\n"
                    f"<code>{html.escape(str(result.get('message') or result.get('error') or result))}</code>",
                    parse_mode=ParseMode.HTML
                )
        except Exception as e:
            await query.message.reply_text(f"{H_WARN} Lỗi out proxy: <code>{html.escape(str(e)[:160])}</code>", parse_mode=ParseMode.HTML)
        await show_kiot_proxy_menu(update, context)
        return

async def change_mail_worker(application: Application) -> None:
    while True:
        job = await CHANGE_MAIL_QUEUE.get()
        batch_id = job.get("batch_id")
        batch = CHANGE_MAIL_BATCHES.get(batch_id)
        try:
            if batch and batch.get("cancelled"):
                continue
            item = job.get("item") or {}
            email = item.get("newEmail", "")
            job_index = int(job.get("index") or 1)
            await set_change_mail_job_status(application, batch_id, job_index, 1, f"Chuẩn bị add mail {email}", force=True)
            if batch and batch.get("cancelled"):
                continue

            existing_email, existing_cookie, existing_username, lookup_note = await get_existing_email_for_change_mail_item_safe(item)
            if lookup_note:
                add_change_mail_event(batch, lookup_note)
            if existing_cookie and not item.get("cookie"):
                item["cookie"] = existing_cookie
                if existing_username:
                    item["username"] = existing_username
                add_change_mail_event(batch, f"Dùng session SPC_ST đã lưu cho {email}, bỏ qua login mật khẩu")
            if existing_email:
                data = {
                    "success": True,
                    "skipped": True,
                    "existing_email": existing_email,
                    "spc_st": normalize_result_spc_st(existing_cookie),
                    "username": existing_username,
                }
                note = f"Skip: tài khoản đã có mail {existing_email}"
                await set_change_mail_job_status(application, batch_id, job_index, CHANGE_MAIL_STAGE_COUNT, f"Skip {email}: tài khoản đã có mail", force=True)
                await send_change_mail_result_message(application, batch, job, data, True, note, {}, "")
                if batch:
                    batch["done"] += 1
                    batch["ok"] += 1
                    batch["skip"] = int(batch.get("skip") or 0) + 1
                    batch.setdefault("results", []).append({
                        "ok": True,
                        "skipped": True,
                        "email": email,
                        "note": note,
                        "spc_st": normalize_result_spc_st(existing_cookie),
                    })
                    if batch["done"] >= batch["total"]:
                        batch["progress_done"] = batch.get("progress_total") or batch["done"]
                    batch["current"] = "Đang chờ job tiếp theo" if batch["done"] < batch["total"] else "Hoàn tất"
                    await update_change_mail_batch_message(application, batch_id, force=True)
                continue

            proxy = ""
            proxy_info = {}
            proxy_keys = job.get("proxy_keys") or []
            if proxy_keys:
                await set_change_mail_job_status(application, batch_id, job_index, 2, "Kiểm tra proxy Kiot", force=True)
                try:
                    proxy_info = await asyncio.wait_for(
                        get_kiot_proxy_for_change_mail(application, batch_id, proxy_keys),
                        timeout=max(5.0, CHANGE_MAIL_PROXY_TOTAL_TIMEOUT)
                    )
                except asyncio.TimeoutError:
                    proxy_info = {}
                    add_change_mail_event(batch, "Kiểm tra proxy quá thời gian, chạy không proxy")
                proxy = proxy_info.get("proxy") or ""
                if proxy:
                    await set_change_mail_job_status(
                        application,
                        batch_id,
                        job_index,
                        3,
                        f"Proxy sẵn sàng IP {proxy_info.get('ip') or 'N/A'}",
                        force=True
                    )
                else:
                    await set_change_mail_job_status(application, batch_id, job_index, 3, "Chạy không proxy", force=True)
            else:
                await set_change_mail_job_status(application, batch_id, job_index, 2, "Không có proxy Kiot, chạy không proxy", force=True)

            if batch and batch.get("cancelled"):
                continue
            await set_change_mail_job_status(application, batch_id, job_index, 4, f"Đang gửi API add mail {email}", force=True)
            payload = build_change_mail_api_payload(job, proxy=proxy)
            api_data = await call_change_mail_api_with_retries(application, batch_id, job_index, payload, email)
            result_item = {}
            if isinstance(api_data.get("results"), list) and api_data["results"]:
                result_item = api_data["results"][0] or {}
            data = {**api_data, **result_item}
            if batch and batch.get("cancelled"):
                continue
            await set_change_mail_job_status(application, batch_id, job_index, 5, f"Đã nhận phản hồi API {email}", force=True)

            skipped_existing = bool(data.get("skipped") or data.get("already_has_email"))
            add_mail_ok = skipped_existing or bool(data.get("status") or (data.get("success") and data.get("ok") == 1))
            if skipped_existing:
                note = str(
                    data.get("message")
                    or f"Skip: tài khoản đã có mail {data.get('existing_email') or data.get('existing_email_masked') or ''}"
                ).strip()
            elif add_mail_ok:
                note = str(data.get("message") or "Thêm mail thành công")
            else:
                login_attempts = data.get("login_attempts") or []
                attempt_note = ""
                if login_attempts:
                    last_attempt = login_attempts[-1] or {}
                    attempt_note = (
                        f" | login thử {len(login_attempts)} lần, cuối: "
                        f"{last_attempt.get('proxy') or 'direct'}/"
                        f"{last_attempt.get('header') or 'header'}"
                        f"{' mã ' + str(last_attempt.get('error_code')) if last_attempt.get('error_code') else ''}"
                    )
                note = str(data.get("message") or data.get("error") or "Chưa add được mail") + attempt_note
            spc_st = extract_change_mail_spc_st(data, item)

            if skipped_existing:
                await set_change_mail_job_status(application, batch_id, job_index, CHANGE_MAIL_STAGE_COUNT, f"Skip {email}: tài khoản đã có mail", force=True)
            elif add_mail_ok:
                await set_change_mail_job_status(application, batch_id, job_index, CHANGE_MAIL_STAGE_COUNT, f"Add mail thành công {email}", force=True)
            else:
                await set_change_mail_job_status(application, batch_id, job_index, CHANGE_MAIL_STAGE_COUNT, f"Lỗi {email}: {note[:90]}", force=True)

            await send_change_mail_result_message(application, batch, job, data, add_mail_ok, note, proxy_info, proxy)

            if batch:
                batch["done"] += 1
                batch["ok"] += 1 if add_mail_ok else 0
                batch["fail"] += 0 if add_mail_ok else 1
                if skipped_existing:
                    batch["skip"] = int(batch.get("skip") or 0) + 1
                batch.setdefault("results", []).append({
                    "ok": add_mail_ok,
                    "skipped": skipped_existing,
                    "email": email,
                    "note": note,
                    "spc_st": spc_st,
                    "proxy_ip": proxy_info.get("ip") or "",
                    "proxy": mask_proxy_url(proxy),
                })
                if batch["done"] >= batch["total"]:
                    batch["progress_done"] = batch.get("progress_total") or batch["done"]
                batch["current"] = "Đang chờ job tiếp theo" if batch["done"] < batch["total"] else "Hoàn tất"
                await update_change_mail_batch_message(application, batch_id, force=True)
        except Exception as e:
            logger.error(f"Lỗi worker change mail: {e}", exc_info=True)
            if batch:
                item = job.get("item", {})
                job_index = int(job.get("index") or 1)
                set_change_mail_job_progress(batch, job_index, CHANGE_MAIL_STAGE_COUNT)
                batch["done"] += 1
                batch["fail"] += 1
                if batch["done"] >= batch["total"]:
                    batch["progress_done"] = batch.get("progress_total") or batch["done"]
                    batch["current"] = "Hoàn tất"
                batch.setdefault("results", []).append({
                    "ok": False,
                    "email": item.get("newEmail", ""),
                    "note": str(e)[:180],
                })
                await send_change_mail_result_message(
                    application,
                    batch,
                    job,
                    {"success": False, "error": str(e)[:180]},
                    False,
                    str(e)[:180],
                    {},
                    ""
                )
                await update_change_mail_batch_message(application, batch_id, force=True)
        finally:
            CHANGE_MAIL_QUEUE.task_done()

def ensure_change_mail_worker(application: Application) -> None:
    global CHANGE_MAIL_WORKER_TASKS
    CHANGE_MAIL_WORKER_TASKS = [task for task in CHANGE_MAIL_WORKER_TASKS if not task.done()]
    missing = max(0, CHANGE_MAIL_WORKER_COUNT - len(CHANGE_MAIL_WORKER_TASKS))
    for _ in range(missing):
        CHANGE_MAIL_WORKER_TASKS.append(application.create_task(change_mail_worker(application)))

async def enqueue_change_mail_jobs(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str) -> int:
    await save_user(update.effective_user)
    user_id = int(update.effective_user.id)
    is_free = True

    lines = extract_change_mail_entries(raw_text)
    parsed_items = []
    errors = []
    seen_jobs = set()
    for idx, line in enumerate(lines, 1):
        item, err = parse_change_mail_line(line)
        if item:
            dedupe_key = change_mail_item_dedupe_key(item)
            if dedupe_key in seen_jobs:
                continue
            seen_jobs.add(dedupe_key)
            parsed_items.append(item)
        else:
            errors.append(f"Dòng {idx}: {err}")

    if not parsed_items:
        await update.message.reply_text(
            f"{H_WARN} Không có dòng add mail hợp lệ.\n"
            f"Format: <code>TK|MK|SDT|SPC_F=...|mail@outlook.com</code>\n"
            f"Hoặc: <code>SPC_ST=...|mail@outlook.com</code>",
            parse_mode=ParseMode.HTML
        )
        return States.ADMIN_CHANGE_MAIL_INPUT

    ensure_change_mail_worker(context.application)
    proxy_keys = await get_change_mail_proxy_keys(user_id)
    batch_id = gen_order_id("CM")
    msg = await update.message.reply_text(
        f"<b>Đã nhận {len(parsed_items)} job add mail.</b>\n"
        f"{H_MONEY} Phí: <b>Miễn phí</b>\n"
        f"{H_WAIT} Đang đưa vào hàng chờ...",
        parse_mode=ParseMode.HTML
    )
    CHANGE_MAIL_BATCHES[batch_id] = {
        "batch_id": batch_id,
        "owner_id": user_id,
        "chat_id": update.effective_chat.id,
        "message_id": msg.message_id,
        "total": len(parsed_items),
        "done": 0,
        "progress_total": max(1, len(parsed_items) * CHANGE_MAIL_STAGE_COUNT),
        "progress_done": 0,
        "ok": 0,
        "fail": 0,
        "results": [],
        "events": [],
        "current": "Đang xếp hàng",
        "last_edit": 0,
        "free": is_free,
        "price_per_item": 0,
        "charged": 0,
        "use_proxy": bool(proxy_keys),
    }

    for index, item in enumerate(parsed_items, 1):
        await CHANGE_MAIL_QUEUE.put({
            "batch_id": batch_id,
            "index": index,
            "item": item,
            "user_id": user_id,
            "proxy_keys": proxy_keys,
        })

    await update_change_mail_batch_message(context, batch_id, force=True)
    if errors:
        preview = "\n".join(f"• <code>{html.escape(e)}</code>" for e in errors[:8])
        more = f"\n... và {len(errors) - 8} lỗi khác" if len(errors) > 8 else ""
        await update.message.reply_text(f"{H_WARN} Một số dòng bị bỏ qua:\n{preview}{more}", parse_mode=ParseMode.HTML)

    context.user_data.pop("awaiting_change_mail", None)
    return ConversationHandler.END

def change_mail_instruction_text() -> str:
    return (
        f"{H_NOTE} <b>ADD MAIL SHOPEE</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"{H_ARROW} Gửi một hoặc nhiều dòng theo format:\n"
        f"<code>TK|MK|SDT|SPC_F=...|mail@outlook.com</code>\n\n"
        f"{H_LINK} Hoặc nếu đã có session:\n"
        f"<code>SPC_ST=...|mail@outlook.com</code>\n\n"
        f"{H_BULB} Cũng có thể gửi file .txt hoặc block có dòng <code>📌 TÀI KHOẢN</code> và <code>📧 EMAIL & KHÔI PHỤC</code>.\n"
        f"{H_MONEY} Phí: <b>Miễn phí cho tất cả user</b>."
    )

async def change_mail_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw_text = update.message.text or ""
    payload_text = re.sub(r"^/(?:changemail|addmail)(?:@\w+)?\s*", "", raw_text, flags=re.I).strip()
    if payload_text and extract_change_mail_entries(payload_text):
        return await enqueue_change_mail_jobs(update, context, payload_text)

    await update.message.reply_text(
        change_mail_instruction_text(),
        parse_mode=ParseMode.HTML,
        reply_markup=change_mail_input_cancel_keyboard()
    )
    return States.ADMIN_CHANGE_MAIL_INPUT

async def change_mail_continue(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    await query.message.reply_text(
        change_mail_instruction_text(),
        parse_mode=ParseMode.HTML,
        reply_markup=change_mail_input_cancel_keyboard()
    )
    return States.ADMIN_CHANGE_MAIL_INPUT

async def change_mail_cancel_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    context.user_data.pop("awaiting_change_mail", None)
    await query.answer("Đã huỷ nhập add mail.", show_alert=False)
    try:
        await query.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await query.message.reply_text(f"{H_BAN} Đã huỷ nhập add mail.", parse_mode=ParseMode.HTML)
    return ConversationHandler.END

async def change_mail_process(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        raw_text = await read_change_mail_input(update, context)
    except ValueError as e:
        await update.message.reply_text(f"{H_WARN} {html.escape(str(e))}", parse_mode=ParseMode.HTML)
        return States.ADMIN_CHANGE_MAIL_INPUT
    return await enqueue_change_mail_jobs(update, context, raw_text)

async def change_mail_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = int(update.effective_user.id)
    active_batches = [
        b for b in CHANGE_MAIL_BATCHES.values()
        if int(b.get("done") or 0) < int(b.get("total") or 0)
        and (user_id in ADMIN_IDS or int(b.get("owner_id") or 0) == user_id)
    ]
    if not active_batches and CHANGE_MAIL_QUEUE.empty():
        await update.message.reply_text(f"{H_TICK} Hàng chờ change mail đang trống.", parse_mode=ParseMode.HTML)
        return
    text = [f"<b>TRẠNG THÁI ADD MAIL</b>", f"Đang chờ queue: <b>{CHANGE_MAIL_QUEUE.qsize()}</b> job"]
    for batch in active_batches[:8]:
        text.append(
            f"• <code>{html.escape(str(batch.get('batch_id')))}</code>: "
            f"{batch.get('done', 0)}/{batch.get('total', 0)} | OK {batch.get('ok', 0)} | Lỗi {batch.get('fail', 0)}"
        )
    await update.message.reply_text("\n".join(text), parse_mode=ParseMode.HTML)


# ==========================================================
# [13B] TIỆN ÍCH SHOPEE: ADD MAIL / ADD ĐỊA CHỈ / ADD GIỎ
# ==========================================================
def utility_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔐 Quét QR lấy SPC_ST", callback_data="util_qr_cookie")],
        [InlineKeyboardButton("📧 Add Mail", callback_data="util_add_mail")],
        [InlineKeyboardButton("📍 Add địa chỉ", callback_data="util_add_address")],
        [InlineKeyboardButton("🛒 Add giỏ hàng", callback_data="util_add_cart")],
    ])

async def utility_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        f"{H_GEAR} <b>TIỆN ÍCH SHOPEE</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"{H_NOTE} Chọn tác vụ muốn chạy"
    )
    if update.callback_query:
        query = update.callback_query
        await query.answer()
        await query.edit_message_text(text, reply_markup=utility_menu_keyboard(), parse_mode=ParseMode.HTML)
        return
    await update.message.reply_text(text, reply_markup=utility_menu_keyboard(), parse_mode=ParseMode.HTML)

def utility_input_cancel_keyboard(kind: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("✖️ Huỷ nhập", callback_data=f"util_cancel_{kind}")]])

async def utility_cancel_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer("Đã huỷ nhập tiện ích.", show_alert=False)
    try:
        await query.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await query.message.reply_text(f"{H_CROSS} Đã huỷ nhập tiện ích.", parse_mode=ParseMode.HTML)
    return ConversationHandler.END

def remember_utility_cleanup_msg(context: ContextTypes.DEFAULT_TYPE, msg_or_id: Any) -> None:
    message_id = msg_or_id if isinstance(msg_or_id, int) else getattr(msg_or_id, "message_id", None)
    if message_id:
        ids = context.user_data.setdefault("utility_cleanup_msgs", [])
        if message_id not in ids:
            ids.append(message_id)

async def cleanup_utility_messages(context: ContextTypes.DEFAULT_TYPE, chat_id: int, keep: Optional[List[int]] = None) -> None:
    keep_ids = set(keep or [])
    pending = context.user_data.get("utility_cleanup_msgs") or []
    context.user_data["utility_cleanup_msgs"] = [message_id for message_id in pending if message_id in keep_ids]
    for message_id in pending:
        if message_id in keep_ids:
            continue
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
        except Exception:
            pass

def utility_cart_items(context: ContextTypes.DEFAULT_TYPE) -> List[dict]:
    items = context.user_data.get("util_cart_items")
    return items if isinstance(items, list) else []

def current_utility_cart_index(context: ContextTypes.DEFAULT_TYPE) -> int:
    return max(0, int(context.user_data.get("util_cart_index") or 0))

def clean_shopee_utility_line(line: str) -> str:
    clean = re.sub(r'^\s*\d+[\).\-\s]+', '', str(line or '').strip())
    clean = clean.replace("SPC F=", "SPC_F=").replace("spc f=", "SPC_F=")
    clean = clean.replace("SPC ST=", "SPC_ST=").replace("spc st=", "SPC_ST=")
    clean = re.sub(r"\s+", " ", clean)
    return clean.strip()

def split_shopee_action_line(line: str) -> Tuple[str, List[str], str]:
    parts = [part.strip() for part in str(line or "").split("|")]
    token_index = next(
        (
            idx for idx, part in enumerate(parts)
            if re.search(r"SPC_ST=|SPC_F=|csrftoken=|SPC_SC_TK=", part, flags=re.I)
        ),
        -1
    )
    if token_index < 0:
        return "", [], "Thiếu SPC_ST hoặc SPC_F trong dòng"
    account_line = "|".join(part for part in parts[:token_index + 1] if part)
    tail = [part for part in parts[token_index + 1:]]
    if not account_line:
        return "", [], "Thiếu dữ liệu tài khoản/session"
    return account_line, tail, ""

def shopee_utility_account_label(account_line: str) -> str:
    parts = [part.strip() for part in str(account_line or "").split("|") if part.strip()]
    if not parts:
        return "Không rõ"
    if any("SPC_ST=" in part.upper() for part in parts):
        return short_spc_st(next((part for part in parts if "SPC_ST=" in part.upper()), parts[0]))
    phone = next((normalize_phone_digits(part) for part in parts if looks_like_vn_phone(part)), "")
    label = parts[0] if not parts[0].upper().startswith("SPC_") else "Cookie SPC_F"
    return f"{label}{' | ' + phone if phone else ''}"

def build_shopee_utility_payload_base(item: dict, update: Update) -> dict:
    payload = {
        "accountLine": item["accountLine"],
        "telegramId": WEBCHECK_SESSION_TELEGRAM_ID or str(update.effective_user.id),
        "telegramUsername": update.effective_user.username or "",
    }
    return payload

def parse_utility_account_input(text: str) -> Tuple[Optional[dict], str]:
    account_line, _, err = split_shopee_action_line(clean_shopee_utility_line(text))
    if err:
        return None, err
    return {
        "accountLine": account_line,
        "label": shopee_utility_account_label(account_line),
    }, ""

def utility_cart_quantity_keyboard(max_quantity: Optional[int] = None) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(str(qty), callback_data=f"ucq_{qty}")
        for qty in ORDER_QUICK_QTY_OPTIONS
        if qty <= ORDER_MAX_QTY_PER_ITEM and (max_quantity is None or qty <= max_quantity)
    ]
    rows = []
    if buttons:
        rows.append(buttons)
    rows.append([InlineKeyboardButton("Số khác", callback_data="ucq_other")])
    rows.append([InlineKeyboardButton("✖️ Huỷ", callback_data="util_cancel_cart")])
    return InlineKeyboardMarkup(rows)

def get_utility_cart_product(context: ContextTypes.DEFAULT_TYPE) -> Optional[dict]:
    product = context.user_data.get("util_cart_product")
    return product if isinstance(product, dict) else None

def clear_utility_data(context: ContextTypes.DEFAULT_TYPE) -> None:
    for key in (
        "utility_cleanup_msgs",
        "util_address",
        "util_address_select",
        "util_cart",
        "util_cart_items",
        "util_cart_index",
        "util_cart_results",
        "util_cart_product",
    ):
        context.user_data.pop(key, None)

async def utility_add_address_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    clear_utility_data(context)
    text = (
        f"{H_PIN} <b>ADD ĐỊA CHỈ SHOPEE</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"{H_ARROW} Nhập <b>cookie/session</b> hoặc bộ login:\n"
        f"<code>SPC_ST=...</code>\n"
        f"<code>TK|MK|SDT|SPC_F=...</code>"
    )
    if update.callback_query:
        query = update.callback_query
        await query.answer()
        await query.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=utility_input_cancel_keyboard("address"))
    else:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=utility_input_cancel_keyboard("address"))
    return States.UTIL_ADD_ADDRESS_INPUT

async def utility_add_address_account(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    item, err = parse_utility_account_input(update.message.text or "")
    if not item:
        await update.message.reply_text(f"{H_WARN} {html.escape(err)}. Vui lòng nhập lại session/account:", parse_mode=ParseMode.HTML)
        return States.UTIL_ADD_ADDRESS_INPUT
    context.user_data["util_address"] = item
    msg = await update.message.reply_text(
        f"{H_TICK} Đã nhận session: <code>{html.escape(item['label'])}</code>\n\n"
        f"{H_PIN} Tiếp tục chọn địa chỉ hành chính.",
        parse_mode=ParseMode.HTML
    )
    return await prompt_address_version(update, context, "util", msg)

async def utility_address_tinh(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg = await update.message.reply_text(
        f"{H_WARN} Không nhập tỉnh/phường xã thủ công. Hãy chọn bằng nút 2026 hoặc Cũ để tránh nhập sai danh mục.",
        parse_mode=ParseMode.HTML,
        reply_markup=utility_input_cancel_keyboard("address"),
    )
    return await prompt_address_version(update, context, "util", msg)

async def utility_address_xa(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg = await update.message.reply_text(
        f"{H_WARN} Không nhập phường/xã thủ công. Hãy chọn lại bằng danh mục 2026 hoặc Cũ.",
        parse_mode=ParseMode.HTML,
        reply_markup=utility_input_cancel_keyboard("address"),
    )
    return await prompt_address_version(update, context, "util", msg)

async def utility_address_duong(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    data = context.user_data.setdefault("util_address", {})
    data["duong"] = update.message.text.strip()
    suffix = data.get("address_suffix")
    if not suffix:
        suffix = ", ".join(part for part in [data.get("xa", ""), data.get("district", ""), data.get("tinh", "")] if part)
    data["address"] = f"{data.get('duong', '')}, {suffix}" if suffix else data.get("duong", "")
    await update.message.reply_text(
        f"{H_PIN} <i>Địa chỉ: {html.escape(data['address'])}</i>\n\n"
        f"{H_USER} Nhập <b>HỌ VÀ TÊN</b> người nhận hàng:",
        parse_mode=ParseMode.HTML,
        reply_markup=utility_input_cancel_keyboard("address")
    )
    return States.UTIL_ADDRESS_NAME

async def utility_address_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.setdefault("util_address", {})["name"] = update.message.text.strip()
    await update.message.reply_text(f"{H_CALL} Nhập <b>SỐ ĐIỆN THOẠI</b> người nhận:", parse_mode=ParseMode.HTML, reply_markup=utility_input_cancel_keyboard("address"))
    return States.UTIL_ADDRESS_PHONE

async def utility_address_phone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    data = context.user_data.get("util_address") or {}
    phone = normalize_phone_digits(update.message.text or "")
    if not looks_like_vn_phone(phone):
        await update.message.reply_text(f"{H_WARN} SĐT không hợp lệ. Vui lòng nhập lại:", parse_mode=ParseMode.HTML)
        return States.UTIL_ADDRESS_PHONE
    data["phone"] = phone
    progress = await update.message.reply_text(f"{H_WAIT} Đang add địa chỉ Shopee...", parse_mode=ParseMode.HTML)
    payload = build_shopee_utility_payload_base(data, update)
    payload.update({
        "name": data.get("name") or "Người nhận",
        "phone": phone,
        "address": data.get("address") or "",
        "detailAddress": data.get("duong") or "",
        "province": data.get("tinh") or "",
        "city": data.get("district") or "",
        "ward": data.get("api_ward") or data.get("xa") or "",
        "addressVersion": data.get("address_version") or "",
        "provinceCode": data.get("province_code") or "",
        "districtCode": data.get("district_code") or "",
        "wardCode": data.get("ward_code") or "",
        "note": "",
    })
    result = await call_webcheck_api("/shopee/address/add", payload, timeout=SHOPEE_UTILITY_API_TIMEOUT)
    if result.get("success"):
        parsed = result.get("parsed") or {}
        saved_admin = ", ".join(
            str(part or "")
            for part in [parsed.get("district"), parsed.get("city"), parsed.get("state")]
            if part
        )
        text = (
            f"{H_TICK} <b>ADD ĐỊA CHỈ THÀNH CÔNG</b>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"{H_USER} TK: <code>{html.escape(data.get('label') or '')}</code>\n"
            f"{H_PIN} Address ID: <code>{html.escape(str(result.get('address_id') or ''))}</code>\n"
            f"{H_USER} Tên lưu: <code>{html.escape(str(parsed.get('name') or data.get('name') or ''))}</code>\n"
            f"{H_CALL} SĐT lưu: <code>{html.escape(str(parsed.get('phone') or phone))}</code>\n"
            f"{H_PIN} Khu vực lưu: <code>{html.escape(saved_admin)}</code>\n"
            f"{H_NOTE} Địa chỉ: <i>{html.escape(data.get('address') or '')}</i>"
        )
    else:
        text = (
            f"{H_CROSS} <b>ADD ĐỊA CHỈ THẤT BẠI</b>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"{H_WARN} <code>{html.escape(str(result.get('error') or result.get('message') or 'Không add được địa chỉ'))}</code>"
        )
    clear_utility_data(context)
    await progress.edit_text(text, parse_mode=ParseMode.HTML)
    return ConversationHandler.END

async def utility_add_cart_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    clear_utility_data(context)
    text = (
        f"{H_CART} <b>ADD GIỎ HÀNG SHOPEE</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"{H_ARROW} Nhập <b>cookie/session</b> hoặc bộ login:\n"
        f"<code>SPC_ST=...</code>\n"
        f"<code>TK|MK|SDT|SPC_F=...</code>"
    )
    if update.callback_query:
        query = update.callback_query
        await query.answer()
        msg = await query.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=utility_input_cancel_keyboard("cart"))
    else:
        msg = await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=utility_input_cancel_keyboard("cart"))
    remember_utility_cleanup_msg(context, msg)
    return States.UTIL_ADD_CART_INPUT

async def utility_add_cart_account(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    remember_utility_cleanup_msg(context, update.message.message_id)
    item, err = parse_utility_account_input(update.message.text or "")
    if not item:
        await cleanup_utility_messages(context, update.effective_chat.id)
        msg = await update.effective_chat.send_message(f"{H_WARN} {html.escape(err)}. Vui lòng nhập lại session/account:", parse_mode=ParseMode.HTML)
        remember_utility_cleanup_msg(context, msg)
        return States.UTIL_ADD_CART_INPUT
    await cleanup_utility_messages(context, update.effective_chat.id)
    context.user_data["util_cart"] = item
    msg = await update.effective_chat.send_message(
        f"{H_TICK} Đã nhận session: <code>{html.escape(item['label'])}</code>\n\n"
        f"{H_LINK} Nhập <b>một hoặc nhiều link sản phẩm Shopee</b>.\n"
        f"Mỗi dòng một link, bot sẽ add lần lượt trong cùng form:",
        parse_mode=ParseMode.HTML,
        reply_markup=utility_input_cancel_keyboard("cart")
    )
    remember_utility_cleanup_msg(context, msg)
    return States.UTIL_CART_LINK

def format_utility_cart_results(cart: dict, results: List[dict]) -> str:
    total = len(context_items) if (context_items := cart.get("items")) else len(results)
    ok_count = sum(1 for item in results if item.get("success"))
    lines = [
        f"{H_TICK if ok_count == total and total else H_WARN} <b>ADD GIỎ HÀNG SHOPEE</b>",
        "━━━━━━━━━━━━━━━━━",
        f"{H_USER} TK: <code>{html.escape(cart.get('label') or '')}</code>",
        f"{H_CART} Đã xử lý: <b>{len(results)}/{total or len(results)}</b> | OK: <b>{ok_count}</b> | Lỗi: <b>{len(results) - ok_count}</b>",
        ""
    ]
    for idx, item in enumerate(results[-10:], 1):
        icon = H_TICK if item.get("success") else H_CROSS
        name = html.escape(str(item.get("name") or f"Link {item.get('index') or idx}"))
        variant = html.escape(str(item.get("variant") or "Mặc định"))
        qty = html.escape(str(item.get("quantity") or 1))
        note = html.escape(str(item.get("error") or item.get("message") or ""))[:180]
        note_line = f"\n{H_WARN} <code>{note}</code>" if note and not item.get("success") else ""
        lines.append(f"{icon} <b>{item.get('index') or idx}.</b> {name}\n{H_TAG} {variant} | {H_BOX} SL: <b>{qty}</b>{note_line}")
    return "\n".join(lines)

async def finish_utility_cart_flow(update: Update, context: ContextTypes.DEFAULT_TYPE, msg_ref=None) -> int:
    cart = context.user_data.get("util_cart") or {}
    results = context.user_data.get("util_cart_results") or []
    text = format_utility_cart_results(cart, results)
    keep_id = getattr(msg_ref, "message_id", None) if msg_ref and hasattr(msg_ref, "edit_text") else None
    if update.effective_chat:
        await cleanup_utility_messages(context, update.effective_chat.id, keep=[keep_id] if keep_id else None)
    clear_utility_data(context)
    try:
        if msg_ref and hasattr(msg_ref, "edit_text"):
            await msg_ref.edit_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        elif update.callback_query:
            await update.callback_query.edit_message_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        else:
            await update.effective_chat.send_message(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    except Exception:
        if update.effective_chat:
            await update.effective_chat.send_message(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    return ConversationHandler.END

async def start_utility_cart_current_product(update: Update, context: ContextTypes.DEFAULT_TYPE, msg_ref=None) -> int:
    cart = context.user_data.get("util_cart") or {}
    items = utility_cart_items(context)
    idx = current_utility_cart_index(context)
    cart["items"] = items
    if idx >= len(items):
        return await finish_utility_cart_flow(update, context, msg_ref)

    link = items[idx].get("link") or ""
    text = (
        f"{H_WAIT} Đang quét phân loại sản phẩm <b>{idx + 1}/{len(items)}</b>...\n"
        f"{H_LINK} <code>{html.escape(link[:160])}</code>"
    )
    if msg_ref and hasattr(msg_ref, "edit_text"):
        scan_msg = await msg_ref.edit_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    elif update.callback_query:
        scan_msg = await update.callback_query.message.reply_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    else:
        scan_msg = await update.effective_chat.send_message(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    remember_utility_cleanup_msg(context, scan_msg)

    ok, product_or_error = await fetch_order_product_from_link(update.effective_user.id, link, idx + 1)
    if not ok:
        context.user_data.setdefault("util_cart_results", []).append({
            "index": idx + 1,
            "success": False,
            "name": f"Link {idx + 1}",
            "quantity": 1,
            "error": str(product_or_error)
        })
        context.user_data["util_cart_index"] = idx + 1
        await scan_msg.edit_text(
            f"{H_WARN} Link {idx + 1}/{len(items)} không quét được phân loại, đã bỏ qua.\n"
            f"<code>{html.escape(str(product_or_error)[:180])}</code>",
            parse_mode=ParseMode.HTML
        )
        if current_utility_cart_index(context) < len(items):
            return await start_utility_cart_current_product(update, context, scan_msg)
        return await finish_utility_cart_flow(update, context, scan_msg)

    product = product_or_error
    product["selected_variant_choices"] = []
    product["utility_link_index"] = idx
    context.user_data["util_cart_product"] = product
    context.user_data.setdefault("util_cart", {})["productLink"] = product_display_url(product)
    await scan_msg.edit_text(
        f"{H_TICK} Đã quét xong phân loại <b>{idx + 1}/{len(items)}</b>.\n"
        f"{H_CART} SP: <b>{html.escape(str(product.get('product_name') or product.get('name') or 'Sản phẩm'))}</b>",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True
    )
    return await prompt_utility_cart_variant_step(update, context, scan_msg)

async def utility_add_cart_link(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    remember_utility_cleanup_msg(context, update.message.message_id)
    raw_text = update.message.text.strip()
    links = extract_shopee_product_links(raw_text)
    if not links:
        await cleanup_utility_messages(context, update.effective_chat.id)
        msg = await update.effective_chat.send_message(f"{H_WARN} Vui lòng gửi ít nhất 1 link Shopee hợp lệ:", parse_mode=ParseMode.HTML)
        remember_utility_cleanup_msg(context, msg)
        return States.UTIL_CART_LINK

    await cleanup_utility_messages(context, update.effective_chat.id)
    context.user_data["util_cart_items"] = [{"link": link} for link in links]
    context.user_data["util_cart_index"] = 0
    context.user_data["util_cart_results"] = []
    return await start_utility_cart_current_product(update, context)

async def prompt_utility_cart_variant_step(update: Update, context: ContextTypes.DEFAULT_TYPE, msg_ref=None) -> int:
    product = get_utility_cart_product(context)
    if not product:
        await (msg_ref or update.effective_message).reply_text(f"{H_WARN} Phiên add giỏ đã hết hạn. Vui lòng bắt đầu lại.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    step = len(product.get("selected_variant_choices") or [])
    options = product_variant_options(product, step)
    if not options:
        if product.get("variants") and not product_has_available_variants(product):
            item_index = int(product.get("utility_link_index") or current_utility_cart_index(context))
            context.user_data.setdefault("util_cart_results", []).append({
                "index": item_index + 1,
                "success": False,
                "name": str(product.get("product_name") or product.get("name") or f"Link {item_index + 1}"),
                "quantity": 1,
                "error": "Tất cả phân loại đã hết hàng",
            })
            context.user_data["util_cart_index"] = item_index + 1
            if current_utility_cart_index(context) < len(utility_cart_items(context)):
                return await start_utility_cart_current_product(update, context, msg_ref)
            return await finish_utility_cart_flow(update, context, msg_ref)
        apply_selected_product_variant(product, find_selected_variant(product))
        return await prompt_utility_cart_quantity(update, context, msg_ref)

    selected_text = selected_variant_label(product)
    selected_line = f"\n{H_TAG} Đã chọn: <b>{html.escape(selected_text)}</b>" if selected_text else ""
    group_name = html.escape(current_variant_group_name(product, step))
    text = (
        f"{H_TAG} <b>CHỌN PHÂN LOẠI SẢN PHẨM</b>\n"
        f"{H_CART} SP: <b>{html.escape(str(product.get('product_name') or product.get('name') or 'Sản phẩm'))}</b>{selected_line}\n\n"
        f"{H_ARROW} Chọn <b>{group_name}</b>:"
    )
    rows = option_button_rows(
        options,
        f"uv_{step}",
        button_labels=product_variant_button_labels(product, step, options),
    )
    if step > 0:
        rows.append([InlineKeyboardButton("Chọn lại bước trước", callback_data="uv_back")])
    rows.append([InlineKeyboardButton("✖️ Huỷ", callback_data="util_cancel_cart")])
    markup = InlineKeyboardMarkup(rows)
    if msg_ref and hasattr(msg_ref, "edit_text"):
        msg = await msg_ref.edit_text(text, reply_markup=markup, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    elif update.callback_query:
        msg = await update.callback_query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    else:
        msg = await update.effective_chat.send_message(text, reply_markup=markup, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    remember_utility_cleanup_msg(context, msg)
    return States.UTIL_CART_VARIANT

async def utility_cart_variant_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    data = query.data or ""
    product = get_utility_cart_product(context)
    if not product:
        await query.answer("Phiên add giỏ đã hết hạn.", show_alert=True)
        return ConversationHandler.END
    if data == "uv_back":
        selected = product.get("selected_variant_choices") or []
        if selected:
            product["selected_variant_choices"] = selected[:-1]
        await query.answer()
        return await prompt_utility_cart_variant_step(update, context)

    parts = data.split("_")
    if len(parts) != 3:
        await query.answer("Nút phân loại không hợp lệ.", show_alert=True)
        return States.UTIL_CART_VARIANT
    try:
        step = int(parts[1])
        option_idx = int(parts[2])
    except ValueError:
        await query.answer("Nút phân loại không hợp lệ.", show_alert=True)
        return States.UTIL_CART_VARIANT
    selected = product.get("selected_variant_choices") or []
    if step != len(selected):
        await query.answer("Lựa chọn này đã cũ, vui lòng bấm lại.", show_alert=True)
        return States.UTIL_CART_VARIANT
    options = product_variant_options(product, step)
    if option_idx < 0 or option_idx >= len(options):
        await query.answer("Phân loại không còn hợp lệ.", show_alert=True)
        return States.UTIL_CART_VARIANT
    selected.append(options[option_idx])
    product["selected_variant_choices"] = selected
    matches = product_variant_matches(product, selected)
    if not matches:
        product["selected_variant_choices"] = selected[:-1]
        await query.answer("Không tìm thấy phân loại khớp.", show_alert=True)
        return States.UTIL_CART_VARIANT
    await query.answer()
    if product_variant_options(product, len(selected)):
        return await prompt_utility_cart_variant_step(update, context)
    apply_selected_product_variant(product, find_selected_variant(product))
    return await prompt_utility_cart_quantity(update, context)

async def utility_cart_variant_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    product = get_utility_cart_product(context)
    if not product:
        await update.message.reply_text(f"{H_WARN} Phiên add giỏ đã hết hạn. Vui lòng bắt đầu lại.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    remember_utility_cleanup_msg(context, update.message.message_id)
    model_name = update.message.text.strip()
    if product.get("variants"):
        matched_variant = find_product_variant_by_text(product, model_name)
        if matched_variant and variant_is_available(matched_variant):
            apply_selected_product_variant(product, matched_variant)
            await cleanup_utility_messages(context, update.effective_chat.id)
            return await prompt_utility_cart_quantity(update, context)
        warning = "Phân loại này đã hết hàng." if matched_variant else "Vui lòng chọn phân loại còn hàng bằng các nút."
        warning_msg = await update.message.reply_text(f"{H_WARN} {warning}", parse_mode=ParseMode.HTML)
        return await prompt_utility_cart_variant_step(update, context, warning_msg)
    product["selected_model_name"] = model_name
    product["selected_model_id"] = None
    product["selected_model_index"] = 0
    await cleanup_utility_messages(context, update.effective_chat.id)
    return await prompt_utility_cart_quantity(update, context)

async def prompt_utility_cart_quantity(update: Update, context: ContextTypes.DEFAULT_TYPE, msg_ref=None) -> int:
    product = get_utility_cart_product(context)
    if not product:
        await (msg_ref or update.effective_message).reply_text(f"{H_WARN} Phiên add giỏ đã hết hạn. Vui lòng bắt đầu lại.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    text = (
        f"{H_TICK} <b>Đã chọn phân loại</b>\n"
        f"{H_CART} SP: <b>{html.escape(str(product.get('product_name') or product.get('name') or 'Sản phẩm'))}</b>\n"
        f"{H_TAG} Loại: <b>{html.escape(str(product.get('selected_model_name') or selected_variant_label(product) or 'Mặc định'))}</b>"
        f"{product_pricing_text(product, 1, include_cod=False)}\n\n"
        f"{H_ARROW} Chọn <b>số lượng</b> hoặc bấm <b>Số khác</b> để tự nhập:"
    )
    selected_stock = product.get("selected_stock")
    if msg_ref and hasattr(msg_ref, "edit_text"):
        msg = await msg_ref.edit_text(text, reply_markup=utility_cart_quantity_keyboard(selected_stock), parse_mode=ParseMode.HTML)
    elif update.callback_query:
        msg = await update.callback_query.edit_message_text(text, reply_markup=utility_cart_quantity_keyboard(selected_stock), parse_mode=ParseMode.HTML)
    else:
        msg = await update.effective_chat.send_message(text, reply_markup=utility_cart_quantity_keyboard(selected_stock), parse_mode=ParseMode.HTML)
    remember_utility_cleanup_msg(context, msg)
    return States.UTIL_CART_QTY

async def utility_cart_quantity_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    data = query.data or ""
    if data == "ucq_other":
        await query.answer()
        msg = await query.edit_message_text(
            f"{H_BOX} Nhập <b>số lượng</b> bằng số từ <b>1</b> đến <b>{ORDER_MAX_QTY_PER_ITEM}</b>:",
            reply_markup=utility_input_cancel_keyboard("cart"),
            parse_mode=ParseMode.HTML
        )
        remember_utility_cleanup_msg(context, msg)
        return States.UTIL_CART_QTY
    try:
        quantity = int(data.split("_", 1)[1])
        if quantity < 1 or quantity > ORDER_MAX_QTY_PER_ITEM:
            raise ValueError
    except Exception:
        await query.answer("Số lượng không hợp lệ.", show_alert=True)
        return States.UTIL_CART_QTY
    await query.answer(f"Đã chọn {quantity}")
    return await execute_utility_add_cart(update, context, quantity)

async def utility_cart_quantity_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    remember_utility_cleanup_msg(context, update.message.message_id)
    try:
        quantity = int((update.message.text or "").strip())
        if quantity < 1 or quantity > ORDER_MAX_QTY_PER_ITEM:
            raise ValueError
    except ValueError:
        await cleanup_utility_messages(context, update.effective_chat.id)
        msg = await update.effective_chat.send_message(f"{H_WARN} Số lượng không hợp lệ. Vui lòng nhập từ 1 đến {ORDER_MAX_QTY_PER_ITEM}:", parse_mode=ParseMode.HTML)
        remember_utility_cleanup_msg(context, msg)
        return States.UTIL_CART_QTY
    await cleanup_utility_messages(context, update.effective_chat.id)
    return await execute_utility_add_cart(update, context, quantity)

async def execute_utility_add_cart(update: Update, context: ContextTypes.DEFAULT_TYPE, quantity: int) -> int:
    cart = context.user_data.get("util_cart") or {}
    product = get_utility_cart_product(context) or {}
    msg_ref = update.callback_query.message if update.callback_query else update.message
    item_index = int(product.get("utility_link_index") if product.get("utility_link_index") is not None else current_utility_cart_index(context))
    variant_label = str(product.get("selected_model_name") or selected_variant_label(product) or "Mặc định")
    product_name = str(product.get("product_name") or product.get("name") or "Sản phẩm")
    selected_stock = product.get("selected_stock")
    if selected_stock is not None and quantity > int(selected_stock):
        await msg_ref.reply_text(
            f"{H_WARN} Phân loại này chỉ còn <b>{int(selected_stock):,}</b> sản phẩm. Vui lòng chọn số lượng nhỏ hơn:",
            parse_mode=ParseMode.HTML,
        )
        return States.UTIL_CART_QTY
    locked_text = (
        f"{H_TICK} <b>Đã nhập sản phẩm {item_index + 1}/{max(1, len(utility_cart_items(context)))}</b>\n"
        f"{H_CART} SP: <b>{html.escape(product_name)}</b>\n"
        f"{H_TAG} Phân loại: <b>{html.escape(variant_label)}</b>\n"
        f"{H_BOX} Số lượng: <b>{quantity}</b>"
        f"{product_pricing_text(product, quantity, include_cod=False)}"
    )
    if update.callback_query:
        try:
            await update.callback_query.edit_message_text(locked_text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        except Exception:
            pass
    progress_text = f"{H_WAIT} Đang add sản phẩm <b>{item_index + 1}/{max(1, len(utility_cart_items(context)))}</b> vào giỏ Shopee..."
    if update.callback_query:
        progress = await msg_ref.reply_text(progress_text, parse_mode=ParseMode.HTML)
    else:
        progress = await update.effective_chat.send_message(progress_text, parse_mode=ParseMode.HTML)
    remember_utility_cleanup_msg(context, progress)
    payload = build_shopee_utility_payload_base(cart, update)
    payload.update({
        "productLink": product_display_url(product) or cart.get("productLink") or "",
        "quantity": quantity,
    })
    model_id = str(product.get("selected_model_id") or "").strip()
    if model_id:
        payload["modelId"] = model_id
    elif product.get("selected_model_index") is not None:
        payload["variantIndex"] = int(product.get("selected_model_index") or 0) + 1
    elif product.get("selected_model_name"):
        payload["variant"] = product.get("selected_model_name")

    result = await call_webcheck_api("/shopee/cart/add", payload, timeout=SHOPEE_UTILITY_API_TIMEOUT)
    selected = (result.get("selected_variant") or {}) if isinstance(result, dict) else {}
    product_result = (result.get("product") or {}) if isinstance(result, dict) else {}
    if result.get("success"):
        context.user_data.setdefault("util_cart_results", []).append({
            "index": item_index + 1,
            "success": True,
            "name": str(product_result.get("name") or product.get("product_name") or product.get("name") or "Sản phẩm"),
            "variant": str(selected.get("name") or product.get("selected_model_name") or "Mặc định"),
            "quantity": quantity,
            "message": "Đã thêm vào giỏ"
        })
    else:
        context.user_data.setdefault("util_cart_results", []).append({
            "index": item_index + 1,
            "success": False,
            "name": product_name,
            "variant": variant_label,
            "quantity": quantity,
            "error": str(result.get("error") or result.get("message") or "Không add được giỏ hàng")
        })

    context.user_data["util_cart_index"] = item_index + 1
    if current_utility_cart_index(context) < len(utility_cart_items(context)):
        await progress.edit_text(
            f"{H_TICK if result.get('success') else H_WARN} Đã xử lý sản phẩm <b>{item_index + 1}/{len(utility_cart_items(context))}</b>.\n"
            f"{H_WAIT} Tiếp tục sản phẩm kế tiếp...",
            parse_mode=ParseMode.HTML
        )
        return await start_utility_cart_current_product(update, context, progress)

    if update.effective_chat:
        await cleanup_utility_messages(context, update.effective_chat.id, keep=[progress.message_id])
    await progress.edit_text(format_utility_cart_results(cart, context.user_data.get("util_cart_results") or []), parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    clear_utility_data(context)
    return ConversationHandler.END


# ==========================================================
# [14] AUTO APPROVE CHAT JOIN (TUT) VÀ FIX DATABASE
# ==========================================================
async def auto_approve_tut_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    request = update.chat_join_request
    user_id = request.from_user.id

    has_bought = await orders_col.find_one({"user_id": user_id, "status": OrderStatus.COMPLETED, "type": ProductType.TUT})

    if has_bought:
        try:
            await request.approve()
            await context.bot.send_message(user_id, f"{H_TICK} Đã tự động duyệt bạn vào kênh Tutorial!")
        except Exception as e:
            logger.error(f"Lỗi duyệt join request: {e}")

async def fix_database_accounts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user.id not in ADMIN_IDS: return
    msg = await update.message.reply_text(f"{H_WAIT} Đang tiến hành quét và sửa lỗi định dạng toàn bộ kho Tài khoản...", parse_mode=ParseMode.HTML)

    accounts = await accounts_col.find({}).to_list(None)
    updated = 0

    for acc in accounts:
        raw_data = acc.get('data', '') or acc.get('acc_data', '')
        if raw_data:
            acc_data, email_data, clean_line = split_account_email_data(raw_data)
            update_doc = {"acc_data": acc_data, "email_data": email_data, "data": clean_line}
            if acc.get("acc_data") != acc_data or acc.get("email_data") != email_data or acc.get("data") != clean_line:
                await accounts_col.update_one({"_id": acc["_id"]}, {"$set": update_doc})
                updated += 1

    await msg.edit_text(f"{H_TICK} <b>HOÀN TẤT CẬP NHẬT DATABASE!</b>\nĐã nhận diện và bóc tách thành công: <b>{updated}</b> accounts.", parse_mode=ParseMode.HTML)

# ==========================================================
# [15] AUTO BANK, AUTO CHECK & MAIN
# ==========================================================
async def unified_text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    if not message or not getattr(message, "text", None):
        return
    text_raw = message.text.strip()
    if not text_raw:
        return
    text_upper = text_raw.upper()

    if update.effective_chat and update.effective_chat.type == 'private' and context.user_data.get('temp_note_order_id'):
        order_id = context.user_data.pop('temp_note_order_id')
        note = html.escape(text_raw)
        await orders_col.update_one({"order_id": order_id}, {"$set": {"note": note}})
        await message.reply_text(f"{H_TICK} Đã lưu ghi chú: <b>{note}</b> cho mã <code>{order_id}</code>", parse_mode=ParseMode.HTML)
        return

    all_tracking_codes = extract_tracking_codes(text_upper, limit=100)
    if all_tracking_codes:
        codes = all_tracking_codes[:DIRECT_TRACKING_BATCH_MAX]
        if len(codes) == 1:
            code = codes[0]
            carrier = detect_carrier(code)
            msg = await message.reply_text(f"{H_WAIT} Đang tra cứu lộ trình cho mã <code>{code}</code>...", parse_mode=ParseMode.HTML)
            data = await fetch_direct_tracking_result(code)
            if not data.get('history'):
                await msg.edit_text(format_tracking_lookup_failure(code, data), parse_mode=ParseMode.HTML)
                return
            text_out, kb = format_direct_tracking(
                data['history'],
                code,
                carrier,
                is_expanded=True,
                owner_id=update.effective_user.id,
            )
            await msg.edit_text(text_out, reply_markup=kb, parse_mode=ParseMode.HTML)
            return

        msg = await message.reply_text(
            f"{H_WAIT} Đang tra cứu trạng thái mới nhất của <b>{len(codes)}</b> mã vận đơn...",
            parse_mode=ParseMode.HTML,
        )
        results = await fetch_direct_tracking_batch(codes)
        token = create_direct_tracking_batch_session(
            update.effective_user.id,
            codes,
            results,
            ignored_count=max(0, len(all_tracking_codes) - len(codes)),
        )
        text_out, kb = format_direct_tracking_batch(token)
        await msg.edit_text(text_out, reply_markup=kb, parse_mode=ParseMode.HTML)
        return

    lookup_targets = extract_shopee_lookup_targets(text_raw)
    if lookup_targets:
        if update.message is None:
            return
        await auto_check_sdt_message(update, context, lookup_targets)
        return

async def get_bank_http_client() -> httpx.AsyncClient:
    """Shared httpx client for the bank-polling job so we don't open a new TLS
    connection (and its handshake cost) every interval."""
    global BANK_HTTP_CLIENT
    if BANK_HTTP_CLIENT is None or BANK_HTTP_CLIENT.is_closed:
        BANK_HTTP_CLIENT = httpx.AsyncClient(timeout=8.0)
    return BANK_HTTP_CLIENT

async def check_bank_transactions(context: ContextTypes.DEFAULT_TYPE):
    if not BANK_TOKEN: return
    url = f"https://thueapibank.vn/historyapibidvv2/{BANK_TOKEN}"
    try:
        # Reuse one shared client (avoids a fresh TLS handshake every 5s) and keep
        # the request timeout BELOW the job interval so slow bank responses cannot
        # pile up overlapping jobs that compete with command handlers.
        client = await get_bank_http_client()
        response = await client.get(url, timeout=8.0)
        if response.status_code == 200:
            data = response.json()
            if data.get('status') == 'success' and 'transactions' in data:
                incoming = [tx for tx in data['transactions'] if tx.get('type') == 'IN']
                if incoming:
                    # Fetch pending orders ONCE instead of inside the per-tx loop (no N+1).
                    pending_orders = await orders_col.find({"status": OrderStatus.WAIT_BILL}).to_list(None)
                    for tx in incoming:
                        tx_id = str(tx.get('transactionID', ''))
                        if not tx_id or tx_id == 'None' or await processed_tx_col.find_one({"_id": tx_id}): continue

                        await processed_tx_col.insert_one({"_id": tx_id, "processed_at": datetime.now(VN_TZ)})
                        amount_in = int(float(tx.get('amount', 0)))
                        desc = str(tx.get('description', '')).upper()

                        for order in pending_orders:
                            order_code = order['order_id'].upper()
                            if order_code in desc:
                                if order['type'] == ProductType.TOPUP or amount_in >= order['price']:
                                    for j_name in [f"remind_3m_{order_code}", f"remind_8m_{order_code}", f"cancel_{order_code}"]:
                                        for job in context.job_queue.get_jobs_by_name(j_name): job.schedule_removal()

                                    asyncio.create_task(process_successful_payment(context, order, amount_in))

                                    user_mention = f"<a href='tg://user?id={order['user_id']}'>{order['user_name']}</a>"
                                    admin_msg = f"⚡️ <b>[AUTO BANK] ĐÃ DUYỆT ĐƠN</b>\nKhách {user_mention} vừa chuyển {amount_in:,}đ cho đơn <code>{order_code}</code>."
                                    for admin_id in ADMIN_IDS:
                                        asyncio.create_task(send_user_notification(context, admin_id, admin_msg))
                                else:
                                    admin_msg = f"{H_WARN} <b>[AUTO BANK LỖI] CHUYỂN THIẾU TIỀN</b>\nĐơn <code>{order_code}</code> giá {order['price']:,}đ nhưng khách chỉ chuyển {amount_in:,}đ. Vui lòng xử lý tay!"
                                    for admin_id in ADMIN_IDS:
                                        asyncio.create_task(send_user_notification(context, admin_id, admin_msg))
                                break
    except Exception as e: logger.error(f"Lỗi khi check Bank API: {e}")

async def main_async():
    loop = asyncio.get_running_loop()
    loop.set_default_executor(
        ThreadPoolExecutor(max_workers=BOT_PARALLEL_WORKERS, thread_name_prefix="bot-worker")
    )
    PORT = int(os.environ.get('PORT', 8443))
    HOST = os.environ.get("HOST", "0.0.0.0")
    RENDER_URL = os.environ.get('RENDER_EXTERNAL_URL')

    web_app = web.Application()
    async def ping_handler(request): return web.Response(text="Bot is running fine! direct-web-fast-20260531", status=200)
    web_app.router.add_route('*', '/', ping_handler)
    web_app.router.add_route('*', '/ping', ping_handler)

    app = None
    HAS_DB = bool(MONGO_URI or (SUPABASE_URL and SUPABASE_KEY))
    if BOT_TOKEN and HAS_DB:
        try:
            # update_interval batches persistence flushes (default flushes very
            # often). A larger interval means fewer synchronous pickle.dump calls
            # on the event-loop thread -> fewer periodic stalls across all commands.
            try:
                persistence = PicklePersistence(
                    filepath=BOT_STATE_FILE,
                    update_interval=float(os.getenv("BOT_PERSISTENCE_INTERVAL", "120")),
                )
            except TypeError:
                persistence = PicklePersistence(filepath=BOT_STATE_FILE)
            builder = Application.builder().token(BOT_TOKEN).persistence(persistence).post_init(bot_post_init)
            if BOT_CONCURRENT_UPDATES > 1:
                try:
                    builder = builder.concurrent_updates(BOT_CONCURRENT_UPDATES)
                except AttributeError:
                    logger.warning("Phiên bản python-telegram-bot hiện tại chưa hỗ trợ concurrent_updates.")
            app = builder.build()

            app.add_handler(TypeHandler(Update, global_ban_check), group=-1)
            app.add_handler(MessageHandler(filters.ALL, track_groups), group=-2)
            app.add_handler(TypeHandler(Update, change_mail_auto_cancel_on_new_action), group=-3)

            app.add_handler(ChatJoinRequestHandler(auto_approve_tut_channel))
            app.add_handler(CommandHandler("fixdb", fix_database_accounts))
            app.add_handler(CommandHandler("changemail_status", change_mail_status))
            app.add_handler(CommandHandler("cancel_addmail", cancel_addmail_command))
            app.add_handler(CommandHandler("proxy", show_kiot_proxy_menu))
            app.add_handler(CommandHandler(["check_sdt", "checksdt", "sdt", "check_mail", "checkmail", "mail", "email"], check_sdt_command))

            app.job_queue.run_repeating(check_bank_transactions, interval=10, first=5)
            app.job_queue.run_repeating(auto_update_spx_orders, interval=60, first=10)
            app.job_queue.run_repeating(cleanup_spx_logs_job, interval=max(60, SPX_LOGS_CLEANUP_INTERVAL), first=20)
            app.add_handler(CommandHandler("start", start))
            app.add_handler(CommandHandler("app", open_mini_app))
            app.add_handler(MessageHandler(filters.Regex("^(👤 Trải nghiệm User|👑 Quay lại Admin)$"), switch_mode))
            app.add_handler(MessageHandler(filters.Regex(r"Đặt đơn mới"), hien_thi_san_pham))
            app.add_handler(MessageHandler(filters.Regex(r"Các sản phẩm khác"), hien_thi_san_pham_khac))
            app.add_handler(MessageHandler(filters.Regex(r"Thông tin tài khoản"), thong_tin_tai_khoan))
            app.add_handler(MessageHandler(filters.Regex(r"(Tắt TB Lộ Trình|Bật TB Lộ Trình)"), toggle_notification))
            app.add_handler(MessageHandler(filters.Regex(r"Xem Đơn \(Mini App\)"), open_mini_app))
            app.add_handler(MessageHandler(filters.Regex(r"(Đơn hàng của tôi|Quản lý đơn hàng)"), xem_don_hang))
            app.add_handler(CallbackQueryHandler(handle_order_filter, pattern="^filter_(with|without)_code_"))
            app.add_handler(MessageHandler(filters.Regex(r"Đơn hoàn thành"), xem_don_hoan_thanh))
            app.add_handler(MessageHandler(filters.Regex(r"Thống kê doanh thu"), thong_ke_doanh_thu))
            app.add_handler(MessageHandler(filters.Regex(r"Quản lý sản phẩm"), ql_san_pham_menu))
            app.add_handler(MessageHandler(filters.Regex(r"Cập nhật Lộ trình"), admin_force_update_all_spx))
            app.add_handler(MessageHandler(filters.Regex(r"Hỗ trợ"), ho_tro))
            app.add_handler(MessageHandler(filters.Regex(r"^🔑 Proxy Kiot$"), show_kiot_proxy_menu))
            app.add_handler(MessageHandler(filters.Regex(r"^🧰 Tiện ích$"), utility_menu))
            app.add_handler(CallbackQueryHandler(utility_menu, pattern="^util_menu$"))
            app.add_handler(CallbackQueryHandler(shopee_cookie_qr_start, pattern="^util_qr_cookie$"))
            app.add_handler(CallbackQueryHandler(shopee_qr_check_callback, pattern="^shopee_qr_check_"))
            app.add_handler(CallbackQueryHandler(shopee_qr_cancel_callback, pattern="^shopee_qr_cancel_"))

            app.add_handler(ConversationHandler(
                entry_points=[
                    CommandHandler(["changemail", "addmail"], change_mail_start),
                    CallbackQueryHandler(change_mail_continue, pattern="^(change_mail_continue|util_add_mail)$"),
                    MessageHandler(filters.Regex(r"^📧 (?:Change Mail|Add Mail)$"), change_mail_start)
                ],
                states={
                    States.ADMIN_CHANGE_MAIL_INPUT: [
                        CallbackQueryHandler(change_mail_cancel_input, pattern="^change_mail_cancel_input$"),
                        MessageHandler(TEXT_FILTER | filters.Document.FileExtension("txt"), change_mail_process)
                    ]
                },
                fallbacks=[
                    CallbackQueryHandler(change_mail_cancel_input, pattern="^change_mail_cancel_input$"),
                    MessageHandler(filters.Regex(r"^📧 (?:Change Mail|Add Mail)$"), change_mail_start),
                    CommandHandler(["changemail", "addmail"], change_mail_start),
                    CommandHandler('cancel', cancel_action),
                    CommandHandler('start', start),
                    MessageHandler(filters.COMMAND, cancel_and_warn),
                    MessageHandler(MENU_FILTER, cancel_and_warn)
                ],
                name="admin_change_mail_conv",
                persistent=True,
                allow_reentry=True
            ))
            app.add_handler(CallbackQueryHandler(change_mail_cancel_callback, pattern=r"^change_mail_cancel_"))

            app.add_handler(ConversationHandler(
                entry_points=[
                    CallbackQueryHandler(utility_add_address_start, pattern="^util_add_address$"),
                    CommandHandler(["addaddress", "adddiachi"], utility_add_address_start),
                ],
                states={
                    States.UTIL_ADD_ADDRESS_INPUT: [
                        CallbackQueryHandler(utility_cancel_input, pattern="^util_cancel_address$"),
                        MessageHandler(TEXT_FILTER, utility_add_address_account)
                    ],
                    States.UTIL_ADDRESS_TINH: [
                        CallbackQueryHandler(utility_address_select_callback, pattern="^addr_util_"),
                        MessageHandler(TEXT_FILTER, utility_address_tinh)
                    ],
                    States.UTIL_ADDRESS_XA: [MessageHandler(TEXT_FILTER, utility_address_xa)],
                    States.UTIL_ADDRESS_DUONG: [
                        CallbackQueryHandler(utility_address_select_callback, pattern="^addr_util_"),
                        MessageHandler(TEXT_FILTER, utility_address_duong)
                    ],
                    States.UTIL_ADDRESS_NAME: [MessageHandler(TEXT_FILTER, utility_address_name)],
                    States.UTIL_ADDRESS_PHONE: [MessageHandler(TEXT_FILTER, utility_address_phone)]
                },
                fallbacks=[
                    CallbackQueryHandler(utility_cancel_input, pattern="^util_cancel_address$"),
                    CommandHandler('cancel', cancel_action),
                    CommandHandler('start', start),
                    MessageHandler(MENU_FILTER, cancel_and_warn)
                ],
                name="utility_add_address_conv",
                persistent=True,
                allow_reentry=True
            ))

            app.add_handler(ConversationHandler(
                entry_points=[
                    CallbackQueryHandler(utility_add_cart_start, pattern="^util_add_cart$"),
                    CommandHandler(["addcart", "addgio"], utility_add_cart_start),
                ],
                states={
                    States.UTIL_ADD_CART_INPUT: [
                        CallbackQueryHandler(utility_cancel_input, pattern="^util_cancel_cart$"),
                        MessageHandler(TEXT_FILTER, utility_add_cart_account)
                    ],
                    States.UTIL_CART_LINK: [MessageHandler(TEXT_FILTER, utility_add_cart_link)],
                    States.UTIL_CART_VARIANT: [
                        CallbackQueryHandler(utility_cancel_input, pattern="^util_cancel_cart$"),
                        CallbackQueryHandler(utility_cart_variant_callback, pattern="^uv_"),
                        MessageHandler(TEXT_FILTER, utility_cart_variant_text)
                    ],
                    States.UTIL_CART_QTY: [
                        CallbackQueryHandler(utility_cancel_input, pattern="^util_cancel_cart$"),
                        CallbackQueryHandler(utility_cart_quantity_callback, pattern="^ucq_"),
                        MessageHandler(TEXT_FILTER, utility_cart_quantity_text)
                    ]
                },
                fallbacks=[
                    CallbackQueryHandler(utility_cancel_input, pattern="^util_cancel_cart$"),
                    CommandHandler('cancel', cancel_action),
                    CommandHandler('start', start),
                    MessageHandler(MENU_FILTER, cancel_and_warn)
                ],
                name="utility_add_cart_conv",
                persistent=True,
                allow_reentry=True
            ))

            app.add_handler(ConversationHandler(
                entry_points=[CallbackQueryHandler(proxy_add_start, pattern="^proxy_add$")],
                states={States.ADMIN_PROXY_KEY_INPUT: [MessageHandler(TEXT_FILTER, proxy_add_process)]},
                fallbacks=[CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="admin_proxy_key_conv",
                persistent=True,
                allow_reentry=True
            ))
            app.add_handler(CallbackQueryHandler(proxy_callback, pattern=r"^proxy_(refresh|back|delete_menu|delete_\d+|new_menu|new_\d+|out_menu|out_\d+)$"))

            app.add_handler(ConversationHandler(
                entry_points=[MessageHandler(filters.Regex(r"^🔎 Tìm tài khoản$"), admin_search_account_start)],
                states={States.ADMIN_SEARCH_ACCOUNT: [MessageHandler(TEXT_FILTER, admin_search_account_process)]},
                fallbacks=[CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="admin_search_account_conv",
                persistent=True,
                allow_reentry=True
            ))
            app.add_handler(CallbackQueryHandler(handle_pagination, pattern="^(page_|noop_)"))
            app.add_handler(CallbackQueryHandler(admin_approve_order, pattern="^admin_approve_"))
            app.add_handler(CallbackQueryHandler(xoa_san_pham, pattern="^admin_del_"))
            app.add_handler(CallbackQueryHandler(force_update_tracking_btn, pattern="^force_update_tracking_"))
            app.add_handler(CallbackQueryHandler(direct_tracking_callback, pattern="^dt_"))
            app.add_handler(CallbackQueryHandler(direct_tracking_batch_callback, pattern="^dtm_"))
            app.add_handler(CallbackQueryHandler(product_sales_callback, pattern="^(sales_recent_|products_other_back_)"))

            app.add_handler(ConversationHandler(
                entry_points=[MessageHandler(filters.Regex("^💳 Nạp tiền$"), nap_tien_start)],
                states={States.NHAP_TIEN_NAP: [MessageHandler(TEXT_FILTER, nap_tien_process)]},
                fallbacks=[CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="nap_tien_conv", persistent=True, allow_reentry=True
            ))

            app.add_handler(ConversationHandler(
                entry_points=[
                    MessageHandler(filters.Regex("^📦 Kiểm tra mã VĐ riêng$"), user_tracking_start),
                    CommandHandler('start', user_tracking_start, filters=filters.Regex(r'^/start track_'))
                ],
                states={
                    States.USER_NHAP_MA_TRACKING: [
                        CallbackQueryHandler(user_tracking_menu_callback, pattern="^user_track_"),
                        MessageHandler(TEXT_FILTER, user_tracking_nhap_ma)
                    ],
                    States.USER_NHAP_GHI_CHU_TRACKING: [
                        MessageHandler(TEXT_FILTER, user_tracking_nhap_ghi_chu),
                        CallbackQueryHandler(user_tracking_skip_ghi_chu, pattern="^skip_user_tracking_note$")
                    ],
                },
                fallbacks=[CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="user_tracking_conv", persistent=True, allow_reentry=True
            ))

            app.add_handler(ConversationHandler(
                entry_points=[MessageHandler(filters.Regex("^🚫 Ban User$"), ban_user_start)],
                states={States.NHAP_USERNAME_BAN: [MessageHandler(TEXT_FILTER, ban_user_process)]},
                fallbacks=[CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="ban_user_conv", persistent=True, allow_reentry=True
            ))

            app.add_handler(ConversationHandler(
                entry_points=[MessageHandler(filters.Regex(r"Cập nhật địa chỉ giao hàng"), cap_nhat_dia_chi_start)],
                states={
                    States.CHON_DON_CAP_NHAT: [CallbackQueryHandler(chon_don_cap_nhat, pattern="^(updaddr_|cancel_updaddr)")],
                    States.UPD_TINH: [MessageHandler(TEXT_FILTER, upd_nhan_tinh)],
                    States.UPD_XA: [MessageHandler(TEXT_FILTER, upd_nhan_xa)],
                    States.UPD_DUONG: [MessageHandler(TEXT_FILTER, upd_nhan_duong)],
                },
                fallbacks=[CallbackQueryHandler(cancel_action, pattern="^cancel_updaddr$"), CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="update_address_conv", persistent=True, allow_reentry=True
            ))

            app.add_handler(ConversationHandler(
                entry_points=[CallbackQueryHandler(user_list_cancel_start, pattern="^user_list_cancel_btn_")],
                states={States.USER_CANCEL_STT: [MessageHandler(TEXT_FILTER, user_list_cancel_process)]},
                fallbacks=[CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="user_list_cancel_conv", persistent=True, allow_reentry=True
            ))

            app.add_handler(ConversationHandler(
                entry_points=[CallbackQueryHandler(admin_list_cancel_start, pattern="^admin_list_cancel_btn$")],
                states={
                    States.ADMIN_CANCEL_ID: [MessageHandler(TEXT_FILTER, admin_list_cancel_id)],
                    States.ADMIN_CANCEL_REASON: [CallbackQueryHandler(admin_list_cancel_reason, pattern="^admin_list_reject_noreason$"), MessageHandler(TEXT_FILTER, admin_list_cancel_reason)]
                },
                fallbacks=[CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="admin_list_cancel_conv", persistent=True, allow_reentry=True
            ))

            app.add_handler(ConversationHandler(
                entry_points=[CallbackQueryHandler(chon_ma, pattern="^buy_")],
                states={
                    States.CHON_SL_ACC: [MessageHandler(TEXT_FILTER, nhan_so_luong_acc)],
                    States.CHON_LINK: [MessageHandler(TEXT_FILTER, nhan_link)],
                    States.CHON_PHAN_LOAI: [
                        CallbackQueryHandler(chon_phan_loai_callback, pattern="^ov_"),
                        MessageHandler(TEXT_FILTER, nhan_phan_loai_san_pham)
                    ],
                    States.CHON_SO_LUONG: [
                        CallbackQueryHandler(chon_so_luong_callback, pattern="^oq_"),
                        MessageHandler(TEXT_FILTER, nhan_so_luong_san_pham)
                    ],
                    States.CHON_THEM_LINK: [
                        CallbackQueryHandler(order_more_link_callback, pattern="^order_more_(yes|no)$"),
                        MessageHandler(TEXT_FILTER, nhan_them_link_san_pham)
                    ],
                    States.CHON_TINH: [
                        CallbackQueryHandler(order_address_select_callback, pattern="^addr_order_"),
                        MessageHandler(TEXT_FILTER, nhan_tinh)
                    ],
                    States.CHON_XA: [MessageHandler(TEXT_FILTER, nhan_xa)],
                    States.CHON_DUONG: [
                        CallbackQueryHandler(order_address_select_callback, pattern="^addr_order_"),
                        MessageHandler(TEXT_FILTER, nhan_duong)
                    ],
                    States.CHON_GHI_CHU: [MessageHandler(TEXT_FILTER, nhan_ghi_chu)],
                    States.CHON_TEN_NGUOI_NHAN: [MessageHandler(TEXT_FILTER, nhan_ten_nguoi_nhan)],
                    States.CHON_SDT: [MessageHandler(TEXT_FILTER, nhan_sdt)],
                    States.CHON_THANH_TOAN: [
                        CallbackQueryHandler(xu_ly_thanh_toan_qr, pattern="^qr_pay_"),
                        CallbackQueryHandler(xu_ly_thanh_toan_sodu, pattern="^bal_pay_")
                    ],
                    States.GUI_BILL: [MessageHandler(filters.PHOTO | TEXT_FILTER, nhan_bill)],
                },
                fallbacks=[CallbackQueryHandler(cancel_action, pattern="^cancel_order_"), CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="order_conv", persistent=True, allow_reentry=True
            ))

            app.add_handler(ConversationHandler(
                entry_points=[
                    CallbackQueryHandler(them_sp_start, pattern="^admin_add_product$"),
                    CallbackQueryHandler(nhap_acc_start, pattern="^admin_import_acc$"),
                    CallbackQueryHandler(edit_sp_start, pattern="^admin_edit_product$"),
                    CallbackQueryHandler(edit_discount_start, pattern="^admin_edit_discount$"),
                ],
                states={
                    States.ADMIN_CHON_LOAI_SP: [CallbackQueryHandler(them_sp_chon_loai, pattern="^addtype_")],
                    States.NHAP_TEN_SP: [MessageHandler(TEXT_FILTER, them_sp_ten)],
                    States.NHAP_GIA_SP: [MessageHandler(TEXT_FILTER, them_sp_gia)],
                    States.NHAP_GIAM_GIA_SP: [MessageHandler(TEXT_FILTER, them_sp_giam_gia)],
                    States.ADMIN_NHAP_TUT_LINK: [MessageHandler(TEXT_FILTER, them_sp_tut_link)],
                    States.NHAP_BUY_NOTE: [
                        CallbackQueryHandler(them_sp_buy_note, pattern="^skip_buy_note$"),
                        MessageHandler(TEXT_FILTER, them_sp_buy_note)
                    ],
                    States.EDIT_CHON_LOAI: [CallbackQueryHandler(edit_sp_chon_loai, pattern="^(edittype_|cancel_edit)")],
                    States.EDIT_CHON_SP: [CallbackQueryHandler(edit_sp_chon_sp, pattern="^(editsp_|cancel_edit)")],
                    States.EDIT_NHAP_NOTE: [
                        CallbackQueryHandler(edit_sp_nhap_note, pattern="^(skip_edit_note|cancel_edit)$"),
                        MessageHandler(TEXT_FILTER, edit_sp_nhap_note)
                    ],
                    States.EDIT_NHAP_GIA: [
                        CallbackQueryHandler(edit_sp_nhap_gia, pattern="^(skip_edit_price|cancel_edit)$"),
                        MessageHandler(TEXT_FILTER, edit_sp_nhap_gia)
                    ],
                    States.EDIT_DISCOUNT_CHON_SP: [
                        CallbackQueryHandler(edit_discount_choose_product, pattern="^(editdiscount_|cancel_edit_discount)")
                    ],
                    States.EDIT_DISCOUNT_NHAP: [MessageHandler(TEXT_FILTER, edit_discount_input)],
                    States.ADMIN_CHON_SP_NHAP_ACC: [CallbackQueryHandler(nhap_acc_chon_sp, pattern="^selacc_")],
                    States.ADMIN_NHAP_LIST_ACC: [
                        MessageHandler(filters.TEXT | filters.Document.FileExtension("txt"), nhap_acc_process),
                        CallbackQueryHandler(cancel_action, pattern="^cancel_import_acc$")
                    ]
                },
                fallbacks=[CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="admin_add_product_conv", persistent=True, allow_reentry=True
            ))

            app.add_handler(ConversationHandler(
                entry_points=[MessageHandler(filters.Regex("^📢 Gửi thông báo"), broadcast_start)],
                states={States.BROADCAST_MSG: [MessageHandler(TEXT_FILTER, broadcast_send)]},
                fallbacks=[CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="broadcast_conv", persistent=True, allow_reentry=True
            ))

            app.add_handler(ConversationHandler(
                entry_points=[
                    MessageHandler(filters.Regex(r"Nhập Mã Vận Đơn"), update_tracking_start),
                    CallbackQueryHandler(admin_reject_start, pattern="^admin_reject_start_")
                ],
                states={
                    States.NHAP_MA_DON: [MessageHandler(TEXT_FILTER, nhan_ma_don_tracking)],
                    States.NHAP_LO_TRINH: [
                        CallbackQueryHandler(admin_ask_advance_payment, pattern="^admin_process_link_"),
                        CallbackQueryHandler(nhan_trang_thai_tracking, pattern="^track_"),
                        CallbackQueryHandler(admin_reject_start, pattern="^admin_reject_btn$")
                    ],
                    States.NHAP_TIEN_TRUOC: [
                        CallbackQueryHandler(admin_process_advance_payment, pattern="^skip_payment$"),
                        MessageHandler(TEXT_FILTER, admin_process_advance_payment)
                    ],
                    States.NHAP_MA_SPX: [
                        CallbackQueryHandler(admin_process_spx, pattern="^skip_tracking$"),
                        MessageHandler(TEXT_FILTER, admin_process_spx)
                    ],
                    States.NHAP_LY_DO_HUY: [
                        CallbackQueryHandler(admin_process_reject_reason, pattern="^admin_reject_noreason$"),
                        MessageHandler(TEXT_FILTER, admin_process_reject_reason)
                    ]
                },
                fallbacks=[CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="admin_manage_conv", persistent=True, allow_reentry=True
            ))

            app.add_handler(ConversationHandler(
                entry_points=[MessageHandler(filters.Regex("^🔎 Lọc số Shopee$"), loc_so_start)],
                states={States.LOC_SO_NHAP_SO: [MessageHandler(TEXT_FILTER, loc_so_process)]},
                fallbacks=[CommandHandler('cancel', cancel_action), CommandHandler('start', start), MessageHandler(MENU_FILTER, cancel_and_warn)],
                name="loc_so_conv", persistent=True, allow_reentry=True
            ))

            app.add_handler(CallbackQueryHandler(skip_note_callback, pattern="^skip_note_"))
            app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & ~MENU_FILTER, unified_text_handler))

            if RENDER_URL:
                render_url_clean = RENDER_URL.rstrip('/')
                tg_webhook_url = f"{render_url_clean}/{BOT_TOKEN}"

                async def telegram_handler(request):
                    await app.update_queue.put(Update.de_json(data=await request.json(), bot=app.bot))
                    return web.Response()

                web_app.router.add_post(f'/{BOT_TOKEN}', telegram_handler)

        except Exception as e:
            logger.error(f"🔥 LỖI KHỞI ĐỘNG BOT TELEGRAM: {e}")
    else:
        missing_env = []
        if not BOT_TOKEN:
            missing_env.append("BOT_TOKEN")
        if not (MONGO_URI or (SUPABASE_URL and SUPABASE_KEY)):
            missing_env.append("MONGO_URI hoặc (SUPABASE_URL và SUPABASE_KEY)")
        logger.error("Thiếu env bắt buộc nên Telegram bot chưa khởi động: %s", ", ".join(missing_env))

    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, HOST, PORT)
    await site.start()
    logger.info(f"🌐 [SUCCESS] Đã mở HTTP health server tại {HOST}:{PORT}")

    if app:
        await app.initialize()
        await bot_post_init(app)
        await app.start()
        if RENDER_URL:
            await app.bot.set_webhook(url=tg_webhook_url, drop_pending_updates=False)
            logger.info(f"🚀 Chạy Bot (Webhook) tại: {tg_webhook_url}")
        else:
            logger.info("🚀 Chạy Bot (Polling) dưới Local...")
            await app.updater.start_polling(drop_pending_updates=False)

    stop_signal = asyncio.Event()
    try: await stop_signal.wait()
    finally:
        if SHOPEE_CHECK_WORKER:
            await SHOPEE_CHECK_WORKER.close(kill=True)
        await runner.cleanup()
        if app:
            await app.stop()
            await app.shutdown()
        await close_tracking_http_clients()

def _worker_write(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()

_INLINE_WORKER_REQUEST_SEMAPHORE: Optional[asyncio.Semaphore] = None
_INLINE_WORKER_WRITE_LOCK: Optional[asyncio.Lock] = None

def get_inline_worker_request_semaphore() -> asyncio.Semaphore:
    global _INLINE_WORKER_REQUEST_SEMAPHORE
    if _INLINE_WORKER_REQUEST_SEMAPHORE is None:
        _INLINE_WORKER_REQUEST_SEMAPHORE = asyncio.Semaphore(SHOPEE_WORKER_CONCURRENCY)
    return _INLINE_WORKER_REQUEST_SEMAPHORE

def get_inline_worker_write_lock() -> asyncio.Lock:
    global _INLINE_WORKER_WRITE_LOCK
    if _INLINE_WORKER_WRITE_LOCK is None:
        _INLINE_WORKER_WRITE_LOCK = asyncio.Lock()
    return _INLINE_WORKER_WRITE_LOCK

async def _worker_write_async(payload: Dict[str, Any]) -> None:
    async with get_inline_worker_write_lock():
        _worker_write(payload)

async def _worker_cookie_resolver(cookie: str) -> str:
    return cookie

async def handle_shopee_check_worker_request(req: Dict[str, Any]) -> dict:
    req_id = req.get("id")
    op = str(req.get("op") or "").strip().lower()
    cookie = str(req.get("cookie") or "")
    chrome_path = str(req.get("chrome_path") or "")
    proxy_raw = str(req.get("proxy") or req.get("proxy_raw") or "")
    fast_status = bool(req.get("fast_status"))

    try:
        if op == "ping":
            return {"id": req_id, "ok": True, "ready": is_shopee_browser_check_ready()}
        if op == "close":
            _load_shopee_pc_module(force_retry=True)
            if _close_shopee_pc:
                await _close_shopee_pc()
            return {"id": req_id, "ok": True, "ready": False}
        if not cookie:
            return {"id": req_id, "ok": False, "success": False, "error": "missing_cookie", "ready": False}
        if op in {"warmup", "hydrate", "check"} and not _load_shopee_pc_module(force_retry=True):
            return {
                "id": req_id,
                "ok": False,
                "success": False,
                "error": f"missing_module:{_CHECK_PC_IMPORT_ERROR}",
                "ready": False,
            }
        if op == "warmup":
            if not _warmup_shopee_pc:
                return {"id": req_id, "ok": False, "success": False, "error": f"missing_warmup:{_CHECK_PC_IMPORT_ERROR}", "ready": False}
            ok = await _warmup_shopee_pc(lambda: _worker_cookie_resolver(cookie), chrome_path=chrome_path, headless=True, proxy_raw=proxy_raw)
            return {"id": req_id, "ok": bool(ok), "ready": is_shopee_browser_check_ready()}
        if op == "hydrate":
            if not _hydrate_shopee_pc_cookie:
                return {"id": req_id, "ok": False, "success": False, "error": f"missing_hydrate:{_CHECK_PC_IMPORT_ERROR}", "ready": is_shopee_browser_check_ready()}
            cookie_string = await _hydrate_shopee_pc_cookie(lambda: _worker_cookie_resolver(cookie), chrome_path=chrome_path, headless=True, proxy_raw=proxy_raw)
            return {
                "id": req_id,
                "ok": bool(cookie_string),
                "success": bool(cookie_string),
                "cookie_string": cookie_string,
                "cookie_keys": shopee_cookie_keys(cookie_string),
                "ready": is_shopee_browser_check_ready(),
            }
        if op == "check":
            target = str(req.get("target") or "").strip()
            if not target:
                return {"id": req_id, "ok": False, "success": False, "error": "missing_target", "ready": is_shopee_browser_check_ready()}
            if not _shopee_pc_check:
                return {"id": req_id, "ok": False, "success": False, "error": f"missing_check:{_CHECK_PC_IMPORT_ERROR}", "ready": False}
            data = await _shopee_pc_check(
                target,
                lambda: _worker_cookie_resolver(cookie),
                chrome_path=chrome_path,
                headless=True,
                looks_phone_fn=looks_like_vn_phone,
                looks_email_fn=looks_like_email,
                allow_browser_fallback=True,
                fast_status=fast_status,
                proxy_raw=proxy_raw,
            )
            data["id"] = req_id
            data["ready"] = is_shopee_browser_check_ready()
            return data
        return {"id": req_id, "ok": False, "success": False, "error": f"unknown_op:{op}", "ready": is_shopee_browser_check_ready()}
    except Exception as exc:
        logger.exception("Shopee check worker request lỗi")
        return {"id": req_id, "ok": False, "success": False, "error": str(exc)[:300], "ready": is_shopee_browser_check_ready()}

async def dispatch_shopee_check_worker_request(req: Dict[str, Any]) -> None:
    async with get_inline_worker_request_semaphore():
        response = await handle_shopee_check_worker_request(req)
    await _worker_write_async(response)

async def shopee_check_worker_main() -> None:
    pending: set[asyncio.Task] = set()
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            break
        try:
            req = json.loads(line)
        except Exception as exc:
            await _worker_write_async({"id": None, "ok": False, "success": False, "error": f"bad_json:{exc}"})
            continue
        task = asyncio.create_task(dispatch_shopee_check_worker_request(req))
        pending.add(task)
        task.add_done_callback(pending.discard)
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

if __name__ == '__main__':
    if os.getenv("SHOPEE_USE_NEST_ASYNCIO", "").lower() in {"1", "true", "yes"}:
        nest_asyncio.apply()
    if "--shopee-check-worker" in sys.argv:
        asyncio.run(shopee_check_worker_main())
    else:
        asyncio.run(main_async())
