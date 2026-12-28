# GO 3S 复古玩家限定版 · Windows Wi-Fi 导片与遥控

直接在电脑上看缩略图、挑片、下载原片，断线后自动等待相机回来。也可以用电脑遥控拍照和录像。

**只在一台影石 Insta360 GO 3S 复古玩家限定版（单机、无拓展舱）和 Windows 10 22H2 上实测。** 非官方工具，其他机型、系统与固件未验证。

**[下载 Windows x64 版](https://github.com/Duckweeds7/go3s-wifi-remote/releases/latest)** · [使用演示](docs/images/demo.gif) · [制作过程](https://www.duckweeds7.com/posts/insta360-go3s-retro-wifi-download/) · [English](README.en.md) · [故障排查](docs/TROUBLESHOOTING.md)

![GO 3S 窗口版，左侧遥控拍摄，右侧按缩略图选择照片和视频](docs/images/gallery.png)

截图和动图使用真实窗口与模拟素材。演示中的文件、连接状态和进度均为示例，不代表实际传输速度。

## 第一次连接

1. 唤醒相机。首次使用先在 Insta360 App 完成相机设置，查看相机 Wi-Fi 名称和密码，再断开 App 与相机的连接。
2. 用支持 5 GHz 的 Windows 网卡连接自己的 `GO 3S XXXXXX.OSC` 热点。只有一块无线网卡时，这会暂时断开原 Wi-Fi。
3. 打开 Windows 版，点击「连接相机」。先看「保存到」，再选一两项点击「下载所选」。以后启动会自动寻找上次的相机。

同时只开一个遥控窗口。EXE 运行无需另装 Python。想从源码运行窗口版，可用 Python 3.12 执行以下命令：

```powershell
python -m pip install -r requirements-gui.txt
python go3s_gui.py
```

## 先挑片再下载

![在模拟图库中切换视图、多选、核对原片后取消删除](docs/images/demo.gif)

在这台复古版上已观察到自动连接、读取列表、下载照片和视频、单张照片删除后核对成功。**批量删除仅通过模拟测试，首次使用前请备份重要原片。**

- **启动自动连接**　使用默认地址和端口成功连接后，程序记住原网卡、相机热点名和 Windows 配置名。下次打开会持续搜索该热点，连上后自动读取素材。密码仍由 Windows 保管。点击「停止搜索」可暂停，点击「搜索上次的 GO 3S」可重新开始。要换相机，请停止搜索或断开连接，再到「连接设置」点「忘记相机」并确定。
- **网络切换**　首装默认保留网卡当前连接的其他 Wi-Fi。开启「允许从其他 Wi-Fi 切回原相机热点」后，扫描到原热点时将断开该网卡当前的 Wi-Fi，可能影响上网。启动自动连接和掉线重连可独立设置。
- **保存位置**　点击「保存到」旁的「更改」后立即记住新目录。保存目录、相机和连接开关保存在 `%LOCALAPPDATA%\GO3S-Retro-Remote\settings.json`。移动硬盘或网络目录需要在下载前恢复可用。自定义 IP 和端口仅当前窗口有效。

- **挑片**　单击选中，双击放大，左右键切换。视频只显示首帧。先读本地同名文件，找不到时才分段读取相机素材。大图会重新从相机核对，预览仅在内存中缓存。程序不会上传照片或视频。
- **跳过**　选中废片点击「跳过所选」，本次连接的批量下载会排除这些文件。切换到「已跳过」可以恢复。重新手动连接后需重新挑选。
- **单项删除**　选中一项，点「删除原片…」或直接双击打开大图。成功从相机读取后，点「删除相机原片…」并确认。相机原片删除后无法撤销，电脑文件不会删除。「已存在」仅指电脑上有同名文件，不能证明备份完整。
- **批量删除（实验）**　勾选多项，点「删除 N 项…」。[核对窗口](docs/images/batch-delete.png)会重新从相机读取每一项的预览，视频仅显示首帧。核对文件名和画面后，点「永久删除 N 项」确认整批。程序每次只删除一项，重新读取列表确认该项消失后再处理下一项。点左侧「停止批量删除」可停止后续操作。已经发出的请求无法撤销，出现中断或结果不明时程序会停止，不会自动重试。只想排除下载时请用「跳过所选」。

## 网络中断时

![模拟下载中断、等待热点恢复和断点续传](docs/images/resume.gif)

- **主动保活**　默认开启。每 10 秒尝试一次只读状态查询，遇到拍摄等操作会让路。两次连续无应答后进入掉线处理。保持活跃会增加耗电，热点已经关闭时无法通过 Wi-Fi 唤醒相机。
- **持续重连**　默认开启。首次连接成功后掉线，窗口会持续等待原相机，前几次快速重试，之后每轮等待 15 秒再检查。只尝试本次识别到的相机热点和网卡。Windows 若已连上其他 Wi-Fi，需手动切回，或在连接前勾选「允许从其他 Wi-Fi 切回原相机热点」。未识别原热点或使用自定义地址时只重试 TCP。可随时点「停止重连」。
- **断点续传**　下载中断后请保持窗口打开。连接恢复后会重新开启素材访问，校验断点并自动继续当前文件和剩余队列，无需再次选择。相机不支持续传或素材发生变化时会重新下载该文件。手动暂停或退出后不会自行开工，再次选择同一目录和素材即可利用保留的 `.part` 和 `.part.json` 续传。重连不会重发拍照、录像或删除命令。
- **本地日志**　点击「操作日志 → 打开日志目录」查看 `%LOCALAPPDATA%\GO3S-Retro-Remote\logs\go3s.log`，重启后继续追加。单个文件约 2 MiB，保留 4 份旧日志。日志包含重试原因、相机通知类型、下载进度和素材文件名，分享前请检查隐私。窗口内只显示本次会话的最近记录。

## 为什么需要它

[影石官方套装说明](https://onlinemanual.insta360.com/go3s/zh-cn/operating_tutorials/accessories-kit/retro-bundle/retro-bundle-intro)列出的复古玩家限定版不带拓展舱，单机不支持 U 盘模式。我想把照片和视频直接存到电脑，于是试了相机本身的 5 GHz Wi-Fi。手机 App 完成初始设置后，电脑就能独立控制和下载。

## 命令行版验证范围

`go3s_wifi_remote.py` 仅依赖 Python 标准库。以下表格针对命令行脚本，窗口版的缩略图、断线等待、断点续传和批量删除由独立模块实现。

| 功能 | 命令 | 状态 |
|---|---|---|
| 端口/热点探测与自动重连 | `probe` | ✅ |
| 握手与命令体检 | `diagnose` | ✅ |
| 拍照 | `photo` | ✅ 返回 200 与文件路径 |
| 定时录像 | `rec --seconds 10` | ✅ |
| 拍摄状态 | `status` | ✅ |
| 文件列表（自动分页） | `files --all` | ✅ 实测 24 个文件 |
| HTTP 素材下载（增量） | `download` | ✅ JPG / MP4 实测成功 |
| 实时预览流 | `stream` | ⚠️ 未实机验证 |
| 让相机加入家用 Wi-Fi | `join` | ⚠️ 未实机验证 |
| 查询/设置相机参数 | `options` / `raw` | ⚠️ 调试用，部分命令返回 500 |

## 命令行快速开始

### 0. 一次性设置（手机 App）

1. 用 Insta360 App 连接相机完成初始设置。
2. 长时间传输可将自动关机设为「从不」，但这无法保证热点一直在线。
3. **每次电脑连接前，先断开手机 App 与相机的连接。** 实测手机占用时，电脑可能只收到一小段握手数据，后续指令均无应答。

### 1. 连接相机热点

电脑网卡需要支持 5 GHz。连接自己的 `GO 3S XXXXXX.OSC` 热点，密码见 App 的 Wi-Fi 设置。相机网关通常是 `192.168.42.1`。

### 2. 运行

```powershell
python go3s_wifi_remote.py probe       # 检查 Wi-Fi、6666/80 端口，必要时自动连回热点
python go3s_wifi_remote.py diagnose    # 握手 + 5 条基础命令体检
python go3s_wifi_remote.py photo       # 拍照
python go3s_wifi_remote.py rec --seconds 10
python go3s_wifi_remote.py status
python go3s_wifi_remote.py files --all
python go3s_wifi_remote.py download --dest ./go3s_downloads --new-only
```

首次运行如果报 TCP 超时，脚本会自动尝试用 Windows `netsh wlan` 找回并连回已保存的 `GO 3S` 热点（可用 `--no-wifi-fix` 关闭）。

### 常用参数

```
--host IP          相机 IP，默认 192.168.42.1
--port PORT        默认 6666
--timeout SEC      命令超时，默认 8
-q / --quiet       精简输出
--no-wifi-fix      关闭 Windows Wi-Fi 自动重连

download:
  --dest DIR       保存目录，默认 go3s_downloads
  --ext LIST       扩展名过滤，默认 .jpg,.mp4（留空表示全部）
  --new-only       跳过已存在文件
  --limit N        最多下载 N 个

rec:
  --seconds N      正数表示定时停止。默认 0 只发送开始指令，需在相机上停止录像

stream:
  --seconds N --out preview.h264 --resolution 29   # 29=1080p30, 9=1440x720p30, 18=480x240p30
```

## 关键协议结论（实机）

- 帧格式：4 字节小端总长度前缀（含自身）；payload 首字节类型 `01 STREAM / 04 MESSAGE / 05 KEEPALIVE / 06 SYNC`。
- MESSAGE 头 12 字节：offset 3-4 为命令码、5 为 `content_type=0x02`、6-8 为 uint24 序号、9 为 `flags=0x80`；响应码 200/500，通知包序号为 0。
- **GO 3S 握手与 X 系列不同**：相机常主动发一段 banner（实机 43B），而不是回显 `syNceNdinS`；无需强制 SYNC 回显，发 SYNC 时紧跟 KEEPALIVE，随后执行会话预热（`BEGIN=0`、`OPEN_CAMERA_WIFI=33`、`CHECK_AUTHORIZATION=39`）。
- `GET_FILE_LIST(13)` 请求体：`f1=media_type(2=VIDEO_AND_PHOTO) + f2=start + f3=limit`，例如 `080210001864`；响应 `f1=uri`（重复）、`f2=total_count`，每页最多 100 条。
- `SET_ACCESS_CAMERA_FILE_STATE(118)` 请求体 `f1=2(EXPORT)` 是下载的前提；**保持 TCP 6666 会话并置 EXPORT 后，`http://192.168.42.1/DCIM/Camera01/<文件名>` 可直接下载，无拓展舱同样可用**。
- 详见 [docs/PROTOCOL.md](docs/PROTOCOL.md)。

## 常见问题

见 [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)，重点：

1. **命令全部超时 / 只收到 banner** → 手机 App 还连着相机，或相机自动关机了。
2. **Wi-Fi 连上几分钟就断** → 先设「自动关机：从不」；再检查 USB 无线网卡省电设置和 5GHz 驱动。
3. **HTTP 下载失败** → 必须保持 TCP 6666 会话（工具内部已自动置 EXPORT 状态），不要另开连接抢占会话。
4. **家用 Wi-Fi 断一下** → 单射频 USB 网卡从家里 Wi-Fi 切到相机 5GHz 热点属正常切换。

## 参考项目

感谢以下社区项目公开协议研究和实现经验。

- [Cedric-Hsu/insta360-go3s-mac-import](https://github.com/Cedric-Hsu/insta360-go3s-mac-import) — GO 3S Wi-Fi 实测与握手策略（2026-06）
- [xaionaro-go/insta360ctl](https://github.com/xaionaro-go/insta360ctl) — 帧格式与命令码（2026-03）
- [RigacciOrg/insta360-wifi-api](https://github.com/RigacciOrg/insta360-wifi-api) — protobuf 字段定义（2023-09）
- [erik-sutton95/OpenInstaCine](https://github.com/erik-sutton95/OpenInstaCine) / [opencapture.org](https://opencapture.org/openinstacine/docs/protocol/) — 协议文档

## 免责声明

本项目**非影石 Insta360 官方产品**，基于社区逆向协议实现，不受官方支持；固件升级可能导致协议变化而失效。仅供个人对自己拥有的设备做备份、遥控与研究使用，不包含任何影石商标、固件或官方程序文件。使用风险自负。

## License

项目源码使用 [MIT](LICENSE)。Windows 版使用 FFmpeg（LGPL 2.1 或更新版本）等第三方库，详见[构建说明](docs/BUILD.md)及发布附件。
