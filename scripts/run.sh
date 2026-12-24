#!/usr/bin/env bash
# ใช้ร่วมกันระหว่าง start.command (Mac) และ start.sh (Linux)
set -u
cd "$(dirname "$0")/.."

PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
        PY="$c"; break
    fi
done
if [ -z "$PY" ]; then
    echo "❌ ไม่พบ Python 3.10 ขึ้นไป"
    if [ "$(uname)" = "Darwin" ]; then
        echo "   ติดตั้งจาก https://www.python.org/downloads/macos/ แล้วเปิดไฟล์นี้อีกครั้ง"
    else
        echo "   ติดตั้งด้วย: sudo apt install python3 python3-venv"
    fi
    read -r -p "กด Enter เพื่อปิด" _; exit 1
fi

if [ ! -x .venv/bin/python ]; then
    echo "สร้างสภาพแวดล้อม Python (.venv) ครั้งแรก…"
    if ! "$PY" -m venv .venv; then
        rm -rf .venv
        echo "❌ สร้าง .venv ไม่ได้ — บน Ubuntu/Debian/Raspberry Pi OS ให้รัน: sudo apt install python3-venv"
        read -r -p "กด Enter เพื่อปิด" _; exit 1
    fi
fi
.venv/bin/python scripts/ensure_deps.py || { read -r -p "กด Enter เพื่อปิด" _; exit 1; }

echo
echo "เปิดคลังภาพดาวเทียม METEOR… (ปิดโปรแกรม: ปิดหน้าต่างนี้ หรือกด Ctrl+C)"
.venv/bin/python -m app "$@"
