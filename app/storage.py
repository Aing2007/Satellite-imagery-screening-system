"""พื้นที่เก็บ: ลบภาพที่ดึงมาไว้ในเครื่องเป็นรายรอบ, ดึงกลับ, และล้างภาพย่อ

กติกา
- ลบเฉพาะไฟล์ที่โปรแกรมดึงมาเอง (มีในฐานข้อมูล) และอยู่ในโฟลเดอร์คลังภาพเท่านั้น ไฟล์อื่นที่คุณวางไว้เองไม่ถูกแตะ
- เก็บแท็ก โน้ต และผลคัดที่ตั้งเองไว้ ถ้าดึงรอบนั้นกลับมา ข้อมูลเหล่านี้จะกลับมาด้วย
- ถ้าเลือก "ไม่ต้องดึงกลับเอง" รอบนั้นจะถูกข้ามเมื่อดึงภาพ / ซิงก์อัตโนมัติ / Pi ส่งมา จนกว่าจะกด "ดึงกลับ"
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import time
from datetime import datetime
from pathlib import Path

from . import db, library

log = logging.getLogger("meteor-viewer")
JUNK = {".DS_Store", "Thumbs.db", "desktop.ini"}      # ไฟล์ที่ระบบปฏิบัติการสร้างเองในโฟลเดอร์
MAX_IDS = 5000


# ---------------------------------------------------------------- ข้อมูลประกอบ
def removed_rows(block_only: bool = False) -> dict[str, dict]:
    sql = "SELECT * FROM removed_passes" + (" WHERE block=1" if block_only else "")
    return {r["id"]: r for r in db.rows(sql)}


def blocked_ids() -> set[str]:
    return set(removed_rows(block_only=True))


def is_blocked(pid: str) -> bool:
    return bool(db.one("SELECT 1 FROM removed_passes WHERE id=? AND block=1", (pid,)))


def station_info() -> tuple[dict[str, dict], str | None]:
    """รอบที่มีบนสถานี (จาก manifest ล่าสุดที่อ่านไว้) → จำนวนวันก่อน Pi ลบ"""
    man = db.get_meta("manifest") or {}
    now = time.time()
    out = {}
    for p in man.get("passes", []):
        left = None
        if p.get("expires_at"):
            try:
                left = round((datetime.fromisoformat(p["expires_at"]).timestamp() - now) / 86400, 4)
            except ValueError:
                left = None
        out[p["id"]] = {"days_left": left}
    return out, db.get_meta("manifest_at")


def _on_station(st: dict, pid: str, known: bool) -> bool | None:
    """True = ยังอยู่บน Pi (ดึงกลับได้), False = ไม่มีแล้ว, None = ยังไม่เคยอ่านข้อมูลสถานี จึงไม่รู้"""
    if not known:
        return None
    s = st.get(pid)
    return s is not None and (s["days_left"] is None or s["days_left"] > 0)


def _dir_bytes(p: Path, pattern: str = "*") -> tuple[int, int]:
    total = n = 0
    if p.exists():
        for f in p.rglob(pattern):
            try:
                if f.is_file():
                    total += f.stat().st_size
                    n += 1
            except OSError:
                pass
    return total, n


def overview(cfg: dict) -> dict:
    pc = library.paths_cache()
    st, manifest_at = station_info()
    known = manifest_at is not None
    du = shutil.disk_usage(pc["root"])
    per = {r["pass_id"]: r for r in db.rows(
        "SELECT pass_id, COUNT(*) files, COALESCE(SUM(size),0) bytes, "
        "SUM(CASE WHEN kind='image' THEN 1 ELSE 0 END) images FROM files GROUP BY pass_id")}
    days: dict[str, dict] = {}
    for p in db.rows("SELECT id, local_date, local_time, satellite, max_el, complete, source FROM passes "
                     "ORDER BY aos_utc DESC, id DESC"):
        a = per.get(p["id"], {})
        s = st.get(p["id"])
        on = _on_station(st, p["id"], known)
        d = days.setdefault(p["local_date"], {"date": p["local_date"], "files": 0, "bytes": 0, "passes": []})
        item = {"id": p["id"], "time": p["local_time"], "satellite": p["satellite"], "max_el": p["max_el"],
                "complete": bool(p["complete"]), "source": p["source"], "files": a.get("files", 0),
                "images": a.get("images", 0), "bytes": a.get("bytes", 0),
                "on_station": on, "days_left": s["days_left"] if s else None}
        d["passes"].append(item)
        d["files"] += item["files"]
        d["bytes"] += item["bytes"]
    local = {p["id"] for d in days.values() for p in d["passes"]}
    removed = []
    for r in sorted(removed_rows().values(), key=lambda x: (x["local_date"] or "", x["local_time"] or ""), reverse=True):
        if r["id"] in local:            # กำลังดึงกลับ / ดึงกลับมาไม่ครบ → แสดงในรายการปกติ
            continue
        s = st.get(r["id"])
        saved = json.loads(r["saved"] or "{}")
        removed.append({"id": r["id"], "date": r["local_date"], "time": r["local_time"], "satellite": r["satellite"],
                        "files": r["files"], "bytes": r["bytes"], "removed_at": r["removed_at"],
                        "block": bool(r["block"]), "on_station": _on_station(st, r["id"], known),
                        "days_left": s["days_left"] if s else None,
                        "kept": len(saved.get("files", {})) + (1 if saved.get("note") else 0)})
    thumbs = _dir_bytes(pc["cache"] / "thumbs")
    previews = _dir_bytes(pc["cache"] / "previews")
    parts = _dir_bytes(pc["tmp"], "*.part")
    return {
        "disk": {"free": du.free, "total": du.total},
        "library_bytes": sum(d["bytes"] for d in days.values()),
        "cache": {"thumbs_bytes": thumbs[0] + previews[0], "thumbs_files": thumbs[1] + previews[1],
                  "parts_bytes": parts[0], "parts_files": parts[1]},
        "manifest_at": manifest_at, "days": list(days.values()), "removed": removed,
    }


# ---------------------------------------------------------------- แผนการลบ (ใช้ในหน้าต่างยืนยัน)
def clean_ids(ids) -> list[str]:
    if not isinstance(ids, list) or not ids:
        raise ValueError("ยังไม่ได้เลือกรอบ")
    if len(ids) > MAX_IDS:
        raise ValueError(f"เลือกได้ครั้งละไม่เกิน {MAX_IDS} รอบ")
    return list(dict.fromkeys(str(i) for i in ids))


def purge_plan(ids: list[str]) -> dict:
    st, manifest_at = station_info()
    known = manifest_at is not None
    found, files, size = [], 0, 0
    gone, soon = [], []
    for pid in ids:
        p = db.one("SELECT id, local_date, local_time, satellite FROM passes WHERE id=?", (pid,))
        if not p:
            continue
        a = db.one("SELECT COUNT(*) n, COALESCE(SUM(size),0) b FROM files WHERE pass_id=?", (pid,))
        found.append(pid)
        files += a["n"]
        size += a["b"]
        brief = {"id": pid, "date": p["local_date"], "time": p["local_time"], "satellite": p["satellite"]}
        s = st.get(pid)
        if not _on_station(st, pid, known):        # ไม่มีบน Pi แล้ว หรือยังไม่รู้ → ต้องยืนยันลบถาวร
            gone.append(brief)
        elif s["days_left"] is not None and s["days_left"] <= 3:
            soon.append(brief | {"days_left": s["days_left"]})
    return {"passes": len(found), "ids": found, "files": files, "bytes": size, "not_on_station": gone,
            "expiring_soon": soon, "unknown": [i for i in ids if i not in found], "manifest_at": manifest_at,
            "station_known": known}


# ---------------------------------------------------------------- ลบ
def _inside(base: Path, p: Path) -> bool:
    """p อยู่ใต้ base จริง (กัน ../ และโฟลเดอร์ที่เป็นลิงก์ชี้ออกนอกคลัง)"""
    try:
        norm = Path(os.path.normpath(p))
        return norm != base and norm.is_relative_to(base) and norm.parent.resolve().is_relative_to(base.resolve())
    except (OSError, ValueError):
        return False


def _prune(d: Path, stop: Path) -> int:
    """ลบโฟลเดอร์ว่างจากล่างขึ้นบน (ไม่เกิน stop) — คืนจำนวนไฟล์อื่นที่ยังเหลืออยู่ (ไม่ลบ)"""
    left = 0
    if not d.exists() or not _inside(stop, d):
        return 0
    for root, dirs, files in os.walk(d, topdown=False):
        r = Path(root)
        real = [f for f in files if f not in JUNK and not f.startswith("._")]
        left += len(real)
        if not real and not any((r / x).exists() for x in dirs):
            for f in files:
                try:
                    (r / f).unlink()
                except OSError:
                    pass
            try:
                r.rmdir()
            except OSError:
                pass
    return left


def _rm_if_empty(d: Path) -> None:
    """ลบโฟลเดอร์วันที่ถ้าไม่เหลืออะไรนอกจากไฟล์ที่ระบบสร้างเอง (ไม่แตะรอบอื่น)"""
    try:
        items = list(d.iterdir())
        if all(x.is_file() and (x.name in JUNK or x.name.startswith("._")) for x in items):
            for x in items:
                x.unlink()
            d.rmdir()
    except OSError:
        pass


def purge_pass(pid: str, block: bool) -> dict:
    pc = library.paths_cache()
    lib = Path(os.path.normpath(pc["library"]))
    p = db.one("SELECT * FROM passes WHERE id=?", (pid,))
    if not p:
        return {"files": 0, "bytes": 0, "left": 0, "missing": True}
    files = db.rows("SELECT id, station_path, local_path, size, tags, note, manual_label FROM files WHERE pass_id=?",
                    (pid,))
    # เก็บสิ่งที่คุณใส่เอง (รวมของเดิมจากการลบครั้งก่อน ถ้าดึงกลับมาไม่ครบ)
    old = db.one("SELECT saved FROM removed_passes WHERE id=?", (pid,))
    saved = json.loads(old["saved"]) if old and old["saved"] else {"note": "", "files": {}}
    saved["note"] = p["note"] or saved.get("note", "")
    for f in files:
        keep = {k: f[k] for k in ("tags", "note", "manual_label") if f[k]}
        if keep:
            saved.setdefault("files", {})[f["station_path"]] = keep
    total = sum(f["size"] or 0 for f in files)
    db.run("""INSERT INTO removed_passes(id,local_date,local_time,satellite,max_el,files,bytes,removed_at,block,saved)
              VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET local_date=excluded.local_date,
              local_time=excluded.local_time,satellite=excluded.satellite,max_el=excluded.max_el,files=excluded.files,
              bytes=excluded.bytes,removed_at=excluded.removed_at,block=excluded.block,saved=excluded.saved""",
           (pid, p["local_date"], p["local_time"], p["satellite"], p["max_el"], len(files), total,
            library.now_utc(), 1 if block else 0, json.dumps(saved, ensure_ascii=False)))
    deleted = 0
    for f in files:
        path = lib / f["local_path"]
        if not _inside(lib, path):
            log.warning("ข้ามไฟล์นอกคลังภาพ: %s", f["local_path"])
            continue
        try:
            if path.is_symlink() or path.is_file():
                path.unlink()
                deleted += 1
        except OSError as e:
            log.warning("ลบ %s ไม่ได้: %s", path, e)
        for sub in ("thumbs", "previews"):
            (pc["cache"] / sub / f"{f['id']}.jpg").unlink(missing_ok=True)
    # ผลจากตัวประมวลผลภาพของไฟล์ในรอบนี้
    proc = Path(os.path.normpath(pc["processed"]))
    ids = [f["id"] for f in files]
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for r in db.rows(f"SELECT output_path FROM results WHERE file_id IN ({','.join('?' * len(chunk))})", chunk):
            out = proc / (r["output_path"] or "")
            if r["output_path"] and _inside(proc, out) and out.is_dir():
                shutil.rmtree(out, ignore_errors=True)
    with db._lock, db.conn() as c:                 # noqa: SLF001 — ลบทั้งรอบในธุรกรรมเดียว
        c.execute("DELETE FROM files WHERE pass_id=?", (pid,))
        c.execute("DELETE FROM passes WHERE id=?", (pid,))
    left = 0
    pass_dir = lib / (p["folder"] or "")
    if p["folder"] and _inside(lib, pass_dir):
        left = _prune(pass_dir, lib)
        date_dir = pass_dir.parent
        if date_dir != lib and _inside(lib, date_dir):
            _rm_if_empty(date_dir)
    return {"files": deleted, "bytes": total, "left": left, "missing": False}


def run_job(jid: int, params: dict, cancelled) -> tuple[str, str, list]:
    ids = params.get("ids") or []
    block = bool(params.get("block", True))
    n_files = db.one(f"SELECT COUNT(*) n FROM files WHERE pass_id IN ({','.join('?' * len(ids))})", ids)["n"] \
        if ids else 0
    db.run("UPDATE jobs SET total_files=? WHERE id=?", (n_files, jid))
    done = files = size = left = 0
    errors: list[dict] = []
    for pid in ids:
        if cancelled():
            return "cancelled", f"ยกเลิกแล้ว — ลบไป {done} รอบ ({_mb(size)})", errors
        db.run("UPDATE jobs SET message=? WHERE id=?", (f"กำลังลบ {pid}", jid))
        try:
            r = purge_pass(pid, block)
            if r["missing"]:
                continue
            done += 1
            files += r["files"]
            size += r["bytes"]
            left += r["left"]
        except Exception as e:  # noqa: BLE001
            log.error("ลบรอบ %s ไม่สำเร็จ: %s", pid, e)
            errors.append({"pass": pid, "file": "", "error": str(e)})
        db.run("UPDATE jobs SET done_files=? WHERE id=?", (files, jid))
    msg = f"ลบ {done} รอบออกจากเครื่องแล้ว ({files} ไฟล์ · {_mb(size)})"
    if left:
        msg += f" — เหลือไฟล์ที่ไม่ได้มาจากสถานี {left} ไฟล์ในโฟลเดอร์เดิม (ไม่ได้ลบ)"
    if not block:
        msg += " · รอบเหล่านี้จะถูกดึงกลับเมื่อดึงภาพครั้งถัดไป"
    return ("partial" if errors else "done"), msg, errors


def _mb(n: int) -> str:
    return f"{n / 1024 / 1024:.4f} MB"


# ---------------------------------------------------------------- ดึงกลับ
def restore_meta(pid: str) -> None:
    """หลังดึงรอบที่เคยลบกลับมา: ใส่แท็ก โน้ต ผลคัดที่ตั้งเองคืน (ลบบันทึกเมื่อดึงครบ)"""
    r = db.one("SELECT saved FROM removed_passes WHERE id=?", (pid,))
    if not r:
        return
    saved = json.loads(r["saved"] or "{}")
    for sp, m in (saved.get("files") or {}).items():
        db.run("UPDATE files SET tags=COALESCE(?,tags), note=COALESCE(?,note), manual_label=COALESCE(?,manual_label) "
               "WHERE pass_id=? AND station_path=?", (m.get("tags"), m.get("note"), m.get("manual_label"), pid, sp))
    if saved.get("note"):
        db.run("UPDATE passes SET note=? WHERE id=? AND COALESCE(note,'')=''", (saved["note"], pid))
    p = db.one("SELECT complete FROM passes WHERE id=?", (pid,))
    if p and p["complete"]:
        db.run("DELETE FROM removed_passes WHERE id=?", (pid,))
    else:
        db.run("UPDATE removed_passes SET block=0 WHERE id=?", (pid,))


def unblock(ids: list[str]) -> list[str]:
    have = [i for i in ids if db.one("SELECT 1 FROM removed_passes WHERE id=?", (i,))]
    for i in have:
        db.run("UPDATE removed_passes SET block=0 WHERE id=?", (i,))
    return have


def forget(ids: list[str]) -> int:
    n = 0
    for i in ids:
        if db.one("SELECT 1 FROM removed_passes WHERE id=?", (i,)):
            db.run("DELETE FROM removed_passes WHERE id=?", (i,))
            n += 1
    return n


# ---------------------------------------------------------------- ล้างแคช
def clear_cache(what: str, job_active: bool) -> dict:
    pc = library.paths_cache()
    if what == "thumbs":
        size, n = 0, 0
        for sub in ("thumbs", "previews"):
            d = pc["cache"] / sub
            b, k = _dir_bytes(d)
            size, n = size + b, n + k
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir(parents=True, exist_ok=True)
        return {"bytes": size, "files": n}
    if what == "parts":
        if job_active:
            raise RuntimeError("มีงานกำลังทำอยู่ — รอให้เสร็จก่อนล้างไฟล์ดาวน์โหลดค้าง")
        size, n = 0, 0
        for f in pc["tmp"].glob("*.part"):
            try:
                size += f.stat().st_size
                f.unlink()
                n += 1
            except OSError:
                pass
        return {"bytes": size, "files": n}
    raise ValueError("ไม่รู้จักแคชประเภทนี้")
