"""ชุดทดสอบ: สถานีจำลอง (HTTP + รหัสผ่าน + Range + จำลองเน็ตหลุด/ไฟล์เสีย) และโปรแกรมคลังภาพในโฟลเดอร์ชั่วคราว"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from fake_station import PASSWORD, SAT_FILES, USER, FakeStation, png_bytes  # noqa: E402,F401


@pytest.fixture
def station(tmp_path):
    s = FakeStation(tmp_path / "station")
    yield s
    s.close()


@pytest.fixture
def viewer(tmp_path, monkeypatch, station):
    """โปรแกรมคลังภาพที่ชี้ไปยังสถานีจำลอง (ข้อมูลอยู่ใน tmp)"""
    from app import config, db, jobs, library
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(json.dumps({
        "station": {"urls": [station.url], "username": USER, "password": PASSWORD, "timeout_s": 10},
        "sync": {"retries": 3}, "data_dir": str(tmp_path / "data"),
    }), encoding="utf-8")
    monkeypatch.setenv("METEOR_CONFIG", str(cfg_file))
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setattr(jobs, "RETRY_WAIT", (0, 0, 0, 0))
    from app import station as st_mod
    st_mod._chosen.update(url=None, at=0.0)
    cfg = config.load()
    p = config.paths(cfg)
    db.init(p["db"])
    library.set_paths(p)
    jobs.set_cfg(cfg)
    jobs._state["last_inbox"] = 0.0
    jobs._cancel.clear()
    from app import api
    api._status_cache.update(t=0.0, probe=None)
    from fastapi.testclient import TestClient
    client = TestClient(api.app, base_url="http://127.0.0.1:8765",
                        headers={"X-Requested-With": "meteor-viewer"})
    return type("V", (), {"cfg": cfg, "paths": p, "client": client, "tmp": tmp_path})


def run_jobs():
    from app import jobs
    jobs.tick()
