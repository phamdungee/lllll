import re

with open("index.js", "r", encoding="utf-8", errors="ignore") as f:
    lines = f.readlines()

for i, l in enumerate(lines, 1):
    if any(k in l for k in ["express.static", "sendFile", "tien_ich", "index.html", "/api/shopee/phone/check", "/api/product/inspect"]):
        print(f"{i}: {l.strip()[:100]}")
