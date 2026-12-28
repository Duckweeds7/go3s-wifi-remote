"""只恢复曾成功连接的相机热点。不会枚举密码、修改 WLAN 配置或网卡参数。"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from threading import Event


class _WlanError(Exception):
    """只携带可安全展示的分类信息。系统原文可能含热点、配置名和网卡信息。"""


def _wlan(*arguments: str) -> str:
    try:
        command = [os.path.join(os.environ["SystemRoot"], "System32", "netsh.exe"),
                   "wlan", *arguments]
        result = subprocess.run(command, capture_output=True, timeout=4,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise _WlanError("netsh 执行超时") from None
    except (OSError, KeyError):
        raise _WlanError("无法启动 netsh") from None
    if result.returncode:
        raise _WlanError(f"netsh 返回错误码 {result.returncode}")
    try:
        output = result.stdout.decode("utf-8-sig")
    except UnicodeDecodeError:
        output = result.stdout.decode("mbcs" if sys.platform == "win32" else "gbk", errors="replace")
    if arguments[0] == "connect" and re.search(
            r"失败|错误|找不到|未找到|没有配置文件|无法|不存在|failed|error|not found|"
            r"not available|no such|not assigned|cannot|denied", output, re.I):
        raise _WlanError("Windows 拒绝连接，请检查热点和已保存的配置")
    return output


@dataclass(frozen=True)
class Hotspot:
    interface: str
    ssid: str
    profile: str

    @classmethod
    def current(cls):
        if os.name != "nt":
            return None
        cameras = [item for item in interfaces()
                   if re.fullmatch(r"GO 3S [\w-]+\.OSC", item.ssid, re.I)]
        return cameras[0] if len(cameras) == 1 else None

    def _adapter(self) -> Hotspot:
        for item in _read_interfaces():
            if item.interface == self.interface:
                return item
        raise _WlanError("未检测到原无线网卡或状态不可用，请检查网卡和驱动")

    def _visible(self) -> bool:
        listing = _wlan("show", "networks", f"interface={self.interface}", "mode=ssid")
        names = re.findall(r"(?im)^[ \t]*SSID[ \t]+\d+[ \t]*[:：][ \t]*([^\r\n]*)", listing)
        if names:
            return any(name.strip() == self.ssid for name in names)
        if re.search(r"(?i)(?<!\d)0\s*(?:个网络|networks?\b)", listing):
            return False
        raise _WlanError("未取得有效的 Wi-Fi 扫描结果")

    def diagnosis(self) -> str:
        """只报告原热点是否可见。单次扫描不能区分相机关机和无线干扰。"""
        try:
            if self._adapter().ssid == self.ssid:
                return "Windows 显示仍连接原热点，相机控制连接已中断"
            if self._visible():
                return "电脑已离开相机热点，Windows 仍能扫描到它"
            return "本次扫描未发现原相机热点，请确认相机指示灯及距离"
        except _WlanError as error:
            return str(error)

    def restore(self, cancel: Event, log, switch_network: bool) -> bool:
        """没有识别出原网卡或 Windows 正连着其他热点时，不误连另一台相机。"""
        if cancel.is_set():
            return False
        try:
            current = self._adapter()
            if current.ssid == self.ssid:
                log("已连接原相机热点，正在恢复控制连接")
                return True
            if current.ssid and not switch_network:
                log("已连接其他 Wi-Fi，未获允许切换，请手动切回原相机热点")
                return False
            if cancel.is_set():
                return False
            try:
                if not self._visible():
                    log("本轮未发现原相机热点，请唤醒相机或靠近电脑")
                    return False
            except _WlanError as error:
                if current.ssid:
                    log(f"扫描不可用（{error}），保留当前 Wi-Fi，等待原热点可见")
                    return False
                log(f"扫描不可用（{error}），尝试原热点配置")
            if cancel.is_set():
                return False
            log("正在连接原相机热点")
            _wlan("connect", f"name={self.profile}", f"ssid={self.ssid}", f"interface={self.interface}")
            # netsh 成功表示已提交请求，仍需确认原网卡确实关联到原热点。
            for _ in range(5):
                if cancel.wait(0.7):
                    return False
                if self._adapter().ssid == self.ssid:
                    log("已连回原相机热点，正在恢复控制连接")
                    return True
            log("已请求连接，但 Windows 尚未连上原相机热点")
        except _WlanError as error:
            log(str(error))
        return False


def interfaces() -> list[Hotspot]:
    try:
        return _read_interfaces()
    except _WlanError:
        return []


def _read_interfaces() -> list[Hotspot]:
    found = []
    output = _wlan("show", "interfaces")
    for block in re.split(r"(?im)(?=^[ \t]*(?:Name|名称)[ \t]*[:：])", output):
        pairs = re.findall(r"(?m)^([^:：\r\n]+)[:：](.*)$", block)
        fields = {key.strip().lower(): value.strip() for key, value in pairs}
        name = fields.get("name") or fields.get("名称")
        state = (fields.get("state") or fields.get("状态") or "").lower()
        if not name:
            continue
        if state in ("disconnected", "已断开连接", "断开连接", "已断开"):
            found.append(Hotspot(name, "", ""))
        elif state in ("connected", "已连接") and fields.get("ssid"):
            ssid = fields["ssid"]
            found.append(Hotspot(name, ssid, fields.get("profile") or fields.get("配置文件") or ssid))
    return found
