"""Build the Windows release with a decoder-only, dynamically linked FFmpeg."""

import argparse
import os
import re
import shutil
import subprocess
import sys
from importlib.metadata import distribution
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
LIBS = {"avformat-63", "avcodec-63", "avdevice-63", "avutil-61",
        "avfilter-12", "swscale-10", "swresample-7"}


def stage_av(dll_dir: Path, stage: Path) -> None:
    """Use the public FFmpeg DLL names in a private copy of the PyAV wheel."""
    package = distribution("av")
    if package.version != "19.1.0":
        raise ValueError("Install av==19.1.0 from requirements-gui.txt")
    target = stage / "av"
    shutil.copytree(package.locate_file("av"), target, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    binary = target / "_bundle.pyd"
    data = binary.read_bytes()
    libraries = stage / "av.libs"
    libraries.mkdir(exist_ok=True)
    for lib in sorted(LIBS):
        # The PyPI wheel uses a per-DLL suffix. Only the import names change.
        name = (lib + ".dll").encode("ascii")
        pattern = lib.encode("ascii") + rb"-[a-f0-9]{32}\.dll\x00"
        data, count = re.subn(pattern, lambda m: name.ljust(len(m[0]), b"\0"), data)
        if count != 1:
            raise ValueError(f"Unexpected PyAV wheel layout for {lib}")
        shutil.copyfile(dll_dir / (lib + ".dll"), libraries / (lib + ".dll"))
    binary.write_bytes(data)


def build(dll_dir: Path, notices: Path, output: Path) -> None:
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
        raise RuntimeError("Use 64-bit CPython 3.12 on Windows")
    version = re.search(r'^VERSION = "([0-9.]+)"$',
                        (ROOT / "go3s_gui.py").read_text(encoding="utf-8"), re.M)[1]
    name = f"GO3S-Retro-Remote-v{version}-win64"
    work = output / "build"
    stage = work / "decoder"
    stage_av(dll_dir, stage)
    environment = dict(os.environ, PYTHONPATH=str(stage), PYTHONNOUSERSITE="1")
    subprocess.run([sys.executable, "-c",
                    "import av, pathlib, sys; "
                    "assert pathlib.Path(av.__file__).parent.parent == pathlib.Path(sys.argv[1]); "
                    "av.CodecContext.create('h264', 'r'); "
                    "assert 'libx264' not in av.codecs_available; print(av.library_versions)",
                    str(stage)], cwd=ROOT, env=environment, check=True)
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile",
        "--windowed", "--noupx", "--log-level", "WARN", "--name", name,
        "--workpath", str(work), "--specpath", str(work), "--distpath", str(output),
        "--icon", str(ROOT / "tools" / "go3s.ico"), "--paths", str(stage),
        "--add-binary", f"{stage / 'av.libs' / '*.dll'};av.libs",
        "--add-data", f"{notices};notices", "--collect-submodules", "av",
    ]
    for module in ("fractions", "decimal", "uuid", "queue", "logging", "platform", "numbers", "io"):
        command.extend(["--hidden-import", module])
    subprocess.run(command + ["go3s_gui.py"], cwd=ROOT, env=environment, check=True)
    archive = CArchiveReader(str(output / (name + ".exe")))
    dlls = {Path(p).stem for p in archive.toc if p.startswith("av.libs")}
    if dlls != LIBS or any(re.search(r"-[0-9a-f]{32}\.dll$", p) for p in archive.toc):
        raise RuntimeError("Unexpected FFmpeg libraries in the executable")
    print(output / (name + ".exe"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dll_dir", type=Path, help="Directory with the seven FFmpeg DLLs")
    parser.add_argument("notices", type=Path, help="Extracted third-party notices directory")
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    build(args.dll_dir.resolve(), args.notices.resolve(), args.output.resolve())
