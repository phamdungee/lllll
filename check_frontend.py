import glob, os, re

base_dir = os.path.dirname(os.getcwd())
files = [
    os.path.join(base_dir, "index.html"),
    os.path.join(base_dir, "tien_ich.html"),
    os.path.join(os.getcwd(), "index.html"),
    os.path.join(os.getcwd(), "tien_ich.html"),
]

for fpath in files:
    if os.path.exists(fpath):
        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
        apis = re.findall(r'/api/[a-zA-Z0-9_/-]+', text)
        fname = os.path.basename(fpath)
        print(f"=== {fname} ===")
        print("APIs found:", sorted(list(set(apis))))
