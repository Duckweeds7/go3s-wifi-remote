"""模拟 Windows netsh 的输入输出。测试不启动任何系统命令。"""

import os
import subprocess
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from go3s_network import Hotspot


SSID = "GO 3S ABC123.OSC"
PROFILE = "Retro test"
INTERFACE = "Wi-Fi 2"
IDLE = f"名称 : {INTERFACE}\r\n状态 : 已断开连接"
ONLINE = (f"Name : {INTERFACE}\nState : connected\nSSID : {SSID}\n"
          f"BSSID : 01:02:03:04:05:06\nProfile : {PROFILE}")
VISIBLE = f"SSID 1 : GO 3S OTHER.OSC\nSSID 2 : {SSID}\r\n"


def response(text="", code=0):
    return subprocess.CompletedProcess([], code, stdout=text.encode(), stderr=b"")


class NetworkTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.run = stack.enter_context(patch("go3s_network.subprocess.run"))
        stack.enter_context(patch.dict(os.environ, {"SystemRoot": "Windows"}))
        stack.enter_context(patch("go3s_network.os.name", "nt"))
        self.camera = Hotspot(INTERFACE, SSID, PROFILE)
        self.cancel = Mock()
        self.cancel.is_set.return_value = self.cancel.wait.return_value = False
        self.logs = []

    def tearDown(self):
        for sensitive in (SSID, PROFILE, INTERFACE, "PrivateNetwork", "secret"):
            self.assertNotIn(sensitive, "\n".join(self.logs))

    def calls(self):
        return [call.args[0][2:] for call in self.run.call_args_list]

    def restore(self, *results, switch=False):
        self.run.side_effect = results
        return self.camera.restore(self.cancel, self.logs.append, switch)

    def test_capture_only_one_connected_camera(self):
        other = ONLINE.replace(INTERFACE, "Wi-Fi 3")
        self.run.side_effect = [
            response(ONLINE), response(ONLINE + "\n" + other),
            response(IDLE + f"\nSSID : {SSID}"), response("secret", 5),
            response(f"名称：{INTERFACE}\n状态：已连接\nSSID：{SSID}\n配置文件：{PROFILE}"),
        ]
        self.assertEqual(Hotspot.current(), self.camera)
        self.assertIsNone(Hotspot.current())
        self.assertIsNone(Hotspot.current())
        self.assertIsNone(Hotspot.current())
        self.assertEqual(Hotspot.current(), self.camera)

    def test_missing_adapter_and_other_network_are_protected(self):
        self.assertFalse(self.restore(response(IDLE.replace(INTERFACE, "Wi-Fi 3"))))
        self.assertIn("网卡", self.logs[-1])
        other = ONLINE.replace(SSID, "PrivateNetwork")
        self.assertFalse(self.restore(response(other)))
        self.assertIn("其他 Wi-Fi", self.logs[-1])
        self.assertEqual(self.calls(), [["show", "interfaces"]] * 2)
        self.assertTrue(self.restore(response(other), response(VISIBLE), response(),
                                     response(ONLINE), switch=True))
        self.assertIn("已连回", self.logs[-1])

    def test_rescan_until_original_network_reappears(self):
        for listing in ("SSID 1 : GO 3S OTHER.OSC", "当前有 0 个网络可见。",
                        "There are 0 networks currently visible."):
            self.assertFalse(self.restore(response(IDLE), response(listing)))
            self.assertIn("未发现", self.logs[-1])
        self.assertTrue(self.restore(response(IDLE), response(VISIBLE), response(),
                                     response(IDLE), response(ONLINE)))
        calls = self.calls()
        self.assertEqual(sum(c[:2] == ["show", "networks"] for c in calls), 4)
        self.assertEqual([c for c in calls if c[0] == "connect"],
                         [["connect", f"name={PROFILE}", f"ssid={SSID}", f"interface={INTERFACE}"]])

    def test_scan_unavailable_uses_only_known_profile(self):
        self.assertTrue(self.restore(response(IDLE), response("secret", 5),
                                     response(), response(ONLINE)))
        self.assertIn("扫描不可用", self.logs[0])
        self.assertEqual(self.calls()[2], ["connect", f"name={PROFILE}",
                                          f"ssid={SSID}", f"interface={INTERFACE}"])

    def test_switch_waits_for_visible_camera(self):
        other = ONLINE.replace(SSID, "PrivateNetwork")
        self.assertFalse(self.restore(response(other), response("secret", 5), switch=True))
        self.assertFalse(self.restore(response(other), response("SSID 1 : PrivateNetwork"), switch=True))
        self.assertTrue(all(c[0] == "show" for c in self.calls()))

    def test_connect_error_timeout_or_no_association(self):
        for result, reason in ((response("secret", 87), "错误码 87"),
                               (subprocess.TimeoutExpired("secret", 4), "超时"),
                               (response(f"无法连接 {SSID}"), "拒绝连接")):
            with self.subTest(reason=reason):
                self.assertFalse(self.restore(response(IDLE), response(VISIBLE), result))
                self.assertIn(reason, self.logs[-1])
        self.assertFalse(self.restore(response(IDLE), response(VISIBLE), response(),
                                      *[response(IDLE)] * 5))
        self.assertIn("尚未连上", self.logs[-1])

    def test_cancel_before_or_after_scan(self):
        self.cancel.is_set.return_value = True
        self.assertFalse(self.restore())
        self.run.assert_not_called()
        self.cancel.is_set.side_effect = [False, False, True]
        self.assertFalse(self.restore(response(IDLE), response(VISIBLE)))
        self.assertTrue(all(c[0] == "show" for c in self.calls()))

    def test_diagnosis_does_not_change_network_or_disclose_details(self):
        self.run.side_effect = [response(IDLE), response(VISIBLE), response("secret", 5),
                                response(ONLINE)]
        self.logs.extend(self.camera.diagnosis() for _ in range(3))
        self.assertIn("扫描到", self.logs[0])
        self.assertIn("错误码 5", self.logs[1])
        self.assertIn("仍连接", self.logs[2])
        self.assertTrue(all(c[0] == "show" for c in self.calls()))
