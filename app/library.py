"""คลังภาพในเครื่อง: จัดไฟล์เป็น  วันที่ / ชุดภาพ / ประเภทภาพ  + บันทึกลงฐานข้อมูล + คะแนนคุณภาพ"""
from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from zoneinfo import ZoneInfo

from . import classify, db, quality
from .config import paths

log = logging.getLogger("meteor-viewer")


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_time(s: str | None, fallback_id: str = "") -> datetime | None:
    if s:
        try:
            t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
            if t.tzinfo is None:            # ไม่มีเขตเวลา: ถือเป็นเวลาไทย (เวลาของสถานี)
                t = t.replace(tzinfo=ZoneInfo("Asia/Bangkok"))
            return t
        except ValueError:
            pass
    import re
    m = re.match(r"^(\d{4}-\d{2}-\d{2})_(\d{2})(\d{2})", fallback_id or "")
    if m:   # ชื่อรอบบน Pi เป็นเวลาท้องถิ่นของสถานี (ไทย)
        return datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}:{m.group(3)}:00").replace(
            tzinfo=ZoneInfo("Asia/Bangkok"))
    return None


def pass_record(meta: dict, tz: str) -> dict:
    pid = meta.get("id") or meta.get("pass_id")
    aos = parse_time(meta.get("aos"), pid)
    los = parse_time(meta.get("los"))
    z = ZoneInfo(tz)
    la = aos.astimezone(z) if aos else None
    local_date = la.strftime("%Y-%m-%d") if la else "ไม่ทราบวันที่"
    local_time = la.strftime("%H:%M:%S") if la else "00:00:00"
    sat = meta.get("satellite") or ""
    return {
        "id": pid, "satellite": sat, "norad_id": meta.get("norad_id"),
        "aos_utc": aos.astimezone(timezone.utc).isoformat() if aos else None,
        "los_utc": los.astimezone(timezone.utc).isoformat() if los else None,
        "local_date": local_date, "local_time": local_time,
        "max_el": meta.get("max_elevation_deg"), "frequency_mhz": meta.get("frequency_mhz"),
        "success": 1 if meta.get("success") else 0, "pipeline": meta.get("pipeline"),
        "signal_db": meta.get("signal_db"),
        "folder": f"{local_date}/{classify.pass_folder_name(local_time, sat, pid)}",
    }


def upsert_pass(rec: dict, source: str) -> None:
    db.run("""INSERT INTO passes(id,satellite,norad_id,aos_utc,los_utc,local_date,local_time,max_el,frequency_mhz,
              success,pipeline,signal_db,folder,source,synced_at)
              VALUES(:id,:satellite,:norad_id,:aos_utc,:los_utc,:local_date,:local_time,:max_el,:frequency_mhz,
              :success,:pipeline,:signal_db,:folder,:source,:synced_at)
              ON CONFLICT(id) DO UPDATE SET satellite=excluded.satellite,norad_id=excluded.norad_id,
              aos_utc=excluded.aos_utc,los_utc=excluded.los_utc,max_el=excluded.max_el,
              frequency_mhz=excluded.frequency_mhz,success=excluded.success,pipeline=excluded.pipeline,
              signal_db=excluded.signal_db,synced_at=excluded.synced_at""",
           {**rec, "source": source, "synced_at": now_utc()})


def local_rel_path(pass_folder: str, station_path: str, cls: dict) -> str:
    p = PurePosixPath(station_path)
    name = p.name
    # ถอดรหัสด้วย 80k ด้วย → กันชื่อชนกับไฟล์จาก 72k
    if any(part.startswith("decoded_") and part.endswith("_80k") for part in p.parts[:-1]):
        name = f"{p.stem}_80k{p.suffix}"
    return f"{pass_folder}/{cls['type_folder']}/{classify.safe_folder(name)}"


def existing_copy(sha: str) -> Path | None:
    """ไฟล์เนื้อหาเดียวกันที่มีอยู่แล้วในคลัง (ไม่ต้องดาวน์โหลดซ้ำ)"""
    lib = paths_cache()["library"]
    for r in db.rows("SELECT local_path FROM files WHERE sha256=?", (sha,)):
        p = lib / r["local_path"]
        if p.exists():
            return p
    return None


_paths: dict = {}


def paths_cache() -> dict:
    return _paths


def set_paths(p: dict) -> None:
    _paths.clear()
    _paths.update(p)


def file_on_disk_ok(row: dict) -> bool:
    p = paths_cache()["library"] / row["local_path"]
    return p.exists() and p.stat().st_size == row["size"]


def ingest_file(cfg: dict, prec: dict, station_path: str, src: Path, size: int, sha: str,
                move: bool = True) -> dict:
    """ย้ายไฟล์ที่ตรวจ sha256 แล้วเข้าคลัง บันทึกฐานข้อมูล คำนวณคุณภาพ และสร้างภาพย่อ"""
    cls = classify.classify(station_path, cfg.get("extra_type_rules"))
    rel = local_rel_path(prec["folder"], station_path, cls)
    lib = paths_cache()["library"]
    dst = lib / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dst.resolve():
        tmp = dst.with_name(f".{dst.name}.incoming")
        if move:
            shutil.move(str(src), tmp)
        else:
            shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    db.run("""INSERT INTO files(pass_id,station_path,local_path,kind,type_folder,variant,size,sha256,added_at)
              VALUES(?,?,?,?,?,?,?,?,?)
              ON CONFLICT(pass_id,station_path) DO UPDATE SET local_path=excluded.local_path,kind=excluded.kind,
              type_folder=excluded.type_folder,variant=excluded.variant,size=excluded.size,sha256=excluded.sha256""",
           (prec["id"], station_path, rel, cls["kind"], cls["type_folder"], cls["variant"], size, sha, now_utc()))
    row = db.one("SELECT * FROM files WHERE pass_id=? AND station_path=?", (prec["id"], station_path))
    if cls["kind"] in ("image", "waterfall"):
        analyze(cfg, row)
    return row


def analyze(cfg: dict, row: dict) -> None:
    lib, cache = paths_cache()["library"], paths_cache()["cache"]
    src = lib / row["local_path"]
    try:
        quality.make_thumb(src, cache / "thumbs" / f"{row['id']}.jpg")
        if row["kind"] != "image":
            return
        m = quality.measure(src, cfg["quality"].get("black_level", 8))
        s, label, reasons = quality.score(m, cfg["quality"])
        db.run("UPDATE files SET width=?,height=?,quality_score=?,quality_label=?,metrics=? WHERE id=?",
               (m["width"], m["height"], s, label, json.dumps({**m, "reasons": reasons}, ensure_ascii=False),
                row["id"]))
    except Exception as e:  # noqa: BLE001 — ภาพเสียต้องไม่ทำให้การซิงก์ทั้งหมดล้ม
        log.warning("วิเคราะห์ภาพ %s ไม่ได้: %s", row["local_path"], e)
        db.run("UPDATE files SET quality_score=0,quality_label='fail',metrics=? WHERE id=?",
               (json.dumps({"reasons": [f"เปิดภาพไม่ได้: {e}"]}, ensure_ascii=False), row["id"]))


def rescore_all(cfg: dict) -> int:
    """คำนวณคะแนนใหม่ตามเกณฑ์ปัจจุบัน (ใช้ค่าที่วัดไว้แล้ว ไม่ต้องเปิดภาพใหม่)"""
    n = 0
    for r in db.rows("SELECT id, metrics FROM files WHERE kind='image' AND metrics IS NOT NULL"):
        m = json.loads(r["metrics"])
        if "lines" not in m:
            continue
        s, label, reasons = quality.score(m, cfg["quality"])
        m["reasons"] = reasons
        db.run("UPDATE files SET quality_score=?,quality_label=?,metrics=? WHERE id=?",
               (s, label, json.dumps(m, ensure_ascii=False), r["id"]))
        n += 1
    return n


def mark_complete(pass_id: str, expected: list[str]) -> bool:
    have = {r["station_path"]: r for r in db.rows("SELECT * FROM files WHERE pass_id=?", (pass_id,))}
    ok = all(s in have and file_on_disk_ok(have[s]) for s in expected)
    db.run("UPDATE passes SET complete=? WHERE id=?", (1 if ok else 0, pass_id))
    return ok


def effective_label(row: dict) -> str:
    return row.get("manual_label") or row.get("quality_label") or "review"


def to_public(row: dict) -> dict:
    """ข้อมูลไฟล์สำหรับหน้าเว็บ"""
    m = json.loads(row["metrics"]) if row.get("metrics") else {}
    cls = classify.classify(row["station_path"])
    lab = effective_label(row) if row["kind"] == "image" else None
    return {
        "id": row["id"], "pass_id": row["pass_id"], "name": PurePosixPath(row["local_path"]).name,
        "local_path": row["local_path"], "station_path": row["station_path"], "kind": row["kind"],
        "type_folder": row["type_folder"], "variant": row["variant"],
        "variant_label": classify.VARIANTS.get(row["variant"] or "", row["variant"]),
        "description": cls["description"], "size": row["size"], "sha256": row["sha256"],
        "width": row.get("width"), "height": row.get("height"),
        "quality_score": row.get("quality_score"), "quality_label": lab, "auto_label": row.get("quality_label"),
        "quality_label_th": quality.LABELS.get(lab or "", ""), "manual": bool(row.get("manual_label")),
        "metrics": m, "note": row.get("note") or "", "tags": [t for t in (row.get("tags") or "").split(",") if t],
        "ai_p_good": row.get("ai_p_good"), "ai_label": row.get("ai_label"),
        "ai_label_th": {"good": "ใช้ได้", "bad": "ใช้ไม่ได้", "error": "เปิดภาพไม่ได้"}.get(row.get("ai_label") or "", ""),
        "thumb": f"/api/thumb/{row['id']}", "url": f"/api/file/{row['id']}",
    }
