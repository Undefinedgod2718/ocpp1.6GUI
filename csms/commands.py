"""csms/commands.py — OCPP 指令發送（Phase 1 MVP）

設計原則：
- endpoint 從 registry 取，GUI 不持有 endpoint（資料所有權清晰）
- 所有函式都是 async，呼叫方用 run_coroutine_threadsafe 橋接
- 回傳 str（格式化結果），GUI 直接 append 到 log
"""

from __future__ import annotations

import logging
from typing import Optional

from ocpp.v16 import call as ocpp_call
from ocpp.v16.enums import ResetType

from .registry import ChargePointRegistry

logger = logging.getLogger("csms.commands")

# GUI 用此常數切分 Set 結果與 GetCompositeSchedule 序列化內容
SMART_CHARGE_COMPOSITE_SEPARATOR = "\n--- composite ---\n"
_DEFAULT_COMPOSITE_DURATION_SEC = 86400


class CommandError(Exception):
    """指令無法執行時拋出。"""


def _require_endpoint(reg: ChargePointRegistry, cp_id: str):
    """從 registry 取得在線 CP 的 endpoint，否則拋出 CommandError。"""
    state = reg.get(cp_id)
    if state is None:
        raise CommandError(f"CP '{cp_id}' not found in registry")
    if not state.online or state.endpoint is None:
        raise CommandError(f"CP '{cp_id}' is offline")
    return state.endpoint


def _serialize(response) -> str:
    """將 OCPP response 物件轉為可讀字串。"""
    if response is None:
        return "(no response)"
    if hasattr(response, "__dict__"):
        return str({k: v for k, v in response.__dict__.items() if not k.startswith("_")})
    return str(response)


# ---------------------------------------------------------------------------
# 指令實作
# ---------------------------------------------------------------------------

async def remote_start(
    reg: ChargePointRegistry,
    cp_id: str,
    id_tag: str,
    connector_id: Optional[int] = None,
) -> str:
    """發送 RemoteStartTransaction。回傳格式化結果字串。"""
    endpoint = _require_endpoint(reg, cp_id)
    payload = ocpp_call.RemoteStartTransactionPayload(
        id_tag=id_tag,
        connector_id=connector_id,
    )
    logger.info("RemoteStart → %s idTag=%s connector=%s", cp_id, id_tag, connector_id)
    response = await endpoint.call(payload)
    result = _serialize(response)
    logger.info("RemoteStart ← %s: %s", cp_id, result)
    return f"RemoteStart → {result}"


async def remote_stop(
    reg: ChargePointRegistry,
    cp_id: str,
    transaction_id: int,
) -> str:
    """發送 RemoteStopTransaction。回傳格式化結果字串。"""
    endpoint = _require_endpoint(reg, cp_id)
    payload = ocpp_call.RemoteStopTransactionPayload(transaction_id=transaction_id)
    logger.info("RemoteStop → %s txId=%s", cp_id, transaction_id)
    response = await endpoint.call(payload)
    result = _serialize(response)
    logger.info("RemoteStop ← %s: %s", cp_id, result)
    return f"RemoteStop (txId={transaction_id}) → {result}"


async def reset(
    reg: ChargePointRegistry,
    cp_id: str,
    reset_type: str = "Soft",
) -> str:
    """發送 Reset。reset_type 為 'Soft' 或 'Hard'。"""
    endpoint = _require_endpoint(reg, cp_id)
    try:
        rt = ResetType(reset_type)
    except ValueError:
        raise CommandError(f"Invalid reset type: {reset_type!r}. Use 'Soft' or 'Hard'.")
    payload = ocpp_call.ResetPayload(type=rt)
    logger.info("Reset(%s) → %s", reset_type, cp_id)
    response = await endpoint.call(payload)
    result = _serialize(response)
    logger.info("Reset ← %s: %s", cp_id, result)
    return f"Reset({reset_type}) → {result}"


async def change_availability(
    reg: ChargePointRegistry,
    cp_id: str,
    connector_id: int,
    availability_type: str,
) -> str:
    """發送 ChangeAvailability。availability_type 為 'Operative' 或 'Inoperative'。"""
    from ocpp.v16.enums import AvailabilityType
    endpoint = _require_endpoint(reg, cp_id)
    try:
        at = AvailabilityType(availability_type)
    except ValueError:
        raise CommandError(f"Invalid availability type: {availability_type!r}")
    payload = ocpp_call.ChangeAvailabilityPayload(connector_id=connector_id, type=at)
    response = await endpoint.call(payload)
    result = _serialize(response)
    return f"ChangeAvailability(connector={connector_id}, {availability_type}) → {result}"


async def clear_cache(reg: ChargePointRegistry, cp_id: str) -> str:
    """發送 ClearCache。"""
    endpoint = _require_endpoint(reg, cp_id)
    payload = ocpp_call.ClearCachePayload()
    response = await endpoint.call(payload)
    return f"ClearCache → {_serialize(response)}"


async def get_configuration(
    reg: ChargePointRegistry,
    cp_id: str,
    keys: Optional[list] = None,
) -> str:
    """發送 GetConfiguration。"""
    endpoint = _require_endpoint(reg, cp_id)
    payload = ocpp_call.GetConfigurationPayload(key=keys)
    response = await endpoint.call(payload)
    return f"GetConfiguration → {_serialize(response)}"


async def change_configuration(
    reg: ChargePointRegistry,
    cp_id: str,
    key: str,
    value: str,
) -> str:
    """發送 ChangeConfiguration。"""
    endpoint = _require_endpoint(reg, cp_id)
    payload = ocpp_call.ChangeConfigurationPayload(key=key, value=value)
    response = await endpoint.call(payload)
    return f"ChangeConfiguration({key}={value}) → {_serialize(response)}"


async def unlock_connector(
    reg: ChargePointRegistry,
    cp_id: str,
    connector_id: int,
) -> str:
    """發送 UnlockConnector。"""
    endpoint = _require_endpoint(reg, cp_id)
    payload = ocpp_call.UnlockConnectorPayload(connector_id=connector_id)
    response = await endpoint.call(payload)
    return f"UnlockConnector(connector={connector_id}) → {_serialize(response)}"


def _tx_default_relative_profile(
    *,
    charging_profile_id: int,
    rate_unit,
    limit: float,
):
    """TxDefaultProfile + Relative + 單一 period（測試用限流／限功率）。"""
    from ocpp.v16 import datatypes
    from ocpp.v16.enums import ChargingProfileKindType, ChargingProfilePurposeType

    return datatypes.ChargingProfile(
        charging_profile_id=charging_profile_id,
        stack_level=0,
        charging_profile_purpose=ChargingProfilePurposeType.tx_default_profile,
        charging_profile_kind=ChargingProfileKindType.relative,
        charging_schedule=datatypes.ChargingSchedule(
            charging_rate_unit=rate_unit,
            charging_schedule_period=[
                datatypes.ChargingSchedulePeriod(start_period=0, limit=float(limit))
            ],
        ),
    )


async def set_smart_charging_max_amps(
    reg: ChargePointRegistry,
    cp_id: str,
    connector_id: int,
    max_amps: float,
    *,
    charging_profile_id: int = 1,
    duration_sec: int = _DEFAULT_COMPOSITE_DURATION_SEC,
) -> str:
    """SetChargingProfile（A）；若 Accepted 再 GetCompositeSchedule 並附在回傳字串內。"""
    from ocpp.v16.enums import ChargingProfileStatus, ChargingRateUnitType, GetCompositeScheduleStatus

    endpoint = _require_endpoint(reg, cp_id)
    profile = _tx_default_relative_profile(
        charging_profile_id=charging_profile_id,
        rate_unit=ChargingRateUnitType.amps,
        limit=max_amps,
    )
    payload = ocpp_call.SetChargingProfilePayload(
        connector_id=connector_id,
        cs_charging_profiles=profile,
    )
    logger.info(
        "SetChargingProfile(A) → %s connector=%s limit=%sA",
        cp_id,
        connector_id,
        max_amps,
    )
    set_resp = await endpoint.call(payload)
    set_s = _serialize(set_resp)
    head = f"SetChargingProfile(max {max_amps} A, connector={connector_id}) → {set_s}"
    if set_resp.status != ChargingProfileStatus.accepted:
        return head

    comp = await endpoint.call(
        ocpp_call.GetCompositeSchedulePayload(
            connector_id=connector_id,
            duration=duration_sec,
            charging_rate_unit=ChargingRateUnitType.amps,
        )
    )
    comp_s = _serialize(comp)
    if comp.status != GetCompositeScheduleStatus.accepted:
        return f"{head}{SMART_CHARGE_COMPOSITE_SEPARATOR}GetCompositeSchedule → {comp_s}"
    return f"{head}{SMART_CHARGE_COMPOSITE_SEPARATOR}{comp_s}"


async def set_smart_charging_max_kw(
    reg: ChargePointRegistry,
    cp_id: str,
    connector_id: int,
    max_kw: float,
    *,
    charging_profile_id: int = 1,
    duration_sec: int = _DEFAULT_COMPOSITE_DURATION_SEC,
) -> str:
    """SetChargingProfile（W，limit = max_kw×1000）；若 Accepted 再 GetCompositeSchedule。"""
    from ocpp.v16.enums import ChargingProfileStatus, ChargingRateUnitType, GetCompositeScheduleStatus

    max_watts = float(max_kw) * 1000.0
    endpoint = _require_endpoint(reg, cp_id)
    profile = _tx_default_relative_profile(
        charging_profile_id=charging_profile_id,
        rate_unit=ChargingRateUnitType.watts,
        limit=max_watts,
    )
    payload = ocpp_call.SetChargingProfilePayload(
        connector_id=connector_id,
        cs_charging_profiles=profile,
    )
    logger.info(
        "SetChargingProfile(W) → %s connector=%s limit=%skW (%s W)",
        cp_id,
        connector_id,
        max_kw,
        max_watts,
    )
    set_resp = await endpoint.call(payload)
    set_s = _serialize(set_resp)
    head = f"SetChargingProfile(max {max_kw} kW, connector={connector_id}) → {set_s}"
    if set_resp.status != ChargingProfileStatus.accepted:
        return head

    comp = await endpoint.call(
        ocpp_call.GetCompositeSchedulePayload(
            connector_id=connector_id,
            duration=duration_sec,
            charging_rate_unit=ChargingRateUnitType.watts,
        )
    )
    comp_s = _serialize(comp)
    if comp.status != GetCompositeScheduleStatus.accepted:
        return f"{head}{SMART_CHARGE_COMPOSITE_SEPARATOR}GetCompositeSchedule → {comp_s}"
    return f"{head}{SMART_CHARGE_COMPOSITE_SEPARATOR}{comp_s}"
