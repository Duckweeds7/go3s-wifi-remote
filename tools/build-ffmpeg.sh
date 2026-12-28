#!/usr/bin/env bash
# Build unmodified FFmpeg 9.1 for Win64 in Ubuntu 22.04 x86_64 or WSL2.
# Requires bash, base system tools, apt indexes for jammy main/universe,
# dpkg-deb, binutils (as/ld), perl, tar and xz. Run as a normal user.
# Usage: bash build-ffmpeg.sh /path/to/ffmpeg-9.1.tar.xz [output-directory]
# The script downloads compiler packages but never installs them on the OS.
set -euo pipefail
export LC_ALL=C
archive=$(realpath "${1:?supply ffmpeg-9.1.tar.xz}")
output=$(realpath -m "${2:-ffmpeg-output}")
if [[ -e "$output/bin" ]]; then
    echo "Use a fresh output directory to avoid overwriting DLLs" >&2
    exit 1
fi
echo "1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433  $archive" | sha256sum -c -
work=$(mktemp -d /tmp/go3s-ffmpeg.XXXXXXXX)
echo "Building in $work"
cd "$work"
mkdir debs tc
(
    cd debs
    apt-get download \
        binutils-mingw-w64-x86-64=2.38-3ubuntu1+9build1 \
        mingw-w64-common=8.0.0-1 mingw-w64-x86-64-dev=8.0.0-1 \
        gcc-mingw-w64-base=10.3.0-14ubuntu1+24.3 \
        gcc-mingw-w64-x86-64-win32=10.3.0-14ubuntu1+24.3 \
        gcc-mingw-w64-x86-64-win32-runtime=10.3.0-14ubuntu1+24.3 \
        libisl23=0.24-2build1 libmpc3=1.2.1-2build1 \
        make=4.3-4.1build1 nasm=2.15.05-1 \
        cpp-11=11.2.0-19ubuntu1 gcc-11=11.2.0-19ubuntu1 gcc-11-base=11.2.0-19ubuntu1 \
        libgcc-11-dev=11.2.0-19ubuntu1 libc6-dev=2.35-0ubuntu3 linux-libc-dev=5.15.0-25.25
)
for deb in debs/*.deb; do dpkg-deb -x "$deb" tc; done
export PATH="$work/tc/usr/bin:$PATH"
export LD_LIBRARY_PATH="$work/tc/usr/lib/x86_64-linux-gnu"
ln -s x86_64-w64-mingw32-gcc-win32 tc/usr/bin/x86_64-w64-mingw32-gcc
ln -s /lib tc/lib
ln -s /lib64 tc/lib64
mkdir -p tc/usr/lib/x86_64-linux-gnu
cat >tc/usr/bin/gcc <<'HOSTCC'
#!/bin/bash
exec gcc-11 --sysroot="$GO3S_SYSROOT" "$@"
HOSTCC
chmod u+x tc/usr/bin/gcc
export GO3S_SYSROOT="$PWD/tc"

tar -xf "$archive"
cd ffmpeg-9.1
./configure --prefix=/usr/local --arch=x86_64 --target-os=mingw32 --enable-cross-compile \
  --cross-prefix=x86_64-w64-mingw32- --enable-shared --disable-static \
  --disable-autodetect --disable-gpl --disable-nonfree --disable-version3 \
  --disable-doc --disable-programs --disable-debug --disable-network --disable-everything \
  --enable-avcodec --enable-avformat --enable-avfilter --enable-avdevice --enable-avutil \
  --enable-swscale --enable-swresample --enable-w32threads --disable-pthreads \
  --disable-encoders --enable-demuxer=mov --enable-protocol=file \
  --enable-decoder=h264,hevc,aac,mjpeg --enable-parser=h264,hevc,aac,mjpeg \
  --enable-filter=scale,format,null,aresample,aformat,anull \
  --extra-ldflags='-static-libgcc -Wl,--no-insert-timestamp'
make -j"${JOBS:-10}"
# Extract only FFmpeg's seven shared libraries (no tools or import libraries).
mkdir -p "$output/bin"
for dll in avutil-61 avcodec-63 avformat-63 avdevice-63 avfilter-12 swscale-10 swresample-7; do
    x86_64-w64-mingw32-strip --strip-unneeded -o "$output/bin/$dll.dll" "lib${dll%-*}/$dll.dll"
    x86_64-w64-mingw32-objdump -p "$output/bin/$dll.dll" | grep 'DLL Name:'
done
cp COPYING.LGPLv2.1 "$output/"
(cd "$output/bin" && sha256sum *.dll) > "$output/SHA256SUMS"
echo "Output: $output/bin"
echo "Intermediate build files: $work"
