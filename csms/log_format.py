"""csms/log_format.py — 單行 OCPP／GUI 日誌時間戳（與 server、GUI 共用）"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional


def utc_iso_z_millis(dt: Optional[datetime] = None) -> str:
    """UTC ISO8601 毫秒 + Z，單行日誌排序與 GUI 一致。"""
    if dt is None:
        dt = datetime.now(timezone.utc)
    elif dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def format_ocpp_log_line(body: str, dt: Optional[datetime] = None) -> str:
    """單行：「<ISO Z> <body>」，body 內換行壓成空白。"""
    one = " ".join(body.replace("\r", " ").replace("\n", " ").split())
    return f"{utc_iso_z_millis(dt)} {one}"
