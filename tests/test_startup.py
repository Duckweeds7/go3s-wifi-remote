"""在隐藏的 Tk 窗口中验证启动搜索。仅允许 TCP 模拟器，禁止调用真实网卡。"""

import gc
import socket
import tempfile
import time
import tkinter as tk
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from fake_camera import FakeCamera
from go3s_gui import RemoteWindow
from go3s_network import Hotspot
from go3s_settings import Settings


class StartupTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.device = self.stack.enter_context(FakeCamera())
        self.temp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.path = self.temp / "settings.json"
        self.saved = Hotspot("Wi-Fi 2", "GO 3S TEST01.OSC", "Retro")
        self.errors = []
        self.app = None
        mock = self.stack.enter_context
        mock(patch.object(Path, "home", return_value=self.temp))
        mock(patch("go3s_gui.DEFAULT_HOST", "127.0.0.1"))
        mock(patch("go3s_gui.DEFAULT_PORT", self.device.port))
        mock(patch("go3s_wifi_remote.DEFAULT_HOST", "127.0.0.1"))
        mock(patch("go3s_gui.preview", return_value=None))
        mock(patch("go3s_session.Camera.RETRY_DELAYS", (0.05,)))
        self.netsh = mock(patch("subprocess.run", side_effect=AssertionError("禁止执行外部命令")))
        self.current = mock(patch.object(Hotspot, "current", return_value=self.saved))
        self.restore = mock(patch.object(Hotspot, "restore", autospec=True, return_value=False))
        connect = socket.create_connection

        def local_only(address, *args, **kwargs):
            if address != ("127.0.0.1", self.device.port):
                raise AssertionError("禁止访问模拟器之外的网络")
            return connect(address, *args, **kwargs)

        mock(patch.object(socket, "create_connection", new=local_only))
        self.addCleanup(self.close_window)

    def open_window(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"需要桌面环境 {error}")
        self.root.withdraw()
        self.root.report_callback_exception = lambda _, err, tb: self.errors.append(err)
        self.app = RemoteWindow(self.root, log_folder=self.temp, settings_path=self.path)
        self.root.update()
        return self.app

    def close_window(self):
        if self.app is None:
            return
        self.app.cancel.set()
        if self.app.camera:
            self.app.camera.close()
        for job in self.root.tk.call("after", "info"):
            self.root.tk.call("after", "cancel", job)
        self.root.destroy()
        self.app = self.root = None
        gc.collect()
        self.netsh.assert_not_called()
        self.assertFalse(self.errors)

    def until(self, condition):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if condition():
                return
            time.sleep(0.015)
        self.fail(str(list(self.app.history)))

    def change_settings(self, *labels):
        # 不映射设置对话框，也不抓取桌面的键盘或鼠标。
        make_dialog = tk.Toplevel

        def hidden(*args, **kwargs):
            dialog = make_dialog(*args, **kwargs)
            dialog.withdraw()
            return dialog

        with patch.object(make_dialog, "grab_set"), patch("go3s_gui.tk.Toplevel", new=hidden):
            self.app.settings_btn.invoke()
        dialog = next(w for w in self.root.winfo_children() if isinstance(w, make_dialog))
        controls = {w["text"]: w for w in dialog.winfo_children()[0].winfo_children()
                    if isinstance(w, (tk.Checkbutton, tk.Button))}
        for label in (*labels, "确定"):
            controls[label].invoke()
        self.root.update()

    def test_manual_connection_then_automatic_search_on_restart(self):
        app = self.open_window()
        self.assertFalse(app.busy)
        self.restore.assert_not_called()
        folder = self.temp / "相机素材"
        folder.mkdir()
        with patch("go3s_gui.filedialog.askdirectory", return_value=str(folder)):
            app.choose_btn.invoke()
        self.change_settings("允许从其他 Wi-Fi 切回原相机热点", "掉线自动重连，继续未完成的下载")
        self.assertIsNone(Settings.load(self.path).hotspot)
        app.connect_btn.invoke()
        self.until(lambda: app.loaded)
        self.assertEqual(Settings.load(self.path), Settings(folder, self.saved, True, False, True))
        self.close_window()

        self.current.reset_mock()
        self.restore.side_effect = [False, True]
        app = self.open_window()
        self.assertEqual(app.folder, folder)
        self.until(lambda: app.loaded)
        self.assertEqual(app.visible, self.device.files)
        self.assertEqual(self.device.commands.count(39), 2)
        self.assertEqual(self.restore.call_count, 2)
        for call in self.restore.call_args_list:
            self.assertEqual(call.args[0], self.saved)
            self.assertIs(call.args[3], True)
        self.current.assert_not_called()

    def test_stop_search_remains_idle(self):
        Settings(hotspot=self.saved).save(self.path)
        app = self.open_window()
        self.until(lambda: self.restore.call_count >= 2)
        self.assertIn("停止搜索", app.connect_btn["text"])
        self.assertIs(self.restore.call_args.args[3], False)
        app.connect_btn.invoke()
        self.until(lambda: not app.busy)
        count = self.restore.call_count
        deadline = time.monotonic() + 0.25
        self.until(lambda: time.monotonic() >= deadline)
        self.assertEqual(self.restore.call_count, count)
        self.assertIsNone(app.camera)
        self.assertFalse(app.busy)
        self.assertIn("已停止搜索", app.notice["text"])
        self.assertEqual(self.device.commands, [])
        self.assertEqual(Settings.load(self.path).hotspot, self.saved)

    def test_disabled_search_then_forget_camera(self):
        Settings(hotspot=self.saved, auto_connect=False).save(self.path)
        app = self.open_window()
        self.assertFalse(app.busy)
        self.assertTrue(app.find_btn.winfo_manager())
        self.change_settings("启动时自动搜索并连接上次的 GO 3S", "忘记相机")
        self.assertTrue(Settings.load(self.path).auto_connect)
        self.assertIsNone(Settings.load(self.path).hotspot)
        self.close_window()
        app = self.open_window()
        self.assertFalse(app.busy)
        self.assertFalse(app.find_btn.winfo_manager())
        self.restore.assert_not_called()
        self.current.assert_not_called()
        self.assertEqual(self.device.commands, [])
