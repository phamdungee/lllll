#!/usr/bin/env bash
set -e

echo "Khởi chạy Node.js Express API Server..."
node index.js &
NODE_PID=$!

echo "Khởi chạy Python Telegram Bot..."
python bot.py &
BOT_PID=$!

wait -n
exit $?
