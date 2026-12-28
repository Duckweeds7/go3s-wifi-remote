"""通过实际 Tk 控件验证窗口操作，控制与下载都只用本机回环。"""

import gc
import http.client
import http.server
import tempfile
import threading
import time
import tkinter as tk
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from fake_camera import FakeCamera
from go3s_gui import RemoteWindow
from go3s_network import Hotspot
from go3s_transfer import InterruptedDownload


class Media(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append(self.path)
        content = b"test media data" * 50000
        self.send_response(200)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *args):
        pass


class WindowTests(unittest.TestCase):
    def setUp(self):
        # 在主线程回收上一轮窗口的 Tk 对象，避免网络线程触发 Tcl 终结器。
        self.addCleanup(gc.collect)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"需要桌面环境 {error}")
        self.root.withdraw()
        self.errors = []
        self.root.report_callback_exception = lambda _, err, tb: self.errors.append(err)
        self.device = self.stack.enter_context(FakeCamera())
        self.logs = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.app = RemoteWindow(self.root, log_folder=self.logs, settings_path=self.logs / "settings.json")
        self.app.folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.app.host, self.app.port = "127.0.0.1", self.device.port
        self.app.connect_btn.invoke()
        self.until(lambda: self.app.loaded)

    def tearDown(self):
        if self.app.camera:
            self.app.camera.close()
        # 只取消定时事件，回调命令由其所属控件在 destroy 时统一释放。
        for job in self.root.tk.call("after", "info"):
            self.root.tk.call("after", "cancel", job)
        self.root.destroy()
        self.assertIsNone(self.app.disk_log.handler)
        del self.app, self.root
        self.assertFalse(self.errors)

    def until(self, condition, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if condition():
                return
            time.sleep(0.02)
        self.fail(str(list(self.app.history)))

    def test_capture_record_and_disconnect(self):
        app = self.app
        self.assertEqual(len(app.visible), 3)
        app.photo_btn.invoke()
        self.until(lambda: len(app.visible) == 4)
        app.record_btn.invoke()
        self.until(lambda: app.recording is not None)
        self.assertEqual(app.photo_btn["state"], "disabled")
        self.assertEqual(app.connect_btn["state"], "disabled")
        app.record_btn.invoke()
        self.until(lambda: len(app.visible) == 5)
        self.assertFalse(self.device.recording)
        app.duration.set("5 秒")
        app.record_btn.invoke()
        self.until(lambda: app.recording is not None)
        start = app.recording
        self.until(lambda: len(app.visible) == 6)
        self.assertGreaterEqual(time.monotonic() - start, 5)
        self.assertEqual(self.device.commands.count(5), 2)
        self.app.camera.RETRY_DELAYS = (0.01, 0.05)
        self.device.drop()
        self.until(lambda: self.device.commands.count(39) == 2 and not app.busy)
        self.assertTrue(app.camera.alive())
        self.assertEqual(len(app.visible), 6)
        self.assertEqual(self.device.commands.count(5), 2)
        app.connect_btn.invoke()
        self.until(lambda: not app.camera)
        self.assertFalse(app.visible)
        self.assertEqual(app.record_btn["state"], "disabled")

    def test_drop_while_recording_never_replays_capture(self):
        app = self.app
        app.camera.RETRY_DELAYS = (0.02,)
        app.duration.set("5 秒")
        app.record_btn.invoke()
        self.until(lambda: app.recording is not None)
        self.device.drop()
        self.until(lambda: self.device.commands.count(39) == 2 and not app.busy)
        self.assertEqual(self.device.commands.count(4), 1)
        self.assertNotIn(5, self.device.commands)
        self.assertIsNone(app.stop_at)
        self.assertIsNone(app.recording)
        self.assertIn("拍摄结果未知", app.notice["text"])

    def test_stop_recovery(self):
        app = self.app
        self.device.drop()
        self.until(lambda: app.busy == "重连")
        app.connect_btn.invoke()
        self.until(lambda: not app.busy)
        self.assertIsNone(app.camera)
        self.assertEqual(self.device.commands.count(39), 1)
        self.assertIn("已停止重连", app.notice["text"])

    def test_pause_during_reconnect_leaves_queue_stopped(self):
        app = self.app
        app.camera.hotspot = Hotspot("Wi-Fi", "GO 3S LOOP.OSC", "Retro")
        app.camera.RETRY_DELAYS = (0.02, 15)
        app.camera.DOWNLOAD_DELAYS = (0.01,)

        def lose_http(*args, **kwargs):
            self.device.drop()
            app.camera.link._recv_thread.join(timeout=1)
            raise InterruptedDownload("模拟断网")

        with patch("go3s_session.download", side_effect=lose_http), \
                patch.object(Hotspot, "diagnosis", return_value="未发现原相机热点"), \
                patch.object(Hotspot, "restore", return_value=False) as restore:
            app.all_btn.invoke()
            self.until(lambda: restore.call_count and "停止重连" in app.connect_btn["text"])
            self.assertEqual(app.busy, "下载")
            self.assertEqual(app.connect_btn["state"], "normal")
            app.connect_btn.invoke()
            self.until(lambda: not app.busy, timeout=2)
            self.assertIsNone(app.camera)
            self.assertEqual(app.paused, self.device.files)
            self.assertIn("已停止重连", app.notice["text"])
            self.assertEqual(restore.call_count, 1)
            text = app.disk_log.path.read_text(encoding="utf-8")
            self.assertIn("模拟断网", text)
            self.assertIn("未发现原相机热点", text)
            self.assertIn("已停止重连", text)

    def test_hotspot_returns_while_window_keeps_download_queue(self):
        app = self.app
        app.camera.hotspot = Hotspot("Wi-Fi", "GO 3S LOOP.OSC", "Retro")
        app.camera.RETRY_DELAYS = (0.03,)
        app.camera.DOWNLOAD_DELAYS = (0.01,)
        online = threading.Event()
        attempts = []

        def recover_wifi(cancel, notify, switch):
            if not online.is_set():
                notify("已连接其他 Wi-Fi，等待原相机热点")
                return False
            return True

        def fetch(host, path, folder, cancel, progress, **kwargs):
            attempts.append(path)
            if len(attempts) == 1:
                self.device.drop()
                app.camera.link._recv_thread.join(timeout=1)
                raise InterruptedDownload("模拟掉线")
            target = folder / Path(path).name
            target.write_bytes(b"test")
            progress(4, 4)
            return target

        with patch("go3s_session.download", side_effect=fetch), \
                patch.object(Hotspot, "diagnosis", return_value="检查原热点"), \
                patch.object(Hotspot, "restore", side_effect=recover_wifi) as restore:
            app.all_btn.invoke()
            try:
                self.until(lambda: restore.call_count >= 8 and "其他 Wi-Fi" in app.notice["text"])
                self.assertIn("重连中", app.badge["text"])
                self.assertEqual(attempts, self.device.files[:1])
                online.set()
                self.until(lambda: not app.busy)
                self.assertEqual(attempts, self.device.files[:1] + self.device.files)
                self.assertIn("已保存 3 项", app.notice["text"])
                self.assertEqual(app.paused, [])
                self.assertIn("已连接", app.badge["text"])
                self.assertIn("已重新连接相机", app.disk_log.path.read_text(encoding="utf-8"))
            finally:
                app.cancel.set()

    def test_log_window_is_bounded_and_persists_to_disk(self):
        app = self.app
        app.logs()
        app.log_box.winfo_toplevel().withdraw()
        for n in range(510):
            app.log(f"模拟第 {n} 轮重连")
        text = app.log_box.get("1.0", "end-1c")
        self.assertEqual(len(text.splitlines()), 500)
        self.assertIn("模拟第 509 轮重连", text)
        self.assertNotIn("模拟第 0 轮重连", text)
        self.assertIn("模拟第 0 轮重连", app.disk_log.path.read_text(encoding="utf-8"))

    def test_select_and_download(self):
        server = self.stack.enter_context(http.server.HTTPServer(("127.0.0.1", 0), Media))
        server.requests = []
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.stack.callback(server.shutdown)
        self.stack.enter_context(patch("go3s_transfer.HTTPConnection",
                                       lambda host, timeout: http.client.HTTPConnection(
                                           host, server.server_port, timeout=timeout)))
        app = self.app
        app.tabs["照片"].invoke()
        self.assertEqual(len(app.visible), 2)
        app.tree.selection_set("0")
        self.root.update()
        app.save_btn.invoke()
        self.until(lambda: not app.busy)
        self.assertEqual(server.requests, self.device.files[:1])
        self.assertEqual(next(app.folder.iterdir()).stat().st_size, 750000)
        app.tabs["全部"].invoke()
        app.all_btn.invoke()
        self.until(lambda: not app.busy)
        self.assertEqual(server.requests, self.device.files)
        self.assertEqual(len(list(app.folder.iterdir())), 3)
        self.assertIn("跳过 1 项", app.notice["text"])
        app.connect_btn.invoke()
        self.assertIsNone(app.camera)
