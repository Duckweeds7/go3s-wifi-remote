#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Insta360 GO 3S Wi-Fi 遥控客户端（非官方，社区逆向协议）

适用前提（无拓展舱 / 用 App 连接的场景）：
  1. GO 3S 单机自带 5GHz Wi-Fi 与 BLE，协议运行在相机本体上，不依赖拓展舱。
  2. 先用手机 Insta360 App 连过一次相机，唤醒并设置 Wi-Fi（SSID 形如 GO 3S XXXXXX.OSC）。
  3. 电脑无线网卡需支持 5GHz；连上相机热点后 IP 通常为 192.168.42.1。
  4. 控制链路走 TCP 6666；HTTP 80 下载素材需保持 TCP 会话并先发
     SET_ACCESS_CAMERA_FILE_STATE(118, EXPORT=2)。GO 3S 单机（无拓展舱）实机验证可用。

协议依据（同族 Insta360 RTMP over TCP 6666）：
  - xaionaro-go/insta360ctl  doc/protocol.md（帧格式、命令码、SYNC、KEEPALIVE）
  - RigacciOrg/insta360-wifi-api（GO 系列 protobuf 命令）
  - Cedric-Hsu/insta360-go3s-mac-import（GO 3S Wi-Fi 实测）
  注意：命令码来自同族 Insta360 协议逆向，已在 GO 3S 单机实机验证拍照/录像/状态/文件列表/HTTP 下载。

用法示例：
  python go3s_wifi_remote.py probe
  python go3s_wifi_remote.py diagnose
  python go3s_wifi_remote.py photo
  python go3s_wifi_remote.py rec --seconds 10
  python go3s_wifi_remote.py status
  python go3s_wifi_remote.py files --all
  python go3s_wifi_remote.py download --dest ./go3s_downloads --new-only
  python go3s_wifi_remote.py stream --seconds 20 --out preview.h264
  python go3s_wifi_remote.py raw --code 15
  python go3s_wifi_remote.py join --ssid MyWiFi --password 12345678
"""

import argparse
import itertools
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Dict, Optional, Tuple

DEFAULT_HOST = "192.168.42.1"
DEFAULT_PORT = 6666

SYNC_PAYLOAD = b"\x06\x00\x00" + b"syNceNdinS"
KEEPALIVE_PAYLOAD = b"\x05\x00\x00"

PT_STREAM = 0x01
PT_MESSAGE = 0x04
PT_KEEPALIVE = 0x05
PT_SYNC = 0x06

CMD_BEGIN = 0
CMD_START_LIVE_STREAM = 1
CMD_STOP_LIVE_STREAM = 2
CMD_TAKE_PICTURE = 3
CMD_START_CAPTURE = 4
CMD_STOP_CAPTURE = 5
CMD_CANCEL_CAPTURE = 6
CMD_SET_OPTIONS = 7
CMD_GET_OPTIONS = 8
CMD_GET_FILE_LIST = 13
CMD_GET_CAPTURE_STATUS = 15
CMD_OPEN_CAMERA_WIFI = 33
CMD_CHECK_AUTHORIZATION = 39
CMD_SET_WIFI_SEIZE_ENABLE = 85
CMD_SET_WIFI_CONNECTION_INFO = 112
CMD_GET_WIFI_CONNECTION_INFO = 113
CMD_SET_ACCESS_CAMERA_FILE_STATE = 118

RESP_OK = 200
RESP_ERROR = 500

NOTIFICATION_NAMES = {
    8195: "BATTERY_UPDATE",
    8196: "BATTERY_LOW",
    8197: "SHUTDOWN",
    8198: "STORAGE_UPDATE",
    8199: "STORAGE_FULL",
    8201: "CAPTURE_STOPPED",
    8208: "CURRENT_CAPTURE_STATUS",
    8215: "CAM_WIFI_START",
    8232: "WIFI_CONNECTION_RESULT",
    8249: "WIFI_SCAN_LIST_CHANGED",
}


# ---------- 最小 protobuf 编解码（零第三方依赖） ----------

def pb_varint(value: int) -> bytes:
    if value < 0:
        value += 1 << 64
    out = bytearray()
    while value > 0x7F:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def pb_field_varint(field: int, value: int) -> bytes:
    return pb_varint((field << 3) | 0) + pb_varint(value)


def pb_field_bytes(field: int, value: bytes) -> bytes:
    return pb_varint((field << 3) | 2) + pb_varint(len(value)) + value


def pb_decode(data: bytes) -> list:
    """返回 [(field_number, wire_type, value), ...]，用于打印响应内容。"""
    fields = []
    i = 0
    n = len(data)
    while i < n:
        key, i = _read_varint(data, i)
        field, wire = key >> 3, key & 0x07
        if field == 0:
            break
        if wire == 0:
            val, i = _read_varint(data, i)
        elif wire == 2:
            length, i = _read_varint(data, i)
            val = data[i:i + length]
            i += length
        elif wire == 1:
            val = data[i:i + 8]
            i += 8
        elif wire == 5:
            val = data[i:i + 4]
            i += 4
        else:
            break
        fields.append((field, wire, val))
    return fields


def _read_varint(data: bytes, pos: int) -> Tuple[int, int]:
    result = 0
    shift = 0
    while pos < len(data):
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift > 70:
            break
    return result, pos


def pb_dump(data: bytes, max_items: int = 24) -> str:
    if not data:
        return "<empty>"
    items = []
    for field, wire, val in pb_decode(data)[:max_items]:
        if wire == 0:
            items.append(f"f{field}={val}")
        elif wire == 2 and len(val) <= 40 and all(32 <= c < 127 for c in val):
            items.append(f"f{field}={val.decode('ascii')!r}")
        else:
            items.append(f"f{field}={val.hex()} ({len(val)}B)")
    return ", ".join(items)


def pb_file_list(body: bytes) -> Tuple[list, int]:
    """解析 GetFileListResp：返回 (uri 列表, total_count)。"""
    uris = []
    total = 0
    for field, wire, val in pb_decode(body):
        if field == 1 and wire == 2:
            try:
                uris.append(val.decode("utf-8"))
            except UnicodeDecodeError:
                uris.append(val.hex())
        elif field == 2 and wire == 0:
            total = val
    return uris, total


# ---------- Windows Wi-Fi 自动重连辅助 ----------

def _netsh(args: list) -> str:
    try:
        # 窗口版在 TCP 未连接时也会查询状态，避免每轮重试弹出控制台。
        r = subprocess.run(["netsh"] + args, capture_output=True, timeout=8,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout.decode("gbk", errors="ignore") + r.stderr.decode("gbk", errors="ignore")
    except Exception:
        return ""


def wifi_status() -> Tuple[str, str]:
    """返回 (SSID, 状态)。非 Windows 返回 ('', '')。"""
    if os.name != "nt":
        return "", ""
    out = _netsh(["wlan", "show", "interfaces"])
    m_ssid = re.search(r"SSID\s*:\s*(.+)", out)
    m_state = re.search(r"状态\s*:\s*(.+)|State\s*:\s*(.+)", out)
    ssid = (m_ssid.group(1).strip() if m_ssid else "")
    state = ""
    if m_state:
        state = (m_state.group(1) or m_state.group(2) or "").strip()
    return ssid, state


def ensure_wifi(verbose: bool = True) -> bool:
    """Windows 下网卡掉线时，用已保存的 GO 3S 配置自动重连热点。"""
    if os.name != "nt":
        return False
    log = print if verbose else (lambda *a, **k: None)
    ssid, state = wifi_status()
    disconnected = any(k in state for k in ("已断开", "disconnected")) or not ssid
    if not disconnected and "GO 3S" in ssid:
        return True
    profiles = _netsh(["wlan", "show", "profiles"])
    name = None
    for line in profiles.splitlines():
        m = re.search(r"(?:所有用户配置文件|All User Profile)\s*:\s*(.+)", line)
        if m and "GO 3S" in m.group(1):
            name = m.group(1).strip()
            break
    if not name:
        log(f"[WIFI] 未找到已保存的 GO 3S 热点配置；当前 SSID={ssid or '无'}，状态={state}")
        return False
    log(f"[WIFI] 当前 SSID={ssid or '无'}，状态={state}，尝试重连已保存热点 {name}")
    out = _netsh(["wlan", "connect", f"name={name}"])
    if "失败" in out or "failed" in out.lower():
        log(f"[WIFI] 重连失败：{out.strip()[:200]}（相机可能已自动关机，请按相机按键唤醒）")
        return False
    for _ in range(15):
        time.sleep(0.8)
        ssid, state = wifi_status()
        if "GO 3S" in ssid and "已断开" not in state and "disconnected" not in state.lower():
            log(f"[WIFI] 已连回 {ssid}（{state}）")
            return True
    log("[WIFI] 等待热点关联超时：相机可能已自动关机或手机仍占着连接，请唤醒相机并关闭手机 App")
    return False


# ---------- TCP 6666 客户端 ----------

class Go3sError(Exception):
    pass


class Pending:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.code: Optional[int] = None
        self.body: bytes = b""


class Go3sClient:
    def __init__(self, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                 timeout: float = 8.0, verbose: bool = True,
                 stream_file: Optional[str] = None,
                 auto_wifi: bool = True) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.verbose = verbose
        self.auto_wifi = auto_wifi
        self.stream_file = stream_file
        self.sock: Optional[socket.socket] = None
        self._send_lock = threading.Lock()
        self._seq = itertools.count(1)
        self._pending: Dict[int, Pending] = {}
        self._sync_event = threading.Event()
        self._stop = threading.Event()
        self._recv_thread: Optional[threading.Thread] = None
        self._ka_thread: Optional[threading.Thread] = None
        self.connect_mode = ""
        self.initial_banner = b""
        self.sync_echo_received = False

    def log(self, msg: str) -> None:
        if self.verbose:
            print(msg, flush=True)

    def connect(self) -> None:
        # GO 3S 实机策略（参考 Cedric-Hsu/insta360-go3s-mac-import）：
        # 相机可能先主动发一段 banner，而不是回显 SYNC；SYNC 也不强制成功。
        # 单机默认 3~5 分钟自动关机会连带关掉 Wi-Fi，Windows 网卡掉线后不会自动连回，
        # 所以首次 TCP 超时先自动重连已保存的 GO 3S 热点并重试。
        attempts = 3 if self.auto_wifi else 1
        last_exc: Optional[Exception] = None
        for i in range(attempts):
            try:
                self.sock = socket.create_connection((self.host, self.port),
                                                     timeout=min(self.timeout, 4.0))
                break
            except TimeoutError as e:
                last_exc = e
                if i + 1 < attempts:
                    self.log(f"[WIFI] 首次连接 {self.host}:{self.port} 超时，"
                             "尝试自动恢复 Wi-Fi 后重试（可先按一下相机按键唤醒）")
                    ensure_wifi(self.verbose)
                    time.sleep(1.0)
            except ConnectionRefusedError as e:
                last_exc = e
                if i + 1 < attempts:
                    ensure_wifi(self.verbose)
                    time.sleep(1.0)
            except OSError as e:
                last_exc = e
                if i + 1 < attempts:
                    ensure_wifi(self.verbose)
                    time.sleep(1.0)
        else:
            ssid, state = wifi_status()
            raise Go3sError(
                f"连接 {self.host}:{self.port} 失败（{type(last_exc).__name__}，TCP 未进入握手阶段）。\n"
                f"  当前 Wi-Fi: SSID={ssid or '无'}，状态={state}\n"
                "  常见原因与处理：\n"
                "  1) GO 3S 单机默认 3/5 分钟自动关机，Wi-Fi 一并关闭 → 按相机按键唤醒，"
                "或先在 App 里把「自动关机」设为「从不」；\n"
                "  2) 手机 App 占着相机连接 → 彻底关闭手机 App 的相机连接及手机 Wi-Fi/蓝牙；\n"
                "  3) 运行 python go3s_wifi_remote.py probe 查看热点与端口状态。"
            )
        self._stop.clear()
        self._sync_event.clear()
        self.connect_mode = ""
        self.initial_banner = b""
        self.sync_echo_received = False

        # 1) 先监听相机主动下发的 banner（0.8s）
        self.sock.settimeout(0.3)
        deadline = time.monotonic() + 0.8
        while time.monotonic() < deadline:
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            self.initial_banner += chunk
        self.sock.settimeout(None)
        self._recv_thread = threading.Thread(target=self._recv_loop, daemon=True)
        self._recv_thread.start()

        if self.initial_banner:
            self.connect_mode = "banner"
            self.log(f"[OK] 已连接 {self.host}:{self.port}，收到相机 banner "
                     f"{len(self.initial_banner)}B: {self.initial_banner[:48].hex()}")
        else:
            # 2) 无 banner 时尝试 SYNC，每轮同时发 KEEPALIVE，共 3 轮
            for _ in range(3):
                self._send_frame(SYNC_PAYLOAD)
                self._send_frame(KEEPALIVE_PAYLOAD)
                if self._sync_event.wait(1.0):
                    self.sync_echo_received = True
                    self.connect_mode = "sync"
                    break
            if self.sync_echo_received:
                self.log(f"[OK] 已连接 {self.host}:{self.port}，SYNC 握手成功")
            else:
                self.connect_mode = "no_response"
                self.log(f"[WARN] 已连上 {self.host}:{self.port}，但未收到 SYNC 回显/banner；"
                         "仍尝试会话预热（GO 3S 常见）")

        # 3) 会话预热：BEGIN + OPEN_CAMERA_WIFI
        self._run_warmup()
        self._ka_thread = threading.Thread(target=self._keepalive_loop, daemon=True)
        self._ka_thread.start()

    def _run_warmup(self) -> None:
        for code in (CMD_BEGIN, CMD_OPEN_CAMERA_WIFI):
            try:
                rc, _ = self.command(code, b"", timeout=2.0)
                self.log(f"[WARMUP] code {code} -> resp={rc}")
            except Go3sError as e:
                self.log(f"[WARMUP] code {code} -> {e}")
        # GO 3S banner 模式下需确认授权，否则后续命令可能无响应
        try:
            rc, body = self.command(CMD_CHECK_AUTHORIZATION, pb_field_bytes(1, b""), timeout=3.0)
            self.log(f"[WARMUP] CHECK_AUTHORIZATION -> resp={rc} | {pb_dump(body)}")
        except Go3sError as e:
            self.log(f"[WARMUP] CHECK_AUTHORIZATION -> {e}")
        # 打开导出文件访问状态（118 EXPORT=2），GET_FILE_LIST 与 HTTP 下载均需要
        try:
            rc, body = self.command(CMD_SET_ACCESS_CAMERA_FILE_STATE,
                                    pb_field_varint(1, 2), timeout=3.0)
            self.log(f"[WARMUP] SET_ACCESS_CAMERA_FILE_STATE(EXPORT) -> resp={rc}")
        except Go3sError as e:
            self.log(f"[WARMUP] SET_ACCESS_CAMERA_FILE_STATE -> {e}")

    def prepare_file_access(self) -> None:
        self.command(CMD_SET_ACCESS_CAMERA_FILE_STATE, pb_field_varint(1, 2), timeout=5.0)

    def close(self) -> None:
        self._stop.set()
        if self.sock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def __enter__(self) -> "Go3sClient":
        self.connect()
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def _send_frame(self, payload: bytes) -> None:
        frame = struct.pack("<I", 4 + len(payload)) + payload
        with self._send_lock:
            if not self.sock:
                raise Go3sError("连接已关闭")
            self.sock.sendall(frame)

    def _keepalive_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._send_frame(KEEPALIVE_PAYLOAD)
            except (OSError, Go3sError):
                break
            self._stop.wait(2.0)

    def _recv_exact(self, n: int) -> Optional[bytes]:
        assert self.sock is not None
        buf = bytearray()
        while len(buf) < n and not self._stop.is_set():
            try:
                chunk = self.sock.recv(n - len(buf))
            except OSError:
                return None
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf) if len(buf) == n else None

    def _recv_loop(self) -> None:
        while not self._stop.is_set():
            head = self._recv_exact(4)
            if head is None:
                break
            total = struct.unpack("<I", head)[0]
            if total < 5 or total > 16 * 1024 * 1024:
                self.log(f"[WARN] 异常帧长度 {total}，跳过")
                break
            payload = self._recv_exact(total - 4)
            if payload is None:
                break
            self._dispatch(payload)
        for p in self._pending.values():
            p.event.set()

    def _dispatch(self, payload: bytes) -> None:
        ptype = payload[0]
        if ptype == PT_SYNC:
            if payload == SYNC_PAYLOAD:
                self._sync_event.set()
            return
        if ptype == PT_KEEPALIVE:
            return
        if ptype == PT_STREAM:
            self._handle_stream(payload)
            return
        if ptype not in (PT_MESSAGE, PT_SYNC):
            self.log(f"[RAW] 未识别帧 type=0x{ptype:02x} len={len(payload)} {payload[:48].hex()}")
            return
        if len(payload) < 12:
            return
        code = struct.unpack_from("<H", payload, 3)[0]
        content_type = payload[5]
        seq = payload[6] | (payload[7] << 8) | (payload[8] << 16)
        body = payload[12:]
        if seq != 0 and seq in self._pending:
            p = self._pending[seq]
            p.code, p.body = code, body
            p.event.set()
            return
        name = NOTIFICATION_NAMES.get(code, "NOTIFICATION")
        self.log(f"[NOTIFY] {code} {name} | seq={seq} | {pb_dump(body)}")

    def _handle_stream(self, payload: bytes) -> None:
        # STREAM 头：01 00 00 + stream_type(1) + timestamp_us(8 LE) + data
        if len(payload) < 12:
            return
        stream_type = payload[3]
        ts_us = struct.unpack_from("<Q", payload, 4)[0]
        data = payload[12:]
        if stream_type == 0x20 and self.stream_file and data:
            with open(self.stream_file, "ab") as f:
                f.write(data)
        elif self.verbose and stream_type != 0x20:
            self.log(f"[STREAM] type=0x{stream_type:02x} ts={ts_us} {len(data)}B")

    def build_message(self, code: int, body: bytes = b"", seq: Optional[int] = None) -> bytes:
        if seq is None:
            seq = next(self._seq)
        header = bytes([PT_MESSAGE, 0, 0])
        header += struct.pack("<H", code)
        header += bytes([0x02])
        header += bytes([seq & 0xFF, (seq >> 8) & 0xFF, (seq >> 16) & 0xFF])
        header += bytes([0x80, 0, 0])
        return header + body

    def command(self, code: int, body: bytes = b"", timeout: Optional[float] = None,
                expect_body: bool = True) -> Tuple[int, bytes]:
        seq = next(self._seq)
        p = Pending()
        self._pending[seq] = p
        try:
            self._send_frame(self.build_message(code, body, seq))
            if not p.event.wait(timeout or self.timeout):
                raise Go3sError(f"命令 {code} 响应超时")
            if p.code == RESP_ERROR:
                raise Go3sError(f"命令 {code} 被相机拒绝 (500): {p.body.hex()}")
            if expect_body and p.code != RESP_OK and p.code not in NOTIFICATION_NAMES:
                self.log(f"[INFO] 命令 {code} 返回码 {p.code}: {pb_dump(p.body)}")
            return p.code, p.body
        finally:
            self._pending.pop(seq, None)

    # ---------- 常用遥控命令 ----------

    def take_picture(self) -> Tuple[int, bytes]:
        return self.command(CMD_TAKE_PICTURE)

    def start_capture(self) -> Tuple[int, bytes]:
        return self.command(CMD_START_CAPTURE)

    def stop_capture(self) -> Tuple[int, bytes]:
        return self.command(CMD_STOP_CAPTURE)

    def cancel_capture(self) -> Tuple[int, bytes]:
        return self.command(CMD_CANCEL_CAPTURE)

    def get_capture_status(self) -> Tuple[int, bytes]:
        return self.command(CMD_GET_CAPTURE_STATUS)

    def get_file_list(self, body: Optional[bytes] = None, start: int = 0,
                      limit: int = 100, media_type: int = 2) -> Tuple[int, bytes]:
        if body is None:
            # GetFileList: f1=media_type(2=VIDEO_AND_PHOTO), f2=start, f3=limit
            body = (pb_field_varint(1, media_type)
                    + pb_field_varint(2, start)
                    + pb_field_varint(3, limit))
        return self.command(CMD_GET_FILE_LIST, body, timeout=max(self.timeout, 15.0))

    def get_options(self, body: bytes = b"") -> Tuple[int, bytes]:
        return self.command(CMD_GET_OPTIONS, body)

    def start_live_stream(self, resolution: int = 29, bitrate: int = 40,
                          enable_audio: bool = False) -> Tuple[int, bytes]:
        body = pb_field_varint(2, 1)                 # enable_video
        body += pb_field_varint(6, bitrate)          # video_bitrate
        body += pb_field_varint(7, resolution)       # 29=1920x1080@30, 9=1440x720@30, 18=480x240@30
        if enable_audio:
            body += pb_field_varint(1, 1)
        return self.command(CMD_START_LIVE_STREAM, body)

    def stop_live_stream(self) -> Tuple[int, bytes]:
        return self.command(CMD_STOP_LIVE_STREAM)

    def set_wifi_connection_info(self, ssid: str, password: str) -> Tuple[int, bytes]:
        info = pb_field_bytes(1, ssid.encode("utf-8"))
        info += pb_field_bytes(3, password.encode("utf-8"))
        body = pb_field_bytes(1, info)
        return self.command(CMD_SET_WIFI_CONNECTION_INFO, body)

    def get_wifi_connection_info(self) -> Tuple[int, bytes]:
        return self.command(CMD_GET_WIFI_CONNECTION_INFO)

    def diagnose(self) -> None:
        self.log(f"[INFO] connect_mode={self.connect_mode}, sync_echo={self.sync_echo_received}, "
                 f"banner={len(self.initial_banner)}B")
        tests = [
            (CMD_GET_CAPTURE_STATUS, "GET_CAPTURE_STATUS", b""),
            (CMD_GET_OPTIONS, "GET_OPTIONS", b""),
            (CMD_GET_WIFI_CONNECTION_INFO, "GET_WIFI_CONNECTION_INFO", b""),
            (CMD_CHECK_AUTHORIZATION, "CHECK_AUTHORIZATION", pb_field_bytes(1, b"")),
            (CMD_GET_FILE_LIST, "GET_FILE_LIST",
             pb_field_varint(1, 2) + pb_field_varint(2, 0) + pb_field_varint(3, 100)),
        ]
        ok = 0
        for code, label, body in tests:
            try:
                rc, b = self.command(code, body, timeout=4.0)
                ok += 1
                self.log(f"[OK] {label} (code {code}) -> resp={rc} | {pb_dump(b)}")
            except Go3sError as e:
                self.log(f"[--] {label} (code {code}) -> {e}")
        self.log(f"[RESULT] {ok}/{len(tests)} 条命令有响应")
        if ok == 0:
            self.log("[DIAG] 全无响应时依次排查：1) 相机是否唤醒（单机闲置会自动休眠）；")
            self.log("       2) 手机 App 是否已连过并开启相机 Wi-Fi 文件访问/闪传会话；")
            self.log("       3) PowerShell 跑 Test-NetConnection 192.168.42.1 -Port 6666 看端口是否通。")


def iter_remote_files(client: "Go3sClient", start: int = 0, page_size: int = 100,
                      max_pages: Optional[int] = 1, body_override: Optional[bytes] = None) -> Tuple[list, int]:
    """分页拉取远端路径；返回 (paths, total_count)。"""
    all_paths: list = []
    total = 0
    page = 0
    cur = start
    while max_pages is None or page < max_pages:
        page += 1
        body = body_override if body_override is not None else None
        rc, resp = client.get_file_list(body=body, start=cur, limit=page_size)
        if rc != RESP_OK:
            break
        paths, t = pb_file_list(resp)
        total = t or total
        all_paths.extend(paths)
        cur += len(paths)
        if not paths or len(paths) < page_size or (total and cur >= total):
            break
    return all_paths, total


def main() -> int:
    parser = argparse.ArgumentParser(description="Insta360 GO 3S Wi-Fi 遥控（TCP 6666）")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"相机 IP，默认 {DEFAULT_HOST}")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="相机端口，默认 6666")
    parser.add_argument("--timeout", type=float, default=8.0, help="命令超时秒数")
    parser.add_argument("-q", "--quiet", action="store_true", help="减少输出")
    parser.add_argument("--no-wifi-fix", action="store_true", help="关闭 Windows Wi-Fi 自动重连")

    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("probe", help="检查 Wi-Fi 与相机 6666/80 端口状态（不建立会话）")
    sub.add_parser("diagnose", help="探测握手与基本命令")
    sub.add_parser("photo", help="拍一张照片")

    p_rec = sub.add_parser("rec", help="开始录像（可选 --seconds 后自动停止）")
    p_rec.add_argument("--seconds", type=float, default=0, help="录像时长，0 表示一直录")

    sub.add_parser("status", help="查询拍摄状态")
    p_files = sub.add_parser("files", help="获取相机文件列表（自动分页）")
    p_files.add_argument("--body", default="", help="可选 protobuf 请求体十六进制（覆盖默认）")
    p_files.add_argument("--start", type=int, default=0)
    p_files.add_argument("--limit", type=int, default=100)
    p_files.add_argument("--all", action="store_true", help="自动翻页取全部分页")
    p_dl = sub.add_parser("download", help="通过 HTTP 80 下载素材（需保持 TCP 会话）")
    p_dl.add_argument("--dest", default="go3s_downloads", help="本地保存目录")
    p_dl.add_argument("--ext", default=".jpg,.mp4", help="逗号分隔的扩展名过滤，留空表示全部")
    p_dl.add_argument("--new-only", action="store_true", help="跳过本地已存在的文件")
    p_dl.add_argument("--limit", type=int, default=100, help="最多下载多少个")
    p_opts = sub.add_parser("options", help="查询相机参数")
    p_opts.add_argument("--body", default="", help="可选 protobuf 请求体十六进制")

    p_stream = sub.add_parser("stream", help="拉取实时预览流（H.264/H.265 裸流）")
    p_stream.add_argument("--seconds", type=float, default=15)
    p_stream.add_argument("--out", default="preview.h264")
    p_stream.add_argument("--resolution", type=int, default=29,
                          help="29=1080p30, 9=1440x720p30, 18=480x240p30")

    p_raw = sub.add_parser("raw", help="发送任意命令码")
    p_raw.add_argument("--code", type=int, required=True)
    p_raw.add_argument("--body", default="", help="protobuf 请求体十六进制")

    p_join = sub.add_parser("join", help="让相机加入现有 Wi-Fi（成功后相机 AP 会关闭）")
    p_join.add_argument("--ssid", required=True)
    p_join.add_argument("--password", required=True)

    args = parser.parse_args()
    stream_file = args.out if args.action == "stream" else None
    if stream_file and os.path.exists(stream_file):
        os.remove(stream_file)

    client = Go3sClient(host=args.host, port=args.port, timeout=args.timeout,
                        verbose=not args.quiet, stream_file=stream_file,
                        auto_wifi=not args.no_wifi_fix)

    try:
        if args.action == "probe":
            ssid, state = wifi_status()
            print(f"Wi-Fi: SSID={ssid or '无'} | 状态={state or '未知'}")
            for port in (args.port, 80):
                try:
                    with socket.create_connection((args.host, port), timeout=2.0):
                        print(f"TCP {args.host}:{port} -> 通")
                except Exception as e:
                    print(f"TCP {args.host}:{port} -> 不通 ({type(e).__name__})")
            if args.host == DEFAULT_HOST and not args.no_wifi_fix:
                print("尝试自动重连 GO 3S 热点...")
                ensure_wifi(True)
                for port in (args.port, 80):
                    try:
                        with socket.create_connection((args.host, port), timeout=2.0):
                            print(f"重连后 TCP {args.host}:{port} -> 通")
                    except Exception as e:
                        print(f"重连后 TCP {args.host}:{port} -> 不通 ({type(e).__name__})")
            return 0
        client.connect()
        if args.action == "diagnose":
            client.diagnose()
        elif args.action == "photo":
            rc, body = client.take_picture()
            print(f"拍照命令 -> resp={rc} | {pb_dump(body)}")
        elif args.action == "rec":
            rc, body = client.start_capture()
            print(f"开始录像 -> resp={rc} | {pb_dump(body)}")
            if args.seconds > 0:
                time.sleep(args.seconds)
                rc, body = client.stop_capture()
                print(f"停止录像 -> resp={rc} | {pb_dump(body)}")
        elif args.action == "status":
            rc, body = client.get_capture_status()
            print(f"拍摄状态 -> resp={rc} | {pb_dump(body)}")
        elif args.action == "files":
            body_override = bytes.fromhex(args.body) if args.body else None
            paths, total = iter_remote_files(
                client, start=args.start, page_size=args.limit,
                max_pages=None if args.all else 1, body_override=body_override)
            print(f"文件列表 -> {len(paths)} 个（相机总数 {total}）")
            for p in paths:
                print(" ", p)
        elif args.action == "download":
            os.makedirs(args.dest, exist_ok=True)
            exts = [e.strip().lower() for e in args.ext.split(",") if e.strip()]
            paths, total = iter_remote_files(client, page_size=100, max_pages=None)
            print(f"相机共有 {len(paths)} 个文件（总数 {total}）")
            done = 0
            for remote in paths:
                if done >= args.limit:
                    break
                if exts and not remote.lower().endswith(tuple(exts)):
                    continue
                name = os.path.basename(remote)
                local = os.path.join(args.dest, name)
                if args.new_only and os.path.exists(local) and os.path.getsize(local) > 0:
                    print(f"[SKIP] {name}")
                    continue
                url = f"http://{args.host}{remote if remote.startswith('/') else '/' + remote}"
                try:
                    with urllib.request.urlopen(url, timeout=60) as r:
                        data = r.read()
                    with open(local, "wb") as f:
                        f.write(data)
                    print(f"[OK] {name} ({len(data)} bytes)")
                    done += 1
                except Exception as e:
                    print(f"[FAIL] {remote} -> {type(e).__name__}: {e}")
            print(f"已下载 {done} 个文件到 {args.dest}")
        elif args.action == "options":
            rc, body = client.get_options(bytes.fromhex(args.body))
            print(f"相机参数 -> resp={rc} | {pb_dump(body, max_items=200)}")
        elif args.action == "stream":
            rc, body = client.start_live_stream(resolution=args.resolution)
            print(f"开始拉流 -> resp={rc} | {pb_dump(body)}")
            try:
                time.sleep(args.seconds)
            finally:
                try:
                    client.stop_live_stream()
                except Go3sError:
                    pass
            size = os.path.getsize(args.out) if os.path.exists(args.out) else 0
            print(f"预览流已保存至 {args.out} ({size} 字节)，可用 ffplay -f h264 {args.out} 播放")
        elif args.action == "raw":
            rc, body = client.command(args.code, bytes.fromhex(args.body))
            print(f"命令 {args.code} -> resp={rc} | raw={body.hex()} | {pb_dump(body, max_items=200)}")
        elif args.action == "join":
            rc, body = client.set_wifi_connection_info(args.ssid, args.password)
            print(f"入网命令 -> resp={rc} | {pb_dump(body)}（相机将关闭自身 AP，连接会断开）")
        return 0
    except Go3sError as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已中断")
        return 130
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
