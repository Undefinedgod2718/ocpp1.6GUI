"""csms/server.py — OCPP 1.6 WebSocket Server

設計原則：
- 從零實作，不複製 app/ocpp_server.py（避免隱藏相依）
- 所有 OCPP 訊息記錄都寫進 queue.Queue（thread-safe），GUI 輪詢消費
- Phase 1：Authorize 全部回 Accepted，log 清楚標示 [PHASE1_ALWAYS_ACCEPTED]
"""

import asyncio
import logging
import queue
from datetime import datetime, timezone
from typing import Optional

import websockets
from ocpp.routing import on
from ocpp.v16 import ChargePoint as BaseChargePoint, call_result
from ocpp.v16.enums import RegistrationStatus

from .log_format import format_ocpp_log_line
from .registry import ChargePointRegistry

logger = logging.getLogger("csms.server")


def _utc_now() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# MeterValues 解析器
# ---------------------------------------------------------------------------

# 電力單位換算：功率統一為 kW，電量統一為 Wh（以防短測試週期下有精度顯示誤差）
_MEASURAND_MAP = {
    "Voltage":                        "voltage",    # V → V (不換算)
    "Current.Import":                 "current",    # A → A
    "Current.Export":                 "current",
    "Power.Active.Import":            "power_kw",   # W → kW (÷1000)
    "Power.Active.Export":            "power_kw",
    "Energy.Active.Import.Register":  "energy_wh",  # Wh (預設，不換算) 或 kWh (×1000)
    "Energy.Active.Export.Register":  "energy_wh",
    "SoC":                            "soc",        # % → %
}

# 需要除以 1000 轉換為千單位的 measurand（W→kW）
_DIV1000 = {"power_kw"}


def _get_sv_field(sv, field: str):
    """相容 dict 與 dataclass 兩種 sampled_value 格式。"""
    if isinstance(sv, dict):
        return sv.get(field)
    return getattr(sv, field, None)


def _parse_meter_values(meter_value: list) -> dict:
    """從 MeterValues.meterValue 列表解析出數值。

    OCPP 1.6 sampled_value 格式：
      {"value": "230.5", "measurand": "Voltage", "unit": "V", ...}

    回傳 dict，key 為 voltage / current / power_kw / energy_kwh / soc，
    只包含有值的欄位（None 的不回傳）。
    """
    result: dict = {}
    for mv in meter_value:
        sampled = (
            mv.get("sampled_value") or mv.get("sampledValue", [])
            if isinstance(mv, dict)
            else (getattr(mv, "sampled_value", None) or getattr(mv, "sampledValue", []) or [])
        )
        for sv in sampled:
            measurand = _get_sv_field(sv, "measurand") or "Energy.Active.Import.Register"
            raw_value = _get_sv_field(sv, "value")
            unit = (_get_sv_field(sv, "unit") or "").upper()

            field = _MEASURAND_MAP.get(measurand)
            if field is None or raw_value is None:
                continue
            try:
                val = float(raw_value)
            except (ValueError, TypeError):
                continue

            # 單位換算：
            # 若為 kW 欄位，且 unit 不是 kW/kW，則 ÷1000
            if field in _DIV1000 and unit not in ("KW", "KWH", "kW", "kWh"):
                val = val / 1000.0
            # 若為 Wh 欄位，且 unit 是 kW/kWh，則 ×1000
            elif field == "energy_wh" and unit in ("KW", "KWH"):
                val = val * 1000.0

            # 只取每個欄位的第一個有效值
            if field not in result:
                result[field] = val

    return result



class LocalCentralSystem(BaseChargePoint):
    """OCPP 1.6 Central System handler — 輕量本地測試版。"""

    def __init__(self, cp_id: str, websocket, reg: ChargePointRegistry, log_q: queue.Queue):
        super().__init__(cp_id, websocket)
        self._reg = reg
        self._log_q = log_q

    def _log(self, direction: str, action: str, detail: str = "") -> None:
        body = f"{direction} {action}"
        if detail:
            body += f" {detail}"
        self._log_q.put_nowait(format_ocpp_log_line(body))

    # ------------------------------------------------------------------
    # Inbound handlers (CP → CSMS)
    # ------------------------------------------------------------------

    @on("BootNotification")
    async def on_boot_notification(
        self, charge_point_vendor: str, charge_point_model: str, **kwargs
    ):
        self._reg.update_identity(self.id, charge_point_vendor, charge_point_model)
        self._log(
            "←", "BootNotification",
            f"vendor={charge_point_vendor} model={charge_point_model}"
        )
        return call_result.BootNotificationPayload(
            current_time=_utc_now(),
            interval=30,
            status=RegistrationStatus.accepted,
        )

    @on("Heartbeat")
    async def on_heartbeat(self, **kwargs):
        self._reg.heartbeat(self.id)
        self._log("←", "Heartbeat")
        return call_result.HeartbeatPayload(current_time=_utc_now())

    @on("StatusNotification")
    async def on_status_notification(
        self,
        connector_id: int,
        error_code: str,
        status: str,
        timestamp: Optional[str] = None,
        **kwargs,
    ):
        self._reg.update_status(self.id, connector_id, status, error_code, timestamp)
        self._log(
            "←", "StatusNotification",
            f"connector={connector_id} status={status} error={error_code}"
        )
        return call_result.StatusNotificationPayload()

    @on("Authorize")
    async def on_authorize(self, id_tag: str, **kwargs):
        # Phase 1：全部 Accepted，清楚標示不代表真實授權
        self._log("←", "Authorize", f"idTag={id_tag} [PHASE1_ALWAYS_ACCEPTED]")
        return call_result.AuthorizePayload(id_tag_info={"status": "Accepted"})

    @on("StartTransaction")
    async def on_start_transaction(
        self, connector_id: int, id_tag: str, meter_start: int, timestamp: str, **kwargs
    ):
        tx_id = int(datetime.now(timezone.utc).timestamp())
        self._reg.begin_transaction(
            self.id, tx_id, id_tag, meter_start, connector_id=connector_id
        )
        self._log(
            "←", "StartTransaction",
            f"connector={connector_id} idTag={id_tag} meter_start={meter_start} → txId={tx_id}"
        )
        return call_result.StartTransactionPayload(
            transaction_id=tx_id,
            id_tag_info={"status": "Accepted"},
        )

    @on("StopTransaction")
    async def on_stop_transaction(
        self, transaction_id: int, meter_stop: int, timestamp: str, **kwargs
    ):
        # 找出對應 connector
        state = self._reg.get(self.id)
        connector_id = None
        if state:
            for cid, conn in state.connectors.items():
                if conn.transaction and conn.transaction.transaction_id == transaction_id:
                    connector_id = cid
                    break
        self._reg.end_transaction(self.id, connector_id=connector_id)
        self._log(
            "←", "StopTransaction",
            f"txId={transaction_id} meter_stop={meter_stop}"
        )
        return call_result.StopTransactionPayload(id_tag_info={"status": "Accepted"})

    @on("MeterValues")
    async def on_meter_values(self, connector_id: int, meter_value: list, **kwargs):
        parsed = _parse_meter_values(meter_value)
        self._reg.update_meter(self.id, connector_id, **parsed)

        # log 顯示解析後的數值
        parts = []
        if parsed.get("voltage") is not None:
            parts.append(f"V={parsed['voltage']:.1f}V")
        if parsed.get("current") is not None:
            parts.append(f"I={parsed['current']:.1f}A")
        if parsed.get("power_kw") is not None:
            parts.append(f"P={parsed['power_kw']:.2f}kW")
        if parsed.get("energy_wh") is not None:
            parts.append(f"E={parsed['energy_wh']:.1f}Wh")
        if parsed.get("soc") is not None:
            parts.append(f"SOC={parsed['soc']:.0f}%")
        detail = "  ".join(parts) if parts else f"count={len(meter_value)} (no parseable values)"
        self._log("←", "MeterValues", f"connector={connector_id}  {detail}")
        return call_result.MeterValuesPayload()

    @on("DataTransfer")
    async def on_data_transfer(self, vendor_id: str, message_id=None, data=None, **kwargs):
        self._log("←", "DataTransfer", f"vendor={vendor_id}")
        return call_result.DataTransferPayload(status="Accepted")

    @on("DiagnosticsStatusNotification")
    async def on_diagnostics_status(self, status: str, **kwargs):
        self._log("←", "DiagnosticsStatusNotification", f"status={status}")
        return call_result.DiagnosticsStatusNotificationPayload()

    @on("FirmwareStatusNotification")
    async def on_firmware_status(self, status: str, **kwargs):
        self._log("←", "FirmwareStatusNotification", f"status={status}")
        return call_result.FirmwareStatusNotificationPayload()


# ---------------------------------------------------------------------------
# WebSocket server 啟動
# ---------------------------------------------------------------------------

async def _handle_connection(
    websocket, reg: ChargePointRegistry, log_q: queue.Queue
) -> None:
    """接受一條新的 CP WebSocket 連線。"""
    import urllib.parse

    path = websocket.request.path
    norm = urllib.parse.urlparse(path).path.strip("/")
    # 支援 /ocpp/websocket/{cp_id} 或 /{cp_id} 兩種路徑格式
    if "/" in norm:
        cp_id = norm.split("/")[-1] or "unknown"
    else:
        cp_id = norm or "unknown"

    log_q.put_nowait(format_ocpp_log_line(f"[CONNECT] CP connected: {cp_id}"))

    cp = LocalCentralSystem(cp_id, websocket, reg, log_q)
    reg.register(cp_id, cp)
    try:
        await cp.start()
    except Exception as exc:
        log_q.put_nowait(format_ocpp_log_line(f"[WARN] {cp_id}: {exc}"))
    finally:
        reg.disconnect(cp_id, cp)
        log_q.put_nowait(format_ocpp_log_line(f"[DISCONNECT] CP disconnected: {cp_id}"))


async def start_server(
    reg: ChargePointRegistry,
    log_q: queue.Queue,
    host: str = "0.0.0.0",
    port: int = 9002,
):
    """啟動 OCPP WebSocket server，回傳 server 物件供 shutdown 使用。"""

    async def handler(ws):
        await _handle_connection(ws, reg, log_q)

    server = await websockets.serve(
        handler,
        host,
        port,
        subprotocols=["ocpp1.6", "ocpp1.6j"],
    )
    log_q.put_nowait(
        format_ocpp_log_line(f"[OK] OCPP server listening on {host}:{port}")
    )
    logger.info("OCPP server listening on %s:%s", host, port)
    return server
