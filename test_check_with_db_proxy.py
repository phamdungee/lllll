#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SCRIPT TEST THỰC HIỆN CHECK SĐT SỬ DỤNG TÀI KHOẢN ĐÃ CÓ PROXY TRONG DB
Cách chạy: python test_check_with_db_proxy.py [SĐT_CẦN_CHECK]
"""

import asyncio
import os
import sys
import logging
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")

import bot

async def run_test():
    phone_to_check = sys.argv[1] if len(sys.argv) > 1 else "0774391888"
    print(f"\n====================================================")
    print(f"  THUC HIEN CHECK SDT THU NGHIEM: {phone_to_check}")
    print(f"====================================================\n")

    try:
        await bot.init_db(None)
    except Exception:
        pass

    accounts = await bot.accounts_col.find({"cookie": {"$regex": "SPC_ST="}}).to_list(20)
    print(f"[1/3] Da tim thay {len(accounts)} tai khoan trong Database:")
    
    proxy_acc_found = False
    for idx, acc in enumerate(accounts, 1):
        proxy = (acc.get("proxy") or acc.get("formattedProxy") or "").strip()
        username = acc.get("username") or "NoName"
        has_proxy = "CO PROXY OK" if proxy else "Khong co Proxy"
        print(f"  {idx}. User: {username} | Status: {has_proxy} | Proxy: {proxy or 'N/A'}")
        if proxy:
            proxy_acc_found = True

    if not proxy_acc_found:
        print("\n[!] CANH BAO: Hien chua co tai khoan nao co Proxy trong DB.")
    else:
        print("\n[2/3] He thong tu dong uu tien tai khoan co Proxy de Check...")

    print(f"\n[3/3] Bat dau goi luong check Shopee cho SDT: {phone_to_check}...")
    start_time = asyncio.get_event_loop().time()
    
    result = await bot.check_shopee_lookup_primary(phone_to_check, fast_status=True)
    
    elapsed = round(asyncio.get_event_loop().time() - start_time, 2)

    print("\n====================================================")
    print("                 KET QUA CHECK SDT                  ")
    print("====================================================")
    print(f"- SDT        : {phone_to_check}")
    print(f"- Thanh cong : {result.get('success')}")
    print(f"- Thoi gian  : {elapsed}s")
    print(f"- Phuong thuc: {result.get('fallback') or result.get('source') or 'N/A'}")
    
    if result.get("success"):
        res_data = result.get("result") or {}
        print(f"- Ton tai    : {res_data.get('exists')}")
        print(f"- Username   : {res_data.get('username') or 'N/A'}")
        print(f"- Trang thai : {res_data.get('status_text') or res_data.get('status')}")
    else:
        print(f"- Loi        : {result.get('error')}")

    if result.get("attempts"):
        print("\nChi tiet cac lan thu (Attempts):")
        for att in result.get("attempts"):
            print(f"  - Source: {att.get('source')} | User: {att.get('username')} | Proxy: {att.get('formattedProxy') or att.get('proxy') or 'N/A'} | Success: {att.get('success')}")

if __name__ == "__main__":
    asyncio.run(run_test())
