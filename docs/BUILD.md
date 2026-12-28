# Windows x64 发布版构建

只想运行源码时，安装 [requirements-gui.txt](../requirements-gui.txt) 后运行 `python go3s_gui.py` 即可。以下步骤用于构建单文件 EXE。

## 准备发布依赖

1. 签出对应版本的项目源码，使用 [v0.4.1 附件](https://github.com/Duckweeds7/go3s-wifi-remote/releases/tag/v0.4.1)中的 `ffmpeg-9.1.tar.xz` 和 `GO3S-v0.4.1-notices.zip`。可用同页的 `SHA256SUMS.txt` 校验。
2. 在 Ubuntu 22.04 x86_64 或 WSL 中，从仓库根目录执行下面的命令。构建脚本会校验[上游 FFmpeg 源码](https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz)，将编译工具解包到临时目录，并生成 7 个 Windows DLL。要求可访问 Ubuntu 软件源，输出目录应为空。

```bash
bash tools/build-ffmpeg.sh ./ffmpeg-9.1.tar.xz ./build/ffmpeg
```

3. 在 Windows 10 x64 上使用带 Tcl/Tk 的 CPython 3.12。下列命令从项目根目录运行，Windows 发布版使用 Python 3.12.10。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-gui.txt PyInstaller==6.22.3
.\.venv\Scripts\python.exe -m unittest discover -s tests
Expand-Archive .\GO3S-v0.4.1-notices.zip -DestinationPath .\build
.\.venv\Scripts\python.exe tools\build_windows.py build\ffmpeg\bin build\notices
Get-FileHash .\dist\GO3S-Retro-Remote-v0.4.1-win64.exe -Algorithm SHA256
```

默认输出到 `dist`。测试使用模拟相机，部分测试需要图形桌面，视频测试通过 PyPI 版 PyAV 生成合成素材。重新构建产生的时间戳、依赖和文件哈希可能不同。

## 视频预览与许可

发布版动态链接 [FFmpeg](https://ffmpeg.org/) 9.1，采用 LGPL 2.1 或更新版本的条款。构建使用未经修改的 FFmpeg 源码，启用 MOV/MP4 读取、H.264、HEVC、MJPEG、AAC 解码等功能，关闭编码器和 FFmpeg 的网络访问。具体参数见 [build-ffmpeg.sh](../tools/build-ffmpeg.sh)。

[build_windows.py](../tools/build_windows.py) 将 PyAV 19.1.0 复制到隔离目录，将副本中带后缀的 DLL 导入名换回 FFmpeg 标准名，再由 PyInstaller 将 DLL、程序和许可文本打包。原 Python 环境保留不变。可将兼容的修改版 DLL 放在其他目录，改用该目录作为脚本的第一个参数重建应用。

项目源码使用 MIT。第三方代码和库各自保留原许可证。完整文本见同版发布附件和 EXE 中的 `notices` 目录。重新分发时请按实际依赖版本更新许可与对应源码。
