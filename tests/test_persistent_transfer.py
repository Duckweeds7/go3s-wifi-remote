"""持续恢复回归。控制链路走回环 TCP，HTTP 使用内存字节流，网卡状态全部模拟。"""

import io
import socket
import tempfile
import threading
import unittest
from contextlib import ExitStack
from email.parser import BytesHeaderParser
from pathlib import Path
from unittest.mock import Mock, patch

import go3s_wifi_remote as api
from fake_camera import FakeCamera
from go3s_network import Hotspot
from go3s_session import Camera
from go3s_transfer import has_partial


class PersistentTransferTests(unittest.TestCase):
    CUT = 65_539
    HOST = "127.0.0.1"

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.device = stack.enter_context(FakeCamera())
        self.reply = stack.enter_context(patch.object(self.device, "reply", wraps=self.device.reply))
        self.video, self.photo = self.device.files[1], self.device.files[0]
        self.media = {self.video: bytes(range(251)) * 3000, self.photo: b"still" * 8000}
        self.requests = []
        self.exports = 0
        self.cuts = 1
        self.drop_control = True
        self.pause_on_wait = None
        self.cancel = threading.Event()
        self.waits = []
        self.cancel.wait = self._wait

        # 实际 HTTPConnection 仍负责构造请求、解析响应及处理截断。
        self.connect = socket.create_connection
        stack.enter_context(patch("socket.create_connection", self._connect))
        stack.enter_context(patch("go3s_wifi_remote._netsh", side_effect=AssertionError))
        stack.enter_context(patch("go3s_network._wlan", self._wlan))
        self.client = Camera(self.HOST, self.device.port, lambda _: None)
        stack.callback(self.client.close)
        self.client.RETRY_DELAYS = (1, 2, 4)
        self.client.DOWNLOAD_DELAYS = (3, 5)
        self.client.open()
        hotspot = Hotspot("Wi-Fi 2", "GO 3S LOOP.OSC", "Retro")
        self.client.hotspot = hotspot
        self.restore = stack.enter_context(patch.object(Hotspot, "restore", wraps=hotspot.restore))

    def _wait(self, delay):
        # 仅跳过业务退避，不改变 TCP 线程、协议应答及测试超时的真实时钟。
        self.waits.append(delay)
        self.assertLessEqual(len(self.waits), 24, "重试未按预期结束")
        if self.pause_on_wait == len(self.waits):
            self.cancel.set()
        return self.cancel.is_set()

    def _wlan(self, *args):
        if args == ("show", "interfaces"):
            if self.restore.call_count >= 9:
                return "Name : Wi-Fi 2\nState : connected\nSSID : GO 3S LOOP.OSC\nProfile : Retro"
            return "Name : Wi-Fi 2\nState : disconnected"
        if args[:2] == ("show", "networks"):
            return "SSID 1 : GO 3S OTHER.OSC"
        self.fail(f"不应连接其他热点或执行额外网卡操作：{args}")

    def _connect(self, address, *args, **kwargs):
        if address == (self.HOST, self.device.port):
            return self.connect(address, timeout=2)
        self.assertEqual(address, (self.HOST, 80))
        sock = Mock()
        sock.makefile.side_effect = lambda _: self._http(sock.sendall.call_args.args[0])
        return sock

    def _http(self, raw):
        line, headers = raw.split(b"\r\n", 1)
        path = line.split()[1].decode("ascii")
        request = BytesHeaderParser().parsebytes(headers)
        span = request.get("Range")
        self.requests.append((path, span, request.get("If-Range")))
        self.assertTrue(self.client.alive())
        self.assertEqual(self.reply.call_args.args, (api.CMD_SET_ACCESS_CAMERA_FILE_STATE, b"\x08\x02"))
        if path == self.video:
            exports = self.device.commands.count(api.CMD_SET_ACCESS_CAMERA_FILE_STATE)
            self.assertGreater(exports, self.exports, "每次断点重试前都应重新开启 EXPORT")
            self.exports = exports
        data = self.media[path]
        start = int(span[6:-1]) if span else 0
        head = "HTTP/1.1 200 OK\r\n"
        if span:
            head = (f"HTTP/1.1 206 Partial Content\r\n"
                    f"Content-Range: bytes {start}-{len(data)-1}/{len(data)}\r\n")
        head += f'ETag: "original"\r\nContent-Length: {len(data)-start}\r\n\r\n'
        body = data[start:]
        if self.cuts and path == self.video:
            self.cuts -= 1
            body = body[:self.CUT]
            if self.drop_control:
                self.device.drop()
                self.client.link._recv_thread.join(timeout=2)
                self.assertFalse(self.client.alive(), "控制会话未断开")
        return io.BytesIO(head.encode("ascii") + body)

    def transfer(self):
        deadline = threading.Timer(8, self.cancel.set)
        deadline.daemon = True
        deadline.start()
        self.progress = Mock()
        try:
            return self.client.transfer(list(self.media), self.folder, self.cancel, self.progress)
        finally:
            deadline.cancel()
            deadline.join(timeout=1)

    def assert_completed(self, result, cuts):
        self.assertIn("已保存 2 项", result)
        self.assertFalse(self.cancel.is_set())
        self.assertFalse(self.client.recovering.is_set())
        expected = [(self.video, None, None)]
        expected.extend((self.video, f"bytes={n*self.CUT}-", '"original"')
                        for n in range(1, cuts + 1))
        expected.append((self.photo, None, None))
        self.assertEqual(self.requests, expected)
        self.assertEqual(self.progress.call_args.args[1], 1)
        self.assertEqual({p.name: p.read_bytes() for p in self.folder.iterdir()},
                         {Path(name).name: data for name, data in self.media.items()})

    def test_hotspot_returns_after_eight_missing_rounds(self):
        self.client.capture("photo")
        self.assert_completed(self.transfer(), cuts=1)
        self.assertEqual(self.restore.call_count, 9)
        self.assertEqual(self.waits, [3, 1, 2] + [4] * 7)
        commands = self.device.commands
        self.assertEqual(commands.count(api.CMD_CHECK_AUTHORIZATION), 2)
        self.assertEqual(commands.count(api.CMD_TAKE_PICTURE), 1)
        self.assertNotIn(api.CMD_START_CAPTURE, commands)
        self.assertNotIn(api.CMD_STOP_CAPTURE, commands)

    def test_six_http_interruptions_keep_the_same_session_and_queue(self):
        self.drop_control = False
        self.cuts = 6
        self.assert_completed(self.transfer(), cuts=6)
        self.assertEqual(self.waits, [3] + [5] * 5)
        self.restore.assert_not_called()
        self.assertEqual(self.device.commands.count(api.CMD_CHECK_AUTHORIZATION), 1)

    def test_pause_while_waiting_for_hotspot_preserves_only_the_partial(self):
        self.pause_on_wait = 9  # 首次 HTTP 退避加第八次热点等待。
        self.assertIn("已暂停", self.transfer())
        self.assertTrue(self.cancel.is_set())
        self.assertFalse(self.client.recovering.is_set())
        self.assertEqual(self.restore.call_count, 7)
        self.assertEqual(self.requests, [(self.video, None, None)])
        self.assertTrue(has_partial(self.HOST, self.video, self.folder))
        self.assertEqual(next(self.folder.glob("*.part")).read_bytes(), self.media[self.video][:self.CUT])
        self.assertFalse(any((self.folder / Path(name).name).exists() for name in self.media))
