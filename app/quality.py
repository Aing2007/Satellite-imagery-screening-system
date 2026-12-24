"""ให้คะแนนคุณภาพภาพ (0–100) เพื่อคัดภาพอัตโนมัติ + สร้างภาพย่อ/ภาพตัวอย่าง

ตัวชี้วัด (วัดจากภาพจริง ไม่เดา):
  missing_rows_pct  เส้นภาพที่ดำทั้งเส้น = ข้อมูลหายระหว่างรับ (สัญญาณขาด)
  black_pct         พิกเซลที่ดำ (รวมขอบดำและพื้นที่กลางคืนของช่องแสงที่มองเห็น)
  saturated_pct     พิกเซลขาวเต็ม
  contrast          ส่วนเบี่ยงเบนมาตรฐานของความสว่าง (ภาพเรียบๆ ไม่มีรายละเอียด = ต่ำ)
  lines             จำนวนเส้นภาพ (รอบสั้น/รับได้ช่วงเดียว = น้อย)
ภาพต้นฉบับไม่ถูกแก้หรือลบเลย — คะแนนใช้กรองการแสดงผลเท่านั้น และผู้ใช้เปลี่ยนผลเองได้
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = 400_000_000      # ภาพ LRPT ยาวมาก แต่ไม่ใช่ภาพอันตราย

LABELS = {"pass": "ผ่าน", "review": "ต้องตรวจ", "fail": "ไม่ผ่าน"}
THUMB_W = 360
PREVIEW_MAX = 1600


def measure(path: Path, black_level: int = 8) -> dict:
    with Image.open(path) as im:
        w, h = im.size
        g = im.convert("L")
        if w > 800:                                  # ลดขนาดตามความกว้างเพื่อความเร็ว แต่คงจำนวนเส้นไว้
            g = g.resize((800, h), Image.BILINEAR)
        a = np.asarray(g, dtype=np.uint8)
    if a.size == 0:
        return {"width": w, "height": h, "lines": 0, "missing_rows_pct": 100.0, "black_pct": 100.0,
                "saturated_pct": 0.0, "contrast": 0.0, "mean": 0.0}
    dark = a <= black_level
    row_dark = dark.mean(axis=1) >= 0.98             # เส้นที่ดำเกือบทั้งเส้น
    lit = a[~dark]
    return {
        "width": w, "height": h, "lines": h,
        "missing_rows_pct": round(float(row_dark.mean() * 100), 4),
        "black_pct": round(float(dark.mean() * 100), 4),
        "saturated_pct": round(float((a >= 253).mean() * 100), 4),
        "contrast": round(float(lit.std()) if lit.size else 0.0, 4),
        "mean": round(float(a.mean()), 4),
    }


def score(m: dict, q: dict) -> tuple[float, str, list[str]]:
    """คืน (คะแนน, label, เหตุผลภาษาไทย)"""
    reasons = []
    s = 100.0
    miss = m["missing_rows_pct"]
    if miss > 0.5:
        s -= min(60.0, miss * 1.5)
        reasons.append(f"ข้อมูลหาย {miss:.4f}% ของเส้นภาพ")
    extra_black = max(0.0, m["black_pct"] - miss)
    if extra_black > 40:
        s -= min(40.0, (extra_black - 40) * 0.8)
        reasons.append(f"พื้นที่มืด {m['black_pct']:.4f}% (อาจเป็นกลางคืนหรือขอบภาพ)")
    if m["contrast"] < 8:
        s -= 30
        reasons.append(f"ภาพเรียบเกินไป (contrast {m['contrast']:.4f})")
    if m["saturated_pct"] > 20:
        s -= min(20.0, (m["saturated_pct"] - 20) * 0.5)
        reasons.append(f"ขาวเต็ม {m['saturated_pct']:.4f}%")
    if m["lines"] < q.get("min_lines", 300):
        s -= 30
        reasons.append(f"ภาพสั้น ({m['lines']} เส้น)")
    s = round(max(0.0, min(100.0, s)), 4)
    label = "pass" if s >= q.get("pass_score", 80) else "review" if s >= q.get("review_score", 50) else "fail"
    if not reasons:
        reasons.append("ไม่พบปัญหา")
    return s, label, reasons


def make_thumb(src: Path, dst: Path, width: int = THUMB_W) -> Path:
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as im:
        im = im.convert("RGB")
        r = width / im.width
        h = max(1, min(int(im.height * r), width * 3))      # ภาพยาวมาก: ตัดเฉพาะส่วนบนสำหรับภาพย่อ
        im = im.resize((width, max(1, int(im.height * r))), Image.BILINEAR).crop((0, 0, width, h))
        tmp = dst.with_suffix(".tmp")
        im.save(tmp, "JPEG", quality=82)
    tmp.replace(dst)
    return dst


def make_preview(src: Path, dst: Path, max_side: int = PREVIEW_MAX) -> Path:
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as im:
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side * 4), Image.BILINEAR)
        tmp = dst.with_suffix(".tmp")
        im.save(tmp, "JPEG", quality=88)
    tmp.replace(dst)
    return dst
