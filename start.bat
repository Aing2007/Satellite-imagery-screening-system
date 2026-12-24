@echo off
chcp 65001 >nul
rem Windows: double-click this file to open the program
cd /d "%~dp0"
set PYTHONUTF8=1
set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY goto nopython
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto nopython
if not exist ".venv\Scripts\python.exe" (
  echo สร้างสภาพแวดล้อม Python ครั้งแรก...
  %PY% -m venv .venv
  if errorlevel 1 goto fail
)
".venv\Scripts\python.exe" scripts\ensure_deps.py
if errorlevel 1 goto fail
echo.
echo เปิดคลังภาพดาวเทียม METEOR... ปิดโปรแกรมได้โดยปิดหน้าต่างนี้
".venv\Scripts\python.exe" -m app %*
goto end
:nopython
echo ไม่พบ Python 3.10 ขึ้นไป
echo ติดตั้งจาก https://www.python.org/downloads/windows/ แล้วติ๊ก "Add python.exe to PATH" ตอนติดตั้ง
goto end
:fail
echo ติดตั้งไม่สำเร็จ - ตรวจอินเทอร์เน็ตแล้วลองเปิดใหม่
:end
pause
