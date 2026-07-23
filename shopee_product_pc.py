# -*- coding: utf-8 -*-
"""Persistent Playwright session for Shopee product details."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from typing import Any, Dict, Optional, Tuple

from playwright.async_api import Browser, BrowserContext, Page, async_playwright


PRODUCT_TIMEOUT = max(8.0, float(os.getenv("SHOPEE_PRODUCT_BROWSER_TIMEOUT", "18")))
PRODUCT_CACHE_TTL = max(10.0, float(os.getenv("SHOPEE_PRODUCT_CACHE_TTL", "300")))
PRODUCT_CACHE_MAX = max(10, int(os.getenv("SHOPEE_PRODUCT_CACHE_MAX", "200")))


def parse_cookies(raw: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for part in str(raw or "").split(";"):
        if "=" not in part:
            continue
        key, value = part.strip().split("=", 1)
        if key:
            result[key] = value
    return result


class ShopeeProductSession:
    def __init__(self) -> None:
        self._pw = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._cookie_key = ""
        self._lock = asyncio.Lock()
        self._cache: Dict[str, Tuple[float, dict]] = {}

    async def _close_unlocked(self) -> None:
        context, browser, pw = self._context, self._browser, self._pw
        self._context = self._browser = self._page = self._pw = None
        self._cookie_key = ""
        if context:
            try:
                await context.close()
            except Exception:
                pass
        if browser:
            try:
                await browser.close()
            except Exception:
                pass
        if pw:
            try:
                await pw.stop()
            except Exception:
                pass

    async def close(self) -> None:
        async with self._lock:
            await self._close_unlocked()

    def _alive(self) -> bool:
        return bool(self._browser and self._browser.is_connected() and self._page and not self._page.is_closed())

    async def _ensure(self, cookie: str, chrome_path: str = "") -> Page:
        cookie_key = hashlib.sha1(str(cookie or "").encode("utf-8")).hexdigest()
        if self._alive() and self._cookie_key == cookie_key:
            return self._page  # type: ignore[return-value]

        await self._close_unlocked()
        self._pw = await async_playwright().start()
        launch_options: Dict[str, Any] = {
            "headless": True,
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        if chrome_path and os.path.exists(chrome_path):
            launch_options["executable_path"] = chrome_path
        self._browser = await self._pw.chromium.launch(**launch_options)
        self._context = await self._browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/147.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 720},
            locale="vi-VN",
            timezone_id="Asia/Ho_Chi_Minh",
        )
        cookies = [
            {"name": key, "value": value, "url": "https://shopee.vn"}
            for key, value in parse_cookies(cookie).items()
        ]
        if cookies:
            await self._context.add_cookies(cookies)
        self._page = await self._context.new_page()
        await self._page.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )
        self._cookie_key = cookie_key
        return self._page

    async def _scan_once(self, shop_id: str, item_id: str, cookie: str, chrome_path: str) -> dict:
        page = await self._ensure(cookie, chrome_path)
        captured: Dict[str, Any] = {}

        async def capture(response) -> None:
            if captured:
                return
            if not any(path in response.url for path in ("/api/v4/pdp/get_pc", "/api/v2/item/get", "/api/v4/item/get")):
                return
            try:
                data = await response.json()
                if isinstance(data, dict) and data.get("error") == 0 and (data.get("data") or data.get("item")):
                    captured["payload"] = data
            except Exception:
                pass

        page.on("response", capture)
        try:
            await page.goto(
                f"https://shopee.vn/product/{shop_id}/{item_id}",
                wait_until="domcontentloaded",
                timeout=int(PRODUCT_TIMEOUT * 1000),
            )
            await page.wait_for_timeout(1800)
            if captured.get("payload"):
                return captured["payload"]

            html = await page.content()
            marker = '<script type="text/mfe-initial-data"'
            start = html.find(marker)
            if start >= 0:
                start = html.find(">", start) + 1
                end = html.find("</script>", start)
                if start > 0 and end > start:
                    parsed = json.loads(html[start:end])
                    items = (((parsed.get("initialState") or {}).get("item") or {}).get("items") or {})
                    if items:
                        return {"data": next(iter(items.values()))}

            payload = await page.evaluate(
                """async ({shopId, itemId}) => {
                    const urls = [
                        `/api/v4/pdp/get_pc?shop_id=${shopId}&item_id=${itemId}&detail_level=0`,
                        `/api/v2/item/get?shopid=${shopId}&itemid=${itemId}`,
                        `/api/v4/item/get?shopid=${shopId}&itemid=${itemId}`
                    ];
                    for (const url of urls) {
                        try {
                            const response = await fetch(url, {
                                credentials: 'include',
                                headers: {
                                    Accept: 'application/json',
                                    'X-API-SOURCE': 'pc',
                                    'X-Requested-With': 'XMLHttpRequest',
                                    'X-Shopee-Language': 'vi'
                                }
                            });
                            const data = await response.json();
                            if (data && data.error === 0 && (data.data || data.item)) return data;
                        } catch (error) {}
                    }
                    return null;
                }""",
                {"shopId": str(shop_id), "itemId": str(item_id)},
            )
            if isinstance(payload, dict):
                return payload
            raise RuntimeError("Chrome không lấy được dữ liệu sản phẩm Shopee")
        finally:
            page.remove_listener("response", capture)

    async def scan(self, shop_id: str, item_id: str, cookie: str, chrome_path: str = "", refresh: bool = False) -> dict:
        key = f"{shop_id}:{item_id}"
        cached = self._cache.get(key)
        if not refresh and cached and time.time() - cached[0] < PRODUCT_CACHE_TTL:
            return cached[1]

        async with self._lock:
            cached = self._cache.get(key)
            if not refresh and cached and time.time() - cached[0] < PRODUCT_CACHE_TTL:
                return cached[1]
            try:
                payload = await asyncio.wait_for(
                    self._scan_once(shop_id, item_id, cookie, chrome_path),
                    timeout=PRODUCT_TIMEOUT + 4,
                )
            except Exception:
                await self._close_unlocked()
                payload = await asyncio.wait_for(
                    self._scan_once(shop_id, item_id, cookie, chrome_path),
                    timeout=PRODUCT_TIMEOUT + 4,
                )
            if len(self._cache) >= PRODUCT_CACHE_MAX:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (time.time(), payload)
            return payload

    async def select_variation(
        self,
        shop_id: str,
        item_id: str,
        selected_tiers: Dict[str, int],
        quantity: int,
        cookie: str,
        chrome_path: str = "",
    ) -> dict:
        async with self._lock:
            page = await self._ensure(cookie, chrome_path)
            product_url = f"https://shopee.vn/product/{shop_id}/{item_id}"
            if f"/{shop_id}/{item_id}" not in page.url:
                await page.goto(product_url, wait_until="domcontentloaded", timeout=int(PRODUCT_TIMEOUT * 1000))
                await page.wait_for_timeout(3000)
            payload = await page.evaluate(
                """async ({shopId, itemId, selectedTiers, quantity}) => {
                    const readCookie = name => {
                        const value = document.cookie.match(new RegExp(`(?:^|;\\\\s*)${name}=([^;]+)`))?.[1] || '';
                        try { return decodeURIComponent(value); } catch (_) { return value; }
                    };
                    const csrf = readCookie('csrftoken');
                    const fingerprint = readCookie('shopee_webUnique_ccd') || readCookie('af-ac-enc-sz-token');
                    const response = await fetch('/api/v4/pdp/cart_panel/select_variation_pc', {
                        method: 'POST',
                        credentials: 'include',
                        headers: {
                            Accept: 'application/json',
                            'Content-Type': 'application/json',
                            'X-API-SOURCE': 'pc',
                            'X-Requested-With': 'XMLHttpRequest',
                            'X-Shopee-Language': 'vi',
                            'X-CSRFToken': csrf,
                            'X-SZ-SDK-Version': '1.12.40',
                            ...(fingerprint ? {'af-ac-enc-sz-token': fingerprint} : {})
                        },
                        body: JSON.stringify({
                            item_id: Number(itemId),
                            shop_id: Number(shopId),
                            quantity: Number(quantity),
                            tz_offset_in_minutes: 420,
                            selected_tiers: selectedTiers,
                            ...(fingerprint ? {device_sz_fingerprint: fingerprint} : {})
                        })
                    });
                    const data = await response.json();
                    if (!response.ok || data?.error) {
                        throw new Error(`select_variation_pc HTTP ${response.status}: ${data?.error || data?.error_msg || 'unknown'}`);
                    }
                    return data;
                }""",
                {
                    "shopId": str(shop_id),
                    "itemId": str(item_id),
                    "selectedTiers": selected_tiers,
                    "quantity": max(1, int(quantity)),
                },
            )
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
                raise RuntimeError("select_variation_pc không trả dữ liệu hợp lệ")
            return payload


_SESSION = ShopeeProductSession()


async def scan_product(shop_id: str, item_id: str, cookie: str, chrome_path: str = "", refresh: bool = False) -> dict:
    return await _SESSION.scan(shop_id, item_id, cookie, chrome_path, refresh)


async def close_product_session() -> None:
    await _SESSION.close()


async def select_product_variation(
    shop_id: str,
    item_id: str,
    selected_tiers: Dict[str, int],
    quantity: int,
    cookie: str,
    chrome_path: str = "",
) -> dict:
    return await _SESSION.select_variation(shop_id, item_id, selected_tiers, quantity, cookie, chrome_path)
