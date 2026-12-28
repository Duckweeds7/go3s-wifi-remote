"""以合成数据和内存 HTTP 响应验证缩略图，测试不连接相机。"""

import io
import re
import struct
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from threading import Event
from unittest.mock import patch

import av
from PIL import Image

from go3s_preview import _rotation, preview
from go3s_transfer import Cancelled


def jpeg(size=(960, 720), orientation=1):
    data = io.BytesIO()
    exif = Image.Exif()
    exif[274] = orientation
    Image.new("RGB", size).save(data, format="JPEG", exif=exif)
    return data.getvalue()


def segment(marker, payload):
    return struct.pack(">BBH", 255, marker, len(payload) + 2) + payload


def trailer(content):
    metadata = content + struct.pack("<BBI", 0, 2, len(content))
    metadata += b"abc" + struct.pack("<BBI", 1, 1, 3)
    return (metadata + bytes(32) + struct.pack("<II", len(metadata) + 72, 3)
            + b"8db42d694ccc418790edff439fe026bf")


def box(name, payload):
    return struct.pack(">I4s", 8 + len(payload), name) + payload


def track(handler, matrix, version=0):
    a, b, c, d = matrix
    fields = bytes([version]) + bytes(39 if version == 0 else 51)
    fields += struct.pack(">9i", a << 16, b << 16, 0, c << 16, d << 16, 0, 0, 0, 1 << 30)
    return box(b"trak", box(b"tkhd", fields + bytes(8))
               + box(b"mdia", box(b"hdlr", bytes(8) + handler)))


def keyframe():
    codec = av.CodecContext.create("libx264", "w")
    codec.width, codec.height = 176, 144
    codec.pix_fmt = "yuv420p"
    codec.time_base = Fraction(1, 25)
    codec.options = {"preset": "ultrafast", "tune": "zerolatency"}
    codec.thread_count = 1
    frame = av.VideoFrame.from_image(Image.new("RGB", (176, 144)))
    return b"".join(bytes(packet) for packet in codec.encode(frame) + codec.encode(None))


class PreviewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        network = patch("http.client.socket.create_connection")
        self.connect = network.start()
        self.addCleanup(network.stop)
        self.sock = self.connect.return_value
        self.cancel = Event()

    def fetch(self, video=False, force=False):
        name = "sample.mp4" if video else "test 01.jpg"
        return preview("127.0.0.1:8123", "/DCIM/Camera01/" + name, self.folder, self.cancel,
                       force_remote=force)

    def serve(self, data, changed=False):
        def response(*args):
            request = self.sock.sendall.call_args.args[0]
            start, end = map(int, re.search(rb"Range: bytes=(\d+)-(\d+)", request).groups())
            end = min(end, len(data) - 1)
            tag = "different" if changed and start else "first"
            head = (f"HTTP/1.1 206 Partial Content\r\nETag: \"{tag}\"\r\n"
                    f"Content-Range: bytes {start}-{end}/{len(data)}\r\n"
                    f"Content-Length: {end-start+1}\r\n\r\n")
            return io.BytesIO(head.encode() + data[start:end + 1])
        self.sock.makefile.side_effect = response

    def test_local_first_and_force_remote(self):
        (self.folder / "test 01.jpg").write_bytes(jpeg(orientation=6))
        image = self.fetch()
        self.assertEqual((image.mode, image.size), ("RGB", (450, 600)))
        self.connect.assert_not_called()
        self.serve(jpeg())
        self.assertEqual(self.fetch(force=True).size, (800, 600))
        self.assertIn(b"GET /DCIM/Camera01/test%2001.jpg HTTP/1.1", self.sock.sendall.call_args.args[0])
        self.assertEqual(self.connect.call_args.args[0], ("127.0.0.1", 8123))

    def test_no_local_fallback_if_remote_fails(self):
        (self.folder / "test 01.jpg").write_bytes(jpeg())
        self.connect.side_effect = TimeoutError()
        with self.assertRaises(OSError):
            self.fetch(force=True)

    def test_photo_reassembles_app2_and_applies_main_orientation(self):
        small = jpeg()
        exif = Image.Exif()
        exif[274] = 6
        head = (b"\xff\xd8" + segment(0xe1, exif.tobytes())
                + segment(0xe2, small[:500]) + segment(0xe2, small[500:]))
        self.serve(head + bytes(1_000_000))
        self.assertEqual(self.fetch().size, (450, 600))
        self.connect.assert_called_once()

    def test_video_decodes_length_prefixed_keyframe(self):
        nal = re.split(rb"\x00\x00\x00?\x01", keyframe())
        sample = b"".join(struct.pack(">I", len(block)) + block
                          for block in nal if block and block[0] & 31 in (7, 8, 5))
        head = (struct.pack(">I4s4s", 12, b"ftyp", b"avc1")
                + struct.pack(">I4sQ", 1, b"mdat", len(sample) + 16) + sample)
        self.serve(head + bytes(1_000_000))
        image = self.fetch(video=True)
        self.assertEqual((image.mode, image.size), ("RGB", (176, 144)))
        self.connect.assert_called_once()

    def test_large_idr_exact_range_and_video_rotation(self):
        idr = b"\x65" + bytes(601752)
        units = [b"\x67" + bytes(53), b"\x68" + bytes(4), idr]
        sample = b"".join(struct.pack(">I", len(unit)) + unit for unit in units)
        prefix = box(b"ftyp", b"avc1" + bytes(20))
        mdat_size = 6_000_000_000
        head = prefix + struct.pack(">I4sQ", 1, b"mdat", mdat_size) + sample
        moov_pos = len(prefix) + mdat_size
        moov = box(b"moov", track(b"soun", (1, 0, 0, 1))
                   + track(b"vide", (0, 1, -1, 0)) + box(b"free", bytes(8192)))

        def fragment(host, remote, start, count, cancel, tag=""):
            if start:
                self.assertEqual(tag, '"same"')
            part = moov[:count] if start == moov_pos else head[start:start + count]
            return part, moov_pos + len(moov), '"same"'

        with patch("go3s_preview._read", side_effect=fragment) as read, \
                patch("go3s_preview._h264") as decode:
            self.fetch(video=True)
        self.assertEqual([call.args[2:4] for call in read.call_args_list], [
            (0, 384 * 1024), (384 * 1024, len(head) - 384 * 1024), (moov_pos, 4096)])
        self.assertEqual(decode.call_args.args[1], 270)
        self.assertTrue(decode.call_args.args[0].endswith(idr))

    def test_track_matrix_versions(self):
        for version in (0, 1):
            for matrix, angle in (((1, 0, 0, 1), 0), ((0, -1, 1, 0), 90),
                                  ((-1, 0, 0, -1), 180), ((0, 1, -1, 0), 270)):
                data = box(b"moov", track(b"vide", matrix, version))
                self.assertEqual(_rotation(data), angle)
        self.assertIsNone(_rotation(box(b"moov", track(b"soun", (0, 1, -1, 0)))))

    def test_oversized_idr_cannot_trigger_full_download(self):
        data = box(b"ftyp", b"avc1") + box(b"mdat", b"\0\0\0\1\x67\0\0\0\1\x68"
                                           + struct.pack(">I", 3000000) + b"\x65" + bytes(2999999))
        self.serve(data)
        with self.assertRaises(OSError):
            self.fetch(video=True)
        self.assertEqual(self.connect.call_count, 2)
        for call in self.sock.sendall.call_args_list:
            first, last = map(int, re.search(rb"Range: bytes=(\d+)-(\d+)", call.args[0]).groups())
            self.assertLessEqual(last - first + 1, 512 * 1024)

    def test_video_tail_and_request_budget(self):
        self.serve(bytes(1_000_000) + trailer(keyframe()))
        self.assertEqual(self.fetch(video=True).size, (176, 144))
        requests = [call.args[0] for call in self.sock.sendall.call_args_list]
        self.assertEqual(len(requests), 2)
        self.assertIn(b'If-Range: "first"', requests[1])
        ranges = [re.search(rb"Range: bytes=(\d+)-(\d+)", item).groups() for item in requests]
        self.assertLessEqual(sum(int(end) - int(start) + 1 for start, end in ranges), 896 * 1024)

    def test_photo_tail_and_changed_validator(self):
        data = b"\xff\xd8" + bytes(1_000_000) + trailer(jpeg())
        self.serve(data)
        self.assertEqual(self.fetch().size, (800, 600))
        self.serve(data, changed=True)
        with self.assertRaises(OSError):
            self.fetch()

    def test_no_arbitrary_jpeg_from_video(self):
        self.serve(bytes(500000) + jpeg() + bytes(500000))
        with self.assertRaises(OSError):
            self.fetch(video=True)

    def test_reject_invalid_ranges_and_large_or_redirected_responses(self):
        for reply in (b"206 OK\r\nContent-Range: bytes 1-9/10\r\nContent-Length: 9",
                      b"206 OK\r\nContent-Range: bytes 0-9/10\r\nContent-Length: 3",
                      b"200 OK\r\nContent-Length: 500000000",
                      b"302 Found\r\nLocation: http://example.invalid/"):
            with self.subTest(reply=reply):
                self.connect.reset_mock()
                self.sock.makefile.return_value = io.BytesIO(b"HTTP/1.1 " + reply + b"\r\n\r\n")
                with patch("http.client.HTTPResponse.read1", side_effect=AssertionError):
                    with self.assertRaises(OSError):
                        self.fetch(video=True)
                self.connect.assert_called_once()

    def test_truncated_response(self):
        self.sock.makefile.return_value = io.BytesIO(
            b"HTTP/1.1 206 OK\r\nContent-Range: bytes 0-9/10\r\nContent-Length: 10\r\n\r\nabc")
        with self.assertRaises(OSError):
            self.fetch()

    def test_cancel_and_reject_invalid_path(self):
        with self.assertRaises(ValueError):
            preview("127.0.0.1", "/DCIM/../example.jpg", self.folder, self.cancel)
        self.cancel.set()
        with self.assertRaises(Cancelled):
            self.fetch()
        self.connect.assert_not_called()
