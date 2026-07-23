# -*- coding: utf-8 -*-
"""Shopee account check through one persistent Playwright page.

The browser is opened once per cookie/proxy session and reused for later phone,
username, and email checks. The account-check flow mirrors lol.py and returns
one result directly without result cache or a second full-data pass.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Tuple

from playwright.async_api import async_playwright, Browser, BrowserContext, Page

logger = logging.getLogger(__name__)

EMAIL_METHOD_IDS = {4, 12}
SUPPORT_LOGIN_METHODS = [1, 2, 4, 5, 7, 9, 11, 12, 13, 14]
BROWSER_NAV_TIMEOUT_MS = int(float(os.getenv("SHOPEE_BROWSER_NAV_TIMEOUT", "0")) * 1000)
BROWSER_LAUNCH_TIMEOUT_MS = int(float(os.getenv("SHOPEE_BROWSER_LAUNCH_TIMEOUT", "10.0")) * 1000)
BROWSER_SETTLE_TIMEOUT = float(os.getenv("SHOPEE_BROWSER_SETTLE_TIMEOUT", "0"))
BROWSER_SETTLE_POLL = float(os.getenv("SHOPEE_BROWSER_SETTLE_POLL", "0.15"))
BROWSER_PROXY = os.getenv("SHOPEE_CHECK_BROWSER_PROXY", "").strip()
BROWSER_PAGE_CONCURRENCY = max(
    1,
    min(4, int(os.getenv("SHOPEE_BROWSER_PAGE_CONCURRENCY", "2" if os.name == "nt" else "3"))),
)
BROWSER_RESTART_COOLDOWN = max(0.5, float(os.getenv("SHOPEE_BROWSER_RESTART_COOLDOWN", "3.0")))
ACCOUNT_CHECK_MAX_ATTEMPTS = max(1, min(4, int(os.getenv("SHOPEE_ACCOUNT_CHECK_MAX_ATTEMPTS", "3"))))
ACCOUNT_CHECK_RETRY_DELAY = max(0.05, min(2.0, float(os.getenv("SHOPEE_ACCOUNT_CHECK_RETRY_DELAY", "0.35"))))
ACCOUNT_CHECK_RETRY_ERRORS = {"10002", "90309999"}
ACCOUNT_FETCH_TIMEOUT_MS = max(2000, min(20000, int(float(os.getenv("SHOPEE_ACCOUNT_FETCH_TIMEOUT", "7")) * 1000)))


FETCH_JS = """async (params) => {
    const csrf = document.cookie.split('; ').find(r => r.startsWith('csrftoken='));
    const token = csrf ? decodeURIComponent(csrf.split('=').slice(1).join('=')) : '';

    const body1 = {
        username: params.username || '',
        phone: params.phone || '',
        email: params.email || '',
        scenario: 3,
        client_type: 1,
        support_login_methods: [1, 2, 4, 5, 7, 9, 11, 12, 13, 14]
    };

    async function parseJson(response) {
        const text = await response.text();
        try {
            const data = text ? JSON.parse(text) : {};
            data.http_status = response.status;
            return data;
        } catch (error) {
            return {
                error: 'non_json',
                error_msg: text.slice(0, 180) || String(error?.message || error),
                http_status: response.status
            };
        }
    }

    async function requestJson(url, options) {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), params.fetch_timeout_ms || 7000);
        try {
            const response = await fetch(url, { ...options, signal: controller.signal });
            return await parseJson(response);
        } catch (error) {
            return {
                error: error?.name === 'AbortError' ? 'fetch_timeout' : 'fetch_error',
                error_msg: String(error?.message || error).slice(0, 180),
                http_status: 0
            };
        } finally {
            clearTimeout(timeout);
        }
    }

    async function step2(nonce, apiSource, withRn) {
        const headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'X-Csrftoken': token,
            'x-api-source': apiSource,
            'x-shopee-language': 'vi',
            'x-requested-with': withRn ? 'com.shopee.vn' : 'XMLHttpRequest',
            'af-ac-enc-dat': 'null'
        };
        return await requestJson('https://shopee.vn/api/v4/account/get_user_login_methods', {
            method: 'POST',
            headers,
            credentials: 'include',
            body: JSON.stringify({
                acct_nonce: nonce,
                support_login_methods: [1, 2, 4, 5, 7, 9, 11, 12, 13, 14],
                client_info: {
                    device_model: 'SM-G991B',
                    client_type: 1,
                    os_version: '13',
                    device_fingerprint: ''
                }
            })
        });
    }

    const h1 = {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'X-Csrftoken': token,
        'x-api-source': 'pc',
        'x-shopee-language': 'vi',
        'x-requested-with': 'XMLHttpRequest',
        'af-ac-enc-dat': 'null'
    };

    const d1 = await requestJson('https://shopee.vn/api/v4/account/basic/check_account_exist', {
        method: 'POST',
        headers: h1,
        credentials: 'include',
        body: JSON.stringify(body1)
    });

    let d2 = null;
    if (d1?.data?.acct_nonce) {
        const nonce = d1.data.acct_nonce;
        d2 = await step2(nonce, 'pc', false);

        const det = d2?.data || {};
        const emailEmpty = !(det.masked_email && String(det.masked_email).trim().length > 2);
        const d1EmailEmpty = !(d1.data.masked_email && String(d1.data.masked_email).trim().length > 2);
        const methods = det.login_methods || [];
        const mayHaveEmail = methods.some(m => [4, 12].includes(m));

        if (emailEmpty && d1EmailEmpty && mayHaveEmail) {
            const d2rn = await step2(nonce, 'rn', true);
            if (d2rn?.error === 0) {
                const rnEmail = d2rn?.data?.masked_email;
                if (rnEmail && String(rnEmail).trim().length > 2) {
                    d2 = d2rn;
                }
            }
        }
    }

    function emailStillEmpty() {
        const det = d2?.data || {};
        const e2 = (det.masked_email || '').trim();
        const e1 = (d1.data?.masked_email || '').trim();
        return (!e2 || e2.length <= 3) && (!e1 || e1.length <= 3);
    }

    let d1s1 = null;
    if (d1?.data?.exist && emailStillEmpty()) {
        d1s1 = await requestJson('https://shopee.vn/api/v4/account/basic/check_account_exist', {
            method: 'POST',
            headers: h1,
            credentials: 'include',
            body: JSON.stringify({ ...body1, scenario: 1 })
        });
    }

    return { step1: d1, step2: d2, step1_scenario1: d1s1 };
}"""


STEALTH_INIT_JS = """
(() => {
  try {
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    Object.defineProperty(navigator, 'languages', { get: () => ['vi-VN', 'vi', 'en-US', 'en'] });
    Object.defineProperty(navigator, 'plugins', {
      get: () => [1, 2, 3, 4, 5].map(i => ({ name: 'Plugin ' + i, filename: 'p' + i }))
    });
    window.chrome = window.chrome || { runtime: {}, app: {}, csi: () => {}, loadTimes: () => {} };
  } catch (e) {}
})();
"""


def _parse_proxy(raw: str) -> Dict[str, str]:
    raw = str(raw or "").strip()
    if not raw:
        return {}
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urllib.parse.urlparse(raw)
    if not parsed.hostname:
        return {}
    server = f"{parsed.scheme}://{parsed.hostname}"
    if parsed.port:
        server += f":{parsed.port}"
    proxy: Dict[str, str] = {"server": server}
    if parsed.username:
        proxy["username"] = urllib.parse.unquote(parsed.username)
    if parsed.password:
        proxy["password"] = urllib.parse.unquote(parsed.password)
    return proxy


def parse_cookies(raw: str) -> dict:
    out = {}
    for part in str(raw or "").split(";"):
        part = part.strip()
        if part and "=" in part:
            key, value = part.split("=", 1)
            out[key.strip()] = value.strip()
    return out


def serialize_cookies(cookies: dict) -> str:
    return "; ".join(f"{key}={value}" for key, value in cookies.items() if key and value is not None)


def build_cookie(raw: str) -> Tuple[str, str]:
    cookie_map = parse_cookies(raw)
    if not cookie_map:
        return "", ""
    csrf_token = str(cookie_map.get("csrftoken") or "").strip()
    if not csrf_token:
        csrf_token = secrets.token_hex(16)
        cookie_map["csrftoken"] = csrf_token
    cookie_map.setdefault("language", "vi")
    return serialize_cookies(cookie_map), csrf_token


def _cookie_value(cookie: str, name: str) -> str:
    name_lower = name.lower()
    for key, value in parse_cookies(cookie).items():
        if key.lower() == name_lower:
            return value
    return ""


def sanitize_error(value: Any) -> str:
    text = str(value or "")
    text = re.sub(r"((?:https?|socks[45])://)([^:@/\s]+):([^@/\s]+)@", r"\1***:***@", text, flags=re.I)
    text = re.sub(r"\b(SPC_[A-Z0-9_]*|csrftoken|SPC_ST|SPC_F)=([^;\s]+)", r"\1=***", text, flags=re.I)
    return text


def api_error_code(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    try:
        return str(int(text))
    except (TypeError, ValueError):
        return text


def account_check_error_message(response: dict) -> str:
    message = str(response.get("error_msg") or "").strip()
    if message:
        return message
    code = api_error_code(response.get("error"))
    attempts = int(response.get("playwright_attempt_count") or 1)
    if code == "10002":
        return f"Shopee tạm từ chối request (10002) sau {attempts} lần thử"
    if code == "90309999":
        return f"Shopee tạm chặn request (90309999) sau {attempts} lần thử"
    return code or "playwright_pc"


def is_placeholder_mask(s: str) -> bool:
    s = (s or "").strip()
    return s in ("***", "**", "*") or (len(s) <= 4 and "*" in s and "@" not in s)


def pick_mask(*values) -> str:
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if len(text) > 2:
            return text
    return ""


def better_mask(current: str, candidate: str) -> str:
    current_text = (current or "").strip()
    candidate_text = (candidate or "").strip()
    if not candidate_text:
        return current_text
    if not current_text:
        return candidate_text
    if is_placeholder_mask(current_text) and not is_placeholder_mask(candidate_text):
        return candidate_text
    if is_placeholder_mask(candidate_text) and not is_placeholder_mask(current_text):
        return current_text
    if "@" in candidate_text and "@" not in current_text:
        return candidate_text
    if len(candidate_text) > len(current_text):
        return candidate_text
    return current_text


def find_masked_email_deep(obj, depth=0) -> str:
    if depth > 12 or obj is None:
        return ""
    if isinstance(obj, str):
        text = obj.strip()
        if "@" in text and ("*" in text or "." in text) and len(text) >= 6:
            return text
        return ""
    if isinstance(obj, dict):
        for key in ("masked_email", "email", "email_mask", "maskedEmail"):
            if key in obj:
                got = pick_mask(obj[key]) or find_masked_email_deep(obj[key], depth + 1)
                if got:
                    return got
        for value in obj.values():
            got = find_masked_email_deep(value, depth + 1)
            if got:
                return got
    elif isinstance(obj, list):
        for item in obj:
            got = find_masked_email_deep(item, depth + 1)
            if got:
                return got
    return ""


def extract_contacts(d1: dict, d2: Optional[dict], d1_s1: Optional[dict] = None) -> Tuple[str, str, list]:
    data = d1.get("data") if "data" in d1 else d1
    if not isinstance(data, dict):
        data = {}
    user = data.get("user") or {}

    phone = pick_mask(
        data.get("masked_phone"),
        data.get("phone"),
        user.get("masked_phone"),
        user.get("phone"),
    )
    email = pick_mask(
        data.get("masked_email"),
        data.get("email"),
        user.get("masked_email"),
        user.get("email"),
    )

    methods = []
    if d2:
        details = d2.get("data") or {}
        if isinstance(details, dict):
            phone = better_mask(phone, pick_mask(details.get("masked_phone"), details.get("phone")))
            email = better_mask(email, pick_mask(details.get("masked_email"), details.get("email")))
            methods = details.get("login_methods") or []
            if not email or is_placeholder_mask(email):
                email = better_mask(email, find_masked_email_deep(details))

    if not email or is_placeholder_mask(email):
        email = better_mask(email, find_masked_email_deep(data) or find_masked_email_deep(d1))

    if d1_s1 and d1_s1.get("error") == 0:
        s1 = d1_s1.get("data") or {}
        email = better_mask(email, pick_mask(s1.get("masked_email")))
        scenario_phone = pick_mask(s1.get("masked_phone"))
        if scenario_phone:
            phone = better_mask(phone, scenario_phone) if phone else scenario_phone

    return phone, email, methods if isinstance(methods, list) else []


def mask_username(username: str) -> str:
    username = str(username or "")
    if not username or len(username) < 2:
        return username
    return username[0] + "*****" + username[-1]


def check_recoverable(status, masked_phone, masked_email, portrait, d2_error) -> bool:
    has_contact = pick_mask(masked_phone) or pick_mask(masked_email)
    if status == 1:
        return bool(has_contact)
    if status == 2 and has_contact:
        return True
    if status == 2 and portrait and has_contact:
        return True
    if status == 2 and d2_error in (0, 3) and has_contact:
        return True
    return False


def normalize_input(inp: str) -> dict:
    text = str(inp or "").strip()
    base = {
        "username": "",
        "phone": "",
        "email": "",
        "scenario": 3,
        "client_type": 1,
        "support_login_methods": SUPPORT_LOGIN_METHODS,
        "fetch_timeout_ms": ACCOUNT_FETCH_TIMEOUT_MS,
    }
    if "@" in text:
        base["email"] = text
        return base
    if text.isdigit():
        base["phone"] = "84" + text[1:] if text.startswith("0") else text
        return base
    base["username"] = text
    return base


def browser_target_closed_error(error: Any) -> bool:
    return bool(re.search(r"target.*closed|browser.*closed|context.*closed|page.*closed", str(error or ""), flags=re.I))


class ShopeeCheckSession:
    def __init__(self, cookie_raw: str, headless: bool = True, chrome_path: str = "", proxy_raw: str = ""):
        self._cookie_raw = cookie_raw or ""
        self._headless = headless
        self._chrome_path = chrome_path
        self._proxy_raw = proxy_raw or ""
        self._pw = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._pages: List[Page] = []
        self._page_queue: Optional[asyncio.Queue] = None
        self._active_checks = 0
        self._lock = asyncio.Lock()
        self._ready = False

    def is_busy(self) -> bool:
        return bool(self._active_checks or self._lock.locked())

    def is_alive(self) -> bool:
        try:
            return bool(
                self._ready
                and self._browser
                and self._browser.is_connected()
                and self._context
                and any(not page.is_closed() for page in self._pages)
            )
        except Exception:
            return False

    def _page_on_shopee_origin(self, page: Optional[Page] = None) -> bool:
        page = page or self._page
        try:
            return bool(
                page
                and not page.is_closed()
                and re.match(r"^https://(?:www\.)?shopee\.vn(?:/|$)", page.url or "", flags=re.I)
            )
        except Exception:
            return False

    async def _open_origin_once(self, page: Optional[Page] = None) -> None:
        page = page or self._page
        if not page:
            raise RuntimeError("missing_page")
        if self._page_on_shopee_origin(page):
            return
        try:
            await page.goto(
                "https://shopee.vn/",
                wait_until="commit",
                timeout=BROWSER_NAV_TIMEOUT_MS if BROWSER_NAV_TIMEOUT_MS > 0 else 0,
            )
        except Exception as exc:
            if self._page_on_shopee_origin(page):
                logger.warning("Shopee origin load timeout ignored: %s", sanitize_error(exc)[:120])
                return
            raise RuntimeError(f"browser_origin_unreachable:{sanitize_error(exc)[:160]}") from exc

    async def _new_ready_page(self) -> Page:
        if not self._context:
            raise RuntimeError("missing_context")
        page = await self._context.new_page()
        await page.add_init_script(STEALTH_INIT_JS)
        await self._open_origin_once(page)
        return page

    async def start(self) -> None:
        if self._browser or self._context or self._pw:
            await self.close()

        cookie, _csrf_token = build_cookie(self._cookie_raw)
        cookie_map = parse_cookies(cookie)
        if not cookie_map:
            raise RuntimeError("missing_cookie")

        pw_cookies = [{"name": key, "value": value, "url": "https://shopee.vn"} for key, value in cookie_map.items()]
        try:
            self._pw = await async_playwright().start()
            launch_args = [
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                "--disable-setuid-sandbox",
                "--no-sandbox",
                "--disable-extensions",
                "--disable-background-networking",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                "--mute-audio",
                f"--renderer-process-limit={BROWSER_PAGE_CONCURRENCY}",
            ]
            launch: Dict[str, Any] = {
                "headless": self._headless,
                "chromium_sandbox": False,
                "timeout": max(2500, BROWSER_LAUNCH_TIMEOUT_MS),
                "args": launch_args,
            }
            if self._chrome_path:
                launch["executable_path"] = self._chrome_path
            proxy = _parse_proxy(self._proxy_raw or BROWSER_PROXY)
            if proxy:
                launch["proxy"] = proxy

            self._browser = await self._pw.chromium.launch(**launch)
            self._context = await self._browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1280, "height": 720},
                locale="vi-VN",
                timezone_id="Asia/Ho_Chi_Minh",
                ignore_https_errors=True,
            )

            async def _block_heavy(route):
                if route.request.resource_type in {"image", "media", "font"}:
                    await route.abort()
                else:
                    await route.continue_()

            await self._context.route("**/*", _block_heavy)
            await self._context.add_cookies(pw_cookies)
            self._pages = []
            self._page_queue = asyncio.Queue(maxsize=BROWSER_PAGE_CONCURRENCY)
            for _ in range(BROWSER_PAGE_CONCURRENCY):
                page = await self._new_ready_page()
                self._pages.append(page)
                self._page_queue.put_nowait(page)
            self._page = self._pages[0]
            self._ready = True
        except Exception:
            self._ready = False
            await self.close()
            raise

    async def _settle_once(self, page: Optional[Page] = None) -> None:
        page = page or self._page
        if not page or BROWSER_SETTLE_TIMEOUT <= 0:
            return
        deadline = asyncio.get_event_loop().time() + min(2.0, max(0.0, BROWSER_SETTLE_TIMEOUT))
        while asyncio.get_event_loop().time() < deadline:
            try:
                loaded = await asyncio.wait_for(
                    page.evaluate("() => document.readyState !== 'loading'"),
                    timeout=0.4,
                )
                if loaded:
                    return
            except Exception:
                pass
            await asyncio.sleep(max(0.05, min(0.25, BROWSER_SETTLE_POLL)))

    async def check(self, target: str) -> Tuple[bool, str, dict, dict, dict]:
        if not self.is_alive():
            async with self._lock:
                if not self.is_alive():
                    await self.start()
        if not self._page_queue:
            return False, "page_error", {"error": "page_error", "error_msg": "missing_page_queue"}, {}, {}

        page = await self._page_queue.get()
        self._active_checks += 1
        reusable = True
        try:
            if not self.is_alive():
                raise RuntimeError("browser_not_ready")
            payload = normalize_input(target)
            try:
                if not self._page_on_shopee_origin(page):
                    await self._open_origin_once(page)
                await self._settle_once(page)
                d1: dict = {}
                for attempt in range(1, ACCOUNT_CHECK_MAX_ATTEMPTS + 1):
                    api = await page.evaluate(FETCH_JS, payload)
                    d1 = api.get("step1") or {}
                    d1["playwright_attempt_count"] = attempt
                    if api_error_code(d1.get("error")) == "0":
                        return True, "playwright_pc", d1, api.get("step2") or {}, api.get("step1_scenario1") or {}
                    if (
                        api_error_code(d1.get("error")) not in ACCOUNT_CHECK_RETRY_ERRORS
                        or attempt >= ACCOUNT_CHECK_MAX_ATTEMPTS
                    ):
                        break
                    await asyncio.sleep(ACCOUNT_CHECK_RETRY_DELAY * attempt)
                return False, f"playwright_pc:{d1.get('error')}", d1, {}, {}
            except Exception as exc:
                logger.warning("Shopee account check page error: %s", sanitize_error(exc)[:180])
                if browser_target_closed_error(exc):
                    reusable = False
                else:
                    self._ready = bool(self._browser and self._browser.is_connected())
                return False, "page_error", {"error": "page_error", "error_msg": sanitize_error(exc)[:180]}, {}, {}
        finally:
            self._active_checks = max(0, self._active_checks - 1)
            if reusable and not page.is_closed() and self._page_queue:
                try:
                    self._page_queue.put_nowait(page)
                except asyncio.QueueFull:
                    pass
            elif page in self._pages:
                self._pages.remove(page)
                self._ready = bool(self._pages and self._browser and self._browser.is_connected())

    async def export_cookie_string(self) -> str:
        async with self._lock:
            if not self.is_alive():
                await self.start()

            cookie_map = parse_cookies(build_cookie(self._cookie_raw)[0])
            if self._context:
                try:
                    for cookie in await self._context.cookies():
                        name = str(cookie.get("name") or "").strip()
                        value = str(cookie.get("value") or "")
                        if name and value:
                            cookie_map[name] = value
                except Exception:
                    pass
            if self._page and not self._page.is_closed():
                try:
                    document_cookie = await asyncio.wait_for(
                        self._page.evaluate("() => document.cookie || ''"),
                        timeout=1.0,
                    )
                    cookie_map.update(parse_cookies(str(document_cookie or "")))
                except Exception:
                    pass
            cookie_map.setdefault("language", "vi")
            return serialize_cookies(cookie_map)

    async def ping(self) -> bool:
        if self.is_busy():
            return True
        if not self.is_alive():
            return False
        try:
            page = next((item for item in self._pages if not item.is_closed()), None)
            if not page:
                return False
            state = await asyncio.wait_for(page.evaluate("() => document.readyState"), timeout=0.8)
            return bool(state)
        except Exception:
            return False

    async def wait_idle(self, timeout: float = 15.0) -> None:
        deadline = asyncio.get_event_loop().time() + max(0.1, timeout)
        while self._active_checks and asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(0.05)

    async def close(self) -> None:
        self._ready = False
        try:
            if self._context:
                await self._context.close()
        except Exception:
            pass
        try:
            if self._browser:
                await self._browser.close()
        except Exception:
            pass
        try:
            if self._pw:
                await self._pw.stop()
        except Exception:
            pass
        self._pages = []
        self._page_queue = None
        self._active_checks = 0
        self._page = self._context = self._browser = self._pw = None


_SESSION: Optional[ShopeeCheckSession] = None
_SESSION_KEY: str = ""
_SESSION_LOCK: Optional[asyncio.Lock] = None
_SESSION_LAST_START_FAILURE_AT = 0.0
_SESSION_LAST_START_ERROR = ""


def get_session_lock() -> asyncio.Lock:
    global _SESSION_LOCK
    if _SESSION_LOCK is None:
        _SESSION_LOCK = asyncio.Lock()
    return _SESSION_LOCK


def reset_shopee_check_cookie() -> None:
    global _SESSION, _SESSION_KEY
    _SESSION_KEY = ""
    if _SESSION is not None:
        asyncio.get_event_loop().create_task(_SESSION.close())
        _SESSION = None


def _session_key(cookie: str, proxy_raw: str) -> str:
    return f"{cookie}\nproxy={proxy_raw or BROWSER_PROXY}"


def to_bot_result(target: str, ok: bool, d1: dict, d2: dict, d1_s1: dict, looks_phone_fn, looks_email_fn) -> dict:
    if not ok:
        error = account_check_error_message(d1)
        return {
            "success": False,
            "error": error,
            "attempts": [{"source": "playwright_pc", "success": False, "error": error}],
        }

    data = d1.get("data") or {}
    user = data.get("user") or {}
    phone_mask, email_mask, methods = extract_contacts(d1, d2, d1_s1)
    method_ids = []
    for method in methods:
        try:
            method_ids.append(int(method.get("id") if isinstance(method, dict) else method))
        except Exception:
            pass

    status = int(user.get("status") or data.get("status") or 0)
    exists = bool(data.get("exist"))
    status_text = "not_linked"
    if exists and status == 1:
        status_text = "linked"
    elif exists and status == 2:
        status_text = "locked_f02"
    elif exists:
        status_text = "linked_unknown_status"

    username_masked = mask_username(user.get("username") or "")
    email_display = email_mask if email_mask and not is_placeholder_mask(email_mask) else ""
    input_type = "phone" if looks_phone_fn(target) else ("email" if looks_email_fn(target) else "username")
    result = {
        "exists": exists,
        "status": status,
        "status_text": status_text,
        "recoverable": check_recoverable(status, phone_mask, email_mask, bool(user.get("portrait")), (d2 or {}).get("error")),
        "username_masked": username_masked,
        "user_masked": username_masked,
        "user": username_masked,
        "phone_masked": phone_mask,
        "email_masked": email_display,
        "mail_masked": email_display,
        "mail": email_display,
        "has_email": bool(email_display) or bool(EMAIL_METHOD_IDS.intersection(method_ids)),
        "email_hidden_by_shopee": bool(
            (not email_mask or is_placeholder_mask(email_mask)) and EMAIL_METHOD_IDS.intersection(method_ids)
        ),
        "login_methods": method_ids,
        "method": "playwright_pc",
        "fast_status": False,
        "session": {"source": "playwright_pc", "username": "playwright_pc"},
    }
    return {
        "success": True,
        "input": target,
        "input_type": input_type,
        "fast_status": False,
        "partial": False,
        "result": result,
        "session": result["session"],
        "attempts": [{"source": "playwright_pc", "success": True, "error": ""}],
    }


async def get_session(
    cookie_resolver: Callable[[], Any],
    chrome_path: str = "",
    headless: bool = True,
    proxy_raw: str = "",
) -> ShopeeCheckSession:
    global _SESSION, _SESSION_KEY, _SESSION_LAST_START_FAILURE_AT, _SESSION_LAST_START_ERROR
    raw = cookie_resolver()
    if asyncio.iscoroutine(raw):
        raw = await raw
    cookie_str = str(raw or "").strip()
    if not cookie_str:
        raise RuntimeError("missing_cookie")

    key = _session_key(cookie_str, proxy_raw)
    async with get_session_lock():
        if _SESSION is not None and _SESSION_KEY == key and (_SESSION.is_alive() or _SESSION.is_busy()):
            return _SESSION
        now = asyncio.get_event_loop().time()
        if (
            _SESSION_LAST_START_ERROR
            and now - _SESSION_LAST_START_FAILURE_AT < BROWSER_RESTART_COOLDOWN
        ):
            raise RuntimeError(f"browser_start_cooldown:{_SESSION_LAST_START_ERROR}")
        if _SESSION:
            await _SESSION.wait_idle()
            await _SESSION.close()
        session = ShopeeCheckSession(cookie_str, headless=headless, chrome_path=chrome_path, proxy_raw=proxy_raw)
        try:
            await session.start()
        except Exception as exc:
            _SESSION_LAST_START_FAILURE_AT = asyncio.get_event_loop().time()
            _SESSION_LAST_START_ERROR = sanitize_error(exc)[:180]
            raise
        _SESSION = session
        _SESSION_KEY = key
        _SESSION_LAST_START_FAILURE_AT = 0.0
        _SESSION_LAST_START_ERROR = ""
        return _SESSION


async def check_target(
    target: str,
    cookie_resolver: Callable[[], Any],
    chrome_path: str = "",
    headless: bool = True,
    looks_phone_fn=None,
    looks_email_fn=None,
    allow_browser_fallback: bool = True,
    fast_status: bool = False,
    proxy_raw: str = "",
) -> dict:
    del allow_browser_fallback, fast_status
    session: Optional[ShopeeCheckSession] = None
    try:
        session = await get_session(cookie_resolver, chrome_path, headless, proxy_raw=proxy_raw)
        ok, _method, d1, d2, d1_s1 = await session.check(target)
    except Exception as exc:
        error = sanitize_error(exc)[:220]
        return {
            "success": False,
            "error": error,
            "attempts": [{"source": "playwright_pc", "success": False, "error": error}],
        }

    looks_phone = looks_phone_fn or (lambda x: bool(re.fullmatch(r"0[35789]\d{8}", re.sub(r"\D", "", str(x)))))
    looks_email = looks_email_fn or (lambda x: "@" in str(x))
    result = to_bot_result(target, ok, d1, d2, d1_s1, looks_phone, looks_email)
    return result


async def hydrate_cookie_with_browser(
    cookie_resolver: Callable[[], Any],
    chrome_path: str = "",
    headless: bool = True,
    proxy_raw: str = "",
) -> str:
    session = await get_session(cookie_resolver, chrome_path=chrome_path, headless=headless, proxy_raw=proxy_raw)
    return await session.export_cookie_string()


async def warmup_shopee_check(
    cookie_resolver: Callable[[], Any],
    chrome_path: str = "",
    headless: bool = True,
    proxy_raw: str = "",
) -> bool:
    await get_session(cookie_resolver, chrome_path=chrome_path, headless=headless, proxy_raw=proxy_raw)
    return True


async def keepalive_shopee_check(
    cookie_resolver: Callable[[], Any],
    chrome_path: str = "",
    headless: bool = True,
    proxy_raw: str = "",
) -> bool:
    session = await get_session(cookie_resolver, chrome_path=chrome_path, headless=headless, proxy_raw=proxy_raw)
    return await session.ping()


def is_shopee_check_ready() -> bool:
    return bool(_SESSION and _SESSION.is_alive())


async def close_shopee_check() -> None:
    global _SESSION, _SESSION_KEY
    if _SESSION:
        await _SESSION.close()
    _SESSION = None
    _SESSION_KEY = ""
