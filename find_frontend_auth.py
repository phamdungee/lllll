import os, re

base_dir = os.path.dirname(os.getcwd())
for fname in ["index.html", "tien_ich.html"]:
    fpath = os.path.join(base_dir, fname)
    if not os.path.exists(fpath):
        fpath = fname
    if os.path.exists(fpath):
        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
        print(f"=== {fname} ===")
        for i, l in enumerate(lines, 1):
            if re.search(r'telegram|login|auth|require_login|is_logged_in|checklogin', l, re.I):
                safe_line = l.strip()[:110].encode('ascii', 'ignore').decode('ascii')
                print(f"Line {i}: {safe_line}")
