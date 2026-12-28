# 协议笔记（GO 3S 单机 / 复古玩家限定版，实机验证）

本文记录 `go3s_wifi_remote.py` 实现所依据的协议细节与实机抓包结论。硬件：**GO 3S 复古玩家限定版（单机、无拓展舱）**；PC：Windows 10 22H2，TP-LINK 5GHz USB 无线网卡。

## 传输层

- AP 模式 SSID：`GO 3S XXXXXX.OSC`，相机网关 `192.168.42.1`，PC 一般拿到 `192.168.42.2`。
- TCP `6666`：控制与通知（全双工），也是素材下载会话的前提。
- HTTP `80`：素材下载，`GET http://192.168.42.1/DCIM/Camera01/<文件名>`。

## 组帧

```
+------------+-------------------------------------------+
| uint32 LE  | payload                                   |
| total_len  | type(1B) + ...                            |
+------------+-------------------------------------------+
```
`total_len` 包含这 4 字节自身。payload 首字节类型：

| 值 | 类型 | 说明 |
|---|---|---|
| `0x01` | STREAM | 预览流数据 |
| `0x04` | MESSAGE | 命令/响应/通知 |
| `0x05` | KEEPALIVE | `05 00 00`，每 2 秒发送 |
| `0x06` | SYNC | `06 00 00` + `syNceNdinS` |

### MESSAGE（12 字节固定头 + protobuf body）

```
offset 0..2 : 04 00 00
offset 3..4 : uint16 LE 请求命令码、响应码或通知码
offset 5    : content_type = 0x02
offset 6..8 : uint24 LE 序号 seq（通知包为 0）
offset 9    : flags = 0x80
offset 10..11: 00 00（本工具发出的请求）
offset 12.. : protobuf body
```
响应码从 MESSAGE 头的偏移 3–4 读取，`200` 表示成功。实测还收到过 `400 unknown msg code.` 和 `500 msg execute error.`。正文的 protobuf 字段由各命令定义。

## 握手与会话激活（GO 3S 与 X 系列的关键差异）

1. 连接 `192.168.42.1:6666` 后，**先监听约 0.8s 接收相机主动发出的 banner**，而不是等待 `syNceNdinS` 回显。
   - 实机 banner（43B）：`14000000040000202002ff8a43f403010100000010000000040000432002ff8a43f4000007000000050000`
   - 手机 App 占着会话时，banner 只有 8B：`08000000b0000001`，之后所有命令超时。
2. 若无 banner，发 SYNC + KEEPALIVE 最多 3 轮。无回显也继续尝试会话预热。
3. 会话预热：`BEGIN(0)` → `OPEN_CAMERA_WIFI(33)` → `CHECK_AUTHORIZATION(39)`（GO 3S banner 模式的必要步骤，实机 `f1=1`）。
4. 保持 2 秒 KEEPALIVE 保活；收包线程按 seq 匹配命令响应，seq=0 视为通知（如电量、存储、开关机）。

## 命令码与请求体（实机）

| 码 | 名称 | 请求体 | 实机结果 |
|---|---|---|---|
| 0 | BEGIN | 空 | `400 unknown msg code.`（无害） |
| 3 | TAKE_PICTURE | 空 | `200`，返回照片路径 |
| 4 | START_CAPTURE | 空 | `200` |
| 5 | STOP_CAPTURE | 空 | `200`，返回 MP4 路径 |
| 8 | GET_OPTIONS | 空 | `500`（需参数，未实现） |
| 12 | DELETE_FILES | `f1=uri`，每次一项 | 窗口版实测单张照片删除后列表少了该项。批量按顺序逐项核对，仅模拟验证 |
| 13 | GET_FILE_LIST | `f1=media_type, f2=start, f3=limit` | `200`，`f1=uri`（重复）、`f2=total_count` |
| 15 | GET_CAPTURE_STATUS | 空 | `200`，23B 状态 |
| 33 | OPEN_CAMERA_WIFI | 空 | 已响应 |
| 39 | CHECK_AUTHORIZATION | `f1=""`（空 bytes） | `200`，`f1=1` |
| 113 | GET_WIFI_CONNECTION_INFO | 空 | `400 unknown msg code.`（GO 3S 不支持） |
| 118 | SET_ACCESS_CAMERA_FILE_STATE | `f1=2 (EXPORT)` | `200`，开启 HTTP 下载 |

枚举（来自 RigacciOrg/insta360-wifi-api 的 pb2）：
- `media_type`: `0=VIDEO`, `2=VIDEO_AND_PHOTO`；每页最多 100 条。
- `access_camera_file_state`: `0=UNKNOWN, 1=IDLE, 2=EXPORT, 3=DOWNLOAD, 4=PLAYBACK, 5=LIVE_VIEW`。

`GET_FILE_LIST` 典型请求体 `08 02 10 00 18 64` = `media_type=2, start=0, limit=100`。

## HTTP 下载流程（重要修正）

本次测试使用无拓展舱的复古玩家限定版，下载步骤如下。

1. 保持 TCP 6666 会话不断开；
2. 调用 `SET_ACCESS_CAMERA_FILE_STATE(118, EXPORT=2)`；
3. 直接 `GET http://192.168.42.1/DCIM/Camera01/<文件名>` 即可下载。

实测下载 JPG 4.4 MB、MP4 42.2 MB 均成功。注意路径前缀就是相机返回的 `uri`（如 `/DCIM/Camera01/IMG_...jpg`），不要再加 `/storage_internal`。

## 未验证命令

`START_LIVE_STREAM(1)` / `STOP_LIVE_STREAM(2)`（预览流）、`SET_WIFI_CONNECTION_INFO(112)`（入网）等命令按同族协议实现，但尚未在复古版实机确认，欢迎反馈抓包结果。
