# OCPP 1.6 CSMS Test Tool

> **本地端 OCPP 1.6 Central System 測試工具**
> 純 Python 驅動，雙擊 `.exe` 即可使用。

---

## 1. 介紹

OCPP 1.6 CSMS Test Tool 是一個輕量的本地端充電管理系統（CSMS）測試台，專為 OCPP 1.6 充電樁的功能驗證而設計。

### 核心特色

| 特色 | 說明 |
|---|---|
| **零外部依賴** | 不需要 Redis、PostgreSQL、Docker，單機即可運行 |
| **Core Profile 完整覆蓋** | 涵蓋 OCPP 1.6 Core Profile 全部 15 項操作 |
| **即時 CP 狀態** | 自動更新充電樁連線列表，顯示 Vendor / Model / Active TX / Heartbeat |
| **單一執行檔** | 打包為 `.exe`，可部署至任何 Windows 機器，不需安裝 Python |
| **Thread-safe 架構** | tkinter GUI 與 asyncio WebSocket server 嚴格分離，不卡頓 |
| **Smart Charging（測試）** | `SetChargingProfile` + `GetCompositeSchedule`，GUI 顯示 composite 摘要 |
| **Meter 時序與匯出** | 選定 CP 的歷史表格；依 ISO8601 區間匯出 OCPP 日誌與 Meter TXT |
| **可解析日誌** | 單行 UTC `…Z` 前綴，利於排序與機器篩選 |

### 支援的 OCPP 1.6 Core Profile 操作

**Inbound（充電樁 → CSMS）**

- `BootNotification` / `Heartbeat` / `StatusNotification`
- `Authorize` / `StartTransaction` / `StopTransaction` / `MeterValues` / `DataTransfer`

**Outbound（CSMS → 充電樁）**

- `RemoteStartTransaction` / `RemoteStopTransaction`
- `Reset (Soft / Hard)`
- `GetConfiguration` / `ChangeConfiguration`
- `ChangeAvailability` / `UnlockConnector` / `ClearCache`
- `SetChargingProfile` / `GetCompositeSchedule`（Smart charging 測試用；樁需支援）

### 系統架構

```
充電樁 (CP)
    │  OCPP 1.6 WebSocket (port 9002)
    ▼
┌─────────────────────────────────┐
│  asyncio 背景執行緒              │
│  csms/server.py  (handlers)     │
│  csms/registry.py (狀態追蹤)    │
│  csms/log_format.py (日誌時間戳) │
│  csms/commands.py (指令發送)    │
└────────────┬────────────────────┘
             │  queue.Queue (thread-safe)
             ▼
┌─────────────────────────────────┐
│  tkinter 主執行緒 (GUI)          │
│  gui/app.py                     │
└─────────────────────────────────┘
```

---

## 2. 如何安裝

### 方法 A：直接使用執行檔（推薦一般使用者）

1. 前往 `dist/` 目錄，找到最新版本的執行檔：
   ```
   OCPP-CSMS-GUI-v{版本號}.exe
   ```
2. 雙擊執行，**不需要安裝任何軟體**。

> **注意**：首次執行可能觸發 Windows Defender SmartScreen 警告，點選「更多資訊 → 仍要執行」即可。

---

### 方法 B：從原始碼執行（開發者）

**前置需求：**
- [uv](https://docs.astral.sh/uv/getting-started/installation/) — Python 套件管理器

**步驟：**

```powershell
# 1. 進入專案目錄
cd C:\Users\richard_zhang\Documents\OCPP\ocpp1.6GUI

# 2. 安裝依賴（uv 自動建立虛擬環境；含 PyInstaller 請加 --group dev）
uv sync --group dev

# 3. 啟動程式
uv run python main.py
```

**依賴清單（`pyproject.toml`）：**

```
websockets == 14.1
ocpp       == 0.20.0
```

**uv 編排說明：**

- 執行期依賴鎖在 [`uv.lock`](./uv.lock)；變更 `pyproject.toml` 後請執行 `uv lock` 再提交。
- `dependency-groups.dev` 僅放 **PyInstaller**（打包 exe 用），日常執行 GUI 可不裝；要打包請 `uv sync --group dev`。
- 打包指令與 `ocpp_csms_gui.spec` 註解一致：`uv run pyinstaller …` 會使用目前 venv 內的 PyInstaller。

---

## 3. 如何更新

### 版本管理原則（SemVer）

| 版號 | 條件 | 範例 |
|---|---|---|
| **MAJOR** 升版 | 不相容的重大架構變更 | 換 GUI 框架、改 OCPP server 介面 |
| **MINOR** 升版 | 向下相容的新功能 | 新增 Local List UI、新增分頁 |
| **PATCH** 升版 | Bug Fix | 修正按鈕邏輯、修正顯示錯誤 |

### 更新版本號（只改一個檔案）

開啟 `version.py`，修改對應欄位：

```python
# version.py
MAJOR: int = 1        # 重大變更時 +1，其餘歸零
MINOR: int = 0        # 新功能時 +1，PATCH 歸零
PATCH: int = 1        # Bug fix 時 +1
BUILD_DATE: str = "2026.05"   # 改為實際發版的 年.月
```

### 重新打包 exe

```powershell
cd C:\Users\richard_zhang\Documents\OCPP\ocpp1.6GUI
uv sync --group dev
uv run pyinstaller ocpp_csms_gui.spec --clean
```

打包完成後，新版 exe 在：
```
dist\OCPP-CSMS-GUI-v{MAJOR}.{MINOR}.{PATCH}.exe
```

### 記錄變更

在 `CHANGELOG.md` 新增對應版本的變更說明（參考現有格式）。

---

## 4. 如何使用

### 啟動

雙擊 `OCPP-CSMS-GUI-v*.exe`（或執行 `uv run python main.py`）。

視窗開啟後，OCPP WebSocket Server 自動在 `0.0.0.0:9002` 監聽。

### 操作流程

```
1. 連接充電樁
   └─ 充電樁設定 CSMS URL 為 ws://{本機IP}:9002/{CP_ID}
   └─ 連線成功後，充電樁自動出現在「Connected Charge Points」列表

2. 選取充電樁
   └─ 點擊列表中的一列，Selected CP 欄位會顯示 CP ID

3. 發送指令
   └─ 設定 ID Tag、Connector 編號後點擊對應按鈕
```

### 介面說明

```
┌─ Connected Charge Points ──────────────────────────────────┐
│ CP ID  │ Vendor │ Model │ Online │ Active TX │ Last Seen    │
│ ─────────────────────────────────────────────────────────  │
│ CP001  │ ABB    │ Terra  │   ●    │ 174...    │ 15:30:01     │
└────────────────────────────────────────────────────────────┘

┌─ Commands ─────────────────────────────────────────────────┐
│ Selected CP: [CP001]   ID Tag: [TEST001]   Connector: [1]  │
│ Transaction ID: [1748000001] ← auto-filled from registry   │
│                                                            │
│ [>] Remote Start  [S] Remote Stop  [RSoft] Reset  [RHard]  │
│                                                            │
│ Config Key: [____________]  Value: [________]              │
│ [GetConfiguration]  [ChangeConfiguration]                  │
│                                                            │
│ Availability: [Inoperative▼]                               │
│ [ChangeAvailability]  [UnlockConnector]  [ClearCache]      │
│ Smart charging: Max A / Max kW [Apply] … composite 顯示區   │
└────────────────────────────────────────────────────────────┘

┌─ Meter readings / Export range（略）────────────────────────┘

┌─ OCPP Log ─────────────────────────────────────────────────┐
│ 2026-05-08T15:30:00.123Z [OK] OCPP server listening …      │
│ 2026-05-08T15:30:01.456Z [CONNECT] CP connected: CP001     │
│ 2026-05-08T15:30:01.789Z <- BootNotification vendor=…      │
│ …（每行開頭為 UTC ISO8601 + Z，可匯出區間篩選）              │
└────────────────────────────────────────────────────────────┘
```

### 充電樁連線 URL 格式

```
ws://{CSMS_IP}:9002/{CP_ID}
or
ws://{CSMS_IP}:9002
```

範例：
```
ws://192.168.1.100:9002
ws://192.168.1.100:9002/MyCharger01
```

> `{CP_ID}` 即為充電樁的唯一識別碼，連線後自動顯示在列表中。

### 關鍵欄位說明

| 欄位 | 說明 |
|---|---|
| **ID Tag** | 模擬刷卡用的識別碼，傳送給充電樁進行驗證 |
| **Connector** | 充電槍編號（通常為 1）；`0` 代表整台設備 |
| **Transaction ID** | 由 registry 自動填入當前交易 ID，可手動覆寫後再停止 |
| **Config Key** | GetConfiguration / ChangeConfiguration 的參數名稱（例如 `HeartbeatInterval`）|
| **Availability** | `Operative`（啟用）/ `Inoperative`（停用/維修中）|

> **Phase 1 說明**：Authorize 目前固定回覆 `Accepted`（log 中標示 `[PHASE1_ALWAYS_ACCEPTED]`），不做真實 idTag 白名單驗證。

---

## 5. 版本

| 版本 | 日期 | 說明 |
|---|---|---|
| **v1.0.2** | 2026.06 | 修正 Smart Charging 載荷名稱、電能單位顯示誤差與匯出時區 Bug |
| **v1.0.1** | 2026.05 | 日誌 ISO8601（Z）+ 結構化匯出；Meter 表與區間匯出；Smart charging；`log_format` 抽離；UI tooltip |
| **v1.0.0** | 2026.05 | 首次發布，完整覆蓋 OCPP 1.6 Core Profile |

詳細變更紀錄請參閱 [`CHANGELOG.md`](./CHANGELOG.md)。

---

## 專案結構

```
ocpp1.6GUI/
├── main.py                  # 入口點
├── version.py               # 版本號唯一真相（修版本只改這裡）
├── pyproject.toml           # 依賴管理（uv）
├── ocpp_csms_gui.spec       # PyInstaller 打包設定
├── CHANGELOG.md             # 版本變更紀錄
├── README.md                # 本文件
├── csms/
│   ├── registry.py          # 純記憶體 CP 狀態追蹤
│   ├── log_format.py        # 共用日誌 UTC 時間戳格式
│   ├── server.py            # OCPP WebSocket server
│   └── commands.py          # OCPP 指令發送（含 Smart charging）
├── gui/
│   └── app.py               # tkinter 主視窗
└── dist/
    └── OCPP-CSMS-GUI-v*.exe # 打包好的執行檔
```
