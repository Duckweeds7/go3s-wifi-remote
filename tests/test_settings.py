"""偏好读写只在临时目录内进行，禁用真实主目录和本机配置路径。"""

import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from go3s_network import Hotspot
from go3s_settings import Settings, default_path


class SettingsTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(Path, "home", return_value=self.root))
        stack.enter_context(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}))
        self.path = default_path()
        self.hotspot = Hotspot("Wi-Fi 2", "GO 3S AB-123.OSC", "复古相机 1")

    def test_defaults_and_no_implicit_write(self):
        self.assertEqual(self.path, self.root / "GO3S-Retro-Remote" / "settings.json")
        expected = Settings(self.root / "Pictures" / "GO 3S", None, True, True, False)
        self.assertEqual(Settings.load(self.path), expected)
        self.assertFalse(self.path.parent.exists())

    def test_round_trip_whitelist_and_explicit_forget(self):
        settings = Settings(self.root / "未挂载" / "相册", self.hotspot, False, False, True)
        settings.password = "never persist"
        settings.save(self.path)
        self.assertEqual(Settings.load(self.path), settings)
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("复古相机", text)
        data = json.loads(text)
        self.assertEqual(set(data), {"folder", "hotspot", "auto_connect", "auto_reconnect",
                                     "switch_network"})
        self.assertEqual(set(data["hotspot"]), {"interface", "ssid", "profile"})
        settings.hotspot = None
        settings.save(self.path)
        self.assertEqual(Settings.load(self.path), settings)
        self.assertNotIn(self.hotspot.ssid, self.path.read_text(encoding="utf-8"))

    def test_offline_share_is_never_probed(self):
        settings = Settings(Path("//offline.invalid/camera/photos"))
        settings.save(self.path)
        with patch.object(Path, "stat", side_effect=AssertionError("禁止访问脱机共享")), \
                patch.object(Path, "resolve", side_effect=AssertionError("禁止解析共享")):
            self.assertEqual(Settings.load(self.path), settings)

    def test_corrupt_file_or_wrong_types_restore_safe_defaults(self):
        Settings(hotspot=self.hotspot).save(self.path)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        for raw in (b"{", b"\xff", b"[]", b"null", b'{"hotspot": []}'):
            self.path.write_bytes(raw)
            self.assertEqual(Settings.load(self.path), Settings())
        for key, value in (("folder", "relative"), ("folder", None), ("auto_connect", "true"),
                           ("switch_network", 1), ("auto_reconnect", []), ("hotspot", {})):
            with self.subTest(key=key, value=value):
                self.path.write_text(json.dumps({**data, key: value}), encoding="utf-8")
                self.assertEqual(Settings.load(self.path), Settings())

    def test_reject_ambiguous_or_malformed_hotspot(self):
        Settings(hotspot=self.hotspot).save(self.path)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        for key, values in (("ssid", ["Other", "GO 3S .OSC", "GO 3S A.OSC\n",
                                      "GO 3S A.OSC.extra", "GO 3S " + "a" * 23 + ".OSC"]),
                            ("interface", ["", " ", "Wi-Fi\x00", "*", "a" * 256]),
                            ("profile", [42, None, "bad\nname", "x\t", '"name"'])):
            for value in values:
                with self.subTest(key=key, value=value):
                    obj = {**data, "hotspot": {**data["hotspot"], key: value}}
                    self.path.write_text(json.dumps(obj), encoding="utf-8")
                    self.assertEqual(Settings.load(self.path), Settings())

    def test_failed_save_preserves_previous_file_and_cleans_temporary(self):
        initial = Settings(hotspot=self.hotspot)
        initial.save(self.path)
        with patch("go3s_settings.os.replace", side_effect=PermissionError("模拟占用")):
            with self.assertRaises(OSError):
                Settings().save(self.path)
        with self.assertRaises(OSError):
            Settings(folder=Path("relative")).save(self.path)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(Settings.load(self.path), initial)
