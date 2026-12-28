"""挑片流程只对回环相机和合成色块测试，不打开任何真实相机素材。"""

import gc
from contextlib import ExitStack
from pathlib import Path
import tempfile
from threading import Event
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from PIL import Image

import go3s_wifi_remote as api
from fake_camera import FakeCamera
from go3s_gui import RemoteWindow


class SelectionTests(unittest.TestCase):
    def setUp(self):
        # 在主线程回收上一轮窗口的 Tk 对象，避免网络线程触发 Tcl 终结器。
        self.addCleanup(gc.collect)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.device = self.stack.enter_context(FakeCamera())
        self.picture = self.stack.enter_context(patch("go3s_gui.preview",
                                                       return_value=Image.new("RGB", (320, 240))))
        self.confirm = self.stack.enter_context(patch("go3s_gui.messagebox.askyesno", return_value=False))
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        self.root.withdraw()
        logs = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.app = RemoteWindow(self.root, log_folder=logs, settings_path=logs / "settings.json")
        self.app.folder = logs / "downloads"
        self.app.folder.mkdir()
        self.errors = []
        self.root.report_callback_exception = lambda _, error, tb: self.errors.append(error)
        self.app.host, self.app.port = "127.0.0.1", self.device.port
        self.app.connect()
        self.until(lambda: self.app.loaded)

    def until(self, check):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if check():
                return
            time.sleep(0.02)
        self.fail(list(self.app.history)[-6:])

    def tearDown(self):
        self.app.close_review()
        if self.app.camera:
            self.app.camera.close()
        self.root.update_idletasks()
        for job in self.root.tk.call("after", "info"):
            self.root.tk.call("after", "cancel", job)
        self.root.destroy()
        del self.app, self.root
        self.assertFalse(self.errors)

    def test_skipping_is_reversible_and_excluded_from_download(self):
        app = self.app
        item = app.visible[0]
        app.pick(0)
        app.skip_selected()
        self.assertNotIn(item, app.visible)
        with patch.object(app.camera, "transfer", return_value="ok") as transfer:
            app.save(False)
            self.until(lambda: not app.busy)
            self.assertEqual(transfer.call_args.args[0], self.device.files[1:])
        app.filter("已跳过")
        self.assertEqual(app.visible, [item])
        app.pick(0)
        app.skip_selected()
        app.filter("全部")
        self.assertEqual(app.visible, self.device.files)
        self.assertNotIn(12, self.device.commands)

    def test_failed_preview_and_stale_link_cannot_delete(self):
        app = self.app
        self.picture.side_effect = OSError("预览失败")
        app.inspect_media(0)
        self.until(lambda: app.reviewed is False)
        self.assertEqual(app.delete_btn["state"], "disabled")
        app.confirm_delete()
        self.confirm.assert_not_called()
        with self.assertRaises(ValueError):
            app.camera.delete_one(self.device.files[0], object())
        for invalid in ("", "/*", "/DCIM/Camera01/../../x.mp4", "/DCIM/Camera01/a.jpg\n"):
            with self.assertRaises(ValueError):
                app.camera.delete_one(invalid, app.camera.link)
        self.assertNotIn(12, self.device.commands)

    def test_single_selection_opens_exact_preview_and_rejection_stays_visible(self):
        app = self.app
        self.assertEqual(app.delete_selected_btn["state"], "disabled")
        app.pick(0)
        app.pick(1)
        self.root.update()
        self.assertEqual(app.delete_selected_btn["state"], "normal")
        self.assertIn("2 项", app.delete_selected_btn["text"])
        app.pick(0)
        self.root.update()
        self.assertEqual(app.delete_selected_btn["state"], "normal")
        app.delete_selected_btn.invoke()
        self.until(lambda: bool(app.reviewed))
        self.assertEqual(app.review_path, self.device.files[1])
        self.assertNotIn(12, self.device.commands)
        self.confirm.assert_not_called()
        self.confirm.return_value = True
        original = self.device.reply
        writes = []

        def refuse(code, payload):
            if code == 12:
                writes.append(payload)
                return 400, b""
            return original(code, payload)

        with patch.object(self.device, "reply", refuse):
            app.delete_btn.invoke()
            self.until(lambda: not app.busy)
        self.assertEqual(len(writes), 1)
        self.assertIn("拒绝删除", app.notice["text"])
        self.assertEqual(app.visible, self.device.files)

    def review_two(self):
        app = self.app
        app.pick(0)
        app.pick(1)
        self.root.update()
        app.delete_selected_btn.invoke()
        self.assertIsNotNone(app.batch)
        self.assertEqual(app.batch.confirm_btn["state"], "disabled")
        self.until(lambda: app.batch.next_path() is None)
        return app.batch

    def test_batch_preview_validates_each_and_cancel_changes_nothing(self):
        app = self.app
        local = app.folder / Path(app.visible[0]).name
        local.write_bytes(b"keep")
        app.filter("全部")
        batch = self.review_two()
        self.assertEqual(batch.paths, tuple(self.device.files[:2]))
        self.assertEqual(batch.rows.set("0", "local"), "已存在")
        self.assertTrue(batch.rows.item("1", "image"))
        self.assertEqual(batch.confirm_btn["state"], "normal")
        remote = [call.args[1] for call in self.picture.call_args_list if call.kwargs["force_remote"]]
        self.assertEqual(remote, self.device.files[:2])
        batch.cancel_btn.invoke()
        self.assertIsNone(app.batch)
        self.assertEqual(len(app.tree.selection()), 2)
        self.assertNotIn(12, self.device.commands)
        self.assertEqual(local.read_bytes(), b"keep")

    def test_batch_failed_preview_and_changed_selection_block_submission(self):
        app = self.app
        self.picture.side_effect = [Image.new("RGB", (160, 120)), OSError("中断")]
        batch = self.review_two()
        self.assertTrue(batch.blocked)
        self.assertEqual(batch.rows.set("1", "check"), "预览失败")
        self.assertEqual(batch.confirm_btn["state"], "disabled")
        app.confirm_batch()
        batch.cancel_btn.invoke()
        self.picture.side_effect = None
        app.delete_selected_btn.invoke()
        self.until(lambda: app.batch.confirm_btn["state"] == "normal")
        app.tree.selection_set("1", "2")
        app.batch.confirm_btn.invoke()
        self.assertIsNone(app.batch)
        self.assertNotIn(12, self.device.commands)
        self.assertIn("未执行删除", app.notice["text"])

    def test_batch_success_deletes_only_camera_files_and_updates_selection(self):
        app = self.app
        original = self.device.reply
        targets = self.device.files[:2]
        writes = []
        local = app.folder / Path(targets[0]).name
        local.write_bytes(b"keep")
        app.paused = self.device.files.copy()

        def remove(code, body):
            if code == 12:
                writes.append(body)
                self.device.files.remove(api.pb_decode(body)[0][2].decode())
                return 200, b""
            return original(code, body)

        app.switch_view()
        with patch.object(self.device, "reply", remove):
            batch = self.review_two()
            self.assertFalse(writes)
            batch.confirm_btn.invoke()
            self.until(lambda: not app.busy)
        self.assertEqual(writes, [api.pb_field_bytes(1, p.encode()) for p in targets])
        self.assertEqual(app.visible, self.device.files)
        self.assertEqual(app.paused, self.device.files)
        self.assertEqual(local.read_bytes(), b"keep")
        self.assertFalse(app.tree.selection())
        self.assertIn("核对 2 项", app.notice["text"])

    def test_batch_stop_waits_for_inflight_verification(self):
        app = self.app
        original = self.device.reply
        sent, release = Event(), Event()
        writes = []

        def remove(code, body):
            if code == 12:
                writes.append(body)
                sent.set()
                release.wait(3)
                self.device.files.remove(api.pb_decode(body)[0][2].decode())
                return 200, b""
            return original(code, body)

        with patch.object(self.device, "reply", remove):
            batch = self.review_two()
            batch.confirm_btn.invoke()
            try:
                self.until(sent.is_set)
                self.assertEqual(app.connect_btn["text"], "停止批量删除")
                app.connect_btn.invoke()
            finally:
                release.set()
            self.until(lambda: not app.busy)
        self.assertEqual(len(writes), 1)
        self.assertEqual(app.visible, self.device.files)
        self.assertFalse(app.tree.selection())
        self.assertIn("确认删除 1 项", app.notice["text"])
        self.assertIn("已停止", app.notice["text"])

    def test_duplicate_list_blocks_delete_before_sending(self):
        app = self.app
        target = self.device.files[0]
        self.device.files.append(target)
        with self.assertRaisesRegex(api.Go3sError, "重复"):
            app.camera.delete_one(target, app.camera.link)
        self.assertNotIn(12, self.device.commands)

    def test_delete_requires_fresh_preview_confirm_and_list_verification(self):
        app = self.app
        target = self.device.files[1]
        app.inspect_media(0)
        self.until(lambda: bool(app.reviewed))
        app.move_review(1)
        self.assertEqual(app.delete_btn["state"], "disabled")
        self.until(lambda: bool(app.reviewed))
        self.assertTrue(self.picture.call_args.kwargs["force_remote"])
        self.assertEqual(self.picture.call_args.args[1], target)
        app.confirm_delete()
        self.assertNotIn(12, self.device.commands)
        self.assertEqual(self.confirm.call_args.kwargs["default"], "no")
        self.confirm.return_value = True
        original = self.device.reply
        writes = []

        def remove_one(code, payload):
            if code == 12:
                writes.append(payload)
                self.device.files.remove(target)
                return 200, b""
            return original(code, payload)

        with patch.object(self.device, "reply", remove_one):
            app.confirm_delete()
            self.until(lambda: not app.busy)
        self.assertEqual(writes, [api.pb_field_bytes(1, target.encode())])
        self.assertEqual(app.visible, self.device.files)
        self.assertEqual(self.device.commands[-1], 13)
        self.assertEqual(len(app.visible), 2)

    def test_delete_refusal_or_unchanged_list_is_not_success(self):
        camera = self.app.camera
        target = self.device.files[0]
        original = self.device.reply
        sent = []
        for reply in [(200, api.pb_field_bytes(1, target.encode())), (200, b""), (400, b"")]:
            def answer(code, body):
                if code == 12:
                    sent.append(body)
                    return reply
                return original(code, body)

            with patch.object(self.device, "reply", answer):
                with self.assertRaises(api.Go3sError):
                    camera.delete_one(target, camera.link)
        self.assertEqual(len(sent), 3)
