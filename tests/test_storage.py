"""ทดสอบการลบภาพในเครื่อง (เลือกวัน-รอบ), การไม่ดึงกลับเอง, การดึงกลับพร้อมแท็ก/โน้ต, ความปลอดภัยของ path, ล้างภาพย่อ"""
from __future__ import annotations

import json

from conftest import run_jobs
from test_viewer import add_three, sync

from app import db, jobs, storage

P1, P2, P3 = "2026-12-15_0855_METEOR-M2-3", "2026-12-16_1526_METEOR-M2-4", "2026-12-17_0130_METEOR-M2-4"


def setup_lib(v, st):
    add_three(st)
    j = sync(v, mode="all")
    assert j["status"] == "done", j
    v.client.post("/api/station/refresh")


def purge(v, ids, **kw):
    r = v.client.post("/api/purge", json={"pass_ids": ids, **kw})
    assert r.status_code == 200, r.text
    run_jobs()
    return v.client.get(f"/api/jobs/{r.json()['job_id']}").json()


def files_of(pid):
    return db.rows("SELECT * FROM files WHERE pass_id=?", (pid,))


def test_overview_lists_days_and_passes(viewer, station):
    setup_lib(viewer, station)
    o = viewer.client.get("/api/storage").json()
    assert [d["date"] for d in o["days"]] == ["2026-12-17", "2026-12-16", "2026-12-15"]
    p = o["days"][1]["passes"][0]
    assert p["id"] == P2 and p["files"] == 7 and p["images"] == 4 and p["on_station"] and p["days_left"] > 20
    assert p["bytes"] == sum(f["size"] for f in station.passes[P2]["files"])
    assert o["library_bytes"] == sum(d["bytes"] for d in o["days"]) and o["removed"] == []
    assert o["cache"]["thumbs_files"] > 0


def test_purge_one_pass_removes_files_rows_thumbs_and_empty_folders(viewer, station):
    setup_lib(viewer, station)
    lib = viewer.paths["library"]
    fids = [f["id"] for f in files_of(P2)]
    assert (viewer.paths["cache"] / "thumbs" / f"{fids[0]}.jpg").exists()
    j = purge(viewer, [P2])
    assert j["status"] == "done" and "ลบ 1 รอบ" in j["message"] and "7 ไฟล์" in j["message"], j
    assert not (lib / "2026-12-16").exists()                       # โฟลเดอร์วันที่ว่าง → ลบด้วย
    assert not files_of(P2) and not db.one("SELECT 1 FROM passes WHERE id=?", (P2,))
    assert not any((viewer.paths["cache"] / "thumbs" / f"{i}.jpg").exists() for i in fids)
    # รอบอื่นไม่ถูกแตะ (P3 = 01:30 น. วันที่ 17)
    assert len(files_of(P1)) == 7 and len(files_of(P3)) == 7
    assert (lib / "2026-12-15" / "08-55_METEOR-M2-3" / "MCIR" / "msu_mr_rgb_MCIR.png").exists()
    o = viewer.client.get("/api/storage").json()
    assert [r["id"] for r in o["removed"]] == [P2] and o["removed"][0]["block"] and o["removed"][0]["on_station"]
    assert viewer.client.get(f"/api/thumb/{fids[0]}").status_code == 404


def test_purge_keeps_untracked_files_and_whole_day_selection(viewer, station):
    setup_lib(viewer, station)
    lib = viewer.paths["library"]
    mine = lib / "2026-12-15" / "08-55_METEOR-M2-3" / "MCIR" / "my_edit.png"
    mine.write_bytes(b"user file")
    (lib / "2026-12-15" / "08-55_METEOR-M2-3" / ".DS_Store").write_bytes(b"x")
    j = purge(viewer, [P1, P3])
    assert j["status"] == "done" and "ลบ 2 รอบ" in j["message"] and "1 ไฟล์ในโฟลเดอร์เดิม" in j["message"], j
    assert mine.exists() and mine.read_bytes() == b"user file"     # ไฟล์ที่คุณวางเองไม่ถูกลบ
    assert not (lib / "2026-12-15" / "08-55_METEOR-M2-3" / "ข้อมูลรอบ").exists()
    assert not (lib / "2026-12-17").exists() and (lib / "2026-12-16").exists()


def test_blocked_pass_is_not_downloaded_again(viewer, station):
    setup_lib(viewer, station)
    purge(viewer, [P2])
    pl = viewer.client.post("/api/plan", json={"mode": "all"}).json()
    assert pl["files"] == 0 and pl["skipped_removed"] == 1
    n = len(station.file_gets())
    j = sync(viewer, mode="range", **{"from": "2026-12-16", "to": "2026-12-16"})
    assert j["status"] == "done" and len(station.file_gets()) == n and not files_of(P2)
    cal = viewer.client.get("/api/calendar").json()["days"]["2026-12-16"]
    assert cal["removed"] == 1 and cal["local"] == 0
    assert all(x["id"] != P2 for x in viewer.client.get("/api/status").json()["expiring"])


def test_unblocked_pass_comes_back_on_next_sync_with_tags_notes_labels(viewer, station):
    setup_lib(viewer, station)
    f = next(x for x in files_of(P2) if x["kind"] == "image")
    viewer.client.patch(f"/api/file/{f['id']}", json={"tags": ["พายุ", "ทดสอบ"], "note": "ดูขอบขวา",
                                                     "manual_label": "fail"})
    viewer.client.patch(f"/api/pass/{P2}", json={"note": "รอบนี้ฟ้าโปร่ง"})
    j = purge(viewer, [P2], block=False)
    assert "จะถูกดึงกลับ" in j["message"]
    assert viewer.client.post("/api/plan", json={"mode": "all"}).json()["files"] == 7
    sync(viewer, mode="all")
    g = next(x for x in files_of(P2) if x["station_path"] == f["station_path"])
    assert (g["tags"], g["note"], g["manual_label"]) == ("ทดสอบ,พายุ", "ดูขอบขวา", "fail")
    assert db.one("SELECT note FROM passes WHERE id=?", (P2,))["note"] == "รอบนี้ฟ้าโปร่ง"
    assert not db.one("SELECT 1 FROM removed_passes WHERE id=?", (P2,))   # ดึงครบแล้ว → ลบบันทึก


def test_restore_button_downloads_only_that_pass(viewer, station):
    setup_lib(viewer, station)
    f = next(x for x in files_of(P1) if x["kind"] == "image")
    viewer.client.patch(f"/api/file/{f['id']}", json={"tags": ["เก็บไว้"]})
    purge(viewer, [P1, P2])
    r = viewer.client.post("/api/restore", json={"pass_ids": [P1]})
    assert r.status_code == 200, r.text
    run_jobs()
    j = viewer.client.get(f"/api/jobs/{r.json()['job_id']}").json()
    assert j["status"] == "done" and j["params"]["mode"] == "passes", j
    assert len(files_of(P1)) == 7 and not files_of(P2)
    assert next(x for x in files_of(P1) if x["station_path"] == f["station_path"])["tags"] == "เก็บไว้"
    assert [x["id"] for x in viewer.client.get("/api/storage").json()["removed"]] == [P2]


def test_pass_gone_from_station_needs_permanent_confirmation(viewer, station):
    setup_lib(viewer, station)
    del station.passes[P1]                         # Pi ลบรอบนี้ไปแล้ว
    viewer.client.post("/api/station/refresh")
    pl = viewer.client.post("/api/purge/plan", json={"pass_ids": [P1, P2]}).json()
    assert pl["passes"] == 2 and [x["id"] for x in pl["not_on_station"]] == [P1]
    r = viewer.client.post("/api/purge", json={"pass_ids": [P1, P2]})
    assert r.status_code == 409 and "ดึงกลับไม่ได้" in r.json()["detail"]
    assert len(files_of(P1)) == 7                  # ยังไม่ลบอะไร
    j = purge(viewer, [P1, P2], confirm_permanent=True)
    assert j["status"] == "done" and not files_of(P1)
    r = viewer.client.post("/api/restore", json={"pass_ids": [P1]})
    assert r.status_code == 409
    assert viewer.client.post("/api/removed/forget", json={"pass_ids": [P1]}).json()["forgotten"] == 1
    assert [x["id"] for x in viewer.client.get("/api/storage").json()["removed"]] == [P2]


def test_restore_reports_pass_missing_on_station(viewer, station):
    setup_lib(viewer, station)
    purge(viewer, [P1, P2])
    del station.passes[P1]                         # ลบจาก Pi หลังจากเราอ่าน manifest ไปแล้ว
    r = viewer.client.post("/api/restore", json={"pass_ids": [P1, P2]})
    run_jobs()
    j = viewer.client.get(f"/api/jobs/{r.json()['job_id']}").json()
    assert j["status"] == "done" and "ไม่พบบนสถานี 1 รอบ" in j["message"], j
    assert len(files_of(P2)) == 7


def test_path_outside_library_is_never_deleted(viewer, station):
    setup_lib(viewer, station)
    victim = viewer.tmp / "outside.txt"
    victim.write_text("ห้ามลบ", encoding="utf-8")
    f = files_of(P2)[0]
    db.run("UPDATE files SET local_path=? WHERE id=?", ("../../outside.txt", f["id"]))
    db.run("UPDATE passes SET folder=? WHERE id=?", ("../..", P2))
    j = purge(viewer, [P2])
    assert j["status"] == "done" and victim.exists() and viewer.paths["library"].exists()


def test_push_of_removed_pass_is_skipped(viewer, station):
    setup_lib(viewer, station)
    purge(viewer, [P2])
    d = viewer.paths["inbox"] / P2
    d.mkdir()
    (d / "metadata.json").write_text(json.dumps({"pass_id": P2, "files": []}), encoding="utf-8")
    (d / "COMPLETE").write_text("", encoding="utf-8")
    assert jobs.import_inbox(jobs.cfg()) == 0
    assert not d.exists() and not db.one("SELECT 1 FROM passes WHERE id=?", (P2,))


def test_validation_and_cache_clear(viewer, station):
    setup_lib(viewer, station)
    assert viewer.client.post("/api/purge", json={"pass_ids": []}).status_code == 400
    assert viewer.client.post("/api/purge", json={"pass_ids": ["ไม่มีรอบนี้"]}).status_code == 404
    assert viewer.client.post("/api/purge", json={"pass_ids": [P2]},
                              headers={"X-Requested-With": ""}).status_code == 403
    before = viewer.client.get("/api/storage").json()["cache"]
    r = viewer.client.post("/api/cache/clear", json={"what": "thumbs"}).json()
    assert r["files"] == before["thumbs_files"] and r["bytes"] == before["thumbs_bytes"] > 0
    assert viewer.client.get("/api/storage").json()["cache"]["thumbs_files"] == 0
    fid = files_of(P2)[0]["id"]
    img = next(x for x in files_of(P2) if x["kind"] == "image")["id"]
    assert viewer.client.get(f"/api/thumb/{img}").status_code == 200      # สร้างใหม่เองเมื่อเปิดดู
    (viewer.paths["tmp"] / "abc.part").write_bytes(b"x" * 10)
    assert viewer.client.post("/api/cache/clear", json={"what": "parts"}).json() == {"bytes": 10, "files": 1}
    assert viewer.client.post("/api/cache/clear", json={"what": "db"}).status_code == 400
    assert fid


def test_cancel_purge_keeps_remaining_passes(viewer, station):
    setup_lib(viewer, station)
    r = viewer.client.post("/api/purge", json={"pass_ids": [P1, P2, P3]})
    jid = r.json()["job_id"]
    orig = storage.purge_pass

    def one_then_cancel(pid, block):
        out = orig(pid, block)
        jobs._cancel.add(jid)
        return out
    storage.purge_pass = one_then_cancel
    try:
        run_jobs()
    finally:
        storage.purge_pass = orig
    j = viewer.client.get(f"/api/jobs/{jid}").json()
    assert j["status"] == "cancelled" and "ลบไป 1 รอบ" in j["message"], j
    assert not files_of(P1) and len(files_of(P2)) == 7 and len(files_of(P3)) == 7


def test_unknown_station_state_needs_confirmation(viewer, station):
    add_three(station)
    sync(viewer, mode="all")
    db.run("DELETE FROM meta WHERE key IN ('manifest','manifest_at')")      # เหมือนยังไม่เคยอ่านข้อมูลสถานี
    o = viewer.client.get("/api/storage").json()
    assert o["days"][0]["passes"][0]["on_station"] is None
    pl = viewer.client.post("/api/purge/plan", json={"pass_ids": [P2]}).json()
    assert pl["station_known"] is False and len(pl["not_on_station"]) == 1
    r = viewer.client.post("/api/purge", json={"pass_ids": [P2]})
    assert r.status_code == 409 and "ยังไม่รู้" in r.json()["detail"]


def test_expired_on_station_counts_as_gone(viewer, station):
    add_three(station)
    sync(viewer, mode="all")
    station.passes[P1]["expires_at"] = "2020-01-01T00:00:00+00:00"
    viewer.client.post("/api/station/refresh")
    pl = viewer.client.post("/api/purge/plan", json={"pass_ids": [P1, P2]}).json()
    assert [x["id"] for x in pl["not_on_station"]] == [P1]
