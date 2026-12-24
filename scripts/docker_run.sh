#!/usr/bin/env bash
# เปิดผ่าน Docker แล้วเปิดเว็บให้อัตโนมัติ (Mac/Linux) — เรียกจาก docker-start.command / docker-start.sh
set -u
cd "$(dirname "$0")/.."
command -v docker >/dev/null || { echo "❌ ไม่พบ Docker — ติดตั้ง Docker Desktop ก่อน: https://www.docker.com/products/docker-desktop/"; read -r -p "กด Enter เพื่อปิด" _; exit 1; }
docker info >/dev/null 2>&1 || { echo "❌ Docker ยังไม่ทำงาน — เปิดแอป Docker Desktop แล้วรอจนขึ้นว่า running"; read -r -p "กด Enter เพื่อปิด" _; exit 1; }
[ -f config.yaml ] || cp config.example.yaml config.yaml
mkdir -p data
export UID GID="$(id -g)"
echo "กำลังเปิดผ่าน Docker (ครั้งแรกจะสร้าง image 1–3 นาที)…"
docker compose up -d --build || { read -r -p "กด Enter เพื่อปิด" _; exit 1; }
for _ in $(seq 1 60); do
    curl -fs http://127.0.0.1:8765/api/status >/dev/null 2>&1 && break
    sleep 1
done
URL=http://127.0.0.1:8765/
if [ "$(uname)" = "Darwin" ]; then open "$URL"; else xdg-open "$URL" >/dev/null 2>&1 || echo "เปิดเบราว์เซอร์ไปที่ $URL"; fi
echo "เปิดแล้วที่ $URL — ปิดหน้าต่างนี้ได้ โปรแกรมยังทำงานใน Docker (ปิดด้วย: docker compose down)"
