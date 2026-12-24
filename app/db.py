"""ฐานข้อมูลคลังภาพ (SQLite ไฟล์เดียว อยู่ใน data/meteor.db)"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS passes (
    id TEXT PRIMARY KEY,              -- ชื่อรอบบนสถานี เช่น 2026-12-17_1526_METEOR-M2-4
    satellite TEXT, norad_id INTEGER,
    aos_utc TEXT, los_utc TEXT,
    local_date TEXT, local_time TEXT, -- ตามเขตเวลาที่ตั้ง (ใช้จัดโฟลเดอร์)
    max_el REAL, frequency_mhz REAL, success INTEGER, pipeline TEXT, signal_db REAL,
    folder TEXT,                      -- โฟลเดอร์ในคลัง (เทียบกับ library/)
    source TEXT,                      -- pull / push
    complete INTEGER DEFAULT 0,       -- ได้ไฟล์ครบตาม manifest แล้ว
    synced_at TEXT, note TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pass_id TEXT NOT NULL REFERENCES passes(id) ON DELETE CASCADE,
    station_path TEXT NOT NULL,       -- path ภายในรอบบนสถานี
    local_path TEXT NOT NULL,         -- path ในคลัง (เทียบกับ library/)
    kind TEXT,                        -- image / cadu / meta / waterfall
    type_folder TEXT, variant TEXT,
    size INTEGER, sha256 TEXT,
    width INTEGER, height INTEGER,
    quality_score REAL, quality_label TEXT, manual_label TEXT, metrics TEXT,
    note TEXT DEFAULT '', tags TEXT DEFAULT '',
    added_at TEXT,
    UNIQUE(pass_id, station_path)
);
CREATE INDEX IF NOT EXISTS files_sha ON files(sha256);
CREATE INDEX IF NOT EXISTS files_pass ON files(pass_id);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT, title TEXT, params TEXT,
    status TEXT,                      -- queued / running / done / partial / failed / cancelled
    total_files INTEGER DEFAULT 0, done_files INTEGER DEFAULT 0,
    total_bytes INTEGER DEFAULT 0, done_bytes INTEGER DEFAULT 0,
    message TEXT DEFAULT '', errors TEXT DEFAULT '[]',
    created_at TEXT, started_at TEXT, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id INTEGER REFERENCES files(id) ON DELETE CASCADE,
    processor TEXT, version TEXT, output_path TEXT, data TEXT, created_at TEXT,
    UNIQUE(file_id, processor, version)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS removed_passes (  -- รอบที่ลบออกจากเครื่องแล้ว (ภาพบนสถานีไม่ได้ถูกลบ)
    id TEXT PRIMARY KEY,
    local_date TEXT, local_time TEXT, satellite TEXT, max_el REAL,
    files INTEGER, bytes INTEGER, removed_at TEXT,
    block INTEGER DEFAULT 1,          -- 1 = ไม่ต้องดึงกลับเองตอนดึงภาพ/ซิงก์อัตโนมัติ/Pi ส่งมา
    saved TEXT                        -- แท็ก โน้ต ผลคัดที่ตั้งเอง (คืนให้เมื่อดึงกลับมา)
);
"""

_lock = threading.Lock()
_path: Path | None = None


def init(path: Path) -> None:
    global _path
    _path = path
    with conn() as c:
        c.executescript(SCHEMA)
        have = {r[1] for r in c.execute("PRAGMA table_info(files)")}
        for col, typ in (("ai_p_good", "REAL"), ("ai_label", "TEXT"), ("ai_model", "TEXT"), ("ai_at", "TEXT")):
            if col not in have:                       # ฐานข้อมูลจากรุ่น 1.0 → เพิ่มคอลัมน์ ข้อมูลเดิมอยู่ครบ
                c.execute(f"ALTER TABLE files ADD COLUMN {col} {typ}")
        c.execute("CREATE INDEX IF NOT EXISTS files_ai ON files(ai_label)")


@contextmanager
def conn():
    assert _path is not None, "ยังไม่ได้เรียก db.init()"
    c = sqlite3.connect(_path, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA journal_mode=WAL")
    try:
        yield c
        c.commit()
    finally:
        c.close()


def rows(sql: str, args=()) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def one(sql: str, args=()) -> dict | None:
    with conn() as c:
        r = c.execute(sql, args).fetchone()
        return dict(r) if r else None


def run(sql: str, args=()) -> int:
    with _lock, conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


def get_meta(key: str, default=None):
    r = one("SELECT value FROM meta WHERE key=?", (key,))
    if not r:
        return default
    try:
        return json.loads(r["value"])
    except ValueError:
        return default


def set_meta(key: str, value) -> None:
    run("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value, ensure_ascii=False)))
