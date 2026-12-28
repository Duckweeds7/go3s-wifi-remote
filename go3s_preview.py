"""GO 3S 原片缩略图。远端最多读取三段，绝不将相机 URL 交给解码器。"""

from __future__ import annotations

import io
import re
import struct
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from threading import Event
from urllib.parse import quote

import av
from PIL import ExifTags, Image, ImageOps

from go3s_transfer import Cancelled, filename

_BOX = (800, 600)
_TAIL = 512 * 1024
_FRAME_LIMIT = 2 * 1024 * 1024
_MAGIC = b"8db42d694ccc418790edff439fe026bf"
_START = b"\x00\x00\x00\x01"
_DECODE = {"max_pixels": "16777216", "err_detect": "explode"}


def _check(cancel: Event) -> None:
    if cancel.is_set():
        raise Cancelled()


def _read(host: str, remote: str, start: int, count: int, cancel: Event,
          validator: str = "") -> tuple[bytes, int, str]:
    """只接受位置、长度一致的片段。忽略 Range 的大文件直接关闭，避免全量下载。"""
    _check(cancel)
    headers = {"Range": f"bytes={start}-{start + count - 1}"}
    if validator:
        headers["If-Range"] = validator
    with closing(HTTPConnection(host, timeout=5)) as conn:
        conn.request("GET", "/" + quote(remote.lstrip("/")), headers=headers)
        with conn.getresponse() as response:
            _check(cancel)
            length = response.getheader("Content-Length")
            if length is not None and not length.isdecimal():
                raise OSError("相机返回的预览长度无效")
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise OSError("相机返回了压缩响应")
            if response.status == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)",
                                     response.getheader("Content-Range", ""), re.I)
                if not match:
                    raise OSError("相机没有返回预览范围")
                first, last, total = map(int, match.groups())
                if first != start or last != min(total, start + count) - 1 or last < first:
                    raise OSError("相机返回的预览范围不符")
                size = last + 1 - first
            elif (response.status == 200 and start == 0 and length is not None
                  and 0 < int(length) <= count and not response.getheader("Content-Range")):
                size = total = int(length)
            else:
                raise OSError(f"相机无法按范围读取预览（HTTP {response.status}）")
            if length is not None and int(length) != size:
                raise OSError("相机返回的预览长度不符")
            tag = response.getheader("ETag", "")
            if not re.fullmatch(r'"[!#-~]*"', tag):
                tag = response.getheader("Last-Modified", "")
            if validator and tag and tag != validator:
                raise OSError("读取预览时素材已变化")
            data = bytearray()
            while len(data) < size:
                _check(cancel)
                chunk = response.read1(min(65536, size - len(data)))
                if not chunk:
                    raise OSError("预览数据不完整")
                data.extend(chunk)
            _check(cancel)
            return bytes(data), total, tag


def _jpeg(source, orientation: int | None = None) -> Image.Image:
    with Image.open(source, formats=("JPEG",)) as image:
        if image.width * image.height > 24_000_000:
            raise OSError("照片尺寸超出预览限制")
        image.draft("RGB", _BOX)
        if orientation is not None:
            image.getexif()[274] = orientation
        result = ImageOps.exif_transpose(image)
        result.thumbnail(_BOX, Image.Resampling.LANCZOS)
        return result.convert("RGB")


def _photo_parts(data: bytes) -> tuple[bytes, bytes, int | None]:
    """按 JPEG 段长拼接 GO 3S 的 APP2，保留 EXIF IFD1 小图作为后备。"""
    if not data.startswith(b"\xff\xd8"):
        raise OSError("不是有效的 JPEG 文件")
    pos = 2
    parts = bytearray()
    small = b""
    orientation = None
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker, size = struct.unpack_from(">BH", data, pos + 1)
        if size < 2 or pos + 2 + size > len(data) or marker in (0xDA, 0xD9):
            break
        payload = data[pos + 4:pos + 2 + size]
        pos += 2 + size
        if marker == 0xE1 and payload.startswith(b"Exif\0\0"):
            exif = Image.Exif()
            exif.load(payload)
            orientation = exif.get(274)
            ifd = exif.get_ifd(ExifTags.IFD.IFD1)
            offset, length = ifd.get(0x201), ifd.get(0x202)
            if isinstance(offset, int) and isinstance(length, int) and offset > 0 and length > 0:
                small = payload[6 + offset:6 + offset + length]
        elif marker == 0xE2 and (parts or payload.startswith(b"\xff\xd8")):
            parts.extend(payload)
            if parts.endswith(b"\xff\xd9"):
                break
    return (bytes(parts) if parts.endswith(b"\xff\xd9") else b""), small, orientation


def _trailer(data: bytes) -> bytes:
    """从 Insta360 v3 尾部目录逆向按长度定位第 2 类记录，不在视频中搜索图片魔数。"""
    if len(data) < 78 or not data.endswith(_MAGIC):
        return b""
    length, version = struct.unpack_from("<II", data, len(data) - 40)
    if version != 3:
        return b""
    pos = len(data) - 72
    limit = max(0, len(data) - length)
    while pos >= limit + 6:
        kind, index, size = struct.unpack_from("<BBI", data, pos - 6)
        start = pos - 6 - size
        if start < limit:
            break
        if (kind, index) == (0, 2):
            return data[start:pos - 6]
        pos = start
    return b""


def _avc_header(data: bytes, total: int) -> tuple[int | None, list[slice]]:
    """定位 mdat 后的 moov 及 SPS / PPS / IDR。只需读到 IDR 的长度和类型。"""
    if len(data) < 24 or data[4:12] != b"ftypavc1":
        return None, []
    pos = int.from_bytes(data[:4], "big")
    if pos < 12 or data[pos + 4:pos + 8] != b"mdat":
        return None, []
    size = int.from_bytes(data[pos:pos + 4], "big")
    header = 8
    if size == 1:
        size = int.from_bytes(data[pos + 8:pos + 16], "big")
        header = 16
    end = pos + size
    if size < header or end > total:
        return None, []
    pos += header
    units = []
    for expected in (7, 8, 5):
        if pos + 5 > len(data):
            return end, []
        size = int.from_bytes(data[pos:pos + 4], "big")
        pos += 4
        if not size or pos + size > min(end, _FRAME_LIMIT) or data[pos] & 31 != expected:
            return end, []
        units.append(slice(pos, pos + size))
        pos += size
    return end, units


def _boxes(data: bytes):
    """按 MP4 子块长度遍历。末块可能只有 4 KiB 窗口内的前缀。"""
    pos = 0
    while pos + 8 <= len(data):
        size, name = struct.unpack_from(">I4s", data, pos)
        header = 8
        if size == 1:
            if pos + 16 > len(data):
                return
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            header = 16
        if size < header:
            return
        yield name, data[pos + header:pos + size]
        pos += size


def _rotation(data: bytes) -> int | None:
    """仅采纳视频轨道的 tkhd 定点旋转矩阵，角度与 PyAV 的逆时针定义一致。"""
    moov = dict(_boxes(data)).get(b"moov", b"")
    for name, payload in _boxes(moov):
        if name != b"trak":
            continue
        track = dict(_boxes(payload))
        handler = dict(_boxes(track.get(b"mdia", b""))).get(b"hdlr", b"")
        tkhd = track.get(b"tkhd", b"")
        if handler[8:12] != b"vide" or not tkhd or tkhd[0] not in (0, 1):
            continue
        offset = 40 if tkhd[0] == 0 else 52
        if len(tkhd) >= offset + 36:
            matrix = struct.unpack_from(">ii4xii", tkhd, offset)
            one = 1 << 16
            return {(one, 0, 0, one): 0, (0, one, -one, 0): 270,
                    (-one, 0, 0, -one): 180, (0, -one, one, 0): 90}.get(matrix)
    return None


def _frame(frame, rotation: int | None = None) -> Image.Image:
    if frame is None or frame.is_corrupt or not frame.key_frame:
        raise OSError("没有完整的视频关键帧")
    rotation = frame.rotation % 360 if rotation is None else rotation
    width, height = _BOX[::-1] if rotation in (90, 270) else _BOX
    ratio = min(1, width / frame.width, height / frame.height)
    image = frame.to_image(width=max(1, round(frame.width * ratio)),
                           height=max(1, round(frame.height * ratio)))
    return image.rotate(rotation, expand=True) if rotation else image


def _h264(data: bytes, rotation: int | None = None) -> Image.Image:
    # GO 3S 的尾部记录可能先带一段私有 NAL，跳到首个 SPS。
    start = data.find(_START + b"\x67")
    if start < 0:
        raise OSError("视频预览缺少 SPS")
    codec = av.CodecContext.create("h264", "r")
    codec.options = _DECODE.copy()
    codec.thread_count = 1
    frames = codec.decode(av.Packet(data[start:])) + codec.decode(None)
    if len(frames) != 1:
        raise OSError("没有唯一的视频预览帧")
    return _frame(frames[0], rotation)


def _local(path: Path, video: bool) -> Image.Image:
    with path.open("rb") as source:
        if not video:
            return _jpeg(source)
        with av.open(source, format="mov") as container:
            if not container.streams.video:
                raise OSError("文件没有视频轨道")
            stream = container.streams.video[0]
            stream.cctx.options = _DECODE.copy()
            return _frame(next(container.decode(video=0), None))


def _remote(host: str, remote: str, video: bool, cancel: Event) -> Image.Image:
    head, total, tag = _read(host, remote, 0, (384 if video else 256) * 1024, cancel)
    def read_more(start: int, count: int) -> bytes:
        chunk, size, _ = _read(host, remote, start, count, cancel, tag)
        if size != total:
            raise OSError("读取预览时素材长度已变化")
        return chunk

    small, orientation, rotation = b"", None, None
    if video:
        moov, units = _avc_header(head, total)
        if units and units[-1].stop > len(head):
            head += read_more(len(head), units[-1].stop - len(head))
        if moov is not None and moov < total:
            size = min(4096, total - moov)
            info = head[moov:moov + size] if moov + size <= len(head) else read_more(moov, size)
            rotation = _rotation(info)
        if units:
            packet = b"".join(_START + head[unit] for unit in units)
            return _h264(packet, rotation)
    else:
        if total == len(head):
            return _jpeg(io.BytesIO(head))
        large, small, orientation = _photo_parts(head)
        if large:
            return _jpeg(io.BytesIO(large), orientation)
    tail = head
    if total > len(head):
        count = min(_TAIL, total - len(head))
        tail = read_more(total - count, count)
        if total == count + len(head):
            tail = head + tail
    payload = _trailer(tail)
    if video and payload:
        return _h264(payload, rotation)
    if not video:
        for data in (payload, small):
            if data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
                return _jpeg(io.BytesIO(data), orientation)
    raise OSError("素材没有可用的内嵌预览")


def preview(host: str, remote: str, folder: Path, cancel: Event, *,
            force_remote: bool = False) -> Image.Image:
    """生成不裁切的 RGB 预览。删除前核对必须使用 force_remote，避免本地同名误判。"""
    _check(cancel)
    name = filename(remote)
    if not name.lower().endswith((".jpg", ".jpeg", ".mp4")):
        raise ValueError("不支持的预览格式")
    video = name.lower().endswith(".mp4")
    local = folder / name
    if not force_remote and local.is_file() and not local.is_symlink():
        try:
            result = _local(local, video)
            _check(cancel)
            return result
        except (OSError, ValueError, av.FFmpegError, Image.DecompressionBombError):
            pass
    try:
        result = _remote(host, remote, video, cancel)
    except (OSError, HTTPException, ValueError, av.FFmpegError, Image.DecompressionBombError) as error:
        _check(cancel)
        raise OSError(f"无法读取相机预览：{error}") from error
    _check(cancel)
    return result
