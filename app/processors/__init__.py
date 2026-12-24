"""ตัวประมวลผลภาพแบบเสียบเพิ่มได้ (ยังไม่มีตัวประมวลผลจริง — จะเพิ่มในขั้นถัดไป)

เพิ่มตัวประมวลผล: สร้างไฟล์ใหม่ในโฟลเดอร์นี้ เช่น  app/processors/cloud_mask.py  ที่มี

    PROCESSOR = {
        "id": "cloud_mask",              # ตัวอักษรอังกฤษ/ตัวเลข/_ เท่านั้น
        "name": "หาเมฆ",                 # ชื่อที่แสดงในหน้าเว็บ
        "version": "1",                  # เปลี่ยนเมื่อแก้วิธีคำนวณ → ระบบรู้ว่าต้องประมวลผลใหม่
        "types": ["MCIR", "สีเทียม 221 (False Color)"],   # ประเภทภาพที่รับ (ว่าง = ทุกประเภท)
    }

    def run(image_path, out_dir, params) -> dict:
        # อ่านภาพจาก image_path (ห้ามแก้ไฟล์ต้นฉบับ) เขียนผลลง out_dir
        # คืนค่า dict ที่เป็น JSON ได้ เช่น {"cloud_pct": 42.1234, "output": "mask.png"}
        ...

ผลลัพธ์เก็บที่  data/processed/<id>/<version>/<ชื่อไฟล์ในคลัง>/  และบันทึกในตาราง results
ประมวลผลซ้ำด้วยเวอร์ชันเดิมจะข้ามไฟล์ที่ทำแล้ว จึงทำซ้ำได้ผลตรงเดิมและไม่เสียเวลา
"""
from __future__ import annotations

import importlib
import json
import logging
import pkgutil
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("meteor-viewer")


def registry() -> dict[str, object]:
    out = {}
    for mod in pkgutil.iter_modules(__path__):
        if mod.name.startswith("_"):
            continue
        try:
            m = importlib.import_module(f"{__name__}.{mod.name}")
            info = getattr(m, "PROCESSOR", None)
            if isinstance(info, dict) and info.get("id") and callable(getattr(m, "run", None)):
                out[info["id"]] = m
        except Exception as e:  # noqa: BLE001
            log.warning("โหลดตัวประมวลผล %s ไม่ได้: %s", mod.name, e)
    return out


def describe() -> list[dict]:
    return [{k: m.PROCESSOR.get(k) for k in ("id", "name", "version", "types")} for m in registry().values()]


def run_job(cfg: dict, jid: int, params: dict, cancelled) -> tuple[str, str, list]:
    from .. import db, library
    procs = registry()
    mod = procs.get(params.get("processor", ""))
    if not mod:
        return "failed", "ไม่พบตัวประมวลผลที่เลือก", []
    info = mod.PROCESSOR
    ids = [int(i) for i in params.get("file_ids") or []]
    rows = [db.one("SELECT * FROM files WHERE id=?", (i,)) for i in ids]
    rows = [r for r in rows if r and r["kind"] == "image" and (not info.get("types") or r["type_folder"] in info["types"])]
    db.run("UPDATE jobs SET total_files=? WHERE id=?", (len(rows), jid))
    lib = library.paths_cache()["library"]
    base = library.paths_cache()["processed"] / info["id"] / str(info.get("version", "1"))
    errors, done = [], 0
    for r in rows:
        if cancelled():
            return "cancelled", f"ยกเลิกแล้ว (ทำไป {done} ภาพ)", errors
        if db.one("SELECT id FROM results WHERE file_id=? AND processor=? AND version=?",
                  (r["id"], info["id"], str(info.get("version", "1")))):
            done += 1
            continue
        out_dir = base / r["local_path"]
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            data = mod.run(lib / r["local_path"], out_dir, params.get("params") or {})
            db.run("INSERT OR REPLACE INTO results(file_id,processor,version,output_path,data,created_at) "
                   "VALUES(?,?,?,?,?,?)", (r["id"], info["id"], str(info.get("version", "1")),
                                           str(out_dir.relative_to(library.paths_cache()["processed"])),
                                           json.dumps(data, ensure_ascii=False, default=str),
                                           datetime.now(timezone.utc).isoformat()))
        except Exception as e:  # noqa: BLE001
            errors.append({"file": r["local_path"], "error": str(e)})
        done += 1
        db.run("UPDATE jobs SET done_files=? WHERE id=?", (done, jid))
    return ("partial" if errors else "done"), f"ประมวลผล {done} ภาพ ผิดพลาด {len(errors)}", errors
