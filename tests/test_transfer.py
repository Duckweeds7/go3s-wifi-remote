"""用内存中的 HTTP 响应测试传输，不访问真实网络或相机。"""

import io
import os
import stat
import tempfile
import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from go3s_transfer import Cancelled, InterruptedDownload, download, filename, has_partial


class TransferTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dest = Path(folder.name)
        self.target = self.dest / "IMG 01.jpg"
        self.cancel = Event()
        self.events = []
        self.logs = []
        self.host = "127.0.0.1:8123"
        self.remote = "/DCIM/Camera01/IMG 01.jpg"
        network = patch("http.client.socket.create_connection")
        self.connect = network.start()
        self.addCleanup(network.stop)

    def fetch(self, response, progress=None):
        sock = self.connect.return_value
        replies = response if isinstance(response, list) else [response]
        sock.makefile.side_effect = [io.BytesIO(b"HTTP/1.1 " + item) for item in replies]
        return download(self.host, self.remote, self.dest, self.cancel,
                        progress or (lambda n, total: self.events.append((n, total))),
                        log=self.logs.append)

    def partial(self):
        return has_partial(self.host, self.remote, self.dest)

    def request(self):
        return self.connect.return_value.sendall.call_args.args[0]

    def interrupt(self, headers=b'ETag: "v1"\r\n'):
        with self.assertRaises(InterruptedDownload):
            self.fetch(b"200 OK\r\nContent-Length: 6\r\n" + headers + b"\r\nabc")
        self.assertTrue(self.partial())
        self.assertFalse(self.target.exists())

    def test_direct_and_complete(self):
        body = b"z" * 600000
        result = self.fetch(b"200 OK\r\nContent-Length: 600000\r\n\r\n" + body)
        self.assertEqual(result, self.target)
        self.assertEqual(result.read_bytes(), body)
        self.assertEqual(self.events[0], (0, len(body)))
        self.assertEqual(self.events[-1], (len(body), len(body)))
        self.assertEqual(self.connect.call_args.args[0], ("127.0.0.1", 8123))
        sent = self.connect.return_value.sendall.call_args.args[0]
        self.assertIn(b"GET /DCIM/Camera01/IMG%2001.jpg HTTP/1.1", sent)

    def test_chunked_unknown_total(self):
        path = self.fetch(b"200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n0\r\n\r\n")
        self.assertEqual(path.read_bytes(), b"abc")
        self.assertEqual(self.events[-1], (3, None))

    def test_failures_leave_no_partial_files(self):
        for response in (b"200 OK\r\nContent-Length: invalid\r\n\r\nabc",
                         b"200 OK\r\nContent-Length: 0\r\n\r\n",
                         b"200 OK\r\nContent-Type: text/html\r\n\r\nerror",
                         b"302 Found\r\nLocation: http://example.invalid/\r\n\r\n",
                         b"404 Not Found\r\n\r\n"):
            with self.subTest(response=response):
                self.connect.reset_mock()
                with self.assertRaises(OSError) as error:
                    self.fetch(response)
                self.assertNotIsInstance(error.exception, InterruptedDownload)
                self.connect.assert_called_once()
                self.assertEqual(list(self.dest.iterdir()), [])

    def test_cancel_after_receiving_data(self):
        def cancel_on_progress(n, total):
            if n:
                self.cancel.set()

        with self.assertRaises(Cancelled):
            self.fetch(b"200 OK\r\nContent-Length: 3\r\n\r\nabc", cancel_on_progress)
        self.assertTrue(self.partial())
        self.cancel.clear()
        path = self.fetch(b"206 OK\r\nContent-Range: bytes 2-2/3\r\nContent-Length: 1\r\n\r\nc")
        self.assertEqual(path.read_bytes(), b"abc")

    def test_resume_persisted_offset_and_validator(self):
        self.interrupt()
        self.assertFalse(has_partial("other", self.remote, self.dest))
        self.assertFalse(has_partial(self.host, "/other/IMG 01.jpg", self.dest))
        self.events.clear()
        path = self.fetch(b'206 OK\r\nContent-Range: bytes 3-5/6\r\nContent-Length: 3\r\n'
                          b'ETag: "v1"\r\n\r\ndef')
        self.assertIn(b"Range: bytes=3-\r\n", self.request())
        self.assertIn(b'If-Range: "v1"\r\n', self.request())
        self.assertEqual(self.events, [(3, 6), (6, 6)])
        self.assertEqual(path.read_bytes(), b"abcdef")
        self.assertFalse(self.partial())
        self.assertEqual(list(self.dest.iterdir()), [path])

    def test_weak_etag_uses_last_modified(self):
        date = b"Sun, 06 Nov 1994 08:49:37 GMT"
        self.interrupt(b'ETag: W/"v1"\r\nLast-Modified: ' + date + b"\r\n")
        path = self.fetch(b"206 OK\r\nContent-Range: bytes 3-5/6\r\n\r\ndef")
        self.assertIn(b"If-Range: " + date, self.request())
        self.assertEqual(path.read_bytes(), b"abcdef")

    def test_no_validator_checks_overlap(self):
        self.interrupt(b"")
        path = self.fetch(b"206 OK\r\nContent-Range: bytes 2-5/6\r\n\r\ncdef")
        self.assertIn(b"Range: bytes=2-", self.request())
        self.assertNotIn(b"If-Range", self.request())
        self.assertEqual(path.read_bytes(), b"abcdef")

    def test_empty_restart_keeps_original_data(self):
        self.interrupt()
        with self.assertRaises(InterruptedDownload):
            self.fetch(b"200 OK\r\nContent-Length: 6\r\n\r\n")
        self.assertTrue(self.partial())
        self.assertEqual(next(self.dest.glob("*.part")).read_bytes(), b"abc")

    def test_pause_mid_transfer_and_resume(self):
        body = b"z" * 600000

        def pause(n, total):
            if n:
                self.cancel.set()

        with patch("go3s_transfer.time.monotonic", side_effect=[0.0, 0.2]):
            with self.assertRaises(Cancelled):
                self.fetch(b'200 OK\r\nContent-Length: 600000\r\nETag: "v1"\r\n\r\n' + body, pause)
        self.cancel.clear()
        self.assertEqual(next(self.dest.glob("*.part")).stat().st_size, 262144)
        path = self.fetch(b"206 OK\r\nContent-Range: bytes 262144-599999/600000\r\n"
                          b"Content-Length: 337856\r\n\r\n" + body[262144:])
        self.assertIn(b"Range: bytes=262144-", self.request())
        self.assertEqual(path.read_bytes(), body)

    def test_server_ignores_range(self):
        self.interrupt()
        path = self.fetch(b"200 OK\r\nContent-Length: 5\r\n\r\nfresh")
        self.assertEqual(path.read_bytes(), b"fresh")
        self.assertIn("重新下载", self.logs[-1])

    def test_unusable_range_retries_from_start_once(self):
        for headers, reply in (
                (b"", b"206 OK\r\nContent-Range: bytes 2-5/6\r\n\r\nxdef"),
                (b'ETag: "v1"\r\n', b'206 OK\r\nContent-Range: bytes 3-5/6\r\nETag: "v2"\r\n\r\ndef'),
                (b"", b"416 Range Not Satisfiable\r\nContent-Range: bytes */2\r\n\r\n")):
            with self.subTest(reply=reply):
                self.interrupt(headers)
                path = self.fetch([reply, b"200 OK\r\nContent-Length: 5\r\n\r\nfresh"])
                self.assertNotIn(b"Range:", self.request())
                self.assertEqual(path.read_bytes(), b"fresh")
                path.unlink()

    def test_wrong_range_never_appended(self):
        self.interrupt()
        for headers in (b"", b"Content-Range: bytes 2-5/6",
                        b"Content-Range: bytes 3-4/6",
                        b"Content-Range: bytes 3-5/6\r\nContent-Length: 2"):
            with self.subTest(headers=headers):
                with self.assertRaises(OSError) as error:
                    self.fetch(b"206 OK\r\n" + headers + b"\r\n\r\ndef")
                self.assertNotIsInstance(error.exception, InterruptedDownload)
                self.assertEqual(next(self.dest.glob("*.part")).read_bytes(), b"abc")
                self.assertFalse(self.target.exists())

    def test_multiple_interruptions(self):
        self.interrupt()
        with self.assertRaises(InterruptedDownload):
            self.fetch(b"206 OK\r\nContent-Range: bytes 3-5/6\r\nContent-Length: 3\r\n\r\nd")
        path = self.fetch(b"206 OK\r\nContent-Range: bytes 4-5/6\r\nContent-Length: 2\r\n\r\nef")
        self.assertIn(b"Range: bytes=4-", self.request())
        self.assertEqual(path.read_bytes(), b"abcdef")

    def test_only_transient_errors_retry(self):
        for status in (408, 429, 500, 502, 503, 504):
            with self.assertRaises(InterruptedDownload):
                self.fetch(f"{status} Temporary\r\n\r\n".encode())
        self.connect.side_effect = TimeoutError()
        with self.assertRaises(InterruptedDownload):
            self.fetch(b"")
        self.connect.side_effect = None

        def disk_failure(n, total):
            raise OSError("disk full")

        with self.assertRaises(OSError) as error:
            self.fetch(b"200 OK\r\nContent-Length: 3\r\n\r\nabc", disk_failure)
        self.assertNotIsInstance(error.exception, InterruptedDownload)

    def test_no_takeover_of_unrelated_part(self):
        self.interrupt()
        part = next(self.dest.glob("*.part"))
        part.rename(self.dest / "original")
        part.write_bytes(b"other")
        self.assertFalse(self.partial())
        with self.assertRaises(OSError):
            self.fetch(b"")
        self.assertEqual(part.read_bytes(), b"other")

    def test_no_takeover_of_link(self):
        self.interrupt()
        part = next(self.dest.glob("*.part"))
        alias = self.dest / "unrelated"
        os.link(part, alias)
        with self.assertRaises(OSError):
            self.fetch(b"")
        self.assertEqual(alias.read_bytes(), b"abc")

    def test_symlink_is_not_followed(self):
        self.interrupt()
        part = next(self.dest.glob("*.part"))
        # Windows 未启用开发人员模式时无法创建符号链接，模拟 lstat 的结果。
        lstat = Path.lstat

        def link_info(path):
            if path == part:
                return SimpleNamespace(st_size=3, st_mode=stat.S_IFLNK, st_nlink=1)
            return lstat(path)

        with patch.object(Path, "lstat", link_info):
            self.assertFalse(self.partial())
            with self.assertRaises(OSError):
                self.fetch(b"")
        self.assertEqual(part.read_bytes(), b"abc")

    def test_unrelated_file_without_sidecar_is_not_touched(self):
        self.interrupt()
        next(self.dest.glob("*.part.json")).unlink()
        with self.assertRaises(FileExistsError):
            self.fetch(b"")
        self.assertEqual(next(self.dest.glob("*.part")).read_bytes(), b"abc")
        self.assertFalse(self.partial())

    def test_concurrent_writer_blocked(self):
        def second_writer(n, total):
            if not n:
                with self.assertRaises(OSError):
                    download(self.host, self.remote, self.dest, Event(), self.fail)

        path = self.fetch(b"200 OK\r\nContent-Length: 3\r\n\r\nabc", second_writer)
        self.assertEqual(path.read_bytes(), b"abc")
        self.connect.assert_called_once()

    def test_skip_existing_before_request(self):
        self.target.write_bytes(b"original")
        self.assertIsNone(self.fetch(b""))
        self.connect.assert_not_called()
        self.assertEqual(self.target.read_bytes(), b"original")

    def test_destination_appears_during_download(self):
        def create_on_progress(n, total):
            if n:
                self.target.write_bytes(b"original")

        self.assertIsNone(self.fetch(b"200 OK\r\n\r\nabc", create_on_progress))
        self.assertEqual(self.target.read_bytes(), b"original")
        self.assertEqual(list(self.dest.iterdir()), [self.target])

    def test_invalid_paths(self):
        self.assertEqual(filename("DCIM/Camera01/视频.mp4"), "视频.mp4")
        for path in ("", "/", "//host/photo.jpg", "/DCIM/../x", "C:/x", "x:y", "a\\b",
                     "x\n.mp4", "/DCIM/NUL.jpg", "/DCIM/foo. ", "/DCIM/."):
            with self.subTest(path=path), self.assertRaises(ValueError):
                filename(path)
