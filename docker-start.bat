@echo off
chcp 65001 >nul
rem Windows: double-click to open via Docker
cd /d "%~dp0"
where docker >nul 2>nul
if errorlevel 1 (
  echo ไม่พบ Docker - ติดตั้ง Docker Desktop ก่อน: https://www.docker.com/products/docker-desktop/
  goto end
)
docker info >nul 2>nul
if errorlevel 1 (
  echo Docker ยังไม่ทำงาน - เปิดแอป Docker Desktop แล้วรอจนขึ้นว่า running
  goto end
)
if not exist config.yaml copy config.example.yaml config.yaml >nul
if not exist data mkdir data
echo กำลังเปิดผ่าน Docker ครั้งแรกจะสร้าง image 1-3 นาที...
docker compose up -d --build
if errorlevel 1 goto end
powershell -NoProfile -Command "for($i=0;$i -lt 60;$i++){try{Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/api/status -TimeoutSec 2 | Out-Null; break}catch{Start-Sleep 1}}"
start "" http://127.0.0.1:8765/
echo เปิดแล้วที่ http://127.0.0.1:8765/ - ปิดหน้าต่างนี้ได้ ปิดโปรแกรมด้วยคำสั่ง docker compose down
:end
pause
