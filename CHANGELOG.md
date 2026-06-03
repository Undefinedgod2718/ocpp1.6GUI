# CHANGELOG

版本格式：`MAJOR.MINOR.PATCH (年.月)`
- **MAJOR**：不相容的重大變更
- **MINOR**：向下相容的新功能
- **PATCH**：向下相容的 Bug Fix

---

## v1.0.2 (2026.06)

**PATCH** — 修正 Smart Charging 載荷名稱、電能單位顯示誤差與匯出時區 Bug

### 修正

- **Smart Charging**：修正 `SetChargingProfile` 與 `GetCompositeSchedule` 的底層 `ocpp` 庫載荷名稱為具 `Payload` 後綴的類別，解決限流/限功率指令發送時的 `AttributeError` 與操控 Bug。
- **電能顯示**：將 active energy（累積電能）的計量與顯示單位由 **kWh** 改為 **Wh**（瓦時），避免短測試週期與小量充電測試下的數值捨入與精度損失。
- **日誌與 Meter 匯出**：修正匯出時間區間篩選，若輸入為 naive datetime（無時區標記），則自動視為本機時區時間（Local Time）並轉換為 UTC 進行精確查詢，徹底解決匯出檔案為空白的 bug；支援 z/Z 大小寫不敏感與空白字元防呆。
- **執行檔壓縮**： spec 打包腳本啟用 `upx=True`，縮減單一檔案 `.exe` 的空間體積。

---

## v1.0.1 (2026.05)

**PATCH** — 日誌格式、Smart Charging、Meter 匯出與文件同步

### 新增

- `csms/log_format.py`：共用 `utc_iso_z_millis` / `format_ocpp_log_line`（GUI 不再依賴 `server` 取日誌格式）
- **Smart charging**：`SetChargingProfile`（TxDefaultProfile + Relative，限流 A 或限功率 kW→W）成功後自動 `GetCompositeSchedule`；GUI 專區顯示最近一次 composite 序列化結果
- **Meter 時序表**（`Treeview`）與 **依時間區間匯出** OCPP 日誌 / Meter 歷史（UTF-8 `.txt`）
- **UI 說明**：主要控制項繁中 tooltip

### 變更

- OCPP 日誌與 GUI 指令日誌：單行 **UTC ISO8601（毫秒 + Z）** 前綴；結構化 `deque` 供區間匯出
- `registry.get_meter_history`：依時間區間讀取 `meter_history`（thread-safe）
- `_dispatch` / `_handle_result`：統一走 `_append_log_structured`；完成回呼使用送達主執行緒當下的 UTC 毫秒時間戳
- PyInstaller：`hiddenimports` 補 `csms.log_format`、`ocpp.v16.datatypes`

---

## v1.0.0 (2026.05)

**首次正式發布** — OCPP 1.6 Core Profile 完整覆蓋

### 新增功能

**後端 (csms/)**
- `registry.py`：純記憶體 CP 狀態追蹤，thread-safe `snapshot()` 供 GUI 讀取
- `server.py`：OCPP 1.6 WebSocket server，覆蓋全部 Core Profile inbound handlers
  - BootNotification / Heartbeat / StatusNotification
  - Authorize（Phase 1：全部 Accepted，清楚標示）
  - StartTransaction / StopTransaction / MeterValues / DataTransfer
- `commands.py`：全部 Core Profile outbound 指令
  - RemoteStartTransaction / RemoteStopTransaction
  - Reset (Soft/Hard)
  - GetConfiguration / ChangeConfiguration
  - ChangeAvailability / UnlockConnector / ClearCache

**前端 (gui/)**
- `app.py`：單頁 tkinter GUI
  - CP 連線列表（每 2 秒自動刷新，顯示 Online/Vendor/Model/Active TX/Last Seen/Heartbeat）
  - Transaction ID 從 registry 自動填入，可手動覆寫
  - 完整 Core Profile 指令面板
  - OCPP Log 面板（100ms 輪詢）
  - 乾淨關閉（server.close → loop.stop → destroy）

**架構**
- `main.py`：tkinter 主執行緒 + asyncio 背景執行緒嚴格分離
- 所有跨執行緒通信：`run_coroutine_threadsafe` + `queue.Queue`
- 零外部服務依賴（無 Redis、無 PostgreSQL、無 FastAPI）
- 依賴管理：uv + pyproject.toml
- 打包：PyInstaller 單一 .exe（~13 MB）

---

## 版本升級指南

### 升級 PATCH（Bug Fix）
```
# version.py
PATCH: int = 1   # +1
BUILD_DATE: str = "2026.05"   # 若同月不動
```

### 升級 MINOR（新功能，例如加 Local List UI）
```
MINOR: int = 1   # +1
PATCH: int = 0   # 歸零
BUILD_DATE: str = "2026.06"   # 更新為發版月份
```

### 升級 MAJOR（重大變更，例如換 GUI 框架）
```
MAJOR: int = 2   # +1
MINOR: int = 0   # 歸零
PATCH: int = 0   # 歸零
BUILD_DATE: str = "2026.06"
```

### 重新打包 exe
```powershell
cd C:\Users\richard_zhang\Documents\OCPP\ocpp1.6GUI
uv sync --group dev
uv run pyinstaller ocpp_csms_gui.spec --clean
# 產出：dist\OCPP-CSMS-GUI-v{VERSION}.exe
```
