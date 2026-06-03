"""gui/app.py — OCPP 1.6 測試 CSMS 主視窗

GUI ↔ asyncio 邊界規則（鐵律，不得違反）：
1. 所有 OCPP 指令呼叫：asyncio.run_coroutine_threadsafe(coro, self.loop)
2. 所有 UI 更新：只能在主執行緒執行，透過 root.after(0, ...) 排程
3. log_queue 消費：root.after(100, _poll_log_queue) 輪詢
4. CP 列表更新：root.after(2000, _refresh_cp_list) 輪詢
"""

import asyncio
import queue
import re
import sys
import tkinter as tk
from collections import deque
from datetime import datetime, timedelta, timezone
from tkinter import filedialog, messagebox, ttk
from typing import Optional, Tuple

from csms import commands
from csms.registry import ChargePointRegistry
from csms.log_format import format_ocpp_log_line, utc_iso_z_millis
from version import VERSION_FULL, VERSION_TITLE

# 單行日誌：開頭為可解析的 UTC ISO8601（含 Z），其後為本文
_LOG_ISO_PREFIX = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))\s*(.*)$"
)


def _parse_leading_iso_log_line(line: str) -> Optional[Tuple[datetime, str]]:
    """若行首為 ISO8601，回傳 (aware UTC datetime, 正規化單行全文)；否則 None。"""
    s = " ".join(line.strip().replace("\r", " ").replace("\n", " ").split())
    m = _LOG_ISO_PREFIX.match(s)
    if not m:
        return None
    ts_raw, _rest = m.group(1), m.group(2)
    try:
        dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt, s


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _default_export_range_strings() -> Tuple[str, str]:
    now = _utc_now()
    start = (now - timedelta(minutes=15)).isoformat(timespec="seconds").replace("+00:00", "Z")
    end = now.isoformat(timespec="seconds").replace("+00:00", "Z")
    return start, end


def _parse_export_bound(s: str) -> datetime:
    """解析匯出區間邊界；無時區時視為本機時間。"""
    raw = s.strip()
    if not raw:
        raise ValueError("empty datetime")
    # 將 Z 或 z 替換為 +00:00，並用 T 連接日期與時間以保證相容性
    parts = raw.replace("Z", "+00:00").replace("z", "+00:00").split()
    if len(parts) == 1:
        normalized = parts[0]
    elif len(parts) >= 2:
        normalized = parts[0] + "T" + "".join(parts[1:])
    else:
        raise ValueError("時間格式不正確。")
    
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        raise ValueError(f"無法解析時間格式：{s!r}。請使用 YYYY-MM-DD HH:MM:SS 格式。")
        
    if dt.tzinfo is None:
        # 無時區，視為本機時間並轉換為 UTC
        return dt.astimezone(timezone.utc)
    return dt.astimezone(timezone.utc)


class _WidgetTooltip:
    """滑鼠暫留顯示說明文字（tooltip），不佔主版面。"""

    def __init__(self, widget: tk.Misc, text: str, delay_ms: int = 450) -> None:
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._tip: tk.Toplevel | None = None
        self._after_id: str | int | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._unschedule_and_hide, add="+")
        widget.bind("<ButtonPress>", self._unschedule_and_hide, add="+")
        widget.bind("<Destroy>", lambda _e: self._destroy_tip(), add="+")

    def _schedule(self, _event=None) -> None:
        self._cancel_after()
        self._after_id = self.widget.after(self.delay_ms, self._show)

    def _unschedule_and_hide(self, _event=None) -> None:
        self._cancel_after()
        self._destroy_tip()

    def _cancel_after(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _destroy_tip(self, _event=None) -> None:
        self._cancel_after()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None

    def _show(self) -> None:
        self._after_id = None
        if not self.widget.winfo_exists():
            return
        try:
            if not self.widget.winfo_viewable():
                return
        except tk.TclError:
            return
        top = self.widget.winfo_toplevel()
        self._tip = tk.Toplevel(top)
        self._tip.wm_overrideredirect(True)
        try:
            self._tip.attributes("-topmost", True)
        except tk.TclError:
            pass
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self._tip.wm_geometry(f"+{x}+{y}")
        tk.Label(
            self._tip,
            text=self.text,
            justify=tk.LEFT,
            background="#ffffe0",
            relief=tk.SOLID,
            borderwidth=1,
            font=("Segoe UI", 9),
            padx=8,
            pady=6,
            wraplength=420,
        ).pack()

        def _raise_tip(_e=None) -> None:
            if self._tip is None:
                return
            try:
                self._tip.lift(aboveThis=top)
            except tk.TclError:
                pass

        self._tip.bind("<Map>", _raise_tip)


class App:
    def __init__(
        self,
        root: tk.Tk,
        loop: asyncio.AbstractEventLoop,
        reg: ChargePointRegistry,
        log_q: queue.Queue,
    ) -> None:
        self.root = root
        self.loop = loop
        self.reg = reg
        self.log_q = log_q
        self.selected_cp: Optional[str] = None
        self._ws_server = None  # 由 main.py 注入，用於乾淨關閉
        self._log_entries: deque[tuple[datetime, str]] = deque(maxlen=5000)
        self._meter_after_id: str | int | None = None
        self._closing = False
        self._tooltips: list[_WidgetTooltip] = []

        root.title(VERSION_TITLE)
        root.geometry("940x720")
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_ui()
        self._poll_log_queue()
        self._refresh_cp_list()
        self.root.after(100, self._refresh_meter_table)

    def set_server(self, server) -> None:
        """由 main.py 注入 websockets server 物件。"""
        self._ws_server = server

    def _attach_tooltip(self, widget: tk.Misc, text: str, delay_ms: int = 450) -> None:
        """為控制項綁定繁中說明（滑鼠暫留顯示）。"""
        self._tooltips.append(_WidgetTooltip(widget, text, delay_ms=delay_ms))

    # ------------------------------------------------------------------
    # UI 建構
    # ------------------------------------------------------------------

    def _wheel_target_is_scroll_host(self, widget: tk.Misc) -> bool:
        host = getattr(self, "_scroll_host", None)
        if host is None:
            return False
        w: tk.Misc | None = widget
        while w is not None:
            if w == host:
                return True
            try:
                w = w.master  # type: ignore[assignment]
            except (AttributeError, tk.TclError):
                break
        return False

    def _wheel_target_is_log_text(self, widget: tk.Misc) -> bool:
        """游標在 OCPP 日誌 Text 上時交給 Text 內建捲動，不捲全域 Canvas。"""
        log = getattr(self, "log_text", None)
        if log is None:
            return False
        w: tk.Misc | None = widget
        while w is not None:
            if w == log:
                return True
            try:
                w = w.master  # type: ignore[assignment]
            except (AttributeError, tk.TclError):
                break
        return False

    def _sync_canvas_scroll(self) -> None:
        """更新 Canvas 內嵌視窗寬度與 scrollregion（供垂直／水平捲動）。"""
        c = getattr(self, "_scroll_canvas", None)
        ui = getattr(self, "_scroll_host", None)
        wid = getattr(self, "_canvas_window_id", None)
        if c is None or ui is None or wid is None:
            return
        try:
            cw = max(c.winfo_width(), 1)
            iw = max(ui.winfo_reqwidth(), cw)
            c.itemconfig(wid, width=iw)
            bb = c.bbox("all")
            if bb:
                c.configure(scrollregion=bb)
        except tk.TclError:
            pass

    def _on_scroll_host_mousewheel(self, event: tk.Event) -> None:
        if self._closing or not getattr(self, "_scroll_canvas", None):
            return
        if not self._wheel_target_is_scroll_host(event.widget):
            return
        if self._wheel_target_is_log_text(event.widget):
            return
        if not getattr(event, "delta", 0):
            return
        step = int(-event.delta / 120)
        if event.state & 0x0001:
            self._scroll_canvas.xview_scroll(step, "units")
        else:
            self._scroll_canvas.yview_scroll(step, "units")

    def _on_scroll_host_button4(self, event: tk.Event) -> None:
        if self._closing or not getattr(self, "_scroll_canvas", None):
            return
        if not self._wheel_target_is_scroll_host(event.widget):
            return
        if self._wheel_target_is_log_text(event.widget):
            return
        self._scroll_canvas.yview_scroll(-1, "units")

    def _on_scroll_host_button5(self, event: tk.Event) -> None:
        if self._closing or not getattr(self, "_scroll_canvas", None):
            return
        if not self._wheel_target_is_scroll_host(event.widget):
            return
        if self._wheel_target_is_log_text(event.widget):
            return
        self._scroll_canvas.yview_scroll(1, "units")

    def _build_ui(self) -> None:
        root = self.root

        # 全域捲動：Canvas + 垂直／水平 Scrollbar；主內容置於 scroll_host
        outer = ttk.Frame(root)
        outer.pack(fill=tk.BOTH, expand=True)
        outer.grid_rowconfigure(0, weight=1)
        outer.grid_columnconfigure(0, weight=1)

        self._scroll_canvas = tk.Canvas(outer, highlightthickness=0, borderwidth=0)
        vsb = ttk.Scrollbar(outer, orient=tk.VERTICAL, command=self._scroll_canvas.yview)
        hsb = ttk.Scrollbar(outer, orient=tk.HORIZONTAL, command=self._scroll_canvas.xview)
        self._scroll_canvas.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        self._scroll_canvas.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")

        ui = ttk.Frame(self._scroll_canvas)
        self._scroll_host = ui
        self._canvas_window_id = self._scroll_canvas.create_window((0, 0), window=ui, anchor="nw")

        ui.bind("<Configure>", lambda _e: self._sync_canvas_scroll())
        self._scroll_canvas.bind("<Configure>", lambda _e: self._sync_canvas_scroll())

        if sys.platform == "win32":
            root.bind("<MouseWheel>", self._on_scroll_host_mousewheel, add="+")
        else:
            root.bind("<Button-4>", self._on_scroll_host_button4, add="+")
            root.bind("<Button-5>", self._on_scroll_host_button5, add="+")

        # 版本標籤（捲動區頂端右側）
        ver_label = ttk.Label(ui, text=VERSION_FULL, foreground="gray", font=("Consolas", 8))
        ver_label.pack(anchor=tk.E, fill=tk.X, padx=10, pady=(4, 0))
        self._attach_tooltip(ver_label, "應用程式版本與建置資訊（僅顯示）。")

        # === CP 列表區 ===
        list_frame = ttk.LabelFrame(ui, text="Connected Charge Points", padding=8)
        list_frame.pack(fill=tk.X, padx=10, pady=(10, 0))

        cols = ("cp_id", "vendor", "model", "online", "tx_id", "last_seen", "last_heartbeat")
        col_labels = {
            "cp_id": "CP ID",
            "vendor": "Vendor",
            "model": "Model",
            "online": "Online",
            "tx_id": "Active TX",
            "last_seen": "Last Seen",
            "last_heartbeat": "Heartbeat",
        }
        col_widths = {
            "cp_id": 120, "vendor": 100, "model": 100,
            "online": 55, "tx_id": 90, "last_seen": 75, "last_heartbeat": 75,
        }

        tree_wrap = ttk.Frame(list_frame)
        tree_wrap.pack(fill=tk.BOTH, expand=True)

        self.tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", height=6)
        for col in cols:
            self.tree.heading(col, text=col_labels[col])
            self.tree.column(col, width=col_widths[col], anchor=tk.CENTER)
        self.tree.column("cp_id", anchor=tk.W)

        tree_scroll_y = ttk.Scrollbar(tree_wrap, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll_y.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        tree_scroll_y.grid(row=0, column=1, sticky="ns")
        tree_wrap.grid_columnconfigure(0, weight=1)
        tree_wrap.grid_rowconfigure(0, weight=1)
        self.tree.bind("<<TreeviewSelect>>", self._on_select_cp)
        self._attach_tooltip(
            self.tree,
            "已連線的 Charge Point 列表。點選一列後，「Selected CP」與下方即時資訊、Meter 表會以該 CP 為準。\n"
            "Active TX：目前活躍交易編號（無則顯示 -）。Last Seen／Heartbeat 來自 registry 時間戳。",
        )

        btn_refresh = ttk.Button(list_frame, text="[R] Refresh", command=self._refresh_cp_list)
        btn_refresh.pack(anchor=tk.W, pady=(4, 0))
        self._attach_tooltip(btn_refresh, "立即依 registry 重新整理此表（一般每 2 秒也會自動輪詢）。")

        # === 指令區 ===
        cmd_frame = ttk.LabelFrame(ui, text="Commands", padding=8)
        cmd_frame.pack(fill=tk.X, padx=10, pady=8)

        # Row 0: selected CP + id_tag
        row0 = ttk.Frame(cmd_frame)
        row0.pack(fill=tk.X, pady=2)
        ttk.Label(row0, text="Selected CP:").pack(side=tk.LEFT)
        self.selected_label = ttk.Label(row0, text="(none)", foreground="gray", width=20)
        self.selected_label.pack(side=tk.LEFT, padx=(4, 20))
        self._attach_tooltip(
            self.selected_label,
            "目前選定的 Charge Point ID；由上方列表點選決定。未選取時多數指令無法送出。",
        )

        ttk.Label(row0, text="ID Tag:").pack(side=tk.LEFT)
        self.id_tag_var = tk.StringVar(value="TEST001")
        id_tag_entry = ttk.Entry(row0, textvariable=self.id_tag_var, width=16)
        id_tag_entry.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(
            id_tag_entry,
            "Remote Start 要送出的 idTag（OCPP 送給充電樁；實際授權仍依樁端與 CSMS 策略）。",
        )

        ttk.Label(row0, text="Connector:").pack(side=tk.LEFT, padx=(12, 0))
        self.connector_var = tk.StringVar(value="1")
        conn_spin = ttk.Spinbox(row0, textvariable=self.connector_var, from_=1, to=8, width=4)
        conn_spin.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(
            conn_spin,
            "OCPP connectorId（1–8）。Remote Start、Status、Unlock、ChangeAvailability 等皆使用此號。",
        )

        # Row 1: transaction id (顯示當前交易，可覆寫)
        row1 = ttk.Frame(cmd_frame)
        row1.pack(fill=tk.X, pady=2)
        ttk.Label(row1, text="Transaction ID (for Stop):").pack(side=tk.LEFT)
        self.tx_id_var = tk.StringVar(value="")
        self.tx_id_entry = ttk.Entry(row1, textvariable=self.tx_id_var, width=14)
        self.tx_id_entry.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(
            self.tx_id_entry,
            "Remote Stop 使用的 transactionId。\n"
            "選到有活躍交易的 CP 時會自動帶入；無交易時請手動輸入或先執行 Remote Start。",
        )
        self.tx_id_hint = ttk.Label(row1, text="← auto-filled from registry", foreground="gray")
        self.tx_id_hint.pack(side=tk.LEFT)
        self._attach_tooltip(
            self.tx_id_hint,
            "此文字會隨列表選取更新：有活躍交易時顯示自動帶入的提示；無交易時提醒需手動輸入 Transaction ID。",
        )

        # Row 2: 主要按鈕
        row2 = ttk.Frame(cmd_frame)
        row2.pack(fill=tk.X, pady=(6, 2))

        btn_style = {"width": 16, "padding": 4}
        b_rs = ttk.Button(row2, text="[>] Remote Start", command=self._do_remote_start, **btn_style)
        b_rs.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(b_rs, "送出 RemoteStartTransaction：以 ID Tag（與 Connector）請樁端啟動充電。")

        b_rstop = ttk.Button(row2, text="[S] Remote Stop", command=self._do_remote_stop, **btn_style)
        b_rstop.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(b_rstop, "送出 RemoteStopTransaction：使用上方 Transaction ID 結束遠端交易。")

        b_rsoft = ttk.Button(row2, text="[RSoft] Reset (Soft)", command=lambda: self._do_reset("Soft"), **btn_style)
        b_rsoft.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(b_rsoft, "Reset(type=Soft)：軟重啟／重登入類行為（依樁端實作）。")

        b_rhard = ttk.Button(row2, text="[RHard] Reset (Hard)", command=lambda: self._do_reset("Hard"), **btn_style)
        b_rhard.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(b_rhard, "Reset(type=Hard)：硬體級重啟（依樁端實作，請謹慎）。")

        # Row 3: Configuration
        row3 = ttk.Frame(cmd_frame)
        row3.pack(fill=tk.X, pady=2)
        ttk.Label(row3, text="Config Key:").pack(side=tk.LEFT)
        self.config_key_var = tk.StringVar()
        cfg_key_e = ttk.Entry(row3, textvariable=self.config_key_var, width=22)
        cfg_key_e.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(cfg_key_e, "GetConfiguration：留空表示查全部；有填則只查該 key。\nChangeConfiguration：必填。")

        ttk.Label(row3, text="Value:").pack(side=tk.LEFT)
        self.config_val_var = tk.StringVar()
        cfg_val_e = ttk.Entry(row3, textvariable=self.config_val_var, width=16)
        cfg_val_e.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(cfg_val_e, "ChangeConfiguration 要寫入的新值（字串）；GetConfiguration 不使用此欄。")

        b_getc = ttk.Button(row3, text="GetConfiguration", command=self._do_get_config, width=16)
        b_getc.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(b_getc, "讀取樁端設定鍵值列表（可搭配 Config Key 篩選）。")

        b_chgc = ttk.Button(row3, text="ChangeConfiguration", command=self._do_change_config, width=18)
        b_chgc.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(b_chgc, "寫入單一設定鍵（Key + Value）；樁端可能回 Rejected 或不支援。")

        # Row 4: Maintenance commands
        row4 = ttk.Frame(cmd_frame)
        row4.pack(fill=tk.X, pady=2)
        ttk.Label(row4, text="Availability:").pack(side=tk.LEFT)
        self.availability_var = tk.StringVar(value="Inoperative")
        cb_avail = ttk.Combobox(
            row4, textvariable=self.availability_var,
            values=["Operative", "Inoperative"], width=12, state="readonly"
        )
        cb_avail.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(cb_avail, "ChangeAvailability 的目標狀態：Operative／Inoperative。")

        b_cavail = ttk.Button(
            row4, text="ChangeAvailability", command=self._do_change_availability, width=18
        )
        b_cavail.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(b_cavail, "依 Connector 編號變更該槍可用性（0 依樁端定義可能代表整站）。")

        b_unlock = ttk.Button(
            row4, text="UnlockConnector", command=self._do_unlock_connector, width=16
        )
        b_unlock.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(b_unlock, "解鎖指定 Connector 的電子鎖（依樁端硬體支援）。")

        b_ccache = ttk.Button(
            row4, text="ClearCache", command=self._do_clear_cache, width=12
        )
        b_ccache.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(b_ccache, "清除樁端快取（例如授權快取），實際效果依樁端實作。")

        # Row 5: Smart charging (SetChargingProfile + GetCompositeSchedule)
        smart_row = ttk.Frame(cmd_frame)
        smart_row.pack(fill=tk.X, pady=(8, 2))
        smart_frame = ttk.LabelFrame(smart_row, text="Smart charging", padding=6)
        smart_frame.pack(fill=tk.X, expand=True)

        inner = ttk.Frame(smart_frame)
        inner.pack(fill=tk.X)
        ttk.Label(inner, text="Max current (A):").pack(side=tk.LEFT)
        self.smart_amps_var = tk.StringVar(value="16")
        e_amps = ttk.Entry(inner, textvariable=self.smart_amps_var, width=8)
        e_amps.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(
            e_amps,
            "SetChargingProfile：TxDefaultProfile + Relative，單一 period limit（安培）。\n"
            "成功後自動 GetCompositeSchedule（同 connector、86400s、單位 A）。",
        )
        b_amps = ttk.Button(inner, text="Apply max A", command=self._do_apply_smart_max_amps, width=14)
        b_amps.pack(side=tk.LEFT, padx=(8, 4))
        self._attach_tooltip(b_amps, "送出限流 profile；樁若不支援 Smart Charging 可能回 Rejected。")

        ttk.Label(inner, text="Max power (kW):").pack(side=tk.LEFT, padx=(16, 0))
        self.smart_kw_var = tk.StringVar(value="7.4")
        e_kw = ttk.Entry(inner, textvariable=self.smart_kw_var, width=8)
        e_kw.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(
            e_kw,
            "SetChargingProfile：limit 為瓦（此欄位輸入 kW，程式 ×1000）。\n"
            "成功後 GetCompositeSchedule 使用單位 W。",
        )
        b_kw = ttk.Button(inner, text="Apply max kW", command=self._do_apply_smart_max_kw, width=14)
        b_kw.pack(side=tk.LEFT, padx=(8, 4))
        self._attach_tooltip(b_kw, "送出限功率 profile；與「Apply max A」分開，避免同時混淆兩種單位。")

        prof_wrap = ttk.Frame(smart_frame)
        prof_wrap.pack(fill=tk.BOTH, expand=True, pady=(6, 0))
        ttk.Label(prof_wrap, text="Last composite schedule (GetCompositeSchedule):").pack(anchor=tk.W)
        prof_inner = ttk.Frame(prof_wrap)
        prof_inner.pack(fill=tk.BOTH, expand=True)
        self._smart_profile_text = tk.Text(
            prof_inner,
            height=5,
            font=("Consolas", 8),
            state=tk.DISABLED,
            wrap=tk.WORD,
            undo=False,
        )
        sp_scroll = ttk.Scrollbar(prof_inner, orient=tk.VERTICAL, command=self._smart_profile_text.yview)
        self._smart_profile_text.configure(yscrollcommand=sp_scroll.set)
        self._smart_profile_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sp_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._attach_tooltip(
            self._smart_profile_text,
            "最近一次成功套用後，由 GetCompositeSchedule 回傳的序列化內容（僅供除錯／確認樁端解讀）。",
        )

        # === Charging Information 面板 ===
        info_frame = ttk.LabelFrame(ui, text="Charging Information", padding=8)
        info_frame.pack(fill=tk.X, padx=10, pady=(0, 4))

        _FIELDS = [
            ("Connecting Status", "conn_status"),
            ("Charging Status",   "chg_status"),
            ("Output Voltage",    "voltage"),
            ("Output Current",    "current"),
            ("Output Power",      "power"),
            ("Delivered Energy",  "energy"),
            ("SOC",               "soc"),
        ]
        self._info_vars: dict = {}
        _INFO_TIPS = {
            "conn_status": "來自 registry：該 CP 是否仍有 WebSocket 連線（Connected／Disconnected）。",
            "chg_status": "來自已選 connector 的 StatusNotification；優先顯示有活躍交易之槍位狀態。",
            "voltage": "最近一次 MeterValues 解析出的電壓（V）。",
            "current": "最近一次 MeterValues 解析出的電流（A）。",
            "power": "最近一次 MeterValues 解析出的功率（kW）。",
            "energy": "最近一次 MeterValues 解析出的累計電量（Wh）。",
            "soc": "最近一次 MeterValues 解析出的 SOC（％），若樁未上報則為 --。",
        }
        for i, (label, key) in enumerate(_FIELDS):
            col = (i % 2) * 4
            row = i // 2
            name_lbl = ttk.Label(info_frame, text=f"{label}:", width=18, anchor=tk.E)
            name_lbl.grid(row=row, column=col, padx=(8, 2), pady=2, sticky=tk.E)
            tip = _INFO_TIPS.get(key)
            if tip:
                self._attach_tooltip(name_lbl, tip)
            var = tk.StringVar(value="--")
            self._info_vars[key] = var
            val_lbl = ttk.Label(
                info_frame, textvariable=var,
                font=("Consolas", 10, "bold"), width=16, anchor=tk.W
            )
            val_lbl.grid(row=row, column=col + 1, padx=(2, 16), pady=2, sticky=tk.W)
            if tip:
                self._attach_tooltip(val_lbl, tip)

        self._meter_ts_var = tk.StringVar(value="")
        meter_ts_lbl = ttk.Label(
            info_frame,
            textvariable=self._meter_ts_var,
            foreground="gray",
            font=("Consolas", 8),
        )
        meter_ts_lbl.grid(row=4, column=0, columnspan=8, pady=(2, 0))
        self._attach_tooltip(
            meter_ts_lbl,
            "顯示該 CP 最近一次成功解析的 MeterValues 時間（來自 registry，格式為 GUI 簡短顯示）。",
        )

        # === Meter 時序（選定 CP）===
        meter_frame = ttk.LabelFrame(ui, text="Meter readings (selected CP, recent)", padding=8)
        meter_frame.pack(fill=tk.BOTH, expand=False, padx=10, pady=(0, 4))

        mcols = ("ts", "v", "a", "kw", "wh", "soc")
        mlabels = {"ts": "Time (UTC)", "v": "V", "a": "A", "kw": "kW", "wh": "Wh", "soc": "SOC %"}
        mwidths = {"ts": 190, "v": 72, "a": 72, "kw": 80, "wh": 88, "soc": 64}

        mwrap = ttk.Frame(meter_frame)
        mwrap.pack(fill=tk.BOTH, expand=True)

        self.meter_tree = ttk.Treeview(
            mwrap, columns=mcols, show="headings", height=5
        )
        for c in mcols:
            self.meter_tree.heading(c, text=mlabels[c])
            self.meter_tree.column(c, width=mwidths[c], anchor=tk.CENTER)
        self.meter_tree.column("ts", anchor=tk.W)

        mscroll = ttk.Scrollbar(mwrap, orient=tk.VERTICAL, command=self.meter_tree.yview)
        self.meter_tree.configure(yscrollcommand=mscroll.set)
        self.meter_tree.grid(row=0, column=0, sticky="nsew")
        mscroll.grid(row=0, column=1, sticky="ns")
        mwrap.grid_columnconfigure(0, weight=1)
        mwrap.grid_rowconfigure(0, weight=1)
        self._attach_tooltip(
            self.meter_tree,
            "選定 CP 的 meter_history 最近筆數（UTC 時間）。\n"
            "有活躍交易時較高頻刷新；無交易時降頻。不經 snapshot 以免拖慢主表。",
        )
        log_frame = ttk.LabelFrame(ui, text="OCPP Log", padding=8)
        log_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

        export_row = ttk.Frame(log_frame)
        export_row.pack(fill=tk.X, pady=(0, 6))
        lbl_export = ttk.Label(export_row, text="Export range")
        lbl_export.pack(side=tk.LEFT)
        self._attach_tooltip(
            lbl_export,
            "匯出時間區間（閉區間）：ISO8601，例如 2026-05-08T14:30:00 或 2026-05-08T14:30:00Z。\n"
            "未標時區的輸入視為 UTC。\n"
            "用於篩選「結構化 OCPP 日誌緩衝」與「Meter history」兩種 TXT。",
        )
        ds, de = _default_export_range_strings()
        self.export_start_var = tk.StringVar(value=ds)
        self.export_end_var = tk.StringVar(value=de)
        ttk.Label(export_row, text="from").pack(side=tk.LEFT, padx=(8, 2))
        ex_start_e = ttk.Entry(export_row, textvariable=self.export_start_var, width=24)
        ex_start_e.pack(side=tk.LEFT, padx=2)
        self._attach_tooltip(ex_start_e, "區間起點（含）。須為可解析的 ISO8601；無時區則當作 UTC。")
        ttk.Label(export_row, text="to").pack(side=tk.LEFT, padx=(4, 2))
        ex_end_e = ttk.Entry(export_row, textvariable=self.export_end_var, width=24)
        ex_end_e.pack(side=tk.LEFT, padx=2)
        self._attach_tooltip(ex_end_e, "區間終點（含）。結束時間不可早於開始時間。")
        b_ex_log = ttk.Button(
            export_row, text="Export OCPP log (.txt)", command=self._export_ocpp_log
        )
        b_ex_log.pack(side=tk.LEFT, padx=(12, 4))
        self._attach_tooltip(b_ex_log, "將緩衝區內、時間落在區間內的 OCPP／指令日誌行寫成單一 UTF-8 文字檔。")
        b_ex_meter = ttk.Button(
            export_row, text="Export Meter history (.txt)", command=self._export_meter_history
        )
        b_ex_meter.pack(side=tk.LEFT, padx=4)
        self._attach_tooltip(
            b_ex_meter,
            "匯出「目前選定 CP」在區間內的 meter_history；每行一筆（TS 與數值欄，tab 分隔）。\n"
            "需先在列表選取 CP。",
        )

        log_inner = ttk.Frame(log_frame)
        log_inner.pack(fill=tk.BOTH, expand=True)
        self.log_text = tk.Text(
            log_inner,
            height=18,
            font=("Consolas", 9),
            state=tk.DISABLED,
            wrap=tk.NONE,
            undo=False,
        )
        log_scroll_y = ttk.Scrollbar(log_inner, orient=tk.VERTICAL, command=self.log_text.yview)
        log_scroll_x = ttk.Scrollbar(log_inner, orient=tk.HORIZONTAL, command=self.log_text.xview)
        self.log_text.configure(
            yscrollcommand=log_scroll_y.set,
            xscrollcommand=log_scroll_x.set,
        )
        self.log_text.grid(row=0, column=0, sticky="nsew")
        self._attach_tooltip(
            self.log_text,
            "OCPP 收發與本機指令結果的唯讀日誌。\n"
            "每行開頭為 UTC ISO8601（Z）前綴，利於排序與依區間匯出。",
        )
        log_scroll_y.grid(row=0, column=1, sticky="ns")
        log_scroll_x.grid(row=1, column=0, sticky="ew")
        log_inner.grid_rowconfigure(0, weight=1)
        log_inner.grid_columnconfigure(0, weight=1)

        btn_row = ttk.Frame(log_frame)
        btn_row.pack(fill=tk.X, pady=(4, 0))
        b_clear = ttk.Button(btn_row, text="Clear Log", command=self._clear_log)
        b_clear.pack(side=tk.RIGHT)
        self._attach_tooltip(b_clear, "清空畫面上的 OCPP 日誌與內部匯用緩衝（deque）；不影響 registry 或充電樁。")

        self.root.after_idle(self._sync_canvas_scroll)

    # ------------------------------------------------------------------
    # 事件處理
    # ------------------------------------------------------------------

    def _on_select_cp(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            self.selected_cp = None
            self.selected_label.config(text="(none)", foreground="gray")
            self._cancel_meter_after()
            self.root.after(0, self._refresh_meter_table)
            return
        values = self.tree.item(sel[0], "values")
        self.selected_cp = values[0]  # cp_id
        self.selected_label.config(text=self.selected_cp, foreground="black")

        # 自動填入當前 transaction_id
        tx_id_col = values[4]  # "tx_id" column
        if tx_id_col and tx_id_col != "-":
            self.tx_id_var.set(tx_id_col)
            self.tx_id_hint.config(text="← auto-filled from registry")
        else:
            self.tx_id_var.set("")
            self.tx_id_hint.config(text="← no active transaction")

        self._cancel_meter_after()
        self.root.after(0, self._refresh_meter_table)

    def _do_remote_start(self) -> None:
        cp = self._require_cp()
        if not cp:
            return
        id_tag = self.id_tag_var.get().strip()
        if not id_tag:
            messagebox.showwarning("Missing ID Tag", "Please enter an ID Tag first.")
            return
        connector_str = self.connector_var.get().strip()
        connector_id = int(connector_str) if connector_str else None

        self._dispatch(
            commands.remote_start(self.reg, cp, id_tag, connector_id),
            f"Sending RemoteStart to {cp}..."
        )

    def _do_remote_stop(self) -> None:
        cp = self._require_cp()
        if not cp:
            return
        tx_str = self.tx_id_var.get().strip()
        if not tx_str:
            messagebox.showwarning(
                "Missing Transaction ID",
                "No active transaction ID found. Select a CP with an active transaction."
            )
            return
        try:
            tx_id = int(tx_str)
        except ValueError:
            messagebox.showerror("Invalid ID", f"Transaction ID must be an integer, got: {tx_str!r}")
            return

        self._dispatch(
            commands.remote_stop(self.reg, cp, tx_id),
            f"Sending RemoteStop (txId={tx_id}) to {cp}..."
        )

    def _do_reset(self, reset_type: str) -> None:
        cp = self._require_cp()
        if not cp:
            return
        if not messagebox.askyesno("Confirm Reset", f"Reset {cp} ({reset_type})?"):
            return
        self._dispatch(
            commands.reset(self.reg, cp, reset_type),
            f"Sending Reset({reset_type}) to {cp}..."
        )

    def _do_clear_cache(self) -> None:
        cp = self._require_cp()
        if not cp:
            return
        self._dispatch(commands.clear_cache(self.reg, cp), f"Sending ClearCache to {cp}...")

    def _do_get_config(self) -> None:
        cp = self._require_cp()
        if not cp:
            return
        key = self.config_key_var.get().strip()
        keys = [key] if key else None
        self._dispatch(commands.get_configuration(self.reg, cp, keys), f"Sending GetConfiguration to {cp}...")

    def _do_change_config(self) -> None:
        cp = self._require_cp()
        if not cp:
            return
        key = self.config_key_var.get().strip()
        value = self.config_val_var.get().strip()
        if not key:
            messagebox.showwarning("Missing Key", "Please enter a Config Key.")
            return
        if not value:
            messagebox.showwarning("Missing Value", "Please enter a Config Value.")
            return
        self._dispatch(
            commands.change_configuration(self.reg, cp, key, value),
            f"Sending ChangeConfiguration({key}={value}) to {cp}..."
        )

    def _do_unlock_connector(self) -> None:
        cp = self._require_cp()
        if not cp:
            return
        connector_str = self.connector_var.get().strip()
        connector_id = int(connector_str) if connector_str else 1
        self._dispatch(
            commands.unlock_connector(self.reg, cp, connector_id),
            f"Sending UnlockConnector(connector={connector_id}) to {cp}..."
        )

    def _do_change_availability(self) -> None:
        cp = self._require_cp()
        if not cp:
            return
        connector_str = self.connector_var.get().strip()
        connector_id = int(connector_str) if connector_str else 0
        avail = self.availability_var.get()
        self._dispatch(
            commands.change_availability(self.reg, cp, connector_id, avail),
            f"Sending ChangeAvailability(connector={connector_id}, {avail}) to {cp}..."
        )

    def _do_apply_smart_max_amps(self) -> None:
        cp = self._require_cp()
        if not cp:
            return
        raw = self.smart_amps_var.get().strip()
        try:
            amps = float(raw)
        except ValueError:
            messagebox.showerror("Smart charging", f"Invalid max current: {raw!r}")
            return
        if amps <= 0:
            messagebox.showerror("Smart charging", "Max current (A) must be positive.")
            return
        connector_str = self.connector_var.get().strip()
        try:
            connector_id = int(connector_str) if connector_str else 1
        except ValueError:
            messagebox.showerror("Smart charging", "Invalid connector number.")
            return
        self._dispatch(
            commands.set_smart_charging_max_amps(self.reg, cp, connector_id, amps),
            f"Sending SetChargingProfile (max {amps} A, connector={connector_id}) to {cp}...",
        )

    def _do_apply_smart_max_kw(self) -> None:
        cp = self._require_cp()
        if not cp:
            return
        raw = self.smart_kw_var.get().strip()
        try:
            kw = float(raw)
        except ValueError:
            messagebox.showerror("Smart charging", f"Invalid max power: {raw!r}")
            return
        if kw <= 0:
            messagebox.showerror("Smart charging", "Max power (kW) must be positive.")
            return
        connector_str = self.connector_var.get().strip()
        try:
            connector_id = int(connector_str) if connector_str else 1
        except ValueError:
            messagebox.showerror("Smart charging", "Invalid connector number.")
            return
        self._dispatch(
            commands.set_smart_charging_max_kw(self.reg, cp, connector_id, kw),
            f"Sending SetChargingProfile (max {kw} kW, connector={connector_id}) to {cp}...",
        )

    # ------------------------------------------------------------------
    # GUI 工具方法
    # ------------------------------------------------------------------

    def _require_cp(self) -> Optional[str]:
        if not self.selected_cp:
            messagebox.showwarning("No CP Selected", "Please select a Charge Point first.")
            return None
        return self.selected_cp

    def _dispatch(self, coro, pending_msg: str = "") -> None:
        """bridge: GUI → asyncio。唯一合法的指令發送路徑。"""
        if pending_msg:
            self._append_log_structured(utc_iso_z_millis(), pending_msg)

        future = asyncio.run_coroutine_threadsafe(coro, self.loop)

        def _on_done(fut):
            # 回到主執行緒更新 UI
            self.root.after(0, self._handle_result, fut)

        future.add_done_callback(_on_done)

    def _handle_result(self, fut) -> None:
        """在主執行緒處理 asyncio future 結果（時間戳 = 結果送達 GUI 的當下 UTC）。"""
        done_at = datetime.now(timezone.utc)
        iso_ts = utc_iso_z_millis(done_at)
        try:
            result = fut.result()
            self._append_log_structured(iso_ts, f"[OK] {result}")
            self._maybe_update_smart_profile_from_result(result)
        except commands.CommandError as exc:
            self._append_log_structured(iso_ts, f"[ERR] CommandError: {exc}")
        except Exception as exc:
            self._append_log_structured(iso_ts, f"[ERR] Error: {exc}")

    def _maybe_update_smart_profile_from_result(self, result: object) -> None:
        """若指令回傳含 composite 段，更新 Smart charging 區唯讀文字。"""
        if not isinstance(result, str):
            return
        sep = commands.SMART_CHARGE_COMPOSITE_SEPARATOR
        if sep not in result:
            return
        composite = result.split(sep, 1)[1].strip()
        tw = self._smart_profile_text
        tw.config(state=tk.NORMAL)
        tw.delete("1.0", tk.END)
        if composite:
            tw.insert(tk.END, composite)
        tw.config(state=tk.DISABLED)

    def _push_log_line(self, dt: datetime, line: str) -> None:
        """寫入結構化緩衝與 ScrolledText。"""
        self._log_entries.append((dt.astimezone(timezone.utc), line))
        self.log_text.config(state=tk.NORMAL)
        self.log_text.insert(tk.END, line + "\n")
        self.log_text.see(tk.END)
        self.log_text.config(state=tk.DISABLED)

    def _append_log_structured(self, iso_ts: str, display_line: str) -> None:
        """單一入口：ISO8601（建議 Z）前綴 + 本文，寫入 UI 與匯出緩衝。"""
        body = " ".join(display_line.replace("\r", " ").replace("\n", " ").split())
        full = f"{iso_ts.strip()} {body}".strip()
        parsed = _parse_leading_iso_log_line(full)
        if parsed is None:
            parsed = _parse_leading_iso_log_line(format_ocpp_log_line(body))
        assert parsed is not None
        dt, line = parsed
        self._push_log_line(dt, line)

    def _append_log(self, msg: str) -> None:
        """向 log 區追加一行（只能在主執行緒呼叫）。無時間前綴時自動加 UTC ISO。"""
        s = msg.strip()
        parsed = _parse_leading_iso_log_line(s)
        if parsed is None:
            s = format_ocpp_log_line(s)
            parsed = _parse_leading_iso_log_line(s)
        if parsed is None:
            s = format_ocpp_log_line(repr(msg)[:2000])
            parsed = _parse_leading_iso_log_line(s)
        dt, line = parsed
        self._push_log_line(dt, line)

    def _clear_log(self) -> None:
        self._log_entries.clear()
        self.log_text.config(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.config(state=tk.DISABLED)

    def _cancel_meter_after(self) -> None:
        if self._meter_after_id is not None:
            try:
                self.root.after_cancel(self._meter_after_id)
            except tk.TclError:
                pass
            self._meter_after_id = None

    def _refresh_meter_table(self) -> None:
        """依選定 CP 刷新 Meter TreeView；有活躍交易時較高頻自排程。"""
        self._meter_after_id = None
        if self._closing:
            return

        for iid in self.meter_tree.get_children():
            self.meter_tree.delete(iid)

        cp = self.selected_cp
        active_tx = False
        if cp:
            st = self.reg.get(cp)
            if st is not None and st.active_transaction_id() is not None:
                active_tx = True
            hist = self.reg.get_meter_history(cp)
            tail = hist[-150:] if len(hist) > 150 else hist

            def _gv(val: Optional[float], fmt: str) -> str:
                return "" if val is None else format(val, fmt)

            for r in tail:
                ts_disp = (
                    r.timestamp.astimezone(timezone.utc)
                    .isoformat(timespec="milliseconds")
                    .replace("+00:00", "Z")
                )
                self.meter_tree.insert(
                    "",
                    tk.END,
                    values=(
                        ts_disp,
                        _gv(r.voltage, ".1f"),
                        _gv(r.current, ".2f"),
                        _gv(r.power_kw, ".2f"),
                        _gv(r.energy_wh, ".1f"),
                        _gv(r.soc, ".0f"),
                    ),
                )

        delay_ms = 500 if (cp and active_tx) else 2000
        self._meter_after_id = self.root.after(delay_ms, self._refresh_meter_table)

    def _read_export_range(self) -> Tuple[datetime, datetime]:
        lo = _parse_export_bound(self.export_start_var.get())
        hi = _parse_export_bound(self.export_end_var.get())
        if hi < lo:
            raise ValueError("結束時間早於開始時間。")
        return lo, hi

    def _export_ocpp_log(self) -> None:
        try:
            lo, hi = self._read_export_range()
        except ValueError as exc:
            messagebox.showerror("Export OCPP log", str(exc))
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".txt",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
            title="Export OCPP log",
        )
        if not path:
            return
        lines = [ln for dt, ln in self._log_entries if lo <= dt <= hi]
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write("\n".join(lines))
                if lines:
                    f.write("\n")
        except OSError as exc:
            messagebox.showerror("Export OCPP log", str(exc))

    def _export_meter_history(self) -> None:
        cp = self._require_cp()
        if not cp:
            return
        try:
            lo, hi = self._read_export_range()
        except ValueError as exc:
            messagebox.showerror("Export Meter history", str(exc))
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".txt",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
            title="Export Meter history",
        )
        if not path:
            return
        readings = self.reg.get_meter_history(cp, lo, hi)
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                for r in readings:
                    f.write(r.to_export_line() + "\n")
        except OSError as exc:
            messagebox.showerror("Export Meter history", str(exc))

    def _poll_log_queue(self) -> None:
        """每 100ms 消費一批 log，寫入 UI。"""
        while True:
            try:
                msg = self.log_q.get_nowait()
                if self._closing:
                    break
                self._append_log(msg)
            except queue.Empty:
                break
        if not self._closing:
            self.root.after(100, self._poll_log_queue)

    def _refresh_cp_list(self) -> None:
        """每 2 秒從 registry snapshot 更新 TreeView。"""
        snapshot = self.reg.snapshot()
        current_sel = self.selected_cp

        self.tree.delete(*self.tree.get_children())
        for cp_id, info in snapshot.items():
            online_mark = "●" if info["online"] else "○"
            tx_id = info["active_transaction_id"] or "-"
            self.tree.insert(
                "", tk.END,
                iid=cp_id,
                values=(
                    cp_id,
                    info["vendor"],
                    info["model"],
                    online_mark,
                    tx_id,
                    info["last_seen"],
                    info["last_heartbeat"],
                ),
            )

        # 還原選取狀態
        if current_sel and current_sel in snapshot:
            self.tree.selection_set(current_sel)
            tx_id = snapshot[current_sel]["active_transaction_id"]
            if tx_id and str(tx_id) != self.tx_id_var.get():
                self.tx_id_var.set(str(tx_id))
                self.tx_id_hint.config(text="<- auto-filled from registry")
            self._update_charging_info(snapshot[current_sel])
        else:
            self._clear_charging_info()

        self.root.after(2000, self._refresh_cp_list)

    def _update_charging_info(self, info: dict) -> None:
        """從 snapshot 更新 Charging Information 面板（主執行緒）。"""
        online = info.get("online", False)
        self._info_vars["conn_status"].set("Connected" if online else "Disconnected")

        # 充電狀態：取 connector 1 的 status（最常見），若無則取全域
        chg_status = "--"
        meter = {}
        connectors = info.get("connectors", {})
        # 優先用有 active transaction 的 connector
        for c in connectors.values():
            if c.get("transaction_id"):
                chg_status = c.get("status", "--")
                meter = c.get("meter", {})
                break
        # fallback：任何 connector 1
        if chg_status == "--" and "1" in connectors:
            chg_status = connectors["1"].get("status", "--")
            meter = connectors["1"].get("meter", {})

        self._info_vars["chg_status"].set(chg_status)

        def _fmt(val, unit, decimals=1):
            return f"{val:.{decimals}f} {unit}" if val is not None else "--"

        self._info_vars["voltage"].set(_fmt(meter.get("voltage"), "V", 1))
        self._info_vars["current"].set(_fmt(meter.get("current"), "A", 1))
        self._info_vars["power"].set(_fmt(meter.get("power_kw"), "kW", 2))
        self._info_vars["energy"].set(_fmt(meter.get("energy_wh"), "Wh", 1))
        soc = meter.get("soc")
        self._info_vars["soc"].set(f"{soc:.0f} %" if soc is not None else "--")

        ts = meter.get("updated_at")
        self._meter_ts_var.set(f"Last MeterValues: {ts}" if ts else "")

    def _clear_charging_info(self) -> None:
        """清空 Charging Information 面板。"""
        for var in self._info_vars.values():
            var.set("--")
        self._meter_ts_var.set("")

    # ------------------------------------------------------------------
    # 乾淨關閉
    # ------------------------------------------------------------------

    def _on_close(self) -> None:
        """關閉視窗時：先關 OCPP server，再停 asyncio loop，再結束 tkinter。"""
        self._closing = True
        self._cancel_meter_after()
        self._append_log_structured(utc_iso_z_millis(), "Shutting down...")

        async def _shutdown():
            if self._ws_server is not None:
                self._ws_server.close()
                await self._ws_server.wait_closed()

        # 等 server 關閉後，停止 asyncio loop，然後銷毀視窗
        def _after_shutdown(fut):
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.root.after(0, self.root.destroy)

        asyncio.run_coroutine_threadsafe(_shutdown(), self.loop).add_done_callback(
            _after_shutdown
        )
