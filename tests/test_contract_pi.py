"""ทดสอบร่วมกับโค้ดจริงของ Pi (meteor-rx/gallery.py): manifest ที่ Pi สร้าง → โปรแกรมคลังภาพดึงได้ครบ
ข้ามอัตโนมัติถ้าไม่มีโฟลเดอร์ meteor-rx อยู่ข้างๆ"""
from __future__ import annotations

import base64
import json
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from conftest import PASSWORD, USER, png_bytes, run_jobs

PI = Path(__file__).resolve().parents[2] / "meteor-rx"
pytestmark = pytest.mark.skipif(not (PI / "gallery.py").exists(), reason="ไม่มีโค้ดของ Pi (meteor-rx) ข้างๆ")

REAL_NAMES = """msu_mr_rgb_MSU-MR_124_False_Color.png msu_mr_rgb_MCIR.png MSU-MR-4.png msu_mr_rgb_MSA_corrected.png
msu_mr_rgb_MSA.png msu_mr_rgb_MCIR_corrected.png MSU-MR-2.png msu_mr_rgb_MSU-MR_124_False_Color_corrected.png
msu_mr_rgb_MCIR_map.png MSU-MR-1.png msu_mr_3.9_um_Shortwave_IR_(Uncalibrated)_map.png
msu_mr_3.9_um_Shortwave_IR_(Uncalibrated).png msu_mr_rgb_AVHRR_221_False_Color.png
msu_mr_3.9_um_Shortwave_IR_(Uncalibrated)_corrected.png msu_mr_rgb_MSA_corrected_map.png
msu_mr_3.9_um_Shortwave_IR_(Uncalibrated)_corrected_map.png msu_mr_rgb_AVHRR_221_False_Color_corrected.png
msu_mr_rgb_MSA_map.png msu_mr_rgb_MCIR_corrected_map.png""".split()


def serve(site: Path, passes: Path):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            want = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
            if self.headers.get("Authorization") != want:
                self.send_response(401)
                self.end_headers()
                return
            path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
            f = site / "manifest.json" if path == "/manifest.json" else passes / path[len("/files/"):] \
                if path.startswith("/files/") and "baseband" not in path else None
            if f is None or not f.is_file():
                self.send_response(404)
                self.end_headers()
                return
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_real_pi_manifest_round_trip(viewer, tmp_path, monkeypatch):
    sys.path.insert(0, str(PI))
    import gallery  # โค้ดจริงของ Pi
    passes = tmp_path / "pi_passes"
    d = passes / "2026-12-17_1526_METEOR-M2-4"
    mm = d / "decoded_meteor_m2-x_lrpt" / "MSU-MR"
    mm.mkdir(parents=True)
    for i, n in enumerate(REAL_NAMES):
        (mm / n).write_bytes(png_bytes("good", i, w=200, h=400))
    (d / "decoded_meteor_m2-x_lrpt" / "meteor_m2-x_lrpt.cadu").write_bytes(b"c" * 3000)
    (d / "baseband.cs8").write_bytes(b"iq" * 1000)
    (d / "waterfall.png").write_bytes(png_bytes("good", 99, w=100, h=100))
    (d / "summary.json").write_text(json.dumps({
        "satellite": "METEOR-M2 4", "norad_id": 59051, "aos": "2026-12-17T15:26:10+07:00",
        "los": "2026-12-17T15:37:00+07:00", "max_elevation_deg": 45.1234, "success": True}), encoding="utf-8")
    site = tmp_path / "site"
    site.mkdir()
    gallery.build_manifest({"storage": {"keep_passes_days": 30}, "station": {"latitude": 13.7}}, site, [d])

    srv = serve(site, passes)
    from app import db, jobs, station
    jobs.cfg()["station"]["urls"] = [f"http://127.0.0.1:{srv.server_address[1]}"]
    station._chosen.update(url=None, at=0.0)
    r = viewer.client.post("/api/sync", json={"mode": "all"})
    run_jobs()
    j = viewer.client.get(f"/api/jobs/{r.json()['job_id']}").json()
    srv.shutdown()
    assert j["status"] == "done", j
    lib = viewer.paths["library"] / "2026-12-17" / "15-26_METEOR-M2-4"
    folders = sorted(p.name for p in lib.iterdir())
    assert folders == sorted(["MCIR", "MSA", "สีเทียม 124 (False Color)", "สีเทียม 221 (False Color)",
                              "อินฟราเรดคลื่นสั้น 3.9 µm", "ช่อง 1 (MSU-MR-1)", "ช่อง 2 (MSU-MR-2)",
                              "ช่อง 4 (MSU-MR-4)", "ข้อมูลรอบ"])
    assert len(list((lib / "MCIR").iterdir())) == 4 and len(list((lib / "อินฟราเรดคลื่นสั้น 3.9 µm").iterdir())) == 4
    assert not list(lib.rglob("baseband*"))
    assert db.one("SELECT COUNT(*) n FROM files WHERE kind='image'")["n"] == len(REAL_NAMES)
    assert db.one("SELECT complete, max_el FROM passes")["complete"] == 1
