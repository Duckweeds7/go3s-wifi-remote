"""窗口版单相机会话。拍摄和状态查询串行，下载期间也可检测控制连接。"""

from __future__ import annotations

import re
import time
from contextlib import nullcontext
from http.client import HTTPException
from itertools import count
from pathlib import Path
from threading import Event, RLock, Thread
from typing import Callable

import go3s_wifi_remote as api
from go3s_network import Hotspot
from go3s_transfer import Cancelled, InterruptedDownload, download, filename


class RecoveryFailed(ConnectionError):
    """自动恢复已关闭或用户已停止重连，界面不可再发起第二轮重试。"""


class BatchDeleteError(Exception):
    """批量删除停止。只计入已逐项核对成功的 URI，禁止自动补发。"""

    def __init__(self, reason: str, confirmed: tuple[str, ...], *, cancelled: bool = False):
        super().__init__(reason)
        self.confirmed = confirmed
        self.cancelled = cancelled


def _retries(delays):
    """前几次快速重试，达到最大间隔后保持低频等待。"""
    for attempt in count(1):
        yield attempt, delays[min(attempt, len(delays)) - 1]


def checked(reply: tuple[int, bytes], action: str) -> bytes:
    code, body = reply
    if code is None:
        raise ConnectionError("控制连接已断开")
    if code != api.RESP_OK:
        raise api.Go3sError(f"{action}未成功（相机返回 {code}）")
    return body


class _Link(api.Go3sClient):
    """一次 TCP 连接独享自己的收包线程、序号和等待队列。"""

    ACTIVE_INTERVAL = 10.0
    PROBE_TIMEOUT = 2.0
    RETRY_INTERVAL = 2.0

    def __init__(self, host, port, logger):
        super().__init__(host, port, verbose=False, auto_wifi=False)
        self.log = logger
        self.received = time.monotonic()
        self.last_ok = 0.0
        self.stop_at = None
        self._commands = RLock()
        self._closing = RLock()

    def command(self, code, body=b"", timeout=None, expect_body=True):
        with self._commands:
            result = super().command(code, body, timeout, expect_body)
            if result[0] == api.RESP_OK:
                self.last_ok = time.monotonic()
            return result

    def close(self):
        # 检测线程超时和用户手动断开可能同时发生。
        with self._closing:
            super().close()

    def monitor(self, active: Event):
        """与协议自带的 2 秒心跳并行。普通心跳和推送不能替代命令应答。"""
        delay = self.ACTIVE_INTERVAL
        missed_at = last_log = 0.0
        while not self._stop.wait(delay):
            if not self.alive():
                return
            now = time.monotonic()
            if not active.is_set() and not missed_at:
                # 关闭主动保活时仍保留上一版的静默检测。
                remaining = 12 - (now - self.received)
                if remaining > 0:
                    delay = min(remaining, self.ACTIVE_INTERVAL)
                    continue
            delay = self.RETRY_INTERVAL
            # 给拍摄、分页等用户操作让路，不在定时停录前抢占控制连接。
            if self.stop_at and self.stop_at - now < self.PROBE_TIMEOUT + 1:
                continue
            if not self._commands.acquire(blocking=False):
                continue
            try:
                if self._stop.is_set():
                    return
                if self.last_ok > missed_at:
                    missed_at = 0.0
                try:
                    code, _ = self.command(api.CMD_GET_CAPTURE_STATUS, timeout=self.PROBE_TIMEOUT)
                except (api.Go3sError, OSError) as error:
                    if self._stop.is_set():
                        return
                    # 固件明确拒绝查询时，仍能证明 TCP 有来回，避免打断拍摄。
                    if isinstance(error, api.Go3sError) and "(500)" in str(error):
                        self.log("相机暂时拒绝状态查询，保持当前连接")
                        missed_at = 0.0
                        delay = self.ACTIVE_INTERVAL
                        continue
                    if missed_at:
                        self.log("连续两次状态查询无应答，关闭失效的控制连接")
                        self.close()
                        return
                    self.log("状态查询无应答，稍后复查")
                    missed_at = time.monotonic()
                    continue
                if code is None:
                    return
                if code == api.RESP_OK:
                    if not last_log or missed_at or now - last_log >= 60:
                        latency = int((self.last_ok - now) * 1000)
                        self.log(f"相机状态查询正常（15 → 200，{latency} ms）")
                        last_log = now
                else:
                    self.log(f"相机状态查询返回 {code}，保持当前连接")
                missed_at = 0.0
                delay = self.ACTIVE_INTERVAL
            finally:
                self._commands.release()

    def _dispatch(self, payload):
        self.received = time.monotonic()
        super()._dispatch(payload)

    def _recv_loop(self):
        try:
            super()._recv_loop()
        finally:
            if not self._stop.is_set():
                age = time.monotonic() - self.received
                self.log(f"TCP 接收中断，距上次收到相机数据 {age:.1f} 秒")

    def _run_warmup(self):
        if self.initial_banner == bytes.fromhex("08000000b0000001"):
            raise api.Go3sError("手机可能正在占用相机。请断开 Insta360 App 后重试。")
        super()._run_warmup()

    def alive(self) -> bool:
        return bool(self.sock and self._recv_thread and self._recv_thread.is_alive()
                    and self._ka_thread and self._ka_thread.is_alive())


class Camera:
    """一次相机连接的生命周期。重连只重建会话，不重放拍摄操作。"""

    RETRY_DELAYS = (1, 2, 4, 6, 8, 10, 15)
    DOWNLOAD_DELAYS = (1, 2, 4, 8, 15)

    def __init__(self, host: str, port: int, logger: Callable[[str], None], *,
                 auto_reconnect=True, switch_network=False, notice=None, keep_awake=True):
        self.host, self.port, self.log = host, port, logger
        self.auto_reconnect = auto_reconnect
        self.switch_network = switch_network
        self.notice = notice or logger
        self.hotspot = None
        self.link = _Link(host, port, logger)
        self.recovering = Event()
        self._active = Event()
        self.set_keep_awake(keep_awake)

    def set_keep_awake(self, enabled: bool):
        if enabled:
            self._active.set()
        else:
            self._active.clear()

    def open(self):
        track_wifi = self.host == api.DEFAULT_HOST
        if track_wifi:
            self.hotspot = Hotspot.current()
        self._connect()
        if track_wifi:
            # Windows 刚关联时第一次查询可能还没有 SSID。只在初次握手成功时补查。
            self.hotspot = self.hotspot or Hotspot.current()
            if self.hotspot:
                self.log("已识别本次连接的相机热点和网卡")
            else:
                self.log("未识别本次相机热点，无法自动切回 Wi-Fi")

    def open_saved(self, hotspot: Hotspot, cancel: Event):
        """启动搜索独立于掉线重连开关，只尝试已成功连接过的热点。"""
        if self.host != api.DEFAULT_HOST or not hotspot:
            raise ValueError("没有可自动连接的相机热点")
        self.hotspot = hotspot
        self._retry_connection(cancel, startup=True)

    def _connect(self):
        try:
            self.link.connect()
            self.check_status()
            Thread(target=self.link.monitor, args=(self._active,),
                   name="GO3S-状态保活", daemon=True).start()
        except Exception:
            self.close()
            raise

    def alive(self) -> bool:
        return self.link.alive()

    def close(self):
        self.link.close()

    def recover(self, cancel: Event):
        if not self.auto_reconnect:
            raise RecoveryFailed("相机连接已断开，自动重连已关闭")
        self._retry_connection(cancel, startup=False)

    def _retry_connection(self, cancel: Event, *, startup: bool):
        self.recovering.set()
        try:
            self.close()
            waiting = "等待相机连接"
            if startup:
                waiting = "正在搜索上次连接的 GO 3S"
            elif self.hotspot and not cancel.is_set():
                self.notice("连接中断，正在检查原相机热点…")
                waiting = self.hotspot.diagnosis()
            elif self.host == api.DEFAULT_HOST:
                waiting = "请手动连回原热点，程序正在等待相机"

            def wifi_status(message):
                nonlocal waiting
                waiting = message
                self.notice(message)

            delays = (0, *self.RETRY_DELAYS) if startup else self.RETRY_DELAYS
            action = "自动连接" if startup else "重连"
            for attempt, delay in _retries(delays):
                if cancel.is_set():
                    break
                if delay:
                    self.notice(f"{waiting}  ·  {delay} 秒后重试（第 {attempt} 次）")
                if cancel.wait(delay):
                    break
                if self.hotspot and not self.hotspot.restore(cancel, wifi_status, self.switch_network):
                    continue
                if cancel.is_set():
                    break
                self.log(f"第 {attempt} 次{action}，正在建立相机 TCP 会话")
                self.link = _Link(self.host, self.port, self.log)
                try:
                    self._connect()
                except (OSError, api.Go3sError) as exc:
                    detail = str(exc).splitlines() or [type(exc).__name__]
                    self.log(f"{action}未成功  {detail[0]}")
                    if "手机可能" in str(exc):
                        waiting = "手机可能正在占用相机，请断开手机 App"
                    elif self.hotspot:
                        waiting = "已连上原热点，等待相机响应"
                    continue
                if cancel.is_set():
                    self.close()
                    break
                if not startup:
                    self.notice("已重新连接相机")
                return
            raise RecoveryFailed("已停止搜索" if startup else "已停止重连")
        finally:
            self.recovering.clear()

    def check_status(self):
        data = checked(self.link.get_capture_status(), "查询状态")
        self.log(f"拍摄状态 (15) → 200   {api.pb_dump(data)}")

    def capture(self, operation: str):
        name, command = {
            "photo": ("拍照", self.link.take_picture),
            "start": ("开始录像", self.link.start_capture),
            "stop": ("停止录像", self.link.stop_capture),
        }[operation]
        data = checked(command(), name)
        self.log(f"{name} → 200   {api.pb_dump(data)}")
        return time.monotonic()

    @staticmethod
    def deletable(path: str) -> bool:
        return bool(re.fullmatch(r"/?DCIM/Camera01/[a-zA-Z0-9_-]+\.(?:jpg|jpeg|mp4)", path, re.I))

    def delete_one(self, path: str, preview_link) -> list[str]:
        """只对本次会话预览过的一条确切 URI 发一次请求。失败和超时均不重试。"""
        if not self.deletable(path):
            raise ValueError("不支持删除此路径")
        if preview_link is not self.link or not self.alive():
            raise ValueError("相机连接已变化，请重新预览")
        return self._delete_checked(path, preview_link, self.media(strict=True))

    def delete_batch(self, paths: tuple[str, ...], preview_link, cancel: Event,
                     progress: Callable[[str], None]) -> list[str]:
        """核对整组选项后按预览顺序逐项发送，任何不确定结果都停止本批次。"""
        confirmed = []
        try:
            if cancel.is_set():
                raise Cancelled("已停止批量删除")
            paths = tuple(paths)
            if not paths or not all(isinstance(p, str) and p.isascii() and self.deletable(p)
                                    for p in paths):
                raise ValueError("请选择有效的相机原片路径")
            if len({p.lstrip("/").lower() for p in paths}) != len(paths):
                raise ValueError("选中的原片有重复路径，请重新选择")
            if not callable(progress):
                raise ValueError("缺少批量删除进度回调")
            if preview_link is not self.link or not self.alive():
                raise ValueError("相机连接已变化，请重新预览")
            media = self.media(strict=True)
            if not set(paths).issubset(media):
                raise ValueError("选中的原片已不在相机列表中，请刷新并重新预览")
            for path in paths:
                if cancel.is_set():
                    raise Cancelled("已停止批量删除")
                media = self._delete_checked(path, preview_link, media, cancel)
                confirmed.append(path)
                progress(path)
            return media
        except Exception as error:
            raise BatchDeleteError(str(error) or type(error).__name__, tuple(confirmed),
                                   cancelled=isinstance(error, Cancelled)) from error

    def _delete_checked(self, path, preview_link, before, cancel=None):
        if path not in before or preview_link is not self.link:
            raise ValueError("素材列表有变化，请刷新并重新预览")
        # DeleteFiles.uri 和 DeleteFilesResp.fail_uri 均为字段 1。
        body = api.pb_field_bytes(1, path.encode("utf-8"))
        # 等待保活命令结束期间也可能收到停止信号，拿到同一把可重入锁后再检查。
        with preview_link._commands if cancel is not None else nullcontext():
            self.log(f"准备发送一次删除请求（12）  {filename(path)}")
            if cancel is not None:
                if preview_link is not self.link or not self.alive():
                    raise ValueError("相机连接已变化，请重新预览")
                if cancel.is_set():
                    raise Cancelled("已停止批量删除")
            data = checked(preview_link.command(12, body), "删除原片")
        if any(field == 1 and wire == 2 and value for field, wire, value in api.pb_decode(data)):
            raise api.Go3sError("相机报告删除失败，请刷新核对")
        # 命令已发出后即使用户按停止，也必须核对这一项，且只接受原会话结果。
        if cancel is not None and (preview_link is not self.link or not self.alive()):
            raise ConnectionError("相机连接已中断，无法核对删除结果")
        after = self.media(strict=True)
        if cancel is not None and (preview_link is not self.link or not self.alive()):
            raise ConnectionError("相机连接已中断，无法核对删除结果")
        if set(before) - {path} != set(after):
            raise api.Go3sError("未确认只有该原片消失，请刷新核对，切勿重复删除")
        self.log(f"已核对相机列表，原片已删除  {filename(path)}")
        return after

    def export(self):
        result = self.link.command(api.CMD_SET_ACCESS_CAMERA_FILE_STATE,
                                   api.pb_field_varint(1, 2), timeout=5.0)
        checked(result, "开启素材访问")

    def media(self, *, strict=False) -> list[str]:
        self.export()
        items = {}
        start = 0
        expected = None
        while True:
            data = checked(self.link.get_file_list(start=start, limit=100), "读取素材")
            paths, total = api.pb_file_list(data)
            # 删除前后只接受稳定的完整列表，不能把分页重叠导致的漏项当作删除成功。
            if strict:
                if expected is None:
                    expected = total
                if total != expected or (total and start + len(paths) > total):
                    raise api.Go3sError("核对时素材总数变化，请刷新后检查")
            if not paths:
                if start < total:
                    raise api.Go3sError("相机未返回完整列表，请刷新重试")
                break
            previous = len(items)
            items.update(dict.fromkeys(paths))
            if strict and len(items) != previous + len(paths):
                raise api.Go3sError("核对时素材列表有重复项，请刷新后检查")
            if len(items) == previous:
                raise api.Go3sError("相机重复返回同一页，请刷新重试")
            start += len(paths)
            if start >= total and (total or len(paths) < 100):
                break

        media = []
        for path in items:
            try:
                if filename(path).lower().endswith((".jpg", ".jpeg", ".mp4")):
                    media.append(path)
            except ValueError:
                self.log("已跳过异常的相机文件路径")
        return media

    def _prepare(self, cancel):
        # HTTP 单独失败时优先复用健康的 TCP。重连后开启 EXPORT 时仍可能再次断线。
        while not cancel.is_set():
            if self.alive():
                try:
                    self.export()
                    return
                except (OSError, api.Go3sError) as error:
                    if (self.alive() and isinstance(error, api.Go3sError)
                            and "超时" not in str(error) and "连接已关闭" not in str(error)):
                        raise
                    self.log(f"开启素材访问时连接中断  {error}")
            try:
                self.recover(cancel)
            except RecoveryFailed:
                if not cancel.is_set():
                    raise

    def _download(self, path, folder, cancel, report):
        for attempt, delay in _retries(self.DOWNLOAD_DELAYS):
            if cancel.is_set():
                raise Cancelled()
            if attempt > 1 or not self.alive():
                self._prepare(cancel)
            try:
                return download(self.host, path, folder, cancel, report, log=self.notice)
            except InterruptedDownload as exc:
                self.log(f"{filename(path)}  {exc}")
                if not self.auto_reconnect:
                    raise RecoveryFailed("下载中断，已保留断点，请稍后继续") from exc
                self.notice(f"下载中断，已保留队列，{delay} 秒后重试（第 {attempt} 次）")
                if cancel.wait(delay):
                    raise Cancelled() from exc

    def transfer(self, paths: list[str], folder: Path, cancel: Event,
                 progress: Callable[[str, float], None]) -> str:
        self._prepare(cancel)
        saved = skipped = failed = 0
        for index, path in enumerate(paths):
            if cancel.is_set():
                break
            name = filename(path)
            self.log(f"下载队列 {index + 1}/{len(paths)}  {name}")
            last_log = time.monotonic()

            def report(received, total):
                nonlocal last_log
                size = f"{received / 1048576:.1f} MB"
                fraction = received / total if total else 0
                if total:
                    size += f" / {total / 1048576:.1f} MB  ({fraction:.0%})"
                progress(f"{index + 1}/{len(paths)}   {name}   {size}",
                         (index + fraction) / len(paths))
                now = time.monotonic()
                if now - last_log >= 30:
                    self.log(f"下载进度  {name}  {size}")
                    last_log = now

            try:
                target = self._download(path, folder, cancel, report)
                if target is None:
                    skipped += 1
                    self.log(f"跳过同名文件  {name}")
                else:
                    saved += 1
                    self.log(f"已保存  {name}")
            except Cancelled:
                break
            except RecoveryFailed:
                raise
            except (OSError, HTTPException, ValueError) as error:
                if cancel.is_set():
                    break
                failed += 1
                self.log(f"下载失败  {name}   {error}")
        prefix = "已暂停，保留断点" if cancel.is_set() else "下载结束"
        note = "，详见操作日志" if failed else ""
        return f"{prefix}    已保存 {saved} 项，跳过 {skipped} 项，失败 {failed} 项{note}"
