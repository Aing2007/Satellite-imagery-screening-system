#!/usr/bin/env python3
"""สถานีจำลองสำหรับลองใช้โปรแกรมโดยไม่ต้องมี Pi (ภาพสังเคราะห์ ไม่ใช่ภาพจริง)

  python tools/demo_station.py            # เปิดที่ http://127.0.0.1:8090  ผู้ใช้ demo / รหัส demo-password
แล้วในหน้าตั้งค่าของโปรแกรม ใส่ที่อยู่ http://127.0.0.1:8090 ชื่อผู้ใช้ demo รหัสผ่าน demo-password
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_station as c  # noqa: E402

NAMES = ["msu_mr_rgb_MCIR", "msu_mr_rgb_AVHRR_221_False_Color", "msu_mr_rgb_MSU-MR_124_False_Color", "msu_mr_rgb_MSA",
         "msu_mr_3.9_um_Shortwave_IR_(Uncalibrated)", "MSU-MR-1", "MSU-MR-2", "MSU-MR-4"]


def clouds(seed: int, w: int, h: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = np.zeros((h, w))
    for octave, amp in ((8, 1.0), (24, 0.5), (64, 0.25)):
        small = rng.random((max(2, h * octave // w), octave))
        out += amp * np.asarray(Image.fromarray((small * 255).astype(np.uint8)).resize((w, h), Image.BICUBIC)) / 255
    return (out - out.min()) / (np.ptp(out) + 1e-9)


def image(name: str, seed: int, w=800, h=1600, missing=False) -> bytes:
    cl = clouds(seed, w, h)
    land = clouds(seed + 1000, w, h) > 0.55
    cloud = np.clip((cl - 0.45) * 2.2, 0, 1)[..., None]
    if name.startswith("MSU-MR") or "3.9" in name:
        g = (0.25 + 0.75 * cl) * 255
        if "4" in name[-1] or "3.9" in name:
            g = 255 - g
        rgb = np.repeat(g[..., None], 3, axis=2)
    else:
        sea = np.array([20, 52, 110]) if "MCIR" in name else np.array([15, 30, 45])
        ground = np.array([60, 110, 50]) if "MCIR" in name else np.array([150, 120, 70]) if "124" in name else np.array([90, 140, 60])
        base = np.where(land[..., None], ground, sea)
        rgb = base * (1 - cloud) + 245 * cloud
    rgb = np.clip(rgb, 0, 255).astype(np.uint8)
    if missing:
        rgb[h // 3: h // 3 + h // 5] = 0
    buf = io.BytesIO()
    Image.fromarray(rgb).save(buf, "PNG")
    return buf.getvalue()


def build(st: c.FakeStation, days: int = 6) -> None:
    now = datetime.now(timezone(timedelta(hours=7))).replace(second=0, microsecond=0)
    k = 0
    for d in range(days, -1, -1):
        for hh, mm, sat, el in ((9, 5, "METEOR-M2 3", 42.0 + d * 5), (15, 26, "METEOR-M2 4", 68.5 - d * 4)):
            t = (now - timedelta(days=d)).replace(hour=hh, minute=mm)
            if t > now:
                continue
            pid = f"{t:%Y-%m-%d_%H%M}_{sat.replace(' ', '-')}"
            files = {}
            for n in NAMES:
                for var in ("", "_corrected"):
                    files[f"decoded_meteor_m2-x_lrpt/MSU-MR/{n}{var}.png"] = image(n, k, missing=(k % 5 == 3))
            files["decoded_meteor_m2-x_lrpt/meteor_m2-x_lrpt.cadu"] = b"\x1a\xcf\xfc\x1d" * 2000
            files["waterfall.png"] = image("MSU-MR-1", k + 500, 300, 200)
            files["summary.json"] = json.dumps({"satellite": sat, "success": True}).encode()
            st.add_pass(pid, t.isoformat(), sat=sat, el=round(el + 0.1234, 4), files=files,
                        expires_in_days=30 - d * 4.5)
            k += 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--days", type=int, default=6)
    a = ap.parse_args()
    print("กำลังสร้างภาพสังเคราะห์…", flush=True)
    st = c.FakeStation(Path("."), port=a.port, user="demo", password="demo-password")
    build(st, a.days)
    print(f"สถานีจำลองพร้อมที่ http://127.0.0.1:{a.port}  (ผู้ใช้ demo / รหัส demo-password) — {len(st.passes)} รอบ"
          "\nกด Ctrl+C เพื่อปิด", flush=True)
    try:
        import time
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        st.close()
