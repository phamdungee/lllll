# -*- coding: utf-8 -*-
"""Reload Shopee microsite voucher JSON with a persistent real Chrome session."""
from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import time
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright


DEFAULT_CURL_FILE = Path(
    r"C:\Users\Thinkpad T480\.codex\attachments"
    r"\6a8b8442-abea-4c86-995a-785e7ea6478a\pasted-text.txt"
)
API_URL = "https://shopee.vn/api/v1/microsite/get_vouchers_by_collections"
MICROSITE_URL = "https://shopee.vn/m/BVIZQ226?fbclid=IwY2xjawRWugBleHRuA2FlbQIxMABicmlkETFld0NxUEdXOGd5Wm9FaDk4c3J0YwZhcHBfaWQQMjIyMDM5MTc4ODIwMDg5MgABHmYPKLIhOUcyEdFdvqZIGzJarhW02sUOq4_tdmT-U2-y0762UOC-xPOchp5x_aem_0TotAqpkkJ8Y_hf9Qa1mwA&mmp_pid=an_17327340409&uls_trackid=55t0geuq01f1&utm_campaign=id_Lr6h4Iao2L&utm_content=----&utm_medium=affiliates&utm_source=an_17327340409&utm_term=f2p9qn4jq87q"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36"
COLLECTION_REQUESTS = [
    {"collection_id": "80156022259097", "component_type": 1, "component_id": 42548085, "limit": 1, "microsite_id": 68486, "offset": 0, "number_of_vouchers_per_row": 1},
    {"collection_id": "26725694958781", "component_type": 1, "component_id": 42548086, "limit": 1, "microsite_id": 68486, "offset": 0, "number_of_vouchers_per_row": 1},
]
# Compressed cookie exported with the original working request.
EMBEDDED_COOKIE_ZLIB_B64 = "eNrVV0mvo8yS/Su1qLeyXE5mUMkLZjOb0cDGYp4NGBswv7659379+i1a6nUDAhSZJCciTsZwz+PhnMd/oD8QQcCAxBCKBCT8B6VQDEJgAoEwGIFwFCH+/rJ49u7cJe6ckXkCxWl2hOCUOEJQDh0pIsGOcIbmOBzHgEKjv7/u5vVmc6x/CU36nGAwiWEAPUYkEh1ROIGOEZERRwICBEGQcUSSyfcfiEq9ouY5gwCFYQl6pFI8P6IgIY5kRlDHBJAJguUEhqTw319t9CjeUZGd5+rvL/vK3llV4nVnh2g+AiTmJ9hwQinj5ce6DeNUVF3+qR7PYdv/dS9rO5umqn+4U/a8kzgJk/g5+8hDyEq4VDdQUDdYcBNK9aYBzXFfusOUoQ1QbWtr1UnL4CaXerefotzplTRJnf4JbwIIb2Zl1Dyibxqkce6i1wWs1fw+7qGRr4Pohj2kegDJw2tz83zesRTRWaR3H/whSQyHMZLCvvyBYAADOPn31zQ9j6/tTE9VdGJ2nZu++fooae/R+wx9Ow+BURigELq/kgBGcYTCv9e9Cx5BmiwEoehZtOF97rTPgCBqdyr2u0d/F9Dv148E3r38u8bB7xb8LsGPQW3pnCLBIyro/WA6h5Ml15fb23Qq/IX+PpImVPRNqByo/1JlioYqPSMwTqEUSUFxhuRJBhACQUmMjBMix7A4R6EsJwAe7UbHKRyj0IxEkwyL0L+/kumZv/ome5zRcewVqLHf8bUasXVwTNrDobqOliVo2Gr+QSjRZ+gfrPw33hk6pi3jpLWFeL6LhLxlmD6PuqE86zwZM6rqXN/oiBN2yiAIrZbDwH0eJnJCKRxaSI4wx35GLsK7v+Tmrulys6DuVDsB81mRQ2xJLtBEzy9zWGq54vyfTPpfWLRq3M6i2itVR0N0eGcRJ5TaB6qCztplXqVtGtA7CRgc/dHtLxZp3+wxOH5nHQ3rW4Lqzs6ex5ec3p/SP8+dc3W/qKy8JZWEa+xSJbD7M9aF27/HdhzaBZx/bCScU4zAYwLLUYLKIJxM7+9H8+iXx8+4e6YAQsEkBUPEj4Rnz9kOOUK8L3LrXi2wSQd1+mJ6FaOrDiW8Dk3cjdAh86lbsUWekcd1kmM5/cRtppUOKQDr4hOnlT1IhcM9oVW4aIcg4PvTm8ICIucKkr9+AmkoB9VmhhcKreNKymOVByuGQjfvOl6DKuNgJ//waNBfxsmCaUOHeBp7AvyN9cm4wqkAOyU334qr7PbYkGrI0Ib4S1jFkBm6iy/bz5Gy0iBhDm4wrsv5/IdmZ+42wEpSobG9vQXhyZa+D+xIMEkEprSBx+tXW9J2zeT/cMw527zceV6Bmggze46gaI3uZU82FbNPhEzm+6WKPS/apRu+8/VxWlv+E0tkwOgv5Rr1aPt2sPQ1nLbddKWBDa8cpszK5YV9qkuQA1Gw3XYKJvpUQfK7Hn3A9s908m5lFAgZIcUrZb1Z8PQG0jaTVEgqGdqDaNHOIYLcykN9eiCTWymhAmcN6ZgkSLqRByoye6VeM9FhGEfacRFiKJk2n0nlCaHSu/iyhjynMfcSqSYrDzhN4+hLzuCP9aaiMpMXLVTQE9/mfGVhyo81rK984J2trvk4ji4mG7MHurANOiFMi/M/lPtJGfGcs+qne3aoLNiD/L65cGf2U8dwe6ZZlOiRKz4JrbL7pscLs8Xs4vOO5zslpFGQ/5mK0tmDCZ296tnJRc3CohffnHAfSj6f0JAsZxJIXjciSgA6Q8Ftk8CcrS6UcLVbL89Y+Qoui/4MZZPJ/NJ5bdTKGgGOXoDFowV82NjiWar4TJP/A/v/0sz6/6oby9l39kI7Z2TP1DiVwUeEAnuajXJwjPYwfISxBMYBRAGSjP/+ovcveMu5c+ditOpQ9J7rJRP67jW8v4JU7a5Gp5fJxaojUcgDmJojuG19+NVmkfxMXzxNR1YZi+kMvvKIaH+vsShynWrWdw7hpLfW+0ORx2oBzxKLg3zwDDUPLaX1sDC3qFZyq7dgKMFrHIOvqQoaP6a8oRPdjT8eMuuJ7hSyfxG5wuG9cagjn+lDXwahX4LV1L6zFadj0knyWNKq7RON+k+tQfBKfPrUlU8PjEFchUPYk6y+2+VqsbpOadRB4XuduuYKJLS5n75IE3qropBIdjZjowQnpDqlWTqy15fasbTB5tfsBJvM5/l8lJdOI5FKZJCs5bJya094dXvRFxAgPAAOYdLWFQcAYBJJD5rKDNFYblvUDIxbdK2Yfi4PBzMOIjG99Mg9tdvh6TUuGsySC2E9G2m0Wm2oLleJLGOTnaK4dCm0T6MM71QqJJGV20CipPJEHSytRnk0oc1ev6h1ntI3eQHtJayyW7C4ecE1PWt8qNDB1eaSLbjyVgu7lvJZpUjhUtVzbweljM3phstGToPQ3KhKJvA9IKucfkMFOJE684HV3VhRMz6Ti9P7nBZ8UI0244KorkRqK4WqHzb66VJ9tecr24MvBv8IL1GYp0P3aQ8r+8LsntZVGvcil/nowsWYK8CVirtpN3Z9i/Ul77KILhwkaJ4504zo1ao07TGeSjRl6Yw/KNfSn8TpxuVk1mSB9+EREU/LzZJ3z36IG+h1/Ybz4o2x0jeQHQY8RLJRllc6LsWUzB93HCo+CuR52PHhz7yF2A230heeDsAruOK1JbBQnGCbrFt4swPd2US/4gym0DCKyJhirRRT13JbfRt8KdhjgGUnly0ActvWlEqmMLMPVutPduSjqkBbWXBIEnZj3L6tlOHBMZV+0jNHVYar/m7yzJ0Ss3tYHXJTtvEKCRGDzll59ZWrHD69lTBWkX8nqWuyrCPHlJfoBpUATgzDi1RdbJq/mETUatPMuMZpTMxhCf3drdP6LvhRxHzUHRw7hFlbsVHF4k+04OCZl+97Kz3VJ+YBHYQJV6J2uDQzfGITovMWh9NDR9sWnnAkXw3UTjy1Cq+z8E0V8qG5XGmrlOo0eMJoQ68yzWpZ0esC4VFkojj7LqYwLjW1GYgxhKbP3Kq1ZqtA6yxy4hrv5YH5AKriWbz4/KXPX0RB4B8Bns2o9/0s9uB2KWqmTuNBHLzsKmv0Q6QjowX+KarqU+ar+BYU0NVyGS5HK93fi5LP4Ah416vVKiN6W4jL221PvFpJmldRNBzbVzo2LXlmtdg2D7QBc7UInKWhvdg/7IVel6XnKM+rtope2bQL8jj57+6JhFAIggkIRfA/0hLA616nWrd3wbTZxXrTsNDGprRqNFMlXdvwjtCmQF9dPvUNMcVuHSVEXIMmiAyCJdyDKZNHN9PUaumjcRqmOQlqcNKicQWmFTRz6YKrokql4SYfPhXSeQwlcZOjZ3kD8OQaI3p/pZ1zdOHjBxA47Brscb0aSTlg6z3Kujtw+hc9Dk0jk8G9zCkzgrqF3luN7DFlexF/f56nnwYCFa9XKPRFHPnPBgKFAE7gv3uE/HcH8a0/8tNBQL9LCAN7XYJjOLavWvZDlt2XLHYf1fjO7kmSnrPH53N1PqbdvPjujeEDbt4G818I93URbDvvevSLSAV0n3U+3BR1/eTKjwCg4GoYHG48UapaqH/Bwi1dWNub5FwCBbIpUrNHaN3fpmvn9IuWGvmaLvS/F54VL7zFLpCm1xxbK7OLALnfkL+/0umcoBES7U5Ec2JvSfYeJYYABmMwAQgsxjH0vwArDdgq"
EMBEDDED_COOKIE = "REC_T_ID=e8fc1bde-12d7-11f1-97c5-2e4f62bb094a; language=vi; SPC_CLIENTID=QnY3bEs2OTZIeEJnxzpqsgimfyinrpzc; SPC_SI=d3YnagAAAABmTDJIUXJlWs/gXwAAAAAAckZKNzFiT1o=; _sapid=326949891be3fce03734858bc7f55bf41ef706a682696594e84ce5a4; csrftoken=4qqoK1kSubPiq5xpTQAV61jjawwYkCiv; SPC_SEC_SI=v1-dlBTdjR3VXU3ZEROQXE4UZJvNE8bBLLTPu4q67SdB33ALhppDynQ3/4961w8D7Qqov3HFuoHfQlWswWR1m/jTYByx3+bRIU0MGVXhf2IlDg=; SPC_F=d576b75f479e168d_unknown; SPC_U=9039289217; SPC_EC=eDFha3VyZWFNVjFCcm1mNwQViBNLT9Ft+kbmq1+eViWgzaVOfbjcf5fAr6SBlI+d00xwX7/xC+IgTDr1xFHM+YYEo/u95Y7fDg8EPyYIphpLSBpt41xqx8JqifYx541WVPqPYieD2TfyE4YoHqsR2AON1EA5r06u5ocqx2dF2ThDvWgPJUo5pdM3plZ6tFxGZBpmHXJSrq9RdYcB+UYqxw==.ACvDWp2Kci4bSzuFFrChXX0SaFQ8329MpE6jtlhASjBf; SPC_ST=SEJmVVg4Q3BvVTFKMkNVerCdGeya3sQutLGoEGShUZufxn/xlEybI8YBNtKPao4luT5dtp/zLT9hO5ptf29QiUEFn/xU78p7gCmz/YsA/i1JujqX0CordsVWhaYFe7Ibx9RuC0rVp8SQcdFciJ1107glvZ33Wh+j/n3sUiKZK2ek8TQ80cmqE0L3vVhNjBa+pqqATU37phBlfv8Kr14Iug==.AJvdbDtG9keh+6AA64tJe2yRu9aheJwMZK4/ElfEiR5K; SPC_R_T_IV=RmkyTTNGczB2MjZlYmFZdg==; SPC_T_ID=ebvfCLymrm4JFSpJuWU2mQosmBD945wKanfKX81xJUuAqHBzbCwXETVXTh1M91XysghT91bAetjvTfGMR5atEk/6X1cyyZOIRTsF8ENOa9F0NB92lkc2DSLw9FPSlVfeCJP0HwNrZJQBeXhTtz9xCOY64H0RE4g2+zCgrhL6vA8=; SPC_T_IV=RmkyTTNGczB2MjZlYmFZdg==; SPC_R_T_ID=ebvfCLymrm4JFSpJuWU2mQosmBD945wKanfKX81xJUuAqHBzbCwXETVXTh1M91XysghT91bAetjvTfGMR5atEk/6X1cyyZOIRTsF8ENOa9F0NB92lkc2DSLw9FPSlVfeCJP0HwNrZJQBeXhTtz9xCOY64H0RE4g2+zCgrhL6vA8=; shopee_webUnique_ccd=enyyPTyQSktEmu56p6QWpQ%3D%3D%7ClvsUOowG9YAoemX2kgjjrDhyF01YPOOD6Or49iw9%2FWdwCSVsJfI0g3zKIk1uLNXzsPmTowMdOfxdwA%3D%3D%7CvKVZWbU0IstvbRxB%7C08%7C3; ds=c4a3a4364f74ce06ab1052527075b654"
EMBEDDED_AC_CERT_D = "gqRjZGVrxHeFomtpuDE0MjUxOmNhcHRjaGFfY29va2llX2tleaJrdtEAAaRhbGdv0gAAAGSjZGVrwKJjdMRAAAAADIuMoXpgfbLg2vIC60fpVOLfZRKlV5ZfR9lIUiuFOKYtqqYoXpgK4bnsfkAcNUbyV3vNcNTgJXHGDgTEVqpjaXBoZXJ0ZXh0xQMwAAAADN5I/IVC8RjS/A4XrMk36iGrX9PEd+BO7PF+Zo8CN94aPRCNN9M9+KEoN9PfK1FlfXdt8Q1uLGFcISev5qI2c8LsdedqCPtLmCAOCfPe/2QByrrnhHmM83iGB3elDehzl/6iWtAH0Y3E00T7QARP60005I8ApMLBpaqhzzakpBUgmlGdyHnT5O+G7stNaU/lz+rVkU4YvIU15oCaMALiz4NJicJJ5sSd46IHgMykKpudIgIGCJlYI9Ih/9+RMj4E4cAQoNHLjfdAWJw0lHZieWYwUfgDkoCOy9ZT6LkHew6KuLgSjIfvL98FHijvoSYhJ5vdz6JOfA0ZQz9iJ76E4YLDNW4F2cImQn5jmqi9v6v8wToXDMYy4MAQbg7iP7dSKgLN+zArU9oiCwiSV2HOEnZHaZfdpmyl+xCt5SoANLA6VaUByNFHOvi0DhKUzMWCxuGjHfmeaAgT3YkrfBkq4PRiMMnq/h4dCAeE+KPhXsGsWDf8ekeYVyE3G6dhzRJo8Cy7W0oNNW6EGWBRdu0JTB0nG8kKwtdqwgscvyUqpiEaYJvpV2H6rfl1Cz6Rdt6dp0VgDgtzc2Fg/2S8jl2zSYNTzGXiDOBgM597eBgxiKQNMfSLuOEhFSqY5e/UCg03Wzxd9csZeS+RlXsSaX4LFAReY+ccCzBUoliKpnDBiN/NeTLKpPNukfeUscQmnRm3WKzqP1FaB4vehPXKPJZrVx7OxGEucdUQCCTJb9VcNO9c0DGZZHIiHSAEHQ7alMsvBUO/qcQpwZXL98sxugEqG5X4UpTSZ2CSKS4KRE/AFT6eVfAcNd/j/Bn1+Fs6KalpHkv2/Cc7mVwTDNZTMzwE7TIXLYLmG/lKENC2WLFfpkHPARhIjdYr24kAxJACMegoNF7V98cKTtqq95DdQMv0Gb14drfRjMkzi0lTwJcUOuwn5X01ibvGHXEHoft7g76yF2vQaoXXebV2lwgjBjdbpGpVePJMAnGAaOl0X/aij/eXL6zYg1PRUBDf4iNXbjcypTF6moLixJ3NlgGwuUl/ELiIMVi9A2bSPAbQRJvCMbSQ+AO2DjG0TwkAVbX+"
CHROME_PATHS = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe",
]
MINIMAL_HEADER_NAMES = {
    "accept", "accept-language", "af-ac-enc-dat", "af-ac-enc-sz-token",
    "content-type", "origin", "referer", "user-agent", "x-api-source",
    "x-csrftoken", "x-requested-with", "x-sap-ri", "x-sap-sec",
    "x-shopee-language", "x-sz-sdk-version",
}


def parse_curl_requests(text: str) -> List[Dict[str, Any]]:
    starts = list(re.finditer(r"(?m)^\s*curl\s+'([^']+)'", text))
    parsed: List[Dict[str, Any]] = []
    for index, match in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(text)
        block = text[match.start():end]
        headers = dict(re.findall(r"(?m)^\s*-H\s+'([^:']+):\s*(.*?)'\s*\\?\s*$", block))
        cookie_match = re.search(r"(?m)^\s*-b\s+'(.*?)'\s*\\?\s*$", block)
        body_match = re.search(r"(?m)^\s*--data-raw\s+'(.*?)'\s*\\?\s*$", block)
        if not body_match:
            continue
        body_raw = body_match.group(1)
        parsed.append({
            "url": match.group(1),
            "headers": headers,
            "cookie": cookie_match.group(1) if cookie_match else "",
            "body_raw": body_raw,
            "payload": json.loads(body_raw),
        })
    return parsed


def embedded_requests() -> List[Dict[str, Any]]:
    payload = {"voucher_collection_request_list": COLLECTION_REQUESTS}
    return [{
        "url": API_URL,
        "headers": {
            "accept": "application/json",
            "content-type": "application/json",
            "referer": MICROSITE_URL,
            "user-agent": USER_AGENT,
            "x-api-source": "pc",
            "x-requested-with": "XMLHttpRequest",
            "x-shopee-language": "vi",
        },
        "cookie": f"{EMBEDDED_COOKIE}; AC_CERT_D={EMBEDDED_AC_CERT_D}",
        "payload": payload,
        "body_raw": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
    }]


def collection_label(request_data: Dict[str, Any]) -> str:
    rows = request_data["payload"].get("voucher_collection_request_list") or []
    return ",".join(str(row.get("collection_id")) for row in rows if row.get("collection_id")) or "unknown"


def parse_cookie_string(raw: str) -> List[Dict[str, str]]:
    result = []
    for part in str(raw or "").split(";"):
        if "=" in part:
            name, value = part.strip().split("=", 1)
            if name:
                result.append({"name": name, "value": value, "url": "https://shopee.vn"})
    return result


def voucher_summary(result: Dict[str, Any]) -> Dict[str, Any]:
    response_data = result.get("response") or {}
    vouchers = []
    for group in response_data.get("data") or []:
        for row in group.get("vouchers") or []:
            voucher = row.get("voucher") or {}
            identifier = voucher.get("voucher_identifier") or {}
            reward = voucher.get("reward_info") or {}
            quota = voucher.get("quota_info") or {}
            vouchers.append({
                "code": identifier.get("voucher_code"),
                "promotion_id": identifier.get("promotion_id"),
                "value": int(reward.get("value") or 0) // 100000,
                "percentage": reward.get("percentage"),
                "cap": int(reward.get("cap") or 0) // 100000,
                "remaining_usage_limit": quota.get("remaining_usage_limit"),
                "fully_redeemed": quota.get("fully_redeemed"),
            })
    return {
        "collection": result.get("collection"),
        "source": result.get("source"),
        "status_code": result.get("status_code"),
        "api_error": response_data.get("error"),
        "api_error_message": response_data.get("error_message") or response_data.get("error_msg"),
        "vouchers": vouchers,
    }


class BrowserVoucherReloader:
    def __init__(self, request_list: List[Dict[str, Any]], timeout: float) -> None:
        self.request_list = request_list
        self.timeout_ms = int(max(5, timeout) * 1000)
        self.pw: Optional[Playwright] = None
        self.browser: Optional[Browser] = None
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None

    def close(self) -> None:
        for target in (self.context, self.browser):
            if target:
                try:
                    target.close()
                except Exception:
                    pass
        if self.pw:
            try:
                self.pw.stop()
            except Exception:
                pass
        self.pw = self.browser = self.context = self.page = None

    def alive(self) -> bool:
        return bool(self.browser and self.browser.is_connected() and self.page and not self.page.is_closed())

    def start(self) -> None:
        self.close()
        chrome_path = next((path for path in CHROME_PATHS if path.exists()), None)
        if not chrome_path:
            raise RuntimeError("Không tìm thấy Google Chrome thật trên máy")
        first = self.request_list[0]
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(
            headless=True,
            executable_path=str(chrome_path),
            args=["--disable-blink-features=AutomationControlled"],
        )
        self.context = self.browser.new_context(
            locale="vi-VN",
            timezone_id="Asia/Bangkok",
            user_agent=first["headers"].get("user-agent"),
        )
        self.context.add_cookies(parse_cookie_string(first.get("cookie", "")))
        self.page = self.context.new_page()
        self.page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")

    def reload(self, retry: int = 0) -> List[Dict[str, Any]]:
        if not self.alive():
            self.start()
        assert self.context is not None
        if self.page and not self.page.is_closed() and self.page.url != "about:blank":
            self.page.close()
            self.page = self.context.new_page()
            self.page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        assert self.page is not None
        captured: List[Dict[str, Any]] = []

        def capture(response) -> None:
            if "/api/v1/microsite/get_vouchers_by_collections" not in response.url:
                return
            try:
                collections = "browser"
                try:
                    payload = response.request.post_data_json or {}
                    rows = payload.get("voucher_collection_request_list") or []
                    collections = ",".join(str(row.get("collection_id")) for row in rows if row.get("collection_id")) or "browser"
                except Exception:
                    pass
                captured.append({
                    "collection": collections,
                    "source": "persistent_chrome",
                    "status_code": response.status,
                    "ok": response.ok,
                    "response": response.json(),
                })
            except Exception:
                pass

        self.page.on("response", capture)
        try:
            referer = self.request_list[0]["headers"].get("referer") or "https://shopee.vn/"
            separator = "&" if "?" in referer else "?"
            reload_url = f"{referer}{separator}_voucher_reload={int(time.time() * 1000)}"
            self.page.goto(reload_url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            deadline = time.time() + 20
            while not captured and time.time() < deadline:
                self.page.wait_for_timeout(250)
        finally:
            self.page.remove_listener("response", capture)
        if not captured:
            if retry < 1:
                return self.reload(retry + 1)
            self.close()
            raise RuntimeError("Chrome không bắt được response voucher; phiên đã được đóng để lần sau mở lại")
        return captured


def direct_reload(request_list: List[Dict[str, Any]], timeout: float, minimal: bool) -> List[Dict[str, Any]]:
    results = []
    with requests.Session() as session:
        for request_data in request_list:
            headers = dict(request_data["headers"])
            if minimal:
                headers = {key: value for key, value in headers.items() if key.lower() in MINIMAL_HEADER_NAMES}
            headers["Cookie"] = request_data["cookie"]
            try:
                response = session.post(
                    request_data["url"],
                    headers=headers,
                    data=request_data["body_raw"].encode("utf-8"),
                    timeout=timeout,
                )
                try:
                    data = response.json()
                except ValueError:
                    data = {"non_json_response": response.text[:3000]}
                results.append({
                    "collection": collection_label(request_data),
                    "source": "direct_curl",
                    "status_code": response.status_code,
                    "ok": response.ok,
                    "response": data,
                })
            except requests.RequestException as exc:
                results.append({
                    "collection": collection_label(request_data),
                    "source": "direct_curl",
                    "status_code": 0,
                    "ok": False,
                    "response": {"request_error": str(exc)},
                })
    return results


def print_and_save(args: argparse.Namespace, results: List[Dict[str, Any]]) -> None:
    for index, result in enumerate(results, 1):
        output = result if args.raw else voucher_summary(result)
        print(f"\n--- Response {index}/{len(results)} | {datetime.now().isoformat(timespec='seconds')} ---")
        print(json.dumps(output, ensure_ascii=False, indent=2))
    args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Reload Shopee voucher JSON.")
    parser.add_argument("--curl-file", type=Path, help="Optional curl export override. Default uses embedded API data.")
    parser.add_argument("--output", type=Path, default=Path("shopee_vouchers_latest.json"))
    parser.add_argument("--interval", type=float, default=0, help="Reload interval in seconds; 0 runs once.")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--minimal", action="store_true")
    parser.add_argument("--raw", action="store_true")
    parser.add_argument("--mode", choices=("browser", "auto", "direct"), default="browser")
    args = parser.parse_args()

    if args.curl_file:
        if not args.curl_file.exists():
            print(f"Không tìm thấy file curl: {args.curl_file}", file=sys.stderr)
            return 2
        request_list = parse_curl_requests(args.curl_file.read_text(encoding="utf-8"))
        source_label = str(args.curl_file)
    else:
        request_list = embedded_requests()
        source_label = "dữ liệu nhúng trong file Python"
    if not request_list:
        print("Không tìm thấy curl request hợp lệ.", file=sys.stderr)
        return 2
    print(f"Đã đọc {len(request_list)} request từ {source_label}. Chế độ: {args.mode}")

    browser = BrowserVoucherReloader(request_list, args.timeout) if args.mode in {"browser", "auto"} else None
    try:
        while True:
            try:
                results = direct_reload(request_list, args.timeout, args.minimal) if args.mode != "browser" else []
                blocked = any((row.get("response") or {}).get("error") == 90309999 for row in results)
                if args.mode == "browser" or (args.mode == "auto" and blocked):
                    if blocked:
                        print("Curl bị 90309999, chuyển sang Chrome persistent...")
                    assert browser is not None
                    results = browser.reload()
                print_and_save(args, results)
            except Exception as exc:
                print(f"Lỗi reload: {exc}", file=sys.stderr)
                if browser:
                    browser.close()
            if args.interval <= 0:
                break
            print(f"\nReload sau {args.interval:g} giây. Nhấn Ctrl+C để dừng.")
            try:
                time.sleep(args.interval)
            except KeyboardInterrupt:
                break
    finally:
        if browser:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
