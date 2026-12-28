"""批量删除只使用内存模拟响应。既不打开连接，也不访问本地素材。"""

import unittest
from threading import Event
from unittest.mock import MagicMock, Mock, patch

import go3s_wifi_remote as api
from go3s_session import BatchDeleteError, Camera


A = "/DCIM/Camera01/IMG_001.jpg"
B = "/DCIM/Camera01/VID_002.mp4"
C = "/DCIM/Camera01/IMG_003.JPEG"


class BatchDeleteTests(unittest.TestCase):
    def setUp(self):
        guard = patch("socket.create_connection", side_effect=AssertionError("禁止联网"))
        guard.start()
        self.addCleanup(guard.stop)
        self.files = [A, B, C]
        self.cancel = Event()
        self.writes = []
        self.progress = []
        self.camera = Camera("offline", 0, lambda _: None)
        self.camera.recover = Mock(side_effect=AssertionError("删除不应重连"))
        self.link = self.camera.link
        self.link.alive = Mock(return_value=True)
        self.link.command = Mock(side_effect=self.reply)
        self.on_delete = self.accept

    def reply(self, code, body, **kwargs):
        if code == api.CMD_SET_ACCESS_CAMERA_FILE_STATE:
            self.assertEqual(body, api.pb_field_varint(1, 2))
            return 200, b""
        if code == api.CMD_GET_FILE_LIST:
            query = {field: value for field, _, value in api.pb_decode(body)}
            page = self.files[query[2]:query[2] + query[3]]
            entries = b"".join(api.pb_field_bytes(1, path.encode()) for path in page)
            return 200, entries + api.pb_field_varint(2, len(self.files))
        self.assertEqual(code, 12)
        [(field, wire, value)] = api.pb_decode(body)
        self.assertEqual((field, wire), (1, 2))
        path = value.decode()
        self.writes.append(path)
        return self.on_delete(path)

    def accept(self, path):
        self.files.remove(path)
        return 200, b""

    def batch(self, paths=(B, A, C)):
        return self.camera.delete_batch(paths, self.link, self.cancel, self.progress.append)

    def stopped(self, paths=(B, A, C), *, confirmed=(), cancelled=False):
        with self.assertRaises(BatchDeleteError) as failure:
            self.batch(paths)
        self.assertEqual(failure.exception.confirmed, confirmed)
        self.assertIs(failure.exception.cancelled, cancelled)
        self.assertTrue(str(failure.exception))
        self.assertEqual(tuple(self.progress), confirmed)
        self.camera.recover.assert_not_called()

    def test_ordered_single_uri_requests_and_verified_paging(self):
        self.files.extend(f"/DCIM/Camera01/X_{i}.jpg" for i in range(102))
        result = self.batch()
        self.assertEqual(self.writes, [B, A, C])
        self.assertEqual(self.progress, self.writes)
        self.assertEqual(result, self.files)
        self.assertEqual(len(result), 102)
        commands = [call.args[0] for call in self.link.command.call_args_list]
        self.assertEqual(commands, [118, 13, 13] + [12, 118, 13, 13] * 3)

    def test_reject_invalid_group_before_first_write(self):
        for paths in ((), (A, A), (A, A.lstrip("/")), (B, ""), (B, None), (B, "/DCIM/Camera01/*"),
                      (B, "/DCIM/Camera01/../x.jpg"), (B, C + "\n"), (B, A.replace("001", "009"))):
            with self.subTest(paths=paths):
                self.stopped(paths)
        self.assertEqual(self.writes, [])

    def test_duplicate_camera_list_and_stale_link(self):
        self.files.append(A)
        self.stopped()
        self.camera.link = Mock()
        self.stopped()
        self.assertEqual(self.writes, [])

    def test_second_request_rejected_preserves_only_confirmed_prefix(self):
        self.on_delete = lambda p: self.accept(p) if p == B else (400, b"")
        self.stopped(confirmed=(B,))
        self.assertEqual(self.writes, [B, A])
        self.assertEqual(self.files, [A, C])

    def test_fail_uri_and_unchanged_list_never_count_as_success(self):
        for reply in ((200, api.pb_field_bytes(1, B.encode())), (200, b"")):
            with self.subTest(reply=reply):
                self.writes.clear()
                self.on_delete = Mock(return_value=reply)
                self.stopped()
                self.assertEqual(self.writes, [B])

    def test_unexpected_other_change_stops_batch(self):
        def changed(path):
            self.files.remove(C)
            return self.accept(path)

        self.on_delete = changed
        self.stopped()
        self.assertEqual(self.writes, [B])

    def test_timeout_after_receipt_is_not_retried(self):
        self.on_delete = Mock(side_effect=TimeoutError("命令超时"))
        self.stopped()
        self.assertEqual(self.writes, [B])

    def test_disconnect_after_send_is_not_retried_or_confirmed(self):
        def disconnect(path):
            self.link.alive.return_value = False
            return self.accept(path)

        self.on_delete = disconnect
        self.stopped()
        self.assertEqual(self.writes, [B])

    def test_cancel_before_preflight_or_while_waiting_for_command(self):
        self.cancel.set()
        self.stopped(cancelled=True)
        self.link.command.assert_not_called()
        self.cancel.clear()
        lock = MagicMock()
        lock.__enter__.side_effect = self.cancel.set
        with patch.object(self.link, "_commands", lock):
            self.stopped(cancelled=True)
        self.assertEqual(self.writes, [])

    def test_stop_after_send_still_checks_current_item(self):
        def stop(path):
            self.cancel.set()
            return self.accept(path)

        self.on_delete = stop
        self.stopped(confirmed=(B,), cancelled=True)
        self.assertEqual(self.writes, [B])
        self.assertEqual(self.link.command.call_args.args[0], api.CMD_GET_FILE_LIST)

    def test_cancel_during_preflight_or_last_callback_before_send(self):
        def stop_after_listing():
            self.cancel.set()
            return self.files[:]

        with patch.object(self.camera, "media", side_effect=lambda **_: stop_after_listing()):
            self.stopped(cancelled=True)
        self.cancel.clear()
        self.camera.log = lambda _: self.cancel.set()
        self.stopped(cancelled=True)
        self.assertEqual(self.writes, [])

    def test_replaced_connection_cannot_confirm_an_old_request(self):
        def replace(path):
            self.camera.link = Mock()
            return self.accept(path)

        self.on_delete = replace
        self.stopped()
        self.assertEqual(self.writes, [B])
        self.camera.link.command.assert_not_called()

    def test_single_request_keeps_original_exception_behavior(self):
        with self.assertRaises(ValueError):
            self.camera.delete_one(A, object())
        self.on_delete = Mock(return_value=(400, b""))
        with self.assertRaises(api.Go3sError):
            self.camera.delete_one(B, self.link)
        self.assertEqual(self.writes, [B])
