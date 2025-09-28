from __future__ import annotations
from pathlib import Path
from aiogram.types import FSInputFile
from zoneinfo import ZoneInfo
from datetime import datetime

def find_qr_for(recipient: str, qr_dir: str) -> FSInputFile | None:
    p = Path(qr_dir)
    if not p.exists():
        return None
    exts = [".png",".jpg",".jpeg",".webp"]
    for ext in exts:
        f = p / f"{recipient}{ext}"
        if f.exists():
            return FSInputFile(str(f))
    return None

def in_time_windows(dt_check: datetime, requested_at: datetime, msg_time_utc: datetime, tz: str, window_min: int) -> bool:
    z = ZoneInfo(tz)
    req = requested_at if requested_at.tzinfo else requested_at.replace(tzinfo=z)
    msg = msg_time_utc.astimezone(z)
    chk = dt_check if dt_check.tzinfo else dt_check.replace(tzinfo=z)
    req = req.replace(second=0, microsecond=0)
    msg = msg.replace(second=0, microsecond=0)
    chk = chk.replace(second=0, microsecond=0)
    d1 = abs((req - chk).total_seconds())/60
    d2 = abs((msg - chk).total_seconds())/60
    return (d1 <= window_min) or (d2 <= window_min)
