"""窗口会话集成测试。TCP 仅连接本机模拟器，HTTP 使用内存响应。"""

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

import fake_camera
import go3s_wifi_remote as api
from go3s_session import Camera
from go3s_network import Hotspot


class SessionTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.device = stack.enter_context(fake_camera.FakeCamera())
        self.log = []
        self.camera = Camera("127.0.0.1", self.device.port, self.log.append)
        self.addCleanup(self.camera.close)

    def test_open_capture_and_disconnect(self):
        self.camera.open()
        self.assertTrue(self.camera.alive())
        self.assertEqual(self.camera.link.initial_banner, fake_camera.BANNER)
        self.assertEqual(self.device.commands, [0, 33, 39, 118, 15])
        self.camera.capture("photo")
        self.assertEqual(len(self.device.files), 4)
        self.assertTrue(self.device.files[0].endswith(".jpg"))
        self.camera.capture("start")
        self.assertTrue(self.device.recording)
        self.camera.capture("stop")
        self.assertFalse(self.device.recording)
        self.assertTrue(self.device.files[0].endswith(".mp4"))
        self.assertEqual(self.device.commands[-3:], [3, 4, 5])
        with patch.object(self.device, "reply", return_value=(500, b"")):
            with self.assertRaisesRegex(api.Go3sError, "500"):
                self.camera.capture("start")
        self.assertFalse(self.device.recording)
        self.device.drop()
        self.camera.link._recv_thread.join(timeout=2)
        self.assertFalse(self.camera.alive())

    def test_recognize_original_hotspot_after_handshake(self):
        original = Hotspot("Wi-Fi 2", "GO 3S LOOP.OSC", "Retro")
        with patch.object(api, "DEFAULT_HOST", "127.0.0.1"), \
                patch.object(Hotspot, "current", side_effect=[None, original]) as current:
            self.camera.open()
            self.assertEqual(current.call_count, 2)
            self.assertEqual(self.camera.hotspot, original)
            self.assertNotIn(original.ssid, "\n".join(self.log))

    def test_phone_occupies_session(self):
        with patch.object(fake_camera, "BANNER", bytes.fromhex("08000000b0000001")):
            with self.assertRaisesRegex(api.Go3sError, "手机"):
                self.camera.open()
        self.assertEqual(self.device.commands, [])
        self.assertIsNone(self.camera.link.sock)

    def test_rejected_status_closes_session(self):
        reply = self.device.reply

        def reject_status(code, body):
            if code == api.CMD_GET_CAPTURE_STATUS:
                return 400, b""
            return reply(code, body)

        with patch.object(self.device, "reply", reject_status):
            with self.assertRaisesRegex(api.Go3sError, "400"):
                self.camera.open()
        self.assertFalse(self.camera.alive())
        self.assertIsNone(self.camera.link.sock)

    def test_paging_filtering_and_duplicate_page(self):
        self.camera.open()
        expected = [f"/DCIM/Camera01/IMG_{i}.JPG" for i in range(201)]
        self.device.files = expected + [expected[0], "/DCIM/../x.mp4", "/DCIM/x.txt"]
        self.assertEqual(self.camera.media(), expected)
        self.assertEqual(self.device.commands[-4:], [118, 13, 13, 13])
        self.device.files = expected[:100] * 2
        with self.assertRaisesRegex(api.Go3sError, "重复"):
            self.camera.media()

    @patch("go3s_transfer.HTTPConnection")
    def test_export_before_http_and_batch_results(self, http):
        self.camera.open()
        self.device.commands.clear()
        connection = http.return_value

        def get_response():
            self.assertTrue(self.camera.alive())
            self.assertEqual(self.device.commands, [118])
            response = MagicMock()
            response.__enter__.return_value = response
            response.status = 404 if connection.request.call_count == 1 else 200
            response.getheader.side_effect = lambda k, default=None: "3" if k == "Content-Length" else default
            response.read1.side_effect = [b"jpg", b""]
            return response

        connection.getresponse.side_effect = get_response
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder)
            paths = self.device.files
            existing = dest / Path(paths[0]).name
            existing.write_bytes(b"old")
            progress = MagicMock()
            with patch.object(self.device, "reply", wraps=self.device.reply) as reply:
                result = self.camera.transfer(paths, dest, Event(), progress)
            reply.assert_called_once_with(118, b"\x08\x02")
            self.assertEqual(http.call_count, 2)
            self.assertEqual(existing.read_bytes(), b"old")
            self.assertFalse((dest / Path(paths[1]).name).exists())
            self.assertEqual((dest / Path(paths[2]).name).read_bytes(), b"jpg")
            self.assertEqual(progress.call_args.args[1], 1)
            self.assertIn("已保存 1 项，跳过 1 项，失败 1 项", result)

    @patch("go3s_transfer.HTTPConnection")
    def test_export_rejection_and_cancellation(self, http):
        self.camera.open()
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder)
            paths = self.device.files
            cancel = Event()
            with patch.object(self.device, "reply", return_value=(400, b"")):
                with self.assertRaisesRegex(api.Go3sError, "400"):
                    self.camera.transfer(paths, dest, cancel, MagicMock())
            http.assert_not_called()
            response = http.return_value.getresponse.return_value
            response.status = 200
            response.getheader.side_effect = lambda k, default=None: "3" if k == "Content-Length" else default
            result = self.camera.transfer(paths, dest, cancel, lambda *_: cancel.set())
            self.assertIn("已暂停", result)
            http.assert_called_once()
            self.assertEqual(list(dest.iterdir()), [])
