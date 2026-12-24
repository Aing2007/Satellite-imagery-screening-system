"""ติดตั้ง/อัปเดตไลบรารีใน .venv เฉพาะเมื่อ requirements.txt เปลี่ยน (เรียกจาก start.*)"""
import hashlib
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
req = root / "requirements.txt"
stamp = Path(sys.prefix) / ".req-hash"
want = hashlib.sha256(req.read_bytes()).hexdigest()
if stamp.exists() and stamp.read_text().strip() == want:
    sys.exit(0)
print("กำลังติดตั้งไลบรารีที่จำเป็น (ครั้งแรกอาจใช้เวลา 1–3 นาที ต้องต่ออินเทอร์เน็ต)…", flush=True)
r = subprocess.call([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", str(req)])
if r != 0:
    print("\n❌ ติดตั้งไลบรารีไม่สำเร็จ — ตรวจอินเทอร์เน็ตแล้วเปิดโปรแกรมใหม่อีกครั้ง", flush=True)
    sys.exit(r)
stamp.write_text(want)
print("ติดตั้งเสร็จ", flush=True)
