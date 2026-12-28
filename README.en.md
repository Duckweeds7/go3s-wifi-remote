# GO 3S Wi-Fi Remote

Unofficial Wi-Fi remote and media downloader. **Hardware testing is limited to one Insta360 GO 3S Retro Bundle (复古玩家限定版) without an Action Pod, on Windows 10 22H2.** Other models and firmware versions are unverified.

**[Download for Windows x64](https://github.com/Duckweeds7/go3s-wifi-remote/releases/latest)** · [中文说明](README.md) · [Resume demo](docs/images/resume.gif)

![GUI demo with simulated media, multi-selection, review and cancellation](docs/images/demo.gif)

This is the real Windows interface with simulated files and network states. The demo is not a speed test.

## Windows GUI preview

The GUI targets the **GO 3S Retro Bundle only**. The hardware results below cover the command-line client. The GUI's persistent reconnect and resume flow has been tested with a simulated camera.

The EXE runs without a Python installation. To run from source with Python 3.12, use `python -m pip install -r requirements-gui.txt` then `python go3s_gui.py`. The separate command-line client uses only the Python standard library.

First connect Windows to the GO 3S hotspot and click **连接相机**. The GUI remembers the last successful camera hotspot, Windows profile, adapter and chosen download directory in `%LOCALAPPDATA%\GO3S-Retro-Remote\settings.json`. Windows handles Wi-Fi credentials. By default, the app searches for that hotspot on launch. You can stop the search, disable it or forget the camera in **连接设置**.

Keep the window open after a successful connection. On a drop, the app keeps retrying with delays up to 15 seconds. Once the original camera is reachable, it resumes the interrupted file and continues the queue. Switching away from another Wi-Fi network requires opting in under connection settings. If the original hotspot could not be identified, reconnect to it manually. Pausing or exiting stops retries. Select the same files and destination later to reuse partial downloads.

For a single item, click **删除原片…**, review the remote preview and confirm **删除相机原片…**. For multiple items, click **删除 N 项…**, review the camera previews and filenames, then click **永久删除 N 项** to confirm once. These actions permanently remove originals from the camera. Local copies remain intact. A matching filename alone does not prove that a backup is complete.

The app verifies each deletion against the camera list before continuing. **停止批量删除** stops subsequent requests. It cannot undo a request already sent. An uncertain result stops the batch without retrying. Single-photo deletion was observed on one Retro Bundle camera. Batch deletion has only been tested with a simulator.

Use **操作日志 → 打开日志目录** to open `%LOCALAPPDATA%\GO3S-Retro-Remote\logs`. The current log and four backups are limited to about 2 MiB each. Check filenames and paths before sharing.

## Why

The [GO 3S Retro Bundle](https://onlinemanual.insta360.com/go3s/zh-cn/operating_tutorials/accessories-kit/retro-bundle/retro-bundle-intro) ships without the Action Pod and does not support USB mass storage in this setup. This tool connects to the camera over its 5 GHz hotspot, keeps the TCP control session open and retrieves files over HTTP.

## Verified on real hardware

| Feature | Command | Status |
|---|---|---|
| Wi-Fi / port probe + auto reconnect | `probe` | ✅ |
| Handshake & command health check | `diagnose` | ✅ |
| Take photo | `photo` | ✅ returns 200 + file path |
| Record video (timed) | `rec` | ✅ |
| Capture status | `status` | ✅ |
| File listing (auto paging) | `files --all` | ✅ 24 files observed |
| Incremental HTTP download | `download` | ✅ JPG / MP4 confirmed |
| Live preview stream | `stream` | ⚠️ not hardware-verified |
| Join home Wi-Fi | `join` | ⚠️ not hardware-verified |
| Camera options / raw commands | `options` / `raw` | ⚠️ debug only, some return 500 |

## Quick start

### 0. One-time setup in the Insta360 app

1. Power on the GO 3S and complete setup with the Insta360 app.
2. For long transfers, consider setting Auto Power Off to Never. The hotspot can still disappear.
3. Disconnect the app before connecting from Windows. On the tested camera, keeping the app connected sometimes prevented the PC from receiving command responses.

### 1. Join the camera's 5GHz hotspot

Use a 5 GHz adapter and join your own `GO 3S XXXXXX.OSC` hotspot with the password shown in the app. The usual camera address is `192.168.42.1`.

### 2. Run

```powershell
python go3s_wifi_remote.py probe
python go3s_wifi_remote.py diagnose
python go3s_wifi_remote.py photo
python go3s_wifi_remote.py rec --seconds 10
python go3s_wifi_remote.py status
python go3s_wifi_remote.py files --all
python go3s_wifi_remote.py download --dest ./go3s_downloads --new-only
```

On Windows, connection timeouts trigger an automatic `netsh wlan` reconnect to the saved `GO 3S` profile (disable with `--no-wifi-fix`).

See [docs/PROTOCOL.md](docs/PROTOCOL.md) for protocol details and [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) for debugging.

## References

Independent implementation informed by community research (no code copied from these projects):

- [Cedric-Hsu/insta360-go3s-mac-import](https://github.com/Cedric-Hsu/insta360-go3s-mac-import) — GO 3S banner/handshake behavior
- [xaionaro-go/insta360ctl](https://github.com/xaionaro-go/insta360ctl) — framing & command codes
- [RigacciOrg/insta360-wifi-api](https://github.com/RigacciOrg/insta360-wifi-api) — protobuf field numbers
- [OpenInstaCine protocol docs](https://opencapture.org/openinstacine/docs/protocol/)

## Disclaimer

**Not affiliated with or endorsed by Insta360.** Uses community reverse-engineered protocols that may break after firmware updates. For personal use with your own camera only. Contains no Insta360 trademarks, firmware, or official binaries. Use at your own risk.

## License

The project source is [MIT-licensed](LICENSE). The Windows binary dynamically links FFmpeg under LGPL 2.1 or later. See the [build instructions](docs/BUILD.md) and the source and license files attached to the release.
