"""เส้นทาง HTTP ของโปรแกรมคลังภาพ (หน้าเว็บ + API ภายในเครื่อง)"""
from __future__ import annotations

import ipaddress
import json
import os
import platform
import shutil
import subprocess
import time
from collections import defaultdict
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import ai, classify, config, db, exporter, jobs, library, processors, quality, station, storage

app = FastAPI(title="meteor-viewer", docs_url=None, redoc_url=None, openapi_url=None)
_status_cache: dict = {"t": 0.0, "probe": None}
IN_DOCKER = Path("/.dockerenv").exists() or os.environ.get("METEOR_IN_DOCKER") == "1"


# ---------------------------------------------------------------- ความปลอดภัย
def _loopback(host: str) -> bool:
    h = host.rsplit(":", 1)[0].strip("[]") if host.count(":") <= 1 or host.startswith("[") else host
    if h in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


@app.middleware("http")
async def guard(request: Request, call_next):
    c = jobs.cfg()
    bind = c["server"]["host"] if c else "127.0.0.1"
    exposed = not _loopback(bind) or IN_DOCKER
    # กันเว็บอื่นในเบราว์เซอร์เรียก API ในเครื่อง (DNS rebinding / CSRF)
    if not exposed and not _loopback(request.headers.get("host", "")):
        return JSONResponse({"detail": "host not allowed"}, status_code=403)
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-requested-with") != "meteor-viewer":
        return JSONResponse({"detail": "missing X-Requested-With"}, status_code=403)
    resp = await call_next(request)
    if request.url.path.startswith("/static") or request.url.path == "/":
        resp.headers["Cache-Control"] = "no-cache"
    return resp


app.mount("/static", StaticFiles(directory=config.WEB_DIR), name="static")


@app.get("/")
def index():
    return FileResponse(config.WEB_DIR / "index.html")


# ---------------------------------------------------------------- สถานะ
def _probe(force: bool = False) -> dict:
    if force or time.time() - _status_cache["t"] > 30 or _status_cache["probe"] is None:
        _status_cache["probe"] = station.probe(jobs.cfg(), force=force)
        _status_cache["t"] = time.time()
    return _status_cache["probe"]


def _dir_size(p: Path) -> int:
    total = 0
    for root, _, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def expiring(c: dict) -> list[dict]:
    """รอบบนสถานีที่ยังดึงมาไม่ครบ และใกล้ถูกลบจาก Pi"""
    man = db.get_meta("manifest") or {}
    warn = float(c["sync"].get("expiry_warn_days", 7))
    have = {r["id"]: r for r in db.rows("SELECT id, complete FROM passes")}
    removed = storage.blocked_ids()          # รอบที่คุณลบออกจากเครื่องเอง ไม่ต้องเตือน
    now = time.time()
    out = []
    from datetime import datetime
    for p in man.get("passes", []):
        if not p.get("success") and not c["sync"].get("include_failed_passes"):
            continue
        if have.get(p["id"], {}).get("complete") or p["id"] in removed:
            continue
        if not p.get("expires_at"):
            continue
        left = (datetime.fromisoformat(p["expires_at"]).timestamp() - now) / 86400
        if left <= warn:
            rec = library.pass_record(p, c["display"]["timezone"])
            out.append({"id": p["id"], "date": rec["local_date"], "time": rec["local_time"],
                        "satellite": p.get("satellite"), "days_left": round(left, 4)})
    return sorted(out, key=lambda x: x["days_left"])


@app.get("/api/status")
def status(force: int = 0):
    c = jobs.cfg()
    pc = library.paths_cache()
    du = shutil.disk_usage(pc["root"])
    counts = db.one("""SELECT (SELECT COUNT(*) FROM passes) passes,
                       (SELECT COUNT(*) FROM files WHERE kind='image') images,
                       (SELECT COALESCE(SUM(size),0) FROM files) bytes""")
    labels = defaultdict(int)
    for r in db.rows("SELECT quality_label, manual_label FROM files WHERE kind='image'"):
        labels[library.effective_label(r)] += 1
    pr = _probe(bool(force))
    act = jobs.active_job()
    return {
        "version": config.VERSION, "app": "meteor-viewer", "in_docker": IN_DOCKER,
        "station": pr, "last_sync": db.get_meta("last_sync"), "manifest_at": db.get_meta("manifest_at"),
        "station_url": db.get_meta("station_url"),
        "counts": {**counts, "labels": dict(labels)},
        "disk": {"free": du.free, "total": du.total, "data_path": str(pc["root"])},
        "active_job": _job_public(act) if act else None,
        "expiring": expiring(c),
        "push": {"enabled": bool(c["push"].get("enabled")), "port": c["push"].get("port"),
                 "running": bool(getattr(app.state, "push_running", False))},
        "password_set": bool(c["station"].get("password")),
        "ai": ai.summary(c),
    }


@app.get("/api/disk-usage")
def disk_usage():
    return {"library_bytes": _dir_size(library.paths_cache()["library"])}


# ---------------------------------------------------------------- คลังภาพ
def _filters(labels: str = "", variant: str = "", sat: str = "", min_el: float | None = None,
             q: str = "", type_folder: str = "", ai_label: str = "") -> tuple[str, list]:
    sql, args = "", []
    if ai_label in ("good", "bad", "error"):
        sql += " AND (f.kind != 'image' OR f.ai_label = ?)"
        args.append(ai_label)
    elif ai_label == "done":                 # คัดเสร็จแล้ว (ใช้ได้ + ใช้ไม่ได้)
        sql += " AND (f.kind != 'image' OR f.ai_label IN ('good','bad'))"
    elif ai_label == "none":
        sql += " AND (f.kind != 'image' OR f.ai_label IS NULL)"
    if variant:
        sql += " AND f.variant = ?"
        args.append("" if variant == "original" else variant)
    if sat:
        sql += " AND p.satellite = ?"
        args.append(sat)
    if min_el is not None:
        sql += " AND p.max_el >= ?"
        args.append(min_el)
    if type_folder:
        sql += " AND f.type_folder = ?"
        args.append(type_folder)
    if q:
        sql += " AND (f.tags LIKE ? OR f.note LIKE ? OR p.note LIKE ? OR f.local_path LIKE ?)"
        args += [f"%{q}%"] * 4
    if labels:
        want = [x for x in labels.split(",") if x in ("pass", "review", "fail")]
        if want:
            sql += (f" AND (f.kind != 'image' OR COALESCE(f.manual_label, f.quality_label, 'review') "
                    f"IN ({','.join('?' * len(want))}))")
            args += want
    return sql, args


@app.get("/api/tree")
def tree(labels: str = "pass,review", variant: str = "", sat: str = "", min_el: float | None = None,
         q: str = "", date_from: str = "", date_to: str = "", ai: str = ""):
    fsql, fargs = _filters(labels, variant, sat, min_el, q, ai_label=ai)
    sql = ("SELECT p.id, p.local_date, p.local_time, p.satellite, p.max_el, p.signal_db, p.success, p.complete, "
           "p.folder, p.note, f.type_folder, f.kind, COUNT(f.id) n, MAX(f.quality_score) best "
           "FROM passes p LEFT JOIN files f ON f.pass_id=p.id WHERE 1=1")
    args: list = []
    if date_from:
        sql += " AND p.local_date >= ?"
        args.append(date_from)
    if date_to:
        sql += " AND p.local_date <= ?"
        args.append(date_to)
    rows = db.rows(sql + fsql + " GROUP BY p.id, f.type_folder, f.kind ORDER BY p.aos_utc DESC, f.type_folder",
                   args + fargs)
    dates: dict = {}
    for r in rows:
        d = dates.setdefault(r["local_date"], {"date": r["local_date"], "passes": {}})
        p = d["passes"].setdefault(r["id"], {
            "id": r["id"], "time": r["local_time"], "satellite": r["satellite"], "max_el": r["max_el"],
            "signal_db": r["signal_db"], "success": bool(r["success"]), "complete": bool(r["complete"]),
            "folder": r["folder"], "note": r["note"], "images": 0, "types": [], "best": None})
        if r["kind"] == "image" and r["n"]:
            p["images"] += r["n"]
            p["types"].append({"folder": r["type_folder"], "count": r["n"]})
            if r["best"] is not None:
                p["best"] = max(p["best"] or 0, r["best"])
        elif r["type_folder"] == classify.PASS_DATA and r["n"]:
            if not any(t["folder"] == classify.PASS_DATA for t in p["types"]):
                p["types"].append({"folder": classify.PASS_DATA, "count": 0, "data": True})
            for t in p["types"]:
                if t["folder"] == classify.PASS_DATA:
                    t["count"] += r["n"]
    out = []
    for d in dates.values():
        ps = list(d["passes"].values())
        for p in ps:
            p["types"].sort(key=lambda t: (t.get("data", False), t["folder"]))
        out.append({"date": d["date"], "passes": ps, "images": sum(p["images"] for p in ps)})
    sats = [r["satellite"] for r in db.rows("SELECT DISTINCT satellite FROM passes ORDER BY satellite") if r["satellite"]]
    return {"dates": out, "satellites": sats}


@app.get("/api/images")
def images(pass_id: str = "", type_folder: str = "", labels: str = "pass,review", variant: str = "",
           sat: str = "", min_el: float | None = None, q: str = "", date_from: str = "", date_to: str = "",
           kind: str = "image", order: str = "desc", limit: int = 500, offset: int = 0, ai: str = ""):
    fsql, fargs = _filters(labels, variant, sat, min_el, q, type_folder, ai_label=ai)
    sql = ("SELECT f.*, p.local_date, p.local_time, p.satellite, p.max_el, p.signal_db FROM files f "
           "JOIN passes p ON p.id=f.pass_id WHERE 1=1")
    args: list = []
    if pass_id:
        sql += " AND f.pass_id = ?"
        args.append(pass_id)
    if kind:
        sql += " AND f.kind IN (" + ",".join("?" * len(kind.split(","))) + ")"
        args += kind.split(",")
    if date_from:
        sql += " AND p.local_date >= ?"
        args.append(date_from)
    if date_to:
        sql += " AND p.local_date <= ?"
        args.append(date_to)
    direction = "ASC" if order == "asc" else "DESC"
    sql += fsql + f" ORDER BY p.aos_utc {direction}, f.type_folder, f.variant, f.local_path LIMIT ? OFFSET ?"
    rows = db.rows(sql, args + fargs + [max(1, min(limit, 5000)), max(0, offset)])
    out = []
    for r in rows:
        x = library.to_public(r)
        x.update(date=r["local_date"], time=r["local_time"], satellite=r["satellite"], max_el=r["max_el"],
                 signal_db=r["signal_db"])
        out.append(x)
    return {"images": out}


@app.get("/api/pass/{pass_id}")
def pass_detail(pass_id: str):
    p = db.one("SELECT * FROM passes WHERE id=?", (pass_id,))
    if not p:
        raise HTTPException(404, "ไม่พบรอบนี้")
    files = [library.to_public(r) for r in db.rows(
        "SELECT * FROM files WHERE pass_id=? ORDER BY type_folder, variant, local_path", (pass_id,))]
    diag = next((f for f in files if f["name"] == "diagnosis.txt"), None)
    diag_text = ""
    if diag:
        try:
            diag_text = (library.paths_cache()["library"] / diag["local_path"]).read_text(encoding="utf-8")[:20000]
        except OSError:
            pass
    return {"pass": p, "files": files, "diagnosis": diag_text}


@app.patch("/api/pass/{pass_id}")
def pass_update(pass_id: str, body: dict = Body(...)):
    if "note" in body:
        db.run("UPDATE passes SET note=? WHERE id=?", (str(body["note"])[:5000], pass_id))
    return {"ok": True}


def _file_row(fid: int) -> dict:
    r = db.one("SELECT * FROM files WHERE id=?", (fid,))
    if not r:
        raise HTTPException(404, "ไม่พบไฟล์")
    return r


def _file_path(r: dict) -> Path:
    p = library.paths_cache()["library"] / r["local_path"]
    if not p.exists():
        raise HTTPException(404, "ไฟล์หายจากเครื่อง (ซิงก์ใหม่เพื่อดึงกลับมา)")
    return p


@app.get("/api/file/{fid}")
def file_get(fid: int, download: int = 0):
    r = _file_row(fid)
    p = _file_path(r)
    return FileResponse(p, filename=p.name if download else None,
                        content_disposition_type="attachment" if download else "inline")


@app.get("/api/thumb/{fid}")
def thumb(fid: int):
    r = _file_row(fid)
    dst = library.paths_cache()["cache"] / "thumbs" / f"{fid}.jpg"
    if r["kind"] not in ("image", "waterfall"):
        raise HTTPException(404, "ไม่มีภาพย่อ")
    quality.make_thumb(_file_path(r), dst)
    return FileResponse(dst, headers={"Cache-Control": "max-age=86400"})


@app.get("/api/preview/{fid}")
def preview(fid: int):
    r = _file_row(fid)
    dst = library.paths_cache()["cache"] / "previews" / f"{fid}.jpg"
    quality.make_preview(_file_path(r), dst)
    return FileResponse(dst, headers={"Cache-Control": "max-age=86400"})


@app.get("/api/caption/{fid}")
def caption(fid: int):
    r = _file_row(fid)
    _file_path(r)
    data = exporter.caption_image(jobs.cfg(), fid)
    name = Path(r["local_path"]).stem + "_caption.png"
    return Response(data, media_type="image/png",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{_q(name)}"})


def _q(s: str) -> str:
    import urllib.parse
    return urllib.parse.quote(s)


@app.patch("/api/file/{fid}")
def file_update(fid: int, body: dict = Body(...)):
    _file_row(fid)
    if "note" in body:
        db.run("UPDATE files SET note=? WHERE id=?", (str(body["note"])[:5000], fid))
    if "tags" in body:
        tags = body["tags"] if isinstance(body["tags"], list) else str(body["tags"]).split(",")
        clean = ",".join(sorted({t.strip().replace(",", " ")[:40] for t in tags if t and t.strip()}))
        db.run("UPDATE files SET tags=? WHERE id=?", (clean, fid))
    if "manual_label" in body:
        v = body["manual_label"]
        if v not in (None, "pass", "review", "fail"):
            raise HTTPException(400, "ค่าผลคัดไม่ถูกต้อง")
        db.run("UPDATE files SET manual_label=? WHERE id=?", (v, fid))
    return library.to_public(_file_row(fid))


@app.get("/api/tags")
def tags():
    out = defaultdict(int)
    for r in db.rows("SELECT tags FROM files WHERE tags != ''"):
        for t in r["tags"].split(","):
            out[t] += 1
    return {"tags": sorted(({"tag": k, "count": v} for k, v in out.items()), key=lambda x: -x["count"])}


@app.get("/api/types")
def types():
    rows = db.rows("SELECT type_folder, COUNT(*) n FROM files WHERE kind='image' GROUP BY type_folder ORDER BY type_folder")
    return {"types": rows, "variants": classify.VARIANTS}


# ---------------------------------------------------------------- ปฏิทิน / ดึงภาพ
@app.get("/api/calendar")
def calendar():
    c = jobs.cfg()
    tz = c["display"]["timezone"]
    days: dict = defaultdict(lambda: {"station": 0, "station_ok": 0, "local": 0, "local_complete": 0, "removed": 0})
    man = db.get_meta("manifest") or {}
    for p in man.get("passes", []):
        rec = library.pass_record(p, tz)
        d = days[rec["local_date"]]
        d["station"] += 1
        d["station_ok"] += 1 if p.get("success") else 0
    for r in db.rows("SELECT local_date, complete FROM passes"):
        d = days[r["local_date"]]
        d["local"] += 1
        d["local_complete"] += 1 if r["complete"] else 0
    for r in db.rows("SELECT local_date FROM removed_passes WHERE block=1 AND id NOT IN (SELECT id FROM passes)"):
        days[r["local_date"]]["removed"] += 1
    return {"days": dict(days), "manifest_at": db.get_meta("manifest_at"),
            "keep_days": man.get("keep_passes_days")}


@app.post("/api/station/refresh")
def station_refresh():
    """อ่าน manifest ล่าสุดจากสถานี (ใช้ทำจุดบนปฏิทิน)"""
    try:
        man, url = station.fetch_manifest(jobs.cfg())
    except station.StationError as e:
        raise HTTPException(503, str(e)) from e
    db.set_meta("manifest", man)
    db.set_meta("manifest_at", library.now_utc())
    db.set_meta("station_url", url)
    _status_cache["t"] = 0
    return {"ok": True, "passes": len(man.get("passes", [])), "url": url}


@app.post("/api/plan")
def plan(body: dict = Body(...)):
    c = jobs.cfg()
    try:
        man, url = station.fetch_manifest(c)
    except station.StationError as e:
        raise HTTPException(503, str(e)) from e
    db.set_meta("manifest", man)
    db.set_meta("manifest_at", library.now_utc())
    mode = body.get("mode", "range")
    pl = jobs.plan(c, man, body.get("from") if mode == "range" else None, body.get("to") if mode == "range" else None)
    return jobs.summarize_plan(pl) | {"url": url}


@app.post("/api/sync")
def sync(body: dict = Body(...)):
    mode = body.get("mode", "range")
    if mode == "range" and not (body.get("from") and body.get("to")):
        raise HTTPException(400, "เลือกวันที่เริ่มและวันที่สิ้นสุดก่อน")
    if mode == "range":
        title = f"ดึงภาพ {body['from']} ถึง {body['to']}"
        params = {"mode": "range", "from": body["from"], "to": body["to"]}
    else:
        title, params = "ดึงภาพทั้งหมดที่ยังไม่มีในเครื่อง", {"mode": "all"}
    act = jobs.active_job()
    if act and act["kind"] == "sync":
        raise HTTPException(409, "มีงานดึงภาพทำอยู่แล้ว รอให้เสร็จหรือยกเลิกก่อน")
    return {"job_id": jobs.enqueue("sync", title, params)}


def _job_public(j: dict) -> dict:
    out = dict(j)
    out["params"] = json.loads(j.get("params") or "{}")
    out["errors"] = json.loads(j.get("errors") or "[]")
    return out


@app.get("/api/jobs")
def job_list(limit: int = 30):
    return {"jobs": [_job_public(j) for j in db.rows("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]}


@app.get("/api/jobs/{jid}")
def job_get(jid: int):
    j = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    if not j:
        raise HTTPException(404, "ไม่พบงาน")
    return _job_public(j)


@app.post("/api/jobs/{jid}/cancel")
def job_cancel(jid: int):
    return {"ok": jobs.cancel(jid)}


# ---------------------------------------------------------------- ส่งออก
@app.post("/api/export")
def export(body: dict = Body(...)):
    if not (body.get("file_ids") or body.get("pass_ids") or (body.get("from") and body.get("to"))):
        raise HTTPException(400, "เลือกภาพหรือช่วงวันที่ก่อน")
    n = len(exporter.select_files(body))
    if not n:
        raise HTTPException(400, "ไม่มีไฟล์ตามที่เลือก")
    return {"job_id": jobs.enqueue("export", f"ส่งออก ZIP ({n} ไฟล์)", body), "files": n}


@app.get("/api/exports")
def export_list():
    d = library.paths_cache()["exports"]
    items = [{"name": p.name, "size": p.stat().st_size, "mtime": p.stat().st_mtime}
             for p in d.glob("*.zip")]
    return {"exports": sorted(items, key=lambda x: -x["mtime"])}


def _export_path(name: str) -> Path:
    d = library.paths_cache()["exports"]
    p = (d / name).resolve()
    if p.parent != d.resolve() or not p.name.endswith(".zip") or not p.exists():
        raise HTTPException(404, "ไม่พบไฟล์")
    return p


@app.get("/api/exports/{name}")
def export_get(name: str):
    p = _export_path(name)
    return FileResponse(p, filename=p.name)


@app.delete("/api/exports/{name}")
def export_delete(name: str):
    _export_path(name).unlink()
    return {"ok": True}


@app.get("/api/passes.csv")
def passes_csv():
    return Response(exporter.passes_csv(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=meteor_passes.csv"})


# ---------------------------------------------------------------- ตั้งค่า
@app.get("/api/settings")
def settings_get():
    return config.public_view(jobs.cfg())


@app.put("/api/settings")
def settings_put(body: dict = Body(...)):
    c = jobs.cfg()
    upd: dict = {}
    st = body.get("station") or {}
    if st:
        s = {}
        if "urls" in st:
            urls = [u.strip() for u in (st["urls"] if isinstance(st["urls"], list) else str(st["urls"]).splitlines())]
            bad = [u for u in urls if u and not u.startswith(("http://", "https://"))]
            if bad:
                raise HTTPException(400, f"ที่อยู่ต้องขึ้นต้นด้วย http:// หรือ https:// : {bad[0]}")
            s["urls"] = [u for u in urls if u]
        if "username" in st:
            s["username"] = str(st["username"])
        if st.get("password"):                       # ช่องว่าง = ไม่เปลี่ยนรหัสเดิม
            s["password"] = str(st["password"])
        if st.get("clear_password"):
            s["password"] = ""
        if "timeout_s" in st:
            s["timeout_s"] = max(5, int(st["timeout_s"]))
        upd["station"] = s
    if "sync" in body:
        sy = body["sync"]
        upd["sync"] = {k: sy[k] for k in ("include_cadu", "include_failed_passes", "auto_sync_minutes",
                                          "expiry_warn_days", "retries") if k in sy}
    if "quality" in body:
        upd["quality"] = {k: float(v) for k, v in body["quality"].items()
                          if k in ("pass_score", "review_score", "black_level", "min_lines")}
    if "push" in body:
        pu = body["push"]
        p = {k: pu[k] for k in ("enabled", "port") if k in pu}
        if pu.get("token"):
            if len(pu["token"]) < 16:
                raise HTTPException(400, "token ต้องยาวอย่างน้อย 16 ตัวอักษร")
            p["token"] = pu["token"]
        upd["push"] = p
    if "display" in body and body["display"].get("timezone"):
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(body["display"]["timezone"])
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, "เขตเวลาไม่ถูกต้อง") from e
        upd["display"] = {"timezone": body["display"]["timezone"]}
    if "ai" in body:
        a = body["ai"]
        u = {}
        for k in ("enabled", "auto_run"):
            if k in a:
                u[k] = bool(a[k])
        if "threshold" in a:
            t = a["threshold"]
            if t in (None, "", "model"):
                u["threshold"] = None
            else:
                t = float(t)
                if not 0.0 < t < 1.0:
                    raise HTTPException(400, "threshold ของ AI ต้องอยู่ระหว่าง 0 ถึง 1")
                u["threshold"] = t
        if "device" in a:
            if a["device"] not in ("auto", "cpu", "mps", "cuda"):
                raise HTTPException(400, "อุปกรณ์ต้องเป็น auto, cpu, mps หรือ cuda")
            u["device"] = a["device"]
        if "batch" in a:
            u["batch"] = max(1, min(64, int(a["batch"])))
        upd["ai"] = u
    config.save(upd)
    new = config.load()
    jobs.set_cfg(new)
    _status_cache["t"] = 0
    restart = bool(upd.get("push")) and (new["push"] != c["push"])
    if "ai" in upd and ai.threshold(new) != ai.threshold(c):
        ai.relabel(new)                       # ใช้ความน่าจะเป็นเดิม ไม่ต้องรันโมเดลใหม่
    if "quality" in upd and new["quality"] != c["quality"]:
        jobs.enqueue("rescore", "คำนวณคะแนนคุณภาพใหม่ตามเกณฑ์ใหม่", {})
    return {"ok": True, "restart_needed": restart, "settings": config.public_view(new)}


@app.post("/api/settings/test")
def settings_test():
    pr = station.probe(jobs.cfg(), force=True)
    _status_cache.update(t=time.time(), probe=pr)
    if pr["online"]:
        try:
            man, url = station.fetch_manifest(jobs.cfg())
            db.set_meta("manifest", man)
            db.set_meta("manifest_at", library.now_utc())
            return {"ok": True, "url": url, "passes": len(man.get("passes", [])), "errors": pr["errors"]}
        except station.StationError as e:
            return {"ok": False, "url": pr["url"], "errors": [*pr["errors"], {"url": pr["url"], "error": str(e)}]}
    return {"ok": False, "errors": pr["errors"]}


@app.post("/api/rescore")
def rescore():
    return {"job_id": jobs.enqueue("rescore", "คำนวณคะแนนคุณภาพใหม่", {})}


@app.get("/api/processors")
def processor_list():
    return {"processors": processors.describe()}


@app.post("/api/open-folder")
def open_folder(body: dict = Body(default={})):
    """เปิดโฟลเดอร์ในโปรแกรมจัดการไฟล์ของเครื่อง (ใช้ไม่ได้ใน Docker)"""
    lib = library.paths_cache()["library"]
    target = lib
    if body.get("pass_id"):
        p = db.one("SELECT folder FROM passes WHERE id=?", (body["pass_id"],))
        if p:
            target = lib / p["folder"]
            if body.get("type_folder"):
                target = target / classify.safe_folder(body["type_folder"])
    if not target.resolve().is_relative_to(lib.resolve()) or not target.exists():
        raise HTTPException(404, "ไม่พบโฟลเดอร์")
    if IN_DOCKER:
        return {"ok": False, "path": str(target), "message": "รันใน Docker เปิดโฟลเดอร์ให้ไม่ได้ — ดูที่โฟลเดอร์ data/ บนเครื่อง"}
    sysname = platform.system()
    cmd = ["open", str(target)] if sysname == "Darwin" else ["explorer", str(target)] if sysname == "Windows" \
        else ["xdg-open", str(target)]
    try:
        subprocess.Popen(cmd)  # noqa: S603
        return {"ok": True, "path": str(target)}
    except OSError as e:
        return {"ok": False, "path": str(target), "message": f"เปิดไม่ได้: {e}"}


# ---------------------------------------------------------------- พื้นที่เก็บ: ลบภาพในเครื่อง / ดึงกลับ / ล้างภาพย่อ
@app.get("/api/storage")
def storage_overview():
    return storage.overview(jobs.cfg())


def _ids(body: dict) -> list[str]:
    try:
        return storage.clean_ids(body.get("pass_ids"))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/purge/plan")
def purge_plan(body: dict = Body(...)):
    return storage.purge_plan(_ids(body))


@app.post("/api/purge")
def purge(body: dict = Body(...)):
    pl = storage.purge_plan(_ids(body))
    if not pl["passes"]:
        raise HTTPException(404, "ไม่พบรอบที่เลือกในเครื่อง (อาจถูกลบไปแล้ว)")
    if pl["not_on_station"] and not body.get("confirm_permanent"):
        why = "ไม่มีบนสถานีแล้ว" if pl["station_known"] else "ยังไม่รู้ว่าสถานียังเก็บไว้ไหม (ยังไม่เคยอ่านข้อมูลสถานี)"
        raise HTTPException(409, f"มี {len(pl['not_on_station'])} รอบที่{why} ลบแล้วอาจดึงกลับไม่ได้ "
                                 "— ต้องยืนยันการลบถาวรก่อน")
    block = bool(body.get("block", True))
    title = f"ลบ {pl['passes']} รอบออกจากเครื่อง"
    return {"job_id": jobs.enqueue("purge", title, {"ids": pl["ids"], "block": block}), "plan": pl}


@app.post("/api/restore")
def restore(body: dict = Body(...)):
    ids = storage.unblock(_ids(body))
    if not ids:
        raise HTTPException(404, "ไม่พบรอบนี้ในรายการที่ลบแล้ว")
    st, at = storage.station_info()
    if at is not None and not any(i in st for i in ids):
        raise HTTPException(409, "รอบที่เลือกไม่มีบนสถานีแล้ว ดึงกลับไม่ได้")
    title = f"ดึงกลับ {len(ids)} รอบที่เคยลบ"
    return {"job_id": jobs.enqueue("sync", title, {"mode": "passes", "ids": ids})}


@app.post("/api/removed/forget")
def removed_forget(body: dict = Body(...)):
    return {"forgotten": storage.forget(_ids(body))}


@app.post("/api/cache/clear")
def cache_clear(body: dict = Body(...)):
    try:
        r = storage.clear_cache(str(body.get("what", "")), jobs.active_job() is not None)
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return r


# ---------------------------------------------------------------- AI จำแนกภาพ (แสดงคู่กับผลคัดเดิม)
@app.get("/api/ai/index")
def ai_index(variant: str = "", sat: str = "", type_folder: str = ""):
    """สารบัญหน้า "ผล AI": วัน → รอบ พร้อมจำนวนภาพที่ AI ว่าใช้ได้/ใช้ไม่ได้ (ตามตัวกรองรูปแบบ/ดาวเทียม/ประเภท)"""
    c = jobs.cfg()
    fsql, fargs = _filters("", variant, sat, None, "", type_folder)
    rows = db.rows("SELECT p.id, p.local_date, p.local_time, p.satellite, p.max_el, p.aos_utc, f.ai_label, COUNT(*) n "
                   "FROM files f JOIN passes p ON p.id=f.pass_id WHERE f.kind='image'" + fsql +
                   " GROUP BY p.id, f.ai_label ORDER BY p.aos_utc DESC, p.id DESC", fargs)
    key = {"good": "good", "bad": "bad", "error": "error", None: "none"}
    days: dict[str, dict] = {}
    passes: dict[str, dict] = {}
    total = {"good": 0, "bad": 0, "none": 0, "error": 0}
    for r in rows:
        k = key.get(r["ai_label"], "none")
        d = days.setdefault(r["local_date"], {"date": r["local_date"], "good": 0, "bad": 0, "none": 0, "error": 0,
                                              "passes": []})
        p = passes.get(r["id"])
        if p is None:
            p = passes[r["id"]] = {"id": r["id"], "time": r["local_time"], "satellite": r["satellite"],
                                   "max_el": r["max_el"], "good": 0, "bad": 0, "none": 0, "error": 0}
            d["passes"].append(p)
        p[k] += r["n"]
        d[k] += r["n"]
        total[k] += r["n"]
    types = [r["type_folder"] for r in db.rows(
        "SELECT DISTINCT type_folder FROM files WHERE kind='image' ORDER BY type_folder")]
    return {"active": ai.active(c), "threshold": ai.threshold(c), "custom_threshold": c["ai"].get("threshold") is not None,
            "totals": total, "days": list(days.values()), "types": types,
            "sats": [r["satellite"] for r in db.rows("SELECT DISTINCT satellite FROM passes ORDER BY satellite")]}


@app.get("/api/ai/status")
def ai_status():
    c = jobs.cfg()
    m = ai.current()
    info = (m or {}).get("info") or {}
    keep = ("model", "architecture", "trained_at", "trained_on", "threshold", "temperature", "img_size",
            "n_images", "metrics_test", "torch_version", "timm_version", "error")
    return {"deps": ai.deps(), "in_docker": IN_DOCKER, "settings": c.get("ai") or {},
            "model": ({"id": m["id"], "size": m["size"], "installed_at": m["installed_at"],
                       "info": {k: info[k] for k in keep if k in info}} if m else None),
            **ai.summary(c), "agreement": ai.agreement(),
            "job": _job_public(j) if (j := db.one(
                "SELECT * FROM jobs WHERE kind IN ('ai_classify','ai_install') ORDER BY id DESC LIMIT 1")) else None}


@app.post("/api/ai/install")
def ai_install():
    if IN_DOCKER:
        raise HTTPException(400, "รันใน Docker: ให้สร้าง image ใหม่โดยตั้ง WITH_AI=1 (ดูคู่มือ) แทนการติดตั้งจากหน้าเว็บ")
    if ai.deps()["installed"]:
        return {"job_id": None, "message": "ติดตั้งไว้แล้ว"}
    if db.one("SELECT id FROM jobs WHERE kind='ai_install' AND status IN ('queued','running')"):
        raise HTTPException(409, "กำลังติดตั้งอยู่แล้ว")
    return {"job_id": jobs.enqueue("ai_install", "ติดตั้งส่วน AI (PyTorch + timm)", {})}


@app.put("/api/ai/model")
async def ai_model_upload(request: Request):
    """รับไฟล์ .pt แบบส่งเนื้อไฟล์ตรงๆ (ไม่ต้องใช้ไลบรารี multipart)"""
    tmp = ai.model_dir() / ".upload.pt.part"
    size = 0
    with open(tmp, "wb") as f:
        async for chunk in request.stream():
            size += len(chunk)
            if size > ai.MAX_UPLOAD:
                f.close()
                tmp.unlink(missing_ok=True)
                raise HTTPException(413, "ไฟล์ใหญ่เกิน 2 GB")
            f.write(chunk)
    if size == 0:
        tmp.unlink(missing_ok=True)
        raise HTTPException(400, "ไม่ได้รับไฟล์")
    try:
        res = await run_in_threadpool(ai.install_model, jobs.cfg(), tmp)
    except (RuntimeError, ValueError) as e:
        raise HTTPException(400, str(e)) from e
    jid = ai.maybe_auto(jobs.cfg())
    return {"ok": True, "model": {"id": res.get("id"), "info": res.get("info")}, "job_id": jid}


@app.delete("/api/ai/model")
def ai_model_delete():
    ai.remove_model()
    return {"ok": True}


@app.post("/api/ai/run")
def ai_run(body: dict = Body(default={})):
    c = jobs.cfg()
    if not ai.active(c):
        raise HTTPException(400, "AI ยังไม่พร้อม: ต้องติดตั้งส่วน AI, ใส่ไฟล์โมเดล และเปิดใช้งาน")
    if db.one("SELECT id FROM jobs WHERE kind='ai_classify' AND status IN ('queued','running')"):
        raise HTTPException(409, "AI กำลังจำแนกภาพอยู่แล้ว")
    scope = "all" if body.get("scope") == "all" else "missing"
    params = {"scope": scope}
    if body.get("file_ids"):
        params["file_ids"] = [int(i) for i in body["file_ids"]][:50000]
    title = "AI จำแนกภาพทั้งหมดใหม่" if scope == "all" and not body.get("file_ids") else "AI จำแนกภาพที่ยังไม่ได้จำแนก"
    return {"job_id": jobs.enqueue("ai_classify", title, params)}
