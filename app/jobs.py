"""งานเบื้องหลัง: ซิงก์ภาพจากสถานี, รับข้อมูลที่ Pi ส่งมาเอง, ส่งออก ZIP, ประมวลผลภาพ
ทำทีละงานตามคิว ไม่ทำให้หน้าเว็บค้าง และยกเลิกได้"""
from __future__ import annotations

import json
import logging
import shutil
import threading
import time
import traceback
from pathlib import Path

from . import ai, db, exporter, library, processors, station, storage
from .config import load as load_config

log = logging.getLogger("meteor-viewer")

_cancel: set[int] = set()
_wake = threading.Event()
_stop = threading.Event()
_state = {"cfg": None, "running": None, "last_auto": 0.0, "last_inbox": 0.0}
RETRY_WAIT = (2, 5, 10, 20)


def cfg() -> dict:
    return _state["cfg"]


def set_cfg(c: dict) -> None:
    _state["cfg"] = c


# ---------------------------------------------------------------- คิว
def enqueue(kind: str, title: str, params: dict) -> int:
    jid = db.run("INSERT INTO jobs(kind,title,params,status,created_at) VALUES(?,?,?,?,?)",
                 (kind, title, json.dumps(params, ensure_ascii=False), "queued", library.now_utc()))
    _wake.set()
    return jid


def cancel(jid: int) -> bool:
    j = db.one("SELECT status FROM jobs WHERE id=?", (jid,))
    if not j or j["status"] not in ("queued", "running"):
        return False
    if j["status"] == "queued":
        db.run("UPDATE jobs SET status='cancelled',finished_at=?,message=? WHERE id=? AND status='queued'",
               (library.now_utc(), "ยกเลิกก่อนเริ่ม", jid))
    _cancel.add(jid)          # เผื่องานเพิ่งเริ่มพอดี — ล้างทิ้งเมื่องานจบ
    return True


def active_job() -> dict | None:
    return db.one("SELECT * FROM jobs WHERE status IN ('running','queued') ORDER BY id LIMIT 1")


class Progress:
    """อัปเดตความคืบหน้าลงฐานข้อมูลไม่เกินทุก 0.5 วินาที"""

    def __init__(self, jid: int):
        self.jid, self.files, self.bytes, self.t = jid, 0, 0, 0.0

    def add_bytes(self, n: int) -> None:
        self.bytes += n
        self.flush()

    def add_file(self) -> None:
        self.files += 1
        self.flush(force=True)

    def flush(self, force: bool = False, message: str | None = None) -> None:
        if not force and time.time() - self.t < 0.5:
            return
        self.t = time.time()
        if message is None:
            db.run("UPDATE jobs SET done_files=?,done_bytes=? WHERE id=?", (self.files, self.bytes, self.jid))
        else:
            db.run("UPDATE jobs SET done_files=?,done_bytes=?,message=? WHERE id=?",
                   (self.files, self.bytes, message, self.jid))


# ---------------------------------------------------------------- เลือกรอบ/ไฟล์ที่ต้องดึง
def wanted_files(c: dict, p: dict) -> list[dict]:
    inc_cadu = c["sync"].get("include_cadu", True)
    return [f for f in p.get("files", []) if inc_cadu or f.get("kind") != "cadu"]


def plan(c: dict, manifest: dict, date_from: str | None, date_to: str | None, ids: list[str] | None = None) -> dict:
    """คำนวณว่าต้องดึงอะไรบ้าง (ยังไม่ดาวน์โหลด) — ใช้ทั้งปุ่ม "ดูขนาดก่อนดึง" และตอนซิงก์จริง
    ids = ดึงเฉพาะรอบเหล่านี้ (ปุ่ม "ดึงกลับ") ไม่สนว่ารอบนั้นถูกตั้งไม่ให้ดึงกลับเอง"""
    tz = c["display"]["timezone"]
    have = {}
    for r in db.rows("SELECT pass_id, station_path, sha256, size, local_path FROM files"):
        have[(r["pass_id"], r["station_path"])] = r
    blocked = storage.blocked_ids() if ids is None else set()
    want = set(ids) if ids is not None else None
    items, total_files, total_bytes, skipped_failed, skipped_removed = [], 0, 0, 0, 0
    for p in manifest.get("passes", []):
        rec = library.pass_record(p, tz)
        if want is not None and rec["id"] not in want:
            continue
        if date_from and rec["local_date"] < date_from:
            continue
        if date_to and rec["local_date"] > date_to:
            continue
        if rec["id"] in blocked:              # คุณลบรอบนี้ออกจากเครื่องเอง → ไม่ดึงกลับจนกว่าจะกด "ดึงกลับ"
            skipped_removed += 1
            continue
        if want is None and not p.get("success") and not c["sync"].get("include_failed_passes"):
            skipped_failed += 1
            continue
        files = wanted_files(c, p)
        need = []
        for f in files:
            h = have.get((rec["id"], f["path"]))
            if h and h["sha256"] == f["sha256"] and library.file_on_disk_ok(h):
                continue
            need.append(f)
        items.append({"rec": rec, "meta": p, "files": files, "need": need})
        total_files += len(need)
        total_bytes += sum(f["size"] for f in need)
    return {"items": items, "passes": len(items), "passes_needing": sum(1 for i in items if i["need"]),
            "files": total_files, "bytes": total_bytes, "skipped_failed": skipped_failed,
            "skipped_removed": skipped_removed}


def summarize_plan(pl: dict) -> dict:
    return {k: pl[k] for k in ("passes", "passes_needing", "files", "bytes", "skipped_failed", "skipped_removed")} | {
        "list": [{"id": i["rec"]["id"], "date": i["rec"]["local_date"], "time": i["rec"]["local_time"],
                  "satellite": i["rec"]["satellite"], "files": len(i["need"]),
                  "bytes": sum(f["size"] for f in i["need"])} for i in pl["items"] if i["need"]][:500]}


# ---------------------------------------------------------------- ซิงก์
def run_sync(jid: int, params: dict) -> tuple[str, str, list]:
    c = cfg()
    manifest, base = station.fetch_manifest(c)
    db.set_meta("manifest", manifest)
    db.set_meta("manifest_at", library.now_utc())
    db.set_meta("station_url", base)
    ids = params.get("ids") if params.get("mode") == "passes" else None
    pl = plan(c, manifest, params.get("from"), params.get("to"), ids)
    db.run("UPDATE jobs SET total_files=?,total_bytes=?,started_at=? WHERE id=?",
           (pl["files"], pl["bytes"], library.now_utc(), jid))
    prog = Progress(jid)
    errors: list[dict] = []
    tmp_dir = library.paths_cache()["tmp"]
    for item in pl["items"]:
        rec, need = item["rec"], item["need"]
        library.upsert_pass(rec, "pull")
        for f in need:
            if jid in _cancel:
                return "cancelled", "ยกเลิกแล้ว — ไฟล์ที่ได้ครบแล้วเก็บไว้ กดดึงอีกครั้งเพื่อทำต่อ", errors
            prog.flush(force=True, message=f"{rec['local_date']} {rec['local_time'][:5]} {rec['satellite']}: "
                                           f"{f['path'].split('/')[-1]}")
            try:
                copy_from = library.existing_copy(f["sha256"])
                if copy_from:                       # เนื้อหาเดียวกันมีในคลังแล้ว → ไม่ต้องโหลดซ้ำ
                    library.ingest_file(c, rec, f["path"], copy_from, f["size"], f["sha256"], move=False)
                    prog.add_bytes(f["size"])
                else:
                    part = tmp_dir / f"{f['sha256']}.part"
                    url = station.file_url(base, manifest, rec["id"], f["path"])
                    _download_with_retry(c, jid, url, part, f, prog)
                    library.ingest_file(c, rec, f["path"], part, f["size"], f["sha256"])
                prog.add_file()
            except station.Cancelled:
                return "cancelled", "ยกเลิกแล้ว — ไฟล์ที่ได้ครบแล้วเก็บไว้ กดดึงอีกครั้งเพื่อทำต่อ", errors
            except Exception as e:  # noqa: BLE001
                errors.append({"pass": rec["id"], "file": f["path"], "error": station.explain(e)})
                db.run("UPDATE jobs SET errors=? WHERE id=?", (json.dumps(errors[-200:], ensure_ascii=False), jid))
        library.mark_complete(rec["id"], [f["path"] for f in item["files"]])
        storage.restore_meta(rec["id"])     # รอบที่เคยลบแล้วดึงกลับ: คืนแท็ก โน้ต ผลคัดที่ตั้งเอง
    db.set_meta("last_sync", library.now_utc())
    if ids is not None and len(pl["items"]) < len(ids):
        gone = len(ids) - len(pl["items"])
        note = f" · ไม่พบบนสถานี {gone} รอบ (Pi อาจลบไปแล้ว ดึงกลับไม่ได้)"
        if errors:
            return "partial", f"ดึงได้ {prog.files} ไฟล์ ไม่สำเร็จ {len(errors)} ไฟล์{note}", errors
        return ("done" if pl["items"] else "failed"), f"ดึงกลับ {len(pl['items'])} รอบ ({prog.files} ไฟล์){note}", errors
    if errors:
        return "partial", f"ดึงได้ {prog.files} ไฟล์ ไม่สำเร็จ {len(errors)} ไฟล์ — กดดึงอีกครั้งเพื่อลองใหม่", errors
    if pl["files"] == 0:
        return "done", f"ไม่มีอะไรใหม่ — ทุกรอบในช่วงที่เลือก ({pl['passes']} รอบ) อยู่ในเครื่องครบแล้ว", errors
    return "done", f"ดึงครบ {prog.files} ไฟล์ จาก {pl['passes_needing']} รอบ (ตรวจ sha256 แล้วทุกไฟล์)", errors


def _download_with_retry(c: dict, jid: int, url: str, part: Path, f: dict, prog: Progress) -> None:
    retries = max(1, int(c["sync"].get("retries", 3)))
    have0 = part.stat().st_size if part.exists() else 0
    prog.add_bytes(have0)                 # ส่วนที่ดาวน์โหลดค้างไว้จากครั้งก่อน
    last = None
    for attempt in range(retries):
        try:
            station.download(c, url, part, f["size"], f["sha256"], progress=prog.add_bytes,
                             cancelled=lambda: jid in _cancel)
            return
        except station.StationError as e:
            last = e
            if not part.exists():         # ไฟล์ถูกลบเพราะ sha256 ไม่ตรง → นับไบต์ของไฟล์นี้ใหม่
                prog.add_bytes(-f["size"])
            if attempt < retries - 1:
                for _ in range(RETRY_WAIT[min(attempt, len(RETRY_WAIT) - 1)] * 10):
                    if jid in _cancel:
                        raise station.Cancelled()
                    time.sleep(0.1)
    raise last or station.StationError("ดาวน์โหลดไม่สำเร็จ")


# ---------------------------------------------------------------- รับข้อมูลที่ Pi ส่งมาเอง (push)
def import_inbox(c: dict) -> int:
    inbox = library.paths_cache()["inbox"]
    n = 0
    for d in sorted(inbox.iterdir()) if inbox.exists() else []:
        if not d.is_dir() or not (d / "COMPLETE").exists() or not (d / "metadata.json").exists():
            continue
        try:
            meta = json.loads((d / "metadata.json").read_text(encoding="utf-8"))
            meta.setdefault("id", meta.get("pass_id") or d.name)
            if storage.is_blocked(meta["id"]):     # รอบที่คุณลบออกจากเครื่องแล้ว Pi ส่งซ้ำมา → ไม่รับ
                shutil.rmtree(d, ignore_errors=True)
                log.info("ข้ามรอบ %s ที่ Pi ส่งมา เพราะคุณลบรอบนี้ออกจากเครื่องแล้ว", meta["id"])
                continue
            rec = library.pass_record(meta, c["display"]["timezone"])
            library.upsert_pass(rec, "push")
            expected = []
            for f in meta.get("files", []):
                src = d / f["name"]
                if not src.exists() or station.sha256_file(src) != f["sha256"]:
                    raise station.StationError(f"ไฟล์ {f['name']} ไม่ครบหรือ sha256 ไม่ตรง")
                library.ingest_file(c, rec, f["name"], src, f["size"], f["sha256"])
                expected.append(f["name"])
            library.mark_complete(rec["id"], expected)
            storage.restore_meta(rec["id"])
            shutil.rmtree(d, ignore_errors=True)
            n += 1
            log.info("รับรอบ %s จาก Pi (push) เข้าคลังแล้ว", rec["id"])
        except Exception as e:  # noqa: BLE001
            log.warning("นำเข้ารอบ %s ไม่สำเร็จ: %s", d.name, e)
            (d / "IMPORT_ERROR.txt").write_text(str(e), encoding="utf-8")
            (d / "COMPLETE").rename(d / "COMPLETE.failed")
    return n


# ---------------------------------------------------------------- ตัววนงาน
def _run_job(j: dict) -> None:
    jid = j["id"]
    _cancel.intersection_update({jid})        # ธงยกเลิกของงานที่จบไปแล้วไม่เกี่ยว
    params = json.loads(j["params"] or "{}")
    db.run("UPDATE jobs SET status='running',started_at=? WHERE id=?", (library.now_utc(), jid))
    _state["running"] = jid
    try:
        if j["kind"] == "sync":
            status, msg, errors = run_sync(jid, params)
        elif j["kind"] == "export":
            status, msg, errors = exporter.run_export(cfg(), jid, params, lambda: jid in _cancel)
        elif j["kind"] == "process":
            status, msg, errors = processors.run_job(cfg(), jid, params, lambda: jid in _cancel)
        elif j["kind"] == "ai_classify":
            status, msg, errors = ai.run_job(cfg(), jid, params, lambda: jid in _cancel)
        elif j["kind"] == "ai_install":
            status, msg, errors = ai.install_deps(jid, lambda: jid in _cancel)
        elif j["kind"] == "purge":
            status, msg, errors = storage.run_job(jid, params, lambda: jid in _cancel)
        elif j["kind"] == "rescore":
            n = library.rescore_all(cfg())
            status, msg, errors = "done", f"คำนวณคะแนนใหม่ {n} ภาพ", []
        else:
            status, msg, errors = "failed", f"ไม่รู้จักงานประเภท {j['kind']}", []
    except Exception as e:  # noqa: BLE001
        log.error("งาน %s ล้มเหลว: %s\n%s", jid, e, traceback.format_exc())
        status, msg, errors = "failed", station.explain(e), []
    db.run("UPDATE jobs SET status=?,message=?,errors=?,finished_at=? WHERE id=?",
           (status, msg, json.dumps(errors[-200:], ensure_ascii=False), library.now_utc(), jid))
    _cancel.discard(jid)
    _state["running"] = None
    if j["kind"] == "sync" and status in ("done", "partial"):
        _auto_ai()


def _auto_ai() -> None:
    try:
        ai.maybe_auto(cfg())
    except Exception as e:  # noqa: BLE001
        log.warning("เริ่ม AI อัตโนมัติไม่ได้: %s", e)


def tick() -> None:
    """ทำงานรอบเดียว (ใช้ในเทสต์ด้วย): นำเข้า inbox, ซิงก์อัตโนมัติ, ทำงานที่ค้างในคิว"""
    c = cfg()
    if time.time() - _state["last_inbox"] > 10:
        _state["last_inbox"] = time.time()
        try:
            if import_inbox(c):
                _auto_ai()
        except Exception as e:  # noqa: BLE001
            log.warning("ตรวจ inbox ไม่สำเร็จ: %s", e)
    every = float(c["sync"].get("auto_sync_minutes") or 0)
    if every > 0 and time.time() - _state["last_auto"] > every * 60 and not active_job():
        _state["last_auto"] = time.time()
        if station.probe(c)["online"]:
            enqueue("sync", "ซิงก์อัตโนมัติ (รอบใหม่)", {"mode": "all", "auto": True})
    while True:
        j = db.one("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1")
        if not j:
            break
        _run_job(j)


def worker_loop() -> None:
    # งานที่ค้างสถานะ running จากการปิดโปรแกรมกลางคัน → กลับเข้าคิว (ไฟล์ .part ทำให้ดึงต่อได้)
    db.run("UPDATE jobs SET status='queued' WHERE status='running'")
    _state["last_auto"] = time.time()          # ไม่ซิงก์อัตโนมัติทันทีที่เปิดโปรแกรม
    while not _stop.is_set():
        try:
            set_cfg(load_config() if _state["cfg"] is None else _state["cfg"])
            tick()
        except Exception as e:  # noqa: BLE001
            log.error("ตัวทำงานเบื้องหลังผิดพลาด: %s", e)
        _wake.wait(5)
        _wake.clear()


def start_worker() -> threading.Thread:
    t = threading.Thread(target=worker_loop, name="jobs", daemon=True)
    t.start()
    return t


def stop_worker() -> None:
    _stop.set()
    _wake.set()
