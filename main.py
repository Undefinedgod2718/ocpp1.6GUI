"""main.py — OCPP 1.6 本地測試 CSMS 入口點

執行緒架構：
  主執行緒  → tkinter mainloop（GUI）
  背景執行緒 → asyncio loop（OCPP WebSocket server + 指令執行）

跨執行緒通信：
  asyncio → GUI：queue.Queue（log_q），GUI 用 root.after 輪詢
  GUI → asyncio：asyncio.run_coroutine_threadsafe(coro, loop)
"""

import asyncio
import logging
import queue
import threading
import tkinter as tk

from csms.registry import registry
from csms.server import start_server
from gui.app import App

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

OCPP_HOST = "0.0.0.0"
OCPP_PORT = 9002


def main() -> None:
    # --- 1. 建立 asyncio 背景 loop ---
    loop = asyncio.new_event_loop()
    log_q: queue.Queue = queue.Queue()

    def run_loop():
        asyncio.set_event_loop(loop)
        loop.run_forever()

    bg_thread = threading.Thread(target=run_loop, daemon=True, name="asyncio-bg")
    bg_thread.start()

    # --- 2. 啟動 OCPP WebSocket server ---
    server_future = asyncio.run_coroutine_threadsafe(
        start_server(registry, log_q, host=OCPP_HOST, port=OCPP_PORT),
        loop,
    )
    # 等待 server 啟動（最多 5 秒），取得 server 物件
    try:
        ws_server = server_future.result(timeout=5)
    except Exception as exc:
        print(f"[ERROR] Failed to start OCPP server: {exc}")
        loop.call_soon_threadsafe(loop.stop)
        raise

    # --- 3. 啟動 tkinter GUI ---
    root = tk.Tk()
    app = App(root, loop, registry, log_q)
    app.set_server(ws_server)  # 注入 server，供乾淨關閉使用

    # 讓 registry 狀態改變時立即刷新 CP 列表（可選：補充輪詢以外的通知機制）
    # registry.on_changed = lambda: root.after(0, app._refresh_cp_list)

    root.mainloop()

    # --- 4. mainloop 結束後確保 loop 已停（防呆）---
    if loop.is_running():
        loop.call_soon_threadsafe(loop.stop)
    bg_thread.join(timeout=3)


if __name__ == "__main__":
    main()
