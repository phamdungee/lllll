import os, re

base_dir = os.path.dirname(os.getcwd())
files = {
    'index.html': os.path.join(base_dir, 'index.html'),
    'tien_ich.html': os.path.join(base_dir, 'tien_ich.html'),
    'index.js': 'index.js',
    'bot.py': 'bot.py'
}

for name, path in files.items():
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8', errors='ignore') as f:
            lines = f.readlines()
        print(f"=== {name} ===")
        for i, l in enumerate(lines, 1):
            if re.search(r'đăng nhập Telegram|mất kết nối|dang nhap telegram|mat ket noi|Vui lòng đăng nhập', l, re.I):
                safe_line = l.strip()[:120].encode('ascii', 'ignore').decode('ascii')
                print(f"Line {i}: {safe_line}")
