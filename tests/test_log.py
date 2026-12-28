"""本地日志回归，只写临时目录。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from go3s_log import LocalLog


class LocalLogTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.log = LocalLog(self.folder)
        self.addCleanup(self.log.close)

    def test_append_after_restart_and_filter_network_details(self):
        for msg in ["第 9 次重连", "控制失败\n当前 Wi-Fi: SSID=private",
                    "连接 GO 3S PRIVATE.OSC", "[NOTIFY] 8197 SHUTDOWN | seq=0 | private",
                    "[WARMUP] CHECK_AUTHORIZATION -> resp=200 | private",
                    "[OK] 收到相机 banner 43B: private", "SSID=private",
                    f"保存目录已切换到 {Path.home()}", "VID_007.mp4 从 345,678 字节处继续下载"]:
            self.log.write(msg)
        self.log.close()
        next_session = LocalLog(self.folder)
        self.addCleanup(next_session.close)
        next_session.write("新会话已开启")
        text = next_session.path.read_text(encoding="utf-8")
        self.assertNotIn("private", text.lower())
        self.assertNotIn(str(Path.home()), text)
        self.assertRegex(text, r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")
        self.assertIn("第 9 次重连", text)
        self.assertIn("SHUTDOWN", text)
        self.assertIn("345,678 字节", text)
        self.assertIn("新会话已开启", text)

    def test_size_limit_and_rotation(self):
        self.log.handler.maxBytes = 128
        for i in range(30):
            self.log.write(f"正在等待原相机热点，重试次数 {i}")
        self.assertIn("重试次数 29", self.log.path.read_text(encoding="utf-8"))
        self.assertEqual(len(list(self.folder.iterdir())), 5)

    def test_unavailable_folder_and_write_failure_do_not_interrupt_work(self):
        unavailable = LocalLog(self.log.path / "folder")
        unavailable.write("仍可继续工作")
        self.assertIsNone(unavailable.handler)
        with patch.object(self.log.handler, "shouldRollover", side_effect=OSError("disk full")):
            self.log.write("写入失败")
        self.assertIsNone(self.log.handler)
        self.log.write("后续消息")
        self.log.close()
