"""GO 3S 素材传输。调用方负责维持已开启 EXPORT 的 TCP 控制会话。"""

from __future__ import annotations

import hashlib
import json
import ntpath
import os
import re
import stat
import time
from contextlib import closing, contextmanager
from email.utils import parsedate_to_datetime
from http.client import HTTPConnection, HTTPResponse, IncompleteRead
from itertools import chain
from pathlib import Path, PureWindowsPath
from threading import Event
from typing import BinaryIO, Callable, Iterable, Iterator
from urllib.parse import quote


class Cancelled(Exception):
    """用户主动暂停传输。"""


class InterruptedDownload(OSError):
    """网络暂时中断。上层恢复控制会话后可重试。"""


class _Restart(Exception):
    """已有断点无法安全续接，重新请求完整文件。"""


def filename(remote: str) -> str:
    """只接受相机文件路径，拒绝路径穿越、Windows 设备名和备用数据流。"""
    parts = remote.removeprefix("/").split("/")
    name = parts[-1]
    reserved = (ntpath.isreserved(name) if hasattr(ntpath, "isreserved")
                else PureWindowsPath(name).is_reserved())
    if (re.search(r'[<>:"\\|?*\x00-\x1f]', remote)
            or any(not part or part.endswith((" ", ".")) for part in parts)
            or reserved):
        raise ValueError("相机返回了无效的素材路径")
    return name


def _paths(host: str, remote: str, dest: Path) -> tuple[Path, Path]:
    key = hashlib.sha256(f"{host}\0{remote.lstrip('/')}".encode()).hexdigest()
    part = dest / f".go3s-{key}.part"
    return part, part.with_suffix(".part.json")


def _identity(path: Path) -> tuple[int, int]:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError(f"拒绝使用链接或异常断点文件：{path.name}")
    return info.st_dev, info.st_ino


def _open(path: Path, mode: str) -> BinaryIO:
    before = None if mode == "x+b" else _identity(path)
    file = path.open(mode)
    try:
        info = os.fstat(file.fileno())
        if (before and before != (info.st_dev, info.st_ino)) or info.st_nlink != 1:
            raise OSError("断点文件已被替换")
        return file
    except BaseException:
        file.close()
        raise


def _state(meta: BinaryIO, part: Path) -> dict:
    try:
        state = json.loads(meta.read(4096))
        size = part.lstat().st_size
        total = state["total"]
        if (state["source"] == part.name and state["file"] == list(_identity(part))
                and (total is None or (type(total) is int and total > 0 and total >= size))
                and isinstance(state["validator"], str)
                and not re.search(r"[\r\n]", state["validator"])):
            return state
    except (ValueError, KeyError, TypeError, FileNotFoundError):
        pass
    raise OSError("断点信息与素材不符，已保留原文件，请更换下载目录")


def has_partial(host: str, remote: str, dest: Path) -> bool:
    """仅报告属于这个地址、相机路径和本地文件的有效断点。"""
    part, sidecar = _paths(host, remote, dest)
    try:
        if (dest / filename(remote)).exists() or not part.exists():
            return False
        with _open(sidecar, "rb") as meta:
            _state(meta, part)
        return part.stat().st_size > 0
    except (OSError, ValueError):
        return False


def _lock(meta: BinaryIO) -> None:
    # 锁随文件句柄关闭自动释放，进程异常退出也不会留下永久锁。
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(meta.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(meta, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        raise OSError("另一个下载任务正在使用该断点") from error


def _record(meta: BinaryIO, state: dict, total: int | None, validator: str) -> None:
    state.update(total=total, validator=validator)
    meta.seek(0)
    meta.write(json.dumps(state).encode())
    meta.truncate()
    meta.flush()


@contextmanager
def _checkpoint(part: Path, sidecar: Path, target: Path):
    """锁住元数据，创建时排他打开，清理时只删除本任务持有的文件。"""
    try:
        meta = _open(sidecar, "x+b")
        new = True
    except FileExistsError:
        meta = _open(sidecar, "r+b")
        new = False
    meta_id = part_id = None
    remove = False
    try:
        with meta:
            _lock(meta)
            meta_id = _identity(sidecar)
            state = {} if new else _state(meta, part)
            with _open(part, "x+b" if new else "r+b") as out:
                part_id = _identity(part)
                if not new and list(part_id) != state["file"]:
                    raise OSError("断点文件已被替换")
                try:
                    if new:
                        state.update(source=part.name, file=list(part_id))
                        _record(meta, state, None, "")
                    yield meta, out, state
                finally:
                    remove = out.seek(0, os.SEEK_END) == 0
            if _identity(part) != part_id:
                raise OSError("断点文件已被替换")
            try:
                if os.name == "nt":
                    part.rename(target)
                else:
                    os.link(part, target)
                    part.unlink()
                state["saved"] = True
            except FileExistsError:
                state["saved"] = False
            remove = True
    finally:
        if remove and part_id and os.path.lexists(part) and _identity(part) == part_id:
            part.unlink()
        if (remove or (new and not part_id)) and meta_id and _identity(sidecar) == meta_id:
            sidecar.unlink()


def _validator(response: HTTPResponse) -> str:
    tag = response.getheader("ETag", "")
    if re.fullmatch(r'"[!#-~\x80-\xff]*"', tag):
        return tag
    modified = response.getheader("Last-Modified", "")
    try:
        if modified and modified.isprintable() and parsedate_to_datetime(modified).tzinfo:
            return modified
    except (ValueError, TypeError, OverflowError):
        pass
    return ""


@contextmanager
def _network(cancel: Event):
    """只转换连接和读取错误。磁盘写入错误不触发网络重连。"""
    if cancel.is_set():
        raise Cancelled()
    try:
        yield
    except (OSError, IncompleteRead) as error:
        if cancel.is_set():
            raise Cancelled() from error
        raise InterruptedDownload(f"素材传输中断（{error}）") from error


def _headers(response: HTTPResponse, start: int | None, state: dict) -> int | None:
    status = response.status
    if status in (408, 429, 500, 502, 503, 504):
        raise InterruptedDownload(f"相机暂时无法下载（HTTP {status}）")
    if status == 416 and start is not None:
        raise _Restart("相机拒绝原断点")
    if status not in (200, 206):
        raise OSError(f"相机下载失败（HTTP {status}）")
    content_type = response.getheader("Content-Type", "").split(";")[0].strip().lower()
    if (content_type in ("text/html", "application/json")
            or response.getheader("Content-Encoding", "identity").lower() != "identity"):
        raise OSError("相机返回的内容不是原始素材")
    length = response.getheader("Content-Length")
    if length is not None and (not length.isdecimal() or int(length) <= 0):
        raise OSError("相机返回的文件长度无效")
    length = int(length) if length is not None else None
    if status == 200:
        if response.getheader("Content-Range") is not None:
            raise OSError("相机返回了无效的完整响应")
        return length
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.getheader("Content-Range", ""), re.I)
    if start is None or not match:
        raise OSError("相机没有返回有效的续传范围")
    first, last, total = map(int, match.groups())
    if (first != start or last < first or last != total - 1
            or (length is not None and length != total - first)):
        raise OSError("相机返回的续传范围或长度不符")
    previous = state["validator"]
    current = _validator(response)
    if (state["total"] not in (None, total) or (previous and current and previous != current)):
        raise _Restart("相机素材已变化")
    return total


def _chunks(response: HTTPResponse, cancel: Event) -> Iterator[bytes]:
    while True:
        with _network(cancel):
            chunk = response.read1(256 * 1024)
        if not chunk:
            return
        yield chunk


def _copy(chunks: Iterable[bytes], out: BinaryIO, offset: int, total: int | None,
          cancel: Event, progress: Callable[[int, int | None], None]) -> None:
    saved = out.seek(0, os.SEEK_END)
    out.seek(offset)
    progress(saved, total)
    last = time.monotonic()
    for chunk in chunks:
        if total is not None and out.tell() + len(chunk) > total:
            raise OSError("相机返回的数据超出文件长度")
        overlap = min(len(chunk), max(0, saved - out.tell()))
        if overlap and chunk[:overlap] != out.read(overlap):
            raise _Restart("断点处的内容已变化")
        out.write(chunk[overlap:])
        now = time.monotonic()
        if now - last >= 0.1 and out.tell() > saved and out.tell() != total:
            progress(out.tell(), total)
            last = now
    size = out.tell()
    if total is not None and size != total:
        raise InterruptedDownload(f"素材下载不完整（收到 {size} 字节，预期 {total} 字节）")
    if not size:
        raise OSError("相机返回了空文件")
    progress(size, total)
    if cancel.is_set():
        raise Cancelled()


def download(host: str, remote: str, dest: Path, cancel: Event,
             progress: Callable[[int, int | None], None], *,
             log: Callable[[str], None] | None = None) -> Path | None:
    """从本地断点继续，返回保存路径。同名文件已存在时跳过并返回 None。"""
    target = dest / filename(remote)
    if cancel.is_set():
        raise Cancelled()
    dest.mkdir(parents=True, exist_ok=True)
    if target.is_dir():
        raise IsADirectoryError(f"存在同名文件夹：{target.name}")
    if os.path.lexists(target):
        return None

    part, sidecar = _paths(host, remote, dest)
    with _checkpoint(part, sidecar, target) as (meta, out, state):
        saved = out.seek(0, os.SEEK_END)
        headers = {}
        start = None
        if saved:
            # 无可靠验证器时重读断点前最多 64 KiB，比对后才允许拼接。
            validator = state["validator"]
            overlap = 0 if validator and saved != state["total"] else min(65536, max(1, saved // 2))
            start = saved - overlap
            headers["Range"] = f"bytes={start}-"
            if validator:
                headers["If-Range"] = validator
        while True:
            try:
                # 直连相机，绕开代理，不跟随重定向。
                with closing(HTTPConnection(host, timeout=12)) as conn:
                    with _network(cancel):
                        conn.request("GET", "/" + quote(remote.lstrip("/")), headers=headers)
                        response = conn.getresponse()
                    with response:
                        total = _headers(response, start, state)
                        chunks = _chunks(response, cancel)
                        if response.status == 200:
                            if saved:
                                if start is not None and log:
                                    log(f"{target.name} 未返回续传范围，改为重新下载")
                                # 重下时等首块到达再放弃原断点，避免无正文或断线丢失进度。
                                first = next(chunks, None)
                                if not first:
                                    raise InterruptedDownload("相机未发送完整文件")
                                if cancel.is_set():
                                    raise Cancelled()
                                chunks = chain((first,), chunks)
                                out.seek(0)
                                out.truncate()
                            _record(meta, state, total, _validator(response))
                            start = 0
                        elif total < saved:
                            raise _Restart("相机素材长度已变化")
                        elif log:
                            log(f"{target.name} 从 {saved:,} 字节处继续下载")
                        _copy(chunks, out, start, total, cancel, progress)
                break
            except _Restart as error:
                if log:
                    log(f"{target.name} {error}，改为重新下载")
                start = None
                headers = {}
    return target if state["saved"] else None
