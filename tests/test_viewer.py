"""ทดสอบทั้งระบบ: ดึงภาพตามช่วงวันที่, ตรวจ sha256, ดึงต่อเมื่อเน็ตหลุด, ออฟไลน์, push จาก Pi, ส่งออก, ความปลอดภัย"""
from __future__ import annotations

import hashlib
import io
import json
import time
import urllib.request
import zipfile

from conftest import PASSWORD, SAT_FILES, png_bytes, run_jobs

from app import classify, db, jobs, library, quality, station


def add_three(st):
    st.add_pass("2026-12-15_0855_METEOR-M2-3", "2026-12-15T08:55:10+07:00", sat="METEOR-M2 3")
    st.add_pass("2026-12-16_1526_METEOR-M2-4", "2026-12-16T15:26:00+07:00")
    st.add_pass("2026-12-17_0130_METEOR-M2-4", "2026-12-17T01:30:00+07:00")   # 18:30 UTC วันที่ 16


def sync(v, **body):
    r = v.client.post("/api/sync", json=body)
    assert r.status_code == 200, r.text
    run_jobs()
    return v.client.get(f"/api/jobs/{r.json()['job_id']}").json()


# ---------------------------------------------------------------- แยกประเภทจากชื่อไฟล์จริง
def test_classify_real_satdump_names():
    c = classify.classify
    assert c("decoded_meteor_m2-x_lrpt/MSU-MR/msu_mr_rgb_MSU-MR_124_False_Color_corrected.png")["type_folder"] \
        == "สีเทียม 124 (False Color)"
    r = c("decoded_meteor_m2-x_lrpt/MSU-MR/msu_mr_rgb_MCIR_corrected_map.png")
    assert (r["type_folder"], r["variant"]) == ("MCIR", "corrected_map")
    assert c("decoded_meteor_m2-x_lrpt/MSU-MR/MSU-MR-4.png")["type_folder"] == "ช่อง 4 (MSU-MR-4)"
    assert c("x/msu_mr_3.9_um_Shortwave_IR_(Uncalibrated)_map.png")["type_folder"] == "อินฟราเรดคลื่นสั้น 3.9 µm"
    assert c("x/msu_mr_rgb_Something_New.png")["type_folder"] == "RGB Something New"
    assert c("x/weird.png")["type_folder"] == classify.OTHER
    assert c("waterfall.png")["kind"] == "waterfall" and c("a/b.cadu")["type_folder"] == classify.PASS_DATA
    extra = [{"pattern": "^weird$", "folder": "แปลก"}]
    assert c("x/weird.png", extra)["type_folder"] == "แปลก"
    assert classify.safe_folder('a:b/c*?"<>|') == "a-b-c------"


# ---------------------------------------------------------------- ดึงตามช่วงวันที่
def test_sync_date_range_layout_and_sha(viewer, station):
    add_three(station)
    plan = viewer.client.post("/api/plan", json={"mode": "range", "from": "2026-12-16", "to": "2026-12-16"}).json()
    assert plan["passes"] == 1 and plan["files"] == 7
    assert plan["bytes"] == sum(f["size"] for f in station.passes["2026-12-16_1526_METEOR-M2-4"]["files"])
    j = sync(viewer, mode="range", **{"from": "2026-12-16", "to": "2026-12-16"})
    assert j["status"] == "done", j
    lib = viewer.paths["library"]
    pdir = lib / "2026-12-16" / "15-26_METEOR-M2-4"
    assert (pdir / "MCIR" / "msu_mr_rgb_MCIR.png").exists()
    assert (pdir / "MCIR" / "msu_mr_rgb_MCIR_corrected.png").exists()
    assert (pdir / "สีเทียม 221 (False Color)" / "msu_mr_rgb_AVHRR_221_False_Color.png").exists()
    assert (pdir / "ช่อง 1 (MSU-MR-1)" / "MSU-MR-1.png").exists()
    assert (pdir / "ข้อมูลรอบ" / "waterfall.png").exists() and (pdir / "ข้อมูลรอบ" / "meteor_m2-x_lrpt.cadu").exists()
    for f in station.passes["2026-12-16_1526_METEOR-M2-4"]["files"]:
        row = db.one("SELECT * FROM files WHERE station_path=?", (f["path"],))
        assert hashlib.sha256((lib / row["local_path"]).read_bytes()).hexdigest() == f["sha256"]
    assert not (lib / "2026-12-15").exists() and not (lib / "2026-12-17").exists()
    assert db.one("SELECT complete FROM passes WHERE id='2026-12-16_1526_METEOR-M2-4'")["complete"] == 1
    assert not list(viewer.paths["tmp"].glob("*.part"))


def test_local_date_uses_station_timezone_not_utc(viewer, station):
    add_three(station)
    sync(viewer, mode="all")
    p = db.one("SELECT * FROM passes WHERE id='2026-12-17_0130_METEOR-M2-4'")
    assert p["local_date"] == "2026-12-17" and p["local_time"] == "01:30:00"
    assert p["aos_utc"].startswith("2026-12-16T18:30")


def test_sync_is_incremental(viewer, station):
    add_three(station)
    assert sync(viewer, mode="all")["status"] == "done"
    n = len(station.file_gets())
    j = sync(viewer, mode="all")
    assert j["status"] == "done" and "ไม่มีอะไรใหม่" in j["message"]
    assert len(station.file_gets()) == n, "ซิงก์ซ้ำต้องไม่ดาวน์โหลดไฟล์ซ้ำ"
    # ไฟล์ในเครื่องหาย → ซิงก์ใหม่ดึงกลับมาเฉพาะไฟล์นั้น
    row = db.one("SELECT * FROM files WHERE kind='image' LIMIT 1")
    (viewer.paths["library"] / row["local_path"]).unlink()
    sync(viewer, mode="all")
    assert len(station.file_gets()) == n + 1


def test_corrupt_file_rejected_then_recovered(viewer, station):
    add_three(station)
    bad = "2026-12-16_1526_METEOR-M2-4/" + SAT_FILES[0]
    station.corrupt.add(bad)
    j = sync(viewer, mode="all")
    assert j["status"] == "partial" and "sha256" in j["errors"][0]["error"]
    assert db.one("SELECT * FROM files WHERE station_path=? AND pass_id=?",
                  (SAT_FILES[0], "2026-12-16_1526_METEOR-M2-4")) is None
    assert db.one("SELECT complete FROM passes WHERE id='2026-12-16_1526_METEOR-M2-4'")["complete"] == 0
    station.corrupt.clear()
    assert sync(viewer, mode="all")["status"] == "done"
    assert db.one("SELECT complete FROM passes WHERE id='2026-12-16_1526_METEOR-M2-4'")["complete"] == 1


def test_connection_drop_resumes_with_range(viewer, station):
    station.add_pass("2026-12-16_1526_METEOR-M2-4", "2026-12-16T15:26:00+07:00")
    key = "2026-12-16_1526_METEOR-M2-4/" + SAT_FILES[2]
    station.drop_once.add(key)
    assert sync(viewer, mode="all")["status"] == "done"
    gets = [r for r in station.file_gets() if SAT_FILES[2].split("/")[-1] in r["path"]]
    assert len(gets) == 2 and gets[0]["range"] is None and gets[1]["range"].startswith("bytes=")
    assert gets[1]["range"] != "bytes=0-", "ต้องดึงต่อจากส่วนที่ได้แล้ว ไม่เริ่มใหม่"


def test_identical_content_is_copied_not_downloaded(viewer, station):
    same = png_bytes("good", seed=42)
    station.add_pass("2026-12-16_1526_METEOR-M2-4", "2026-12-16T15:26:00+07:00",
                     files={SAT_FILES[0]: same})
    station.add_pass("2026-12-17_1526_METEOR-M2-4", "2026-12-17T15:26:00+07:00",
                     files={SAT_FILES[0]: same})
    assert sync(viewer, mode="all")["status"] == "done"
    assert len(station.file_gets()) == 1
    assert db.one("SELECT COUNT(*) n FROM files")["n"] == 2


def test_failed_passes_skipped_by_default(viewer, station):
    station.add_pass("2026-12-16_1526_METEOR-M2-4", "2026-12-16T15:26:00+07:00", success=False,
                     files={"waterfall.png": png_bytes(seed=1), "diagnosis.txt": b"x"})
    plan = viewer.client.post("/api/plan", json={"mode": "all"}).json()
    assert plan["passes"] == 0 and plan["skipped_failed"] == 1


def test_cadu_optional(viewer, station):
    add_three(station)
    jobs.cfg()["sync"]["include_cadu"] = False
    plan = viewer.client.post("/api/plan", json={"mode": "all"}).json()
    assert plan["files"] == 3 * 6


# ---------------------------------------------------------------- คัดภาพ
def test_quality_scores(tmp_path):
    q = {"pass_score": 80, "review_score": 50, "min_lines": 300}
    for kind, want in (("good", "pass"), ("missing", "fail"), ("dark", "fail")):
        p = tmp_path / f"{kind}.png"
        p.write_bytes(png_bytes(kind))
        s, label, reasons = quality.score(quality.measure(p), q)
        assert label == want, (kind, s, reasons)
    p = tmp_path / "short.png"
    p.write_bytes(png_bytes("good", h=100))
    assert quality.score(quality.measure(p), q)[1] != "pass"


def test_tree_filters_and_manual_label(viewer, station):
    station.add_pass("2026-12-16_1526_METEOR-M2-4", "2026-12-16T15:26:00+07:00", files={
        SAT_FILES[0]: png_bytes("good", 1), SAT_FILES[1]: png_bytes("missing", 2)})
    sync(viewer, mode="all")
    t = viewer.client.get("/api/tree", params={"labels": "pass,review"}).json()
    p = t["dates"][0]["passes"][0]
    assert t["dates"][0]["date"] == "2026-12-16" and p["time"] == "15:26:00" and p["images"] == 1
    allt = viewer.client.get("/api/tree", params={"labels": "pass,review,fail"}).json()
    assert allt["dates"][0]["passes"][0]["images"] == 2
    bad = viewer.client.get("/api/images", params={"labels": "fail"}).json()["images"][0]
    assert bad["quality_label"] == "fail" and bad["metrics"]["missing_rows_pct"] > 40
    r = viewer.client.patch(f"/api/file/{bad['id']}", json={"manual_label": "pass", "tags": ["ทดสอบ", "เมฆ"],
                                                           "note": "ดูดี"})
    assert r.json()["quality_label"] == "pass" and r.json()["manual"] and r.json()["tags"] == ["ทดสอบ", "เมฆ"]
    assert viewer.client.get("/api/tree", params={"labels": "pass"}).json()["dates"][0]["passes"][0]["images"] == 2
    assert len(viewer.client.get("/api/images", params={"q": "เมฆ", "labels": ""}).json()["images"]) == 1
    assert viewer.client.get(f"/api/thumb/{bad['id']}").headers["content-type"] == "image/jpeg"
    assert viewer.client.get(f"/api/preview/{bad['id']}").status_code == 200
    assert viewer.client.get(f"/api/caption/{bad['id']}").content[:4] == b"\x89PNG"


# ---------------------------------------------------------------- ออฟไลน์
def test_offline_still_browses_library(viewer, station):
    add_three(station)
    sync(viewer, mode="all")
    station.close()
    from app import api
    api._status_cache.update(t=0.0, probe=None)
    station_mod_reset()
    s = viewer.client.get("/api/status").json()
    assert s["station"]["online"] is False and s["counts"]["images"] == 12
    assert viewer.client.get("/api/tree").json()["dates"]
    img = viewer.client.get("/api/images").json()["images"][0]
    assert viewer.client.get(img["url"]).status_code == 200
    r = viewer.client.post("/api/plan", json={"mode": "all"})
    assert r.status_code == 503 and r.json()["detail"]
    j = sync(viewer, mode="all")
    assert j["status"] == "failed" and j["message"]
    cal = viewer.client.get("/api/calendar").json()["days"]
    assert cal["2026-12-16"]["station"] == 1 and cal["2026-12-16"]["local_complete"] == 1


def station_mod_reset():
    station._chosen.update(url=None, at=0.0)


def test_wrong_password_explained(viewer, station):
    station.add_pass("2026-12-16_1526_METEOR-M2-4", "2026-12-16T15:26:00+07:00")
    jobs.cfg()["station"]["password"] = "wrong"
    r = viewer.client.post("/api/settings/test").json()
    assert not r["ok"] and "รหัสผ่าน" in r["errors"][-1]["error"]


def test_second_url_used_when_first_down(viewer, station):
    station.add_pass("2026-12-16_1526_METEOR-M2-4", "2026-12-16T15:26:00+07:00")
    jobs.cfg()["station"]["urls"] = ["http://127.0.0.1:9", station.url]
    station_mod_reset()
    r = viewer.client.post("/api/settings/test").json()
    assert r["ok"] and r["url"].startswith(station.url) and r["errors"]


# ---------------------------------------------------------------- ใกล้ถูกลบจาก Pi
def test_expiring_warning(viewer, station):
    station.add_pass("2026-12-16_1526_METEOR-M2-4", "2026-12-16T15:26:00+07:00", expires_in_days=2.5)
    station.add_pass("2026-12-17_1526_METEOR-M2-4", "2026-12-17T15:26:00+07:00", expires_in_days=20)
    viewer.client.post("/api/station/refresh")
    exp = viewer.client.get("/api/status").json()["expiring"]
    assert [e["id"] for e in exp] == ["2026-12-16_1526_METEOR-M2-4"] and 2 < exp[0]["days_left"] < 3
    sync(viewer, mode="all")
    assert viewer.client.get("/api/status").json()["expiring"] == []


# ---------------------------------------------------------------- Pi ส่งมาเอง (push)
def test_push_from_pi_is_imported(viewer):
    from app.push_receiver import make_server
    import threading
    token = "push-token-0123456789"
    srv = make_server("127.0.0.1", 0, token, viewer.paths["inbox"])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}/api/v1/"
    img = png_bytes("good", 5)
    name = "decoded_meteor_m2-x_lrpt/MSU-MR/msu_mr_rgb_MCIR.png"
    meta = {"schema": "meteor-rx/pass/v1", "pass_id": "2026-12-18_0910_METEOR-M2-3", "satellite": "METEOR-M2 3",
            "aos": "2026-12-18T09:10:00+07:00", "los": "2026-12-18T09:21:00+07:00", "max_elevation_deg": 70.5,
            "success": True, "files": [{"name": name, "size": len(img), "sha256": hashlib.sha256(img).hexdigest()}]}

    def call(method, path, body=b"", headers=None):
        h = {"Authorization": f"Bearer {token}", "Content-Length": str(len(body)), **(headers or {})}
        with urllib.request.urlopen(urllib.request.Request(base + path, data=body, method=method, headers=h)) as r:
            return r.status

    assert call("POST", "passes", json.dumps(meta).encode()) == 200
    assert call("PUT", f"passes/{meta['pass_id']}/files/{name}", img,
                {"X-Content-SHA256": meta["files"][0]["sha256"]}) == 200
    assert call("POST", f"passes/{meta['pass_id']}/complete", b"{}") == 200
    srv.shutdown()
    assert jobs.import_inbox(jobs.cfg()) == 1
    p = db.one("SELECT * FROM passes WHERE id=?", (meta["pass_id"],))
    assert p["source"] == "push" and p["complete"] == 1 and p["local_date"] == "2026-12-18"
    assert (viewer.paths["library"] / "2026-12-18" / "09-10_METEOR-M2-3" / "MCIR" / "msu_mr_rgb_MCIR.png").exists()
    assert not list(viewer.paths["inbox"].iterdir())


# ---------------------------------------------------------------- ส่งออก
def test_export_zip_and_csv(viewer, station):
    add_three(station)
    sync(viewer, mode="all")
    ids = [i["id"] for i in viewer.client.get("/api/images", params={"type_folder": "MCIR"}).json()["images"]]
    assert len(ids) == 6
    r = viewer.client.post("/api/export", json={"file_ids": ids})
    assert r.status_code == 200 and r.json()["files"] == 6
    run_jobs()
    ex = viewer.client.get("/api/exports").json()["exports"]
    assert len(ex) == 1
    z = zipfile.ZipFile(io.BytesIO(viewer.client.get(f"/api/exports/{ex[0]['name']}").content))
    names = z.namelist()
    assert "รายการไฟล์.csv" in names and "ข้อมูลรอบ.csv" in names
    assert sum(1 for n in names if "/MCIR/" in n) == 6
    csv = viewer.client.get("/api/passes.csv").content.decode("utf-8")
    assert csv.startswith("\ufeff") and "มุมเงยสูงสุด" in csv and "55.1234" in csv
    assert viewer.client.get("/api/exports/..%2F..%2Fmeteor.db").status_code == 404


def test_cancel_queued_job(viewer, station):
    add_three(station)
    jid = viewer.client.post("/api/sync", json={"mode": "all"}).json()["job_id"]
    assert viewer.client.post(f"/api/jobs/{jid}/cancel").json()["ok"]
    run_jobs()
    assert viewer.client.get(f"/api/jobs/{jid}").json()["status"] == "cancelled"
    assert not station.file_gets()


def test_cancel_during_download_keeps_finished_files(viewer, station, monkeypatch):
    add_three(station)
    real = library.ingest_file
    count = {"n": 0}

    def ingest(*a, **k):
        count["n"] += 1
        if count["n"] == 3:
            jobs._cancel.add(jid)
        return real(*a, **k)

    monkeypatch.setattr(library, "ingest_file", ingest)
    jid = viewer.client.post("/api/sync", json={"mode": "all"}).json()["job_id"]
    run_jobs()
    j = viewer.client.get(f"/api/jobs/{jid}").json()
    assert j["status"] == "cancelled" and db.one("SELECT COUNT(*) n FROM files")["n"] == 3


# ---------------------------------------------------------------- ความปลอดภัย / ตั้งค่า
def test_guards(viewer):
    from fastapi.testclient import TestClient
    from app import api
    evil = TestClient(api.app, base_url="http://evil.example:8765")
    assert evil.get("/api/status").status_code == 403
    plain = TestClient(api.app, base_url="http://127.0.0.1:8765")
    assert plain.post("/api/sync", json={"mode": "all"}).status_code == 403
    assert plain.get("/").status_code == 200


def test_settings_never_leak_password(viewer, station):
    s = viewer.client.get("/api/settings").json()
    assert "password" not in s["station"] and s["station"]["password_set"]
    r = viewer.client.put("/api/settings", json={"station": {"urls": [station.url], "password": ""},
                                                  "sync": {"auto_sync_minutes": 15}})
    assert r.status_code == 200 and jobs.cfg()["station"]["password"] == PASSWORD
    assert jobs.cfg()["sync"]["auto_sync_minutes"] == 15
    assert viewer.client.put("/api/settings", json={"station": {"urls": ["ftp://x"]}}).status_code == 400
    assert viewer.client.put("/api/settings", json={"push": {"token": "short"}}).status_code == 400
    text = (viewer.tmp / "config.yaml").read_text(encoding="utf-8")
    assert PASSWORD in text      # เก็บในไฟล์ของเครื่องเท่านั้น
    assert PASSWORD not in json.dumps(viewer.client.get("/api/status").json())


def test_quality_threshold_change_rescores(viewer, station):
    station.add_pass("2026-12-16_1526_METEOR-M2-4", "2026-12-16T15:26:00+07:00",
                     files={SAT_FILES[0]: png_bytes("good", 1)})
    sync(viewer, mode="all")
    assert db.one("SELECT quality_label FROM files")["quality_label"] == "pass"
    viewer.client.put("/api/settings", json={"quality": {"pass_score": 101, "review_score": 100.5}})
    run_jobs()
    assert db.one("SELECT quality_label FROM files")["quality_label"] == "fail"


def test_auto_sync_runs_when_enabled(viewer, station):
    add_three(station)
    jobs.cfg()["sync"]["auto_sync_minutes"] = 1
    jobs._state["last_auto"] = time.time() - 120
    run_jobs()
    assert db.one("SELECT COUNT(*) n FROM passes")["n"] == 3


def test_saving_same_quality_does_not_queue_rescore(viewer):
    q = dict(jobs.cfg()["quality"])
    viewer.client.put("/api/settings", json={"quality": q})
    assert not db.rows("SELECT * FROM jobs WHERE kind='rescore'")
