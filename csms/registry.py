"""csms/registry.py — 純記憶體 CP 狀態追蹤

設計原則：
- 這是唯一真相。GUI 只讀 snapshot，不持有任何狀態。
- 無 DB、無 Redis、無 asyncio 事件匯流排。
- 執行緒安全：所有寫入都在 asyncio 背景 loop 執行；
  GUI 透過 snapshot() 讀取，讀取時做一次 dict copy 即可。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# 資料結構
# ---------------------------------------------------------------------------

@dataclass
class TransactionState:
    transaction_id: Optional[int] = None
    id_tag: Optional[str] = None
    meter_start: Optional[int] = None
    started_at: Optional[datetime] = None


@dataclass
class MeterSnapshot:
    """最新一筆 MeterValues 的解析結果。"""
    voltage: Optional[float] = None     # V
    current: Optional[float] = None     # A
    power_kw: Optional[float] = None    # kW
    energy_wh: Optional[float] = None   # Wh
    soc: Optional[float] = None         # %
    updated_at: Optional[datetime] = None


@dataclass
class MeterReading:
    """帶時間戳的單筆電表紀錄，用於歷史收集。"""
    timestamp: datetime
    voltage: Optional[float] = None
    current: Optional[float] = None
    power_kw: Optional[float] = None
    energy_wh: Optional[float] = None
    soc: Optional[float] = None

    def to_export_line(self) -> str:
        """單行、可排序 UTC ISO 前綴 + tab 欄位，供匯出與機器解析。"""
        ts = self.timestamp.astimezone(timezone.utc)
        ts_s = ts.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        v = "" if self.voltage is None else f"{self.voltage:.3f}"
        a = "" if self.current is None else f"{self.current:.3f}"
        p = "" if self.power_kw is None else f"{self.power_kw:.4f}"
        e = "" if self.energy_wh is None else f"{self.energy_wh:.1f}"
        s = "" if self.soc is None else f"{self.soc:.1f}"
        return f"{ts_s}\t{v}\t{a}\t{p}\t{e}\t{s}"


@dataclass
class ConnectorState:
    connector_id: int
    status: str = "Unknown"
    error_code: str = "NoError"
    transaction: Optional[TransactionState] = None
    updated_at: datetime = field(default_factory=_utcnow)
    meter: MeterSnapshot = field(default_factory=MeterSnapshot)


@dataclass
class ChargePointState:
    cp_id: str
    vendor: str = "Unknown"
    model: str = "Unknown"
    online: bool = False
    last_seen: datetime = field(default_factory=_utcnow)
    last_heartbeat: Optional[datetime] = None
    connectors: Dict[int, ConnectorState] = field(default_factory=dict)
    # active_transaction 是全域交易（對應 connector 0 或 connector 1）
    active_transaction: Optional[TransactionState] = None
    endpoint: Optional[Any] = None  # CentralSystemChargePoint 實例
    # 全域電表數據（無 connector 分辨時使用）
    meter: MeterSnapshot = field(default_factory=MeterSnapshot)
    # 電表歷史紀錄（最多保留 500 筆）
    meter_history: list = field(default_factory=list)

    def active_transaction_id(self) -> Optional[int]:
        """取得當前活躍的 transaction_id（優先看 connector，再看全域）。"""
        for conn in self.connectors.values():
            if conn.transaction and conn.transaction.transaction_id:
                return conn.transaction.transaction_id
        if self.active_transaction and self.active_transaction.transaction_id:
            return self.active_transaction.transaction_id
        return None


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

class ChargePointRegistry:
    """純記憶體 CP 狀態 Registry。

    執行緒安全策略：
    - _lock 保護 _data dict 的讀寫
    - 所有寫入方法預期在 asyncio 背景 loop 被呼叫
    - GUI 透過 snapshot() 取得一次性 dict copy
    """

    def __init__(self) -> None:
        self._data: Dict[str, ChargePointState] = {}
        self._lock = threading.Lock()
        # GUI 可設定此 callback，Registry 狀態改變時通知 GUI
        self.on_changed: Optional[Callable[[], None]] = None

    def _notify(self) -> None:
        if self.on_changed:
            self.on_changed()

    def register(self, cp_id: str, endpoint: Any) -> ChargePointState:
        with self._lock:
            state = self._data.get(cp_id)
            if state is None:
                state = ChargePointState(cp_id=cp_id)
                self._data[cp_id] = state
            state.endpoint = endpoint
            state.online = True
            state.last_seen = _utcnow()
        self._notify()
        return state

    def update_identity(self, cp_id: str, vendor: str, model: str) -> None:
        with self._lock:
            state = self._data.get(cp_id)
            if state is None:
                return
            state.vendor = vendor
            state.model = model
            state.last_seen = _utcnow()
        self._notify()

    def update_status(
        self,
        cp_id: str,
        connector_id: int,
        status: str,
        error_code: str,
        timestamp: Optional[str] = None,
    ) -> None:
        with self._lock:
            state = self._data.get(cp_id)
            if state is None:
                return
            conn = state.connectors.setdefault(
                connector_id, ConnectorState(connector_id=connector_id)
            )
            conn.status = status
            conn.error_code = error_code
            conn.updated_at = _utcnow()
            state.last_seen = _utcnow()
        self._notify()

    def heartbeat(self, cp_id: str) -> None:
        with self._lock:
            state = self._data.get(cp_id)
            if state is None:
                return
            now = _utcnow()
            state.last_heartbeat = now
            state.last_seen = now
        self._notify()

    def begin_transaction(
        self,
        cp_id: str,
        transaction_id: int,
        id_tag: str,
        meter_start: int,
        connector_id: Optional[int] = None,
    ) -> None:
        with self._lock:
            state = self._data.get(cp_id)
            if state is None:
                return
            tx = TransactionState(
                transaction_id=transaction_id,
                id_tag=id_tag,
                meter_start=meter_start,
                started_at=_utcnow(),
            )
            state.active_transaction = tx
            if connector_id is not None:
                conn = state.connectors.setdefault(
                    connector_id, ConnectorState(connector_id=connector_id)
                )
                conn.transaction = tx
            state.last_seen = _utcnow()
        self._notify()

    def end_transaction(
        self, cp_id: str, connector_id: Optional[int] = None
    ) -> None:
        with self._lock:
            state = self._data.get(cp_id)
            if state is None:
                return
            if connector_id is not None and connector_id in state.connectors:
                state.connectors[connector_id].transaction = None
            state.active_transaction = None
            state.last_seen = _utcnow()
        self._notify()

    def disconnect(self, cp_id: str, endpoint: Any) -> None:
        with self._lock:
            state = self._data.get(cp_id)
            if state is None or state.endpoint is not endpoint:
                return
            state.endpoint = None
            state.online = False
            state.last_seen = _utcnow()
        self._notify()

    def update_meter(
        self,
        cp_id: str,
        connector_id: int,
        voltage: Optional[float] = None,
        current: Optional[float] = None,
        power_kw: Optional[float] = None,
        energy_wh: Optional[float] = None,
        soc: Optional[float] = None,
    ) -> None:
        """更新指定 connector 的電表數據。"""
        with self._lock:
            state = self._data.get(cp_id)
            if state is None:
                return
            conn = state.connectors.setdefault(
                connector_id, ConnectorState(connector_id=connector_id)
            )
            m = conn.meter
            if voltage is not None:
                m.voltage = voltage
            if current is not None:
                m.current = current
            if power_kw is not None:
                m.power_kw = power_kw
            if energy_wh is not None:
                m.energy_wh = energy_wh
            if soc is not None:
                m.soc = soc
            m.updated_at = _utcnow()
            # 同步到全域 meter
            state.meter = m
            # 加入歷史紀錄（最多 500 筆）
            reading = MeterReading(
                timestamp=m.updated_at,
                voltage=m.voltage,
                current=m.current,
                power_kw=m.power_kw,
                energy_wh=m.energy_wh,
                soc=m.soc,
            )
            state.meter_history.append(reading)
            if len(state.meter_history) > 500:
                state.meter_history = state.meter_history[-500:]
            state.last_seen = _utcnow()
        self._notify()

    def get(self, cp_id: str) -> Optional[ChargePointState]:
        with self._lock:
            return self._data.get(cp_id)

    def get_meter_history(
        self,
        cp_id: str,
        t_start: Optional[datetime] = None,
        t_end: Optional[datetime] = None,
    ) -> List[MeterReading]:
        """依時間區間回傳該 CP 的 meter 歷史拷貝（含界線：t_start <= ts <= t_end）。

        None 表示該側不限制。時間戳以 aware datetime 比較；建議傳 UTC。
        """
        with self._lock:
            state = self._data.get(cp_id)
            if state is None:
                return []
            readings = list(state.meter_history)
        out: List[MeterReading] = []
        for r in readings:
            ts = r.timestamp
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            else:
                ts = ts.astimezone(timezone.utc)
            if t_start is not None:
                lo = t_start
                if lo.tzinfo is None:
                    lo = lo.replace(tzinfo=timezone.utc)
                else:
                    lo = lo.astimezone(timezone.utc)
                if ts < lo:
                    continue
            if t_end is not None:
                hi = t_end
                if hi.tzinfo is None:
                    hi = hi.replace(tzinfo=timezone.utc)
                else:
                    hi = hi.astimezone(timezone.utc)
                if ts > hi:
                    continue
            out.append(r)
        return out

    def snapshot(self) -> Dict[str, Dict]:
        """回傳所有 CP 的 dict snapshot（供 GUI 讀取）。"""
        with self._lock:
            result = {}
            for cp_id, state in self._data.items():
                tx_id = state.active_transaction_id()
                # connector 狀態 + 電表
                connectors = {}
                for cid, c in state.connectors.items():
                    connectors[str(cid)] = {
                        "connector_id": cid,
                        "status": c.status,
                        "error_code": c.error_code,
                        "transaction_id": c.transaction.transaction_id if c.transaction else None,
                        "meter": {
                            "voltage": c.meter.voltage,
                            "current": c.meter.current,
                            "power_kw": c.meter.power_kw,
                            "energy_wh": c.meter.energy_wh,
                            "soc": c.meter.soc,
                            "updated_at": c.meter.updated_at.strftime("%H:%M:%S") if c.meter.updated_at else None,
                        },
                    }
                result[cp_id] = {
                    "cp_id": cp_id,
                    "vendor": state.vendor,
                    "model": state.model,
                    "online": state.online,
                    "last_seen": state.last_seen.strftime("%H:%M:%S") if state.last_seen else "-",
                    "last_heartbeat": state.last_heartbeat.strftime("%H:%M:%S") if state.last_heartbeat else "-",
                    "active_transaction_id": tx_id,
                    "connectors": connectors,
                }
            return result


# 全域單例
registry = ChargePointRegistry()
