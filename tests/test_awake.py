"""回环验证主动查询、命令互斥与连接生命周期，无需真实相机。"""

import struct
import time
import unittest
from contextlib import ExitStack
from threading import Event
from unittest.mock import patch

import go3s_wifi_remote as api
from fake_camera import FakeCamera
from go3s_session import Camera, _Link


class AwakeTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        for key, value in (("ACTIVE_INTERVAL", 0.15), ("PROBE_TIMEOUT", 0.15),
                           ("RETRY_INTERVAL", 0.1)):
            stack.enter_context(patch.object(_Link, key, value))
        self.device = stack.enter_context(FakeCamera())
        self.log = []
        self.camera = Camera("127.0.0.1", self.device.port, self.log.append)
        stack.callback(self.camera.close)

    def until(self, condition, tick=None):
        deadline = time.monotonic() + 3
        while not condition():
            if time.monotonic() >= deadline:
                self.fail(f"超时，收到的命令 {self.device.commands}，日志 {self.log[-5:]}")
            if tick:
                tick()
            time.sleep(0.025)

    def test_notifications_do_not_replace_acknowledged_queries(self):
        self.camera.open()
        link = self.camera.link
        first = link.last_ok
        notice = link.build_message(8195, api.pb_field_varint(1, 88), seq=0)
        frames = b"".join(struct.pack("<I", len(data) + 4) + data
                          for data in (api.KEEPALIVE_PAYLOAD, notice))

        def send_updates():
            self.device.connection.sendall(frames)

        # 包含 open 的一次状态检查，再等两个主动查询周期。
        self.until(lambda: self.device.commands.count(15) >= 3, tick=send_updates)
        self.assertGreater(link.last_ok, first)
        self.assertTrue(self.camera.alive())
        self.assertEqual(self.device.commands.count(39), 1)

    def test_toggle_without_reconnect_and_close(self):
        self.camera.set_keep_awake(False)
        self.camera.open()
        connection = self.device.connection
        time.sleep(3 * _Link.ACTIVE_INTERVAL)
        self.assertEqual(self.device.commands.count(15), 1)
        self.camera.set_keep_awake(True)
        before = self.camera.link.last_ok
        self.until(lambda: self.camera.link.last_ok > before)
        self.assertGreaterEqual(self.device.commands.count(15), 2)
        self.camera.set_keep_awake(False)
        count = len(self.device.commands)
        time.sleep(3 * _Link.ACTIVE_INTERVAL)
        self.assertEqual(len(self.device.commands), count)
        self.assertIs(self.device.connection, connection)
        self.camera.set_keep_awake(True)
        self.until(lambda: len(self.device.commands) > count)
        self.camera.close()
        self.until(lambda: self.device.connection is None)
        self.assertFalse(self.camera.alive())

    def test_two_missing_replies_and_recovery(self):
        self.camera.open()
        old = self.camera.link
        first = old.last_ok
        # 仍可写入控制端口，但不再收到命令响应。
        with patch.object(old, "_dispatch", return_value=None):
            self.until(lambda: not self.camera.alive())
        self.assertEqual(self.device.commands.count(15), 3)
        self.assertEqual(old.last_ok, first)
        self.camera.RETRY_DELAYS = (0.01,)
        self.camera.recover(Event())
        self.assertIsNot(self.camera.link, old)
        self.assertFalse(old.alive())
        before = self.camera.link.last_ok
        self.until(lambda: self.camera.link.last_ok > before)
        self.assertEqual(self.device.commands.count(39), 2)
        self.assertTrue(self.camera.alive())

    def test_no_probe_during_slow_capture(self):
        self.camera.open()
        original = self.device.reply
        link = self.camera.link
        issued = []

        def slow_reply(code, body):
            if code == api.CMD_TAKE_PICTURE:
                time.sleep(3 * _Link.ACTIVE_INTERVAL)
                # 模拟器串行处理请求，必须从客户端观察是否发出了并发命令。
                issued.extend(call.args[0] for call in build.call_args_list)
            return original(code, body)

        with patch.object(link, "build_message", wraps=link.build_message) as build:
            with patch.object(self.device, "reply", slow_reply):
                self.camera.capture("photo")
        self.assertEqual(issued, [api.CMD_TAKE_PICTURE])
        self.until(lambda: self.device.commands[-1] == api.CMD_GET_CAPTURE_STATUS)
        self.assertTrue(self.camera.alive())
