# คลังภาพดาวเทียม METEOR — Docker image (รองรับทั้ง amd64 และ arm64 เช่น Mac M1–M4, Raspberry Pi)
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    METEOR_IN_DOCKER=1 \
    METEOR_HOST=0.0.0.0 \
    METEOR_DATA=/host/data \
    METEOR_CONFIG=/host/config.yaml

WORKDIR /app
COPY requirements.txt requirements-ai.txt ./
RUN pip install --disable-pip-version-check -r requirements.txt
# ส่วน AI (PyTorch แบบ CPU + timm) — เปิดด้วย WITH_AI=1 ใน docker-compose.yml
ARG WITH_AI=0
RUN if [ "$WITH_AI" = "1" ]; then \
      pip install --disable-pip-version-check torch --index-url https://download.pytorch.org/whl/cpu && \
      pip install --disable-pip-version-check -r requirements-ai.txt; \
    fi
COPY app ./app
COPY web ./web
COPY config.example.yaml .

EXPOSE 8765 8766
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/status', timeout=4)"
CMD ["python", "-m", "app", "--no-browser"]
