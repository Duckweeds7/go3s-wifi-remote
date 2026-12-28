"""窗口版诊断日志。仅在本机保存，写入失败不影响相机控制与素材传输。"""

from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path


def _disk_message(line: str) -> str:
    # 原始通知、授权应答和 Wi-Fi 诊断可能含设备标识或网络名。
    message = line.split("\n", 1)[0].rstrip("\r")
    if message.startswith("[NOTIFY]"):
        message = message.partition(" |")[0]
    if "CHECK_AUTHORIZATION" in message:
        message = message.partition(" |")[0]
    if message.startswith("[RAW]"):
        message = message.split(" len=", 1)[0]
    message = re.sub(r"(banner \d+B): .*", r"\1", message)
    message = re.sub(r"(?i)\b(?:SSID|password|密码)\s*[=:：].*", "[已隐藏]", message)
    message = re.sub(r"(?i)GO 3S [\w-]+\.OSC", "GO 3S ***.OSC", message)
    message = message.replace(str(Path.home()), "~")
    return message.replace("\r", " ")[:2048]


class _Handler(RotatingFileHandler):
    def handleError(self, record):
        # logging 默认把写入错误发往标准错误流，窗口版没有控制台。
        raise OSError("无法写入本地日志")


class LocalLog:
    def __init__(self, folder: Path | None = None):
        if folder is None:
            base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
            folder = Path(base) / "GO3S-Retro-Remote" / "logs"
        self.path = folder / "go3s.log"
        self.logger = logging.Logger("GO3S", logging.INFO)
        self.handler = None
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self.handler = _Handler(self.path, maxBytes=2 * 1024 * 1024, backupCount=4,
                                    encoding="utf-8", errors="replace")
            self.handler.setFormatter(logging.Formatter(
                "%(asctime)s  [%(process)d]  %(message)s", "%Y-%m-%d %H:%M:%S"))
            self.logger.addHandler(self.handler)
        except OSError:
            self.close()

    def write(self, message: str):
        if self.handler:
            try:
                self.logger.info(_disk_message(message))
            except OSError:
                self.close()

    def close(self):
        if self.handler:
            self.logger.removeHandler(self.handler)
            try:
                self.handler.close()
            except OSError:
                pass
            self.handler = None
