"""แยกประเภทภาพจากชื่อไฟล์ที่ SatDump สร้าง → ชื่อโฟลเดอร์ "ประเภทภาพ" และรูปแบบ (variant)

ชื่อไฟล์จริงจากสถานี (รอบ 2026-12-17_1526_METEOR-M2-4) เช่น
  msu_mr_rgb_MSU-MR_124_False_Color.png / _corrected.png
  msu_mr_rgb_MCIR.png / _corrected / _map / _corrected_map
  msu_mr_3.9_um_Shortwave_IR_(Uncalibrated).png
  MSU-MR-1.png
ไฟล์ที่ไม่ตรงกฎใดเลยจะไปอยู่ที่ "อื่นๆ" (ไม่หาย) — เพิ่มกฎได้ที่ extra_type_rules ใน config.yaml
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath

OTHER = "อื่นๆ"
PASS_DATA = "ข้อมูลรอบ"          # summary.json, diagnosis.txt, waterfall.png, .cadu
IMAGE_EXT = {".png", ".jpg", ".jpeg"}

VARIANTS = {   # ส่วนท้ายชื่อไฟล์ของ SatDump → ชื่อที่แสดง
    "": "ภาพต้นฉบับ",
    "corrected": "แก้ความบิดเบี้ยว (corrected)",
    "map": "มีเส้นแผนที่ (map)",
    "corrected_map": "แก้ความบิดเบี้ยว + เส้นแผนที่",
}
VARIANT_RE = re.compile(r"_(corrected_map|corrected|map)$")

# ช่วงความยาวคลื่นของแต่ละช่องตามสเปกเครื่องมือ MSU-MR (ใช้แสดงคำอธิบายเท่านั้น)
MSU_MR_BANDS = {
    "1": "แสงที่มองเห็น 0.5–0.7 µm", "2": "อินฟราเรดใกล้ 0.7–1.1 µm", "3": "อินฟราเรดคลื่นสั้น 1.6–1.8 µm",
    "4": "อินฟราเรด 3.5–4.1 µm", "5": "อินฟราเรดความร้อน 10.5–11.5 µm", "6": "อินฟราเรดความร้อน 11.5–12.5 µm",
}

# (regex ของชื่อไฟล์ที่ตัดนามสกุลและ variant แล้ว, ชื่อโฟลเดอร์) — ตรวจตามลำดับ
DEFAULT_RULES: list[tuple[str, str]] = [
    (r"^msu_mr_rgb_MSU-MR_124_False_Color$", "สีเทียม 124 (False Color)"),
    (r"^msu_mr_rgb_AVHRR_221_False_Color$", "สีเทียม 221 (False Color)"),
    (r"^msu_mr_rgb_MCIR$", "MCIR"),
    (r"^msu_mr_rgb_MSA$", "MSA"),
    (r"^msu_mr_3\.9_um_Shortwave_IR", "อินฟราเรดคลื่นสั้น 3.9 µm"),
    (r"^MSU-MR-(\d)$", "ช่อง {1} (MSU-MR-{1})"),
    (r"^msu_mr_rgb_(.+)$", "RGB {1}"),
]
BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')     # ตัวอักษรที่ Windows ห้ามใช้ในชื่อโฟลเดอร์


def safe_folder(name: str) -> str:
    name = BAD_CHARS.sub("-", name).strip().strip(".")
    return name[:120] or OTHER


def split_variant(stem: str) -> tuple[str, str]:
    m = VARIANT_RE.search(stem)
    if not m:
        return stem, ""
    return stem[:m.start()], m.group(1)


def classify(station_path: str, extra_rules: list | None = None) -> dict:
    """คืน {kind, type_folder, variant, variant_label, description}"""
    p = PurePosixPath(station_path)
    ext = p.suffix.lower()
    if p.name == "waterfall.png":
        return _res("waterfall", PASS_DATA, "", "ภาพ waterfall ของสัญญาณ")
    if ext == ".cadu":
        return _res("cadu", PASS_DATA, "", "ข้อมูลดิบที่ถอดแล้ว (.cadu)")
    if ext not in IMAGE_EXT:
        return _res("meta", PASS_DATA, "", "ข้อมูลรอบ")
    base, variant = split_variant(p.stem)
    rules = [(r["pattern"], r["folder"]) for r in (extra_rules or []) if r.get("pattern") and r.get("folder")]
    for pattern, folder in rules + DEFAULT_RULES:
        try:
            m = re.search(pattern, base)
        except re.error:
            continue
        if m:
            name = folder
            for i, g in enumerate(m.groups(), start=1):
                name = name.replace("{%d}" % i, (g or "").replace("_", " "))
            desc = ""
            ch = re.match(r"^MSU-MR-(\d)$", base)
            if ch:
                desc = MSU_MR_BANDS.get(ch.group(1), "")
            if "Uncalibrated" in base:
                desc = "ยังไม่สอบเทียบค่า (Uncalibrated)"
            return _res("image", safe_folder(name), variant, desc)
    return _res("image", OTHER, variant, "")


def _res(kind: str, folder: str, variant: str, desc: str) -> dict:
    return {"kind": kind, "type_folder": folder, "variant": variant,
            "variant_label": VARIANTS.get(variant, variant), "description": desc}


def pass_folder_name(local_time: str, satellite: str, fallback_id: str) -> str:
    """ชื่อโฟลเดอร์ชุดภาพ เช่น 15-26_METEOR-M2-4"""
    sat = re.sub(r"\s+", "-", satellite.strip()) if satellite else ""
    if not sat:
        m = re.match(r"^\d{4}-\d{2}-\d{2}_\d{4}_(.+)$", fallback_id)
        sat = m.group(1) if m else fallback_id
    return safe_folder(f"{local_time.replace(':', '-')[:5]}_{sat}")
