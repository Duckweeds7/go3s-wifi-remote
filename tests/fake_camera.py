"""仅供本机集成测试的 GO 3S TCP 替身，不读写任何素材。"""

import socket
import socketserver
import struct
import threading
from contextlib import suppress

import go3s_wifi_remote as protocol


BANNER = bytes.fromhex(
    "14000000040000202002ff8a43f4030101000000"
    "10000000040000432002ff8a43f40000"
    "07000000050000"
)


class _Session(socketserver.StreamRequestHandler):
    def handle(self):
        camera = self.server
        camera.connection = self.request
        try:
            if camera.closing:
                return
            self.wfile.write(BANNER)
            while len(prefix := self.rfile.read(4)) == 4:
                size = struct.unpack("<I", prefix)[0] - 4
                if not 1 <= size <= 65536:
                    break
                frame = self.rfile.read(size)
                if len(frame) != size:
                    break
                if frame[0] != protocol.PT_MESSAGE or size < 12:
                    continue
                code = struct.unpack_from("<H", frame, 3)[0]
                status, body = camera.reply(code, frame[12:])
                # 客户端从 12 字节头的 3..4 读响应码，按原序号匹配请求。
                header = frame[:3] + struct.pack("<H", status) + frame[5:12]
                self.wfile.write(struct.pack("<I", 16 + len(body)) + header + body)
        except OSError:
            pass  # 测试可在任意时刻模拟连接中断。
        finally:
            camera.connection = None


class FakeCamera(socketserver.TCPServer):
    """单会话模拟器，使用 with FakeCamera() as camera 启动和回收。"""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Session)
        self.port = self.server_address[1]
        self.commands = []
        self.files = [
            "/DCIM/Camera01/IMG_20261228_114250_00_003.jpg",
            "/DCIM/Camera01/VID_20261228_114128_00_002.mp4",
            "/DCIM/Camera01/IMG_20261228_114030_00_001.jpg",
        ]
        self.recording = False
        self.connection = None
        self.closing = False
        self._thread = threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self.closing = True
        self.drop()
        self.shutdown()
        self.server_close()
        self._thread.join()

    def drop(self):
        conn = self.connection
        if conn is not None:
            with suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)

    def reply(self, code, body):
        self.commands.append(code)
        if code == protocol.CMD_CHECK_AUTHORIZATION:
            return 200, protocol.pb_field_varint(1, 1)
        if code in (protocol.CMD_OPEN_CAMERA_WIFI, protocol.CMD_SET_ACCESS_CAMERA_FILE_STATE):
            return 200, b""
        if code == protocol.CMD_GET_CAPTURE_STATUS:
            # 仅模拟状态切换，不假定真实固件的状态字段定义。
            return 200, protocol.pb_field_varint(1, int(self.recording))
        if code == protocol.CMD_GET_FILE_LIST:
            fields = {key: value for key, wire, value in protocol.pb_decode(body) if wire == 0}
            if not {1, 2, 3} <= fields.keys():
                return 500, b""
            start, limit = fields[2], min(fields[3], 100)
            page = self.files[start:start + limit]
            paths = b"".join(protocol.pb_field_bytes(1, path.encode()) for path in page)
            return 200, paths + protocol.pb_field_varint(2, len(self.files))
        if code == protocol.CMD_START_CAPTURE:
            self.recording = True
            return 200, b""
        if code in (protocol.CMD_TAKE_PICTURE, protocol.CMD_STOP_CAPTURE):
            kind, ext = ("IMG", "jpg") if code == protocol.CMD_TAKE_PICTURE else ("VID", "mp4")
            if code == protocol.CMD_STOP_CAPTURE:
                self.recording = False
            name = f"/DCIM/Camera01/{kind}_20261228_120000_00_{len(self.files)+1:03d}.{ext}"
            self.files.insert(0, name)
            return 200, protocol.pb_field_bytes(1, name.encode())
        return 400, protocol.pb_field_bytes(2, b"unknown msg code.")
