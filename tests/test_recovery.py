"""连接恢复和断点续传的联合回归。只使用回环地址与模拟网卡。"""

import http.client
import http.server
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from fake_camera import FakeCamera
from go3s_network import Hotspot
from go3s_session import Camera, RecoveryFailed
from go3s_transfer import has_partial


class MediaServer(http.server.BaseHTTPRequestHandler):
    content = bytes(range(256)) * 4000
    cut = 175003

    def do_GET(self):
        span = self.headers.get("Range")
        self.server.requests.append((self.path, span, self.headers.get("If-Range")))
        start = int(span[6:-1]) if span else 0
        self.send_response(206 if span else 200)
        if span:
            self.send_header("Content-Range", f"bytes {start}-{len(self.content)-1}/{len(self.content)}")
        self.send_header("Content-Length", str(len(self.content)-start))
        self.send_header("ETag", '"file-1"')
        self.end_headers()
        if len(self.server.requests) == 1:
            self.wfile.write(self.content[:self.cut])
            self.server.drop_control()
            return
        self.wfile.write(self.content[start:])

    def log_message(self, *args):
        pass


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.device = self.stack.enter_context(FakeCamera())
        self.log = []
        self.client = Camera("127.0.0.1", self.device.port, self.log.append)
        self.client.RETRY_DELAYS = (0.01, 0.02)
        self.client.DOWNLOAD_DELAYS = (0.05,)
        self.stack.callback(self.client.close)
        self.client.open()
        self.cancel = threading.Event()
        self.server = self.stack.enter_context(http.server.HTTPServer(("127.0.0.1", 0), MediaServer))
        self.server.requests = []
        self.server.drop_control = self.device.drop
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.stack.callback(self.server.shutdown)
        self.stack.enter_context(patch("go3s_transfer.HTTPConnection",
                                       lambda host, timeout: http.client.HTTPConnection(
                                           host, self.server.server_port, timeout=timeout)))

    def test_both_connections_drop_in_transfer(self):
        self.client.capture("photo")
        first, second = self.device.files[:2]
        result = self.client.transfer([first, second], self.folder, self.cancel, lambda *_: None)
        self.assertIn("已保存 2 项", result)
        self.assertEqual(self.server.requests, [(first, None, None), (first, "bytes=175003-", '"file-1"'),
                                                (second, None, None)])
        self.assertEqual(self.device.commands.count(39), 2)
        self.assertEqual(self.device.commands[-1], 118)
        self.assertEqual(self.device.commands.count(3), 1)
        for path in (first, second):
            self.assertEqual((self.folder / Path(path).name).read_bytes(), MediaServer.content)
        self.assertEqual(len(list(self.folder.iterdir())), 2)

    def test_http_only_retry_reuses_control_link(self):
        self.server.drop_control = lambda: None
        result = self.client.transfer(self.device.files[:1], self.folder, self.cancel, lambda *_: None)
        self.assertIn("已保存 1 项", result)
        self.assertEqual(self.device.commands.count(39), 1)
        self.assertEqual(self.server.requests[-1][1], "bytes=175003-")

    def test_paused_during_backoff_then_resumed_in_new_session(self):
        remote = self.device.files[0]
        self.client.notice = lambda _: self.cancel.set()
        result = self.client.transfer([remote], self.folder, self.cancel, lambda *_: None)
        self.assertIn("已暂停", result)
        self.client.close()
        self.assertTrue(has_partial("127.0.0.1", remote, self.folder))
        new = Camera("127.0.0.1", self.device.port, self.log.append)
        self.stack.callback(new.close)
        new.open()
        result = new.transfer([remote], self.folder, threading.Event(), lambda *_: None)
        self.assertIn("已保存 1 项", result)
        self.assertEqual(self.server.requests[-1][1], "bytes=175003-")
        self.assertEqual((self.folder / Path(remote).name).read_bytes(), MediaServer.content)

    def test_retry_past_initial_delays_until_stopped(self):
        self.client.hotspot = Hotspot("Wi-Fi", "GO 3S ABC.OSC", "GO 3S ABC.OSC")

        def unavailable(cancel, *_):
            if restore.call_count == 9:
                cancel.set()
            return False

        with patch.object(Hotspot, "diagnosis", return_value="模拟断网"), \
                patch.object(Hotspot, "restore", side_effect=unavailable) as restore:
            with self.assertRaisesRegex(RecoveryFailed, "已停止"):
                self.client.recover(self.cancel)
            self.assertEqual(restore.call_count, 9)
            with self.assertRaisesRegex(RecoveryFailed, "已停止"):
                self.client.recover(self.cancel)
            self.assertEqual(restore.call_count, 9)
        self.assertFalse(self.client.alive())
        self.assertFalse(self.client.recovering.is_set())

    def test_disabled_recovery_stops_without_reconnecting(self):
        self.client.auto_reconnect = False
        with self.assertRaisesRegex(RecoveryFailed, "已保留断点"):
            self.client.transfer(self.device.files[:1], self.folder, self.cancel, lambda *_: None)
        self.assertEqual(self.device.commands.count(39), 1)
        self.assertEqual(len(self.server.requests), 1)
        self.assertTrue(has_partial("127.0.0.1", self.device.files[0], self.folder))

    def test_export_drops_again_after_recovery(self):
        self.client.close()
        with patch.object(self.client, "export", side_effect=[ConnectionResetError(), None]) as export:
            self.client._prepare(self.cancel)
        self.assertEqual(export.call_count, 2)
        self.assertEqual(self.device.commands.count(39), 3)
        self.assertTrue(self.client.alive())


class NetworkTests(unittest.TestCase):
    @patch("go3s_network.os.name", "nt")
    @patch("go3s_network._wlan")
    def test_restore_only_specific_saved_profile(self, wlan):
        saved = "  Name : Wi-Fi 2\n State : connected\n SSID : GO 3S ABC.OSC\n BSSID : 00:00\n Profile : Retro"
        idle = "  名称 : Wi-Fi 2\n 状态 : 已断开连接"
        wlan.return_value = saved
        profile = Hotspot.current()
        self.assertEqual(profile, Hotspot("Wi-Fi 2", "GO 3S ABC.OSC", "Retro"))
        wlan.return_value = saved.replace("GO 3S ABC.OSC", "AnotherNetwork")
        self.assertFalse(profile.restore(threading.Event(), lambda _: None, False))
        self.assertTrue(all(c.args[0] == "show" for c in wlan.call_args_list))
        wlan.side_effect = [idle, "SSID 1 : GO 3S ABC.OSC", "ok", saved]
        self.assertTrue(profile.restore(threading.Event(), lambda _: None, False))
        self.assertEqual(wlan.call_args_list[-2].args, ("connect", "name=Retro",
                                                       "ssid=GO 3S ABC.OSC", "interface=Wi-Fi 2"))
