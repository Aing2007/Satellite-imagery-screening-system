"""โค้ดโหลดและเตรียมภาพสำหรับโมเดลจำแนกภาพ good/bad (.pt จากโน้ตบุ๊ก/สคริปต์เทรน)

คัดลอกมาจาก predict.py ทุกบรรทัด (prepare, to_input, โครงโมเดล, load_model) เพื่อให้ผลตรงกับตอนทดสอบหลังเทรน
นำเข้าไฟล์นี้เฉพาะเมื่อติดตั้ง torch และ timm แล้ว (ดู app/ai.py)
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import timm
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image

Image.MAX_IMAGE_PIXELS = None


def prepare(img: Image.Image, cache_max_side: int) -> np.ndarray:
    """เหมือนในโน้ตบุ๊กทุกประการ"""
    if img.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
        a = np.asarray(img, dtype=np.float32)
        a = (a - a.min()) / (float(a.max() - a.min()) + 1e-9) * 255.0
        img = Image.fromarray(a.astype(np.uint8))
    img = img.convert("RGB")
    img.thumbnail((cache_max_side, cache_max_side), Image.BILINEAR)
    return np.asarray(img, dtype=np.uint8).copy()


def to_input(arr: np.ndarray, size: int) -> torch.Tensor:
    t = torch.from_numpy(np.ascontiguousarray(arr)).permute(2, 0, 1).float().unsqueeze(0) / 255.0
    return F.interpolate(t, size=(size, size), mode="bilinear", antialias=True, align_corners=False).squeeze(0)


# ---- โครงสร้างโมเดล (ต้องเหมือนในโน้ตบุ๊กทุกประการ) ----
class DinoFeatures(nn.Module):
    def __init__(self, vit):
        super().__init__()
        self.vit = vit
        self.npt = int(vit.num_prefix_tokens)

    def forward(self, x):
        t = self.vit.forward_features(x)
        return torch.cat([t[:, 0], t[:, self.npt:].mean(1)], dim=1)


class LinearHead(nn.Module):
    def __init__(self, dim, mu, sd, p=0.2):
        super().__init__()
        self.register_buffer("mu", mu.clone())
        self.register_buffer("sd", sd.clone())
        self.drop = nn.Dropout(p)
        self.fc = nn.Linear(dim, 1)

    def forward(self, f):
        return self.fc(self.drop((f - self.mu) / self.sd)).squeeze(1)


class Core(nn.Module):
    def __init__(self, feats, head):
        super().__init__()
        self.feats, self.head = feats, head

    def forward(self, x):
        return self.head(self.feats(x))


class Deploy(nn.Module):
    """ภาพ float [B,3,S,S] ช่วง 0–1 → ความน่าจะเป็นที่ภาพใช้ได้ (ปรับแล้ว)"""
    def __init__(self, core, mean, std, temperature):
        super().__init__()
        self.core = core
        self.register_buffer("mean", torch.tensor(mean).view(1, 3, 1, 1))
        self.register_buffer("std", torch.tensor(std).view(1, 3, 1, 1))
        self.register_buffer("temperature", torch.tensor(float(temperature)))

    def forward(self, x):
        logit = self.core((x - self.mean) / self.std).reshape(-1)
        return torch.sigmoid(logit / self.temperature)


def build_model(cfg: dict) -> Deploy:
    if cfg["model"] == "dinov2_linear":
        vit = timm.create_model(cfg["architecture"], pretrained=False, num_classes=0, img_size=int(cfg["img_size"]))
        dim = 2 * int(vit.num_features)
        core = Core(DinoFeatures(vit), LinearHead(dim, torch.zeros(dim), torch.ones(dim)))
    else:
        core = timm.create_model(cfg["architecture"], pretrained=False, num_classes=1)
    return Deploy(core, cfg["mean"], cfg["std"], cfg["temperature"])


def load_model(path: Path):
    ckpt = torch.load(str(path), map_location="cpu", weights_only=True)
    if not isinstance(ckpt, dict) or ckpt.get("format") != "satq-1":
        raise ValueError("ไฟล์นี้ไม่ใช่โมเดลจากโน้ตบุ๊กจำแนกภาพดาวเทียม")
    cfg = ckpt["config"]
    model = build_model(cfg)
    model.load_state_dict(ckpt["state_dict"], strict=True)
    model.eval()
    return model, cfg
