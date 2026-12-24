"""สถานีจำลอง (เหมือนเว็บ nginx บน Pi): /manifest.json + /files/<รอบ>/<ไฟล์> มีรหัสผ่าน รองรับ Range
จำลองเน็ตหลุดกลางไฟล์ (drop_once) และไฟล์เสีย (corrupt) ได้ — ใช้ทั้งในชุดทดสอบและ demo_station.py"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import threading
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
from PIL import Image

USER, PASSWORD = "meteor", "test-password-123"
SAT_FILES = [
    "decoded_meteor_m2-x_lrpt/MSU-MR/msu_mr_rgb_MCIR.png",
    "decoded_meteor_m2-x_lrpt/MSU-MR/msu_mr_rgb_MCIR_corrected.png",
    "decoded_meteor_m2-x_lrpt/MSU-MR/msu_mr_rgb_AVHRR_221_False_Color.png",
    "decoded_meteor_m2-x_lrpt/MSU-MR/MSU-MR-1.png",
]


def png_bytes(kind: str = "good", seed: int = 0, w: int = 320, h: int = 900) -> bytes:
    rng = np.random.default_rng(seed)
    base = rng.integers(40, 220, size=(h // 30 + 1, w // 30 + 1, 3)).astype(np.uint8)
    img = np.asarray(Image.fromarray(base).resize((w, h), Image.BILINEAR)).copy()
    img = np.clip(img.astype(int) + rng.integers(-15, 15, size=img.shape), 0, 255).astype(np.uint8)
    if kind == "missing":            # สัญญาณขาด: เส้นดำ 50%
        img[h // 4: h // 4 + h // 2] = 0
    if kind == "dark":               # ช่องแสงที่มองเห็นตอนกลางคืน
        img[:] = rng.integers(0, 4, size=img.shape)
    buf = io.BytesIO()
    Image.fromarray(img).save(buf, "PNG")
    return buf.getvalue()


class FakeStation:
    """จำลองเว็บ nginx ของ Pi: /manifest.json และ /files/<รอบ>/<path> (basic auth, Range)"""

    def __init__(self, root: Path, host: str = "127.0.0.1", port: int = 0, user: str = "", password: str = ""):
        self.root = root
        self.user, self.password = user or USER, password or PASSWORD
        self.passes: dict[str, dict] = {}
        self.files: dict[str, bytes] = {}
        self.requests: list[dict] = []
        self.drop_once: set[str] = set()        # ตัดการเชื่อมต่อกลางไฟล์ 1 ครั้ง
        self.corrupt: set[str] = set()          # ส่งเนื้อหาผิด (sha ไม่ตรง)
        self.keep_days = 30
        st = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                st.requests.append({"path": self.path, "range": self.headers.get("Range")})
                auth = self.headers.get("Authorization", "")
                want = "Basic " + base64.b64encode(f"{st.user}:{st.password}".encode()).decode()
                if auth != want:
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="x"')
                    self.end_headers()
                    return
                path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
                if path == "/manifest.json":
                    body = json.dumps(st.manifest()).encode()
                elif path.startswith("/files/") and path[len("/files/"):] in st.files:
                    key = path[len("/files/"):]
                    body = st.files[key]
                    if key in st.corrupt:
                        body = b"X" * len(body)
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                start = 0
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    a, _, b = rng[6:].partition("-")
                    start = int(a)
                    end = int(b) if b else len(body) - 1
                    chunk = body[start:end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{start + len(chunk) - 1}/{len(body)}")
                else:
                    chunk = body
                    self.send_response(200)
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                if path.startswith("/files/") and key in st.drop_once and start == 0:
                    st.drop_once.discard(key)
                    self.wfile.write(chunk[: len(chunk) // 2])
                    self.wfile.flush()
                    self.connection.shutdown(2)
                    return
                self.wfile.write(chunk)

        self.server = ThreadingHTTPServer((host, port), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add_pass(self, pid: str, aos: str, sat: str = "METEOR-M2 4", success: bool = True, el: float = 55.1234,
                 files: dict[str, bytes] | None = None, expires_in_days: float | None = 25) -> None:
        if files is None:
            files = {p: png_bytes("good", seed=hash((pid, p)) % 1000) for p in SAT_FILES}
            files["decoded_meteor_m2-x_lrpt/meteor_m2-x_lrpt.cadu"] = b"cadu" * 500
            files["summary.json"] = json.dumps({"satellite": sat, "success": success}).encode()
            files["waterfall.png"] = png_bytes("good", seed=7, w=200, h=300)
        for rel, data in files.items():
            self.files[f"{pid}/{rel}"] = data
        exp = (datetime.now(timezone.utc) + timedelta(days=expires_in_days)).isoformat() \
            if expires_in_days is not None else None
        aos_t = datetime.fromisoformat(aos)
        self.passes[pid] = {
            "id": pid, "satellite": sat, "norad_id": 59051, "aos": aos,
            "los": (aos_t + timedelta(minutes=11)).isoformat(), "max_elevation_deg": el, "frequency_mhz": 137.9,
            "success": success, "pipeline": "meteor_m2-x_lrpt", "signal_db": 8.1234, "expires_at": exp,
            "files": [{"path": rel, "kind": _kind(rel), "size": len(d), "sha256": hashlib.sha256(d).hexdigest(),
                       "mtime": aos} for rel, d in files.items()],
        }

    def manifest(self) -> dict:
        return {"schema": "meteor-rx/manifest/v1", "generated_at": datetime.now(timezone.utc).isoformat(),
                "station": {"latitude": 13.7, "longitude": 100.7}, "keep_passes_days": self.keep_days,
                "files_base": "files/", "passes": list(self.passes.values())}

    def file_gets(self) -> list[dict]:
        return [r for r in self.requests if r["path"].startswith("/files/")]

    def close(self):
        self.server.shutdown()


def _kind(rel: str) -> str:
    if rel.endswith(".cadu"):
        return "cadu"
    if rel == "waterfall.png":
        return "waterfall"
    if rel.endswith(".png"):
        return "image"
    return "meta"
