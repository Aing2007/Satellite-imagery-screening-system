"""AI จำแนกภาพ: ติดตั้งโมเดล .pt, จำแนกอัตโนมัติ, threshold, ตัวกรอง, CSV — ผลคัดเดิมต้องไม่เปลี่ยน"""
from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path

import pytest
from conftest import SAT_FILES, png_bytes, run_jobs

torch = pytest.importorskip("torch")
timm = pytest.importorskip("timm")

from app import ai, db, jobs, library  # noqa: E402

MEAN, STD = [0.485, 0.456, 0.406], [0.229, 0.224, 0.225]


def make_model(path: Path, threshold: float = 0.5, seed: int = 0, arch: str = "convnext_atto") -> Path:
    """โมเดลเล็ก (น้ำหนักสุ่ม) ในรูปแบบ satq-1 เดียวกับที่สคริปต์เทรนส่งออก"""
    from app import satq_model
    torch.manual_seed(seed)
    core = timm.create_model(arch, pretrained=False, num_classes=1)
    deploy = satq_model.Deploy(core, MEAN, STD, 1.0)
    cfg = {"schema": "satq/1", "positive_class": "good", "threshold": threshold, "temperature": 1.0,
           "img_size": 64, "cache_max_side": 128, "model": "convnext_finetune", "architecture": arch,
           "pretrained": False, "mean": MEAN, "std": STD, "trained_at": "2026-12-24T10:00:00",
           "trained_on": "Darwin / mps", "n_images": {"train": 612, "test": 139},
           "metrics_test": {"accuracy": 0.964, "roc_auc": 0.9942}}
    torch.save({"format": "satq-1", "config": cfg, "state_dict": deploy.state_dict()}, path)
    return path


def upload(v, path: Path):
    return v.client.put("/api/ai/model", content=path.read_bytes(),
                        headers={"Content-Type": "application/octet-stream"})


def add_passes(st):
    st.add_pass("2026-12-16_1526_METEOR-M2-4", "2026-12-16T15:26:00+07:00", files={
        SAT_FILES[0]: png_bytes("good", 1), SAT_FILES[1]: png_bytes("missing", 2),
        SAT_FILES[3]: png_bytes("dark", 3), "waterfall.png": png_bytes("good", 9, 100, 80)})


def sync_all(v):
    jid = v.client.post("/api/sync", json={"mode": "all"}).json()["job_id"]
    run_jobs()
    return v.client.get(f"/api/jobs/{jid}").json()


def test_status_without_model(viewer):
    s = viewer.client.get("/api/ai/status").json()
    assert s["deps"]["installed"] and s["model"] is None and not s["active"]
    assert viewer.client.get("/api/status").json()["ai"]["active"] is False
    assert viewer.client.post("/api/ai/run", json={}).status_code == 400


def test_upload_rejects_wrong_files(viewer, tmp_path):
    bad = tmp_path / "x.pt"
    bad.write_bytes(b"not a model")
    assert upload(viewer, bad).status_code == 400
    torch.save({"hello": 1}, bad)
    r = upload(viewer, bad)
    assert r.status_code == 400 and "satq-1" in r.json()["detail"]
    assert not ai.model_path().exists()


def test_upload_classifies_and_never_changes_rule_labels(viewer, station, tmp_path):
    add_passes(station)
    assert sync_all(viewer)["status"] == "done"
    before = {r["id"]: (r["quality_label"], r["manual_label"]) for r in db.rows("SELECT * FROM files")}
    r = upload(viewer, make_model(tmp_path / "m.pt"))
    assert r.status_code == 200 and r.json()["job_id"], r.text           # จำแนกอัตโนมัติทันที
    run_jobs()
    imgs = db.rows("SELECT * FROM files WHERE kind='image'")
    assert imgs and all(0.0 <= x["ai_p_good"] <= 1.0 for x in imgs)
    assert all(x["ai_label"] == ("good" if x["ai_p_good"] >= 0.5 else "bad") for x in imgs)
    assert db.one("SELECT ai_label FROM files WHERE kind='waterfall'")["ai_label"] is None, "waterfall ไม่ส่งเข้าโมเดล"
    after = {r["id"]: (r["quality_label"], r["manual_label"]) for r in db.rows("SELECT * FROM files")}
    assert before == after, "AI ต้องไม่เปลี่ยนผลคัดเดิม"
    s = viewer.client.get("/api/ai/status").json()
    assert s["active"] and s["counts"]["pending"] == 0 and s["model"]["info"]["metrics_test"]["roc_auc"] == 0.9942
    pub = viewer.client.get("/api/images", params={"labels": "pass,review,fail"}).json()["images"][0]
    assert pub["ai_label"] in ("good", "bad") and pub["ai_label_th"] in ("ใช้ได้", "ใช้ไม่ได้")


def test_probability_identical_to_predict_code(viewer, station, tmp_path):
    """ผลในโปรแกรมต้องเท่ากับการเรียกโค้ดของ predict.py ตรงๆ (prepare → to_input → model)"""
    add_passes(station)
    sync_all(viewer)
    m = make_model(tmp_path / "m.pt")
    upload(viewer, m)
    run_jobs()
    from app import satq_model
    model, cfg = satq_model.load_model(m)
    row = db.one("SELECT * FROM files WHERE kind='image' ORDER BY id LIMIT 1")
    from PIL import Image
    with Image.open(viewer.paths["library"] / row["local_path"]) as im:
        x = satq_model.to_input(satq_model.prepare(im, cfg["cache_max_side"]), cfg["img_size"])
    with torch.no_grad():
        p = float(model(x.unsqueeze(0))[0])
    assert abs(p - row["ai_p_good"]) < 1e-5
    pred = Path(__file__).resolve().parents[2] / "sqlocal" / "satellite-quality-local" / "predict.py"
    if pred.exists():                                    # เทียบกับไฟล์ predict.py จริง (ถ้ามีข้างๆ)
        spec = importlib.util.spec_from_file_location("realpredict", pred)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        m2, cfg2 = mod.load_model(m)
        with Image.open(viewer.paths["library"] / row["local_path"]) as im:
            x2 = mod.to_input(mod.prepare(im, cfg2["cache_max_side"]), cfg2["img_size"])
        with torch.no_grad():
            assert abs(float(m2(x2.unsqueeze(0))[0]) - row["ai_p_good"]) < 1e-5


def test_threshold_change_relabels_without_rerunning(viewer, station, tmp_path, monkeypatch):
    add_passes(station)
    sync_all(viewer)
    upload(viewer, make_model(tmp_path / "m.pt"))
    run_jobs()
    ps = sorted(r["ai_p_good"] for r in db.rows("SELECT ai_p_good FROM files WHERE kind='image'"))
    monkeypatch.setattr(ai, "classify", lambda *a, **k: pytest.fail("ต้องไม่รันโมเดลใหม่"))
    thr = (ps[0] + ps[-1]) / 2 if ps[0] != ps[-1] else ps[0] + 1e-6
    r = viewer.client.put("/api/settings", json={"ai": {"threshold": thr}})
    assert r.status_code == 200
    for x in db.rows("SELECT ai_p_good, ai_label FROM files WHERE kind='image'"):
        assert x["ai_label"] == ("good" if x["ai_p_good"] >= thr else "bad")
    assert viewer.client.put("/api/settings", json={"ai": {"threshold": 1.5}}).status_code == 400
    viewer.client.put("/api/settings", json={"ai": {"threshold": None}})
    assert ai.threshold(jobs.cfg()) == 0.5                 # กลับไปใช้ค่าจากโมเดล


def test_ai_filter_in_library(viewer, station, tmp_path):
    add_passes(station)
    sync_all(viewer)
    upload(viewer, make_model(tmp_path / "m.pt"))
    run_jobs()
    ps = sorted(r["ai_p_good"] for r in db.rows("SELECT ai_p_good FROM files WHERE kind='image'"))
    viewer.client.put("/api/settings", json={"ai": {"threshold": (ps[0] + ps[1]) / 2}})
    good = viewer.client.get("/api/images", params={"labels": "pass,review,fail", "ai": "good"}).json()["images"]
    bad = viewer.client.get("/api/images", params={"labels": "pass,review,fail", "ai": "bad"}).json()["images"]
    assert len(good) == 2 and len(bad) == 1 and all(i["ai_label"] == "good" for i in good)
    t = viewer.client.get("/api/tree", params={"labels": "pass,review,fail", "ai": "bad"}).json()
    assert t["dates"][0]["passes"][0]["images"] == 1


def test_auto_classify_after_new_sync(viewer, station, tmp_path):
    upload(viewer, make_model(tmp_path / "m.pt"))          # ติดตั้งโมเดลก่อนมีภาพ
    run_jobs()
    add_passes(station)
    sync_all(viewer)                                        # หลังดึงเสร็จ → เข้าคิว AI เอง
    run_jobs()
    assert db.one("SELECT COUNT(*) n FROM files WHERE kind='image' AND ai_label IS NULL")["n"] == 0
    kinds = [j["kind"] for j in db.rows("SELECT kind FROM jobs ORDER BY id")]
    assert kinds.count("ai_classify") >= 1 and kinds.index("sync") < len(kinds) - 1
    viewer.client.put("/api/settings", json={"ai": {"auto_run": False}})
    station.add_pass("2026-12-17_1526_METEOR-M2-4", "2026-12-17T15:26:00+07:00", files={SAT_FILES[0]: png_bytes("good", 7)})
    sync_all(viewer)
    run_jobs()
    assert db.one("SELECT COUNT(*) n FROM files WHERE kind='image' AND ai_label IS NULL")["n"] == 1


def test_new_model_replaces_old_results(viewer, station, tmp_path):
    add_passes(station)
    sync_all(viewer)
    upload(viewer, make_model(tmp_path / "a.pt", seed=0))
    run_jobs()
    first = ai.current()["id"]
    upload(viewer, make_model(tmp_path / "b.pt", seed=1))
    assert ai.current()["id"] != first
    assert db.one("SELECT COUNT(*) n FROM files WHERE ai_label IS NOT NULL")["n"] == 0, "ผลของโมเดลเก่าต้องถูกล้าง"
    run_jobs()
    assert {r["ai_model"] for r in db.rows("SELECT ai_model FROM files WHERE kind='image'")} == {ai.current()["id"]}
    assert viewer.client.delete("/api/ai/model").json()["ok"] and not ai.model_path().exists()
    assert db.one("SELECT COUNT(*) n FROM files WHERE ai_label IS NOT NULL")["n"] == 0


def test_csv_and_agreement(viewer, station, tmp_path):
    add_passes(station)
    sync_all(viewer)
    upload(viewer, make_model(tmp_path / "m.pt"))
    run_jobs()
    row = db.one("SELECT * FROM files WHERE kind='image' ORDER BY id LIMIT 1")
    viewer.client.patch(f"/api/file/{row['id']}", json={"manual_label": "pass" if row["ai_label"] == "good" else "fail"})
    ag = viewer.client.get("/api/ai/status").json()["agreement"]
    assert ag["vs_manual"]["n"] == 1 and ag["vs_manual"]["rate"] == 1.0
    assert sum(sum(v.values()) for v in ag["vs_rule"].values()) == 3
    ids = [r["id"] for r in db.rows("SELECT id FROM files WHERE kind='image'")]
    viewer.client.post("/api/export", json={"file_ids": ids})
    run_jobs()
    name = viewer.client.get("/api/exports").json()["exports"][0]["name"]
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(viewer.client.get(f"/api/exports/{name}").content))
    csv = z.read("รายการไฟล์.csv").decode("utf-8")
    assert "AI P(ใช้ได้)" in csv and "ผล AI" in csv and ("ใช้ได้" in csv or "ใช้ไม่ได้" in csv)


def test_install_job_and_docker_refusal(viewer, monkeypatch):
    from app import api
    calls = []

    class FakeProc:
        stdout = iter(["Collecting torch\n", "Successfully installed torch timm\n"])

        def wait(self):
            return 0

    monkeypatch.setattr(ai.subprocess, "Popen", lambda cmd, **k: calls.append(cmd) or FakeProc())
    real = ai.deps
    state = {"n": 0}

    def fake_deps():
        state["n"] += 1
        return {"installed": state["n"] > 1, "torch": "x", "timm": "y"} if state["n"] > 1 else {"installed": False}

    monkeypatch.setattr(ai, "deps", fake_deps)
    jid = viewer.client.post("/api/ai/install").json()["job_id"]
    run_jobs()
    j = viewer.client.get(f"/api/jobs/{jid}").json()
    assert j["status"] == "done" and "requirements-ai.txt" in calls[0][-1]
    monkeypatch.setattr(ai, "deps", real)
    monkeypatch.setattr(api, "IN_DOCKER", True)
    r = viewer.client.post("/api/ai/install")
    assert r.status_code == 400 and "WITH_AI" in r.json()["detail"]


def test_old_database_gets_ai_columns(tmp_path):
    import sqlite3
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.executescript(db.SCHEMA)
    c.close()
    db.init(p)                                             # รันซ้ำบนฐานข้อมูลเดิมได้ ไม่พัง
    db.init(p)
    cols = {r["name"] for r in db.rows("PRAGMA table_info(files)")}
    assert {"ai_p_good", "ai_label", "ai_model", "ai_at"} <= cols
    assert json.dumps(sorted(cols))


def test_ai_index_and_done_filter(viewer, station, tmp_path):
    """หน้า "ผล AI": สารบัญวัน→รอบ พร้อมจำนวน good/bad และตัวกรอง "คัดเสร็จแล้ว" ดูข้ามวันได้ในคำขอเดียว"""
    from test_viewer import add_three, sync
    add_three(station)
    sync(viewer, mode="all")
    rows = db.rows("SELECT id FROM files WHERE kind='image' ORDER BY id")
    for i, r in enumerate(rows):          # จำลองผล AI: สลับ good/bad และเว้นไว้ 2 ภาพ
        if i < 2:
            continue
        db.run("UPDATE files SET ai_label=?, ai_p_good=? WHERE id=?",
               ("good" if i % 2 else "bad", 0.9 if i % 2 else 0.1, r["id"]))
    ix = viewer.client.get("/api/ai/index").json()
    n = len(rows)
    assert ix["totals"]["none"] == 2 and ix["totals"]["good"] + ix["totals"]["bad"] == n - 2
    assert [d["date"] for d in ix["days"]] == ["2026-12-17", "2026-12-16", "2026-12-15"]
    d = ix["days"][1]
    assert d["passes"][0]["id"] == "2026-12-16_1526_METEOR-M2-4"
    assert d["good"] + d["bad"] + d["none"] == sum(p["good"] + p["bad"] + p["none"] for p in d["passes"])
    assert "MCIR" in ix["types"] and ix["sats"]
    done = viewer.client.get("/api/images?labels=&ai=done&kind=image&limit=5000").json()["images"]
    assert len(done) == n - 2 and len({x["pass_id"] for x in done}) == 3      # ทุกวันในคำขอเดียว
    good = viewer.client.get("/api/images?labels=&ai=good&kind=image&limit=5000").json()["images"]
    assert len(good) == ix["totals"]["good"] and all(x["ai_label"] == "good" for x in good)
    mc = viewer.client.get("/api/ai/index?type_folder=MCIR").json()
    assert sum(mc["totals"].values()) == len([x for x in done if x["type_folder"] == "MCIR"]) + \
        len(db.rows("SELECT id FROM files WHERE kind='image' AND type_folder='MCIR' AND ai_label IS NULL"))
    page1 = viewer.client.get("/api/images?labels=&ai=done&kind=image&limit=5&offset=0").json()["images"]
    page2 = viewer.client.get("/api/images?labels=&ai=done&kind=image&limit=5&offset=5").json()["images"]
    assert not {x["id"] for x in page1} & {x["id"] for x in page2}
