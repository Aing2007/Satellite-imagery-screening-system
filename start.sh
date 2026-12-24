#!/usr/bin/env bash
# Linux / Raspberry Pi: รัน  bash start.sh  (หรือดับเบิลคลิกถ้าตัวจัดการไฟล์รองรับ)
cd "$(dirname "$0")" && exec bash scripts/run.sh "$@"
