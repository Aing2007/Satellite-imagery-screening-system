"""เริ่มโปรแกรมคลังภาพ:  python -m app  [--no-browser] [--port 8765] [--host 127.0.0.1]

เปิด server แล้วเปิดเว็บในเบราว์เซอร์ให้อัตโนมัติ ถ้าโปรแกรมเปิดอยู่แล้วจะแค่เปิดเบราว์เซอร์"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import sys
import threading
import time
import urllib.request
import webbrowser

from . import config, db, jobs, library


def setup_logging(log_file) -> None:
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(fmt)
    root.addHandler(h)
    fh = logging.handlers.RotatingFileHandler(log_file, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)


# ไม่ผ่าน proxy ของระบบ (บาง Mac ตั้ง proxy ไว้ ทำให้เรียก 127.0.0.1 ไม่ได้)
_local = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def already_running(url: str) -> bool:
    try:
        with _local.open(url + "api/status", timeout=3) as r:
            return json.loads(r.read()).get("app") == "meteor-viewer"
    except Exception:  # noqa: BLE001
        return False


def open_when_ready(url: str) -> None:
    for _ in range(120):
        if already_running(url):
            break
        time.sleep(0.5)
    else:
        logging.warning("ตรวจไม่ได้ว่า server พร้อมหรือยัง — ลองเปิด %s ในเบราว์เซอร์เอง", url)
    logging.info("✅ พร้อมใช้งาน — ถ้าเบราว์เซอร์ไม่เปิดเอง ให้เปิด %s (อย่าปิดหน้าต่างนี้ระหว่างใช้งาน)", url)
    try:
        if not webbrowser.open(url):
            logging.warning("เปิดเบราว์เซอร์อัตโนมัติไม่ได้ — เปิด %s เอง", url)
    except Exception as e:  # noqa: BLE001
        logging.warning("เปิดเบราว์เซอร์อัตโนมัติไม่ได้ (%s) — เปิด %s เอง", e, url)


def start_push(cfg: dict, app) -> None:
    p = cfg["push"]
    if not p.get("enabled"):
        return
    if len(p.get("token") or "") < 16:
        logging.warning("เปิดรับข้อมูลจาก Pi (push) ไม่ได้: token ต้องยาวอย่างน้อย 16 ตัว — ตั้งในหน้าตั้งค่า")
        return
    from .push_receiver import make_server
    try:
        srv = make_server(p.get("host", "0.0.0.0"), int(p.get("port", 8766)), p["token"],
                          library.paths_cache()["inbox"])
    except OSError as e:
        logging.warning("เปิดพอร์ตรับข้อมูลจาก Pi %s ไม่ได้: %s", p.get("port"), e)
        return
    threading.Thread(target=srv.serve_forever, name="push", daemon=True).start()
    app.state.push_running = True
    logging.info("รอรับข้อมูลจาก Pi ที่พอร์ต %s", p.get("port"))


def main() -> None:
    ap = argparse.ArgumentParser(description="คลังภาพดาวเทียม METEOR")
    ap.add_argument("--no-browser", action="store_true", help="ไม่ต้องเปิดเบราว์เซอร์")
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    a = ap.parse_args()

    cfg = config.load()
    if a.host:
        cfg["server"]["host"] = a.host
    if a.port:
        cfg["server"]["port"] = a.port
    p = config.paths(cfg)
    setup_logging(p["root"] / "viewer.log")
    host, port = cfg["server"]["host"], int(cfg["server"]["port"])
    shown = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{shown}:{port}/"
    want_browser = cfg["server"].get("open_browser", True) and not a.no_browser

    if already_running(url):
        logging.info("โปรแกรมเปิดอยู่แล้ว → เปิดเว็บ %s", url)
        if want_browser:
            webbrowser.open(url)
        return

    db.init(p["db"])
    library.set_paths(p)
    jobs.set_cfg(cfg)

    from .api import app
    start_push(cfg, app)
    jobs.start_worker()

    import uvicorn
    logging.info("คลังภาพดาวเทียม METEOR v%s → %s  (ข้อมูลอยู่ที่ %s)", config.VERSION, url, p["root"])
    logging.info("ปิดโปรแกรม: กด Ctrl+C ในหน้าต่างนี้ หรือปิดหน้าต่างนี้")
    if want_browser:
        threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()
    else:
        logging.info("เปิดเว็บได้ที่ %s", url)
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    except OSError as e:
        logging.error("เปิดพอร์ต %s ไม่ได้ (%s) — มีโปรแกรมอื่นใช้อยู่ ลองเปลี่ยน server.port ใน config.yaml", port, e)
        sys.exit(1)
    finally:
        jobs.stop_worker()


if __name__ == "__main__":
    main()
