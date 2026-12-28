"""本地窗口偏好。仅记录热点标识，密码仍由 Windows 管理。"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from go3s_network import Hotspot


def default_path() -> Path:
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return local / "GO3S-Retro-Remote" / "settings.json"


def _valid_name(value: str) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 255 and value == value.strip()
            and value.isprintable() and not any(c in value for c in '"*?'))


@dataclass
class Settings:
    folder: Path = field(default_factory=lambda: Path.home() / "Pictures" / "GO 3S")
    hotspot: Hotspot | None = None
    auto_connect: bool = True
    auto_reconnect: bool = True
    switch_network: bool = False

    def _valid(self) -> bool:
        # 目录可能位于未插入的移动盘或脱机共享上，不能在启动时探测目录。
        if not isinstance(self.folder, Path) or not self.folder.is_absolute() or not str(self.folder).isprintable():
            return False
        if not all(isinstance(x, bool) for x in
                   (self.auto_connect, self.auto_reconnect, self.switch_network)):
            return False
        h = self.hotspot
        return h is None or (
            isinstance(h, Hotspot) and _valid_name(h.interface) and _valid_name(h.profile)
            and isinstance(h.ssid, str)
            and re.fullmatch(r"GO 3S [A-Za-z0-9_-]{1,22}\.OSC", h.ssid) is not None
        )

    @classmethod
    def load(cls, path: Path) -> Settings:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return cls()
            settings = cls()
            if "folder" in data:
                settings.folder = Path(data["folder"])
            hotspot = data.get("hotspot")
            if hotspot is not None:
                settings.hotspot = Hotspot(hotspot["interface"], hotspot["ssid"], hotspot["profile"])
            for key in ("auto_connect", "auto_reconnect", "switch_network"):
                if key in data:
                    setattr(settings, key, data[key])
            return settings if settings._valid() else cls()
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            return cls()

    def save(self, path: Path) -> None:
        if not self._valid():
            raise OSError("目录或连接设置无效，未保存偏好")
        h = self.hotspot
        data = {
            "folder": str(self.folder),
            "hotspot": {"interface": h.interface, "ssid": h.ssid, "profile": h.profile} if h else None,
            "auto_connect": self.auto_connect,
            "auto_reconnect": self.auto_reconnect,
            "switch_network": self.switch_network,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             prefix="settings-", suffix=".tmp", delete=False) as out:
                temp = Path(out.name)
                json.dump(data, out, ensure_ascii=False, indent=2)
            os.replace(temp, path)
            temp = None
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
