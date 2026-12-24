"""เชื่อมต่อสถานีรับภาพ (เว็บ nginx บน Pi): อ่าน manifest.json และดาวน์โหลดไฟล์แบบตรวจ sha256 + ต่อจากจุดเดิมได้"""
from __future__ import annotations

import base64
import hashlib
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PROBE_TIMEOUT = 4
CHUNK = 1 << 16
_chosen: dict = {"url": None, "at": 0.0}


class StationError(Exception):
    """ข้อผิดพลาดที่อธิบายเป็นภาษาไทยแล้ว"""


class Cancelled(Exception):
    pass


def _headers(cfg: dict) -> dict:
    st = cfg["station"]
    h = {"User-Agent": "meteor-viewer/1.0", "Cache-Control": "no-cache"}
    if st.get("username") or st.get("password"):
        tok = base64.b64encode(f'{st.get("username", "")}:{st.get("password", "")}'.encode()).decode()
        h["Authorization"] = f"Basic {tok}"
    return h


def explain(e: Exception) -> str:
    if isinstance(e, StationError):
        return str(e)
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 401:
            return "รหัสผ่านเว็บของสถานีไม่ถูกต้อง (HTTP 401) — แก้ที่หน้าตั้งค่า"
        if e.code == 404:
            return "ไม่พบไฟล์บนสถานี (HTTP 404) — ถ้าเป็น manifest.json ให้อัปเดต gallery.py บน Pi ก่อน"
        if e.code in (502, 503, 504):
            return f"สถานีตอบกลับผิดพลาด (HTTP {e.code}) — Pi อาจปิดอยู่หรือ nginx ไม่ทำงาน"
        return f"สถานีตอบกลับผิดพลาด (HTTP {e.code})"
    reason = getattr(e, "reason", e)
    if isinstance(reason, ssl.SSLError):
        return f"เชื่อมต่อแบบปลอดภัย (HTTPS) ไม่ได้: {reason}"
    if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in str(reason):
        return "สถานีไม่ตอบภายในเวลาที่กำหนด (เน็ตช้าหรือ Pi ไม่ได้ออนไลน์)"
    if isinstance(reason, socket.gaierror):
        return "หาชื่อเครื่องสถานีไม่เจอ (ไม่มีเน็ต หรือไม่ได้อยู่ในวงแลน/Tailscale เดียวกัน)"
    if isinstance(reason, ConnectionRefusedError):
        return "สถานีปฏิเสธการเชื่อมต่อ (ยังไม่เปิดเว็บในวงแลน หรือพอร์ตไม่ถูก)"
    return f"เชื่อมต่อสถานีไม่ได้: {reason}"


def _get(url: str, cfg: dict, timeout: float, extra: dict | None = None):
    req = urllib.request.Request(url, headers={**_headers(cfg), **(extra or {})})
    return urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 — url มาจากค่าตั้งของผู้ใช้


def base_urls(cfg: dict) -> list[str]:
    return [u.rstrip("/") + "/" for u in cfg["station"].get("urls") or [] if str(u).strip()]


def probe(cfg: dict, force: bool = False) -> dict:
    """หาที่อยู่ที่ใช้ได้ตามลำดับ — คืน {online, url, errors:[{url, error}]}"""
    urls = base_urls(cfg)
    if not urls:
        return {"online": False, "url": None, "errors": [{"url": "", "error": "ยังไม่ได้ตั้งที่อยู่สถานี (หน้าตั้งค่า)"}]}
    if not force and _chosen["url"] in urls and time.time() - _chosen["at"] < 300:
        return {"online": True, "url": _chosen["url"], "errors": []}
    errors = []
    for u in urls:
        try:
            with _get(u + "manifest.json", cfg, PROBE_TIMEOUT, {"Range": "bytes=0-0"}) as r:
                r.read(1)
            _chosen.update(url=u, at=time.time())
            return {"online": True, "url": u, "errors": errors}
        except urllib.error.HTTPError as e:
            if e.code == 401:      # ต่อได้ แต่รหัสผิด — ไม่ต้องลองที่อยู่อื่น
                return {"online": False, "url": u, "auth_error": True, "errors": [*errors, {"url": u, "error": explain(e)}]}
            errors.append({"url": u, "error": explain(e)})
        except Exception as e:  # noqa: BLE001
            errors.append({"url": u, "error": explain(e)})
    _chosen.update(url=None, at=0.0)
    return {"online": False, "url": None, "errors": errors}


def fetch_manifest(cfg: dict) -> tuple[dict, str]:
    pr = probe(cfg)
    if not pr["online"]:
        raise StationError(pr["errors"][-1]["error"] if pr["errors"] else "เชื่อมต่อสถานีไม่ได้")
    url = pr["url"]
    try:
        with _get(url + "manifest.json", cfg, cfg["station"].get("timeout_s", 30)) as r:
            doc = json.loads(r.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        _chosen.update(url=None, at=0.0)
        raise StationError(explain(e)) from e
    if not str(doc.get("schema", "")).startswith("meteor-rx/manifest/"):
        raise StationError("manifest.json จากสถานีมีรูปแบบไม่ถูกต้อง")
    return doc, url


def file_url(base: str, manifest: dict, pass_id: str, rel: str) -> str:
    fb = manifest.get("files_base", "files/")
    return base + fb + "/".join(urllib.parse.quote(p) for p in [pass_id, *rel.split("/")])


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(cfg: dict, url: str, part: Path, size: int, sha256: str,
             progress=None, cancelled=lambda: False) -> Path:
    """ดาวน์โหลดลง part (ต่อจากที่ค้างไว้ได้ด้วย Range) แล้วตรวจขนาด + sha256
    ถ้าไม่ตรง ลบทิ้งแล้วโยน StationError — ไฟล์ที่ผ่านการตรวจเท่านั้นที่ได้ไปต่อ"""
    part.parent.mkdir(parents=True, exist_ok=True)
    have = part.stat().st_size if part.exists() else 0
    if have > size:
        part.unlink()
        have = 0
    if have < size:
        extra = {"Range": f"bytes={have}-"} if have else {}
        try:
            with _get(url, cfg, cfg["station"].get("timeout_s", 30), extra) as r:
                if have and r.status != 206:          # เซิร์ฟเวอร์ไม่รองรับ Range → เริ่มใหม่
                    have = 0
                    mode = "wb"
                else:
                    mode = "ab" if have else "wb"
                with open(part, mode) as f:
                    while True:
                        if cancelled():
                            raise Cancelled()
                        b = r.read(CHUNK)
                        if not b:
                            break
                        f.write(b)
                        if progress:
                            progress(len(b))
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            raise StationError(explain(e)) from e
    got = part.stat().st_size
    if got != size:
        raise StationError(f"ไฟล์ไม่ครบ ({got:,} จาก {size:,} ไบต์) — จะดึงต่อในรอบถัดไป")
    digest = sha256_file(part)
    if digest != sha256:
        part.unlink(missing_ok=True)
        raise StationError("sha256 ไม่ตรง (ไฟล์เสียระหว่างทาง) — ลบทิ้งแล้ว จะดึงใหม่")
    return part
