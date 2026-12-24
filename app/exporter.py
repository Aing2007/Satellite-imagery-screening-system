"""ส่งออก: ZIP ของภาพที่เลือก, CSV ข้อมูลทุกรอบ, ภาพพร้อมคำบรรยายสำหรับใส่รายงาน"""
from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import db, library


def select_files(params: dict) -> list[dict]:
    """เลือกไฟล์ตาม file_ids / pass_ids / ช่วงวันที่ + ตัวกรองคุณภาพ"""
    sql = "SELECT f.*, p.local_date FROM files f JOIN passes p ON p.id=f.pass_id WHERE 1=1"
    args: list = []
    if params.get("file_ids"):
        ids = [int(i) for i in params["file_ids"]][:20000]
        sql += f" AND f.id IN ({','.join('?' * len(ids))})"
        args += ids
    if params.get("pass_ids"):
        ps = list(params["pass_ids"])[:5000]
        sql += f" AND f.pass_id IN ({','.join('?' * len(ps))})"
        args += ps
    if params.get("from"):
        sql += " AND p.local_date >= ?"
        args.append(params["from"])
    if params.get("to"):
        sql += " AND p.local_date <= ?"
        args.append(params["to"])
    rows = db.rows(sql + " ORDER BY f.local_path", args)
    labels = params.get("labels")
    if labels:
        rows = [r for r in rows if r["kind"] != "image" or library.effective_label(r) in labels]
    if not params.get("include_meta", True):
        rows = [r for r in rows if r["kind"] == "image"]
    return rows


def run_export(cfg: dict, jid: int, params: dict, cancelled) -> tuple[str, str, list]:
    rows = select_files(params)
    if not rows:
        return "failed", "ไม่มีไฟล์ตามที่เลือก", []
    total = sum(r["size"] for r in rows)
    db.run("UPDATE jobs SET total_files=?,total_bytes=? WHERE id=?", (len(rows), total, jid))
    lib = library.paths_cache()["library"]
    out_dir = library.paths_cache()["exports"]
    name = f"meteor_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
    tmp = out_dir / (name + ".part")
    done_b = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED, allowZip64=True) as z:   # PNG บีบอัดอยู่แล้ว
        for i, r in enumerate(rows, 1):
            if cancelled():
                z.close()
                tmp.unlink(missing_ok=True)
                return "cancelled", "ยกเลิกการส่งออกแล้ว", []
            p = lib / r["local_path"]
            if p.exists():
                z.write(p, r["local_path"])
            done_b += r["size"]
            db.run("UPDATE jobs SET done_files=?,done_bytes=? WHERE id=?", (i, done_b, jid))
        z.writestr("รายการไฟล์.csv", files_csv(rows))
        pass_ids = sorted({r["pass_id"] for r in rows})
        z.writestr("ข้อมูลรอบ.csv", passes_csv(pass_ids))
    tmp.replace(out_dir / name)
    return "done", f"ส่งออกแล้ว: {name} ({len(rows)} ไฟล์)", [{"file": name}]


def _csv(header: list[str], rows: list[list]) -> str:
    buf = io.StringIO()
    buf.write("\ufeff")                     # ให้ Excel เปิดภาษาไทยถูก
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue()


def files_csv(rows: list[dict]) -> str:
    out = []
    for r in rows:
        m = json.loads(r["metrics"]) if r.get("metrics") else {}
        out.append([r["local_path"], r["pass_id"], r["kind"], r["type_folder"], r["variant"] or "",
                    r["size"], r["sha256"], r.get("width") or "", r.get("height") or "",
                    r.get("quality_score") if r.get("quality_score") is not None else "",
                    library.effective_label(r) if r["kind"] == "image" else "",
                    m.get("missing_rows_pct", ""),
                    f"{r['ai_p_good']:.4f}" if r.get("ai_p_good") is not None else "",
                    {"good": "ใช้ได้", "bad": "ใช้ไม่ได้", "error": "เปิดภาพไม่ได้"}.get(r.get("ai_label") or "", ""),
                    r.get("note") or "", r.get("tags") or ""])
    return _csv(["ไฟล์", "รอบ", "ชนิด", "ประเภทภาพ", "รูปแบบ", "ขนาด (ไบต์)", "sha256", "กว้าง", "สูง",
                 "คะแนนคุณภาพ", "ผลคัด", "ข้อมูลหาย (%)", "AI P(ใช้ได้)", "ผล AI", "โน้ต", "แท็ก"], out)


def passes_csv(pass_ids: list[str] | None = None) -> str:
    sql = """SELECT p.*, (SELECT COUNT(*) FROM files f WHERE f.pass_id=p.id AND f.kind='image') n_img,
             (SELECT MAX(quality_score) FROM files f WHERE f.pass_id=p.id) best FROM passes p"""
    args: list = []
    if pass_ids is not None:
        sql += f" WHERE p.id IN ({','.join('?' * len(pass_ids))})"
        args = pass_ids
    rows = db.rows(sql + " ORDER BY p.aos_utc", args)
    fmt = lambda v: f"{v:.4f}" if isinstance(v, (int, float)) else ""  # noqa: E731
    return _csv(["รอบ", "วันที่", "เวลา", "ดาวเทียม", "NORAD", "เริ่ม (UTC)", "สิ้นสุด (UTC)", "มุมเงยสูงสุด (°)",
                 "ความถี่ (MHz)", "สัญญาณเหนือ noise (dB)", "สำเร็จ", "ไปป์ไลน์", "จำนวนภาพ", "คะแนนภาพดีสุด",
                 "ได้ครบ", "แหล่ง", "โน้ต"],
                [[r["id"], r["local_date"], r["local_time"], r["satellite"], r["norad_id"] or "", r["aos_utc"] or "",
                  r["los_utc"] or "", fmt(r["max_el"]), fmt(r["frequency_mhz"]), fmt(r["signal_db"]),
                  "ใช่" if r["success"] else "ไม่", r["pipeline"] or "", r["n_img"], fmt(r["best"]),
                  "ใช่" if r["complete"] else "ไม่", r["source"] or "", r["note"] or ""] for r in rows])


def caption_image(cfg: dict, file_id: int) -> bytes:
    """ภาพพร้อมแถบคำบรรยายด้านล่าง (ตัวอักษรละติน เพื่อให้แสดงได้ทุกเครื่องโดยไม่ต้องมีฟอนต์ไทย)"""
    r = db.one("SELECT f.*, p.satellite, p.local_date, p.local_time, p.max_el, p.aos_utc FROM files f "
               "JOIN passes p ON p.id=f.pass_id WHERE f.id=?", (file_id,))
    if not r:
        raise KeyError(file_id)
    src = library.paths_cache()["library"] / r["local_path"]
    tz = cfg["display"]["timezone"]
    el = f"{r['max_el']:.4f} deg" if isinstance(r["max_el"], (int, float)) else "-"
    text = (f"{r['satellite']}  |  {r['local_date']} {r['local_time']} ({tz})  |  max elevation {el}  |  "
            f"{Path(r['station_path']).stem}")
    with Image.open(src) as im:
        im = im.convert("RGB")
        size = max(14, im.width // 60)
        try:
            font = ImageFont.load_default(size=size)
        except TypeError:                      # Pillow เก่า
            font = ImageFont.load_default()
        bar = int(size * 2.2)
        out = Image.new("RGB", (im.width, im.height + bar), "black")
        out.paste(im, (0, 0))
        d = ImageDraw.Draw(out)
        d.text((size // 2, im.height + (bar - size) // 2), text, fill="white", font=font)
        buf = io.BytesIO()
        out.save(buf, "PNG")
        return buf.getvalue()
