#!/usr/bin/env python3
from __future__ import annotations

import importlib
import os
import shutil
import sys

from dotenv import load_dotenv


BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def clean_path(value: str) -> str:
    return os.path.expandvars(os.path.expanduser(str(value or "").strip().strip('"')))


def find_browser() -> str:
    candidates = [
        os.getenv("SHOPEE_CHROME_PATH", ""),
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
    ]
    for candidate in candidates:
        path = clean_path(candidate)
        if path and os.path.exists(path):
            return path
    for binary in ("chrome", "chrome.exe", "msedge", "msedge.exe", "brave", "brave.exe", "chromium", "chromium.exe"):
        found = shutil.which(binary)
        if found:
            return found
    return ""


def main() -> int:
    load_dotenv(os.path.join(BASE_DIR, ".env"))

    print(f"Python: {sys.version.split()[0]}")
    if sys.version_info < (3, 11):
        print("ERROR: Python 3.11+ is required.")
        return 1

    required_any = {
        "ADMIN_ID or ADMIN_IDS": ("ADMIN_ID", "ADMIN_IDS"),
    }
    required = ("BOT_TOKEN", "MONGO_URI", "BANK_TOKEN", "MAIN_ADMIN_ID", "WEBCHECK_API_BASE")

    missing = [name for name in required if not os.getenv(name)]
    for label, names in required_any.items():
        if not any(os.getenv(name) for name in names):
            missing.append(label)
    if missing:
        print("ERROR: Missing env: " + ", ".join(missing))
        return 1

    mongo_uri = os.getenv("MONGO_URI", "")
    if not mongo_uri.startswith(("mongodb://", "mongodb+srv://")):
        print("ERROR: MONGO_URI must start with mongodb:// or mongodb+srv://")
        return 1

    imports = {
        "aiohttp": "aiohttp",
        "certifi": "certifi",
        "dnspython": "dns.resolver",
        "httpx": "httpx",
        "motor": "motor.motor_asyncio",
        "playwright": "playwright.async_api",
        "python-dotenv": "dotenv",
        "python-telegram-bot": "telegram",
    }
    failed = []
    for label, module_name in imports.items():
        try:
            importlib.import_module(module_name)
        except Exception as exc:
            failed.append(f"{label} ({exc})")
    if failed:
        print("ERROR: Missing/broken packages: " + "; ".join(failed))
        return 1

    browser_path = find_browser()
    if browser_path:
        print(f"Browser: {browser_path}")
    else:
        print("Browser: system Chrome/Edge not found; Playwright bundled Chromium will be used.")

    print("Local environment check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
