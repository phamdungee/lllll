with open("index.js", "r", encoding="utf-8", errors="ignore") as f:
    text = f.read()

import re
lines = text.split("\n")
for i, l in enumerate(lines, 1):
    if "handleShopeeAccountCheckApi" in l:
        print(f"{i}: {l.strip()[:100]}")
