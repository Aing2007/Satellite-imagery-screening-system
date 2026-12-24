"""AI จำแนกภาพ good/bad ด้วยไฟล์โมเดล .pt จากการเทรน (Colab หรือสคริปต์เทรนบนเครื่อง)

ผล AI แสดง "คู่กับ" ผลคัดเดิมเท่านั้น — ไม่เปลี่ยนผลคัดเดิม (quality_label) และไม่แตะผลที่ผู้ใช้ตั้งเอง (manual_label)
ต้องติดตั้ง torch + timm ก่อน (หน้า "AI" → ติดตั้งส่วน AI หรือ pip install -r requirements-ai.txt)
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import logging
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import db, library
from .config import APP_DIR

log = logging.getLogger("meteor-viewer")
MODEL_NAME = "model_satellite_quality.pt"
LABELS_TH = {"good": "ใช้ได้", "bad": "ใช้ไม่ได้", "error": "เปิดภาพไม่ได้"}
MAX_UPLOAD = 2 * 1024 ** 3

_lock = threading.Lock()
_model_cache: dict = {"key": None, "model": None, "cfg": None, "device": None}
_info_cache: dict = {"sig": None, "id": None, "info": None}


# ---------------------------------------------------------------- สถานะ
def deps() -> dict:
    importlib.invalidate_caches()
    ok = importlib.util.find_spec("torch") is not None and importlib.util.find_spec("timm") is not None
    out = {"installed": ok, "torch": None, "timm": None}
    if ok:
        try:
            import timm
            import torch
            out.update(torch=torch.__version__, timm=timm.__version__)
        except Exception as e:  # noqa: BLE001
            out.update(installed=False, error=str(e))
    return out


def model_dir() -> Path:
    d = library.paths_cache()["root"] / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def model_path() -> Path:
    return model_dir() / MODEL_NAME


def _sha16(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def read_info(path: Path) -> dict:
    """อ่านค่าตั้งในไฟล์ .pt (ตรวจรูปแบบด้วย) — ต้องมี torch"""
    import torch
    ckpt = torch.load(str(path), map_location="cpu", weights_only=True)
    if not isinstance(ckpt, dict) or ckpt.get("format") != "satq-1" or "config" not in ckpt:
        raise ValueError("ไฟล์นี้ไม่ใช่โมเดลจากโน้ตบุ๊ก/สคริปต์เทรนจำแนกภาพดาวเทียม (รูปแบบ satq-1)")
    return ckpt["config"]


def current() -> dict | None:
    """ข้อมูลโมเดลที่ติดตั้งอยู่ (cache ตามขนาดและเวลาไฟล์ ไม่อ่านไฟล์ใหญ่ซ้ำทุกครั้ง)"""
    p = model_path()
    if not p.exists():
        _info_cache.update(sig=None, id=None, info=None)
        return None
    st = p.stat()
    sig = (st.st_size, st.st_mtime_ns)
    if _info_cache["sig"] != sig:
        info = None
        if deps()["installed"]:
            try:
                info = read_info(p)
            except Exception as e:  # noqa: BLE001
                info = {"error": str(e)}
        _info_cache.update(sig=sig, id=_sha16(p), info=info)
    return {"id": _info_cache["id"], "info": _info_cache["info"], "size": st.st_size,
            "installed_at": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(timespec="seconds")}


def threshold(cfg: dict, model: dict | None = None) -> float | None:
    t = (cfg.get("ai") or {}).get("threshold")
    if t is not None:
        return float(t)
    model = model or current()
    if model and model.get("info") and "threshold" in model["info"]:
        return float(model["info"]["threshold"])
    return None


def active(cfg: dict) -> bool:
    m = current()
    return bool((cfg.get("ai") or {}).get("enabled", True) and m and m.get("info")
                and "error" not in m["info"] and deps()["installed"])


def summary(cfg: dict) -> dict:
    m = current()
    r = db.one("""SELECT COUNT(*) total,
                  SUM(CASE WHEN ai_label='good' THEN 1 ELSE 0 END) good,
                  SUM(CASE WHEN ai_label='bad' THEN 1 ELSE 0 END) bad,
                  SUM(CASE WHEN ai_label='error' THEN 1 ELSE 0 END) err,
                  SUM(CASE WHEN ai_label IS NULL THEN 1 ELSE 0 END) pending
                  FROM files WHERE kind='image'""") or {}
    return {"enabled": bool((cfg.get("ai") or {}).get("enabled", True)), "active": active(cfg),
            "model_present": bool(m), "model_error": (m or {}).get("info", {}).get("error") if m and m.get("info") else None,
            "threshold": threshold(cfg, m), "counts": {k: int(v or 0) for k, v in r.items()}}


def agreement() -> dict:
    """เทียบผล AI กับผลคัดเดิม และกับผลที่ผู้ใช้ตั้งเอง (ใช้ดูว่า AI เชื่อถือได้แค่ไหน)"""
    vs_rule = {}
    for r in db.rows("""SELECT ai_label, COALESCE(manual_label, quality_label, 'review') lab, COUNT(*) n
                        FROM files WHERE kind='image' AND ai_label IN ('good','bad') GROUP BY 1, 2"""):
        vs_rule.setdefault(r["ai_label"], {})[r["lab"]] = r["n"]
    man = db.rows("""SELECT ai_label, manual_label, COUNT(*) n FROM files
                     WHERE kind='image' AND ai_label IN ('good','bad') AND manual_label IN ('pass','fail') GROUP BY 1, 2""")
    total = sum(r["n"] for r in man)
    agree = sum(r["n"] for r in man if (r["ai_label"], r["manual_label"]) in (("good", "pass"), ("bad", "fail")))
    return {"vs_rule": vs_rule,
            "vs_manual": {"n": total, "agree": agree, "rate": (agree / total) if total else None,
                          "cells": {f"{r['ai_label']}|{r['manual_label']}": r["n"] for r in man}}}


# ---------------------------------------------------------------- ติดตั้งโมเดล
def install_model(cfg: dict, src: Path) -> dict:
    """ตรวจไฟล์ .pt แล้วย้ายเข้าที่ (ล้างผล AI เดิมทั้งหมด เพราะเป็นของโมเดลเก่า)"""
    if not deps()["installed"]:
        src.unlink(missing_ok=True)
        raise RuntimeError("ยังไม่ได้ติดตั้งส่วน AI (torch, timm) — กด \"ติดตั้งส่วน AI\" ก่อน")
    try:
        info = read_info(src)
        from . import satq_model
        satq_model.load_model(src)           # โหลดจริงหนึ่งครั้ง ตรวจว่าโครงโมเดลตรงกับน้ำหนัก
    except Exception as e:  # noqa: BLE001
        src.unlink(missing_ok=True)
        raise ValueError(f"ใช้ไฟล์นี้ไม่ได้: {e}") from e
    dst = model_path()
    os.replace(src, dst)
    with _lock:
        _model_cache.update(key=None, model=None, cfg=None, device=None)
    _info_cache.update(sig=None)
    db.run("UPDATE files SET ai_p_good=NULL, ai_label=NULL, ai_model=NULL, ai_at=NULL")
    return {"info": info, **(current() or {})}


def remove_model() -> None:
    model_path().unlink(missing_ok=True)
    with _lock:
        _model_cache.update(key=None, model=None, cfg=None, device=None)
    _info_cache.update(sig=None)
    db.run("UPDATE files SET ai_p_good=NULL, ai_label=NULL, ai_model=NULL, ai_at=NULL")


# ---------------------------------------------------------------- จำแนกภาพ
def _device(pref: str):
    import torch
    if pref in ("cpu", "cuda", "mps"):
        return torch.device(pref)
    if torch.cuda.is_available():
        return torch.device("cuda")
    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


def get_model(cfg: dict):
    m = current()
    if not m:
        raise RuntimeError("ยังไม่ได้ติดตั้งไฟล์โมเดล .pt")
    pref = (cfg.get("ai") or {}).get("device", "auto")
    with _lock:
        if _model_cache["key"] != (m["id"], pref):
            from . import satq_model
            model, mcfg = satq_model.load_model(model_path())
            dev = _device(pref)
            try:
                model = model.to(dev)
            except Exception as e:  # noqa: BLE001
                log.warning("ย้ายโมเดลไป %s ไม่ได้ (%s) — ใช้ CPU แทน", dev, e)
                import torch
                dev = torch.device("cpu")
                model = model.to(dev)
            _model_cache.update(key=(m["id"], pref), model=model, cfg=mcfg, device=dev)
            log.info("โหลดโมเดล AI %s (%s) บน %s", mcfg.get("model"), m["id"], dev)
        return _model_cache["model"], _model_cache["cfg"], _model_cache["device"], m["id"]


def classify(cfg: dict, rows: list[dict], progress=None, cancelled=lambda: False) -> tuple[int, list[dict]]:
    """จำแนกภาพตามแถวใน files (เฉพาะ kind=image) คืน (จำนวนที่ทำ, ข้อผิดพลาด)"""
    import torch
    from . import satq_model
    model, mcfg, dev, mid = get_model(cfg)
    thr = threshold(cfg)
    size, cms = int(mcfg["img_size"]), int(mcfg["cache_max_side"])
    bs = max(1, int((cfg.get("ai") or {}).get("batch", 8)))
    lib = library.paths_cache()["library"]
    done, errors = 0, []
    rows = [r for r in rows if r["kind"] == "image"]
    for i in range(0, len(rows), bs):
        if cancelled():
            break
        chunk, xs, ok = rows[i:i + bs], [], []
        for r in chunk:
            try:
                with Image_open(lib / r["local_path"]) as im:
                    xs.append(satq_model.to_input(satq_model.prepare(im, cms), size))
                ok.append(r)
            except Exception as e:  # noqa: BLE001
                errors.append({"file": r["local_path"], "error": f"เปิดภาพไม่ได้: {e}"})
                db.run("UPDATE files SET ai_p_good=NULL, ai_label='error', ai_model=?, ai_at=? WHERE id=?",
                       (mid, library.now_utc(), r["id"]))
        if xs:
            with torch.no_grad():
                p = model(torch.stack(xs).to(dev)).float().cpu().numpy()
            now = library.now_utc()
            with db._lock, db.conn() as c:
                for r, v in zip(ok, p):
                    v = float(v)
                    c.execute("UPDATE files SET ai_p_good=?, ai_label=?, ai_model=?, ai_at=? WHERE id=?",
                              (round(v, 6), "good" if v >= thr else "bad", mid, now, r["id"]))
        done += len(chunk)
        if progress:
            progress(done)
    return done, errors


def Image_open(path: Path):  # noqa: N802 — แยกไว้ให้ทดสอบได้
    from PIL import Image
    return Image.open(path)


def pending_rows(scope: str = "missing", file_ids: list[int] | None = None) -> list[dict]:
    if file_ids:
        ids = [int(i) for i in file_ids][:50000]
        return db.rows(f"SELECT * FROM files WHERE kind='image' AND id IN ({','.join('?' * len(ids))})", ids)
    if scope == "all":
        return db.rows("SELECT * FROM files WHERE kind='image' ORDER BY id")
    return db.rows("SELECT * FROM files WHERE kind='image' AND ai_label IS NULL ORDER BY id")


def relabel(cfg: dict) -> int:
    """เปลี่ยนป้ายตาม threshold ใหม่ จากความน่าจะเป็นที่คำนวณไว้แล้ว (ไม่ต้องรันโมเดลใหม่)"""
    thr = threshold(cfg)
    if thr is None:
        return 0
    with db._lock, db.conn() as c:
        cur = c.execute("""UPDATE files SET ai_label = CASE WHEN ai_p_good >= ? THEN 'good' ELSE 'bad' END
                           WHERE ai_p_good IS NOT NULL""", (thr,))
        return cur.rowcount


def run_job(cfg: dict, jid: int, params: dict, cancelled) -> tuple[str, str, list]:
    if not active(cfg):
        return "failed", "AI ยังไม่พร้อม: ต้องติดตั้งส่วน AI, ใส่ไฟล์โมเดล และเปิดใช้งานในหน้า AI", []
    rows = pending_rows(params.get("scope", "missing"), params.get("file_ids"))
    db.run("UPDATE jobs SET total_files=? WHERE id=?", (len(rows), jid))
    if not rows:
        return "done", "ไม่มีภาพที่ต้องจำแนก", []

    def prog(n):
        db.run("UPDATE jobs SET done_files=?, message=? WHERE id=?", (n, f"จำแนกแล้ว {n}/{len(rows)} ภาพ", jid))

    n, errors = classify(cfg, rows, prog, cancelled)
    if cancelled():
        return "cancelled", f"ยกเลิกแล้ว (จำแนกไป {n} ภาพ)", errors
    s = summary(cfg)["counts"]
    msg = f"จำแนก {n} ภาพ · ในคลังตอนนี้ AI ว่าใช้ได้ {s['good']} / ใช้ไม่ได้ {s['bad']}"
    return ("partial" if errors else "done"), msg, errors


def maybe_auto(cfg: dict) -> int | None:
    """หลังดึงภาพหรือรับภาพจาก Pi: ถ้าเปิด AI อัตโนมัติและมีภาพที่ยังไม่จำแนก → เข้าคิว"""
    from . import jobs
    if not (cfg.get("ai") or {}).get("auto_run", True) or not active(cfg):
        return None
    if db.one("SELECT id FROM jobs WHERE kind='ai_classify' AND status IN ('queued','running')"):
        return None
    if not db.one("SELECT id FROM files WHERE kind='image' AND ai_label IS NULL LIMIT 1"):
        return None
    return jobs.enqueue("ai_classify", "AI จำแนกภาพใหม่ (อัตโนมัติ)", {"scope": "missing", "auto": True})


# ---------------------------------------------------------------- ติดตั้ง torch + timm
def install_deps(jid: int, cancelled) -> tuple[str, str, list]:
    req = APP_DIR / "requirements-ai.txt"
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-r", str(req)]
    db.run("UPDATE jobs SET message=? WHERE id=?", ("กำลังดาวน์โหลด PyTorch และ timm (หลายร้อย MB อาจใช้ 2–10 นาที)…", jid))
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace")
    except OSError as e:
        return "failed", f"เรียก pip ไม่ได้: {e}", []
    tail: list[str] = []
    for line in proc.stdout:  # type: ignore[union-attr]
        line = line.strip()
        if line:
            tail = (tail + [line])[-30:]
            db.run("UPDATE jobs SET message=? WHERE id=?", (line[-300:], jid))
        if cancelled():
            proc.terminate()
            return "cancelled", "ยกเลิกการติดตั้ง", []
    code = proc.wait()
    importlib.invalidate_caches()
    _info_cache.update(sig=None)
    if code != 0 or not deps()["installed"]:
        return "failed", "ติดตั้งไม่สำเร็จ — ตรวจอินเทอร์เน็ตแล้วลองใหม่ (รายละเอียดด้านล่าง)", [{"error": t} for t in tail[-10:]]
    d = deps()
    return "done", f"ติดตั้งเสร็จ: torch {d['torch']} · timm {d['timm']}", []
