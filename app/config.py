"""โหลด/บันทึกค่าตั้ง และตำแหน่งไฟล์ต่างๆ ของโปรแกรม"""
from __future__ import annotations

import copy
import logging
import os
import shutil
import tempfile
from pathlib import Path

import yaml

APP_DIR = Path(__file__).resolve().parent.parent          # โฟลเดอร์โปรแกรม (มี start.command ฯลฯ)
WEB_DIR = APP_DIR / "web"
VERSION = "1.3.0"
log = logging.getLogger("meteor-viewer")

DEFAULTS: dict = {
    "station": {"urls": [], "username": "meteor", "password": "", "timeout_s": 30},
    "sync": {"include_cadu": True, "include_failed_passes": False, "auto_sync_minutes": 0,
             "expiry_warn_days": 7, "retries": 3},
    "server": {"host": "127.0.0.1", "port": 8765, "open_browser": True},
    "push": {"enabled": False, "host": "0.0.0.0", "port": 8766, "token": ""},
    "display": {"timezone": "Asia/Bangkok"},
    "quality": {"pass_score": 80, "review_score": 50, "black_level": 8, "min_lines": 300},
    "ai": {"enabled": True, "threshold": None, "auto_run": True, "device": "auto", "batch": 8},
    "data_dir": "data",
    "extra_type_rules": [],
}


def config_path() -> Path:
    return Path(os.environ.get("METEOR_CONFIG") or APP_DIR / "config.yaml")


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load() -> dict:
    p = config_path()
    if not p.exists():
        example = APP_DIR / "config.example.yaml"
        if example.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(example, p)
            _private(p)
            log.info("สร้างไฟล์ตั้งค่าใหม่จากตัวอย่าง: %s", p)
    raw = {}
    if p.exists():
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    cfg = _merge(DEFAULTS, raw)
    # ค่าจาก environment (ใช้ใน Docker) มีลำดับสูงกว่าไฟล์
    if os.environ.get("METEOR_DATA"):
        cfg["data_dir"] = os.environ["METEOR_DATA"]
    if os.environ.get("METEOR_HOST"):
        cfg["server"]["host"] = os.environ["METEOR_HOST"]
    if os.environ.get("METEOR_PORT"):
        cfg["server"]["port"] = int(os.environ["METEOR_PORT"])
    return cfg


def save(cfg: dict) -> None:
    """บันทึกแบบ atomic — เก็บเฉพาะค่าที่ผู้ใช้ตั้ง (ไม่เขียนค่าจาก environment ทับ)"""
    p = config_path()
    current = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}
    current = current or {}
    for k in ("station", "sync", "push", "display", "quality", "server", "ai"):
        if k in cfg:
            current[k] = _merge(current.get(k) or {}, cfg[k])
    if "extra_type_rules" in cfg:
        current["extra_type_rules"] = cfg["extra_type_rules"]
    text = ("# ตั้งค่าโปรแกรมคลังภาพ — บันทึกจากหน้าเว็บ (ไฟล์นี้มีรหัสผ่าน อย่าส่งให้คนอื่น)\n"
            + yaml.safe_dump(current, allow_unicode=True, sort_keys=False))
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".cfg-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, p)
    _private(p)


def _private(p: Path) -> None:
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass  # Windows: ไม่มีสิทธิ์แบบ Unix


def data_dir(cfg: dict) -> Path:
    d = Path(cfg["data_dir"]).expanduser()
    if not d.is_absolute():
        d = APP_DIR / d
    return d


def paths(cfg: dict) -> dict[str, Path]:
    root = data_dir(cfg)
    out = {
        "root": root,
        "library": root / "library",      # คลังภาพ: วันที่/ชุดภาพ/ประเภทภาพ
        "cache": root / "cache",          # ภาพย่อ/ภาพตัวอย่าง
        "tmp": root / "tmp",              # ไฟล์ที่กำลังดาวน์โหลด (.part)
        "inbox": root / "inbox",          # ข้อมูลที่ Pi ส่งมาเอง (push)
        "exports": root / "exports",      # ZIP/CSV ที่ส่งออก
        "processed": root / "processed",  # ผลจากตัวประมวลผลภาพ (อนาคต)
        "db": root / "meteor.db",
    }
    for k, v in out.items():
        if k != "db":
            v.mkdir(parents=True, exist_ok=True)
    return out


def public_view(cfg: dict) -> dict:
    """ค่าตั้งที่ส่งให้เบราว์เซอร์ได้ — ไม่มีรหัสผ่าน/token"""
    c = copy.deepcopy(cfg)
    c["station"]["password_set"] = bool(c["station"].pop("password", ""))
    c["push"]["token_set"] = bool(c["push"].pop("token", ""))
    c["config_file"] = str(config_path())
    c["data_path"] = str(data_dir(cfg))
    return c
